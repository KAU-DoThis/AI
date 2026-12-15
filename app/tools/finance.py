"""Model-facing, bounded reads of one Job's snapshot. No backend or storage client."""
import json
from collections import defaultdict
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from app.modules.agent.tools import Tool, ToolRejected, ToolScope
from app.modules.analysis.spending import (
    coverage_status, full_months, previous_period, shift_month, spending,
)
from app.schemas.finance import Code, Day, FinanceSnapshot, Id, KST, Label, SavingGoalProposal, Won

SAVING_TOOL_NAME = "propose_saving_goal"


def proposal_check(*reads: str):
    """Validate a proposed action against the Job, independently of plan text and web data."""
    def check(arguments: dict, scope: ToolScope) -> None:
        if not scope.user_inputs:
            return  # Standalone snapshot handlers have no chat loop or user turn.
        if not scope.verified.issuperset(reads):
            raise ToolRejected("PROPOSAL_SOURCE_MISSING")
        # A read-only request or cancellation cannot be turned into a proposal
        # by a model, retrieved memory or page. Never select or invoke a tool here.
        latest = "".join(scope.user_inputs[-1].split()).rstrip("!.?~")
        if any(phrase in latest for phrase in ("제안하지마", "옮기지마", "만들지마", "조회만", "그건취소")):
            raise ToolRejected("PROPOSAL_NOT_REQUESTED")
        if latest.endswith(("알려줘", "보여줘", "확인해줘", "조회해줘", "조회", "요약해줘", "검색해줘",
                            "얼마야", "남았어", "모았어", "달성했어", "어때", "취소", "그만")):
            raise ToolRejected("PROPOSAL_NOT_REQUESTED")
    return check


class Arguments(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", hide_input_in_errors=True)


class Page(Arguments):
    limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 20
    offset: Annotated[int, Field(strict=True, ge=0, le=10000)] = 0


class CategoryFilter(Page):
    category_id: Id | None = None
    category_code: Code | None = None

    def matches_category(self, cid, code):
        return ((self.category_id is None or self.category_id == cid)
                and (self.category_code is None or self.category_code == code))


class Filter(CategoryFilter):
    start_date: Day | None = None
    end_date: Day | None = None
    merchant_keyword: Label | None = None
    min_amount: Won | None = None
    max_amount: Won | None = None
    status: Code | None = None
    context_tag: Label | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("Reversed dates")
        if self.min_amount is not None and self.max_amount is not None and self.min_amount > self.max_amount:
            raise ValueError("Reversed amounts")
        return self

    def matches(self, row, start, end, amount):
        return ((not start or row.occurred_at.date() >= start)
                and (not end or row.occurred_at.date() <= end)
                and self.matches_category(row.category_id, row.category_code)
                and (not self.merchant_keyword or self.merchant_keyword.casefold()
                     in (row.merchant_or_payee or "").casefold())
                and (self.min_amount is None or amount >= self.min_amount)
                and (self.max_amount is None or amount <= self.max_amount)
                and (not self.status or row.status == self.status)
                and (not self.context_tag or row.context_tag == self.context_tag))


class Transactions(Filter):
    direction: Literal["IN", "OUT"] | None = None
    sort: Literal["NEWEST", "OLDEST", "AMOUNT_DESC", "AMOUNT_ASC"] = "NEWEST"


class Analysis(Filter):
    group_by: Literal["CATEGORY", "MERCHANT", "MONTH", "WEEKDAY"] | None = None
    order_by: Literal["AMOUNT", "COUNT"] | None = None


def _metadata(rows, snapshot):
    return dict(available=rows is not None, source="current_request_snapshot",
                asOfDate=snapshot.today.isoformat())


def _window(snapshot, args):
    span = snapshot.coverage
    start, end = args.start_date, args.end_date
    if span:
        # A one-sided filter entirely outside the snapshot is still OUTSIDE.
        start = start or min(span.start, end or span.start)
        end = end or max(span.end, start)
    status = coverage_status(snapshot, start, end)
    meta = _metadata(snapshot.transactions, snapshot)
    meta.update(startDate=start.isoformat() if start else None, endDate=end.isoformat() if end else None,
                coverage=span.model_dump(mode="json", by_alias=True) if span else None,
                coverageStatus=status, complete=status == "COMPLETE")
    return start, end, meta


def _page(meta, key, rows, args, render):
    # Reserve space for metadata and escaping. Cursor advances by emitted rows only.
    page, budget = [], 16000
    for row in rows[args.offset:args.offset + args.limit]:
        item = render(row)
        budget -= len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
        if budget < 0:
            break
        page.append(item)
    next_offset = args.offset + len(page)
    more = next_offset < len(rows)
    meta.update(totalCount=len(rows) if meta["available"] else None,
                nextOffset=next_offset if more else None, hasMore=more)
    meta[key] = page if meta["available"] else None
    return meta


def _transaction(row):
    data = row.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"category"})
    data["spendingAmount"] = spending(row)
    return data


def get_transactions(args: Transactions, snapshot):
    start, end, result = _window(snapshot, args)
    rows = [r for r in snapshot.transactions or ()
            if (not args.direction or args.direction == r.direction) and args.matches(r, start, end, r.amount)]
    rows.sort(key=lambda r: (r.occurred_at, r.transaction_id), reverse=args.sort != "OLDEST")
    if args.sort.startswith("AMOUNT"):
        rows.sort(key=lambda r: r.amount, reverse=args.sort == "AMOUNT_DESC")
    return _page(result, "transactions", rows, args, _transaction)


def _expenses(snapshot, args, start, end):
    for row in snapshot.transactions or ():
        amount = spending(row)
        if amount is not None and args.matches(row, start, end, amount):
            yield row, amount


def _groups(args, expenses, start, months):
    totals = defaultdict(lambda: [0, 0])
    if args.group_by == "MONTH":
        if months > 120:
            raise ToolRejected("MONTH_RANGE_TOO_LONG")
        for n in range(months):
            totals[shift_month(start, n).isoformat()[:7]] = [0, 0]
    for row, amount in expenses:
        if args.group_by == "MONTH":
            key = row.occurred_at.date().isoformat()[:7]
        elif args.group_by == "WEEKDAY":
            key = "월화수목금토일"[row.occurred_at.weekday()]
        elif args.group_by == "MERCHANT":
            key = row.merchant_or_payee or "UNKNOWN"
        else:
            key = row.category_code or (f"id:{row.category_id}" if row.category_id else "UNCLASSIFIED")
        totals[key][0] += amount
        totals[key][1] += 1
    groups = [dict(key=k, amount=a, count=c) for k, (a, c) in totals.items()]
    if args.order_by or args.group_by in {"CATEGORY", "MERCHANT"}:
        column = "count" if args.order_by == "COUNT" else "amount"
        groups.sort(key=lambda g: (-g[column], -g["amount"], g["key"]))
    elif args.group_by == "WEEKDAY":
        groups.sort(key=lambda g: "월화수목금토일".index(g["key"]))
    else:
        groups.sort(key=lambda g: g["key"])
    return groups


def analyze_spending(args: Analysis, snapshot):
    start, end, result = _window(snapshot, args)
    expenses = list(_expenses(snapshot, args, start, end))
    count, total = len(expenses), sum(a for _, a in expenses)
    complete = result["complete"]
    months = full_months(start, end) if complete else 0
    result.update(observedSpending=total if result["available"] else None,
                  observedCount=count if result["available"] else None,
                  totalSpending=total if complete else None, transactionCount=count if complete else None,
                  averageSpending=total // count if count and complete else None,
                  monthlyAverage=total // months if months else None, comparison=None,
                  unclassifiedCount=sum(r.category_id is None and r.category_code is None for r, _ in expenses)
                  if result["available"] else None,
                  reviewCount=sum(r.status == "NEEDS_REVIEW" for r, _ in expenses) if result["available"] else None,
                  groupBy=args.group_by, groups=None)
    if complete and start.year > 1:
        try:
            a, b = previous_period(start, end)
        except (ValueError, OverflowError):
            a = b = None
        if a and coverage_status(snapshot, a, b) == "COMPLETE":
            previous = [v for _, v in _expenses(snapshot, args, a, b)]
            if previous:
                result["comparison"] = dict(startDate=a.isoformat(), endDate=b.isoformat(),
                                            totalSpending=sum(previous), difference=total - sum(previous))
    if args.group_by:
        groups = _groups(args, expenses, start, months)
        return _page(result, "groups", groups, args, lambda g: g)
    return result


def _tool(name, description, model, handler, *, reusable=True, check=None):
    def validate(arguments):
        return {"query": model.model_validate(arguments)}

    async def run(arguments, context):
        snapshot = context.snapshot.get("finance") or FinanceSnapshot(datetime.now(KST).date())
        return handler(arguments["query"], snapshot)

    return Tool(name, description, model.model_json_schema(), validate, run, reusable_across_inputs=reusable, check=check)


class Categories(CategoryFilter):
    category_type: Literal["EXPENSE", "TRANSFER"] | None = None


class Goals(CategoryFilter):
    status: Code | None = None


class Suggestions(CategoryFilter):
    status: Literal["PENDING", "DISMISSED", "GOAL_SET"] = "PENDING"


def _catalog(args, snapshot, source, key, predicate, *, exclude_unset=False):
    rows = [row for row in source or () if predicate(row)]
    return _page(_metadata(source, snapshot), key, rows, args,
                 lambda row: row.model_dump(mode="json", by_alias=True, exclude_unset=exclude_unset))


def get_categories(args, snapshot):
    return _catalog(args, snapshot, snapshot.categories, "categories",
                    lambda r: args.matches_category(r.category_id, r.code)
                    and (not args.category_type or args.category_type == r.category_type))


def get_saving_goals(args, snapshot):
    # Preserve explicit nulls without fabricating fields missing from this projection.
    return _catalog(args, snapshot, snapshot.goals, "savingGoals",
                    lambda r: args.matches_category(*r.category_key) and (not args.status or args.status == r.status),
                    exclude_unset=True)


def get_saving_suggestions(args, snapshot):
    return _catalog(args, snapshot, snapshot.suggestions, "savingSuggestions",
                    lambda r: args.matches_category(r.category.category_id, r.category.code)
                    and args.status == r.status)


def propose_saving_goal(args: SavingGoalProposal, snapshot: FinanceSnapshot):
    if snapshot.categories is None:
        raise ToolRejected("CATEGORIES_NOT_PROVIDED")
    category = next((c for c in snapshot.categories if c.category_id == args.category_id), None)
    if not category or category.category_type != "EXPENSE":
        raise ToolRejected("INVALID_GOAL_CATEGORY")
    if snapshot.goals is None:
        raise ToolRejected("GOALS_NOT_PROVIDED")
    for goal in snapshot.goals:
        if goal.status in {"CANCELED", "CONFIRMED", "ALLOCATED"}:
            continue
        cid, code = goal.category_key
        if cid is None and code is None:
            raise ToolRejected("GOALS_INCOMPLETE")
        if cid == category.category_id or code == category.code:
            raise ToolRejected("ACTIVE_GOAL_EXISTS" if goal.status == "ACTIVE" else "GOALS_INCOMPLETE")
    return {"status": "PROPOSAL_PREPARED", "requiresUserConfirmation": True,
            "categoryName": category.name, "savingGoalProposal": args.model_dump(by_alias=True)}


def finance_tools():
    return [
        _tool("get_transactions", "개별 거래를 KST 양끝 날짜 포함, 원금 기준으로 필터·정렬해 조회. "
              "다음 페이지는 nextOffset. complete=false이면 전체 건수가 아님.", Transactions, get_transactions),
        _tool("analyze_spending", "KST 기간 실지출·횟수·평균과 이전 기간 비교. 취소·입금·자기이체·제외 건을 빼고 "
              "더치페이는 내 몫 기준. 월·요일·가맹점·카테고리 집계, 방문 순위는 orderBy=COUNT. "
              "complete=false면 관측분뿐.", Analysis, analyze_spending),
        _tool("get_categories", "백엔드 실제 카테고리 ID·코드·이름·유형을 확인한다. 표시 순서는 ID가 아니다.",
              Categories, get_categories),
        _tool("get_saving_goals", "기존 목표의 지난달 기준·목표·실적·진행률·연결 블록을 제공된 그대로 조회한다. 진행 중은 status=ACTIVE.",
              Goals, get_saving_goals),
        _tool("get_saving_suggestions", "백엔드 절약 후보를 조회한다. 추천은 기본 PENDING만. 후보 기준액은 목표 기준액과 다르다.",
              Suggestions, get_saving_suggestions),
        _tool(SAVING_TOOL_NAME, "사용자가 절약 목표 제안을 원할 때 실제 지출 카테고리 ID 하나만 제안한다. "
              "진행 중인 목표와 중복을 확인하고 지출 카테고리가 확정된 경우에만 제안한다. "
              "금액·횟수·기간은 묻지 않는다. 성공하면 답변으로 마친다. 조건 결정과 카드 승인·등록은 백엔드와 앱이 처리한다.",
              SavingGoalProposal, propose_saving_goal, reusable=False,
              check=proposal_check("get_categories", "get_saving_goals")),
    ]
