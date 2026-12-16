"""Apply validated proposals to a detached snapshot. Only the service can commit it."""
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from .actions import MemoryAction
from .contracts import Record, Snapshot
from .policies import (
    Evidence, anchors, changed_residence, deletion_scope, event_day, explicit_home, grounded, normalized, postponement,
    preference_comparison, residence,
)
from .retrieval import is_current, tokens

KST = timezone(timedelta(hours=9))
LIVE_FACTS = {"ACTIVE", "CONFIRMED"}
OPEN_PLANS = {"PLANNED", "SCHEDULED", "IN_PROGRESS", "WAITING", "POSTPONED"}
CLOSED_PLANS = {"COMPLETED", "CANCELLED"}


def _date(value: str | None):
    return date.fromisoformat(value) if value else None


def public_record(row: Record, state: Snapshot) -> dict:
    """Project the minimum data needed to reason about a versioned target."""
    topic = state.records.get(row.topic_id)
    result = dict(id=row.id, kind=row.kind, content=row.content, status=row.status, version=row.version,
                  title=row.title, key=row.key, topic=topic.title if topic else None,
                  validFrom=row.valid_from, validTo=row.valid_to, scheduledAt=row.scheduled_at)
    return {key: value.isoformat() if isinstance(value, date) else value
            for key, value in result.items() if value is not None}


def summary(rows: list[Record], today: date) -> str:
    live = sorted((r for r in rows if is_current(r, today)), key=lambda r: r.updated_at, reverse=True)
    return " ".join(dict.fromkeys(r.content for r in live))[:1000]


class GeneralMemoryManager:
    def __init__(self, snapshot: Snapshot, session_id: str, *, consolidate: bool = True,
                 open_memory=False, supports=None):
        self.open_memory = open_memory
        self.supports = supports
        self.state = snapshot
        self.rows = snapshot.records
        self.session = session_id
        self.consolidate = consolidate
        self.now = datetime.now(timezone.utc)
        self.dirty_topics = set()
        self.created: set[str] = set()
        self.deleted: list[Record] = []

    def _find(self, a: MemoryAction) -> Record | None:
        if a.targetId:
            return self.rows.get(a.targetId)
        if a.kind == "profile":
            return next((r for r in self.rows.values() if r.key == a.key), None)
        if a.kind == "plan" and a.title:
            matches = [r for r in self.rows.values() if r.kind == "plan"
                       and normalized(a.title) == normalized(r.title)]
            if len(matches) == 1:
                return matches[0]
        return None

    def _new(self, kind, content, status, source, **kwargs) -> Record:
        row = Record(uuid4().hex, kind, content, status, self.session, source, self.now, self.now, **kwargs)
        self.rows[row.id] = row
        self.created.add(row.id)
        if row.topic_id:
            self.dirty_topics.add(row.topic_id)
        return row

    def _change(self, row: Record, source: str, **values):
        if all(getattr(row, k) == v for k, v in values.items()):
            return
        self.rows[row.id] = replace(row, session_id=self.session, source_id=source, updated_at=self.now,
                                    version=row.version + 1, **values)
        if row.topic_id:
            self.dirty_topics.add(row.topic_id)

    def _topic(self, a: MemoryAction, source: str) -> str:
        topics = [r for r in self.rows.values() if r.kind == "topic"]
        if a.topic:
            for row in topics:
                if normalized(row.title) == normalized(a.topic):
                    return row.id
        text = a.content or a.title
        terms = set(tokens(a.topic or text))
        if self.consolidate and not self.open_memory:
            # Only reuse an unambiguous title or a strongly overlapping set of keywords.
            matches = []
            for row in topics:
                title = set(tokens(row.title))
                overlap = terms.intersection(row.keywords)
                if (title and title == terms) or (not a.topic and (
                        title and title <= terms or len(overlap) >= max(2, len(terms) * .6))):
                    matches.append(row.id)
            if len(matches) == 1:
                return matches[0]
        title = a.topic or a.title or " ".join(tokens(text)[:3])[:120] or text[:120]
        return self._new("topic", "", "ACTIVE", source, title=title).id

    def remove(self, row: Record):
        if row.kind == "topic":
            for child in list(self.rows.values()):
                if child.topic_id == row.id:
                    self.remove(child)
        self.deleted.append(self.rows.pop(row.id))
        self.state.embeddings.pop(row.id, None)
        if row.topic_id:
            self.dirty_topics.add(row.topic_id)
        for other in self.rows.values():
            if other.replaces == row.id:
                self._change(other, other.source_id, replaces=None)

    def finish(self):
        # One rebuild per affected topic, from final child rows, never from an older generated summary.
        for key in self.dirty_topics:
            if key not in self.rows:
                continue
            children = [r for r in self.rows.values() if r.topic_id == key]
            if not children:
                self.remove(self.rows[key])
                continue
            latest = max(children, key=lambda r: (r.updated_at, r.id in self.created))
            text = summary(children, self.now.astimezone(KST).date())
            keywords = tuple(t for t, _ in Counter(tokens(text)).most_common(12))
            topic = self.rows[key]
            title = topic.title
            # A generated title can itself contain a deleted (or corrected) value.
            discarded = [r for r in (*self.deleted, *children) if r.topic_id == key
                         and (r in self.deleted or r.status == "SUPERSEDED")]
            if any((anchors(title) & anchors(r.content)) - anchors(text) for r in discarded):
                title = " ".join(keywords[:3])[:120] or "과거 기록"
            self.rows[key] = replace(topic, title=title, content=text, updated_at=self.now, keywords=keywords,
                                     session_id=self.session, source_id=latest.source_id,
                                     status="ACTIVE" if text else "ENDED",
                                     version=topic.version + int(topic.id not in self.created))
        if self.deleted:
            self.state.epoch += 1

    def apply(self, a: MemoryAction, evidence: Evidence, previous: str = "") -> bool:
        if a.action == "noop":
            return True
        if (self.open_memory and a.kind == "fact" and a.action in {"add", "upsert"} and a.content and len(a.content) <= 980
                and not residence(a.content) and explicit_home(evidence.text, a.content)):
            a = a.model_copy(update={"content": a.content + " (본인 거주지)"})
        row = self._find(a)
        if (a.kind == "fact" and a.action in {"add", "upsert", "update"} and a.content
                and changed_residence(evidence.text) and residence(a.content)):
            prior = [r for r in self.rows.values() if r.kind == "fact" and r.status in LIVE_FACTS
                     and residence(r.content) and is_current(r, self.now.astimezone(KST).date())]
            if len(prior) > 1 or (row and row not in prior):
                return False
            if prior and not row and not a.targetId:
                row = prior[0]
                a = a.model_copy(update={"action": "update", "targetId": row.id, "targetVersion": row.version})
        if not a.targetId and a.kind == "fact" and a.action == "update" and a.content:
            comparison = preference_comparison(evidence.text)
            if comparison and preference_comparison(a.content) == comparison:
                prior = [r for r in self.rows.values() if r.kind == "fact" and r.status in LIVE_FACTS
                         and is_current(r, self.now.astimezone(KST).date())
                         and comparison[0] in r.content and ("좋아" in r.content or "선호" in r.content)]
                if len(prior) != 1:
                    return False
                row = prior[0]
                a = a.model_copy(update={"targetId": row.id, "targetVersion": row.version})
        if a.targetId and (not row or row.version != a.targetVersion or row.kind != a.kind or row.key != a.key):
            return False
        if not row and a.action not in {"add", "upsert"}:
            return False
        if not grounded(a, evidence, row, previous, relaxed=self.open_memory, supports=self.supports):
            return False
        source = evidence.operation
        if self.open_memory and a.kind == "fact" and not a.validFrom and not a.validTo and a.content:
            day = event_day(evidence.text, a.content, self.now.astimezone(KST).date())
            if day and a.action in {"upsert", "add"} and not row:
                a = a.model_copy(update={"validFrom": day.isoformat(), "validTo": day.isoformat()})
        if a.action == "delete":
            if row.kind in {"fact", "plan"} and any(
                r.id != row.id and r.kind == row.kind and deletion_scope(evidence.text, r)
                for r in self.rows.values()
            ):
                return False
            self.remove(row)
            return True
        if a.kind == "profile":
            if row:
                if a.action == "add" and row.content != a.value:
                    return False
                self._change(row, source, content=a.value)
            else:
                self._new("profile", a.value, "ACTIVE", source, key=a.key)
            return True
        if a.kind == "plan":
            if row and a.action in ("upsert", "update") and not a.status and postponement(evidence.text):
                a = a.model_copy(update={"status": "POSTPONED"})
            if row and (a.action in {"complete", "cancel"} or a.status in CLOSED_PLANS):
                terms = anchors(evidence.text)
                match = terms & anchors(row.title)
                if not match:
                    return False
                named = self.open_memory and normalized(row.title) in normalized(evidence.text)
                for other in self.rows.values():
                    if other.id == row.id or other.status not in OPEN_PLANS:
                        continue
                    if match <= anchors(other.title) and (not named or normalized(other.title) in normalized(evidence.text)):
                        return False
            return self._plan(a, row, source)
        if a.action in {"end", "resolve"}:
            subject = anchors(evidence.text)
            match = subject & anchors(row.content)
            if any(other.kind == "fact" and other.status in LIVE_FACTS and other.topic_id == row.topic_id
                   and match < (subject & anchors(other.content)) for other in self.rows.values()):
                return False
        return self._fact(a, row, source)

    def _plan(self, a, row, source):
        forced = {"complete": "COMPLETED", "cancel": "CANCELLED"}.get(a.action)
        status = forced or a.status or ("SCHEDULED" if a.scheduledAt else row.status if row else "PLANNED")
        if status not in OPEN_PLANS | CLOSED_PLANS or (forced and a.status and forced != a.status):
            return False
        if not row:
            if status in CLOSED_PLANS:
                return False
            self._new("plan", a.content or a.title, status, source, topic_id=self._topic(a, source),
                      title=a.title, scheduled_at=_date(a.scheduledAt))
            return True
        if (a.action == "add" and row.id in self.created and row.source_id == source
                and not a.targetId and row.status == status and row.scheduled_at == _date(a.scheduledAt)):
            # An executor may restate the planner's same titled plan in different
            # words. Retain the already grounded proposal without overwriting it.
            return True
        if row.status in CLOSED_PLANS or a.action == "add":
            return status == row.status and (not a.content or a.content == row.content)
        schedule = _date(a.scheduledAt) if a.scheduledAt or status == "POSTPONED" else row.scheduled_at
        # A postponed plan must not retain prose asserting the original date.
        changed = status != row.status or schedule != row.scheduled_at
        content = a.content or (row.title if changed else row.content)
        self._change(row, source, content=content, status=status, scheduled_at=schedule)
        return True

    def _fact(self, a, row, source):
        if row and row.status not in LIVE_FACTS:
            return False
        if a.action in {"end", "resolve"}:
            until = _date(a.validTo)
            if until and row.valid_from and until < row.valid_from:
                return False
            self._change(row, source, status="ENDED" if a.action == "end" else "RESOLVED", valid_to=until)
            return True
        if a.status and a.status not in LIVE_FACTS | {"ENDED"}:
            return False
        if self.open_memory and row and a.action == "merge":
            # A shared topic or target is not evidence that independent events are one claim.
            if normalized(a.content) == normalized(row.content):
                return True
            a = a.model_copy(update={"action": "add", "targetId": None, "targetVersion": None,
                                     "topic": a.topic or (self.rows[row.topic_id].title if row.topic_id else None)})
            row = None
        if row and a.action == "merge":
            content = row.content if normalized(a.content) in normalized(row.content) else row.content + " " + a.content
            if len(content) > 1000 or a.validTo or a.status == "ENDED":
                return False
            self._change(row, source, content=content, status=a.status or row.status)
            return True
        # Same evidence in different rooms cannot create duplicate live records.
        match = next((r for r in self.rows.values() if r.kind == "fact" and r.status in LIVE_FACTS
                      and (not self.open_memory or (r.valid_from, r.valid_to) == (_date(a.validFrom), _date(a.validTo)))
                      and normalized(r.content) == normalized(a.content)), None)
        if match:
            if row and row.id != match.id:
                return False
            if a.status == "CONFIRMED":
                self._change(match, source, status="CONFIRMED")
            return True
        if row:
            if a.action != "update":
                return False
            self._change(row, source, status="SUPERSEDED")
        self._new("fact", a.content, a.status or "ACTIVE", source,
                  topic_id=row.topic_id if row else self._topic(a, source),
                  replaces=row.id if row else None, valid_from=_date(a.validFrom), valid_to=_date(a.validTo))
        return True
