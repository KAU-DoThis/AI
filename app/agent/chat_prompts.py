"""Trusted instructions for the current request, independent of the user's wording."""

_DAILY_FIELDS = (
    ("todayAvailable", "오늘 쓸 수 있는 돈 / 오늘 얼마까지 쓸 수 있어? (하루 전체 한도)"),
    ("todaySpent", "오늘 얼마 썼어?"),
    ("remainingDays", "남은 일수"),
    ("todayRemaining", "오늘 얼마 남았어? / 오늘 더 쓸 수 있는 돈 (지출 후 잔여액)"),
)


def financial_guidance(guide: dict, *, has_history: bool) -> str:
    """Describe field availability without copying any backend values into the system prompt."""
    lines = ["[이번 요청의 하루 예산] 하루 전체 한도와 지금 더 쓸 수 있는 잔여액을 구분해. "
             "각 수치는 독립적이야. 0도 유효한 값이니 그대로 말해. 블록 잔액은 별도로 새로 조회해."]
    for key, label in _DAILY_FIELDS:
        instruction = (f"context.dailyGuide.{key} 값만 그대로 말해." if guide.get(key) is not None
                       else "‘지금은 확인할 수 없어’라고 답해. 다른 숫자를 말하거나 계산하지 마.")
        lines.append(f"- {label} → {instruction}")
    lines.append("‘더 쓸 수 있는 돈’은 이미 쓴 돈을 제외하고 남은 돈을 뜻해. 이때는 잔여액만 답해. "
                 "하루 전체 한도로 대신 답하거나 직접 빼서 계산하지 마.")
    if has_history:
        lines.append("[새 요청] 이전 대화에서 이미 알려준 잔액은 만료됐어. 똑같은 질문을 다시 받아도 "
                     "블록 잔액은 이번 요청에서 반드시 새로 조회해야 해. 하루 예산도 이번 요청의 자료만 유효해.")
    return "\n".join(lines)
