"""Learned routing policy for unknown merchants."""
import time
from typing import Literal

from app.core.model_requests import ModelError
from app.schemas.classify import TransactionIn


Route = Literal["slm", "ask"]


def jeff_state(tx: TransactionIn) -> dict:
    """학습 데이터(scripts/make_jeff_data.py)와 같은 칸·형식. 칸이 다르면 학습한 판단이 안 맞는다."""
    return {
        "merchant_or_payee": tx.merchant_or_payee,
        "amount": tx.amount,
        "direction": tx.direction,
        "account_type": tx.account_type or "CARD",
        "occurred_at": tx.occurred_at.strftime("%Y-%m-%dT%H:%M"),
    }


class JeffStage:
    def __init__(self, request, timeout: float, cooldown: float, ask_threshold: float = 0.2, clock=time.monotonic, model="merchant-route"):
        self._request = request
        self._model = model
        self._timeout = timeout
        self._cooldown = cooldown
        self._ask_threshold = ask_threshold
        self._clock = clock
        self._skip_until = 0.0

    async def route(self, tx: TransactionIn) -> Route | None:
        """None = Jeff 답 없음(꺼짐·오류·쉬는 중) → 호출한 쪽이 ask로 처리."""
        if self._clock() < self._skip_until:
            return None
        payload = {"model": self._model, "state": jeff_state(tx),
                   "choices": [{"id": "slm", "description": "가맹점 단서로 소비 카테고리 선택"},
                               {"id": "ask", "description": "사용자에게 질문"}]}
        try:
            result = await self._request("jeff.decide", payload, timeout=self._timeout)
            ask = result["probabilities"]["ask"]
        except (ModelError, TimeoutError, KeyError):
            self._skip_until = self._clock() + self._cooldown
            return None
        return "ask" if ask >= self._ask_threshold else "slm"
