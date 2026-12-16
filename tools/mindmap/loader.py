"""Read immutable Fintris JSONL tables with Python's standard library.

iter_inputs never opens labels or review material. iter_examples joins labels
for supervised training. Set action="READ" for examples with actual FM targets.
"""
import json
from collections import defaultdict
from pathlib import Path

if __package__:
    from .compiler import instant, memory_snapshot
else:
    from compiler import instant, memory_snapshot


def _rows(root, name):
    with (Path(root) / f"{name}.jsonl").open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{name}.jsonl:{line_number}: invalid JSON") from exc


def _index(rows, key):
    index = {}
    for row in rows:
        identifier = row[key]
        if identifier in index:
            raise ValueError(f"duplicate {key}: {identifier}")
        index[identifier] = row
    return index


def _records(root, split):
    if split not in {"train", "validation", "test"}:
        raise ValueError(f"unknown split {split!r}")
    personas = _index(_rows(root, "personas"), "user_id")
    users = {uid for uid, p in personas.items() if p["split"] == split}
    query_rows = _index(_rows(root, "queries"), "query_id")
    queries = {qid: q for qid, q in query_rows.items() if q["user_id"] in users}
    messages = _index((m for m in _rows(root, "messages") if m["user_id"] in users), "message_id")
    memories = _index((m for m in _rows(root, "memories") if m["user_id"] in users), "memory_id")
    by_user = defaultdict(list)
    for memory in memories.values():
        by_user[memory["user_id"]].append(memory)
    for state in _rows(root, "states"):
        qid = state["query_id"]
        if qid not in query_rows:
            raise ValueError(f"state refers to unknown query {qid}")
        if qid not in queries:
            continue
        query = queries[qid]
        uid, cutoff = query["user_id"], query["as_of"]
        status = memory_snapshot(by_user[uid], uid, cutoff)
        candidates = query["available_memory_ids"]
        if len(candidates) != len(set(candidates)) or set(candidates) != status.keys():
            raise ValueError(f"{qid}: candidate list violates user/time snapshot")
        selected = state["selected_memory_ids"]
        if len(selected) != len(set(selected)) or not set(selected) <= status.keys():
            raise ValueError(f"{qid}: invalid selected memory path")
        recent = []
        for mid in query["recent_message_ids"]:
            m = messages[mid]
            if m["user_id"] != uid or instant(m["timestamp"]) > instant(cutoff):
                raise ValueError(f"{qid}: inaccessible recent message")
            recent.append({k: m[k] for k in ("role", "text", "timestamp")})
        contents = []
        for mid in candidates:
            m = memories[mid]
            item = {k: m[k] for k in ("memory_id", "text", "available_at", "event_time")}
            item["status"] = status[mid]
            rel = m["relation"]
            item["relation"] = dict(rel) if rel and instant(rel["effective_at"]) <= instant(cutoff) else None
            contents.append(item)
        yield qid, {"state_id": state["state_id"], "input": {
            "query": query["query"], "recent_turns": recent, "as_of": cutoff,
            "available_memory_ids": list(candidates), "selected_memory_ids": list(selected),
            "memories": contents,
        }}


def iter_inputs(directory, split):
    """Yield {state_id, input} without opening answer or annotation files."""
    for _, record in _records(directory, split):
        yield record


def iter_examples(directory, split, *, action=None):
    """Yield {state_id, input, target}; each acceptable next ID names a real row."""
    if action not in {None, "READ", "STOP"}:
        raise ValueError("action must be READ, STOP or None")
    annotations = _index(_rows(directory, "annotations"), "query_id")
    answers = _index(_rows(directory, "answers"), "state_id")
    for qid, record in _records(directory, split):
        answer = answers[record["state_id"]]
        if action is not None and answer["action"] != action:
            continue
        record["target"] = {k: answer[k] for k in (
            "action", "acceptable_next_memory_ids", "stop_reason", "supporting_source_ids",
        )}
        record["target"]["sufficient_evidence_sets"] = annotations[qid]["sufficient_evidence_sets"]
        yield record
