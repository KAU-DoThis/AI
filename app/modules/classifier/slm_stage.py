"""Bounded category cache and cooldown for the structured classification request."""
import logging
import time

from app.core.model_requests import ModelError
from app.modules.classifier.categories import CATEGORIES
from app.services.classification_prompt import CLASSIFICATION_PROMPT
from app.schemas.classify import TransactionIn

logger = logging.getLogger("fintris.ai.slm")

_ALLOWED = frozenset(c.code for c in CATEGORIES if c.category_type == "EXPENSE")
CATEGORY_SCHEMA = {"type": "object", "properties": {
    "category_code": {"type": "string", "enum": sorted(_ALLOWED | {"UNKNOWN"})}},
    "required": ["category_code"], "additionalProperties": False}
_MAX_CACHE = 5000


def valid(code) -> str | None:
    """워커 답을 그대로 믿지 않는다: 소비 카테고리 코드만 통과 (UNKNOWN·이체 유형·지어낸 코드는 None)."""
    return code if isinstance(code, str) and code in _ALLOWED else None


class SlmStage:
    def __init__(self, request, timeout: float, cooldown: float, clock=time.monotonic, model="default"):
        self._request = request
        self._model = model
        self._timeout = timeout
        self._cooldown = cooldown
        self._clock = clock
        self._skip_until = 0.0
        self._cache: dict[tuple[str, str | None], str | None] = {}  # 같은 가게를 또 묻지 않는다

    async def category(self, tx: TransactionIn) -> str | None:
        key = (tx.merchant_or_payee or "", tx.merchant_type)
        if key in self._cache:
            return self._cache[key]
        if self._clock() < self._skip_until:
            return None
        user = f"가맹점: {key[0]}"
        if key[1]:
            user += f"\n업종: {key[1]}"
        payload = {"model": self._model, "messages": [
            {"role": "system", "content": CLASSIFICATION_PROMPT},
            {"role": "user", "content": user + "\n/no_think"}],
            "response_format": {"type": "json_schema", "schema": CATEGORY_SCHEMA},
            "options": {"temperature": 0, "max_tokens": 400}}
        try:
            result = await self._request("llm.chat", payload, timeout=self._timeout)
            code = valid(result["structured_output"]["category_code"])
        except (ModelError, TimeoutError, KeyError):
            return self._fail("model request")
        if len(self._cache) >= _MAX_CACHE:
            self._cache.clear()
        self._cache[key] = code
        return code

    def _fail(self, why: str) -> None:
        self._skip_until = self._clock() + self._cooldown
        logger.warning("slm 실패: %s → %.0fs 동안 건너뜀", why, self._cooldown)
        return None
