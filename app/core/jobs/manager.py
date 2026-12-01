import asyncio
import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic

from app.core.errors import ServiceError

from .store import TERMINAL, Job, JobStore, now


class AdmissionError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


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
        if self.job.status != "running":
            return
        if kind in {"plan.created", "plan.attached"}:
            self.job.message = message
        link = dict(planId=snapshot["planId"], planRevision=snapshot["planRevision"],
                    stepId=snapshot["currentStepId"])
        self.job.details = link
        self.job.plan = snapshot
        self.event(kind, **{**link, "stepId": step_id or link["stepId"]})


class JobManager:
    def __init__(self, settings):
        self.settings = settings
        self.store = JobStore(settings)
        self.handlers = {}
        self.queue = OrderedDict()
        self.running = {}
        self.serial = set()
        self.deadlines = {}
        self.stopping = False

    def register(self, kind, handler, *, serialize_user=False):
        if kind in self.handlers:
            raise ValueError("Handler already registered")
        self.handlers[kind] = handler, serialize_user

    def submit(self, kind, body, *, user=None, session=None, key=None):
        if self.stopping or kind not in self.handlers:
            raise AdmissionError(503, "SERVICE_UNAVAILABLE")
        self.store.prune()
        scope = (kind, user, session, key) if key is not None else None
        digest = ""
        if scope:
            data = body.model_dump(mode="json", exclude={"request_id"}) if hasattr(body, "model_dump") else body
            digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if previous := self.store.keys.get(scope):
                job = self.store.jobs[previous]
                if job.fingerprint != digest:
                    raise AdmissionError(409, "IDEMPOTENCY_CONFLICT")
                return job
        if sum(j.user == user and j.status not in TERMINAL for j in self.store.jobs.values()) >= self.settings.job_user_limit:
            raise AdmissionError(429, "USER_JOB_LIMIT")
        _, ordered = self.handlers[kind]
        can_start = len(self.running) < self.settings.job_concurrency and not (ordered and user in self.serial)
        if len(self.store.jobs) >= self.settings.job_capacity or (
            not can_start and len(self.queue) >= self.settings.job_queue_size
        ):
            raise AdmissionError(503, "JOB_CAPACITY")
        job = Job(kind, user, session, scope, digest)
        self.store.jobs[job.job_id] = job
        if scope:
            self.store.keys[scope] = job.job_id
        self.store.record(job, "status", {"status": "queued"})
        self.queue[job.job_id] = body
        self.deadlines[job.job_id] = asyncio.get_running_loop().call_later(
            self.settings.job_timeout, self._stop, job, "failed", {"code": "JOB_TIMEOUT"})
        self._dispatch()
        return job

    def _dispatch(self):
        if self.stopping:
            return
        for jid in list(self.queue):
            if len(self.running) >= self.settings.job_concurrency:
                break
            job = self.store.jobs[jid]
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
        if ordered:
            self.serial.discard(job.user)
        self._dispatch()

    async def _run(self, job, handler, body):
        job.started = now()
        job.status = "running"
        self.store.record(job, "status", {"status": "running"})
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
        job.status, job.result, job.error = status, result, error
        job.ended, job.finished_clock, job.activity = now(), monotonic(), None
        self.deadlines.pop(job.job_id).cancel()
        self.store.record(job, "status", {"status": status})

    def _stop(self, job, status, error=None):
        if job.status in TERMINAL:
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
