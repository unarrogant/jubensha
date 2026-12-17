"""Only the character owner and the final reveal may use a hidden name."""


def display_name(character: dict, stage_id: str | None) -> str | None:
    if stage_id != "ending" and character.get("public_name"):
        return character["public_name"]
    return character.get("name")


def public_manifest(manifest: dict) -> dict:
    # Voting choices are delivered only by the voting and ending views.
    return {k: v for k, v in manifest.items() if k != "vote_config"}
