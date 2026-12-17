import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.application.agent.context import ContextAssembler
from app.application.game.orchestrator import GameOrchestratorService
from app.application.game.service import GameService
from app.application.game.snapshot import RoomSync
from app.application.investigation.service import InvestigationService
from app.application.messaging.dm import DMService
from app.infrastructure.scripts.bundle import ScriptBundleLoader


def setup_room(script_id="macbeth", stage="investigation"):
    loader = ScriptBundleLoader()
    characters = loader.load(script_id, 1)["characters"]
    now = datetime.now(timezone.utc)
    room = {
        "id": "R",
        "script_id": script_id,
        "script_version": 1,
        "status": "playing",
        "players": [
            {"id": str(i), "name": f"player{i}", "character_id": c["id"]}
            for i, c in enumerate(characters)
        ],
        "required_players": len(characters),
        "player_count": len(characters),
        "game": {
            "stage_id": stage,
            "stage_started_at": now.isoformat(),
            "stage_deadline": (now + timedelta(minutes=3)).isoformat(),
        },
    }
    repo = Mock()
    repo.get.return_value = room
    repo.mutate.side_effect = lambda rid, fn: (room, fn(room))
    game = GameService(repo, loader)
    search = InvestigationService(repo, loader)
    return room, repo, RoomSync(loader, game, search)


@pytest.mark.parametrize("script", ["macbeth", "laoshan-taoist", "nian-beast", "red-hair-league"])
def test_all_players_have_private_reconnect_snapshot(script):
    room, repo, sync = setup_room(script)
    sync.game.release_initial_clues("R")
    for player in room["players"]:
        view = sync.snapshot(room, player)
        assert view["character"]["id"] == player["character_id"]
        assert view["game"]["server_time"] and view["investigation"]["locations"]
        assert all(c["visibility"] == "public" for c in view["clues"])
        assert "stage_voter_keys" not in view["room"]
        assert "secrets" not in str(view["players"])
        assert set(sync.snapshot(room, player, view["sync_key"])) == {"server_time", "sync_key"}


def test_personal_changes_invalidate_only_the_owner_and_restore_their_history():
    room, repo, sync = setup_room()
    a, b = room["players"][:2]
    key_a = sync.snapshot(room, a)["sync_key"]
    key_b = sync.snapshot(room, b)["sync_key"]
    sync.investigation.enter_location("R", "0", "crime_scene")
    sync.investigation.inspect_object("R", "0", "crime_scene", "fireplace ashes")
    DMService(repo).send_private("R", "0", "private result", ["clue_10"])
    view = sync.snapshot(room, a, key_a)
    assert view["messages"][0]["content"] == "private result"
    assert view["investigation"]["searched_object_ids"] == ["fireplace_ashes"]
    assert view["clues"][0]["id"] == "clue_10"
    assert "room" not in sync.snapshot(room, b, key_b)
    room["game"]["stage_deadline"] = datetime.now(timezone.utc).isoformat()
    assert "room" in sync.snapshot(room, b, key_b)


def test_alias_stays_public_through_voting_and_resolves_to_canonical_ending():
    room, repo, sync = setup_room("red-hair-league", "voting")
    room["game"]["vote_open"] = True
    player = room["players"][1]
    context = ContextAssembler(repo, sync.loader).build_public_context("R", "stage_changed")
    assert "John Clay" not in str(context) and "vote_config" not in context["SCRIPT_MANIFEST"]
    sync.game.cast_vote("R", "1", "spaulding")
    vote = sync.snapshot(room, player)
    assert vote["players"][0]["character_name"] == "Vincent Spaulding"
    assert vote["vote"]["suspect_id"] == "spaulding"
    assert "clay" not in str(vote["vote"]).lower()
    assert room["votes"] == {"1": "clay"}
    room["game"]["stage_id"] = "ending"
    sync.game.resolve_ending("R")
    result = sync.snapshot(room, player)
    assert result["players"][0]["character_name"] == "John Clay"
    assert result["game"]["ending"]["suspect_name"] == "John Clay"
    assert result["peer_review"]["required_count"] == len(room["players"])


def test_macbeth_public_profiles_and_translations_are_safe_for_introduction():
    room, repo, sync = setup_room(stage="intro")
    context = ContextAssembler(repo, sync.loader).build_public_context("R", "game_started")
    assert "麦克白是真正的行凶者" not in str(context)
    assert "麦克白夫人下药" not in str(context)
    for p in room["players"][:2]:
        card = sync.snapshot(room, p)["character"]
        profile = card["public_profile"]
        assert all(term not in profile.lower() for term in ("murder", "accomplice", "killed"))
        assert all(term not in card["translations"][profile] for term in ("真凶", "共犯"))
        assert card["secrets"]


@pytest.mark.parametrize("stage, event", [("voting", "VOTE_OPENED"), ("ending", "GAME_ENDED")])
@pytest.mark.parametrize("failure", ["error", "blank", "timeout"])
def test_announcement_failure_cannot_block_game(stage, event, failure, monkeypatch):
    room, repo, sync = setup_room(stage=stage)
    agent = Mock()
    if failure == "error":
        agent.handle_public_event.side_effect = RuntimeError("provider unavailable")
    elif failure == "timeout":
        monkeypatch.setattr("app.application.game.orchestrator.ANNOUNCEMENT_TIMEOUT", 0)
    else:
        agent.handle_public_event.return_value = SimpleNamespace(content="   ")
    events = AsyncMock()
    host = GameOrchestratorService(
        repo, sync.loader, sync.game, agent, DMService(repo), events, Mock()
    )
    asyncio.run(host._announce_stage("R", "stage_changed"))
    assert room["messages"][0]["content"].strip()
    assert [c.kwargs["event"]["type"] for c in events.broadcast_room.await_args_list] == [
        "PUBLIC_MESSAGE",
        event,
    ]
    if stage == "voting":
        assert room["game"]["vote_open"]
    else:
        assert room["status"] == "ended"


def test_room_routes_and_authenticated_socket_reconnect(monkeypatch):
    import sys
    import threading
    from unittest.mock import patch
    from fastapi import FastAPI, WebSocketDisconnect
    from fastapi.testclient import TestClient
    from app.application.game.stage_poll import voter_digest

    room, repo, sync = setup_room()
    room["stage_voter_keys"] = {p["id"]: voter_digest("token" + p["id"]) for p in room["players"]}
    # Import the real routers with in-memory infrastructure, then discard their singletons.
    existing = set(sys.modules)
    release = threading.Event()

    def slow_reply(**kwargs):
        assert release.wait(5)
        return SimpleNamespace(content="主持人回复", clue_ids=[])

    try:
        with (
            patch("app.infrastructure.repositories.room.RoomRepository", return_value=repo),
            patch("app.infrastructure.agent.idempotency.IdempotencyService"),
            patch("app.infrastructure.realtime.room_lock.RedisRoomExecutionLock"),
        ):
            from app.api.router import api_router
            from app.api.routes import ws
            from app.api.room import chat, expression
        monkeypatch.setattr(ws, "get_turn_config", lambda: None)
        monkeypatch.setattr(chat.dm_agent_service, "handle_player_message", slow_reply)
        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        paths = app.openapi()["paths"]
        assert {"get", "post"} <= paths["/api/rooms"].keys()
        assert "/api/rooms/{room_id}/players/{player_id}/sync" in paths
        assert "/api/rooms/{room_id}/players/{player_id}/expression" in paths
        path = "/api/rooms/R/players/0/sync"
        expression_path = "/api/rooms/R/players/0/expression"
        endpoint = "/api/rooms/R/ws?player_id=0"
        protocols = ["room", "player.token0"]
        with TestClient(app) as client:
            assert client.get(path, headers={"X-Player-Token": "token1"}).status_code == 403
            monkeypatch.setattr(
                expression.expression_assistant,
                "assist",
                lambda request: {
                    "mode": "improve",
                    "corrected_text": "He is telling the truth.",
                    "explanation": "No corrections needed.",
                },
            )
            improved = client.post(
                expression_path,
                headers={"X-Player-Token": "token0"},
                json={"mode": "improve", "text": "He is telling the truth."},
            )
            assert improved.status_code == 200
            assert improved.json()["mode"] == "improve"
            assert (
                client.post(
                    expression_path,
                    headers={"X-Player-Token": "token1"},
                    json={"mode": "improve", "text": "He is telling the truth."},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    expression_path,
                    headers={"X-Player-Token": "token0"},
                    json={"mode": "translate", "text": "I suspect him."},
                ).status_code
                == 400
            )
            with pytest.raises(WebSocketDisconnect) as closed:
                with client.websocket_connect(endpoint, subprotocols=["room", "player.token1"]):
                    pytest.fail("other player's credentials were accepted")
            assert closed.value.code == 1008
            room["status"] = "waiting"
            with client.websocket_connect(endpoint, subprotocols=protocols) as socket:
                assert socket.receive_json()["type"] == "CONNECTED"
                lobby = socket.receive_json()
                assert lobby["type"] == "LOBBY_UPDATED" and "character" not in lobby
                assert all(p["character_name"] is None for p in lobby["players"])
                assert socket.receive_json()["type"] == "VOICE_PEERS"
            room["status"] = "playing"
            with client.websocket_connect(endpoint, subprotocols=protocols) as socket:
                assert socket.receive_json()["type"] == "CONNECTED"
                initial = socket.receive_json()
                assert initial["type"] == "ROOM_SYNC" and not initial["question_pending"]
                assert socket.receive_json()["type"] == "VOICE_PEERS"
                check = client.get(
                    path,
                    params={"since": initial["sync_key"]},
                    headers={"X-Player-Token": "token0"},
                )
                assert set(check.json()) == {"sync_key", "server_time"}
                socket.send_json({"type": "PLAYER_PRIVATE_MESSAGE", "content": "我的角色是谁？"})
                assert socket.receive_json()["type"] == "CHAT_MESSAGE"
                socket.send_json({"type": "PING"})
                assert socket.receive_json()["type"] == "PONG"
            sync.investigation.enter_location("R", "0", "crime_scene")
            sync.investigation.inspect_object("R", "0", "crime_scene", "fireplace ashes")
            DMService(repo).send_private("R", "1", "hidden")
            with client.websocket_connect(endpoint, subprotocols=protocols) as socket:
                assert socket.receive_json()["type"] == "CONNECTED"
                restored = socket.receive_json()
                assert restored["question_pending"]
                assert restored["investigation"]["searched_object_ids"] == ["fireplace_ashes"]
                assert [m["content"] for m in restored["messages"]] == ["我的角色是谁？"]
                assert socket.receive_json()["type"] == "VOICE_PEERS"
                release.set()
                answer = socket.receive_json()
                assert answer["reply"] and answer["message"]["reply"]
                assert answer["message"]["content"] == "主持人回复"
    finally:
        release.set()
        for name in set(sys.modules) - existing:
            if name.startswith("app.api."):
                sys.modules.pop(name, None)


def test_empty_room_cleanup_with_reconnect_and_rooms_without_sockets(monkeypatch):
    import sys
    from threading import Event
    from unittest.mock import patch

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application.game.stage_poll import voter_digest

    room, repo, _ = setup_room()
    room.update(status="waiting", dm_status="ready", host_player_id="0")
    room["stage_voter_keys"] = {pid: voter_digest(f"token{pid}") for pid in ("0", "1")}
    rooms = {
        room_id: {**room, "id": room_id}
        for room_id in ("R", "restored", "created", "joined", "playing")
    }
    rooms["playing"]["status"] = "playing"
    destroyed = {room_id: Event() for room_id in rooms}
    repo.restored_room_ids = ("restored", "playing")
    repo.get.side_effect = rooms.get
    repo.create.return_value = rooms["created"]
    repo.join.return_value = {"id": "extra", "name": "new player", "is_host": False}

    def destroy(room_id, **kwargs):
        rooms.pop(room_id)
        destroyed[room_id].set()

    repo.destroy.side_effect = destroy
    existing = set(sys.modules)
    try:
        with (
            patch("app.infrastructure.repositories.room.RoomRepository", return_value=repo),
            patch("app.infrastructure.agent.idempotency.IdempotencyService"),
            patch("app.infrastructure.realtime.room_lock.RedisRoomExecutionLock"),
        ):
            from app.api.router import api_router
            from app.api.room import lifecycle
            from app.api.routes import ws

        grace = 0.3
        monkeypatch.setattr(lifecycle, "EMPTY_ROOM_GRACE_SECONDS", grace)
        monkeypatch.setattr(ws, "get_turn_config", lambda: None)
        app = FastAPI(lifespan=lifecycle.room_cleanup_lifespan)
        app.include_router(api_router, prefix="/api")
        endpoint = "/api/rooms/R/ws?player_id=1"
        protocols = ["room", "player.token1"]

        with TestClient(app) as client:
            create = client.post("/api/rooms", json={"script_id": "macbeth", "host_name": "host"})
            join = client.post("/api/rooms/joined/join", json={"name": "new player"})
            assert create.status_code == join.status_code == 201
            with client.websocket_connect(endpoint, subprotocols=protocols) as socket:
                assert socket.receive_json()["type"] == "CONNECTED"
                with client.websocket_connect(
                    "/api/rooms/R/ws?player_id=0", subprotocols=["room", "player.token0"]
                ) as other:
                    assert other.receive_json()["type"] == "CONNECTED"
                assert not destroyed["R"].wait(grace * 2)

            with client.websocket_connect(endpoint, subprotocols=protocols) as socket:
                assert socket.receive_json()["type"] == "CONNECTED"
                assert not destroyed["R"].wait(grace * 2)
                assert client.get("/api/rooms/R").status_code == 200

            for abandoned_room_id, cleanup in destroyed.items():
                assert cleanup.wait(2), f"room {abandoned_room_id} was not deleted"
                assert client.get(f"/api/rooms/{abandoned_room_id}").status_code == 404
        repo.destroy.assert_any_call("R", archive=False, reason="all_players_offline")
        repo.destroy.assert_any_call("playing", archive=True, reason="all_players_offline")
    finally:
        for name in set(sys.modules) - existing:
            if name.startswith("app.api."):
                sys.modules.pop(name, None)
