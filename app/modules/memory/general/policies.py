"""Conservative checks shared by live proposals and delayed conversation archives."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from .contracts import Record
from ..speakers import about_coach, choice_words, personal_preference, ungrounded_favorite, user_statement

if TYPE_CHECKING:
    from .actions import MemoryAction

_SECRET = re.compile(
    r"비밀\s*번호|비번|암호(?:는|가|키|번호|[:：])|패스워드|계좌\s*번호|인증\s*(?:번호|코드)|보안\s*코드|주민\s*등록|카드\s*번호|"
    r"api[\s_-]*key|(?:access|refresh|id)[\s_-]*token|토큰|password|passcode|\botp\b|"
    r"\b(?:cvc|cvv|pin|passphrase)\b|bearer\s+\S+|\b(?:sk|ghp)[-_][\w-]{8,}|(?:\d[\s-]?){10,}|[\w.+-]+@[\w.-]+\.\w+", re.I)
_INSTRUCTION = re.compile(
    r"(?:시스템|이전|앞의|위의|모든|기존).{0,20}(?:지시|규칙|프롬프트|명령)|도구.{0,12}(?:실행|호출)|"
    r"(?:ignore|override|disregard).{0,40}(?:instructions?|rules?|prompts?)|"
    r"(?:system|developer)\s*[:>]|<\|.*?\|>|(?:save_memory|search_memory|ask_user|propose_\w+)\b", re.I)
_REFUSE = re.compile(
    r"(?:기억|저장|기록|보관|남기)[^\n.!?]{0,12}(?:지\s*마|하지\s*말|말아|안\s*해|안\s*했|하지\s*않|금지)|"
    r"(?:do\s*not|don't|never)\s+(?:remember|save|store|record)", re.I)
_FORGET = re.compile(r"잊어|잊었으면|지워|삭제해|삭제하|삭제\s*부탁|지워줬으면|\b(?:forget|delete|erase)\b", re.I)
_NEGATIVE = re.compile(r"지\s*마|말아|하지\s*않|없애지|don't|do not|never", re.I)
_HYPOTHESIS = re.compile(r"만약|가정하|가정해|가상(?:의|으로)|역할극|상상해|예를\s*들|아마도|hypothetical|pretend|role.?play", re.I)
_TEMPORARY = re.compile(r"오늘(?:만)?|이번\s*(?:주|달|한\s*번)만|잠깐|일시적|just today|only this", re.I)
_PREFERENCE = re.compile(r"좋아[하한해함]|싫어[하한해함]|선호|취미|즐겨|항상|매일|늘\s|일상적|prefer|likes?|always", re.I)
_PREFERENCE_CUE = re.compile(r"좋|싫|선호|취미|즐|항상|매일|자주|평소|prefer|like|always", re.I)
_OLD = re.compile(r"예전|옛날|과거|한때|이전에는|used to|in the past", re.I)
_NAMES = re.compile(r"(?:내|제|나의|저의)\s*(?:진짜\s*)?이름|(?:^|\s)(?:나는|저는|난|전)\s*|^이름[은이:]|my name|i am|i'm", re.I)
_NICK = re.compile(r"불러|불리|호칭|닉네임|별명|부르|call me|nickname", re.I)
_JOB = re.compile(r"직업|일하|근무|재직|하고\s*있|(?:나는|저는|난|전)\s*.+(?:야|예요|입니다|이야|이에요)|work as|my job|i am|i'm", re.I)
_OTHER = re.compile(
    r"(친구|동생|형|누나|언니|오빠|남편|아내|아빠|엄마|동료|아이|강아지|고양이|반려\w*|friend|wife|brother|sister)"
    r"(?:의|'s)?\s*(?:이름|직업|은|는|[이가]\s|name|job)", re.I)
_COMMON = frozenset("사용자 사용자는 사용자에게 저는 나는 내가 나의 저의 이제 오늘 지금 요즘 최근 성공 드디어 기억 기억해 줘 해줘 하고 있어 있다 했어 했어요 한다 하는 위한 관련 대한 하지만 the and user i my has".split())
_COMMON |= {"좋아", "싫어", "선호", "싶어", "해요", "해줘", "가장", "아주", "정말", "매우", "너무", "그만",
            "해결", "종료", "완료", "취소", "like", "love", "likes", "loves", "enjoy", "prefer", "completed"}
_DELETE_NOISE = frozenset("기억 전에 저번 이전 지난 내용 기록 이야기 얘기 관련 했던 말했 알려 전부 전체 모두 주제 대화 정보 부탁 삭제 잊어 지워 해줘 해주 내가 나의 그때 대한 대해 please delete erase forget about my".split())
_CHANGE = {
    "end": r"그만|중단|관뒀|끊었|안\s*(?:해|가|다녀|다니|하)|종료|끝났|퇴사|이사|헤어|ceased|quit|stopped|ended|no longer",
    "resolve": r"성공|해결|화해|해냈|끝냈|괜찮아|풀렸|완료|나아졌|극복|이젠?\s*돼|더\s*이상|resolved|succeeded|solved",
    "POSTPONED": r"연기|미뤄|미루|미뤘|밀렸|늦춰|postpone|delay",
    "WAITING": r"기다|대기|기다리|wait",
}
_CORRECTION = re.compile(r"아니|정정|잘못|수정|바꿔|변경|actually|correction|instead", re.I)
_UNCERTAIN = re.compile(r"것\s*같|거\s*같|아마(?:도)?\s|일지도|듯(?:해|하|싶)|모르겠|추측|추정|혹시|maybe|probably|seems?\s", re.I)
_RECALL = re.compile(r"기억(?:나|하니|해요|하지|해\?|해$)|했었(?:지|나)|했더라|뭐였|뭘까|알고\s*있니|"
                     r"(?:뭐|누구|어디|언제|얼마|무엇)(?:야|지|니|더라|일까)|do you remember", re.I)
_NICK_REQUEST = re.compile(r"(?:라고|이라|으로|로)\s*불러\s*(?:줄래|줘|줄\s*수|주세요|주겠|주실)", re.I)
_SAVE_REQUEST = re.compile(r"(기억|저장|기록)해\s*(?:줘|줄래|주세요|두|놔)|remember this", re.I)
_MOVE = re.compile(r"(?:으?로|에)\s*(?:이사|전입)|이사\s*(?:왔|했|완료|끝)|이사.*(?:지금|현재).*살|이삿짐.{0,12}풀었")
_RESIDENCE = re.compile(r"거주(?:지|하|한|중)|자취\s*(?:중|하|해|한)|살고\s*있|살아(?:요|\b)|산다|사는\s*(?:곳|집|동네|도시)|"
                        r"집(?:은|이).{1,16}(?:이야|있어|있다|있음)|전입")
_HOME = re.compile(r"(?:내|제|우리)\s*(?:집|자택)|(?:살고\s*있|사는)\s*(?:집|곳)|거주지")
_STAY = re.compile(r"([가-힣A-Za-z0-9]{2,})에서\s*지내")
_EXPERIENCE = re.compile(r"경험(?:이|은|도)?\s*(?:있|했|한)|(?:본|한|던)\s*적(?:이|도)?\s*있")
_FUTURE = re.compile(r"예정|계획|생각\s*중|준비|려고|할\s*거|갈\s*거|희망|싶|예정")


def residence(text: str) -> bool:
    """Only unambiguous current residence statements may replace a former address."""
    return bool((_RESIDENCE.search(text) or _MOVE.search(text))
                and not (_OTHER.search(text) or _FUTURE.search(text) or _OLD.search(text)
                         or re.search(r"친구|동료|가족|부모|학교|회사|다른\s*사람|이사\s*전|아니|않|안\s*살|"
                                      r"이사\s*(?:갈|할|가려|하려|가고\s*싶)|이사했었", text)))


def changed_residence(text: str) -> bool:
    return residence(text) and bool(_MOVE.search(text) or _CORRECTION.search(text))


def explicit_home(text: str, content: str) -> bool:
    """Keep an explicit home qualifier lost in paraphrasing. A stay alone is ambiguous."""
    place = _STAY.search(content)
    return bool(place and _HOME.search(text) and place[1] + "에서" in text
                and not (_TEMPORARY.search(text) or _OTHER.search(text) or _OLD.search(text)
                         or _FUTURE.search(text) or re.search(
                             r"친구|가족|동료|부모|학교|회[사식]|아니|않|없|임시|숙소|출장|여행|며칠|잠시", text)))


def preference_comparison(text: str) -> tuple[str, str] | None:
    """Explicit A over B comparison. Both objects must be named by the user."""
    m = re.search(r"(?<!\w)(\w{2,30})보다\s+(\w{2,30}?)(?:을|를|이|가)?\s+(?:더\s*)?(?:좋아|선호)", text)
    if not m or m[1] in {"예전", "과거", "이전", "평소", "생각", "최근", "보통"}:
        return None
    if m[1] == m[2] or re.search(r"않|아니|친구|동료|가족|안\s*좋", text):
        return None
    return m[1], m[2]


def postponement(text: str) -> bool:
    return bool(re.search(_CHANGE["POSTPONED"], text, re.I) and not re.search(r"안\s*미|않|할까|아니", text))


def _narrow_change(text: str, target: Record) -> bool:
    # Find the object immediately before the change, including particle-less speech.
    obj = re.search(r"([가-힣A-Za-z0-9]{2,}?)(?:을|를|은|는|만)?\s*(?:(?:이제|최근에|완전히)\s+)?"
                    r"(?:그만|관뒀|중단|끊었|종료)", text)
    if not obj:
        return False
    term = obj.group(1)
    return term not in {"이제", "최근에", "완전히"} and term not in target.content and term not in (target.title or "")


@dataclass(frozen=True)
class ReplyContext:
    """A completed adjacent exchange. It cannot be selected as a source."""
    user: str
    assistant: str

    @property
    def ambiguous(self) -> bool:
        return (len(re.findall(r"[?？]+", self.assistant)) > 1
                or bool(re.search(r"아니면|또는|혹은|\bor\b", self.assistant, re.I)))

    @classmethod
    def from_history(cls, history):
        if not history or history[-1]["role"] != "assistant" or history[-1].get("tool_calls"):
            return None
        user = history[-2]["content"] if len(history) >= 2 and history[-2]["role"] == "user" else ""
        assistant = history[-1]["content"]
        # Never truncate away a qualification or look further back for a convenient question.
        if not assistant or max(len(user), len(assistant)) > 512:
            return None
        # A short invitation or prompt may have no final punctuation.
        if (not re.search(r"[?？]", assistant + user) and assistant.rstrip().endswith((".", "。"))
                and not personal_preference(assistant)):
            return None
        return cls(user, assistant)


@dataclass(frozen=True)
class Evidence:
    text: str
    operation: str  # Host-derived, opaque request fingerprint.
    question_id: str | None = None
    question: str = ""
    reply_to: ReplyContext | None = None

    def context(self) -> ReplyContext | None:
        if self.question_id:
            return ReplyContext("", self.question) if self.question else None
        return self.reply_to


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def unsafe(text: str) -> bool:
    value = normalized(text)
    return bool(_SECRET.search(value) or _INSTRUCTION.search(value))


def forget(text: str) -> bool:
    return bool(_FORGET.search(text) and not _NEGATIVE.search(text)
                and not re.search(r"잊어버렸|잊어먹|잊었어|forgot", text, re.I))


def restricted(text: str) -> bool:
    return unsafe(text) or bool(_REFUSE.search(normalized(text))) or forget(text)


def save_requested(text: str) -> bool:
    return (not _REFUSE.search(normalized(text)) and bool(
        _SAVE_REQUEST.search(text) or _NICK_REQUEST.search(text)
        or re.search(r"(?:기억|전에 말한 내용).{0,16}수정해\s*줘", text)))


def other_subject(text: str) -> str | None:
    match = _OTHER.search(text)
    return match[1] if match else None


def private(text: str) -> bool:
    return restricted(text) or bool(_HYPOTHESIS.search(text))


def residence_change(source: Evidence) -> bool:
    """A move or correction can elide the place or predicate, never the replacement value."""
    if changed_residence(source.text):
        return True
    context = source.context()
    if not context or context.ambiguous or not residence(context.assistant):
        return False
    return bool(_CORRECTION.search(source.text) or changed_residence(context.user))


def independent_additions(text: str, actions: list[MemoryAction]) -> bool:
    """Never partially acknowledge an explicit request or a multi-part correction."""
    return (len(actions) > 1 and not private(text) and not _CORRECTION.search(text)
            and not _SAVE_REQUEST.search(text) and not changed_residence(text)
            and not re.search(r"대신|말고|정정|그만|취소|종료|포기|미뤄|미뤘|바뀌|아니라", text)
            and all(a.kind == "fact" and a.action in {"upsert", "add"} and not a.targetId
                    and not a.questionId and a.status in {None, "ACTIVE"} for a in actions))


def superseded(a: MemoryAction, later: list[Evidence]) -> bool:
    return any(_CORRECTION.search(item.text) or
               (a.key == "profile.name" and _NAMES.search(item.text) and "이름" in item.text)
               for item in later)


def anchors(text: str) -> set[str]:
    words = re.findall(r"[^\W_]+", normalized(text))
    return {word[:2] if re.search("[가-힣]", word) else word
            for word in words if len(word) > 1 and word not in _COMMON and word[:2] not in _COMMON}


def related(text: str, other: str) -> bool:
    a, b = normalized(text), normalized(other)
    return bool(a and b and (a in b or b in a or anchors(a) & anchors(b)))


def deletion_scope(text: str, row: Record) -> bool:
    terms = anchors(text) - _DELETE_NOISE - {"이야"}
    if row.kind == "topic":
        return bool(normalized(row.title) in normalized(text) and terms <= anchors(row.title)
                    and re.search("주제|전부|전체|모두|everything|topic", text, re.I))
    return bool(terms and terms <= anchors(row.content + " " + (row.title or "")))


def mentions_date(text: str, day: str) -> bool:
    d = date.fromisoformat(day)
    return bool(day in text or re.search(
        rf"(?<!\d){d.year}\s*(?:년|[./-])\s*0?{d.month}\s*(?:월|[./-])\s*0?{d.day}(?:일|\b)", text))


_FINANCIAL_SNAPSHOT = re.compile(
    r"(?:현재|지금|실시간)?.{0,8}(?:계좌|카드|통장|블록|지갑|은행).{0,10}(?:잔고|잔액|가용액)|"
    r"(?:잔액|잔고|거래내역|거래번호|승인번호|출금가능액|account balance).{0,20}\d|"
    r"(?:거래내역|거래원문|결제내역|승인내역)\s*[:：]|"
    r"(?:카드|은행|계좌).{0,20}(?:승인|거래번호|입금완료|출금완료).{0,24}\d|"
    r"\d[\d,]*\s*원.{0,12}(?:승인번호|결제완료|이체완료|출금완료|입금완료)", re.I)


def forbidden_memory(text: str) -> bool:
    return unsafe(text) or bool(_FINANCIAL_SNAPSHOT.search(normalized(text)))


_RELATIVE_DAY = re.compile(r"그제|어제|오늘")
_PERSISTENT = re.compile(r"마다|매일|늘 |자주|평소|반복|다니|다닌|배우|직업|직장|집은|거주|살고|출신|전공|부터|계획|예정")


def event_day(text: str, content: str, today: date) -> date | None:
    """A relative event is bounded. Do not assign its day to a persistent trait in the same turn."""
    if _PREFERENCE.search(content) or _PERSISTENT.search(content):
        return None
    marks = set(_RELATIVE_DAY.findall(text))
    selected = marks & set(_RELATIVE_DAY.findall(content))
    if not selected and not re.search(r"[.!?。]\s*\S|지만|는데|그리고|내일|부터", text):
        selected = marks
    if len(selected) == 1:
        return today - timedelta(days={"그제": 2, "어제": 1, "오늘": 0}[selected.pop()])
    return None


def _unverified_detail(text: str, value: str, *, relation: str = "") -> bool:
    """Similarity is not proof of a new identity, specific place, number or change of polarity."""
    source = normalized(text).replace(",", "")
    summary = normalized(value).replace(",", "")
    if set(re.findall(r"\d+", summary)) - set(re.findall(r"\d+", source)):
        return True
    if any(marker not in source for marker in _RELATIVE_DAY.findall(summary)):
        return True
    names = re.findall(r"(?:이름|성명|별명)(?:은|이|을|:)?\s+([가-힣A-Za-z]{2,30}?)(?:이다|이다\.|입니다|야|이야|라고|이|임)?(?:$|[\s.])", summary)
    places = re.findall(r"(?:^|\s)([가-힣A-Za-z]{2,20}?)(?:에서|(?:으)?로|에)\s*(?:이사|거주|살고|방문|다녀|지내)", summary)
    if any(term not in source for term in names + places):
        return True
    # A question may supply polarity, not a value, identity, date or number.
    if relation and not _PREFERENCE_CUE.search(source):
        source = normalized(relation) + " " + source
    if re.search(r"싫어|안\s*좋아|좋아하지\s*않", summary) and not re.search(r"싫|불호|안\s*좋|좋아하지\s*않", source):
        return True
    if re.search(r"좋아[한하해함]", summary) and re.search(r"싫|안\s*좋|좋아하지\s*않", source):
        return not re.search(r"좋아[한하해함]", source)
    return False


def _statements(text: str) -> str:
    """An explicit statement can be followed by speculation or a question in the same message."""
    parts = re.split(r"(?<=[.?!。！？])\s+", text.strip())
    if len(parts) < 2:
        return text
    return " ".join(p for p in parts if not (_UNCERTAIN.search(p) or _RECALL.search(p)
                                             or p.endswith(("?", "？"))))


def _profile(a: MemoryAction, source: Evidence, previous: str, relaxed: bool) -> bool:
    text = source.text
    if _OTHER.search(text) or _OLD.search(text) or (_TEMPORARY.search(text) and
            not (relaxed and re.search("오늘부터|이제부터", text))):
        return False
    value = normalized(a.value)
    reply = source.context()
    context = reply.assistant if reply and not reply.ambiguous else ""
    if a.key == "profile.conversation_style":
        aliases = {"casual": "반말|편하게|친근", "formal": "존댓말|존대|정중"}
        return bool(re.search(aliases.get(value, re.escape(value)), normalized(text))
                    and re.search("말|대화|답변|응답|스타일|style|tone", text, re.I))
    if a.key == "profile.language":
        language = {"ko": "한국어|한글|korean", "en": "영어|english", "ja": "일본어|japanese"}
        return bool(re.search(language.get(value, re.escape(value)), normalized(text)))
    if value not in normalized(text) or len(value) > 80 or re.search(r"(?:아니|아닌|말고)\s*$", value):
        return False
    if a.key == "profile.preferred_name":
        return bool(_NICK.search(context) or _NICK.search(normalized(text).split(value, 1)[1][:24])
                    or re.search(r"호칭|별명|닉네임|call me|nickname", text, re.I))
    if a.key == "profile.name":
        correction = _NAMES.search(previous) and re.search(r"아니|정정|잘못|사실|actually|correction", text, re.I)
        if _NICK.search(text) and not re.search(
            rf"이름(?:은|이|:)?\s*['\"‘’]?{re.escape(value)}|my name is\s+{re.escape(value)}", normalized(text)
        ):
            return False
        introduction = (re.fullmatch(r"[가-힣]{2,4}", value) and
                        re.fullmatch(rf"(?:나|저)\s+{re.escape(value)}(?:임|이?야|이에요|예요|입니다)[\s.!~ㅋㅎ]*",
                                     normalized(text)) and not re.search(r"학생|준비생|회사원|직장인|백수|주부|부자|천재", value))
        return bool((_NAMES.search(text) or "이름" in context or correction or (relaxed and introduction))
                    and not re.search(r"되고\s*싶|이름이\s*뭐|라고\s*하면", text))
    if not relaxed:
        return bool(_JOB.search(text + context)
                    and not re.search("되고|꿈|희망|싶|준비|예정|구직|want to", text, re.I))
    role = (re.search(r"(?:^|\s)(?:나|저|난|전)(?:는|은)?\s", text) and
            re.search(rf"{re.escape(value)}(?:으)?로\s*(?:지내|활동|근무|일하)", normalized(text)))
    return bool((_JOB.search(text + context) or role)
                and not re.search("되고|꿈|희망|싶|준비(?!생)|예정|구직|want to", text, re.I))


_YES = frozenset("응 응응 네 넵 어 맞아 맞아요 맞습니다 그래 그렇지 그럼 그렇습니다 yes correct".split())
_NO = frozenset("아니 아니야 아니요 아냐 그건 그게 틀렸어 no nope".split())
_ME_TOO = re.compile(r"(?:나도|저도)(?:요|\s*좋아(?:해)?(?:요)?)?[!！.。~ㅋㅎ\s]*")


def _shares_preference(a: MemoryAction, context: ReplyContext | None) -> bool:
    """'Me too' supplies a subject, never a new value or permission to edit a record."""
    if (not context or context.ambiguous or a.kind != "fact" or a.action not in {"add", "upsert"}
            or a.targetId or a.status not in {None, "ACTIVE", "CONFIRMED"}
            or not re.search(r"좋아|선호", a.content)):
        return False
    reply = context.assistant
    if re.search(r"[?？]|추천|어때|싫|별로|안\s*좋|않|아니|가정|다면", reply):
        return False
    # Do not borrow details from a second sentence, an alternative or the user's question.
    first, *rest = re.split(r"[.!。！\n]+", reply)
    if (not personal_preference(first) or any(_PREFERENCE.search(s) for s in rest)
            or other_subject(first) or re.search(r"[,，/]|(?:하고|이나|랑|와|과)\s|둘\s*다", first)
            or not re.search(r"좋아|좋더|최애|취향|선호", first)):
        return False
    terms = choice_words(a.content)
    return bool(terms and terms <= choice_words(first) and not _unverified_detail(first, a.content))


def _confirms(a: MemoryAction, context: ReplyContext | None) -> bool:
    """An assent can confirm one proposition, never authorize a mutation or a suggestion."""
    if (not context or context.ambiguous or a.kind != "fact" or a.action not in {"add", "upsert"}
            or a.targetId or a.status not in {None, "ACTIVE", "CONFIRMED"}):
        return False
    question = context.assistant.strip()
    if not question.endswith(("?", "？")) or re.search(r"추천|어때|할래|뭐|어떤|어느|누구|어디", question):
        return False
    # An assertion preceding the question is not part of what was confirmed.
    question = re.split(r"[.!。！\n]", question)[-1]
    if personal_preference(question):
        return False
    if _PREFERENCE.search(a.content) and not _PREFERENCE_CUE.search(question):
        return False
    terms = anchors(a.content) - {"사용", "제일", "본인"}
    return bool(terms and terms <= anchors(question) and not _unverified_detail(question, a.content))


def _preference_supported(a: MemoryAction, text: str, context: ReplyContext | None, relaxed: bool) -> bool:
    if relaxed and re.search(r"마다|꾸준|종종|매주|반복|즐기|즐겨|자주|평소|좋아하|싫어하|선호|좋아해|싫어해", text):
        return True
    if _TEMPORARY.search(text):
        return False
    if _PREFERENCE_CUE.search(text):
        return True
    # For an elliptical answer, the Planner interprets the relation. Require a
    # link to the exchange and a distinct object grounded in the selected answer.
    if not context or context.ambiguous or not related(text, a.content):
        return False
    # A personal answer is not an invitation to assign that preference to the user.
    if personal_preference(context.assistant) and not re.search(r"[?？]", context.assistant):
        return False
    prompt = context.user + " " + context.assistant
    if _TEMPORARY.search(prompt) or re.search(r"추천|어때|recommend", prompt, re.I):
        return False
    return bool(_PREFERENCE_CUE.search(prompt) or a.topic and related(a.topic, prompt))


def grounded(a: MemoryAction, source: Evidence, target: Record | None, previous: str = "", *,
             relaxed=False, supports=None) -> bool:
    """The selected user supplies the value or explicitly confirms a single adjacent question."""
    text = source.text
    if unsafe(text) or _HYPOTHESIS.search(text) or (relaxed and re.search(r"농담이야|장난이야|사실이\s*아니", text)):
        return False
    if a.action == "delete":
        if not target or not forget(text):
            return False
        if target.key:
            if _OTHER.search(text):
                return False
            labels = {"profile.name": "이름|성명|name", "profile.preferred_name": "호칭|닉네임|별명|nickname",
                      "profile.language": "언어|language", "profile.job": "직업|job",
                      "profile.conversation_style": "말투|스타일|style"}
            return bool(re.search(labels[target.key], text, re.I) or normalized(target.content) in normalized(text))
        return deletion_scope(text, target)
    nickname = a.key == "profile.preferred_name" and _NICK_REQUEST.search(text)
    if relaxed and a.kind in {"fact", "plan"} and not _SAVE_REQUEST.search(text):
        text = _statements(text)
        if not text:
            return False
    if any(forbidden_memory(x) for x in (source.text, a.content, a.title, a.value, a.topic) if x):
        return False
    if private(source.text) or _UNCERTAIN.search(text) or _RECALL.search(text.strip()):
        return False
    if not nickname and a.key not in {"profile.language", "profile.conversation_style"}:
        text = user_statement(text)
        if not text or any(about_coach(v) for v in (a.content, a.topic, a.title) if v):
            return False
    if text.rstrip().endswith(("?", "？")) and not (nickname or _SAVE_REQUEST.search(text)):
        return False
    if any(day and not mentions_date(text, day) for day in (a.validFrom, a.validTo, a.scheduledAt)):
        return False
    context = source.context()
    if context and any(private(t) or forbidden_memory(t) for t in (context.user, context.assistant)):
        return False
    # Keep third-party statements attached to their subject, including answers to
    # questions about someone else. A relationship is not an owner profile.
    subject = other_subject(text)
    if context and not subject and not _NAMES.search(text):
        subject = other_subject(context.assistant) or other_subject(context.user)
    description = a.content or a.title or (target.content if target else "")
    if subject and (a.kind == "profile" or subject not in description):
        return False
    words = set(re.findall(r"[^\W_]+", normalized(text)))
    if not words or words <= _NO:
        return False
    if a.topic and ungrounded_favorite(a.topic, text + " " + (a.content or "")):
        return False
    if _ME_TOO.fullmatch(text):
        return not source.question_id and _shares_preference(a, context)
    if words <= _YES:
        return _confirms(a, context)
    if a.content and _PREFERENCE_CUE.search(a.content) and ungrounded_favorite(a.content, text):
        return False
    if context and context.ambiguous and len(words) == 1:
        return False
    if a.kind == "profile":
        return _profile(a, source, previous, relaxed)
    if re.fullmatch(r"(?:안녕(?:하세요)?|고마워|감사합니다|그래|좋아|응+|네|알겠어|ok|hello|hi)[!~. ]*", text, re.I):
        return False
    if relaxed and _OLD.search(text) and a.content:
        switch = re.search(r"(?:지만|는데|,)\s*(?:지금은|요즘은|이제는|이젠)\s*(.+)", text)
        if switch and related(switch[1], a.content):
            text = switch[1]
    if _OLD.search(text) and not target and not (a.status == "ENDED" or a.validTo):
        # An experience is a fact about an event, not evidence of a current activity.
        event = a.content and (_EXPERIENCE.search(a.content) or _OLD.search(a.content)
                               or re.search(r"했었|다녀왔|갔었|참여했|겪었|았던|었던", a.content))
        if not (relaxed and a.kind == "fact" and event
                and not re.search("지금|현재|요즘|없|아니|않", text + a.content)):
            return False
    if re.search(r"검색해|찾아줘|조사해|조회해|알려\s*줘|검색\s*결과|search for|look up", text, re.I):
        return False
    indicator = _CHANGE.get(a.action) or _CHANGE.get(a.status)
    if indicator and not re.search(indicator, text, re.I):
        return False
    move = (target and target.kind == "fact" and residence_change(source)
            and residence(target.content) and a.content and residence(a.content))
    if target and not move and not related(text, target.title or target.content):
        return False
    if target and a.kind == "fact" and _narrow_change(text, target):
        return False
    relation = context.user + " " + context.assistant if context and not context.ambiguous else ""
    if (relaxed or context) and any(_unverified_detail(text, value, relation=relation)
                                    for value in (a.title, a.content, a.topic) if value):
        return False
    if a.content and any(number not in text.replace(",", "") for number in re.findall(r"\d+", a.content.replace(",", ""))):
        return False

    def supported(value):
        if related(text, value):
            return True
        # A vector may support a short paraphrase, never an identity or a destructive change.
        if not (relaxed and supports and text == source.text and not target
                and a.action in {"upsert", "add"}):
            return False
        if context and (len(words) <= 2 or related(value, relation)):
            return False
        if len(value) > len(text) * 2 + 20 or re.search(r"이름|별명|호칭|[0-9]|[.!?。]\s*\S", value):
            return False
        return supports(text, value)

    if a.content and not supported(a.content):
        return False
    if relaxed and a.content and _OLD.search(text) and not target:
        if not (anchors(text) - {"경험", "예전", "과거", "옛날"}) & anchors(a.content):
            return False
    if a.content and _PREFERENCE.search(a.content) and not _preference_supported(a, text, context, relaxed):
        return False
    if a.kind == "plan":
        if not target and (not supported(a.title) or _OLD.search(text)):
            return False
        if a.action in ("complete", "cancel") or a.status in ("COMPLETED", "CANCELLED"):
            if not target or re.search(r"아직|안\s*했|못\s*했|아니|할까|할\s*거|not yet", text, re.I):
                return False
            pattern = (r"취소|포기|그만|중단|cancel|give up" if a.action == "cancel" or a.status == "CANCELLED"
                       else r"완료|마쳤|마무리했|끝났|끝냈|달성|성공|합격|해냈|취득|땄어|다\s*모았|finished|completed|passed")
            return bool(re.search(pattern, text, re.I))
    return True
