"""Retrieval and encoding on detached snapshots, without queues or a production database."""
import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from app.modules.memory.general.actions import MemorySearch
from app.modules.memory.general.contracts import Record, Snapshot
from app.modules.memory.general.embeddings import HashingEncoder, QwenEncoder
from app.modules.memory.general.retrieval import HybridRetriever, is_current, tokens
from app.modules.memory.general.retrieval.ranking import bm25, rrf


def record(identifier, text, kind="fact", status="ACTIVE", days=0, **options):
    updated = datetime(2024, 4, 7, 3, tzinfo=UTC) + timedelta(days=days)
    return Record(identifier, kind, text, status, "room", "source", updated, updated, **options)


def indexed(encoder, *rows):
    snapshot = Snapshot(2 ** 70, records={row.id: row for row in rows})
    retriever = HybridRetriever(encoder)
    retriever.index(snapshot, list(snapshot.records))
    return retriever, snapshot


def test_keywords_and_rrf():
    assert tokens("제주도에서 Ｆ코드를 25일마다 연습") == ["제주도", "f코드", "25일", "연습"]
    docs = {"a": "쿠킹 클래스에 참가", "b": "XiaoMing은 쿠킹 클래스에 2025-11-25 참가",
            "c": "XiaoMing이 기타 수업을 신청"}
    assert bm25("2025-11-25", docs) == ["b"]
    assert set(bm25("XIAOMING", docs)) == {"b", "c"}
    assert set(bm25("클래스에서", docs)) == {"a", "b"}
    assert not bm25("사용자는", docs)
    scores = rrf(["x", "x", "y"], ["z", "y"])
    assert scores["y"] == 2 / 62 > scores["x"] == scores["z"] == 1 / 61


def test_hash_index_keyword_topic_expansion_and_deduplication():
    r, state = indexed(
        HashingEncoder(),
        record("t", "새 악보를 골랐다", "topic", title="첼로", keywords=("독주",)),
        record("a", "첫 공연을 앞두고 있다", topic_id="t"),
        record("b", "첫  공연을 앞두고 있다", topic_id="t", days=2),
        record("c", "작년에 독학을 끝냈다", status="ENDED", topic_id="t"),
        record("z", "전시회 관람을 계획 중이다"),
        record("profile", "첼로", "profile", key="profile.name"),
    )
    assert "profile" not in state.embeddings
    hits = r.search(state, MemorySearch(query="첼로"))
    assert [row.id for row in hits] == ["t", "b"]
    assert [row.id for row in r.search(state, MemorySearch(query="독주", kind="fact"))] == ["b"]
    assert {row.id for row in r.search(state, MemorySearch(query="공연"))} == {"t", "b"}
    assert not r.search(state, MemorySearch(query="첼로", kind="fact", since="2024-04-07"))
    assert not r.search(state, MemorySearch(query="원격 측정 장치"))
    assert not r.search(state, MemorySearch(query="전시회", kind="plan"))
    assert r.search(state, MemorySearch(query="독주", status="ENDED")) == [state.records["c"]]


def test_conversation_fillers_are_not_relevance_evidence():
    r, state = indexed(HashingEncoder(), record("a", "오늘 아침 챙겨 먹는 습관"),
                       record("b", "사용자는 요즘 매운 음식을 좋아하는 편이다."))
    for question in ("오늘 날씨 어때?", "내가 좋아하는 음악은 뭐야?", "사용자가 요즘"):
        assert not r.search(state, MemorySearch(query=question))
    assert r.search(state, MemorySearch(query="내가 좋아하는 음식이 뭐야?")) == [state.records["b"]]


def test_time_ranges_recent_status_and_latest_correction():
    old = record("old", "부산 출장이 예정돼 있다", status="SUPERSEDED",
                 valid_from=date(2024, 1, 3), valid_to=date(2024, 1, 5))
    new = record("new", "울산 출장이 예정돼 있다", valid_from=date(2024, 1, 6), replaces="old")
    ongoing = record("p", "전시회 준비", "plan", "SCHEDULED", scheduled_at=date(2024, 2, 1))
    r, state = indexed(HashingEncoder(), old, new, ongoing, record("undated", "외국어 공부", days=3))
    assert r.search(state, MemorySearch(query="출장")) == [new]
    assert r.search(state, MemorySearch(query="출장", includePast=True)) == [new, old]
    assert r.search(state, MemorySearch(status="SUPERSEDED", since="2024-01-03", until="2024-01-03")) == [old]
    assert r.search(state, MemorySearch(kind="fact", limit=1))[0].id == "undated"
    assert r.search(state, MemorySearch(since="2024-02-01", until="2024-04-30")) == [ongoing]
    assert r.search(state, MemorySearch(status="SCHEDULED")) == [ongoing]
    assert not r.search(state, MemorySearch(status="COMPLETED"))
    dated = replace(new, valid_to=date(2024, 3, 1))
    assert not is_current(dated, date(2024, 1, 1))
    assert is_current(dated, dated.valid_to)
    assert not is_current(dated, dated.valid_to + timedelta(days=1))


class FakeEncoder:
    """Synthetic normalized one-hot vectors encoded by their nonzero coordinate."""
    name, version, dimension, threshold = "test-only", "v1", 8, .5

    def __init__(self, coordinates):
        self.coordinates = coordinates
        self.calls = 0
        self.closed = False

    def encode_documents(self, texts):
        return [bytes([self.coordinates[t]]) for t in texts]

    def encode_query(self, text):
        self.calls += 1
        return self.coordinates[text]

    def similarity(self, query, data):
        return float(query == data[0])

    def close(self):
        self.closed = True


_RENT = "사용자는 매월 25일에 월세를 납부한다."
_INSURANCE = "사용자는 매월 15일에 자동차 보험료를 낸다."
_QUERY = "집세는 언제 내더라?"


@pytest.mark.parametrize("mismatch", [{"encoder": "other"}, {"version": "v2"}, {"dimension": 4}])
def test_semantic_only_no_cross_encoder_comparison_and_rebuild(mismatch):
    encoder = FakeEncoder({_RENT: 2, _INSURANCE: 3, _QUERY: 2, "월세": 2})
    rent = record("a", _RENT)
    r, state = indexed(encoder, rent, record("b", _INSURANCE, days=1))
    request = MemorySearch(query=_QUERY)
    assert not bm25(_QUERY, {"a": _RENT, "b": _INSURANCE})
    assert r.search(state, request) == [rent]
    for key, embedding in state.embeddings.items():
        state.embeddings[key] = replace(embedding, **mismatch)
    assert r.search(state, request) == []
    assert r.search(state, MemorySearch(query="월세")) == [rent]
    assert encoder.calls == 1
    r.index(state, list(state.records))
    assert r.search(state, request) == [rent]
    assert r.search(Snapshot(8), request) == []
    del state.records["a"]
    r.index(state, ["a"])
    r.clear(state.user_id)
    assert "a" not in state.embeddings and not r.search(state, request)
    r.close()
    assert encoder.closed


def test_degraded_search_discards_stale_vectors_and_never_logs_text(caplog):
    encoder = FakeEncoder({_RENT: 2})
    r, state = indexed(encoder, record("a", _RENT))
    # Both lookup and indexing fail with a KeyError containing the user's text.
    assert r.search(state, MemorySearch(query="월세")) == [state.records["a"]]
    state.records["a"] = record("a", _INSURANCE)
    r.index(state, ["a"])
    assert not state.embeddings
    assert r.search(state, MemorySearch(query="보험료")) == [state.records["a"]]
    assert "월세" not in caplog.text and _INSURANCE not in caplog.text


@pytest.mark.skipif(os.getenv("TEST_GENERAL_MEMORY_QWEN") != "1",
                    reason="Opt-in offline Qwen CPU test requires local weights and [qwen] dependencies")
def test_real_qwen_semantic_recall_on_cpu():
    encoder = QwenEncoder()
    rent = record("a", _RENT)
    r, state = indexed(encoder, rent, record("b", _INSURANCE),
                       record("c", "사용자는 매주 목요일 퇴근 후 피아노를 연습한다."))
    try:
        assert len(state.embeddings) == 3
        assert r.search(state, MemorySearch(query=_QUERY)) == [rent]
        assert not r.search(state, MemorySearch(query="오늘 날씨 어때?"))
    finally:
        r.close()
