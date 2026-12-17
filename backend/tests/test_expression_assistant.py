from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.application.expression.service import ExpressionAssistantService
from app.schemas.players import ExpressionRequest


def test_translation_requires_chinese_input_and_returns_three_levels():
    service = ExpressionAssistantService()
    request = ExpressionRequest(mode="translate", text="我觉得他的说法前后矛盾。")
    service.model = Mock()
    service.model.invoke.return_value = SimpleNamespace(
        content=(
            '{"variants":['
            '{"level":"beginner","text":"His story is different."},'
            '{"level":"natural","text":"His story contradicts itself."},'
            '{"level":"advanced","text":"His account contains contradictions."}]}'
        )
    )

    result = service.assist(request)

    assert [item.level for item in result.variants] == ["beginner", "natural", "advanced"]
    assert result.variants[1].text == "His story contradicts itself."
    with pytest.raises(ValueError, match="requires Chinese"):
        service.validate_input(ExpressionRequest(mode="translate", text="I suspect him."))


def test_analyze_and_improve_requires_english_and_explains_corrections_in_english():
    service = ExpressionAssistantService()
    request = ExpressionRequest(mode="improve", text="He don't tell the truth.")
    service.model = Mock()
    service.model.invoke.return_value = SimpleNamespace(
        content="""{"corrected_text":"He does not tell the truth.",
        "explanation":"Use does with a third-person singular subject.",
        "changes":[{"before":"don't","after":"does not",
        "reason":"Use does with he, she, or it."}],
        "natural_alternative":"He is not being truthful."}"""
    )

    result = service.assist(request)

    assert result.mode == "improve"
    assert result.corrected_text == "He does not tell the truth."
    assert result.changes[0].reason == "Use does with he, she, or it."
    prompt = service.model.invoke.call_args.args[0][0].content
    assert "Use English only" in prompt
    with pytest.raises(ValueError, match="English-only"):
        service.validate_input(ExpressionRequest(mode="improve", text="我 think he is lying."))


def test_already_good_sentence_can_return_no_changes():
    service = ExpressionAssistantService()
    service.model = Mock()
    service.model.invoke.return_value = SimpleNamespace(
        content=(
            '{"corrected_text":"Could you explain where you were last night?",'
            '"explanation":"No corrections needed. Your sentence is clear and natural.",'
            '"changes":[],"natural_alternative":""}'
        )
    )

    result = service.assist(
        ExpressionRequest(mode="improve", text="Could you explain where you were last night?")
    )

    assert result.changes == []
    assert result.natural_alternative == ""
    assert "No corrections needed" in result.explanation


def test_assistant_rejects_chinese_in_english_result():
    with pytest.raises(ValueError, match="wrong language"):
        ExpressionAssistantService._parse(
            '{"corrected_text":"He is right.","explanation":"语法正确",'
            '"changes":[],"natural_alternative":""}',
            "improve",
        )
