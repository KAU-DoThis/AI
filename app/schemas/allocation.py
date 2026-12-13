"""Read-only Spring snapshots and the waiting-fund proposal contract."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from pydantic.alias_generators import to_camel

from app.schemas.coach_room import BlockContext, WaitingFundContext
from app.schemas.finance import LONG_MAX, Day, Id, Label, Projection, Won
from app.schemas.jobs import RequestKey

MAX_BLOCKS = 256


class AllocationFund(WaitingFundContext):
    waiting_fund_id: Id = Field(alias="waitingFundId")
    amount: Won
    user_id: Id | None = Field(None, alias="userId")
    label: Label | None = None


class AllocationRule(Projection):
    monthly_amount: Won | None = None
    monthly_target: Won | None = None
    pay_amount: Won | None = None
    pay_day: int | None = Field(None, strict=True, ge=1, le=31)


class AllocationBlock(BlockContext):
    block_id: Id = Field(alias="blockId")
    user_id: Id | None = Field(None, alias="userId")
    name: Label
    type: Literal["SPENDING", "GOAL", "FIXED"]
    balance: Won
    capacity: Won | None = None
    target_amount: Won | None = Field(None, alias="targetAmount")
    status: Literal["SAFE", "CAUTION", "DANGER"] | None = None
    is_default: StrictBool | None = Field(None, alias="isDefault")
    due_date: Day | None = Field(None, alias="dueDate")
    d_day: int | None = Field(None, alias="dDay", strict=True, ge=-LONG_MAX - 1, le=LONG_MAX)
    rule: AllocationRule | None = None
    next_pay_date: Day | None = Field(None, alias="nextPayDate")
    shortfall_amount: Won | None = Field(None, alias="shortfallAmount")
    allocation_allowed: StrictBool = Field(alias="allocationAllowed")
    max_allocatable_amount: Won | None = Field(None, alias="maxAllocatableAmount")

    @property
    def limit(self) -> int:
        if not self.allocation_allowed:
            return 0
        # A Spring long must still represent the balance after a deposit.
        cap = self.max_allocatable_amount
        return min(LONG_MAX - self.balance, cap if cap is not None else LONG_MAX)


class AllocationProposalRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", hide_input_in_errors=True)
    user_id: Id
    request_id: RequestKey | None = None
    waiting_fund: AllocationFund
    blocks: list[AllocationBlock] = Field(max_length=MAX_BLOCKS)

    @model_validator(mode="after")
    def validate_snapshot(self):
        if len({b.block_id for b in self.blocks}) != len(self.blocks):
            raise ValueError("Duplicate block ID")
        if any(row.user_id not in (None, self.user_id) for row in [self.waiting_fund, *self.blocks]):
            raise ValueError("Snapshot owner mismatch")
        return self


class DraftItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    block_id: Id = Field(alias="blockId")
    amount: Won


class AllocationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    allocations: list[DraftItem] = Field(min_length=1, max_length=MAX_BLOCKS)
    text: str = Field(min_length=1, max_length=160)


class Allocation(DraftItem):
    amount: Won = Field(gt=0)


class AllocationProposal(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", strict=True)
    waiting_fund_id: Id
    allocations: list[Allocation]
    allocated_amount: Won
    remaining_amount: Won
    text: str = Field(min_length=1, max_length=160)
