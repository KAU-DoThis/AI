"""Independent structural and split audit of the Fintris training release."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker


TABLE_IDS = {
    "personas": "user_id",
    "sessions": "session_id",
    "messages": "message_id",
    "memories": "memory_id",
    "queries": "query_id",
    "annotations": "query_id",
    "states": "state_id",
    "answers": "state_id",
}
HERE = Path(__file__).resolve().parent


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def stamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("time zone required")
    return result


# jsonschema's RFC3339 checker is optional. Check nested date-times even on the
# lean local installation used by this project.
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=(ValueError, OverflowError))
def _timestamp(value):
    if isinstance(value, str):
        stamp(value)
    return True


class Audit:
    def __init__(self):
        self.checks = Counter()
        self.errors = []
        self.duplicates = []

    def check(self, code, condition, record, detail):
        self.checks[code] += 1
        if not condition:
            self.errors.append({"code": code, "record": str(record), "detail": detail})


@lru_cache(maxsize=8192)
def _plain(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


@lru_cache(maxsize=8192)
def _normal(text):
    return " ".join(re.findall(r"[가-힣a-z0-9]+", re.sub(r"\d[\d,.]*", "0", _plain(text))))


def _near(left, right):
    """Compare normalized histories, allowing substitutions inside inflected names."""
    if _plain(left) == _plain(right):
        return "exact"
    left, right = _normal(left), _normal(right)
    if left == right:
        return "near"
    if min(len(left), len(right)) < 35:
        return None
    # Character edits catch inflected name and amount swaps without needing a lexicon.
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    if matcher.real_quick_ratio() < 0.87 or matcher.quick_ratio() < 0.87:
        return None
    if matcher.ratio() >= 0.87:
        return "near"
    return None


def _duplicates(records, persons, audit, group):
    for (lid, uid, ltext), (rid, vid, rtext) in combinations(records, 2):
        if uid == vid and group == "history":
            continue
        if group == "grounded_query":
            stem, evidence = _near(ltext[0], rtext[0]), _near(ltext[1], rtext[1])
            similarity = ("exact" if stem == evidence == "exact" else "near") if stem and evidence else None
        else:
            similarity = _near(ltext, rtext)
        audit.checks[f"duplicate_pairs_{group}"] += 1
        if not similarity:
            continue
        a, b = persons[uid], persons[vid]
        shared_origin = any(a[key] == b[key] for key in ("scenario_family_id", "generation_parent_id"))
        allowed = a["split"] == b["split"] and shared_origin and (
            similarity == "near" or (group == "grounded_query" and uid == vid))
        audit.duplicates.append({"unit": group, "left": lid, "right": rid,
                                 "similarity": similarity, "same_split": a["split"] == b["split"],
                                 "shared_origin": shared_origin, "accepted": allowed})
        audit.check(f"duplicate_{group}", allowed, f"{lid} / {rid}", similarity)


def _check_graph(audit, qi, ann, state_rows, answers, memories):
    qid = qi["query_id"]
    candidates = set(qi["available_memory_ids"])
    evidence = [frozenset(s) for s in ann["sufficient_evidence_sets"]]
    support = set().union(*evidence)
    audit.check("gold_candidates", support <= candidates, qid, "evidence outside candidate bank")
    audit.check("minimal_evidence", len(evidence) == len(set(evidence)) and
                all(e and not any(other < e for other in evidence) for e in evidence),
                qid, "empty, repeated or non-minimal alternative")
    requires = ann["requires"]
    for mid, deps in requires.items():
        audit.check("gate_refs", mid in support and set(deps) <= support - {mid},
                    qid, "unknown or circular prerequisite")
    for e in evidence:
        audit.check("gate_closure", all(set(requires.get(mid, ())) <= e for mid in e),
                    qid, "alternative omits a prerequisite")
        done = set()
        while done != e:
            ready = {mid for mid in e - done if set(requires.get(mid, ())) <= done}
            if not ready:
                break
            done.update(ready)
        audit.check("gate_acyclic", done == e, qid, "cyclic prerequisite")
    audit.check("empty_stop_reason", (ann["empty_stop_reason"] in
                {"current_context_sufficient", "no_useful_memory"}) == (not evidence),
                qid, "empty answer reason disagrees with evidence")
    prefixes = {}
    for state in state_rows:
        selected = tuple(state["selected_memory_ids"])
        audit.check("state_unique_path", selected not in prefixes, state["state_id"],
                    "duplicate ordered path")
        prefixes[selected] = state
    # Visit stored paths only. Missing children are errors; unreachable rows cannot pass.
    reachable = set()
    pending = [()]
    while pending:
        selected = pending.pop()
        st = prefixes.get(selected)
        audit.check("trajectory_coverage", st is not None, qid,
                    f"missing reachable path {list(selected)}")
        if st is None:
            continue
        reachable.add(selected)
        sid = st["state_id"]
        taken = set(selected)
        finished = any(e <= taken for e in evidence)
        next_ids = set()
        if not finished:
            residual = {e - taken for e in evidence}
            useful = set().union(*(r for r in residual if not any(s < r for s in residual)))
            next_ids = {mid for mid in useful if set(requires.get(mid, ())) <= taken}
        if evidence and not finished:
            audit.check("gate_progress", bool(next_ids), sid, "no path to sufficient evidence")
        gold = answers.get(sid)
        if gold is not None:
            actual = set(gold["acceptable_next_memory_ids"])
            audit.check("gold_next", actual == next_ids, sid, "missing or extra next memory")
            audit.check("gold_candidates", actual <= candidates, sid, "next memory outside bank")
            audit.check("no_repeated_reads", not (taken & actual), sid, "next memory already selected")
            action = "READ" if next_ids else "STOP"
            stop = None if next_ids else ("sufficient_evidence" if finished else ann["empty_stop_reason"])
            audit.check("action", gold["action"] == action, sid, f"expected {action}")
            audit.check("stop_reason", gold["stop_reason"] == stop, sid, f"expected {stop}")
            support_mems = next_ids or set().union(*(e for e in evidence if e <= taken))
            source_ids = set().union(*(set(memories[mid]["source_message_ids"])
                                       for mid in support_mems if mid in memories))
            audit.check("supporting_sources", set(gold["supporting_source_ids"]) == source_ids,
                        sid, "label provenance disagrees with relevant memories")
        pending.extend(selected + (mid,) for mid in next_ids)
    audit.check("trajectory_reachability", set(prefixes) == reachable, qid,
                "repeated, gated, or otherwise unreachable states")


def _index(tables, audit):
    schema = read_json(HERE / "schema.json")
    indexes = {}
    entities = {}
    for table, key in TABLE_IDS.items():
        records = tables.get(table)
        audit.check("table_exists", isinstance(records, list), table, "expected row list")
        if not isinstance(records, list):
            continue
        row_schema = {"$defs": schema["$defs"], "$ref": f"#/$defs/{table}"}
        validator = Draft202012Validator(row_schema, format_checker=FORMATS)
        indexed = {}
        for offset, row in enumerate(records, 1):
            record = f"{table}:{offset}"
            issues = sorted(validator.iter_errors(row), key=lambda err: str(list(err.path)))
            audit.check("row_schema", not issues, record,
                        " | ".join(f"{list(issue.path)} {issue.message}" for issue in issues))
            if issues:
                continue
            rid = row[key]
            audit.check("unique_id", rid not in indexed, record, f"duplicate {key}: {rid}")
            if table not in {"personas", "answers", "annotations"}:
                owner = entities.setdefault(rid, table)
                audit.check("entity_namespace", owner == table, record, f"ID also used in {owner}")
            indexed[rid] = row
            # A blank utterance cannot support a memory. JSON minLength alone permits whitespace.
            for field in ("text", "query", "reason"):
                if field in row:
                    audit.check("nonblank_text", bool(row[field].strip()), record, field)
        indexes[table] = indexed
    return indexes


def _relationships(t, audit):
    people, sessions, messages, memories = (t[key] for key in
                                             ("personas", "sessions", "messages", "memories"))
    user_memories = defaultdict(list)
    session_messages = defaultdict(list)
    for tab in ("sessions", "messages", "memories", "queries"):
        for rid, row in t[tab].items():
            audit.check("user_reference", row["user_id"] in people, rid,
                        f"unknown user {row['user_id']}")
    for mid, msg in messages.items():
        session = sessions.get(msg["session_id"])
        audit.check("session_reference", bool(session), mid, "session missing")
        if session:
            audit.check("session_owner", session["user_id"] == msg["user_id"], mid, "user mismatch")
            session_messages[msg["session_id"]].append(msg)
    for sid, session in sessions.items():
        turns = sorted(session_messages[sid], key=lambda row: stamp(row["timestamp"]))
        session_messages[sid] = turns
        audit.check("session_not_empty", bool(turns), sid, "empty session")
        if turns:
            audit.check("session_time", stamp(turns[0]["timestamp"]) >= stamp(session["started_at"]),
                        sid, "message preceding session")
            clocks = [stamp(r["timestamp"]) for r in turns]
            audit.check("session_order", len(set(clocks)) == len(clocks), sid, "ambiguous turn order")
    edits = defaultdict(list)
    memory_records = set()
    for mid, memory in memories.items():
        uid = memory["user_id"]
        user_memories[uid].append(memory)
        memkey = (uid, tuple(sorted(memory["source_message_ids"])), _plain(memory["text"]),
                  memory["event_time"], json.dumps(memory["relation"], sort_keys=True))
        audit.check("duplicate_memory", memkey not in memory_records, mid,
                    "same user, source, text, event time and relation as another memory")
        memory_records.add(memkey)
        sources = [messages.get(ref) for ref in memory["source_message_ids"]]
        audit.check("source_reference", bool(sources) and all(sources), mid, "missing source message")
        for source in filter(None, sources):
            audit.check("source_owner", source["user_id"] == uid, mid, "another user's utterance")
            audit.check("source_time", stamp(source["timestamp"]) <= stamp(memory["available_at"]),
                        mid, "memory precedes evidence")
        audit.check("source_role", any(s and s["role"] == "user" for s in sources), mid,
                    "assistant suggestion used as fact without a user source")
        rel = memory["relation"]
        if rel is None:
            continue
        target = memories.get(rel["target_memory_id"])
        audit.check("relation_reference", bool(target), mid, "missing revision target")
        if not target:
            continue
        when = stamp(rel["effective_at"])
        audit.check("relation_time", stamp(target["available_at"]) < when == stamp(memory["available_at"]),
                    mid, "revision predates target or effective time differs from availability")
        audit.check("relation_owner", target["user_id"] == uid, mid, "another user's target")
        edits[rel["target_memory_id"]].append((when, rel["kind"], mid))
    for target_id, revisions in edits.items():
        revisions.sort()
        # In this immutable version model, successive revisions must target their predecessor.
        # Erasing an already obsolete, but still visible, version remains meaningful.
        kinds = [kind for _, kind, _ in revisions]
        valid = len(kinds) == 1 or (len(kinds) == 2 and kinds[0] != "deletes" and kinds[1] == "deletes"
                                   and revisions[0][0] < revisions[1][0])
        audit.check("relation_state", valid, target_id, "conflicting or repeated terminal transitions")
    return user_memories, session_messages, edits


def _check_queries(t, audit, user_memories, edits):
    queries, annotations = t["queries"], t["annotations"]
    memories, messages = t["memories"], t["messages"]
    states_by_query = defaultdict(list)
    audit.check("query_annotation_bijection", queries.keys() == annotations.keys(),
                "annotations", "label/query identifiers differ")
    audit.check("state_answer_bijection", t["states"].keys() == t["answers"].keys(),
                "answers", "answer/state identifiers differ")
    for sid, state in t["states"].items():
        qid = state["query_id"]
        audit.check("state_query", qid in queries, sid, "unknown query")
        if qid in queries:
            pool = set(queries[qid]["available_memory_ids"])
            selected = state["selected_memory_ids"]
            audit.check("selected_candidates", set(selected) <= pool, sid, "selected outside bank")
            audit.check("no_repeated_reads", len(selected) == len(set(selected)), sid, "repeated read")
            states_by_query[qid].append(state)
    seen_inputs = set()
    grounded_cases = []
    for qid, qi in queries.items():
        uid = qi["user_id"]
        cutoff = stamp(qi["as_of"])
        bank = {m["memory_id"] for m in user_memories[uid] if stamp(m["available_at"]) <= cutoff}
        for mid in tuple(bank):
            if any(when <= cutoff and kind == "deletes" for when, kind, _ in edits.get(mid, ())):
                bank.remove(mid)
        supplied = set(qi["available_memory_ids"])
        audit.check("candidate_snapshot", supplied == bank, qid,
                    f"missing={sorted(bank - supplied)}, unexpected={sorted(supplied - bank)}")
        recent = []
        for ref in qi["recent_message_ids"]:
            turn = messages.get(ref)
            audit.check("recent_reference", bool(turn), qid, f"unknown recent message {ref}")
            if turn:
                audit.check("recent_owner_time", turn["user_id"] == uid and stamp(turn["timestamp"]) <= cutoff,
                            qid, f"future or foreign turn {ref}")
                recent.append(turn)
        ordered = [stamp(r["timestamp"]) for r in recent]
        audit.check("recent_order", ordered == sorted(set(ordered)), qid, "ambiguous recent order")
        key = (uid, _normal(qi["query"]), tuple(qi["recent_message_ids"]), tuple(sorted(bank)))
        audit.check("duplicate_query_input", key not in seen_inputs, qid, "duplicate input for same user")
        seen_inputs.add(key)
        ann = annotations.get(qid)
        if not ann:
            continue
        _check_graph(audit, qi, ann, states_by_query[qid], t["answers"], memories)
        # Include actual source utterances. A deliberately identical question with different
        # personal evidence is legitimate. Empty-gold conversation stems are insufficient alone.
        source_ids = {ref for e in ann["sufficient_evidence_sets"] for mid in e if mid in memories
                      for ref in memories[mid]["source_message_ids"] if ref in messages}
        if source_ids and uid in t["personas"]:
            evidence_text = " ".join(sorted(messages[k]["text"] for k in source_ids))
            grounded_cases.append((qid, uid, (qi["query"], evidence_text)))
    return grounded_cases


def _check_split(t, audit):
    groups = defaultdict(set)
    for uid, row in t["personas"].items():
        for key in ("persona_id", "scenario_family_id", "generation_parent_id"):
            groups[(key, row[key])].add(row["split"])
    for (key, value), splits in groups.items():
        audit.check("split_lineage", len(splits) == 1, value, f"{key} in {sorted(splits)}")


def _stories(t, sessions, audit):
    histories, by_user = [], defaultdict(list)
    for sid, session in t["sessions"].items():
        uid = session["user_id"]
        if uid not in t["personas"] or not sessions[sid]:
            continue
        passage = " ".join(m["text"] for m in sessions[sid] if m["role"] == "user")
        if passage:
            histories.append((sid, uid, passage))
            by_user[uid].append((stamp(session["started_at"]), passage))
    _duplicates(histories, t["personas"], audit, "session")
    _duplicates([(uid, uid, " ".join(p for _, p in sorted(items))) for uid, items in by_user.items()],
                t["personas"], audit, "history")


def _manifest(audit, persons, manifest):
    users = manifest.get("users") if isinstance(manifest, dict) else None
    if not isinstance(users, list):
        audit.check("split_manifest", False, "split_manifest", "expected a users array")
        return
    fields = ("user_id", "persona_id", "scenario_family_id", "generation_parent_id", "split")
    declared = {}
    owners = defaultdict(set)
    for i, meta in enumerate(users):
        valid = isinstance(meta, dict) and all(isinstance(meta.get(k), str) and meta[k] for k in fields)
        audit.check("manifest_record", valid, i, "invalid lineage fields")
        if not valid:
            continue
        uid = meta["user_id"]
        audit.check("manifest_unique", uid not in declared, uid, "user assigned multiple times")
        audit.check("manifest_split", meta["split"] in ("train", "validation", "test"),
                    uid, "unknown split")
        declared[uid] = meta
        for key in fields[1:-1]:
            owners[(key, meta[key])].add(meta["split"])
    for (key, value), splits in owners.items():
        audit.check("manifest_lineage", len(splits) == 1, value, f"{key} crosses splits")
    for uid, row in persons.items():
        audit.check("manifest_assignment", uid in declared and
                    all(row[k] == declared[uid][k] for k in fields),
                    uid, "release differs from fixed assignment")


def validate_tables(tables, manifest=None):
    audit = Audit()
    indexed = _index(tables, audit)
    if not audit.errors:
        _check_split(indexed, audit)
        if manifest is not None:
            _manifest(audit, indexed["personas"], manifest)
        user_memories, sessions, edits = _relationships(indexed, audit)
        cases = _check_queries(indexed, audit, user_memories, edits)
        _stories(indexed, sessions, audit)
        _duplicates(cases, indexed["personas"], audit, "grounded_query")
    return {"passed": not audit.errors, "errors": audit.errors,
            "checks": dict(sorted(audit.checks.items())), "duplicate_matches": audit.duplicates,
            "counts": {name: len(rows) for name, rows in tables.items() if isinstance(rows, list)}}


def validate_directory(directory):
    """Reopen persisted rows, verify all indexed SHA-256 values and the split manifest."""
    base = Path(directory)
    tables = {}
    errors = []
    for name in TABLE_IDS:
        try:
            tables[name] = [json.loads(line) for line in
                            (base / f"{name}.jsonl").read_text(encoding="utf-8-sig").splitlines()]
        except (OSError, ValueError) as err:
            errors.append({"code": "read_table", "record": name, "detail": str(err)})
    try:
        manifest = read_json(base / "split_manifest.json")
    except (OSError, ValueError) as err:
        manifest = None
        errors.append({"code": "read_manifest", "record": "split_manifest.json", "detail": str(err)})
    result = validate_tables(tables, manifest)
    hash_count = 0
    try:
        hashes = read_json(base / "hashes.json")
        if manifest and hashes["version"] != manifest["version"]:
            raise ValueError("split and hash manifest versions differ")
        expected = hashes["sha256"]
        if not isinstance(expected, dict):
            raise ValueError("expected sha256 mapping")
        required = {f"{name}.jsonl" for name in TABLE_IDS} | {"split_manifest.json"}
        if not required <= set(expected):
            raise ValueError(f"hash index omits {sorted(required - set(expected))}")
        for rel, digest in expected.items():
            path = (base / rel).resolve()
            if not path.is_relative_to(base.resolve()):
                raise ValueError(f"hash entry outside release: {rel}")
            hash_count += 1
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                errors.append({"code": "file_sha256", "record": rel, "detail": "digest differs"})
    except (OSError, ValueError, KeyError, TypeError) as err:
        errors.append({"code": "hash_manifest", "record": "hashes.json", "detail": str(err)})
    result["checks"]["file_sha256"] = hash_count
    result["errors"].extend(errors)
    result["passed"] = not result["errors"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = validate_directory(args.directory)
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(encoded + "\n", encoding="utf-8")
    print(json.dumps({"passed": result["passed"], "counts": result["counts"],
                      "errors": result["errors"][:10]}, ensure_ascii=False))
    return int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())


