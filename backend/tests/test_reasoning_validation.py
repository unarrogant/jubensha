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


def make_fixture():
    room = {
        "id": "ROOM1",
        "status": "playing",
        "script_id": "demo",
        "script_version": 1,
        "players": [{"id": "PLAYER1", "clue_ids": []}],
        "game": {"stage_id": "investigation"},
    }
    bundle = {
        "clues": [{"id": "clue_05"}],
        "unlock_rules": [
            {
                "id": "rule_poison",
                "allowed_stages": ["investigation"],
                "required_fact_groups": [
                    ["guard", "侍卫"],
                    ["drugged", "poison", "下药", "毒"],
                ],
                "unlock_clues": ["clue_05"],
                "once": True,
                "private_message": "A private clue is revealed.",
            }
        ],
    }
    return room, bundle


def test_reasoning_match_releases_only_after_all_fact_groups_match():
    room, bundle = make_fixture()
    repository = FakeRepository(room)
    service = ReasoningService(repository, FakeBundleLoader(bundle))

    rejected = service.unlock_rule(
        "ROOM1",
        "PLAYER1",
        "rule_poison",
        "麦克白夫人很可疑",
    )
    assert rejected["status"] == "incomplete"
    assert rejected["clue_ids"] == []
    assert room["players"][0]["clue_ids"] == []

    accepted = service.unlock_rule(
        "ROOM1",
        "PLAYER1",
        "rule_poison",
        "侍卫喝了被下药的酒后失去意识",
    )
    assert accepted["status"] == "success"
    assert accepted["clue_ids"] == ["clue_05"]
    assert room["players"][0]["clue_ids"] == ["clue_05"]


def test_reasoning_rejects_phantom_unlock_clue():
    room, bundle = make_fixture()
    bundle["unlock_rules"][0]["unlock_clues"] = ["clue_99"]
    repository = FakeRepository(room)
    service = ReasoningService(repository, FakeBundleLoader(bundle))

    result = service.unlock_rule(
        "ROOM1",
        "PLAYER1",
        "rule_poison",
        "侍卫喝了被下药的酒后失去意识",
    )
    assert result["status"] == "error"
    assert result["clue_ids"] == []
    assert room["players"][0]["clue_ids"] == []
    assert repository.save_count == 0
