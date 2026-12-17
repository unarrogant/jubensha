"""Keep the complete translation catalog outside the public content mount."""

import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=64)
def load_translations(script_id: str, version: int) -> dict[str, str]:
    path = Path(__file__).with_name("translations") / f"{script_id}.v{version}.zh.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def character_translations(character: dict, catalog: dict[str, str]) -> dict[str, str]:
    # Match exact source text so edits never silently reuse an outdated translation.
    texts = [character.get(key) for key in (
        "tagline", "public_profile", "private_background", "case_background",
    )]
    for key in ("goals", "secrets", "story", "initial_information", "core_rules"):
        texts.extend(character.get(key) or [])
    for key in ("relationships", "timeline"):
        texts.extend(item.get("description") for item in character.get(key) or [])
    return {text: catalog[text] for text in texts if text and text in catalog}
