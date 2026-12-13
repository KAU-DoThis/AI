"""Read-only projections of the Spring DTOs. Never retain arbitrary DTO extras."""
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, PrivateAttr, StrictBool,
    StringConstraints, field_validator, model_validator,
)
from pydantic.alias_generators import to_camel

from app.modules.classifier.categories import BY_CODE, CategoryType

KST = timezone(timedelta(hours=9))
MAX_TRANSACTIONS = 3000
MAX_CHAT_BYTES = 2 * 1024 * 1024
LONG_MAX = 2**63 - 1
Id = Annotated[int, Field(strict=True, gt=0, le=LONG_MAX)]
Won = Annotated[int, Field(strict=True, ge=0, le=LONG_MAX)]
Count = Annotated[int, Field(strict=True, ge=0, le=LONG_MAX)]
Rate = Annotated[int, Field(strict=True, ge=0)] | Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
Code = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]


def _visible(value: str) -> str:
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value):
        raise ValueError("Unexpected control characters")
    return value


# Merchant labels are untrusted data. Omit identifiable payment numbers,
# external links and overt instructions before any worker sees them.
_UNSAFE_LABEL = re.compile(
    r"(?:\d[ \-]*){8,}|https?://|(?:system|assistant|developer|tool)\s*[:>]|"
    r"ignore.{0,30}(?:instructions?|prompt|previous)|(?:지시|명령|프롬프트).{0,12}(?:무시|실행|따라)|"
    r"(?:propose_|web_|get_)(?:block|saving|search|fetch|transactions)|[\r\n]",
    re.I,
)


def merchant_label(value: str | None) -> str | None:
    return None if value and _UNSAFE_LABEL.search(value) else value


Label = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=255),
                  AfterValidator(_visible)]


def _date(value):
    if type(value) is date:
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ValueError("Expected ISO calendar date")
    return date.fromisoformat(value)


def _kst(value):
    if isinstance(value, str) and re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d", value):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError("Expected ISO local or offset datetime")
    try:
        return value.astimezone(KST) if value.tzinfo else value.replace(tzinfo=KST)
    except OverflowError:
        raise ValueError("Invalid KST time") from None


Day = Annotated[date, BeforeValidator(_date)]
Timestamp = Annotated[datetime, BeforeValidator(_kst)]


class Projection(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="ignore", frozen=True, hide_input_in_errors=True)


class Coverage(Projection):
    start: Day = Field(alias="from")
    end: Day = Field(alias="to")
    complete: StrictBool

    @model_validator(mode="after")
    def ordered(self):
        if self.end < self.start:
            raise ValueError("Invalid coverage interval")
        return self


class CategoryRef(Projection):
    category_id: Id
    code: Code
    name: Label


class CategoryContext(CategoryRef):
    category_type: CategoryType = Field(validation_alias=AliasChoices("categoryType", "type"))

    @model_validator(mode="before")
    @classmethod
    def check_aliases(cls, value):
        if isinstance(value, dict) and "categoryType" in value and "type" in value and value["type"] != value["categoryType"]:
            raise ValueError("Conflicting category types")
        return value

    @model_validator(mode="after")
    def check_type(self):
        seed = BY_CODE.get(self.code)
        if seed and seed.category_type != self.category_type:
            raise ValueError("Category type does not match code")
        return self


class BlockRef(Projection):
    block_id: Id
    name: Label


class DutchPay(Projection):
    my_share: Won


class TransactionContext(Projection):
    transaction_id: Id
    occurred_at: Timestamp
    amount: Won
    direction: Literal["IN", "OUT"]
    merchant_or_payee: Label | None = None
    account_type: Literal["CARD", "BANK"] | None = None
    category: CategoryRef | None = None
    category_id: Id | None = None
    category_code: Code | None = None
    status: Code | None = None
    classified_by: Code | None = None
    context_tag: Label | None = None
    excluded: StrictBool = False
    is_canceled: StrictBool = False
    is_own_account_transfer: StrictBool = False
    dutch_pay: DutchPay | None = None
    block: BlockRef | None = None

    _safe_merchant = field_validator("merchant_or_payee")(merchant_label)

    @model_validator(mode="after")
    def check_transaction(self):
        if self.dutch_pay and self.dutch_pay.my_share > self.amount:
            raise ValueError("Invalid personal share")
        if self.category and (self.category_id not in (None, self.category.category_id)
                              or self.category_code not in (None, self.category.code)):
            raise ValueError("Conflicting category fields")
        return self

    def resolve(self, ids, codes):
        cid = self.category.category_id if self.category else self.category_id
        code = self.category.code if self.category else self.category_code
        if cid is not None and code is not None:
            if ids.setdefault(cid, code) != code or codes.setdefault(code, cid) != cid:
                raise ValueError("Inconsistent category reference")
        return cid, code


class SavingGoalContext(Projection):
    """Chat fields and the nested goal API projection, without guessing a baseline period."""
    saving_goal_id: Id | None = None
    category_id: Id | None = None
    category_code: Code | None = None
    category_name: Label | None = None
    start_date: Day
    end_date: Day
    days_left: Annotated[int, Field(strict=True)] | None = None
    last_month_amount: Won | None = None
    last_month_count: Count | None = None
    average_amount: Won | None = None
    target_amount: Won | None = None
    target_count: Count | None = None
    spent_amount: Won | None = None
    spent_count: Count | None = None
    progress_rate: Rate | None = None
    expected_saving: Won | None = None
    status: Code | None = None
    linked_block: BlockRef | None = None
    suggestion_id: Id | None = None
    confirmed_saving: Won | None = None
    waiting_fund_id: Id | None = None
    # Keep these under their original names even on pre-migration records.
    category: CategoryRef | None = None
    base_amount: Won | None = None
    base_count: Count | None = None
    spent: Won | None = None

    @property
    def category_key(self) -> tuple[int | None, str | None]:
        if self.category:
            return self.category.category_id, self.category.code
        return self.category_id, self.category_code

    @model_validator(mode="after")
    def check_goal(self):
        if self.end_date < self.start_date:
            raise ValueError("Invalid goal period")
        if not (self.category or self.category_id or self.category_code or self.category_name):
            raise ValueError("Missing goal category")
        if self.category and (self.category_id not in (None, self.category.category_id)
                              or self.category_code not in (None, self.category.code)
                              or self.category_name not in (None, self.category.name)):
            raise ValueError("Conflicting goal category")
        if self.spent is not None and self.spent_amount not in (None, self.spent):
            raise ValueError("Conflicting goal spending")
        return self


class SavingSuggestionContext(Projection):
    suggestion_id: Id
    category: CategoryRef
    reason: Literal["INCREASED", "REPEATED", "DUPLICATE"]
    reason_label: Label
    action: Label
    base_amount: Won
    base_count: Label | None = None
    expected_saving: Won
    status: Literal["PENDING", "DISMISSED", "GOAL_SET"]


@dataclass(frozen=True, slots=True)
class FinanceSnapshot:
    today: date
    coverage: Coverage | None = None
    transactions: tuple[TransactionContext, ...] | None = None
    categories: tuple[CategoryContext, ...] | None = None
    goals: tuple[SavingGoalContext, ...] | None = None
    suggestions: tuple[SavingSuggestionContext, ...] | None = None

    def __deepcopy__(self, memo):
        # Tuples of frozen projections with immutable leaves only. ToolExecutor
        # still isolates mutable block/fund dictionaries and every receipt.
        return self


def _tuple(rows):
    return None if rows is None else tuple(rows)


class FinanceFields(BaseModel):
    _today: date = PrivateAttr(default_factory=lambda: datetime.now(KST).date())
    transactions: list[TransactionContext] | None = Field(None, max_length=MAX_TRANSACTIONS)
    transaction_coverage: Coverage | None = Field(None, alias="transactionCoverage")
    categories: list[CategoryContext] | None = Field(None, max_length=128)
    saving_goals: list[SavingGoalContext] | None = Field(None, alias="savingGoals", max_length=256)
    saving_suggestions: list[SavingSuggestionContext] | None = Field(None, alias="savingSuggestions", max_length=256)

    @model_validator(mode="after")
    def reconcile(self):
        for rows, attr in ((self.transactions, "transaction_id"), (self.categories, "category_id"),
                           (self.categories, "code"), (self.saving_goals, "saving_goal_id"),
                           (self.saving_suggestions, "suggestion_id")):
            keys = [key for r in rows or () if (key := getattr(r, attr)) is not None]
            if len(set(keys)) != len(keys):
                raise ValueError("Duplicate snapshot identifier")
        ids, codes = {}, {}
        references = [(c.category_id, c.code) for c in self.categories or ()]
        references.extend((s.category.category_id, s.category.code) for s in self.saving_suggestions or ())
        references.extend(g.category_key for g in self.saving_goals or ())
        for cid, code in references:
            if cid is None or code is None:
                continue
            if ids.setdefault(cid, code) != code or codes.setdefault(code, cid) != cid:
                raise ValueError("Inconsistent category reference")
        period = self.transaction_coverage
        for row in self.transactions or ():
            if period and not period.start <= row.occurred_at.date() <= period.end:
                raise ValueError("Transaction outside declared coverage")
            row.resolve(ids, codes)
        if self.transactions:
            # Resolve both directions, including references learned from later rows.
            resolved = []
            for row in self.transactions:
                cid, code = row.resolve(ids, codes)
                resolved.append(row.model_copy(update={"category_id": cid or codes.get(code),
                                                       "category_code": code or ids.get(cid)}))
            self.transactions = resolved
        return self

    @property
    def has_finance(self) -> bool:
        return any(getattr(self, key) is not None for key in FinanceFields.model_fields)

    def finance_snapshot(self) -> FinanceSnapshot:
        return FinanceSnapshot(self._today, self.transaction_coverage, _tuple(self.transactions),
                               _tuple(self.categories), _tuple(self.saving_goals), _tuple(self.saving_suggestions))


class SavingGoalProposal(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", frozen=True)
    category_id: Id
