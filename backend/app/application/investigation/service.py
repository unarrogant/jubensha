from typing import Any

from app.interfaces.ports import RoomRepositoryPort, ScriptBundlePort

class InvestigationService:
    def __init__(
        self,
        room_repository:RoomRepositoryPort,
        bundle_loader:ScriptBundlePort,
    ):
        self.room_repository=room_repository
        self.bundle_loader=bundle_loader

    def _get_room(self,room_id:str)->dict:
        room=self.room_repository.get(room_id)

        if room is None:
            raise FileNotFoundError("房间不存在")

        self._require_investigation(room)
        return room

    @staticmethod
    def _require_investigation(room: dict) -> None:
        if room["status"] != "playing":
            raise ValueError("游戏尚未开始")

        game = room.get("game", {})

        if game.get("stage_id") != "investigation":
            raise ValueError("当前不是搜证阶段")

    @staticmethod
    def _get_player(
        room:dict,
        player_id:str,
    )->dict:
        for player in room["players"]:
            if player["id"]==player_id:
                return player
        raise ValueError("玩家不在这个房间中")

    def _load_locations(self,room:dict)->dict:
        bundle=self.bundle_loader.load(
            room["script_id"],
            room["script_version"]
        )

        locations=bundle.get("locations")

        if not isinstance(locations,dict):
            raise ValueError("location.json必须是对象")

        return locations

    @staticmethod
    def _public_object(searchable_object: dict) -> dict:
        return {
            "id": searchable_object.get("id"),
            "name": searchable_object.get("name", ""),
            "name_zh": (
                searchable_object.get("name_zh")
                or searchable_object.get("name", "")
            ),
        }

    @staticmethod
    def _public_location(
        location:dict,
        objects:list[dict]=(),
    )->dict:
        # 只暴露名称与氛围文字，绝不带出线索或答案。
        # 可搜查与否同样不外传，否则玩家能反推哪个地点藏有线索。
        return {
            "id":location.get("id"),
            "name":location.get("name",""),
            "name_zh":location.get("name_zh") or location.get("name",""),
            "summary":location.get("public_summary") or location.get("description",""),
            "summary_zh":(
                location.get("public_summary_zh")
                or location.get("description_zh")
                or location.get("public_summary")
                or location.get("description","")
            ),
            "objects":list(objects),
        }

    def list_visible_locations(
        self,
        room_id:str,
        player_id:str,
    )->dict[str,Any]:
        room=self._get_room(room_id)
        self._get_player(room,player_id)

        locations=self._load_locations(room)
        return self.visible_locations_for(room, player_id, locations)

    def visible_locations_for(self, room: dict, player_id: str, locations: dict) -> dict:
        searchable_locations=locations.get("locations",[])
        ambient_locations=locations.get("ambient_locations",[])

        merged:list[tuple[dict,bool]]=[]
        for index in range(max(len(searchable_locations),len(ambient_locations))):
            if index < len(searchable_locations):
                merged.append((searchable_locations[index],True))
            if index < len(ambient_locations):
                merged.append((ambient_locations[index],False))

        session = room.get("investigation", {})
        def recorded(key: str) -> list:
            rows = session.get(key, {})
            return list(rows.get(player_id, [])) if isinstance(rows, dict) else []

        entered_ids = recorded("entered_locations")
        entered=set(entered_ids)

        # 物品名只在玩家进入过该地点之后下发，进门前后是同一条保密边界。
        public_locations=[]
        for location,searchable in merged:
            objects=[]
            if searchable and location.get("id") in entered:
                objects=[
                    self._public_object(searchable_object)
                    for searchable_object in location.get("searchable_objects",[])
                ]
            public_locations.append(self._public_location(location,objects))

        return {
            "entered_location_ids":list(entered_ids),
            "searched_object_ids": recorded("inspected_object_ids"),
            "locations":public_locations,
        }

    @staticmethod
    def _find_location(
        locations:dict,
        location_id:str,
    )->tuple[dict|None,bool]:
        """
        返回：
        location:找到的地点
        searchable:是否是可以搜查物品的地点
        """

        for location in locations.get("locations",[]):
            if location.get("id")==location_id:
                return location,True

        for location in locations.get("ambient_locations",[]):
            if location.get("id")==location_id:
                return location,False

        return None,False

    @staticmethod
    def _normalize_text(text:str)->str:
        return "".join(text.strip().lower().split())

    @classmethod
    def _find_object(
        cls,
        location:dict,
        object_text:str,
    )->dict|None:
        target=cls._normalize_text(object_text or "")

        if not target:
            return None

        for searchable_object in location.get(
            "searchable_objects",
            [],
        ):
            names=[
                searchable_object.get("name",""),
                searchable_object.get("name_zh",""),
                *searchable_object.get("aliases",[]),
            ]

            for name in names:
                normalized_name=cls._normalize_text(name or "")

                if not normalized_name:
                    continue

                if(
                    target==normalized_name or normalized_name in target or target in normalized_name
                ):
                    return searchable_object

        return None

    @staticmethod
    def _session_data(room:dict)->dict:
        return room.setdefault(
            "investigation",
            {
                "entered_locations":{},
                "discovered_clue_ids":[],
                "inspected_object_ids":{},
            },
        )

    @staticmethod
    def _player_list(session:dict,key:str,player_id:str)->list:
        #进入与翻查都是玩家自己的动作，所以按玩家分开记；
        #旧对局留下的共享列表直接丢弃，不影响进行中的对局。
        stored=session.get(key)

        if not isinstance(stored,dict):
            stored={}
            session[key]=stored

        return stored.setdefault(player_id,[])

    def enter_location(
        self,
        room_id:str,
        player_id:str,
        location_id:str,
        with_objects:bool=False,
    )->dict[str,Any]:
        room =self._get_room(room_id)
        self._get_player(room,player_id)

        locations=self._load_locations(room)

        location,searchable=self._find_location(
            locations,
            location_id,
        )

        if location is None:
            raise ValueError("地点不存在")

        if searchable:
            message = location.get(
                "entry_narration_zh",
                location.get("entry_narration", "你进入了这个地点。"),
            )
        else:
            message = location.get(
                "description_zh",
                location.get("description", "你在这里站了一会儿，只听见自己的呼吸。"),
            )

        def enter(fresh_room: dict) -> None:
            self._require_investigation(fresh_room)
            self._get_player(fresh_room, player_id)
            fresh_session = self._session_data(fresh_room)
            fresh_entered = self._player_list(
                fresh_session, "entered_locations", player_id
            )
            if location_id not in fresh_entered:
                fresh_entered.append(location_id)

        self.room_repository.mutate(room_id, enter)

        response = {
            "channel": "PRIVATE_MESSAGE",
            "message": message,
            "clue_id": None,
        }

        # 物品清单只给前端界面使用；DM 工具默认拿不到，避免主持人把答案念给玩家。
        if with_objects:
            response["objects"] = [
                self._public_object(searchable_object)
                for searchable_object in location.get("searchable_objects", [])
            ] if searchable else []

        return response

    @staticmethod
    def _nothing_found()->dict[str,Any]:
        return {
            "channel": "PRIVATE_MESSAGE",
            "message": "你什么也没再找到。",
            "clue_id": None,
            "already_discovered": False,
        }

    @staticmethod
    def _result_message(result:dict)->str:
        return (
            result.get("message_zh")
            or result.get("message")
            or "你什么也没再找到。"
        )

    def inspect_object(
        self,
        room_id:str,
        player_id: str,
        location_id: str,
        object_text: str,
    )->dict[str,Any]:
        room=self._get_room(room_id)
        self._get_player(room,player_id)

        locations = self._load_locations(room)

        location, searchable = self._find_location(
            locations,
            location_id,
        )

        if location is None:
            raise ValueError("地点不存在")

        # ambient_locations 永远不发线索
        if not searchable:
            return self._nothing_found()

        searchable_object = self._find_object(
            location,
            object_text,
        )

        #玩家检查不存在或无关的，不提供提示
        if searchable_object is None:
            return self._nothing_found()

        result=searchable_object.get("result",{})
        object_id = searchable_object.get("id") or f"{location_id}:{searchable_object.get('name', '')}"
        is_clue = result.get("type") == "clue"
        clue_id = result.get("clue_id") if is_clue else None

        if is_clue and not clue_id:
            raise ValueError("线索物品缺少 clue_id")

        def claim(fresh_room: dict) -> bool:
            self._require_investigation(fresh_room)
            player = self._get_player(fresh_room, player_id)
            session = self._session_data(fresh_room)
            inspected = self._player_list(session, "inspected_object_ids", player_id)
            if object_id in inspected:
                return False
            inspected.append(object_id)

            if clue_id is None:
                return True

            # 搜证按全房去重，归属仅记在本人名下。推理也可能给出同一张卡。
            discovered = session.setdefault("discovered_clue_ids", [])
            owned = player.setdefault("clue_ids", [])
            if clue_id in discovered or clue_id in owned:
                return False
            discovered.append(clue_id)
            owned.append(clue_id)
            return True

        updated = self.room_repository.mutate(room_id, claim)
        if updated is None:
            raise FileNotFoundError("房间不存在")

        # 不提示是谁搜过，也不重复返回物品的原始结果。
        if not updated[1]:
            return {**self._nothing_found(), "already_discovered": True}

        return {
            "channel": "PRIVATE_MESSAGE",
            "message": self._result_message(result),
            "clue_id": clue_id,
            "visibility": "private" if clue_id else None,
            "already_discovered": False,
        }

