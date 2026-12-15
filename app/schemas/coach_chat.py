"""Backend -> AI chat contract; actual mutations belong to the backend."""
from typing import Annotated, Literal

from app.schemas.jobs import RequestKey
from app.schemas.finance import FinanceFields, SavingGoalProposal

from pydantic import (
    BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_serializer, model_validator,
)

# Use the exact same financial DTOs as /room. In particular, waitingFundId
# is retained and a missing label is valid. Do not modify the room endpoint.
from app.schemas.coach_room import BlockContext, WaitingFundContext

# Keep these imports usable for code that referenced the earlier class names.
BlockSnapshot = BlockContext
WaitingFundSnapshot = WaitingFundContext

ChatText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=8000)
]


MoodType = Literal["happy", "neutral", "worried", "sad", "angry"]


class Mood(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: MoodType


class DailyGuide(BaseModel):
    """Home screen's 'today available' numbers, computed by the backend.

    The model must quote these values instead of recomputing them. Every field
    may be missing; null means the backend could not compute it.
    """
    model_config = ConfigDict(extra="ignore", populate_by_name=True, frozen=True)

    block_id: int | None = Field(default=None, alias="blockId", strict=True, gt=0)
    block_name: str | None = Field(default=None, alias="blockName", strict=True)
    block_balance: int | None = Field(default=None, alias="blockBalance", strict=True)
    today_available: int | None = Field(default=None, alias="todayAvailable", strict=True)
    today_spent: int | None = Field(default=None, alias="todaySpent", strict=True)
    today_remaining: int | None = Field(default=None, alias="todayRemaining", strict=True)
    remaining_days: int | None = Field(default=None, alias="remainingDays", strict=True, ge=0)
    # BLOCK_PERIOD (default block period) or NEXT_INCOME (until next income, planned)
    basis: str | None = Field(default=None, strict=True, max_length=64)


class CoachChatRequest(FinanceFields):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    user_id: int = Field(alias="userId", strict=True, gt=0)
    # The backend owns sessionId. Validate it but never trim/rewrite it.
    session_id: str = Field(alias="sessionId", strict=True, min_length=1)
    text: ChatText
    # Without a key every submission is a distinct input, including follow-ups.
    request_id: RequestKey | None = Field(default=None, alias="requestId")
    # None means unknown; [] means the backend confirms an empty collection.
    blocks: list[BlockContext] | None = Field(default=None, max_length=128)
    waiting_funds: list[WaitingFundContext] | None = Field(
        default=None, alias="waitingFunds", max_length=128
    )
    mood: Mood | None = None
    # None: the backend sent nothing or could not compute it (e.g. no period on the default block).
    daily_guide: DailyGuide | None = Field(default=None, alias="dailyGuide")

    def model_context(self) -> dict:
        # This travels in the user message. The coach's mood belongs only in system_context.
        context = {"todayKst": self._today.isoformat()} if self.has_finance else {}
        if self.daily_guide is not None:
            context["todayKst"] = self._today.isoformat()
            # Keep the backend DTO intact. Only get_blocks supplies current balances to the model.
            context["dailyGuide"] = self.daily_guide.model_dump(
                by_alias=True, exclude_none=True, exclude={"block_balance"},
            )
        return context

    @field_validator("session_id", "request_id")
    @classmethod
    def identifiers_are_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Identifier must not be blank")
        return value

    def snapshot(self) -> dict:
        return {
            "finance": self.finance_snapshot(),
            "blocks": None if self.blocks is None else [
                block.model_dump(by_alias=True, exclude_unset=True) for block in self.blocks
            ],
            "waitingFunds": None if self.waiting_funds is None else [
                fund.model_dump(by_alias=True, exclude_none=True) for fund in self.waiting_funds
            ],
        }


class TransferProposal(BaseModel):
    """One proposed internal budget movement, NOT an executed transfer."""
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)

    from_block_id: int = Field(alias="fromBlockId", strict=True, gt=0)
    to_block_id: int = Field(alias="toBlockId", strict=True, gt=0)
    amount: int = Field(strict=True, gt=0, description="Positive integer amount in KRW")

    @model_validator(mode="after")
    def different_blocks(self):
        if self.from_block_id == self.to_block_id:
            raise ValueError("Source and destination must be different blocks")
        return self


class CoachChatResponse(BaseModel):
    """The response consumed by Spring: no internal agent metadata."""
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strict=True, min_length=1)]
    transfer: TransferProposal | None = None
    saving_goal_proposal: SavingGoalProposal | None = Field(None, alias="savingGoalProposal")

    @model_validator(mode="after")
    def single_proposal(self):
        if self.transfer and self.saving_goal_proposal:
            raise ValueError("Only one action can be proposed")
        return self

    @model_serializer(mode="wrap")
    def compatibility(self, handler):
        data = handler(self)
        if self.saving_goal_proposal is None:
            data.pop("savingGoalProposal", None)
            data.pop("saving_goal_proposal", None)
        return data
