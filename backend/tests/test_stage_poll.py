import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from app.application.game.orchestrator import GameOrchestratorService
from app.application.game.service import GameService
from app.application.game.stage_poll import public_poll, update_stage_poll, voter_digest
from app.application.messaging.dm import DMService
from app.infrastructure.scripts.bundle import ScriptBundleLoader
from app.schemas.game import StagePollCommand


def make_room(count=5):
    now = datetime.now(timezone.utc)
    ids = [str(i) for i in range(count)]
    return {
        "id": "TEST", "status": "playing", "host_player_id": "0",
        "script_id": "macbeth", "script_version": 1, "required_players": count,
        "players": [{"id": pid, "clue_ids": []} for pid in ids],
        "stage_voter_keys": {pid: voter_digest("key" + pid) for pid in ids},
        "votes": {}, "game": {
            "stage_id": "intro", "stage_started_at": now.isoformat(),
            "stage_deadline": (now + timedelta(minutes=5)).isoformat(),
            "stage_duration_seconds": 300,
        },
    }


def submit(room, who, action, now=None, **overrides):
    data = dict(player_id=str(who), token=f"key{who}", action=action,
                stage_started_at=room["game"]["stage_started_at"],
                poll_id=room.get("stage_poll", {}).get("id"))
    return update_stage_poll(room, StagePollCommand(**{**data, **overrides}), now)


@pytest.mark.parametrize("count", [5, 6])
def test_extension_requires_all_but_one_and_applies_once(count):
    room = make_room(count)
    room["game"].update(stage_id="voting", vote_open=True)
    room["votes"] = {"0": "macbeth"}
    deadline = datetime.fromisoformat(room["game"]["stage_deadline"])
    poll = submit(room, 0, "extend")
    assert poll["agreed"] == 1 and poll["required"] == count - 1
    assert "ballots" not in poll
    submit(room, 1, "disagree")
    for voter in range(2, count - 1):
        assert submit(room, voter, "agree")["status"] == "open"
    assert room["game"]["stage_duration_seconds"] == 300
    assert submit(room, count - 1, "agree")["status"] == "passed"
    with pytest.raises(ValueError):
        submit(room, count - 1, "agree")
    assert datetime.fromisoformat(room["game"]["stage_deadline"]) == deadline + timedelta(minutes=5)
    assert room["game"]["stage_duration_seconds"] == 600
    assert room["game"]["vote_open"] and room["votes"] == {"0": "macbeth"}


def test_reject_old_duplicate_and_unauthorized_votes():
    room = make_room()
    with pytest.raises(PermissionError):
        submit(room, 2, "extend")
    with pytest.raises(PermissionError):
        submit(room, 0, "advance", token="key1")
    first = submit(room, 0, "advance")
    with pytest.raises(ValueError):
        submit(room, 0, "extend")
    with pytest.raises(ValueError):
        submit(room, 0, "agree")
    with pytest.raises(PermissionError):
        submit(room, 8, "agree")
    submit(room, 1, "disagree")
    assert submit(room, 2, "disagree")["status"] == "rejected"
    assert room["game"]["stage_duration_seconds"] == 300
    with pytest.raises(ValueError):
        submit(room, 0, "advance", poll_id=None)
    second = submit(room, 0, "extend")
    with pytest.raises(ValueError):
        submit(room, 3, "agree", poll_id=first["id"])
    with pytest.raises(ValueError):
        submit(room, 3, "agree", stage_started_at="old")
    expiry = datetime.fromisoformat(second["expires_at"])
    assert public_poll(room, expiry)["status"] == "expired"
    with pytest.raises(ValueError):
        submit(room, 3, "agree", now=expiry)
    assert submit(room, 0, "advance", now=expiry)["status"] == "open"


def test_no_vote_outside_timed_stage():
    room = make_room()
    deadline = datetime.fromisoformat(room["game"]["stage_deadline"])
    poll = submit(room, 0, "extend", now=deadline - timedelta(seconds=2))
    assert poll["expires_at"] == deadline.isoformat()
    with pytest.raises(ValueError):
        submit(room, 1, "agree", now=deadline)
    room["game"]["stage_deadline"] = None
    with pytest.raises(ValueError):
        submit(room, 0, "extend")


def test_early_advance_wakes_real_timer_and_runs_normal_stage_effects():
    async def scenario():
        room = make_room()
        repo = Mock()
        repo.get.return_value = room
        repo.mutate.side_effect = lambda rid, fn: (room, fn(room))
        loader = ScriptBundleLoader()
        game = GameService(repo, loader)
        events = AsyncMock()
        orchestrator = GameOrchestratorService(repo, loader, game, Mock(), DMService(repo), events, Mock())
        orchestrator._queue_announcement = Mock()
        orchestrator.start("TEST")
        try:
            await asyncio.sleep(0)
            stages = ["investigation", "discussion", "voting", "ending"]
            for announcement_count, target in enumerate(stages, start=2):
                if target == "ending":
                    room["votes"] = {"0": "macbeth", "1": "macbeth"}
                submit(room, 0, "advance")
                for who in [1, 2, 3]:
                    poll = submit(room, who, "agree")
                assert poll["status"] == "passed"
                orchestrator.timer_changed("TEST")
                for _ in range(100):
                    if orchestrator._queue_announcement.call_count == announcement_count:
                        break
                    await asyncio.sleep(.01)
                assert room["game"]["stage_id"] == target
                assert "stage_poll" not in room
                if target == "investigation":
                    assert all(p["clue_ids"] == ["clue_01"] for p in room["players"])
            assert room["ending"]["total_votes"] == 2
            assert orchestrator._queue_announcement.call_count == 5
            assert sum(call.kwargs["event"]["type"] == "STAGE_CHANGED" for call in events.broadcast_room.await_args_list) == 4
        finally:
            orchestrator.stop("TEST")
    asyncio.run(scenario())
