import pytest
from fastapi.testclient import TestClient


TEST_TOKEN = "test-only-internal-token"


@pytest.fixture(scope="session")
def classifier():
    from app.modules.classifier.dictionary import MerchantDictionary
    from app.modules.classifier.pipeline import Classifier
    return Classifier(MerchantDictionary.load(), question_threshold=0.7, fuzzy_min_score=90)


@pytest.fixture()
def client(monkeypatch):
    """분류 API용. 내부 API라 X-Internal-Token 헤더를 기본으로 붙인다."""
    monkeypatch.setenv("FINTRIS_INTERNAL_TOKEN", TEST_TOKEN)
    from app.main import create_app
    from app.core.settings import Settings
    app = create_app(Settings())

    with TestClient(app, headers={"X-Internal-Token": TEST_TOKEN}) as c:
        yield c

@pytest.fixture
def queue_api(monkeypatch, request, tmp_path):
    from app.main import create_app
    from app.core.settings import Settings
    from tests.fakes import FakeSQS

    monkeypatch.setenv("FINTRIS_INTERNAL_TOKEN", TEST_TOKEN)
    sqs = FakeSQS()
    options = {"chat_memory_path": str(tmp_path / "agent-memory.sqlite3"), **getattr(request, "param", {})}
    settings = Settings(jeff_requests_url="jeff", llm_requests_url="llm", model_replies_url="agent-replies",
                        **options)
    app = create_app(settings, lambda _: sqs)
    with TestClient(app, headers={"X-Internal-Token": TEST_TOKEN}) as client:
        yield client, sqs
    assert sqs.closed
