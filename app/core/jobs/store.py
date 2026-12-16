from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

from .inbox import ChatInbox, ChatMessage


def now():
    return datetime.now(timezone.utc).isoformat()


TERMINAL = {"completed", "failed", "cancelled"}


@dataclass
class Job:
    type: str
    user: int | None
    session: str | None
    keys: set[tuple] = field(default_factory=set)
    inbox: ChatInbox | None = None
    job_id: str = field(default_factory=lambda: str(uuid4()))
    status: str = "queued"
    created: str = field(default_factory=now)
    started: str | None = None
    updated: str | None = None
    ended: str | None = None
    finished_clock: float | None = None
    activity: dict | None = None
    progress: dict | None = None
    details: dict | None = None
    message: str | None = None
    plan: dict | None = None  # Public projection at the last transition of this job.
    interaction: dict | None = None  # Only the question that still accepts an answer.
    result: dict | None = None
    error: dict | None = None
    stop_reason: tuple[str, dict | None] | None = None
    finalizing: bool = False  # Internal input fence. Public status remains running.
    seq: int = 0
    events: deque = field(default_factory=deque)

    def snapshot(self):
        inputs = (dict(acceptedInputSeq=self.inbox.version, appliedInputSeq=self.inbox.applied)
                  if self.inbox is not None else {})
        return deepcopy(dict(jobId=self.job_id, type=self.type, status=self.status, activity=self.activity,
                    progress=self.progress, details=self.details, message=self.message, plan=self.plan,
                    interaction=self.interaction, result=self.result, error=self.error,
                    createdAt=self.created, startedAt=self.started, updatedAt=self.updated,
                    endedAt=self.ended, lastEventSeq=self.seq, **inputs))


@dataclass(frozen=True)
class RequestReceipt:
    job_id: str
    fingerprint: str
    message: ChatMessage | None


class JobStore:
    """Mutations run to completion on the server event loop."""
    def __init__(self, settings):
        self.settings = settings
        self.jobs: dict[str, Job] = {}
        self.keys: dict[tuple, RequestReceipt] = {}

    def record(self, job, kind, data):
        job.updated = now()
        job.seq += 1
        job.events.append((monotonic(), dict(seq=job.seq, at=job.updated, type=kind, data=deepcopy(data))))
        self._trim(job)

    def _trim(self, job):
        cutoff = monotonic() - self.settings.event_ttl
        while job.events and (job.events[0][0] <= cutoff or len(job.events) > self.settings.event_limit):
            job.events.popleft()

    def page(self, job, after, limit):
        self._trim(job)
        first = job.events[0][1]["seq"] if job.events else job.seq + 1
        events = [e for _, e in job.events if e["seq"] > after]
        page = events[:limit]
        return dict(events=deepcopy(page), nextCursor=page[-1]["seq"] if page else after,
                    hasMore=len(events) > limit, historyLost=after < first - 1)

    def prune(self):
        cutoff = monotonic() - self.settings.job_ttl
        for job in list(self.jobs.values()):
            if job.finished_clock is not None and job.finished_clock <= cutoff:
                self.jobs.pop(job.job_id)
                for key in job.keys:
                    self.keys.pop(key, None)
            else:
                self._trim(job)
