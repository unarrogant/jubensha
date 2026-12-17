"""A slow AI answer must not block voice signalling, ping or reconnect."""

import asyncio
import logging
from time import monotonic

from pydantic import ValidationError

from app.api.room.events import push_private_message
from app.api.room.runtime import dm_agent_service, message_service, room_repository
from app.infrastructure.realtime.manager import connection_manager
from app.schemas.message import PlayerPrivateMessageCreate

logger = logging.getLogger(__name__)
_pending: dict[tuple[str, str, str], asyncio.Task] = {}
PRIVATE_TIMEOUT = 35


def question_pending(room: dict, player_id: str) -> bool:
    return (room["id"], player_id, room.get("game", {}).get("stage_started_at")) in _pending


def _same_stage(room_id, started):
    room = room_repository.get(room_id)
    return (
        room
        and room.get("status") == "playing"
        and room.get("game", {}).get("stage_started_at") == started
    )


async def _error(room_id, player_id, message):
    await connection_manager.send_to_player(
        room_id,
        player_id,
        {
            "type": "ERROR",
            "message": message,
            "retry_question": True,
        },
    )


async def _answer(room_id: str, player_id: str, content: str, stage_started_at: str) -> None:
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                dm_agent_service.handle_player_message,
                room_id=room_id,
                player_id=player_id,
                content=content,
                stage_started_at=stage_started_at,
                tool_deadline=monotonic() + PRIVATE_TIMEOUT,
            ),
            timeout=PRIVATE_TIMEOUT,
        )
        if not _same_stage(room_id, stage_started_at):
            return
        if not result.content.strip():
            raise ValueError("empty AI answer")
        await push_private_message(room_id, player_id, result.content, result.clue_ids, reply=True)
    except Exception:
        logger.exception("Private answer failed in room %s", room_id)
        if _same_stage(room_id, stage_started_at):
            await _error(room_id, player_id, "主持人暂时无法回复，请稍后重试。")
    finally:
        _pending.pop((room_id, player_id, stage_started_at), None)


async def submit_question(room_id: str, player_id: str, content: str) -> None:
    try:
        room = room_repository.get(room_id)
        started = (room or {}).get("game", {}).get("stage_started_at")
        if not started:
            raise ValueError("游戏尚未开始")
        key = (room_id, player_id, started)
        if key in _pending:
            return await _error(room_id, player_id, "主持人正在回答上一条问题，请稍候。")
        request = PlayerPrivateMessageCreate(player_id=player_id, content=content)
        if not message_service.is_player_message(request.content):
            raise ValueError("请输入你想询问主持人的内容。")
        message = message_service.send_player_message(room_id, player_id, request.content)
        room_repository.record_event(
            room_id,
            "PLAYER_MESSAGE",
            actor_player_id=player_id,
            payload={
                "message_id": message["id"],
                "content": request.content,
                "channel": "PRIVATE_MESSAGE",
            },
        )
    except ValidationError:
        return await _error(room_id, player_id, "消息不能为空，且不能超过 1000 个字符。")
    except (FileNotFoundError, ValueError) as error:
        return await _error(room_id, player_id, str(error))
    except Exception:
        logger.exception("Could not save question in room %s", room_id)
        return await _error(room_id, player_id, "问题未能保存，请稍后重试。")
    _pending[key] = asyncio.create_task(_answer(room_id, player_id, request.content, started))
    await connection_manager.send_to_player(
        room_id, player_id, {"type": "CHAT_MESSAGE", "message": message}
    )
