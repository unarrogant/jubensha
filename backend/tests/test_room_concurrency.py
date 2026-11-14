"""并发证明：同一个房间的读-改-写只能有一个赢家。

假管道用来确定性地制造写入冲突；真实 Redis / MySQL 上的抢座、抢线索、
重复投票用例在本地存储不可用时跳过。
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from redis import WatchError

from app.application.game.service import GameService
from app.application.investigation.service import InvestigationService
from app.config import get_storage_config
from app.infrastructure.repositories.room import RoomRepository
from app.infrastructure.storage.mysql import MysqlRoomStore
from app.infrastructure.storage.redis import RedisRoomStore, RoomUpdateConflict

ROOM_KEY = "script-kill:room:RACE"


class FakePipeline:
    """WATCH/MULTI/EXEC stand-in that can lose the commit on demand."""

    def __init__(self, data, conflicts, compete):
        self._data = data
        self._conflicts = conflicts
        self._compete = compete
        self._key = None
        self._buffered = []
        self.executes = 0

    def watch(self, key):
        self._key = key

    def get(self, key):
        return self._data.get(key)

    def multi(self):
        self._buffered = []

    def set(self, key, value):
        self._buffered.append((key, value))

    def execute(self):
        self.executes += 1
        if self.executes <= self._conflicts:
            self._compete(self._data, self._key)
            raise WatchError("simulated competing writer")
        self._data.update(self._buffered)
        return [True] * len(self._buffered)

    def reset(self):
        self._buffered = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.reset()


class FakeClient:
    def __init__(self, data, conflicts, compete):
        self.data = data
        self.pipe = FakePipeline(data, conflicts, compete)

    def pipeline(self):
        return self.pipe


def make_store(room, *, conflicts=0, compete=None):
    data = {ROOM_KEY: json.dumps(room)}
    store = RedisRoomStore.__new__(RedisRoomStore)
    store._client = FakeClient(data, conflicts, compete or (lambda *_: None))
    store._watch_error = WatchError
    return store, data


def take_seat(room):
    if room["player_count"] >= room["required_players"]:
        raise ValueError("房间人数已满")
    room["players"].append({"id": f"P{room['player_count']}"})
    room["player_count"] += 1
    return room["player_count"]


def waiting_room():
    return {
        "id": "RACE",
        "status": "waiting",
        "required_players": 5,
        "player_count": 4,
        "players": [{"id": f"P{i}"} for i in range(4)],
    }


def steal_seat(data, key):
    room = json.loads(data[key])
    room["player_count"] = room["required_players"]
    room["players"].append({"id": "WINNER"})
    data[key] = json.dumps(room)


def test_conflict_makes_the_loser_recheck_and_lose():
    store, data = make_store(waiting_room(), conflicts=1, compete=steal_seat)
    checks = []

    def checked_take_seat(room):
        checks.append(room["player_count"])
        return take_seat(room)

    with pytest.raises(ValueError, match="房间人数已满"):
        store.update("RACE", checked_take_seat)

    assert checks == [4, 5]
    assert json.loads(data[ROOM_KEY])["players"][-1]["id"] == "WINNER"


def test_unrelated_conflict_is_retried_and_committed():
    def touch(data, key):
        room = json.loads(data[key])
        room["dm_status"] = "thinking"
        data[key] = json.dumps(room)

    store, data = make_store(waiting_room(), conflicts=1, compete=touch)
    room, result = store.update("RACE", take_seat)

    assert store._client.pipe.executes == 2
    assert result == 5
    assert room["dm_status"] == "thinking"
    assert json.loads(data[ROOM_KEY])["player_count"] == 5


def test_conflict_budget_is_bounded():
    def touch(data, key):
        room = json.loads(data[key])
        room["dm_status"] = "thinking"
        data[key] = json.dumps(room)

    store, _ = make_store(waiting_room(), conflicts=99, compete=touch)

    with pytest.raises(RoomUpdateConflict):
        store.update("RACE", take_seat)

    assert store._client.pipe.executes == RedisRoomStore.CAS_ATTEMPTS


def test_rejected_mutation_never_reaches_redis():
    store, data = make_store(waiting_room())
    before = data[ROOM_KEY]

    def reject(room):
        raise ValueError("当前房间不能加入")

    with pytest.raises(ValueError, match="当前房间不能加入"):
        store.update("RACE", reject)

    assert data[ROOM_KEY] == before
    assert store._client.pipe.executes == 0


def test_every_commit_bumps_the_revision():
    store, data = make_store(waiting_room())

    store.update("RACE", lambda room: room.update(dm_status="ready"))
    store.update("RACE", lambda room: room.update(dm_status="running"))

    assert json.loads(data[ROOM_KEY])["revision"] == 2


def race(workers, call):
    """Start every worker at the same instant to maximise contention."""
    barrier = threading.Barrier(workers)

    def run(index):
        barrier.wait()
        try:
            return ("ok", call(index))
        except ValueError as error:
            return ("rejected", str(error))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run, range(workers)))


STUB_BUNDLE = {
    "characters": [{"id": "c1"}, {"id": "c2"}],
    "clues": [{"id": "clue_race", "visibility": "public"}],
    "locations": {
        "locations": [
            {
                "id": "study",
                "searchable_objects": [
                    {
                        "id": "obj_letter",
                        "name": "信件",
                        "result": {
                            "type": "clue",
                            "clue_id": "clue_race",
                            "message": "你找到一封信。",
                        },
                    }
                ],
            }
        ],
        "ambient_locations": [],
    },
}


class StubBundleLoader:
    def load(self, script_id, version):
        return STUB_BUNDLE


@pytest.fixture
def mysql_store():
    url = get_storage_config()["mysql_url"]
    if not url:
        pytest.skip("no MYSQL_URL configured")
    try:
        return MysqlRoomStore(url)
    except RuntimeError as error:
        pytest.skip(f"no local mysql: {error}")


@pytest.fixture
def room_factory(mysql_store):
    try:
        repository = RoomRepository()
    except RuntimeError as error:
        pytest.skip(f"no local storage: {error}")

    class Factory:
        def __init__(self):
            self.repo = repository
            self.room_ids = []

        def create(self):
            room = self.repo.create("macbeth", "并发测试房主")
            self.room_ids.append(room["id"])
            return room

    factory = Factory()
    yield factory
    for room_id in factory.room_ids:
        repository.destroy(room_id)


def test_fifty_players_race_for_the_last_seat(room_factory, mysql_store):
    repository = room_factory.repo
    room = room_factory.create()
    required = room["required_players"]
    for index in range(required - 2):
        repository.join(room["id"], f"占位{index}")

    results = race(50, lambda index: repository.join(room["id"], f"抢座{index}"))

    winners = [item for item in results if item[0] == "ok"]
    assert len(winners) == 1
    assert all(
        "房间人数已满" in item[1]
        for item in results
        if item[0] == "rejected"
    )

    final = repository.get(room["id"])
    assert final["player_count"] == required
    assert len(final["players"]) == required
    assert mysql_store.get(room["id"])["player_count"] == required


def test_two_players_cannot_claim_the_same_character(room_factory):
    repository = room_factory.repo
    room = room_factory.create()
    repository.join(room["id"], "对手")
    player_ids = [player["id"] for player in repository.get(room["id"])["players"]]

    results = race(
        2,
        lambda index: repository.assign_character(
            room["id"], player_ids[index], "macbeth"
        ),
    )

    assert [item[0] for item in results].count("ok") == 1
    assigned = [
        player["character_id"]
        for player in repository.get(room["id"])["players"]
    ]
    assert assigned.count("macbeth") == 1


def test_twenty_four_players_search_the_same_clue_once(room_factory):
    repository = room_factory.repo
    room = room_factory.create()
    player_ids = [f"P{i}" for i in range(24)]

    def seed(fresh):
        fresh["status"] = "playing"
        fresh["game"] = {"stage_id": "investigation"}
        fresh["players"] = [
            {"id": player_id, "clue_ids": []} for player_id in player_ids
        ]
        fresh["player_count"] = len(player_ids)

    repository.mutate(room["id"], seed)
    service = InvestigationService(repository, StubBundleLoader())

    results = race(
        24,
        lambda index: service.inspect_object(
            room["id"], player_ids[index], "study", "信件"
        ),
    )

    released = [
        item[1] for item in results
        if item[0] == "ok" and item[1]["clue_id"]
    ]
    assert len(released) == 1
    assert released[0]["clue_id"] == "clue_race"

    final = repository.get(room["id"])
    assert final["investigation"]["discovered_clue_ids"] == ["clue_race"]
    assert final["public_clue_ids"] == ["clue_race"]
    for player in final["players"]:
        assert player["clue_ids"] == ["clue_race"]


def test_repeated_vote_submits_count_once(room_factory):
    repository = room_factory.repo
    room = room_factory.create()

    def seed(fresh):
        fresh["status"] = "playing"
        fresh["game"] = {"stage_id": "voting", "vote_open": True}
        fresh["players"] = [{"id": "P0", "clue_ids": []}, {"id": "P1", "clue_ids": []}]
        fresh["player_count"] = 2

    repository.mutate(room["id"], seed)
    service = GameService(repository, StubBundleLoader())

    results = race(20, lambda index: service.cast_vote(room["id"], "P0", "c1"))

    assert [item[0] for item in results].count("ok") == 1
    final = repository.get(room["id"])
    assert final["votes"] == {"P0": "c1"}


def test_mysql_refuses_an_older_revision(mysql_store):
    room_id = "CONCURRENCYFENCE"
    base = {
        "id": room_id,
        "script_id": "macbeth",
        "script_version": 1,
        "status": "waiting",
    }
    try:
        mysql_store.save({**base, "revision": 7, "marker": "new"})
        mysql_store.save({**base, "revision": 3, "marker": "stale"})
        stored = mysql_store.get(room_id)
        assert stored["marker"] == "new"
        assert stored["revision"] == 7

        # 普通保存不带新版本号，仍然按最后一次写入生效。
        mysql_store.save({**base, "revision": 7, "marker": "plain"})
        assert mysql_store.get(room_id)["marker"] == "plain"
    finally:
        mysql_store.delete(room_id)