import asyncio
import threading
import time
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.model_requests import ModelError, RequestManager
from tests.fakes import FakeSQS, chat_result, until

CHAT = {"model": "default", "messages": [{"role": "user", "content": "hello"}]}
JEFF = {"model": "merchant-route", "state": {}, "choices": [
    {"id": "slm", "description": "classify"}, {"id": "ask", "description": "ask user"}]}
DECISION = {"choice": "slm", "probabilities": {"slm": .8, "ask": .2}}


@pytest.fixture
async def runtime():
    sqs = FakeSQS()
    manager = RequestManager(sqs, {"llm.chat": "llm", "jeff.decide": "jeff"},
                             "agent-replies", wait_seconds=1, capacity=2)
    manager.start()
    yield manager, sqs
    await manager.close()
    assert sqs.closed and not manager.pending.items


async def sent(sqs):
    return await asyncio.to_thread(sqs.sent.get, True, 1)


async def test_mixed_reverse_order_and_single_consumer(runtime):
    manager, sqs = runtime
    poller = manager._consumer_task
    manager.start()
    assert poller is manager._consumer_task
    tasks = [asyncio.create_task(manager.request(k, p)) for k, p in [("llm.chat", CHAT), ("jeff.decide", JEFF)]]
    envelopes = dict([await sent(sqs), await sent(sqs)])
    for queue in ("jeff", "llm"):
        req = envelopes[queue]
        assert req["reply_to"] == "agent-replies" and req["expires_at"] > time.time()
        sqs.reply(req, result=DECISION if queue == "jeff" else chat_result())
    assert await asyncio.gather(*tasks) == [chat_result(), DECISION]
    assert not manager.pending.items


async def test_cancel_timeout_send_failure_and_capacity(runtime):
    manager, sqs = runtime
    first = asyncio.create_task(manager.request("llm.chat", CHAT))
    _, req = await sent(sqs)
    second = asyncio.create_task(manager.request("jeff.decide", JEFF, timeout=.1))
    _, timed = await sent(sqs)
    with pytest.raises(ModelError, match="CAPACITY"):
        await manager.request("llm.chat", CHAT)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(TimeoutError):
        await second
    for late in [req, timed]:
        sqs.reply(late, result=chat_result())
    await asyncio.to_thread(until, lambda: len(sqs.deleted) == 2)
    sqs.fail_send = True
    with pytest.raises(ModelError, match="SEND_FAILED"):
        await manager.request("llm.chat", CHAT)
    assert not manager.pending.items and sqs.sent.empty()


async def test_ack_redelivery_malformed_orphan_and_transient_receive(runtime):
    manager, sqs = runtime
    sqs.fail_receive = True
    task = asyncio.create_task(manager.request("llm.chat", CHAT))
    _, req = await sent(sqs)
    sqs.replies.put({"Body": "bad", "ReceiptHandle": "bad"})
    sqs.fail_delete = True
    sqs.reply(req, result=chat_result())
    assert (await task)["content"] == "ok"
    sqs.reply(req, result=chat_result("again"), receipt="redelivered")
    sqs.reply({"request_id": str(uuid4())}, result=chat_result(), receipt="orphan")
    await asyncio.to_thread(until, lambda: "orphan" in sqs.deleted, 2)
    assert sqs.deleted == ["redelivered", "orphan"]


async def test_worker_failure_and_invalid_task_result(runtime):
    manager, sqs = runtime
    task = asyncio.create_task(manager.request("jeff.decide", JEFF))
    _, req = await sent(sqs)
    sqs.reply(req, ok=False, retryable=True)
    with pytest.raises(ModelError, match="MODEL_UNAVAILABLE") as err:
        await task
    assert err.value.retryable and sqs.sent.empty()
    task = asyncio.create_task(manager.request("jeff.decide", JEFF))
    _, req = await sent(sqs)
    sqs.reply(req, result={"choice": "unknown", "probabilities": {"ask": 2}})
    with pytest.raises(ModelError, match="INVALID_MODEL_RESULT"):
        await task


async def test_blocking_send_and_shutdown():
    sqs = FakeSQS()
    sqs.send_gate = threading.Event()
    manager = RequestManager(sqs, {"llm.chat": "llm"}, "agent-replies")
    manager.start()
    task = asyncio.create_task(manager.request("llm.chat", CHAT))
    await asyncio.sleep(.02)
    assert not task.done() and len(manager.pending.items) == 1
    closing = asyncio.create_task(manager.close())
    with pytest.raises(ModelError, match="SHUTDOWN"):
        await asyncio.wait_for(task, .3)
    sqs.send_gate.set()
    await closing
    assert not manager.pending.items and sqs.closed and manager._consumer_task.done()
    assert not any(t.name.startswith("model-send") for t in threading.enumerate())

def test_sdk_configuration_and_queue_topology(monkeypatch):
    import boto3
    from app.core.model_requests.transport import create_sqs
    from app.core.settings import Settings

    captured = {}

    def client(service, **kwargs):
        captured.update(kwargs)
        return service

    monkeypatch.setattr(boto3, "client", client)
    settings = Settings(sqs_wait_seconds=12, sqs_read_timeout=20, sqs_connect_timeout=4)
    assert create_sqs(settings) == "sqs"
    config = captured["config"]
    assert config.read_timeout == 20 and config.connect_timeout == 4
    assert config.retries == {"total_max_attempts": 1}
    for invalid in [{"sqs_read_timeout": 10}, {"llm_requests_url": "llm"},
                    {"llm_requests_url": "same", "model_replies_url": "same"}]:
        with pytest.raises(ValidationError):
            Settings(**invalid)


async def test_invalid_request_fails_before_pending_or_send(runtime):
    manager, sqs = runtime
    with pytest.raises(ModelError, match="UNSUPPORTED_TASK"):
        await manager.request("unknown", {})
    with pytest.raises(ModelError, match="INVALID_PAYLOAD"):
        await manager.request("llm.chat", dict(CHAT, options={"max_tokens": -1}))
    schema = {"type": "object"}
    with pytest.raises(ModelError, match="UNSUPPORTED_FEATURE"):
        await manager.request("llm.chat", dict(CHAT, tools=[{"name": "read", "description": "Read",
            "parameters": schema}], response_format={"type": "json_schema", "schema": schema}))
    assert not manager.pending.items and sqs.sent.empty()
