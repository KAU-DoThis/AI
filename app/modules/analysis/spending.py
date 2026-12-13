"""KST calendar arithmetic and spending policy shared by reports and proposals."""
from calendar import monthrange
from datetime import date, timedelta

from app.schemas.finance import FinanceSnapshot, TransactionContext

DAY = timedelta(days=1)
BASELINE_MONTHS = 3  # Back_end/dev SavingGoalCalculator, not the suggestion's baseAmount.


def shift_month(day: date, offset: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def full_months(start, end):
    if start and end and start.day == 1 and end.day == monthrange(end.year, end.month)[1]:
        return (end.year - start.year) * 12 + end.month - start.month + 1
    return 0


def previous_period(start, end):
    """Whole months, a month-to-date window, or the preceding equal number of days."""
    if months := full_months(start, end):
        return shift_month(start, -months), start - DAY
    if start.day == 1 and start.month == end.month and start.year == end.year:
        return shift_month(start, -1), shift_month(end, -1)
    return start - (end - start) - DAY, start - DAY


def coverage_status(snapshot: FinanceSnapshot, start, end):
    if snapshot.transactions is None:
        return "NOT_PROVIDED"
    span = snapshot.coverage
    if not span:
        return "UNKNOWN"
    if end < span.start or start > span.end:
        return "OUTSIDE"
    if not span.complete or start < span.start or end > span.end:
        return "PARTIAL"
    return "COMPLETE"


def spending(row: TransactionContext) -> int | None:
    # Spring includes provisional/review and unclassified rows in the total.
    if (row.direction != "OUT" or row.is_canceled or row.excluded
            or row.is_own_account_transfer or row.category_code == "SELF_TRANSFER"):
        return None
    return row.dutch_pay.my_share if row.dutch_pay else row.amount


def baseline(snapshot: FinanceSnapshot, category_id: int, start_date: date):
    month = start_date.replace(day=1)
    start, end = shift_month(month, -BASELINE_MONTHS), month - DAY
    if end >= snapshot.today or coverage_status(snapshot, start, end) != "COMPLETE":
        return None
    total = sum(spending(row) or 0 for row in snapshot.transactions
                if start <= row.occurred_at.date() <= end and row.category_id == category_id)
    return total // BASELINE_MONTHS
