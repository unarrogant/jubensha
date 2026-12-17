from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.infrastructure.scripts.loader import ScriptLoader
from app.config import get_storage_config
from app.interfaces.ports import RoomRepositoryPort
from app.infrastructure.observability import timed
from app.infrastructure.storage.mysql import MysqlRoomStore
from app.infrastructure.storage.redis import RedisRoomStore

class RoomRepository(RoomRepositoryPort):
    def __init__(self):
        self._rooms = {}
        self._script_loader = ScriptLoader()
        storage = get_storage_config()
        if not storage["mysql_url"]:
            raise RuntimeError("必须配置 MYSQL_URL")

        self._redis_store = RedisRoomStore(storage["redis_url"])
        self._mysql_store = MysqlRoomStore(storage["mysql_url"])

        # Redis 是实时首选；Redis 中没有的房间从 MySQL 恢复到 Redis。
        # 只按主键差异取回缺失的快照，避免每次启动都全表读取 JSON payload。
        redis_rooms = self._redis_store.list_all()
        redis_room_ids = {room.get("id") for room in redis_rooms}
        missing_room_ids = [
            room_id
            for room_id in self._mysql_store.list_room_ids()
            if room_id not in redis_room_ids
        ]
        for room in self._mysql_store.get_many(missing_room_ids):
            self._redis_store.save(room)
            redis_room_ids.add(room.get("id"))
            redis_rooms.append(room)

        # The lobby ZSET is derived state.  Rebuild it once during startup so
        # existing deployments gain the index without a data migration and
        # stale members left by an interrupted process are removed.
        self._redis_store.rebuild_waiting_index(redis_rooms)
        self.restored_room_ids = tuple(room["id"] for room in redis_rooms)

    def save(self, room_id: str) -> dict | None:
        room = self._rooms.get(room_id)
        if room is None:
            return None

        with timed("storage", "redis.save"):
            self._redis_store.save(room)
        # The durable write is on the request path today; the histogram below
        # is what a later queue-backed write will be measured against.
        with timed("storage", "mysql.save"):
            self._mysql_store.save(room)
        return room

    def mutate(
        self,
        room_id: str,
        mutate: Callable[[dict], Any],
    ) -> tuple[dict, Any] | None:
        """Run a read-modify-write against the authoritative room snapshot.

        Every invariant that two clients could race on (free seat, unclaimed
        character, unreleased clue, uncast vote) must be checked inside
        ``mutate``: it receives the snapshot Redis will commit, and it is
        re-run whenever another writer commits first.
        """
        if self.get(room_id) is None:
            return None

        with timed("storage", "redis.cas"):
            updated = self._redis_store.update(room_id, mutate)
        if updated is None:
            return None

        room, result = updated
        self._rooms[room_id] = room
        with timed("storage", "mysql.save"):
            self._mysql_store.save(room)
        return room, result

    def record_event(
        self,
        room_id: str,
        event_type: str,
        *,
        actor_player_id: str | None = None,
        target_player_id: str | None = None,
        payload: dict | None = None,
        visibility: str = "admin",
    ) -> dict | None:
        """Append an immutable audit event to the room history.

        The event history is intentionally stored in the room snapshot for now.
        Redis keeps the hot copy and MySQL keeps the durable copy through the
        existing hybrid repository, so admin exports survive process restarts.
        """
        def append(room: dict) -> dict:
            history = room.setdefault("event_history", [])
            event = {
                "id": uuid4().hex,
                "sequence": len(history) + 1,
                "event_type": event_type,
                "room_id": room_id,
                "script_id": room.get("script_id"),
                "script_version": room.get("script_version"),
                "stage_id": room.get("game", {}).get("stage_id"),
                "actor_player_id": actor_player_id,
                "target_player_id": target_player_id,
                "visibility": visibility,
                "payload": payload or {},
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            history.append(event)
            return event

        updated = self.mutate(room_id, append)
        return None if updated is None else updated[1]


    def create(
            self,
            script_id:str,
            host_name:str,
            *, voter_key: str | None = None,
    )->dict:
        manifest=self._script_loader.load_manifest(script_id)

        host={
            "id":uuid4().hex[:8].upper(),
            "name":host_name,
            "is_host":True,
            "character_id":None,
            "clue_ids":[],
        }

        room={
            "id":uuid4().hex[:8].upper(),
            "script_id":script_id,
            "script_version":manifest["version"],
            "status":"waiting",
            "required_players":manifest["player_count"],
            "player_count":1,
            "host_player_id":host["id"],
            "stage_voter_keys": {host["id"]: voter_key},
            "created_at":datetime.now(timezone.utc).isoformat(),
            "players":[host],
            "exited_player_ids": [],
            "dm_status":"ready"
        }

        self._rooms[room["id"]] = room
        self.save(room["id"])
        return room

    def get(self,room_id:str)->dict|None:
        room = self._redis_store.get(room_id)
        if room is not None:
            self._rooms[room_id] = room
            return room

        room = self._mysql_store.get(room_id)
        if room is not None:
            self._rooms[room_id] = room
            self._redis_store.save(room)
            return room

        return None

    def join(self,room_id:str,name:str, *, voter_key: str | None = None)->dict|None:
        def take_seat(room: dict) -> dict:
            if room["status"]!="waiting":
                raise ValueError("当前房间不能加入")
            if room["player_count"]>=room["required_players"]:
                raise ValueError("房间人数已满")
            player={
                "id":uuid4().hex[:8].upper(),
                "name":name,
                "is_host":False,
                "character_id":None,
                "clue_ids":[],
            }

            room["players"].append(player)
            room.setdefault("stage_voter_keys", {})[player["id"]] = voter_key
            room["player_count"]+=1
            return player

        updated = self.mutate(room_id, take_seat)
        return None if updated is None else updated[1]

    def list_players(self,room_id:str)->list[dict]|None:
        room=self.get(room_id)

        if room is None:
            return None

        return room["players"]

    def assign_character(
            self,
            room_id:str,
            player_id:str,
            character_id:str,
    )->dict|None:
        def claim_character(room: dict) -> dict | None:
            player = next(
                (item for item in room["players"] if item["id"] == player_id),
                None,
            )
            if player is None:
                return None
            if any(
                item["id"] != player_id
                and item.get("character_id") == character_id
                for item in room["players"]
            ):
                raise ValueError("该角色已被其他玩家占用")

            player["character_id"] = character_id
            return player

        updated = self.mutate(room_id, claim_character)
        return None if updated is None else updated[1]

    def start(self,room_id:str)->dict|None:
        def activate(room: dict) -> dict:
            if room["status"]!="waiting":
                raise ValueError("当前房间不是等待状态")

            if room["player_count"]!=room["required_players"]:
                raise ValueError(f"需要正好{room['required_players']}名玩家才能开始")

            room["status"]="playing"
            room["dm_status"]="running"
            return room

        updated = self.mutate(room_id, activate)
        return None if updated is None else updated[0]

    def list_waiting(self)->list[dict]:
        return self._redis_store.list_waiting_indexed()

    def list_waiting_public(self) -> list[dict]:
        """Return the compact lobby projection with a two-second cache."""
        cached = self._redis_store.get_lobby_cache()
        if cached is not None:
            return cached

        result = []
        for room in self.list_waiting():
            host = next(
                (
                    player
                    for player in room.get("players", [])
                    if player.get("id") == room.get("host_player_id")
                ),
                None,
            )
            result.append({
                "id": room["id"],
                "script_id": room["script_id"],
                "script_version": room["script_version"],
                "status": room["status"],
                "required_players": room["required_players"],
                "player_count": room["player_count"],
                "dm_status": room.get("dm_status", "ready"),
                "host_name": host.get("name") if host else "未知房主",
                "created_at": room["created_at"],
            })

        self._redis_store.set_lobby_cache(result)
        return result

    def _list_rooms(self) -> list[dict]:
        with timed("storage", "redis.list_all"):
            rooms = self._redis_store.list_all()
        redis_room_ids = {room.get("id") for room in rooms}
        with timed("storage", "mysql.list_room_ids"):
            mysql_room_ids = self._mysql_store.list_room_ids()
        missing_room_ids = [
            room_id
            for room_id in mysql_room_ids
            if room_id not in redis_room_ids
        ]
        with timed("storage", "mysql.get_many"):
            missing_rooms = self._mysql_store.get_many(missing_room_ids)
        for room in missing_rooms:
            self._redis_store.save(room)
            rooms.append(room)
        self._rooms.update({room["id"]: room for room in rooms})
        return rooms

    def list_admin_rooms(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Read an indexed, bounded operations page from MySQL.

        Active snapshots and archives are individually ordered/indexed.  The
        newest ``limit`` rows from each side are sufficient to produce the
        newest combined ``limit`` rows.
        """
        if status not in {None, "waiting", "playing", "active", "ended"}:
            raise ValueError("无效的房间状态")
        limit = max(1, min(int(limit), 200))
        active = self._mysql_store.list_recent(status=status, limit=limit)
        archived = (
            self._mysql_store.list_archives(limit=limit)
            if status in {None, "ended"}
            else []
        )
        unique_rooms = {
            room.get("id"): room
            for room in [*active, *archived]
            if room.get("id")
        }
        return sorted(
            unique_rooms.values(),
            key=lambda room: room.get("_storage_updated_at", ""),
            reverse=True,
        )[:limit]

    def admin_overview_counts(self) -> dict[str, Any]:
        status_counts = self._mysql_store.count_by_status()
        for status, total in self._mysql_store.count_archives_by_status().items():
            status_counts[status] = status_counts.get(status, 0) + total

        by_script: dict[str, dict[str, Any]] = {}
        rows = [
            *self._mysql_store.count_by_script_status(),
            *self._mysql_store.count_archives_by_script_status(),
        ]
        for row in rows:
            script_id = row.get("script_id")
            if not script_id:
                continue
            status = row.get("room_status") or "ended"
            entry = by_script.setdefault(
                script_id,
                {
                    "script_id": script_id,
                    "total": 0,
                    "waiting": 0,
                    "playing": 0,
                    "ended": 0,
                },
            )
            total = int(row.get("total", 0))
            entry["total"] += total
            entry[status] = entry.get(status, 0) + total

        return {
            "total_rooms": sum(status_counts.values()),
            "status_counts": status_counts,
            "script_counts": sorted(
                by_script.values(),
                key=lambda entry: (-entry["total"], entry["script_id"]),
            ),
        }

    def mark_player_exited(self, room_id: str, player_id: str) -> dict:
        room = self.get(room_id)

        if room is None:
            raise FileNotFoundError("房间不存在")

        player_ids = {
            player.get("id")
            for player in room.get("players", [])
            if player.get("id")
        }
        if player_id not in player_ids:
            raise ValueError("玩家不在这个房间中")

        exited_player_ids = room.setdefault("exited_player_ids", [])
        if player_id not in exited_player_ids:
            exited_player_ids.append(player_id)

        remaining_players = len(player_ids.difference(exited_player_ids))
        self.save(room_id)
        return {
            "room_id": room_id,
            "player_id": player_id,
            "destroyed": remaining_players == 0,
            "remaining_players": remaining_players,
        }

    def remove_waiting_player(self, room_id: str, player_id: str) -> dict:
        """Remove a disconnected player from a room that has not started.

        Waiting-room membership is presence state, not game history. Once a
        player leaves before the game starts, remove the player from the
        snapshot so Redis/MySQL and the lobby immediately show a free seat.
        The host owns the room; when the host leaves, the whole waiting room
        is marked for destruction by the route layer.
        """
        room = self.get(room_id)
        if room is None:
            raise FileNotFoundError("房间不存在")
        if room.get("status") != "waiting":
            return {
                "room_id": room_id,
                "removed": False,
                "destroyed": False,
                "remaining_players": room.get("player_count", 0),
                "player_id": player_id,
            }

        players = room.get("players", [])
        player = next((item for item in players if item.get("id") == player_id), None)
        if player is None:
            return {
                "room_id": room_id,
                "removed": False,
                "destroyed": False,
                "remaining_players": room.get("player_count", 0),
                "player_id": player_id,
            }

        if player.get("is_host"):
            return {
                "room_id": room_id,
                "removed": True,
                "destroyed": True,
                "remaining_players": 0,
                "player_id": player_id,
            }

        room["players"] = [item for item in players if item.get("id") != player_id]
        room.get("stage_voter_keys", {}).pop(player_id, None)
        room["player_count"] = len(room["players"])
        self.save(room_id)
        return {
            "room_id": room_id,
            "removed": True,
            "destroyed": False,
            "remaining_players": room["player_count"],
            "player_id": player_id,
        }

    def destroy(
        self,
        room_id: str,
        *,
        archive: bool = False,
        reason: str = "room_destroyed",
    ) -> dict | None:
        room = self.get(room_id)
        if room is not None and archive:
            room["status"] = "ended"
            room["ended_at"] = datetime.now(timezone.utc).isoformat()
            room["end_reason"] = reason
            room.setdefault("event_history", []).append({
                "id": uuid4().hex,
                "sequence": len(room["event_history"]) + 1,
                "event_type": "ROOM_AUTO_ENDED",
                "room_id": room_id,
                "script_id": room.get("script_id"),
                "script_version": room.get("script_version"),
                "stage_id": room.get("game", {}).get("stage_id"),
                "actor_player_id": None,
                "target_player_id": None,
                "visibility": "admin",
                "payload": {"reason": reason},
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            self._mysql_store.archive(room, reason)

        self._rooms.pop(room_id, None)
        self._redis_store.delete(room_id)
        self._mysql_store.delete(room_id)
        return room

    def get_archived(self, room_id: str) -> dict | None:
        return self._mysql_store.get_archive(room_id)

    def list_archived(self) -> list[dict]:
        return self._mysql_store.list_archives()

    def delete_archived(self, room_id: str) -> None:
        self._mysql_store.delete_archive(room_id)
