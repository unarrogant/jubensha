import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.api.room.events import broadcast_lobby
from app.api.room.runtime import game_orchestrator_service, room_repository
from app.infrastructure.realtime.manager import connection_manager

EMPTY_ROOM_GRACE_SECONDS = 60
WAITING_PLAYER_GRACE_SECONDS = 5
logger = logging.getLogger(__name__)
_empty_room_cleanup_tasks: dict[str, asyncio.Task] = {}
_waiting_player_cleanup_tasks: dict[tuple[str, str], asyncio.Task] = {}


def cancel_empty_room_cleanup(room_id: str) -> None:
    task = _empty_room_cleanup_tasks.pop(room_id, None)
    if task and not task.done():
        task.cancel()


def cancel_waiting_player_cleanup(room_id: str, player_id: str) -> None:
    task = _waiting_player_cleanup_tasks.pop((room_id, player_id), None)
    if task and not task.done():
        task.cancel()


def schedule_waiting_player_cleanup(room_id: str, player_id: str) -> None:
    cancel_waiting_player_cleanup(room_id, player_id)

    async def cleanup() -> None:
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(WAITING_PLAYER_GRACE_SECONDS)

            online_players = connection_manager.get_player_ids(room_id)
            if not online_players or player_id in online_players:
                return

            room = room_repository.get(room_id)
            if room is None or room.get("status") != "waiting":
                return

            removal = room_repository.remove_waiting_player(room_id, player_id)
            if removal.get("destroyed"):
                game_orchestrator_service.stop(room_id)
                connection_manager.remove_room(room_id)
                room_repository.destroy(room_id)
                return

            if removal.get("removed"):
                room_repository.record_event(
                    room_id,
                    "PLAYER_DISCONNECTED",
                    actor_player_id=player_id,
                    payload={"remaining_players": removal.get("remaining_players", 0)},
                )
                updated_room = room_repository.get(room_id)
                if updated_room is not None:
                    await broadcast_lobby(updated_room)
        except asyncio.CancelledError:
            return
        finally:
            key = (room_id, player_id)
            if _waiting_player_cleanup_tasks.get(key) is current_task:
                _waiting_player_cleanup_tasks.pop(key, None)

    _waiting_player_cleanup_tasks[(room_id, player_id)] = asyncio.create_task(
        cleanup(),
        name=f"waiting-player-cleanup:{room_id}:{player_id}",
    )


def schedule_empty_room_cleanup(room_id: str) -> None:
    if connection_manager.get_player_ids(room_id):
        return

    for pending_room_id, player_id in tuple(_waiting_player_cleanup_tasks):
        if pending_room_id == room_id:
            cancel_waiting_player_cleanup(room_id, player_id)
    cancel_empty_room_cleanup(room_id)

    async def cleanup() -> None:
        current_task = asyncio.current_task()
        try:
            while True:
                await asyncio.sleep(EMPTY_ROOM_GRACE_SECONDS)

                # 宽限期内有人重连，保留房间及原有进度。
                if connection_manager.get_player_ids(room_id):
                    return

                try:
                    room = room_repository.get(room_id)
                    if room is None:
                        return

                    room_repository.destroy(
                        room_id,
                        archive=room.get("status") != "waiting",
                        reason="all_players_offline",
                    )
                except (RedisError, SQLAlchemyError):
                    logger.exception("房间 %s 离线清理失败，将在下一个宽限期后重试", room_id)
                    continue

                game_orchestrator_service.stop(room_id)
                connection_manager.remove_room(room_id)
                return
        except asyncio.CancelledError:
            return
        finally:
            if _empty_room_cleanup_tasks.get(room_id) is current_task:
                _empty_room_cleanup_tasks.pop(room_id, None)

    _empty_room_cleanup_tasks[room_id] = asyncio.create_task(
        cleanup(),
        name=f"empty-room-cleanup:{room_id}",
    )


@asynccontextmanager
async def room_cleanup_lifespan(_: FastAPI):
    connection_manager.on_room_empty = schedule_empty_room_cleanup
    try:
        for room_id in room_repository.restored_room_ids:
            schedule_empty_room_cleanup(room_id)
        yield
    finally:
        connection_manager.on_room_empty = None
        tasks = [*_empty_room_cleanup_tasks.values(), *_waiting_player_cleanup_tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        _empty_room_cleanup_tasks.clear()
        _waiting_player_cleanup_tasks.clear()
