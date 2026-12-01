"""거래 분류 및 첫 연동의 반복지출 후보를 생성한다."""

import asyncio

from app.core.settings import Settings
from app.modules.analysis.recurring import find_recurring
from app.modules.classifier import jeff_stage, slm_stage
from app.modules.classifier.dictionary import MerchantDictionary
from app.modules.classifier.pipeline import Classifier
from app.schemas.classify import (
    ClassificationOut,
    InitialClassifyResponse,
    RecurringCandidate,
    TransactionIn,
)


def build_classifier(settings: Settings, request_model) -> Classifier:
    """사전 읽기·Jeff·sLM 큐 연결. 큐 주소가 비면 Jeff·sLM은 꺼진다 (규칙·사전만)."""
    return Classifier(
        MerchantDictionary.load(),
        question_threshold=settings.classify_question_threshold,
        fuzzy_min_score=settings.classify_fuzzy_min_score,
        jeff=jeff_stage.JeffStage(request_model, settings.jeff_timeout, settings.jeff_cooldown,
                                  settings.jeff_ask_threshold, model=settings.jeff_alias)
             if settings.jeff_requests_url else None,
        slm=slm_stage.SlmStage(request_model, settings.slm_timeout, settings.slm_cooldown, model=settings.llm_alias)
            if settings.llm_requests_url else None,
    )


async def classify(classifier: Classifier, transactions: list[TransactionIn]) -> list[ClassificationOut]:
    results = []
    for i, tx in enumerate(transactions):
        if i % 16 == 0:
            await asyncio.sleep(0)  # Bound cancellation latency for rule-only batches.
        results.append(await classifier.classify(tx))
    return results


async def classify_initial(classifier: Classifier, transactions: list[TransactionIn]) -> InitialClassifyResponse:
    """첫 계좌 연동: 3개월 전체를 분류하고 반복지출 후보까지 찾는다."""
    results = await classify(classifier, transactions)
    recurring = find_recurring(transactions, results, classifier.brand_keywords())
    return InitialClassifyResponse(results=quiet_recurring(results, recurring), recurring=recurring)


def quiet_recurring(results: list[ClassificationOut], recurring: list[RecurringCandidate]) -> list[ClassificationOut]:
    """반복지출 후보에 들어간 거래는 묻지 않는다. 같은 응답의 고정지출 블록 후보가 그 질문을 대신한다.

    예: 매달 25일 김OO에게 60만 원 → 월세 블록 후보로 보여주는데, 거래 3건마다 '누구에게 보낸 돈?'을 또 물으면 이상하다.
    카테고리는 그대로 둔다(월세 송금은 null). 블록을 확정하면 BE가 그 거래들을 정한다.
    """
    ids = {i for c in recurring for i in c.transaction_ids}
    return [r.model_copy(update={"needs_question": False, "question_type": None, "question_options": []})
            if r.transaction_id in ids and r.needs_question else r for r in results]
