from pydantic import BaseModel, Field
from typing import Literal


class ExpressionRequest(BaseModel):
    mode: Literal["translate", "improve"]
    text: str = Field(min_length=1, max_length=500)
    level: Literal["beginner", "natural", "advanced"] = "natural"


class ExpressionVariant(BaseModel):
    level: Literal["beginner", "natural", "advanced"]
    text: str = Field(min_length=1, max_length=1000)


class ExpressionChange(BaseModel):
    before: str = Field(min_length=1, max_length=500)
    after: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=500)


class ExpressionResponse(BaseModel):
    mode: Literal["translate", "improve"]
    variants: list[ExpressionVariant] = Field(default_factory=list)
    corrected_text: str = ""
    explanation: str = ""
    changes: list[ExpressionChange] = Field(default_factory=list)
    natural_alternative: str = ""


class PlayerJoin(BaseModel):
    name: str = Field(min_length=1, max_length=20)


class PlayerJoinResponse(BaseModel):
    stage_vote_token: str
    id: str
    name: str
    is_host: bool


class PlayerListItem(BaseModel):
    # Stable identity is required by WebRTC and by the current-speaker panel.
    # Without it FastAPI strips the id from the response, so every player
    # appears disconnected and the UI cannot match a speaking stream to a
    # character card.
    id: str
    name: str
    character_name: str | None = None
    character_avatar: str | None = None


class VocabularyAnnotation(BaseModel):
    term: str
    forms: list[str] = Field(default_factory=list)
    pronunciation: str = ""
    part_of_speech: str = ""
    meaning: str
    example: str = ""


class ScaffoldVocabularyItem(BaseModel):
    term: str
    meaning: str
    example: str = ""


class ScaffoldVocabularyGroup(BaseModel):
    category: str
    items: list[ScaffoldVocabularyItem] = Field(default_factory=list)


class ScaffoldSentenceItem(BaseModel):
    pattern: str
    meaning: str = ""


class ScaffoldSentenceGroup(BaseModel):
    category: str
    items: list[ScaffoldSentenceItem] = Field(default_factory=list)


class LanguageScaffold(BaseModel):
    source_note: str = ""
    vocabulary: list[ScaffoldVocabularyGroup] = Field(default_factory=list)
    sentence_patterns: list[ScaffoldSentenceGroup] = Field(default_factory=list)


class CharacterPrivate(BaseModel):
    public_name: str | None = None
    id: str
    name: str
    tagline: str | None = None
    avatar: str | None = None
    public_profile: str | None = None
    private_background: str | None = None
    case_background: str | None = None
    case_details: list[dict] = Field(default_factory=list)
    core_rules: list[str] = Field(default_factory=list)
    goals: list[str] = Field(default_factory=list)
    secrets: list[str] = Field(default_factory=list)
    story: list[str] = Field(default_factory=list)
    initial_information: list[str] = Field(default_factory=list)
    relationships: list[dict] = Field(default_factory=list)
    timeline: list[dict] = Field(default_factory=list)
    vocabulary: list[VocabularyAnnotation] = Field(default_factory=list)
    translations: dict[str, str] = Field(default_factory=dict)
    language_scaffold: LanguageScaffold = Field(default_factory=LanguageScaffold)
