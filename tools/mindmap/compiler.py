"""Compile signed-off authored stories into immutable, as-of retrieval tables.

Source references such as "3.2" are one-based session and turn numbers. Only
the exported audit tables carry the persona, annotations and answer key.
"""
from collections import deque
from datetime import date, datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5


TABLES = (
    "personas", "sessions", "messages", "memories", "queries", "states",
    "annotations", "answers",
)
RELATION_STATUS = {
    "corrects": "corrected", "cancels": "cancelled", "retracts": "retracted",
    "completes": "completed", "supersedes": "superseded", "deletes": "deleted",
}
EMPTY_STOP = {"no_useful_memory", "current_context_sufficient"}
START = datetime(2026, 1, 5, 18, 0, tzinfo=timezone(timedelta(hours=9)))


def _id(user_id, kind, key):
    return uuid5(NAMESPACE_URL, f"fintris-memory/v1/{user_id}/{kind}/{key}").hex


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value.strip()


def _list(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    return value


def instant(text):
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp requires a timezone")
    return parsed


def _refs(keys, lookup, name):
    keys = _list(keys, name)
    if any(not isinstance(key, str) or key not in lookup for key in keys):
        raise ValueError(f"{name}: unknown reference in {keys!r}")
    if len(set(keys)) != len(keys):
        raise ValueError(f"{name}: repeated reference")
    return [lookup[key] for key in keys]


def _dialogue(tables, user_id, sessions):
    by_key = {}
    for index, turns in enumerate(_list(sessions, "sessions"), 1):
        start = START + timedelta(weeks=index - 1)
        session_id = _id(user_id, "session", index)
        _list(turns, "session turns")
        if not turns:
            raise ValueError("empty session")
        tables["sessions"].append({
            "session_id": session_id, "user_id": user_id, "started_at": start.isoformat(),
        })
        for turn, content in enumerate(turns, 1):
            key = f"{index}.{turn}"
            row = {
                "message_id": _id(user_id, "message", key), "session_id": session_id,
                "user_id": user_id, "role": "user" if turn % 2 else "assistant",
                "text": _text(content, key),
                "timestamp": (start + timedelta(minutes=turn - 1)).isoformat(),
            }
            tables["messages"].append(row)
            by_key[key] = row
    return by_key


def _memory_rows(memories, user_id, source):
    lookup = {}
    for index, raw in enumerate(_list(memories, "memories"), 1):
        key = _text(raw.get("key", f"m{index}"), "memory key")
        if key in lookup:
            raise ValueError(f"repeated memory key {key}")
        messages = _refs(raw["source"], source, "memory sources")
        if not any(message["role"] == "user" for message in messages):
            raise ValueError(f"{key}: memory needs a user source")
        available_at = max(message["timestamp"] for message in messages)
        event_time = raw.get("event_time")
        if event_time is not None:
            # Calendar dates retain their original precision; timestamps need an offset.
            try:
                date.fromisoformat(event_time)
            except ValueError:
                instant(event_time)
        text = raw.get("text", messages[0]["text"] if len(messages) == 1 else None)
        lookup[key] = {
            "memory_id": _id(user_id, "memory", key), "user_id": user_id,
            "text": _text(text, f"{key}.text"),
            "source_message_ids": [row["message_id"] for row in messages],
            "available_at": available_at, "event_time": event_time, "relation": None,
        }
    # Authors may group memories by topic rather than chronological order.
    changes = {}
    for raw, row in zip(memories, lookup.values()):
        if raw.get("relation") is None:
            continue
        relation = raw["relation"]
        target = lookup.get(relation["target"])
        if target is None or target["available_at"] >= row["available_at"]:
            raise ValueError("relation target must predate its update")
        if relation["kind"] not in RELATION_STATUS:
            raise ValueError(f"unknown relation kind {relation['kind']}")
        row["relation"] = {
            "kind": relation["kind"], "target_memory_id": target["memory_id"],
            "effective_at": row["available_at"],
        }
        changes.setdefault(target["memory_id"], []).append((row["available_at"], relation["kind"]))
    for chain in changes.values():
        chain.sort()
        if len(chain) > 1 and not (
            len(chain) == 2 and chain[0][0] < chain[1][0]
            and chain[0][1] != "deletes" and chain[1][1] == "deletes"
        ):
            raise ValueError("한 기억에 중복되거나 충돌하는 상태 변경")
    return lookup


def memory_snapshot(memories, user_id, as_of):
    """Resolve status from known changes only; a deletion permanently hides its target."""
    cutoff = instant(as_of)
    visible = [m for m in memories if m["user_id"] == user_id and instant(m["available_at"]) <= cutoff]
    statuses = {}
    for row in sorted(visible, key=lambda m: (instant(m["available_at"]), m["memory_id"])):
        update = row["relation"]
        if update and instant(update["effective_at"]) <= cutoff:
            target = update["target_memory_id"]
            if statuses.get(target) != "deleted":
                statuses[target] = RELATION_STATUS[update["kind"]]
    return {
        m["memory_id"]: statuses.get(m["memory_id"], "active")
        for m in visible if statuses.get(m["memory_id"]) != "deleted"
    }


def _annotation(raw, query_id, memories, available):
    memory_ids = {key: m["memory_id"] for key, m in memories.items()}
    evidence = [_refs(keys, memory_ids, "evidence") for keys in _list(raw["sets"], "sets")]
    options = [frozenset(group) for group in evidence]
    if any(not group or not group <= available for group in options):
        raise ValueError("empty evidence set or unavailable evidence")
    if len(options) != len(set(options)) or any(a < b for a in options for b in options):
        raise ValueError("evidence sets must be distinct and minimal")
    stop = raw.get("stop")
    if (evidence and stop is not None) or (not evidence and stop not in EMPTY_STOP):
        raise ValueError("empty evidence needs an explicit negative STOP reason")
    dependencies = {}
    for key, keys in raw.get("requires", {}).items():
        node = _refs([key], memory_ids, "dependent memory")[0]
        prereqs = _refs(keys, memory_ids, "prerequisites")
        relevant = [group for group in options if node in group]
        if not relevant or any(not set(prereqs) <= group for group in relevant):
            raise ValueError("prerequisites must belong to each relevant evidence set")
        dependencies[node] = prereqs
    # A cyclic alternative alongside a valid path would silently disappear at STOP.
    for group in options:
        done = set()
        while done != group:
            ready = {n for n in group - done if set(dependencies.get(n, ())) <= done}
            if not ready:
                raise ValueError("cyclic evidence prerequisites")
            done.update(ready)
    return {
        "query_id": query_id, "type": _text(raw["type"], "question type"),
        "sufficient_evidence_sets": evidence, "requires": dependencies,
        "reason": _text(raw["reason"], "rationale"), "empty_stop_reason": stop,
    }


def _traces(tables, query_id, user_id, annotation, sources):
    evidence = [frozenset(group) for group in annotation["sufficient_evidence_sets"]]
    required = {k: set(v) for k, v in annotation["requires"].items()}
    queue = deque([()])
    while queue:
        path = queue.popleft()
        selected = set(path)
        satisfied = [group for group in evidence if group <= selected]
        next_ids = set()
        if satisfied or not evidence:
            stop = "sufficient_evidence" if satisfied else annotation["empty_stop_reason"]
            support = set().union(*satisfied)
        else:
            residual = {group - selected for group in evidence}
            minimal = [group for group in residual if not any(other < group for other in residual)]
            next_ids = {n for group in minimal for n in group if required.get(n, set()) <= selected}
            if not next_ids:
                raise ValueError("evidence state cannot finish")
            stop, support = None, next_ids
            queue.extend(path + (node,) for node in sorted(next_ids))
        state_id = _id(user_id, "state", "/".join([query_id, *path]))
        tables["states"].append({
            "state_id": state_id, "query_id": query_id, "selected_memory_ids": list(path),
        })
        tables["answers"].append({
            "state_id": state_id, "action": "STOP" if stop else "READ",
            "acceptable_next_memory_ids": sorted(next_ids), "stop_reason": stop,
            "supporting_source_ids": sorted({s for n in support for s in sources[n]}),
        })


def compile_user(meta, story):
    """Return per-user tables, retaining authored memory and question ordering."""
    tables = {name: [] for name in TABLES}
    persona = {k: _text(meta[k], k) for k in (
        "user_id", "persona_id", "scenario_family_id", "generation_parent_id", "split",
    )}
    if persona["split"] not in {"train", "validation", "test"} or not isinstance(meta["traits"], dict):
        raise ValueError("invalid split or traits")
    persona.update(traits=meta["traits"], synthetic=True)
    tables["personas"].append(persona)
    user_id = persona["user_id"]
    messages = _dialogue(tables, user_id, story["sessions"])
    memories = _memory_rows(story["memories"], user_id, messages)
    tables["memories"].extend(memories.values())
    sources = {m["memory_id"]: m["source_message_ids"] for m in memories.values()}
    question_keys = set()
    for index, raw in enumerate(_list(story["questions"], "questions"), 1):
        anchor = _refs([raw["at"]], messages, "question anchor")[0]
        as_of = (datetime.fromisoformat(anchor["timestamp"]) + timedelta(seconds=1)).isoformat()
        recent = _refs(raw["recent"], messages, "recent turns")
        times = [m["timestamp"] for m in recent]
        if times != sorted(times) or any(t > as_of for t in times):
            raise ValueError("recent turns must precede the query in chronological order")
        key = _text(raw.get("key", f"q{index}"), "question key")
        if key in question_keys:
            raise ValueError(f"repeated question key {key}")
        question_keys.add(key)
        query_id = _id(user_id, "query", key)
        available = memory_snapshot(memories.values(), user_id, as_of)
        row = {
            "query_id": query_id, "user_id": user_id, "query": _text(raw["query"], "query"),
            "recent_message_ids": [m["message_id"] for m in recent], "as_of": as_of,
            "available_memory_ids": sorted(available),
        }
        tables["queries"].append(row)
        annotation = _annotation(raw, query_id, memories, set(available))
        tables["annotations"].append(annotation)
        _traces(tables, query_id, user_id, annotation, sources)
    return tables
