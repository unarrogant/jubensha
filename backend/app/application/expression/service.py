import json
import re
from functools import cached_property

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from app.config import get_deepseek_config
from app.schemas.players import ExpressionRequest, ExpressionResponse


_CHINESE = re.compile(r"[\u3400-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")


class ExpressionAssistantService:
    """Generate or correct language without loading game or player data."""

    @cached_property
    def model(self):
        config = get_deepseek_config()
        settings = {
            "api_key": config["api_key"],
            "base_url": config["base_url"],
            "model": config.get("public_model") or config["model"],
            "temperature": 0.2,
            "timeout": 18,
            "max_retries": 0,
        }
        if config.get("thinking") in {"enabled", "disabled"}:
            settings["extra_body"] = {"thinking": {"type": config["thinking"]}}
        return ChatOpenAI(**settings)

    @staticmethod
    def validate_input(request: ExpressionRequest) -> None:
        text = request.text.strip()
        if not text:
            raise ValueError("Please enter text.")
        if request.mode == "translate" and not _CHINESE.search(text):
            raise ValueError("Chinese-to-English mode requires Chinese input.")
        if request.mode == "improve" and (not _LATIN.search(text) or _CHINESE.search(text)):
            raise ValueError("English correction mode requires English-only input.")

    @staticmethod
    def _system_prompt(mode: str, level: str) -> str:
        if mode == "translate":
            return (
                "You are an English speaking coach for a social deduction game. "
                "Translate the player's Chinese sentence into three concise, speakable English options: "
                "beginner, natural, and advanced. Preserve only the player's meaning. "
                "Do not add evidence, accusations, motives, or facts. "
                'Return only a JSON object shaped like {"variants":[{"level":"beginner",'
                '"text":"..."},{"level":"natural","text":"..."},'
                '{"level":"advanced","text":"..."}]}. All text values must be English.'
            )
        return (
            "You are an English writing coach. Analyze and improve the player's English sentence. Correct any "
            "grammar or word-choice errors and improve phrasing while preserving its meaning and level. "
            "Use English only in every field, including explanations. Do not add facts, evidence, or deductions. "
            f"Preferred style: {level}. "
            'Return only JSON shaped like {"corrected_text":"...","explanation":"...",'
            '"changes":[{"before":"...","after":"...","reason":"..."}],'
            '"natural_alternative":"..."}. If the sentence is already correct, say so in English '
            "and leave changes empty. If no changes are needed, set natural_alternative to an empty string "
            "and copy the original sentence exactly into corrected_text."
        )

    @staticmethod
    def _parse(content: object, mode: str) -> ExpressionResponse:
        if not isinstance(content, str):
            raise ValueError("The language assistant returned an invalid response.")
        text = content.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
        try:
            payload = json.loads(text)
            result = ExpressionResponse.model_validate({**payload, "mode": mode})
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            raise ValueError(
                "The language assistant could not format a response. Please try again."
            ) from error
        values = result.model_dump(exclude={"mode"})
        if any(_CHINESE.search(value) for value in _text_values(values)):
            raise ValueError("The language assistant returned text in the wrong language.")
        return result

    def assist(self, request: ExpressionRequest) -> ExpressionResponse:
        self.validate_input(request)
        response = self.model.invoke(
            [
                SystemMessage(content=self._system_prompt(request.mode, request.level)),
                HumanMessage(content=request.text.strip()),
            ]
        )
        return self._parse(response.content, request.mode)


def _text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _text_values(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _text_values(item)
