import asyncio
import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from app.core.errors import ServiceError

from .inbox import ChatInbox
from .store import TERMINAL, Job, JobStore, RequestReceipt, now


class AdmissionError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


@dataclass
class PendingQuestion:
    # The scheduler delivers the closed question's result when a slot is available.
    future: asyncio.Future[dict]
    remaining_job_time: float


@dataclass
class JobContext:
    job: Job
    store: JobStore

    @property
    def active(self) -> bool:
        return self.job.status == "running" and self.job.stop_reason is None

    def event(self, kind, **data):
        if self.job.status == "running":
            self.store.record(self.job, kind, data)

    def activity(self, code, message):
        if self.active:
            self.job.activity = dict(code=code, message=message)
            self.event("activity", **self.job.activity)

    def progress(self, value):
        if self.active:
            self.job.progress = value
            self.event("progress", progress=value)

    def plan_changed(self, kind, snapshot, *, step_id=None, message=None):
        # Cancellation also releases an attached plan while its job is suspended.
        if self.job.started is None or self.job.status in TERMINAL:
            return
        if kind in {"plan.created", "plan.attached"}:
            self.job.message = message
        elif kind == "plan.revised" and message is not None:
            self.job.message = message
        elif kind == "plan.released" and snapshot["status"] == "discarded":
            self.job.message = None
        link = dict(planId=snapshot["planId"], planRevision=snapshot["planRevision"],
                    stepId=snapshot["currentStepId"])
        self.job.details = link
        self.job.plan = snapshot
        self.store.record(self.job, kind, {**link, "stepId": step_id or link["stepId"]})


class JobManager:
    def __init__(self, settings):
        self.settings = settings
        self.store = JobStore(settings)
        self.handlers = {}
        self.queue = OrderedDict()
        self.running = {}
        self._suspended: dict[str, PendingQuestion] = {}
        self.serial = set()
        self.deadlines = {}
        self.stopping = False

    def register(self, kind, handler, *, serialize_user=False):
        if kind in self.handlers:
            raise ValueError("Handler already registered")
        self.handlers[kind] = handler, serialize_user

    def submit(self, kind, body, *, user=None, session=None, key=None):
        job, _ = self.admit(kind, body, user=user, session=session, key=key)
        return job

    def admit(self, kind, body, *, user=None, session=None, key=None):
        """Deduplicate, route and record one request without yielding to a running Job."""
        if self.stopping or kind not in self.handlers:
            raise AdmissionError(503, "SERVICE_UNAVAILABLE")
        self.store.prune()
        scope = (kind, user, session, key) if key is not None else None
        digest = ""
        if scope:
            data = body.model_dump(mode="json", exclude={"request_id"}) if hasattr(body, "model_dump") else body
            digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if previous := self.store.keys.get(scope):
                if previous.fingerprint != digest:
                    raise AdmissionError(409, "IDEMPOTENCY_CONFLICT")
                return self.store.jobs[previous.job_id], previous.message

        job = None
        if kind == "coach.chat":
            job = self._active_chat(user, session)
            text = body.text
            inbox = job.inbox if job is not None else ChatInbox()
            if (inbox.version >= self.settings.chat_input_limit
                    or inbox.characters + len(text) > self.settings.chat_input_chars):
                raise AdmissionError(429, "CHAT_INPUT_LIMIT")
        else:
            inbox = None
        if job is None:
            job = self._create(kind, body, user, session, inbox)
        message = inbox.append(text, request_key=key) if inbox is not None else None
        if scope:
            self.store.keys[scope] = RequestReceipt(job.job_id, digest, message)
            job.keys.add(scope)
        if message:
            self.store.record(job, "input.accepted", dict(messageId=message.message_id, messageSeq=message.seq))
            if job.status == "waiting_for_user":
                self._resume_question(job, {"interruptedBy": "user_message"})
            elif job.status == "queued":
                # Only a committed input can displace a question. _released hands over the user lane.
                for jid in self._suspended:
                    waiting = self.store.jobs[jid]
                    if self._supersedes_question(job, waiting):
                        self._stop(waiting, "cancelled")
        self._dispatch()
        return job, message

    def _supersedes_question(self, queued: Job, waiting: Job) -> bool:
        # An answered task can still be in _suspended while it waits for a slot.
        if (waiting.status != "waiting_for_user" or waiting.stop_reason is not None
                or waiting.type != "coach.chat" or queued.type != "coach.chat"
                or waiting.user != queued.user or waiting.session == queued.session):
            return False
        # A deadline can pass before the event loop runs its timeout callback.
        now = asyncio.get_running_loop().time()
        return now < self.deadlines[queued.job_id].when() and now < self.deadlines[waiting.job_id].when()

    def _active_chat(self, user, session):
        for job in self.store.jobs.values():
            if ((job.type, job.user, job.session) == ("coach.chat", user, session)
                    and not job.finalizing and job.status not in TERMINAL and job.stop_reason is None):
                if asyncio.get_running_loop().time() < self.deadlines[job.job_id].when():
                    return job
                code = "USER_ANSWER_TIMEOUT" if job.status == "waiting_for_user" else "JOB_TIMEOUT"
                self._stop(job, "failed", {"code": code})
        return None

    def invalidate_memory(self, user_id: int):
        """Fence even those inputs still queued behind another session."""
        for job in self.store.jobs.values():
            if job.user == user_id and job.inbox is not None and job.status not in TERMINAL:
                job.inbox.memory_invalidated = True

    def finalize_chat(self, job: Job, version: int):
        """Seal input synchronously before handing a write to an uncancellable DB driver."""
        if (job.type != "coach.chat" or job.status != "running" or job.finalizing
                or self.running.get(job.job_id) is not asyncio.current_task()
                or job.inbox.version != version or job.inbox.applied != version):
            raise ServiceError("INVALID_RESPONSE")
        timer = self.deadlines[job.job_id]
        if job.stop_reason or asyncio.get_running_loop().time() >= timer.when():
            self._stop(job, "failed", {"code": "JOB_TIMEOUT"})
            raise asyncio.CancelledError
        job.finalizing = True
        timer.cancel()

    def _create(self, kind, body, user, session, inbox):
        if sum(j.user == user and j.status not in TERMINAL and j.stop_reason is None
               for j in self.store.jobs.values()) >= self.settings.job_user_limit:
            raise AdmissionError(429, "USER_JOB_LIMIT")
        _, ordered = self.handlers[kind]
        can_start = self._has_slot() and not (ordered and user in self.serial)
        if len(self.store.jobs) >= self.settings.job_capacity or (
            not can_start and len(self.queue) >= self.settings.job_queue_size
        ):
            raise AdmissionError(503, "JOB_CAPACITY")
        job = Job(kind, user, session, inbox=inbox)
        self.store.jobs[job.job_id] = job
        self._status(job, "queued")
        self.queue[job.job_id] = body
        self._set_deadline(job, self.settings.job_timeout, "JOB_TIMEOUT")
        return job

    def _set_deadline(self, job, seconds, code):
        if timer := self.deadlines.get(job.job_id):
            timer.cancel()
        self.deadlines[job.job_id] = asyncio.get_running_loop().call_later(
            seconds, self._stop, job, "failed", {"code": code})

    def _has_slot(self):
        # Suspended tasks keep their stack and serial lane but do not consume a slot.
        return len(self.running) - len(self._suspended) < self.settings.job_concurrency

    def _status(self, job, status, **data):
        job.status = status
        self.store.record(job, "status", {"status": status, **data})

    async def ask_user(self, job_id, user_id, session_id, arguments):
        job = self.store.jobs.get(job_id)
        if (job is None or (job.user, job.session) != (user_id, session_id)
                or job.status != "running" or job.stop_reason is not None
                or self.running.get(job_id) is not asyncio.current_task()):
            raise ServiceError("INTERACTION_UNAVAILABLE")
        loop = asyncio.get_running_loop()
        remaining = self.deadlines[job_id].when() - loop.time()
        if remaining <= 0:
            self._stop(job, "failed", {"code": "JOB_TIMEOUT"})
            raise asyncio.CancelledError
        question_id = str(uuid4())
        future = loop.create_future()
        self._suspended[job_id] = PendingQuestion(future, remaining)
        self._set_deadline(job, self.settings.user_answer_timeout, "USER_ANSWER_TIMEOUT")
        job.interaction = {**arguments, "type": "question", "questionId": question_id}
        job.activity = None
        self._status(job, "waiting_for_user", questionId=question_id)
        # The other session may have queued while this chat was still running.
        if any(self._supersedes_question(self.store.jobs[jid], job) for jid in self.queue):
            self._stop(job, "cancelled")
            raise asyncio.CancelledError
        self._dispatch()
        return await future

    def answer(self, job, question_id, answer):
        question = job.interaction
        if (job.stop_reason is not None or job.status != "waiting_for_user"
                or question is None or question["questionId"] != question_id):
            raise AdmissionError(409, "QUESTION_NOT_PENDING")
        if asyncio.get_running_loop().time() >= self.deadlines[job.job_id].when():
            self._stop(job, "failed", {"code": "USER_ANSWER_TIMEOUT"})
            raise AdmissionError(409, "QUESTION_NOT_PENDING")
        if not question["allowFreeText"] and answer not in question["options"]:
            raise AdmissionError(422, "ANSWER_NOT_ALLOWED")
        self._resume_question(job, {"answer": answer})
        self._dispatch()

    def _resume_question(self, job, outcome):
        question = job.interaction
        question_id = question["questionId"]
        job.interaction = None
        self._status(job, "queued", questionId=question_id)
        self._set_deadline(job, self._suspended[job.job_id].remaining_job_time, "JOB_TIMEOUT")
        self.queue[job.job_id] = {"questionId": question_id, "question": question["question"], **outcome}

    def _dispatch(self):
        if self.stopping:
            return
        for jid in list(self.queue):
            if not self._has_slot():
                break
            job = self.store.jobs[jid]
            if jid in self._suspended:
                # This task already owns its user lane. Deliver the question result once.
                if asyncio.get_running_loop().time() >= self.deadlines[jid].when():
                    self._stop(job, "failed", {"code": "JOB_TIMEOUT"})
                    continue
                pending = self._suspended.pop(jid)
                self._status(job, "running")
                pending.future.set_result(self.queue.pop(jid))
                continue
            handler, ordered = self.handlers[job.type]
            if ordered and job.user in self.serial:
                continue
            if ordered:
                self.serial.add(job.user)
            task = asyncio.create_task(self._run(job, handler, self.queue.pop(jid)), name=f"job-{jid}")
            self.running[jid] = task
            task.add_done_callback(lambda _, j=job, ordered=ordered: self._released(j, ordered))

    def _released(self, job, ordered):
        if reason := job.stop_reason:
            self._finish(job, reason[0], error=reason[1])
        self.running.pop(job.job_id, None)
        if pending := self._suspended.pop(job.job_id, None):
            self.queue.pop(job.job_id, None)
            if not pending.future.done():
                pending.future.cancel()
        if ordered:
            self.serial.discard(job.user)
        self._dispatch()

    async def _run(self, job, handler, body):
        job.started = now()
        self._status(job, "running")
        try:
            result = await handler(JobContext(job, self.store), body)
        except asyncio.CancelledError:
            self._finish(job, "cancelled")
            raise
        except ServiceError as exc:
            self._finish(job, "failed", error={"code": exc.code, "retryable": exc.retryable})
        except TimeoutError:
            self._finish(job, "failed", error={"code": "SERVICE_TIMEOUT"})
        except Exception:
            self._finish(job, "failed", error={"code": "SERVICE_FAILED"})
        else:
            self._finish(job, "completed", result=result)

    def _finish(self, job, status, *, result=None, error=None):
        if job.status in TERMINAL:
            return
        if reason := job.stop_reason:
            status, error = reason
            result = None
        job.result, job.error, job.interaction = result, error, None
        job.ended, job.finished_clock, job.activity = now(), monotonic(), None
        self.deadlines.pop(job.job_id).cancel()
        self._status(job, status)

    def _stop(self, job, status, error=None):
        if job.status in TERMINAL or job.finalizing:
            return
        self.queue.pop(job.job_id, None)
        if task := self.running.get(job.job_id):
            if job.stop_reason is None:
                job.stop_reason = status, error
                task.cancel()
        else:
            self._finish(job, status, error=error)

    async def cancel(self, job):
        self._stop(job, "cancelled")
        if task := self.running.get(job.job_id):
            await asyncio.gather(task, return_exceptions=True)

    async def close(self):
        self.stopping = True
        for job in self.store.jobs.values():
            self._stop(job, "cancelled")
        await asyncio.gather(*self.running.values(), return_exceptions=True)
