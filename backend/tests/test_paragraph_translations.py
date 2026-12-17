import pytest

from app.infrastructure.scripts.bundle import ScriptBundleLoader
from app.infrastructure.scripts.paragraphs import character_translations, load_translations
from app.schemas.players import CharacterPrivate


@pytest.mark.parametrize("script_id", ["macbeth", "laoshan-taoist", "red-hair-league", "nian-beast"])
def test_current_scripts_translate_only_each_players_reading(script_id):
    bundle = ScriptBundleLoader().load(script_id, 1)
    catalog = load_translations(script_id, 1)
    all_texts = set()
    for row in bundle["characters"]:
        card = CharacterPrivate(**row, translations=character_translations(row, catalog))
        expected = {
            card.public_profile, card.private_background, card.case_background, card.tagline,
            *card.goals, *card.secrets, *card.initial_information, *card.story, *card.core_rules,
            *(item.get("description") for item in card.relationships + card.timeline),
        } - {None, ""}
        assert set(card.translations) == expected, card.id
        assert all(text.strip() and text != source for source, text in card.translations.items())
        all_texts.update(expected)
    assert set(catalog) == all_texts


def test_missing_or_changed_text_has_no_translation():
    assert load_translations("untranslated", 1) == {}
    assert character_translations({"story": ["New story"]}, {"Old story": "旧故事"}) == {}
