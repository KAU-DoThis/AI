import asyncio
import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from uuid import uuid4

from pydantic import ValidationError

from app.core.errors import ServiceError
from app.core.settings import validate_queue_routes
from app.protocols.worker import REQUEST, RESPONSE, Failure, WorkerRequest, validate_result
from app.protocols.json_output import strict_object

log = logging.getLogger(__name__)


class ModelError(ServiceError):
    pass


class InvalidStructuredJSON(ModelError):
    """Internal transport signal. Keep the existing public failure category."""
    invalid_json = True

    def __init__(self):
        super().__init__("INFERENCE_FAILED")


class ModelTimeout(ModelError, TimeoutError):
    def __init__(self):
        super().__init__("MODEL_TIMEOUT")


# Worker-provided messages are private. Only published codes go to the backend.
WORKER_CODES = {"MODEL_UNAVAILABLE", "MODEL_TIMEOUT", "EXPIRED_REQUEST", "UNSUPPORTED_MODEL",
                "UNSUPPORTED_TASK", "UNSUPPORTED_FEATURE", "INVALID_PAYLOAD", "INFERENCE_FAILED",
                "SEARCH_FAILED", "FETCH_FAILED", "PAGE_UNAVAILABLE", "URL_BLOCKED"}


@dataclass
class Pending:
    request: WorkerRequest
    deadline: float
    future: asyncio.Future


class PendingRequestManager:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.items: dict[str, Pending] = {}

    def register(self, request, deadline):
        if len(self.items) >= self.capacity:
            raise ModelError("MODEL_CAPACITY")
        item = Pending(request, deadline, asyncio.get_running_loop().create_future())
        self.items[request.request_id] = item
        return item

    def close(self):
        for item in self.items.values():
            if not item.future.done():
                item.future.set_exception(ModelError("MODEL_SHUTDOWN"))
        self.items.clear()


class ResultConsumer:
    def __init__(self, sqs, queue, pending, wait_seconds):
        self.sqs = sqs
        self.queue = queue
        self.pending = pending
        self.wait_seconds = wait_seconds
        self.stopping = asyncio.Event()

    def dispatch(self, body) -> bool:
        try:
            data = strict_object(body)
            response = RESPONSE.validate_python(data)
        except (TypeError, ValueError, RecursionError):
            log.warning("Malformed result envelope retained for redrive")
            return False
        item = self.pending.items.get(response.request_id)
        if item is None or item.future.done():
            return True
        if asyncio.get_running_loop().time() >= item.deadline:
            item.future.set_exception(ModelTimeout())
        elif isinstance(response, Failure):
            structured = getattr(item.request.payload, "response_format", None)
            if structured and (response.error.code == "INVALID_MODEL_JSON" or (
                response.error.code == "INFERENCE_FAILED" and response.error.message == "INVALID_MODEL_JSON"
            )):
                item.future.set_exception(InvalidStructuredJSON())
                return True
            code = response.error.code if response.error.code in WORKER_CODES else "WORKER_FAILED"
            item.future.set_exception(ModelError(code, retryable=response.error.retryable))
        else:
            try:
                result = validate_result(item.request, response.result)
            except ValueError:
                item.future.set_exception(ModelError("INVALID_MODEL_RESULT"))
            else:
                item.future.set_result(result)
        return True

    async def run(self):
        delay = 0.25
        while not self.stopping.is_set():
            try:
                batch = await asyncio.to_thread(
                    self.sqs.receive_message, QueueUrl=self.queue,
                    WaitTimeSeconds=self.wait_seconds, MaxNumberOfMessages=10,
                )
                for msg in batch.get("Messages", []):
                    if self.dispatch(msg.get("Body")):
                        try:
                            await asyncio.to_thread(self.sqs.delete_message, QueueUrl=self.queue,
                                                    ReceiptHandle=msg["ReceiptHandle"])
                        except Exception:
                            log.warning("Result ACK failed; awaiting redelivery")
                delay = 0.25
            except Exception:
                log.warning("Result receive failed")
                try:
                    await asyncio.wait_for(self.stopping.wait(), delay)
                except TimeoutError:
                    pass
                delay = min(8, delay * 2)


class RequestManager:
    def __init__(self, sqs, routes, reply_url, *, capacity=128, timeout=45, wait_seconds=10):
        if not routes:
            raise ValueError("At least one worker queue is required")
        validate_queue_routes(routes, reply_url)
        if capacity < 1 or not math.isfinite(timeout) or timeout <= 0 or not 1 <= wait_seconds <= 20:
            raise ValueError("Invalid model request limits")
        self.sqs, self.routes, self.reply_url = sqs, dict(routes), reply_url
        self.timeout = timeout
        self.pending = PendingRequestManager(capacity)
        self.consumer = ResultConsumer(sqs, reply_url, self.pending, wait_seconds)
        self._sender = ThreadPoolExecutor(max_workers=min(16, capacity), thread_name_prefix="model-send")
        self._sends = set()
        self._consumer_task = None
        self._closed = False

    def start(self):
        if self._closed:
            raise ModelError("MODEL_SHUTDOWN")
        if self._consumer_task is None:
            self._consumer_task = asyncio.create_task(self.consumer.run(), name="model-result-consumer")

    async def request(self, task: str, payload: dict, timeout: float | None = None) -> dict:
        if self._closed or self._consumer_task is None or self._consumer_task.done():
            raise ModelError("MODEL_UNAVAILABLE")
        if task not in self.routes:
            raise ModelError("UNSUPPORTED_TASK")
        duration = self.timeout if timeout is None else timeout
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid request timeout")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + duration
        try:
            envelope = REQUEST.validate_python({
                "version": 1, "task": task, "payload": payload, "request_id": str(uuid4()),
                "reply_to": self.reply_url, "expires_at": math.ceil(time.time() + duration),
            })
            body = json.dumps(envelope.model_dump(by_alias=True), ensure_ascii=False, allow_nan=False)
        except ValidationError as exc:
            if any(e["type"] == "unsupported_feature" for e in exc.errors(include_input=False)):
                raise ModelError("UNSUPPORTED_FEATURE") from None
            raise ModelError("INVALID_PAYLOAD") from None
        except ValueError:
            raise ModelError("INVALID_PAYLOAD") from None
        if loop.time() >= deadline:
            raise ModelTimeout()
        if len(body.encode()) > 256 * 1024:
            raise ModelError("MODEL_REQUEST_TOO_LARGE")
        if len(self._sends) >= self.pending.capacity:
            raise ModelError("MODEL_CAPACITY")
        item = self.pending.register(envelope, deadline)
        sending = None
        try:
            sending = self._sender.submit(self.sqs.send_message, QueueUrl=self.routes[task], MessageBody=body)
            send = asyncio.wrap_future(sending)
            self._sends.add(send)

            def sent(done):
                self._sends.discard(done)
                if not done.cancelled() and done.exception() and not item.future.done():
                    item.future.set_exception(ModelError("MODEL_SEND_FAILED"))

            send.add_done_callback(sent)
            async with asyncio.timeout_at(deadline):
                return await item.future
        except TimeoutError:
            raise ModelTimeout() from None
        finally:
            if sending is not None:
                sending.cancel()  # Drops a queued SDK call; an in-flight send may still succeed.
            self.pending.items.pop(envelope.request_id, None)
            item.future.cancel()

    async def close(self):
        self._closed = True
        self.pending.close()
        self.consumer.stopping.set()
        if self._consumer_task is not None:
            await self._consumer_task
        await asyncio.to_thread(self._sender.shutdown, wait=True, cancel_futures=True)
        await asyncio.to_thread(self.sqs.close)
