"""Build one player's view from one room revision for both HTTP and WebSocket."""

import hashlib
import json
from datetime import datetime, timezone

from app.application.game.clues import player_clues
from app.application.game.identity import display_name
from app.application.game.stage_poll import public_poll
from app.infrastructure.scripts.paragraphs import character_translations, load_translations
from app.schemas.clue import CluePublic
from app.schemas.players import CharacterPrivate


def build_room_public(room: dict) -> dict:
    return {
        **{
            key: room[key]
            for key in (
                "id",
                "script_id",
                "script_version",
                "status",
                "required_players",
                "player_count",
            )
        },
        "dm_status": room.get("dm_status", "ready"),
    }


def build_player_list(room: dict, bundle: dict | None = None) -> list[dict]:
    characters = {c["id"]: c for c in bundle["characters"]} if bundle else {}
    stage = room.get("game", {}).get("stage_id")
    result = []
    for player in room["players"]:
        character = (
            characters.get(player.get("character_id"), {}) if room["status"] != "waiting" else {}
        )
        result.append(
            {
                "id": player["id"],
                "name": player["name"],
                "character_name": display_name(character, stage),
                "character_avatar": character.get("avatar"),
            }
        )
    return result


def character_card(room: dict, player: dict, bundle: dict) -> dict:
    character = next(
        (c for c in bundle["characters"] if c["id"] == player.get("character_id")), None
    )
    if not character:
        raise ValueError("角色资料不存在")
    vocabulary = bundle.get("vocabulary", [])
    if isinstance(vocabulary, dict):
        vocabulary = vocabulary.get(character["id"], [])
    catalog = load_translations(room["script_id"], room["script_version"])
    return CharacterPrivate.model_validate(
        {
            **character,
            "translations": character_translations(character, catalog),
            "vocabulary": vocabulary if isinstance(vocabulary, list) else [],
            "language_scaffold": bundle.get("language_scaffold") or {},
        }
    ).model_dump()


def sync_key(room: dict, player: dict, now: datetime) -> str:
    # Private activity by another player and admin audit writes must not invalidate this view.
    pid = player["id"]
    search = room.get("investigation", {})
    state = [
        build_room_public(room),
        room.get("game"),
        public_poll(room, now),
        [(p["id"], p.get("character_id"), p["name"]) for p in room["players"]],
        player.get("clue_ids"),
        room.get("public_clue_ids"),
        bool(room.get("ending")),
        len(room.get("votes", {})),
        room.get("votes", {}).get(pid),
        len(room.get("peer_reviews", {})),
        room.get("peer_reviews", {}).get(pid),
    ]
    for field in ("entered_locations", "inspected_object_ids"):
        values = search.get(field, {})
        state.append(values.get(pid) if isinstance(values, dict) else None)
    for messages in (room.get("messages", []), player.get("private_messages", [])):
        state.append((len(messages), messages[-1]["id"] if messages else None))
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:24]


class RoomSync:
    def __init__(self, loader, game, investigation):
        self.loader = loader
        self.game = game
        self.investigation = investigation

    def progress(self, room: dict, player: dict, bundle=None) -> dict:
        bundle = bundle or self.loader.load(room["script_id"], room["script_version"])
        return {
            "clues": [
                CluePublic.model_validate(c).model_dump()
                for c in player_clues(room, player, bundle)
            ],
            "investigation": (
                self.investigation.visible_locations_for(room, player["id"], bundle["locations"])
                if room["game"]["stage_id"] == "investigation"
                else None
            ),
        }

    def snapshot(self, room: dict, player: dict, since: str = "") -> dict:
        now = datetime.now(timezone.utc)
        key = sync_key(room, player, now)
        result = {"sync_key": key, "server_time": now.isoformat()}
        if since == key:
            return result
        if room["status"] == "waiting":
            result.update(room=build_room_public(room), players=build_player_list(room))
            return result
        bundle = self.loader.load(room["script_id"], room["script_version"])
        result.update(room=build_room_public(room), players=build_player_list(room, bundle))
        pid = player["id"]
        game = self.game.public_state_for(room, bundle)
        stage = game["stage_id"]
        result.update(
            game=game,
            character=character_card(room, player, bundle),
            messages=sorted(
                [*room.get("messages", []), *player.get("private_messages", [])],
                key=lambda m: m.get("created_at", ""),
            ),
            **self.progress(room, player, bundle),
            vote=(
                self.game.vote_status_for(room, pid, bundle)
                if stage in {"voting", "ending"}
                else None
            ),
            peer_review=self.game.peer_review_for(room, pid, bundle) if stage == "ending" else None,
        )
        return result
