def player_clues(room: dict, player: dict, bundle: dict) -> list[dict]:
    """The room's actual releases determine visibility, even for public script cards."""
    owned = set(player.get("clue_ids", []))
    public = set(room.get("public_clue_ids", []))
    return [
        {**clue, "visibility": "public" if clue["id"] in public else "private"}
        for clue in bundle.get("clues", [])
        if clue.get("id") in owned
    ]
