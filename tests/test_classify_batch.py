import pytest

from app.modules.classifier.categories import BY_CODE
from tests.fakes import finished


def row(i, **changes):
    return {**dict(transactionId=i, occurredAt="2026-11-05T22:00:00+09:00", amount=30000, direction="OUT",
                   accountType="CARD", isCanceled=False, isOwnAccountTransfer=False,
                   merchantOrPayee="배달의민족"), **changes}


@pytest.mark.parametrize("suffix", ["", "/initial"])
def test_batch_and_context_invariants(queue_api, suffix):
    client, sqs = queue_api
    cases = [{}, {"accountType": "BANK", "merchantOrPayee": "테스트수취인"},
             {"merchantOrPayee": "네이버페이"}, {"merchantOrPayee": None},
             {"isCanceled": True, "merchantOrPayee": "아주낯선미분류처"}, {"isCanceled": True},
             {"isOwnAccountTransfer": True}, {"direction": "IN"}, {"merchantOrPayee": "카카오택시"},
             {"accountType": "BANK", "merchantOrPayee": "테스트수취인", "amount": 9999}]
    rows = [row(500-i, **cases[i % 10]) for i in range(100)]
    receipt = client.post("/internal/v1/classify" + suffix, json=dict(userId=7, transactions=rows))
    assert receipt.status_code == 202
    result = finished(client, receipt)["result"]
    results = result["results"]
    assert [r["transactionId"] for r in results] == [t["transactionId"] for t in rows]
    assert [r["questionType"] for r in results[:4]] == [
        "LATE_NIGHT_FOOD", "PERSONAL_TRANSFER", "UNKNOWN_ITEM", "LOW_CONFIDENCE"]
    assert results[0]["questionOptions"] == ["야근", "약속", "그냥"]
    assert results[3]["categoryCode"] is None
    assert all(r["excluded"] for r in results[4:8])
    assert results[6]["categoryCode"] == "SELF_TRANSFER"
    assert results[8]["categoryCode"] == "TRANSPORT"
    assert results[9]["categoryCode"] == "ETC" and not results[9]["needsQuestion"]
    for r in results:
        options = r["questionOptions"]
        assert r["needsQuestion"] == bool(r["questionType"]) == bool(options)
        assert not (r["excluded"] and r["needsQuestion"])
        assert len(set(options)) == len(options)
        if r["questionType"] != "LATE_NIGHT_FOOD":
            assert set(options) <= set(BY_CODE) - {"SELF_TRANSFER"}
    if suffix:
        assert result["recurring"] == []
    assert sqs.sent.empty()


@pytest.mark.parametrize("queue_api", [{"classify_question_threshold": 1}], indirect=True)
def test_canceled_never_recurs_or_asks_even_at_high_threshold(queue_api):
    client, sqs = queue_api
    rows = [row(i, isCanceled=True, occurredAt=f"2026-{i:02}-05T22:00:00", merchantOrPayee="티빙")
            for i in (8, 9, 10)] + [row(11, direction="IN"), row(12, amount=-10)]
    result = finished(client, client.post("/internal/v1/classify/initial", json=dict(transactions=rows)))["result"]
    assert not result["recurring"]
    assert all(r["excluded"] and not r["needsQuestion"] for r in result["results"])
    assert sqs.sent.empty()


@pytest.mark.parametrize("failure", ["jeff", "llm"])
def test_worker_failure_keeps_unknown_row_and_order(queue_api, failure):
    client, sqs = queue_api
    rows = [row(33, merchantOrPayee="아주낯선미분류처"), row(10, isCanceled=True)]
    receipt = client.post("/internal/v1/classify", json=dict(userId=7, transactions=rows))
    queue, req = sqs.sent.get(timeout=1)
    assert queue == "jeff"
    if failure == "llm":
        sqs.reply(req, result={"choice": "slm", "probabilities": {"ask": .1, "slm": .9}})
        req = sqs.next_llm()
    sqs.reply(req, ok=False)
    results = finished(client, receipt)["result"]["results"]
    assert [r["transactionId"] for r in results] == [33, 10]
    assert results[0]["questionType"] == "LOW_CONFIDENCE" and results[0]["categoryCode"] is None
    assert not results[1]["needsQuestion"] and sqs.sent.empty()
