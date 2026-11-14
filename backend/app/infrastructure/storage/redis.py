import json
from collections.abc import Callable
from typing import Any


class RoomUpdateConflict(RuntimeError):
    """房间快照在有限次重试内一直被别人改写。"""


class RedisRoomStore:
    """Realtime room snapshots backed by Redis JSON values."""

    PREFIX = "script-kill:room:"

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

    def save(self, room: dict[str, Any]) -> None:
        self._client.set(
            self._key(room["id"]),
            json.dumps(room, ensure_ascii=False, default=str),
        )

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
                    result = mutate(room)
                    room["revision"] = int(room.get("revision", 0)) + 1
                    pipe.multi()
                    pipe.set(
                        key,
                        json.dumps(room, ensure_ascii=False, default=str),
                    )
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

    def delete(self, room_id: str) -> None:
        self._client.delete(self._key(room_id))

    def ping(self) -> bool:
        return bool(self._client.ping())
