from datetime import datetime, timezone
from uuid import uuid4

from app.interfaces.ports import RoomRepositoryPort, ScriptBundlePort


class MessageService:
    def __init__(
        self,
        room_repository: RoomRepositoryPort,
        bundle_loader: ScriptBundlePort,
    ):
        self.room_repository = room_repository
        self.bundle_loader = bundle_loader

    @staticmethod
    def is_player_message(content: str) -> bool:
        """Validate that the player submitted non-empty chat content."""
        return bool(content and content.strip())

    @staticmethod
    def is_english_message(content: str) -> bool:
        """Compatibility alias retained for older callers.

        Chat is no longer restricted to English; player messages may be in
        Chinese or another language as long as they are not empty.
        """
        return MessageService.is_player_message(content)

    @staticmethod
    def _get_player(
        room: dict,
        player_id: str,
    ) -> dict:
        for player in room["players"]:
            if player["id"] == player_id:
                return player

        raise ValueError("玩家不在这个房间中")

    def _check_private_message_allowed(self, room: dict) -> None:
        game = room.get("game", {})
        stage_id = game.get("stage_id")

        if not stage_id:
            raise ValueError("游戏尚未开始")

        bundle = self.bundle_loader.load(
            room["script_id"],
            room["script_version"],
        )

        current_stage = None

        for stage in bundle["stages"]:
            if stage.get("id") == stage_id:
                current_stage = stage
                break

        if current_stage is None:
            raise ValueError(f"找不到当前阶段：{stage_id}")

        allowed_actions = current_stage.get(
            "allowed_actions",
            [],
        )

        if "private_character_query" not in allowed_actions:
            raise ValueError("当前阶段不允许私聊主持人")

    def send_player_message(
        self,
        room_id: str,
        player_id: str,
        content: str,
    ) -> dict:
        def append(room):
            if room["status"] != "playing":
                raise ValueError("游戏尚未开始")

            player = self._get_player(room, player_id)
            self._check_private_message_allowed(room)

            clean_content = content.strip()

            if not clean_content:
                raise ValueError("消息不能为空")

            message = {
                "id": uuid4().hex,
                "type": "PLAYER_PRIVATE_MESSAGE",
                "channel": "PRIVATE_MESSAGE",
                "player_id": player["id"],
                "player_name": player["name"],
                "content": clean_content,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }

            player.setdefault(
                "private_messages",
                [],
            ).append(message)
            return message

        updated = self.room_repository.mutate(room_id, append)
        if updated is None:
            raise FileNotFoundError("房间不存在")
        return updated[1]

    def list_messages(
        self,
        room_id: str,
        player_id: str,
    ) -> list[dict]:
        room = self.room_repository.get(room_id)

        if room is None:
            raise FileNotFoundError("房间不存在")

        player = self._get_player(room, player_id)

        all_messages = [
            *room.get("messages", []),
            *player.get("private_messages", []),
        ]

        return sorted(
            all_messages,
            key=lambda message: message.get(
                "created_at",
                "",
            ),
        )
