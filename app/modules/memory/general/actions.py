"""Untrusted memory proposals and queries. Ownership is always supplied by the host."""
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .policies import preference_comparison, residence


ProfileKey = Literal["profile.name", "profile.preferred_name", "profile.conversation_style",
                     "profile.language", "profile.job"]
Kind = Literal["fact", "plan", "profile", "topic"]
Status = Literal["ACTIVE", "CONFIRMED", "ENDED", "RESOLVED", "SUPERSEDED", "PLANNED",
                 "SCHEDULED", "IN_PROGRESS", "WAITING", "COMPLETED", "CANCELLED", "POSTPONED"]
Identifier = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
Day = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"),
                AfterValidator(lambda day: date.fromisoformat(day).isoformat())]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class MemoryAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    action: Literal["upsert", "add", "merge", "update", "end", "resolve", "complete",
                    "cancel", "delete", "noop"] = "upsert"
    kind: Kind = "fact"
    key: ProfileKey | None = None
    value: str | None = Field(default=None, min_length=1, max_length=200)
    topic: Title | None = None
    title: Title | None = None
    content: str | None = Field(default=None, min_length=1, max_length=1000)
    targetId: Identifier | None = None
    targetVersion: int | None = Field(default=None, ge=1)
    status: Status | None = None
    validFrom: Day | None = None
    validTo: Day | None = None
    scheduledAt: Day | None = None
    sourceMessageSeq: int | None = Field(default=None, ge=1)
    questionId: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if self.sourceMessageSeq is not None and self.questionId is not None:
            raise ValueError("Provide a message number or a question ID")
        if self.validFrom and self.validTo and self.validFrom > self.validTo:
            raise ValueError("Invalid validity interval")
        if bool(self.targetId) != bool(self.targetVersion):
            raise ValueError("A target requires both ID and version")
        if self.action == "noop":
            return self
        if self.kind == "profile":
            if (not self.key or self.action not in {"add", "upsert", "update", "delete"}
                    or (self.action != "delete" and not self.value)):
                raise ValueError("Use a profile key and value or delete by key")
            return self
        if self.key or self.value:
            raise ValueError("Only profiles accept key/value")
        # Only the manager can bind an implicit change. It needs the selected
        # utterance and exactly one matching current owner record.
        implicit = (self.kind == "fact" and self.action == "update" and self.content
                    and (residence(self.content) or preference_comparison(self.content)))
        if not self.targetId and self.action not in {"add", "upsert"} and not (
            self.kind == "plan" and self.title or implicit
        ):
            raise ValueError("A change needs a specific target")
        if self.kind == "topic" and self.action != "delete":
            raise ValueError("Topics are derived from facts and plans")
        if self.action in {"complete", "cancel"} and self.kind != "plan":
            raise ValueError("Only a plan may be completed or cancelled")
        if self.action in {"end", "resolve"} and self.kind != "fact":
            raise ValueError("Only a fact may be ended or resolved")
        if self.kind == "plan" and not (self.title or self.targetId):
            raise ValueError("A new plan needs a title")
        if self.kind == "fact" and self.action in {"add", "upsert", "update", "merge"} and not self.content:
            raise ValueError("A fact needs content")
        return self


class MemorySearch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    key: ProfileKey | None = None
    query: str | None = Field(default=None, min_length=1, max_length=512)
    limit: int = Field(default=5, ge=1, le=20)
    kind: Kind | None = None
    status: Status | None = None
    since: Day | None = None
    until: Day | None = None
    includePast: bool = False

    @model_validator(mode="after")
    def validate_filters(self) -> Self:
        if self.since and self.until and self.since > self.until:
            raise ValueError("Invalid date range")
        if self.key and self.kind not in {None, "profile"}:
            raise ValueError("Only profiles support key lookup")
        return self
