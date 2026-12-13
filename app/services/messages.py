"""One structured completion per notification. Spring owns fallback and delivery."""
import json
import re

from app.core.errors import ServiceError
from app.modules.classifier.rules import is_open_market, pg_only
from app.schemas.messages import GeneratedMessage, GeneratedQuestion, MessageGenerationRequest

_PROMPT = """너는 Fintris의 초불이야. 한국어 반말로 선택지에 맞는 짧고 다정한 질문 하나를 작성해.
누구인지, 얼마인지, 언제 어디서 결제했는지 언급하지 마. 거래 설명은 서버가 앞에 붙여.
금액, 상호, 상대방, 날짜, 상대 시점, 추측, 코드, 선택지 나열, 평가, 비난은 쓰지 마.
말투만 분위기에 맞춰. 어떤 것인지 열린 질문으로 묻고 물음표로 끝내. JSON question 한 필드만 반환해."""
_PURPOSE = {
    "UNKNOWN_ITEM": "어떤 물건이나 품목을 샀는지 물어봐.",
    "PERSONAL_TRANSFER": "돈을 보낸 용도만 물어봐.",
    "LOW_CONFIDENCE": "어떤 종류의 지출인지 물어봐.",
    "LATE_NIGHT_FOOD": "야근, 약속, 그냥 중 답할 수 있게 어떤 상황이었는지 물어봐.",
}
# Restrict generated clauses to one question purpose and safe Korean phrasing.
# The worker produces the actual clause. Nothing is sampled or substituted here.
_LEAD = r"(?:혹시)?(?:이|이번)?(?:거래|결제|내역|지출)?(?:건)?(?:은|는)?"
_ASK = (r"(?:혹시)?(?:조금|살짝|간단히|편하게|부담없이|좀)?"
        r"(?:알려|말해)(?:줄래|줄수있어|줄수있니|줄수있을까|주겠어|주면어떨까|줄까|줘)")
_NOUN_END = rf"(?:이야|야|였어|이었어|였니|이었니|일까|(?:였는지|이었는지|인지){_ASK})"
_KIND = r"(?:어떤|무슨)"
_CLAUSES = {
    "UNKNOWN_ITEM": (
        rf"{_LEAD}(?:뭘|무엇을|{_KIND}(?:걸|것을|(?:물건|상품|품목)을?))"
        rf"(?:샀|구매했|주문했|결제했)(?:어|니|는지{_ASK})"
    ),
    "PERSONAL_TRANSFER": (
        rf"(?:혹시)?(?:이|이번)?(?:송금|이체|보낸돈|거래)?(?:은|는)?{_KIND}(?:용도|목적|이유)"
        rf"(?:{_NOUN_END}|(?:으)?로(?:보낸돈|보낸거|보낸금액){_NOUN_END}|(?:으)?로(?:보냈|송금했|이체했)(?:어|니|는지{_ASK}))"
    ),
    "LOW_CONFIDENCE": (
        rf"{_LEAD}{_KIND}(?:종류의?)?(?:지출|소비|항목|비용|결제|분류|카테고리|종류){_NOUN_END}"
    ),
    "LATE_NIGHT_FOOD": (
        rf"(?:혹시)?(?:그때|그때는|이때|이때는|주문할때|결제할때|그날은)?{_KIND}(?:상황|이유|맥락){_NOUN_END}"
    ),
}


def _validate_question(kind, question):
    if not re.fullmatch(_CLAUSES[kind], question[:-1].replace(" ", "")):
        raise ValueError("Question does not match purpose")


def _tone(request):
    moods = ([request.mood] if request.mood else []) + (request.moodlets or [])
    # Descriptions and arbitrary mood names never leave the service.
    for mood in sorted(moods, key=lambda m: m.intensity if m.intensity is not None else .5, reverse=True):
        if mood.type.lower() in {"sad", "angry", "worried", "anxious", "tired", "stress", "불안", "슬픔"}:
            return "차분하고 부드럽게"
        if mood.type.lower() in {"happy", "excited", "joy", "goal_achieved", "기쁨"}:
            return "밝고 가볍게"
    return "편안하고 친근하게"


def _prefix(data):
    if data.question_type == "PERSONAL_TRANSFER":
        return f"보낸 금액은 {data.amount:,}원이야."
    name = data.merchant_or_payee or ""
    # Exact known payment brands only. Never display a partial match or raw memo.
    known = is_open_market(name.casefold()) or pg_only(name.casefold()) == name.casefold()
    label = f"{name} " if name and known and data.question_type == "UNKNOWN_ITEM" else ""
    return f"{label}결제 금액은 {data.amount:,}원이야."


class MessageGenerationService:
    def __init__(self, request_model, model):
        self.request_model = request_model
        self.model = model
        self.generators = {"CONTEXT_QUESTION": self._question}

    async def generate(self, body: MessageGenerationRequest) -> GeneratedMessage:
        return await self.generators[body.type](body)

    async def _question(self, body):
        kind = body.data.question_type
        brief = {"purpose": _PURPOSE[kind], "tone": _tone(body)}
        result = await self.request_model("llm.chat", {
            "model": self.model,
            "messages": [{"role": "system", "content": _PROMPT},
                         {"role": "user", "content": json.dumps(brief, ensure_ascii=False)}],
            "options": {"temperature": 0.3, "max_tokens": 160},
            "response_format": {"type": "json_schema", "schema": GeneratedQuestion.model_json_schema()},
        })
        try:
            question = GeneratedQuestion.model_validate(result["structured_output"]).question.strip()
            _validate_question(kind, question)
            return GeneratedMessage(title="초불이의 질문", text=f"{_prefix(body.data)} {question}")
        except (KeyError, TypeError, ValueError):
            raise ServiceError("INVALID_MODEL_RESULT") from None
