import asyncio
import logging
from datetime import datetime, timezone

from app.application.agent.service import DMAgentService
from app.application.messaging.dm import DMService
from app.application.game.service import GameService
from app.application.game.stage_poll import public_poll
from app.schemas.clue import CluePublic
from app.interfaces.ports import (
    EventPublisherPort,
    RoomExecutionLockPort,
    RoomRepositoryPort,
    ScriptBundlePort,
)


logger = logging.getLogger(__name__)
ANNOUNCEMENT_TIMEOUT = 18


def fallback_announcement(state: dict) -> str:
    stage = state.get("stage_id")
    if stage == "ending":
        ending = state.get("ending") or {}
        return ending.get("narrative") or "本局已结束，请查看复盘中的票数、真相和角色结局。"
    return {
        "intro": "自我介绍阶段开始。请依次介绍公开身份，把角色秘密留给自己。",
        "investigation": "搜证阶段开始。请选择地点和物品搜查，也可以向主持人提交推理。",
        "discussion": "讨论阶段开始。请对照线索和时间线，交流各自的推理。",
        "voting": "最终投票已开放。请根据证据作出选择，每人只能投一次。",
    }.get(stage, state.get("stage_description") or "请查看当前阶段的任务。")


class GameOrchestratorService:
    def __init__(
        self,
        room_repository: RoomRepositoryPort,
        bundle_loader: ScriptBundlePort,
        game_service: GameService,
        dm_agent_service: DMAgentService,
        dm_service: DMService,
        connection_manager: EventPublisherPort,
        execution_lock: RoomExecutionLockPort,
    ):
        self.room_repository = room_repository
        self.bundle_loader = bundle_loader
        self.game_service = game_service
        self.dm_agent_service = dm_agent_service
        self.dm_service = dm_service
        self.connection_manager = connection_manager
        self.execution_lock = execution_lock
        self.tasks: dict[str, asyncio.Task] = {}
        self.timer_changes: dict[str, asyncio.Event] = {}
        self.announcement_tasks: set[asyncio.Task] = set()
        self.announcement_locks: dict[str, asyncio.Lock] = {}

    def start(self, room_id: str, *, announce_start: bool = True) -> None:
        previous_task = self.tasks.get(room_id)
        if previous_task and not previous_task.done():
            previous_task.cancel()

        changed = self.timer_changes[room_id] = asyncio.Event()
        task = asyncio.create_task(
            self._run_room(room_id, changed, announce_start),
            name=f"game-orchestrator:{room_id}",
        )
        self.tasks[room_id] = task
        task.add_done_callback(
            lambda completed, current_room_id=room_id: self._forget_task(
                current_room_id,
                completed,
            )
        )

    def timer_changed(self, room_id: str) -> None:
        task = self.tasks.get(room_id)
        if task and not task.done():
            self.timer_changes[room_id].set()
        else:
            self.start(room_id, announce_start=False)

    def stop(self, room_id: str) -> None:
        self.timer_changes.pop(room_id, None)
        task = self.tasks.pop(room_id, None)
        if task and not task.done():
            task.cancel()

        prefix = f"stage-announcement:{room_id}:"
        for announcement in list(self.announcement_tasks):
            if announcement.get_name().startswith(prefix) and not announcement.done():
                announcement.cancel()

        self.announcement_locks.pop(room_id, None)

    def _forget_task(self, room_id: str, task: asyncio.Task) -> None:
        if self.tasks.get(room_id) is task:
            self.tasks.pop(room_id, None)
            self.timer_changes.pop(room_id, None)

    def _queue_announcement(self, room_id: str, event_type: str) -> None:
        task = asyncio.create_task(
            self._announce_stage(room_id, event_type),
            name=f"stage-announcement:{room_id}:{event_type}",
        )
        self.announcement_tasks.add(task)
        task.add_done_callback(self.announcement_tasks.discard)

    def _get_stage(self, room: dict) -> dict:
        bundle = self.bundle_loader.load(
            room["script_id"],
            room["script_version"],
        )
        stage_id = room.get("game", {}).get("stage_id")
        return next(
            (
                stage
                for stage in bundle.get("stages", [])
                if stage.get("id") == stage_id
            ),
            {},
        )

    async def _publish_message(self, room_id: str, content: str) -> None:
        message = self.dm_service.send_public(
            room_id=room_id,
            content=content,
        )
        await self.connection_manager.broadcast_room(
            room_id=room_id,
            event={
                "type": "PUBLIC_MESSAGE",
                "message": message,
            },
        )
        self.room_repository.record_event(
            room_id,
            "PUBLIC_MESSAGE",
            payload={"message_id": message.get("id"), "content": content},
            visibility="public",
        )

    async def _release_initial_clues(self, room_id: str) -> None:
        released = self.game_service.release_initial_clues(room_id)
        for item in released:
            clue = item["clue"]
            clue_id = item["clue_id"]
            if item.get("target") == "all":
                message = self.dm_service.send_public(
                    room_id=room_id,
                    content=(
                        f"The host places a clue before everyone: “{clue.get('title', 'Untitled Clue')}.” "
                        f"{clue.get('content', '')}"
                    ),
                    clue_ids=[clue_id],
                )
                await self.connection_manager.broadcast_room(
                    room_id=room_id,
                    event={
                        "type": "PUBLIC_MESSAGE",
                        "message": message,
                        "clue": CluePublic.model_validate({**clue, "visibility": "public"}).model_dump(),
                    },
                )
                self.room_repository.record_event(
                    room_id,
                    "CLUE_RELEASED",
                    payload={"clue_id": clue_id, "target": "all"},
                    visibility="public",
                )
                continue

            message = self.dm_service.send_private(
                room_id=room_id,
                player_id=item["player_id"],
                content=(
                    f"The host hands you a clue before the search: “{clue.get('title', 'Untitled Clue')}.” "
                    f"{clue.get('content', '')}"
                ),
                clue_ids=[clue_id],
            )
            await self.connection_manager.send_to_player(
                room_id=room_id,
                player_id=item["player_id"],
                event={
                    "type": "PRIVATE_MESSAGE",
                    "message": message,
                },
            )
            self.room_repository.record_event(
                room_id,
                "CLUE_RELEASED",
                target_player_id=item["player_id"],
                payload={"clue_id": clue_id, "target": "player"},
            )

    async def _announce_stage(self, room_id: str, event_type: str) -> None:
        lock = self.announcement_locks.setdefault(room_id, asyncio.Lock())

        async with lock:
            room = self.room_repository.get(room_id)
            if room is None or room.get("status") != "playing":
                return

            state = self.game_service.get_public_state(room_id)
            stage_id = state.get("stage_id")

            fallback = False
            try:
                result = await asyncio.wait_for(asyncio.to_thread(
                    self.dm_agent_service.handle_public_event,
                    room_id=room_id, event_type=event_type, event_payload=state,
                ), timeout=ANNOUNCEMENT_TIMEOUT)
                content = result.content.strip()
                if not content:
                    raise ValueError("empty stage announcement")
            except Exception:
                logger.exception("Using stage instructions for room %s, stage %s", room_id, stage_id)
                content = fallback_announcement(state)
                fallback = True

            current_room = self.room_repository.get(room_id)
            if (
                current_room is None
                or current_room.get("status") != "playing"
                or current_room.get("game", {}).get("stage_id") != stage_id
                or current_room["game"].get("stage_started_at") != state.get("stage_started_at")
            ):
                return

            if stage_id == "voting":
                def open_vote(fresh):
                    game = fresh.get("game", {})
                    if game.get("stage_started_at") != state.get("stage_started_at") or game.get("stage_id") != "voting":
                        return False
                    game["vote_open"] = True
                    return True
                updated = self.room_repository.mutate(room_id, open_vote)
                if not updated or not updated[1]:
                    return

            self.room_repository.record_event(
                room_id,
                "STAGE_ANNOUNCEMENT",
                payload={"stage_id": stage_id, "event_type": event_type, "fallback": fallback},
                visibility="public",
            )

            await self._publish_message(room_id, content)

            if stage_id == "voting":
                await self.connection_manager.broadcast_room(
                    room_id=room_id,
                    event={
                        "type": "VOTE_OPENED",
                        "game": self.game_service.get_public_state(room_id),
                    },
                )

            if stage_id == "ending":
                self.game_service.finish(room_id)
                await self.connection_manager.broadcast_room(
                    room_id=room_id,
                    event={
                        "type": "GAME_ENDED",
                        "game": self.game_service.get_public_state(room_id),
                    },
                )

    async def _broadcast_stage_changed(self, room_id: str) -> None:
        await self.connection_manager.broadcast_room(
            room_id=room_id,
            event={
                "type": "STAGE_CHANGED",
                "game": self.game_service.get_public_state(room_id),
            },
        )

    async def _run_room(self, room_id: str, changed: asyncio.Event, announce_start: bool) -> None:
        try:
            if announce_start:
                self._queue_announcement(room_id, "game_started")

            while True:
                changed.clear()
                room = self.room_repository.get(room_id)
                if room is None or room.get("status") != "playing":
                    return

                stage = self._get_stage(room)
                game = room.get("game", {})
                deadline_text = game.get("stage_deadline")

                if stage.get("manual_transition", False) or not deadline_text:
                    return

                deadline = datetime.fromisoformat(deadline_text)
                now = datetime.now(timezone.utc)
                poll = public_poll(room, now)
                wake_at = deadline
                if poll and poll["status"] == "open":
                    wake_at = min(deadline, datetime.fromisoformat(poll["expires_at"]))
                if wake_at > now:
                    try:
                        await asyncio.wait_for(changed.wait(), timeout=(wake_at - now).total_seconds())
                        continue
                    except asyncio.TimeoutError:
                        if wake_at < deadline:
                            state = self.game_service.get_public_state(room_id)
                            current = state.get("stage_poll") or {}
                            if current.get("id") == poll["id"] and current.get("status") == "expired":
                                await self.connection_manager.broadcast_room(
                                    room_id=room_id, event={"type": "STAGE_POLL_UPDATED", "game": state},
                                )
                            continue

                lock_token = await asyncio.to_thread(
                    self.execution_lock.acquire,
                    room_id,
                    "stage-advance",
                    60,
                )
                if lock_token is None:
                    await asyncio.sleep(1)
                    continue

                try:
                    current_room = self.room_repository.get(room_id)
                    if (
                        current_room is None
                        or current_room.get("status") != "playing"
                    ):
                        return
                    previous_stage_id = current_room.get("game", {}).get("stage_id")
                    next_game = self.game_service.refresh_stage(room_id)
                finally:
                    await asyncio.to_thread(
                        self.execution_lock.release,
                        room_id,
                        "stage-advance",
                        lock_token,
                    )

                if next_game.get("stage_id") == previous_stage_id:
                    continue

                self.room_repository.record_event(
                    room_id,
                    "STAGE_CHANGED",
                    payload={
                        "previous_stage_id": previous_stage_id,
                        "stage_id": next_game.get("stage_id"),
                    },
                    visibility="public",
                )

                if next_game.get("stage_id") == "ending":
                    ending = self.game_service.resolve_ending(room_id)
                    self.room_repository.record_event(
                        room_id,
                        "GAME_ENDED",
                        payload={
                            "ending_id": ending.get("id"),
                            "title": ending.get("title"),
                            "vote_counts": ending.get("vote_counts", {}),
                            "total_votes": ending.get("total_votes", 0),
                        },
                        visibility="public",
                    )

                await self._broadcast_stage_changed(room_id)
                if next_game.get("stage_id") == "investigation":
                    await self._release_initial_clues(room_id)
                self._queue_announcement(room_id, "stage_changed")

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Game orchestrator failed for room %s", room_id)
