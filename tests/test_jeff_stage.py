from datetime import datetime

from app.modules.classifier.dictionary import MerchantDictionary
from app.modules.classifier.jeff_stage import JeffStage, jeff_state
from app.modules.classifier.pipeline import Classifier
from app.schemas.classify import TransactionIn
from app.core.model_requests import ModelError


def tx(merchant="명동연가", **kw):
    return TransactionIn(transaction_id=kw.pop("transaction_id", 1), occurred_at=datetime(2026, 10, 10, 12, 5),
                         amount=9000, direction="OUT", merchant_or_payee=merchant, account_type="CARD", **kw)


class FakeQueue:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    async def request(self, task, payload, timeout):
        self.calls.append((task, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def ok(ask_probability, choice="slm"):
    return {
        "choice": choice, "probabilities": {"slm": 1 - ask_probability, "ask": ask_probability}}


async def test_state_matches_training_format():
    # 학습 데이터와 칸·시각 형식이 같아야 학습한 판단이 맞는다
    assert jeff_state(tx()) == {"merchant_or_payee": "명동연가", "amount": 9000, "direction": "OUT",
                                "account_type": "CARD", "occurred_at": "2026-10-10T12:05"}


async def test_route_uses_ask_probability_threshold():
    async def stage(p):
        return await JeffStage(FakeQueue(ok(p)).request, 5, 60, ask_threshold=0.2).route(tx())
    assert await stage(0.19) == "slm"
    assert await stage(0.2) == "ask"  # 문턱과 같으면 묻는다
    assert await stage(0.9) == "ask"


async def test_threshold_overrides_jeff_choice():
    # Jeff가 slm을 골랐어도(ask 0.3 < slm 0.7) ask 확률이 문턱 이상이면 묻는다
    assert await JeffStage(FakeQueue(ok(0.3, choice="slm")).request, 5, 60, ask_threshold=0.2).route(tx()) == "ask"
    assert await JeffStage(FakeQueue(ok(0.3, choice="slm")).request, 5, 60, ask_threshold=0.5).route(tx()) == "slm"


async def test_worker_error_falls_back_to_question():
    assert await JeffStage(FakeQueue(ModelError("MODEL_UNAVAILABLE")).request, 5, 60).route(tx()) is None


async def test_timeout_skips_jeff_during_cooldown():
    clock, q = Clock(), FakeQueue(TimeoutError("꺼짐"))
    stage = JeffStage(q.request, 5, 60, clock=clock)
    assert await stage.route(tx()) is None
    assert await stage.route(tx()) is None and len(q.calls) == 1  # 쉬는 중 → 큐에 안 넣음
    clock.t = 61
    q.answer = ok(0.9)
    assert await stage.route(tx()) == "ask" and len(q.calls) == 2


async def test_classifier_asks_jeff_only_for_unknown():
    q = FakeQueue(ok(0.1))
    c = Classifier(MerchantDictionary.load(), 0.7, 90, jeff=JeffStage(q.request, 5, 60))
    await c.classify(tx("스타벅스 강남점"))   # 사전
    await c.classify(tx("네이버페이"))        # 간편결제 규칙
    r = await c.classify(tx("명동연가"))    # 처음 보는 가게 → Jeff
    assert [p["state"]["merchant_or_payee"] for _, p in q.calls] == ["명동연가"]
    # sLM이 붙기 전까지는 slm이어도 질문 그대로 (응답 모양 변화 없음)
    assert r.category_code is None and r.question_type == "LOW_CONFIDENCE"


def test_jeff_off_without_queue_urls():
    from app.core.settings import Settings
    from app.services.classify import build_classifier
    assert build_classifier(Settings(), None)._jeff is None
