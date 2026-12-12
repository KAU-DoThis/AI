"""Event jobs are independent of session messages and chat interactions."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from app.modules.classifier.categories import CATEGORIES
from app.modules.classifier.pipeline import question_options
from app.schemas.classify import QuestionType
from app.schemas.coach_chat import Mood, Moodlet
from app.schemas.finance import Id, Timestamp, Won
from app.schemas.jobs import RequestKey


class ContextQuestionData(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", hide_input_in_errors=True)
    transaction_id: Id
    merchant_or_payee: str | None = Field(None, max_length=255, strict=True)
    amount: Won
    occurred_at: Timestamp
    question_type: QuestionType
    question_options: list[str] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def classifier_choices(self):
        guesses = [None]
        if self.question_type == "LOW_CONFIDENCE":
            guesses.extend(c.code for c in CATEGORIES if c.category_type == "EXPENSE")
        if not any(self.question_options == question_options(self.question_type, code) for code in guesses):
            raise ValueError("Expected unmodified classification options")
        return self


class MessageGenerationRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", hide_input_in_errors=True)
    user_id: Id
    request_id: RequestKey | None = None
    type: Literal["CONTEXT_QUESTION"]
    data: ContextQuestionData
    mood: Mood | None = None
    moodlets: list[Moodlet] | None = Field(None, max_length=8)


class GeneratedQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    question: str = Field(min_length=4, max_length=72, pattern=r"^[가-힣 ]+\?$")


class GeneratedMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=160)
