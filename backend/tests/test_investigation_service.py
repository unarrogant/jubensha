import pytest

from app.application.agent.context import ContextAssembler
from app.application.game.service import GameService
from app.application.investigation.service import InvestigationService
from app.infrastructure.scripts.bundle import ScriptBundleLoader
from app.services.reasoning_service import ReasoningService


class FakeRepository:
    def __init__(self, room):
        self.room = room
        self.save_count = 0

    def get(self, room_id):
        return self.room if room_id == self.room["id"] else None

    def save(self, room_id):
        self.save_count += 1
        return self.room

    def mutate(self, room_id, mutate):
        room = self.get(room_id)
        if room is None:
            return None
        result = mutate(room)
        self.save_count += 1
        return room, result


class FakeBundleLoader:
    def __init__(self, bundle):
        self.bundle = bundle

    def load(self, script_id, version):
        return self.bundle


@pytest.fixture
def room():
    return {
        "id": "ROOM1",
        "status": "playing",
        "script_id": "macbeth",
        "script_version": 1,
        "players": [{"id": "PLAYER1", "clue_ids": []}],
        "game": {"stage_id": "investigation"},
    }


@pytest.fixture
def bundle():
    return {
        "locations": {
            "locations": [
                {
                    "id": "crime_scene",
                    "entry_narration": "壁炉灰烬尚温。",
                    "searchable_objects": [
                        {
                            "name": "壁炉灰烬",
                            "aliases": ["灰烬"],
                            "result": {
                                "type": "clue",
                                "clue_id": "clue_10",
                                "message": "你发现一枚戒指。",
                            },
                        },
                        {
                            "name": "酒杯",
                            "result": {
                                "type": "text",
                                "message": "没有更多发现。",
                            },
                        },
                    ],
                }
            ],
            "ambient_locations": [{"id": "hall", "description": "大厅空旷。"}],
        },
        "unlock_rules": [
            {
                "id": "rule_1",
                "allowed_stages": ["investigation"],
                "once": True,
                "unlock_clues": ["clue_5"],
                "private_message": "你拼出了新的线索。",
            }
        ],
    }


def test_investigation_location_and_object_are_stage_bound(room, bundle):
    repository = FakeRepository(room)
    service = InvestigationService(repository, FakeBundleLoader(bundle))

    entry = service.enter_location("ROOM1", "PLAYER1", "crime_scene")
    assert entry["channel"] == "PRIVATE_MESSAGE"

    found = service.inspect_object("ROOM1", "PLAYER1", "crime_scene", "灰烬")
    assert found["clue_id"] == "clue_10"
    assert room["players"][0]["clue_ids"] == ["clue_10"]

    repeated = service.inspect_object("ROOM1", "PLAYER1", "crime_scene", "壁炉灰烬")
    assert repeated["clue_id"] is None
    assert repeated["message"] == "你什么也没再找到。"
    assert repeated["already_discovered"] is True


def test_ambient_location_never_releases_clue(room, bundle):
    repository = FakeRepository(room)
    service = InvestigationService(repository, FakeBundleLoader(bundle))

    result = service.inspect_object("ROOM1", "PLAYER1", "hall", "墙壁")
    assert result["clue_id"] is None
    assert result["message"] == "你什么也没再找到。"
    assert result["already_discovered"] is False


def test_reasoning_rule_is_idempotent(room, bundle):
    repository = FakeRepository(room)
    service = ReasoningService(repository, FakeBundleLoader(bundle))

    first = service.unlock_rule("ROOM1", "PLAYER1", "rule_1", "合理推理")
    assert first["clue_ids"] == ["clue_5"]
    assert room["players"][0]["clue_ids"] == ["clue_5"]

    second = service.unlock_rule("ROOM1", "PLAYER1", "rule_1", "再次提交")
    assert second["status"] == "already_triggered"
    assert room["players"][0]["clue_ids"] == ["clue_5"]


def test_reasoning_rule_rejects_wrong_stage(room, bundle):
    room["game"]["stage_id"] = "voting"
    service = ReasoningService(FakeRepository(room), FakeBundleLoader(bundle))

    with pytest.raises(ValueError, match="not allowed"):
        service.unlock_rule("ROOM1", "PLAYER1", "rule_1", "推理")


def test_search_is_exclusive_but_reasoning_is_independent(room):
    room["players"] = [
        {"id": "A", "name": "甲", "character_id": "macbeth"},
        {"id": "B", "name": "乙", "character_id": "banquo"},
    ]
    repo, loader = FakeRepository(room), ScriptBundleLoader()
    search = InvestigationService(repo, loader)
    reasoning = ReasoningService(repo, loader)
    context = ContextAssembler(repo, loader)
    GameService(repo, loader).release_initial_clues("ROOM1")
    assert room["public_clue_ids"] == ["clue_01"]

    found = search.inspect_object("ROOM1", "A", "crime_scene", "fireplace ashes")
    assert (found["clue_id"], found["visibility"]) == ("clue_10", "private")
    assert search.list_visible_locations("ROOM1", "B")["searched_object_ids"] == []
    for player_id in ("A", "B"):
        retry = search.inspect_object("ROOM1", player_id, "crime_scene", "壁炉灰烬")
        assert retry["already_discovered"] and retry["clue_id"] is None
        assert found["message"] not in retry["message"]
        assert search.list_visible_locations("ROOM1", player_id)["searched_object_ids"] == ["fireplace_ashes"]

    rule = "rule_guard_was_poisoned"
    assert reasoning.unlock_rule("ROOM1", "A", rule, "the guards were drugged")["clue_ids"] == ["clue_05", "clue_06"]
    a = context.build_player_context("ROOM1", "A", "")
    b = context.build_player_context("ROOM1", "B", "")
    assert {c["id"]: c["visibility"] for c in a["CLUE_CONTEXT"]["player_clues"]} == {
        "clue_01": "public", "clue_10": "private", "clue_05": "private", "clue_06": "private",
    }
    for key in ("player_clues", "discovered_clues"):
        assert [c["id"] for c in b["CLUE_CONTEXT"][key]] == ["clue_01"]
    assert found["message"] not in str(b["STATIC_CONTEXT"])
    assert "private_message" not in b["STATIC_CONTEXT"]["UNLOCK_RULE_CONTEXT"][0]
    public = context.build_public_context("ROOM1", "stage_changed")
    assert [c["id"] for c in public["PUBLIC_CLUES"]] == ["clue_01"]

    room["game"]["stage_id"] = "discussion"
    assert reasoning.unlock_rule("ROOM1", "A", rule, "侍卫被下药了")["status"] == "already_triggered"
    assert reasoning.unlock_rule("ROOM1", "B", rule, "侍卫被下药了")["clue_ids"] == ["clue_05", "clue_06"]
    assert reasoning.unlock_rule("ROOM1", "B", rule, "guards drugged")["clue_ids"] == []
    assert room["players"][1]["clue_ids"] == ["clue_01", "clue_05", "clue_06"]


def test_empty_object_cannot_be_searched_twice_by_the_same_player(room, bundle):
    room["players"].append({"id": "PLAYER2"})
    search = InvestigationService(FakeRepository(room), FakeBundleLoader(bundle))
    for player in room["players"]:
        args = ("ROOM1", player["id"], "crime_scene", "酒杯")
        assert search.inspect_object(*args)["message"] == "没有更多发现。"
        assert search.inspect_object(*args)["already_discovered"]


def test_each_displayed_object_maps_to_its_own_search_record():
    loader = ScriptBundleLoader()
    for script in loader.script_loader.list_scripts():
        bundle = loader.load(script["id"], script["version"])
        seen = set()
        for location in bundle["locations"]["locations"]:
            for obj in location.get("searchable_objects", []):
                assert obj["id"] not in seen
                seen.add(obj["id"])
                for name in (obj["name"], obj.get("name_zh") or obj["name"]):
                    assert InvestigationService._find_object(location, name) is obj


def test_overlapping_rewards_only_notify_new_cards(room, bundle):
    room["players"].append({"id": "PLAYER2"})
    bundle["unlock_rules"][0].update(once=False, unlock_clues=["clue_10", "clue_5"])
    repo, loader = FakeRepository(room), FakeBundleLoader(bundle)
    search = InvestigationService(repo, loader)
    reasoning = ReasoningService(repo, loader)
    search.inspect_object("ROOM1", "PLAYER1", "crime_scene", "灰烬")
    assert reasoning.unlock_rule("ROOM1", "PLAYER1", "rule_1", "推理")["clue_ids"] == ["clue_5"]
    assert reasoning.unlock_rule("ROOM1", "PLAYER1", "rule_1", "再试")["status"] == "already_triggered"
    assert reasoning.unlock_rule("ROOM1", "PLAYER2", "rule_1", "推理")["clue_ids"] == ["clue_10", "clue_5"]
    assert room["players"][0]["clue_ids"] == ["clue_10", "clue_5"]
