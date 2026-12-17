import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any


class RoomUpdateConflict(RuntimeError):
    """房间快照在有限次重试内一直被别人改写。"""


class RedisRoomStore:
    """Realtime room snapshots backed by Redis JSON values."""

    PREFIX = "script-kill:room:"
    WAITING_INDEX_KEY = "script-kill:lobby:waiting"
    LOBBY_CACHE_KEY = "script-kill:lobby:response:v1"
    LOBBY_CACHE_TTL_SECONDS = 2
    LOBBY_RESULT_LIMIT = 50

    # Keys per SCAN round trip.
    SCAN_COUNT = 1000

    # 一次读-改-写最多重读几次快照；超过就交给调用方重试，不无限自旋。
    # 全员同时抢同一条线索时，最后提交的人要等前面所有人都提交完。
    CAS_ATTEMPTS = 32

    def __init__(self, redis_url: str):
        try:
            import redis
        except ImportError as error:
            raise RuntimeError(
                "启用 Redis 前请安装 redis Python 客户端"
            ) from error

        self._watch_error = redis.WatchError
        self._client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
        )
        try:
            self._client.ping()
        except redis.RedisError as error:
            raise RuntimeError(
                "Redis 连接失败，请检查 REDIS_URL 和 Redis 服务状态"
            ) from error

    def _key(self, room_id: str) -> str:
        return f"{self.PREFIX}{room_id}"

    @staticmethod
    def _is_waiting_joinable(room: dict[str, Any]) -> bool:
        return (
            room.get("status") == "waiting"
            and int(room.get("player_count", 0))
            < int(room.get("required_players", 0))
        )

    @staticmethod
    def _lobby_score(room: dict[str, Any]) -> float:
        value = room.get("created_at")
        if isinstance(value, str) and value:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.timestamp()
            except ValueError:
                pass
        return 0.0

    @classmethod
    def _lobby_fingerprint(cls, room: dict[str, Any]) -> tuple[Any, ...] | None:
        if not cls._is_waiting_joinable(room):
            return None
        host = next(
            (
                player.get("name")
                for player in room.get("players", [])
                if player.get("id") == room.get("host_player_id")
            ),
            None,
        )
        return (
            room.get("id"),
            room.get("script_id"),
            room.get("script_version"),
            room.get("player_count"),
            room.get("required_players"),
            host,
            room.get("created_at"),
        )

    def _queue_lobby_membership(self, pipe: Any, room: dict[str, Any]) -> None:
        room_id = room.get("id")
        if not room_id:
            return
        if self._is_waiting_joinable(room):
            pipe.zadd(
                self.WAITING_INDEX_KEY,
                {room_id: self._lobby_score(room)},
            )
        else:
            pipe.zrem(self.WAITING_INDEX_KEY, room_id)

    def save(self, room: dict[str, Any]) -> None:
        with self._client.pipeline(transaction=True) as pipe:
            pipe.set(
                self._key(room["id"]),
                json.dumps(room, ensure_ascii=False, default=str),
            )
            self._queue_lobby_membership(pipe, room)
            pipe.delete(self.LOBBY_CACHE_KEY)
            pipe.execute()

    def get(self, room_id: str) -> dict[str, Any] | None:
        value = self._client.get(self._key(room_id))
        return json.loads(value) if value else None

    def update(
        self,
        room_id: str,
        mutate: Callable[[dict[str, Any]], Any],
    ) -> tuple[dict[str, Any], Any] | None:
        """Atomically check-and-set one room snapshot.

        Redis is the concurrency authority for room state. WATCH/MULTI/EXEC
        aborts the commit when somebody else wrote the snapshot after our read,
        so ``mutate`` re-runs its check against the new state instead of
        overwriting it. Unlike an in-process lock this also holds across
        worker processes. ``mutate`` may raise to reject the command; nothing
        is written in that case.
        """
        key = self._key(room_id)
        with self._client.pipeline() as pipe:
            for _ in range(self.CAS_ATTEMPTS):
                try:
                    pipe.watch(key)
                    value = pipe.get(key)
                    if not value:
                        return None
                    room = json.loads(value)
                    previous_lobby = self._lobby_fingerprint(room)
                    result = mutate(room)
                    room["revision"] = int(room.get("revision", 0)) + 1
                    pipe.multi()
                    pipe.set(
                        key,
                        json.dumps(room, ensure_ascii=False, default=str),
                    )
                    self._queue_lobby_membership(pipe, room)
                    if previous_lobby != self._lobby_fingerprint(room):
                        pipe.delete(self.LOBBY_CACHE_KEY)
                    pipe.execute()
                    return room, result
                except self._watch_error:
                    continue

        raise RoomUpdateConflict(f"房间 {room_id} 并发写入冲突，请重试")

    def list_all(self) -> list[dict[str, Any]]:
        # COUNT is only a server-side hint, but the default of 10 turns this
        # scan into one round trip per ten keys. The LangGraph checkpoint keys
        # in the same database make that hundreds of trips.
        keys = self._client.scan_iter(match=f"{self.PREFIX}*", count=self.SCAN_COUNT)
        values = self._client.mget(list(keys))
        return [json.loads(value) for value in values if value]

    def rebuild_waiting_index(self, rooms: list[dict[str, Any]]) -> None:
        """Reconcile known rooms in the derived index after a restart.

        Do not delete the whole ZSET: another worker may create a room between
        this process reading snapshots and committing the reconciliation.
        Missing room keys are removed lazily by ``list_waiting_indexed``.
        """
        with self._client.pipeline(transaction=True) as pipe:
            for room in rooms:
                self._queue_lobby_membership(pipe, room)
            pipe.delete(self.LOBBY_CACHE_KEY)
            pipe.execute()

    def list_waiting_indexed(
        self,
        *,
        limit: int = LOBBY_RESULT_LIMIT,
    ) -> list[dict[str, Any]]:
        """Read only the newest joinable rooms instead of scanning all rooms."""
        limit = max(1, min(int(limit), self.LOBBY_RESULT_LIMIT))
        rooms: list[dict[str, Any]] = []
        stale_ids: list[str] = []
        batch_size = max(limit * 2, 20)
        offset = 0
        # The ZSET is derived data. Inspect a bounded surplus so an older
        # deployment with stale members heals itself without falling back to
        # a full key-space SCAN.
        max_candidates = max(limit * 10, 200)
        while len(rooms) < limit and offset < max_candidates:
            room_ids = self._client.zrevrange(
                self.WAITING_INDEX_KEY,
                offset,
                offset + batch_size - 1,
            )
            if not room_ids:
                break
            values = self._client.mget(
                [self._key(room_id) for room_id in room_ids]
            )
            for room_id, value in zip(room_ids, values):
                if not value:
                    stale_ids.append(room_id)
                    continue
                room = json.loads(value)
                if not self._is_waiting_joinable(room):
                    stale_ids.append(room_id)
                    continue
                rooms.append(room)
                if len(rooms) >= limit:
                    break
            offset += len(room_ids)
            if len(room_ids) < batch_size:
                break

        if stale_ids:
            self._client.zrem(self.WAITING_INDEX_KEY, *stale_ids)
        return rooms

    def get_lobby_cache(self) -> list[dict[str, Any]] | None:
        value = self._client.get(self.LOBBY_CACHE_KEY)
        if not value:
            return None
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            self._client.delete(self.LOBBY_CACHE_KEY)
            return None
        return payload if isinstance(payload, list) else None

    def set_lobby_cache(self, rooms: list[dict[str, Any]]) -> None:
        self._client.set(
            self.LOBBY_CACHE_KEY,
            json.dumps(rooms, ensure_ascii=False, default=str),
            ex=self.LOBBY_CACHE_TTL_SECONDS,
        )

    def delete(self, room_id: str) -> None:
        with self._client.pipeline(transaction=True) as pipe:
            pipe.delete(self._key(room_id))
            pipe.zrem(self.WAITING_INDEX_KEY, room_id)
            pipe.delete(self.LOBBY_CACHE_KEY)
            pipe.execute()

    def ping(self) -> bool:
        return bool(self._client.ping())
