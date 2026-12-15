"""Collect missing input. A card, approval or result must never be a pending question."""
import re
from collections.abc import Awaitable, Callable

from app.modules.agent.tools import Tool, ToolContext, ToolNotApplicable, ToolRejected, ToolScope
from app.schemas.jobs import QuestionInput
from app.tools.finance import SAVING_TOOL_NAME

PROPOSAL_QUESTIONS = frozenset({
    "PROPOSAL_CONFIRMATION_NOT_ALLOWED", "PROPOSAL_ALREADY_PREPARED", "SAVING_TERMS_NOT_REQUIRED",
})

_PROPOSAL = re.compile(
    r"이동제안|이동을?승인|옮기는제안|잔액이동|(?:블록|[0-9만천백십억]원).{0,40}(?:이동|옮)"
    r"|절약목표|제안카드|송금|이체"
)
_CLAIM = re.compile(
    r"(?:제안|절약목표|이동|이체|송금|옮기기).{0,24}(?:완료|준비가?(?:했|됐|되|끝|해[뒀놨])|만들었|생성했|등록했)"
    r"|(?:제안|확인)카드.{0,12}(?:확인|살펴|봐|눌러)"
)
_CONSENT = re.compile(
    r"승인|확정|동의|수락|등록할|이대로|그대로|진행할|진행해도|괜찮|맞(?:아|나|을까)|확인해|확인부탁|확인하실"
    r"|옮길까|옮겨도|준비됐|(?:이동|이체|송금)(?:을)?(?:할까|해도|하시겠)"
    r"|(?:제안|목표)(?:을|를)?(?:만들|생성|준비|설정|등록)(?:어도|어줄|어볼|할|해도|해줄|해볼|하시겠)"
)
_DETAIL = re.compile(
    r"얼마|어느|어떤|어디|언제|무엇|뭐|몇|누구|어떻게|무슨|중에서"
    r"|(?:금액|블록|기간|카테고리|대상|출발지|도착지)(?:[은는]$|[을를]?(?:알려|골라|선택|입력))"
)
_OTHER_TASK = re.compile(r"조회|분석|검색|포함|제외|비교|정리|표시방식")
_TERMS = re.compile(r"얼마|몇(?:만?원|번|회|건|달|개월|주)|금액|횟수|한도|목표기간|목표액|절약액")
_TERM_CHOICE = re.compile(r"\d[\d,]*만?(?:원|회|번|건|개월|주|%)")
_DECISION = re.compile(r"(?:네|예|응|아니요?|아니오|취소|거절|승인|동의|확인|진행|수락|등록|좋아|ok|yes|no)(?:하기|할래)?")
_NOTICE = re.compile(r"기다려|처리중이|진행중이|작업을완료|결과를알려드|완료했습니다")


def _compact(text: str) -> str:
    return "".join(text.lower().split()).strip(".!?~")


def claims_proposal(text: str) -> bool:
    return bool(_CLAIM.search(_compact(text)))


def _check_question(arguments: dict, scope: ToolScope, proposals: frozenset[str]) -> None:
    # Registration alone says nothing about the subject or success of a proposal.
    prepared = bool(proposals & scope.succeeded)
    question = _compact(arguments["question"])
    choices = [_compact(option) for option in arguments["options"]]
    request = _compact(scope.user_inputs[-1]) if scope.user_inputs else ""
    proposing = prepared or bool(proposals & scope.batch)
    subject = request + " " + question
    # A short follow-up such as "5만원" may answer a pending transfer question.
    # Use the actual conversation for the consent check, never the registry.
    conversation = " ".join(_compact(text) for text in scope.user_inputs)
    financial = proposing or _PROPOSAL.search(subject) or _PROPOSAL.search(conversation) or "옮겨" in conversation
    saving = SAVING_TOOL_NAME in (scope.succeeded | scope.batch) or "절약목표" in subject
    decisions_only = bool(choices) and all(_DECISION.fullmatch(choice) for choice in choices)
    detail = _DETAIL.search(question)
    other_task = _OTHER_TASK.search(question)
    asks_input = detail or other_task or re.search(r"골라|선택|알려|입력", question) or (choices and not decisions_only)

    claim = any(claims_proposal(text) for text in [question, *choices])
    if claim and detail:
        # Do not silently waive a real condition bundled with a false claim.
        raise ToolRejected("PROPOSAL_CONFIRMATION_NOT_ALLOWED")
    terms_only = bool(choices) and all(_TERM_CHOICE.search(choice) for choice in choices)
    saving_question = saving and not other_task and not re.search(r"이동|옮|출발|도착", question)
    if saving_question and (terms_only or _TERMS.search(question)):
        raise ToolNotApplicable("SAVING_TERMS_NOT_REQUIRED")

    # A choice about an independent task may be binary even in a financial plan.
    # Approval wording must not be disguised by a free-text field or custom buttons.
    approval_buttons = decisions_only and any(_CONSENT.search(choice) for choice in choices)
    consent = approval_buttons or (not detail and (_CONSENT.search(question) or decisions_only))
    if claim or (financial and consent and not other_task) or (proposing and not asks_input):
        raise ToolNotApplicable("PROPOSAL_ALREADY_PREPARED" if prepared else "PROPOSAL_CONFIRMATION_NOT_ALLOWED")
    if not asks_input and _NOTICE.search(question):
        raise ToolRejected("QUESTION_REQUIRES_INPUT")


def build_ask_user_tool(ask: Callable[[str, int, str, dict], Awaitable[dict]], *,
                        proposal_tools: frozenset[str] = frozenset()) -> Tool:
    def validate(arguments: dict) -> dict:
        return QuestionInput.model_validate(arguments).model_dump(by_alias=True)

    async def ask_user(arguments: dict, context: ToolContext) -> dict:
        return await ask(context.request_id, context.user_id, context.session_id, arguments)

    def answered(result) -> bool:
        return isinstance(result, dict) and isinstance(result.get("answer"), str) and "interruptedBy" not in result

    return Tool(
        "ask_user",
        "제공된 정보와 조회 도구로 해결할 수 없는 필수 조건·모호한 대상·작업 방향만 선택지나 자유 입력으로 묻는다. "
        "진행·결과 안내, 실패 은폐, 이미 요청한 제안의 재확인, 카드 확인·승인·실행에는 쓰지 않는다. "
        "이동은 부족한 출발·도착 블록이나 금액을, 절약 목표는 모호한 지출 카테고리만 묻는다.",
        QuestionInput.model_json_schema(), validate, ask_user,
        reusable_across_inputs=answered,
        check=lambda arguments, scope: _check_question(arguments, scope, proposal_tools),
        interaction=True,
        defer_until_answer=proposal_tools,
    )
