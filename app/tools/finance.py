"""Model-facing, bounded reads of one Job's snapshot. No backend or storage client."""
import json
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from app.modules.agent.tools import Tool, ToolRejected
from app.modules.analysis.spending import (
    baseline, coverage_status, full_months, previous_period, shift_month, spending,
)
from app.schemas.finance import Code, Day, FinanceSnapshot, Id, KST, LONG_MAX, Label, SavingGoalProposal, Won

SAVING_TOOL_NAME = "propose_saving_goal"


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


def get_transactions(args: Transactions, snapshot, blocks):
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


def analyze_spending(args: Analysis, snapshot, blocks):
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


def _tool(name, description, model, handler, *, reusable=True):
    def validate(arguments):
        return {"query": model.model_validate(arguments)}

    async def run(arguments, context):
        snapshot = context.snapshot.get("finance") or FinanceSnapshot(datetime.now(KST).date())
        return handler(arguments["query"], snapshot, context.snapshot.get("blocks"))

    return Tool(name, description, model.model_json_schema(), validate, run, reusable_across_inputs=reusable)


class Categories(CategoryFilter):
    category_type: Literal["EXPENSE", "TRANSFER"] | None = None


class Goals(CategoryFilter):
    status: Code | None = None


class Suggestions(CategoryFilter):
    status: Literal["PENDING", "DISMISSED", "GOAL_SET"] = "PENDING"


def _catalog(args, snapshot, source, key, predicate):
    rows = [row for row in source or () if predicate(row)]
    return _page(_metadata(source, snapshot), key, rows, args,
                 lambda row: row.model_dump(mode="json", by_alias=True))


def get_categories(args, snapshot, blocks):
    return _catalog(args, snapshot, snapshot.categories, "categories",
                    lambda r: args.matches_category(r.category_id, r.code)
                    and (not args.category_type or args.category_type == r.category_type))


def get_saving_goals(args, snapshot, blocks):
    return _catalog(args, snapshot, snapshot.goals, "savingGoals",
                    lambda r: args.matches_category(r.category.category_id, r.category.code)
                    and (not args.status or args.status == r.status))


def get_saving_suggestions(args, snapshot, blocks):
    return _catalog(args, snapshot, snapshot.suggestions, "savingSuggestions",
                    lambda r: args.matches_category(r.category.category_id, r.category.code)
                    and args.status == r.status)


class GoalArguments(Arguments):
    category_id: Id
    target_amount: Won
    start_date: Day | None = None
    end_date: Day | None = None
    linked_block_id: Id | None = None
    suggestion_id: Id | None = None


def propose_saving_goal(args, snapshot, blocks):
    category = next((c for c in snapshot.categories or () if c.category_id == args.category_id), None)
    if not category or category.category_type != "EXPENSE":
        raise ToolRejected("INVALID_GOAL_CATEGORY")
    if snapshot.goals is None:
        raise ToolRejected("GOALS_NOT_PROVIDED")
    if any(g.category.category_id == args.category_id and g.status == "ACTIVE" for g in snapshot.goals):
        raise ToolRejected("ACTIVE_GOAL_EXISTS")
    if args.suggestion_id is not None and not any(
        s.suggestion_id == args.suggestion_id and s.status == "PENDING" and s.category.category_id == args.category_id
        for s in snapshot.suggestions or ()
    ):
        raise ToolRejected("INVALID_SUGGESTION")
    if args.linked_block_id is not None:
        matches = [b for b in blocks or () if b["blockId"] == args.linked_block_id]
        if len(matches) != 1 or matches[0].get("type") != "GOAL":
            raise ToolRejected("INVALID_GOAL_BLOCK")
    start = args.start_date or snapshot.today
    try:
        end = args.end_date or shift_month(start, 1) - timedelta(days=1)
        if end < start or end < snapshot.today:
            raise ToolRejected("INVALID_GOAL_PERIOD")
        base = baseline(snapshot, category.category_id, start)
    except (ValueError, OverflowError):
        raise ToolRejected("INVALID_GOAL_PERIOD") from None
    if base is None or base > LONG_MAX:
        raise ToolRejected("BASELINE_UNAVAILABLE")
    if args.target_amount >= base:
        raise ToolRejected("TARGET_NOT_BELOW_BASELINE")
    proposal = SavingGoalProposal(
        categoryId=category.category_id, categoryCode=category.code, categoryName=category.name,
        baseAmount=base, targetAmount=args.target_amount, expectedSaving=base - args.target_amount,
        startDate=start, endDate=end, linkedBlockId=args.linked_block_id, suggestionId=args.suggestion_id,
        requiresUserConfirmation=True,
    )
    return {"status": "PROPOSAL_PREPARED", "requiresUserConfirmation": True,
            "savingGoalProposal": proposal.model_dump(mode="json", by_alias=True)}


def finance_tools():
    return [
        _tool("get_transactions", "개별 거래를 KST 양끝 날짜 포함, 원금 기준으로 필터·정렬해 조회. "
              "다음 페이지는 nextOffset. complete=false이면 전체 건수가 아님.", Transactions, get_transactions),
        _tool("analyze_spending", "KST 기간 실지출·횟수·평균과 이전 기간 비교. 취소·입금·자기이체·제외 건을 빼고 "
              "더치페이는 내 몫 기준. 월·요일·가맹점·카테고리 집계, 방문 순위는 orderBy=COUNT. "
              "complete=false면 관측분뿐.", Analysis, analyze_spending),
        _tool("get_categories", "백엔드 실제 카테고리 ID·코드·이름·유형을 확인한다. 표시 순서는 ID가 아니다.",
              Categories, get_categories),
        _tool("get_saving_goals", "절약 목표의 지출·진행률·연결 블록을 확인한다. 진행 중만 보면 status=ACTIVE.",
              Goals, get_saving_goals),
        _tool("get_saving_suggestions", "백엔드 절약 후보를 조회한다. 추천은 기본 PENDING만. 후보 기준액은 목표 기준액과 다르다.",
              Suggestions, get_saving_suggestions),
        _tool(SAVING_TOOL_NAME, "카테고리 전체의 목표 지출액(원)을 제안만 한다. 직전 3개월 평균보다 작아야 한다. "
              "기준·예상액은 서버 계산. 직접 제안은 suggestionId 생략, 연결은 GOAL 블록만 가능.",
              GoalArguments, propose_saving_goal, reusable=False),
    ]
