"""Replay a source-grounded, exclusion-only final sample review by this Codex session."""
import argparse
import hashlib
import json
from pathlib import Path

if __package__:
    from .review import _Story
else:
    from review import _Story


HERE = Path(__file__).resolve().parent
PROMPT = HERE / "prompts" / "final_screen.txt"
MEMORY_PROMPT = HERE / "prompts" / "memory_source_screen.txt"
REVIEWER = "Codex (current session)"
STATUSES = {"pass", "fail", "uncertain"}
FINAL_MEMORY_VERSION = "fintris-recall-ko-v1"
# Literal, source-verified decisions for this particular dataset only.
FINAL_MEMORY_EXCLUSIONS = {
    "u07": {"m39": ("6.7", "이제 진짜 시작이야.", "시작한다는 대상이나 사건을 명시하지 않아 독립된 사실을 알 수 없다.")},
    "u12": {"m37": ("5.7", "응, 이제 끝내볼게.", "무엇을 끝낼지 명시하지 않은 대화 마무리 발화다.")},
    "u17": {"m49": ("8.1", "벌써 마지막 세션이네.", "세션 진행에 관한 인사다. 생활비 관리에 대한 원문의 후속 진술은 이 카드에 없다.")},
    "u22": {"m22": ("4.1", "다행이야.", "감상만 담겼다. 누가 변경된 장소를 이해했는지는 같은 발화의 앞 문장에만 있다."),
            "m25": ("4.5", "그렇게 해봐야겠다.", "‘그렇게’의 행동이 빠져 있다. 수입과 주말 계획은 같은 발화의 뒤 문장에만 있다.")},
    "u23": {"m53": ("8.5", "응, 이제 다시 시작이야.", "무엇을 다시 시작하는지 명시하지 않는다. 다음 프로젝트에 대한 기대는 뒤 문장에만 있다.")},
}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    tmp = path.with_suffix(".screen.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _mentions_selected(value, keys):
    """Check actual machine-readable IDs, including gate keys and proof distractors."""
    if isinstance(value, str):
        return value in keys
    if isinstance(value, list):
        return any(_mentions_selected(v, keys) for v in value)
    if isinstance(value, dict):
        return bool(keys.intersection(value)) or any(_mentions_selected(v, keys) for v in value.values())
    return False


def _screen_memory(meta, story, folder, accepted, audit):
    selected = FINAL_MEMORY_EXCLUSIONS.get(meta["user_id"])
    manifest = folder.parent.parent / "split_manifest.json"
    if not selected or not manifest.exists() or read(manifest)["version"] != FINAL_MEMORY_VERSION:
        return False
    raw = {m["key"]:m for m in story["memories"]}
    kept = {m["key"]:m for m in accepted["memories"]}
    prior = {h["key"]:h for h in audit["history"] if h.get("step") == "final_memory_screen"}
    keys = selected.keys() & (kept.keys() | prior.keys())
    if not keys:
        return False
    questions = {q["key"]:q for q in accepted["questions"]}
    for item in audit["quarantined"]:
        if item.get("stage") == "final_screen":
            questions.setdefault(item["key"], item["record"])
    for qkey, q in questions.items():
        # Previously judged candidates may exist in the immutable source ledger. Only
        # selected evidence, gates, measured distractors and actual citations are dependencies.
        verdicts = [audit["question"][qkey]]
        verdicts.extend(h["result"] for h in audit["history"] if h.get("kind") == "question"
                        and h.get("key") == qkey and h.get("result", {}).get("status") == "pass")
        references = [q.get("sets"), q.get("requires")]
        for verdict in verdicts:
            for field in ("proof", "blind_solution", "final_screen"):
                evidence = verdict.get(field) or {}
                references.extend(evidence.get(k) for k in ("sets", "gates", "witnesses", "distractor_id",
                                                             "alternative_memory_sets", "citations"))
        if _mentions_selected(references, keys):
            raise ValueError(f"final memory screen: {qkey} refers to reviewed memory {sorted(keys)}")
    if any((m.get("relation") or {}).get("target") in keys for m in kept.values()):
        raise ValueError("final memory screen: reviewed memory is a relationship target")
    for k in sorted(keys):
        ref, text, reason = selected[k]
        m = raw[k]
        session, turn = map(int, ref.split("."))
        utterance = story["sessions"][session-1][turn-1]
        if (m.get("text") != text or m.get("source") != [ref] or text not in utterance
                or k in kept and kept[k] != m):
            raise ValueError(f"final memory screen {k}: literal card or source changed")
        row = {"key":k, "status":"fail", "reason":reason, "record_sha256":digest(m),
               "citations":[{"kind":"message", "id":ref, "quote":utterance}],
               "reviewer":REVIEWER, "version":FINAL_MEMORY_VERSION}
        current = audit["memory"][k]
        if k in prior:
            if (prior[k]["result"] != row or prior[k]["previous"].get("status") != "pass" or
                    current.get("final_memory_screen") != row or current.get("status") != "fail" or
                    not any(x.get("stage") == "final_memory_screen" and x.get("key") == k and
                            x.get("record") == m for x in audit["quarantined"])):
                raise ValueError(f"final memory screen {k}: prior source decision changed")
        else:
            if current["status"] != "pass":
                raise ValueError(f"final memory screen {k}: candidate lacks upstream pass")
            audit["history"].append({"kind":"memory", "step":"final_memory_screen", "key":k,
                                     "reviewer":REVIEWER, "previous":current, "result":row})
            audit["memory"][k] = {**current, "status":"fail", "reason":reason, "final_memory_screen":row}
            audit["quarantined"].append({"kind":"memory", "key":k, "stage":"final_memory_screen",
                                         "record":m, "reason":reason})
    accepted["memories"] = [m for m in accepted["memories"] if m["key"] not in keys]
    return bool(keys & kept.keys())


def _load_screen_inputs(meta, story, folder):
    accepted, audit = read(folder / "accepted.json"), read(folder / "audit.json")
    source_digest = hashlib.sha256(json.dumps(story,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    if accepted["sessions"] != story["sessions"] or source_digest != audit["story_sha256"]:
        raise ValueError("final screen: stale source dialogue or audit")
    changed = _screen_memory(meta, story, folder, accepted, audit)
    return accepted, audit, changed


def packets(meta, story, folder):
    accepted, audit, _ = _load_screen_inputs(meta, story, Path(folder))
    view = _Story(meta, accepted)
    targets = {q["key"]:q for q in accepted["questions"]}
    for old in audit["quarantined"]:
        if old.get("stage") == "final_screen":
            targets.setdefault(old["key"], old["record"])
    result = {}
    for key, q in targets.items():
        end = view.source[q["at"]]["timestamp"]
        memories = view.snapshot(end)
        past = view.transcript(end)
        rows = {r[0]:r for r in past}
        packet = {"user_id":meta["user_id"], "record":q, "as_of":end, "recent":[rows[k] for k in q["recent"]],
                  "available_memories":memories, "original_dialogue":past}
        packet.update(packet_sha256=digest(packet), record_sha256=digest(q), snapshot_sha256=digest(memories))
        result[key] = packet
    return result


def _verify(row, packet):
    for field in ("packet_sha256","record_sha256","snapshot_sha256"):
        if row.get(field) != packet[field]:
            raise ValueError(f"final screen {row['key']}: stale {field}")
    if row.get("status") not in STATUSES or not isinstance(row.get("reason"), str) or not row["reason"].strip():
        raise ValueError("final screen: invalid decision")
    texts = {"message": {r[0]:r[2] for r in packet["original_dialogue"]},
             "memory": {m["key"]:m["text"] for m in packet["available_memories"]}}
    citations = row.get("citations")
    if not isinstance(citations,list) or not citations:
        raise ValueError("final screen: missing source citations")
    for witness in citations:
        text = texts.get(witness["kind"],{}).get(witness["id"])
        if not isinstance(witness["quote"], str) or not witness["quote"].strip() or not text or witness["quote"] not in text:
            raise ValueError(f"final screen {row['key']}: ungrounded citation {witness['id']}")
    sets = row.get("alternative_memory_sets")
    if (not isinstance(sets,list) or any(not isinstance(s,list) or not s or len(set(s)) != len(s)
                                         or not set(s) <= texts["memory"].keys() for s in sets)):
        raise ValueError("final screen: invalid alternative evidence")


def memory_packets(meta, story):
    view = _Story(meta, story)
    result = {}
    for key, issued in view.cards.items():
        if not issued["relation"]:
            continue
        target = view.cards[issued["relation"]["target"]]
        snapshot = view.snapshot(issued["available_at"])
        packet = {"user_id":meta["user_id"], "record":issued, "relation_target":target, "available_memories":snapshot,
                  "original_dialogue":view.transcript(issued["available_at"])}
        packet.update(packet_sha256=digest(packet),record_sha256=digest(issued),snapshot_sha256=digest(snapshot))
        result[key] = packet
    return result


def memory_source_screen(meta, story, folder, config, judgments):
    sidecar = Path(folder).parent.parent / "memory_screen" / f"{meta['user_id']}.json"
    if not sidecar.exists():
        return judgments, []
    sample = read(sidecar)
    if (sample.get("reviewer") != REVIEWER or sample.get("version") != config["version"]
            or sample.get("user_id") != meta["user_id"]
            or sample.get("prompt_sha256") != hashlib.sha256(MEMORY_PROMPT.read_bytes()).hexdigest()):
        raise ValueError("memory screen: stale identity, user, version or prompt")
    available = memory_packets(meta, story)
    rows = sample["items"]
    if set(available) != {row["key"] for row in rows} or len(rows) != len(available):
        raise ValueError("memory screen: changed or incomplete relationship coverage")
    out, history = dict(judgments), []
    for row in rows:
        k = row["key"]
        packet = available[k]
        _verify(row, packet)
        cited = {c["id"] for c in row["citations"] if c["kind"] == "message"}
        if not cited.intersection(packet["record"]["source"]) or not cited.intersection(packet["relation_target"]["source"]):
            raise ValueError("memory screen: both issuing and target source citations required")
        original = judgments[k]
        result = {**original, "source_verdict": original, "memory_source_screen":row}
        if original["status"] == "pass" and row["status"] != "pass":
            result.update(status=row["status"], reason=row["reason"])
        out[k] = result
        history.append({"step":"memory_source_screen","kind":"memory","key":k,"reviewer":REVIEWER,
                        "previous":original,"result":row})
    return out, history


def screen(provider, meta, story, folder, config):
    """No model call. Unselected items retain their upstream decision. A stale review fails closed."""
    folder = Path(folder)
    sidecar = folder.parent.parent / "screened" / f"{meta['user_id']}.json"
    accepted, audit, changed = _load_screen_inputs(meta, story, folder)
    if not sidecar.exists():
        if changed:
            write(folder / "audit.json", audit)
            write(folder / "accepted.json", accepted)
        return
    sample = read(sidecar)
    if (sample.get("reviewer") != REVIEWER or sample.get("version") != config["version"]
            or sample.get("user_id") != meta["user_id"] or sample.get("prompt_sha256") != hashlib.sha256(PROMPT.read_bytes()).hexdigest()):
        raise ValueError("final screen: wrong dataset, user, reviewer or review prompt")
    available = packets(meta, story, folder)
    events = {event["key"]:event for event in audit["history"] if event.get("step") == "final_screen"}
    decisions = sample["items"]
    keys = [row["key"] for row in decisions]
    if len(set(keys)) != len(keys) or not events.keys() <= set(keys):
        raise ValueError("final screen: duplicate or missing prior review")
    if sample.get("coverage") == "all_pre_screen_passes" and set(keys) != set(available):
        raise ValueError("final screen: pre-screen passing population changed")
    excluded = set()
    accepted_keys = {q["key"] for q in accepted["questions"]}
    for row in decisions:
        k = row["key"]
        if k not in available:
            raise ValueError(f"final screen: {k} is not a previously accepted question")
        _verify(row, available[k])
        original = audit["question"][k]
        if k in events:
            if events[k]["result"] != row or events[k]["previous"]["status"] != "pass":
                raise ValueError(f"final screen {k}: saved decision history differs")
            if original.get("final_screen") != row or original["status"] != row["status"]:
                raise ValueError(f"final screen {k}: downstream decision changed")
        else:
            if k not in accepted_keys or original["status"] != "pass":
                raise ValueError(f"final screen {k}: only an existing pass can be screened")
            audit["history"].append({"kind":"question","step":"final_screen","key":k,"reviewer":REVIEWER,
                                     "previous":original,"result":row})
            audit["question"][k] = {**original, "status":row["status"], "reason":row["reason"], "final_screen":row}
            if row["status"] != "pass":
                audit["quarantined"].append({"kind":"question","key":k,"stage":"final_screen",
                                              "record":available[k]["record"],"reason":row["reason"]})
        if row["status"] != "pass":
            excluded.add(k)
    accepted["questions"] = [q for q in accepted["questions"] if q["key"] not in excluded]
    # The history contains the removed proposal before the filtered file is published.
    write(folder / "audit.json", audit)
    write(folder / "accepted.json", accepted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["dump","memory-dump"])
    parser.add_argument("--config",type=Path,default=HERE/"config.json")
    parser.add_argument("--users",nargs="+",required=True)
    parser.add_argument("--keys",nargs="+")
    args=parser.parse_args()
    config=read(args.config)
    root=HERE/"runs"/config["version"]
    users={u["user_id"]:u for u in read(root/"split_manifest.json")["users"]}
    for uid in args.users:
        folder=root/"users"/uid
        story = read(folder/"story.json")
        values = memory_packets(users[uid],story) if args.action == "memory-dump" else packets(users[uid],story,folder)
        for key, value in values.items():
            if not args.keys or key in args.keys:
                print(json.dumps(value,ensure_ascii=False))


if __name__ == "__main__":
    main()
