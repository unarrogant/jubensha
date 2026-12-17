from datetime import datetime, timezone
from uuid import uuid4

from app.interfaces.ports import RoomRepositoryPort


class DMService:
    def __init__(
        self,
        room_repository: RoomRepositoryPort,
    ):
        self.room_repository = room_repository

    def _get_room(self, room_id: str) -> dict:
        room = self.room_repository.get(room_id)

        if room is None:
            raise FileNotFoundError("房间不存在")

        if room["status"] != "playing":
            raise ValueError("游戏尚未开始")

        return room

    @staticmethod
    def _get_player(
        room: dict,
        player_id: str,
    ) -> dict:
        for player in room["players"]:
            if player["id"] == player_id:
                return player

        raise ValueError("玩家不在这个房间中")

    @staticmethod
    def _new_message(
        channel: str,
        content: str,
        clue_ids: list[str] | None = None,
    ) -> dict:
        message = {
            "id": uuid4().hex,
            "type": "DM_MESSAGE",
            "channel": channel,
            "content": content.strip(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        if clue_ids:
            message["clue_ids"] = list(clue_ids or [])

        return message

    def _append(self, room_id: str, message: dict, player_id: str | None = None) -> dict:
        if not message["content"]:
            raise ValueError("消息不能为空")

        def append(room):
            if room["status"] != "playing":
                raise ValueError("游戏尚未开始")
            if player_id is None:
                room.setdefault("messages", []).append(message)
            else:
                player = self._get_player(room, player_id)
                player.setdefault("private_messages", []).append(message)

        if self.room_repository.mutate(room_id, append) is None:
            raise FileNotFoundError("房间不存在")
        return message

    def send_public(self, room_id: str, content: str, clue_ids: list[str] | None = None) -> dict:
        return self._append(room_id, self._new_message("PUBLIC_MESSAGE", content, clue_ids))

    def send_private(
        self,
        room_id: str,
        player_id: str,
        content: str,
        clue_ids: list[str] | None = None,
        *,
        reply: bool = False,
    ) -> dict:
        message = self._new_message("PRIVATE_MESSAGE", content, clue_ids)
        if reply:
            message["reply"] = True
        return self._append(room_id, message, player_id)

    def list_private_message(
        self,
        room_id: str,
        player_id: str,
    ) -> list[dict]:
        room = self._get_room(room_id)
        player = self._get_player(room, player_id)

        return player.get(
            "private_messages",
            [],
        )
