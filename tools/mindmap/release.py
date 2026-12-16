"""Freeze verified data and a Korean validation report without invoking a model."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import tempfile

if __package__:
    from .compiler import TABLES, compile_user
    from .loader import _rows, iter_examples, iter_inputs
    from .provider import Provider
    from .validate import validate_directory, validate_tables
else:
    from compiler import TABLES, compile_user
    from loader import _rows, iter_examples, iter_inputs
    from provider import Provider
    from validate import validate_directory, validate_tables


HERE = Path(__file__).resolve().parent
SPLITS = ("train", "validation", "test")
QUESTION_TYPES = ("direct", "contextual", "multi", "bridge", "lexical_distractor", "change",
                  "polarity", "no_useful_memory", "current_context_sufficient")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def dump(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            json.dump(value, tmp, ensure_ascii=False, indent=2, sort_keys=True)
            tmp.write("\n")
        except BaseException:
            tmp.close()
            name.unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def rows(path, values):
    with path.open("w", encoding="utf-8", newline="\n") as out:
        for value in values:
            out.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _signature(root, users, config):
    allowed = {"version", "seed", "split_sizes", "sessions_per_user", "messages_per_session",
               "memories_per_user", "questions_per_user", "pilot_users", "semantic_repairs",
               "pilot_dialogue_format_users"}
    provider_options = {"models", "model_digests", "concurrency", "retries", "max_requests",
                        "max_output_tokens", "max_total_output_tokens", "context_window",
                        "timeout_seconds", "seed", "temperatures", "review_memory_batch_size"}
    public_config = {k: v for k, v in config.items() if k in allowed}
    public_config["provider"] = {k: v for k, v in config["provider"].items() if k in provider_options}
    inputs = {"config": public_config, "split_manifest": sha(root / "split_manifest.json"), "users": {}}
    inputs["config_sha256"] = hashlib.sha256(json.dumps(
        config, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    tracked = [*HERE.glob("*.py"), *HERE.joinpath("prompts").glob("*.txt"), HERE / "schema.json",
               HERE / "scenarios.json"]
    if (HERE / "pilot_edits.json").is_file():
        tracked.append(HERE / "pilot_edits.json")
    inputs["pipeline_sha256"] = {p.relative_to(HERE).as_posix(): sha(p) for p in sorted(tracked)
                                 if not p.name.startswith("test_")}
    for user in users:
        uid = user["user_id"]
        folder = root / "users" / uid
        names = ["story.json", "accepted.json", "audit.json", "initial_audit.json"]
        names.extend(name for name in ("dialogue.json", "revisions.json", "repair_format_v1.json", "additional_review.json")
                     if (folder / name).is_file())
        inputs["users"][uid] = {name: sha(folder / name) for name in names}
        screened = root / "screened" / f"{uid}.json"
        if screened.is_file():
            inputs["users"][uid]["screened_sha256"] = sha(screened)
        peer = root / "additional_screen" / f"{uid}.json"
        if peer.is_file():
            inputs["users"][uid]["additional_screen_sha256"] = sha(peer)
        memory_screened = root / "memory_screen" / f"{uid}.json"
        if memory_screened.is_file():
            inputs["users"][uid]["memory_screen_sha256"] = sha(memory_screened)
        revised = root / "reviewed_revisions" / f"{uid}.json"
        if revised.is_file():
            inputs["users"][uid]["reviewed_revisions_sha256"] = sha(revised)
        extra = root / "additional_questions" / f"{uid}.json"
        if extra.is_file() and (folder / "additional_review.json").is_file():
            inputs["users"][uid]["additional_questions_sha256"] = sha(extra)
        inputs["users"][uid]["persona"] = user
    # Re-verifying the frozen files with newer audit code remains possible without replacing
    # their provenance. Only changes to actual inputs require a new release.
    content = {k: v for k, v in inputs.items() if k != "pipeline_sha256"}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest(), inputs


def _decisions(audit, group):
    return audit.get(group, {})


def _keyed(items, prefix):
    return {item.get("key", f"{prefix}{i}"): item for i, item in enumerate(items, 1)}


def _source(story, reference):
    session, turn = (int(n) for n in reference.split("."))
    return story["sessions"][session - 1][turn - 1]


def _example(story, q=None, mem=None):
    bank = _keyed(story["memories"], "m")
    sources, facts = [], []
    keys = ([mem] if mem else []) + [k for s in (q or {}).get("sets", []) for k in s]
    for k in dict.fromkeys(keys):
        record = bank.get(k)
        if record is None:
            continue
        refs = record["source"]
        facts.append([k, record.get("text") or _source(story, refs[0])])
        sources.extend([ref, _source(story, ref)] for ref in refs)
    if q:
        recent = q.get("recent", [])
        for ref in recent or ([q["at"]] if not sources else []):
            sources.append([ref, _source(story, ref)])
    return {"source": [list(p) for p in dict.fromkeys(tuple(p) for p in sources)],
            "memories": facts, "query": q["query"] if q else None,
            "at": q.get("at") if q else None, "requires": q.get("requires", {}) if q else {},
            "gold": q["sets"] if q and q["sets"] else (q.get("stop") if q else None)}


def _sample_examples(samples, uid, story, proposed, quarantine):
    if "pass" not in samples and story["questions"]:
        questions = sorted(story["questions"], key=lambda q: (not bool(q.get("requires")), -len(q["sets"])))
        q = next((q for q in questions if q["sets"]), questions[0])
        samples["pass"] = dict(_example(story, q), user_id=uid, reason=q["reason"])
    for item in quarantine:
        kind, key = item.get("kind"), item.get("key")
        if kind not in {"question", "memory"}:
            continue
        label = "issue_" + kind
        if label in samples:
            continue
        if kind == "question":
            q = item.get("record") or _keyed(proposed["questions"], "q").get(key)
            if not q or not all(k in q for k in ("at", "query", "sets")):
                continue
            val = _example(proposed, q)
        else:
            q = next((q for q in proposed["questions"] if any(key in s for s in q["sets"])), None)
            val = _example(proposed, q, key)
        samples[label] = dict(val, user_id=uid, key=key, reason=item.get("reason", ""))


def _verify_final_evidence(root, meta, raw, approved, audit, folder, version):
    """No intermediate verdict can be read from the versioned release without its frozen screen."""
    if __package__:
        from .adjudicate import _proof
        from .screen import PROMPT, REVIEWER, _verify, packets
        from .review import _Story
    else:
        from adjudicate import _proof
        from screen import PROMPT, REVIEWER, _verify, packets
        from review import _Story
    released = {q["key"]: q for q in approved["questions"]}
    screened = {h["key"]: h["result"] for h in audit.get("history", []) if h.get("step") == "final_screen"}
    sidecar = root / "screened" / f"{meta['user_id']}.json"
    if not released and not screened and not sidecar.exists():
        return
    if not sidecar.is_file():
        raise ValueError(f"{meta['user_id']}: final evidence screen is missing")
    sample = read(sidecar)
    if (sample.get("version") != version or sample.get("user_id") != meta["user_id"] or
            sample.get("reviewer") != REVIEWER or sample.get("prompt_sha256") != sha(PROMPT)):
        raise ValueError(f"{meta['user_id']}: stale final evidence screen identity")
    source = packets(meta, raw, folder)
    decisions = {v["key"]: v for v in sample["items"]}
    if set(source) != decisions.keys() or set(screened) != decisions.keys() or len(decisions) != len(sample["items"]):
        raise ValueError(f"{meta['user_id']}: incomplete final evidence screen")
    view = _Story(meta, approved)
    for key, decision in decisions.items():
        _verify(decision, source[key])
        if screened[key] != decision or (key in released) != (decision["status"] == "pass"):
            raise ValueError(f"{meta['user_id']}/{key}: verified screen disagrees with release")
        originals = [h["result"] for h in audit["history"]
                     if h.get("step") == "adjudicate_original" and h["key"] == key]
        if key in released and (originals or audit["question"][key].get("requires_final_screen")):
            q = released[key]
            bank = {m["key"]: m for m in view.snapshot(view.source[q["at"]]["timestamp"])}
            if (not audit["question"][key].get("requires_final_screen") or len(originals) != 1 or
                    originals[0]["status"] != "pass" or
                    _proof(originals[0]["proof"], q, bank, view) != "pass"):
                raise ValueError(f"{meta['user_id']}/{key}: missing third-model proof for original")


def _collect(root, users, verify_final=False):
    tables = {name: [] for name in TABLES}
    stats = {s: {"accepted": Counter(), "proposed": Counter(), "types": Counter(),
                 "actions": Counter(), "stops": Counter()} for s in SPLITS}
    reviews = {"memory": Counter(), "question": Counter()}
    final = {"memory": Counter(), "question": Counter()}
    blind = Counter()
    third = Counter()
    third_original = Counter()
    final_screen = Counter()
    memory_screen = Counter()
    extra_counts, extra_authors = Counter(), Counter()
    snapshots, errors, history, samples = [], [], [], {}
    for u in users:
        uid = u["user_id"]
        folder = root / "users" / uid
        raw = read(folder / "story.json")
        approved = read(folder / "accepted.json")
        story = {**approved, "sessions": raw["sessions"]}
        if approved.get("sessions", raw["sessions"]) != raw["sessions"]:
            raise ValueError(f"{uid}: accepted source differs from authored dialogue")
        audit = read(folder / "audit.json")
        initial = read(folder / "initial_audit.json")
        extra_path = root / "additional_questions" / f"{uid}.json"
        extra_review = folder / "additional_review.json"
        extra = []
        if extra_review.is_file():
            if __package__:
                from .additional import check_saved
                from .review import _Story
            else:
                from additional import check_saved
                from review import _Story
            authored_extra, saved = read(extra_path), read(extra_review)
            check_saved(u, raw, folder, authored_extra, saved, _Story(u, story))
            extra = authored_extra["questions"]
            extra_authors[authored_extra["author"]] += len(extra)
            extra_counts.update(v["status"] for v in saved["results"].values())
            actual = {h["key"]: h for h in audit["history"] if h.get("step") == "additional_review"}
            if set(actual) != set(saved["results"]):
                raise ValueError(f"{uid}: missing supplemental decision history")
            for key, value in saved["results"].items():
                verdict = audit["question"].get(key, {})
                if (actual[key]["result"] != value or verdict.get("additional_proof") != value or
                        actual[key].get("author") != authored_extra["author"] or verdict.get("method") != saved["method"]):
                    raise ValueError(f"{uid}/{key}: stale supplemental proof or author")
        elif verify_final and extra_path.is_file():
            raise ValueError(f"{uid}: supplemental questions are awaiting blind review")
        all_proposed = {**raw, "questions": [*raw["questions"], *extra]}
        if verify_final:
            _verify_final_evidence(root, u, raw, story, audit, folder, read(root / "split_manifest.json")["version"])
        revised = {h["key"]: h["proposal"] for h in audit.get("history", [])
                   if isinstance(h, dict) and h.get("proposal") and not h.get("precheck_error")}
        rechecked = {h["key"] for h in audit.get("history", []) if h.get("step") == "recheck"
                     and h["result"]["status"] == "pass"}
        rechecked.update(h["key"] for h in audit.get("history", []) if h.get("step") in {"adjudicate", "adjudicate_proof_check"}
                         and h["result"]["status"] == "pass")
        stat = stats[u["split"]]
        stat["proposed"].update(users=1, sessions=len(raw["sessions"]),
                                messages=sum(map(len, raw["sessions"])), memories=len(raw["memories"]),
                                queries=len(all_proposed["questions"]), primary_queries=len(raw["questions"]),
                                supplemental_queries=len(extra))
        rejected = Counter(h["stage"] for h in raw.get("history", []) if
                           (h.get("stage"), h.get("outcome")) in
                           {("memory", "excluded"), ("question", "rejected_candidate")})
        stat["proposed"]["memory_drafts"] += len(raw["memories"]) + rejected["memory"]
        stat["proposed"]["question_drafts"] += len(all_proposed["questions"]) + rejected["question"]
        for group, items, prefix in (("memory", "memories", "m"), ("question", "questions", "q")):
            decisions = _decisions(audit, group)
            authored = _keyed(all_proposed[items], prefix)
            if set(decisions) != set(authored):
                raise ValueError(f"{uid}/{group}: reviewed keys differ from current authored story")
            withheld = {v["key"] for v in audit.get("quarantined", []) if v["kind"] == group}
            released = _keyed(story[items], prefix)
            if set(released) != set(authored) - withheld:
                raise ValueError(f"{uid}/{group}: released and quarantined keys do not partition proposals")
            final[group].update(v["status"] for v in decisions.values())
            initial_rows = initial[group].values()
            if group == "memory":
                original = dict(initial[group])
                for event in reversed(initial.get("history", [])):
                    if event.get("kind") == "memory" and event.get("previous"):
                        original[event["key"]] = event["previous"]
                initial_rows = [v.get("source_verdict", v) for v in original.values()]
            reviews[group].update(v["status"] for v in initial_rows if v["status"] in {"pass", "fail", "uncertain"})
            for decision in initial[group].values():
                if "blind_solution" in decision:
                    blind["attempts"] += 1
                    blind["changed_status"] += decision["status"] != decision["source_verdict"]["status"]
            for key, record in released.items():
                if decisions.get(key, {}).get("status") != "pass":
                    raise ValueError(f"{uid}/{group}/{key}: missing semantic pass")
                expected = revised.get(key, authored[key]) if group == "question" and key in rechecked else authored[key]
                if record != expected:
                    raise ValueError(f"{uid}/{group}/{key}: accepted content differs from reviewed proposal")
        for event in audit.get("history", []):
            if event.get("step") == "final_screen":
                final_screen[event["result"]["status"]] += 1
            if event.get("step") == "memory_source_screen":
                memory_screen[event["result"]["status"]] += 1
            if event.get("step") == "adjudicate":
                third[event["result"]["status"]] += 1
            if event.get("step") == "adjudicate_original":
                third_original[event["result"]["status"]] += 1
            if event.get("step") == "adjudicate_proof_check":
                third[event["previous"]["status"]] -= 1
                third[event["result"]["status"]] += 1
            if event.get("step") == "recheck":
                result = event["result"]
                reviews[event["kind"]][result["status"]] += 1
                if "blind_solution" in result:
                    blind["attempts"] += 1
                    blind["changed_status"] += result["status"] != result["source_verdict"]["status"]
        table = compile_user(u, story)
        for k in TABLES:
            stat["accepted"][k] += len(table[k])
            tables[k].extend(table[k])
        stat["types"].update(a["type"] for a in table["annotations"])
        stat["actions"].update(a["action"] for a in table["answers"])
        stat["stops"].update(a["stop_reason"] for a in table["answers"] if a["action"] == "STOP")
        snapshots.append({"user_id": uid, "split": u["split"],
                          "memory": _decisions(audit, "memory"), "question": _decisions(audit, "question"),
                          "released_queries": {q["key"]: row["query_id"] for q, row in zip(story["questions"], table["queries"]) if "key" in q},
                          "released_memories": {m["key"]: row["memory_id"] for m, row in zip(story["memories"], table["memories"]) if "key" in m}})
        excluded = audit.get("quarantined", [])
        errors.extend(dict(x, user_id=uid) for x in excluded)
        for origin, items in (("generation", raw.get("history", [])), ("audit", audit.get("history", []))):
            if isinstance(items, dict):
                items = [items]
            history.extend({"user_id": uid, "stage": origin, "record": obj} for obj in items)
        _sample_examples(samples, uid, story, all_proposed, excluded)
        if "accepted_revision" not in samples:
            originals = _keyed(raw["questions"], "q")
            for q in story["questions"]:
                key = q["key"]
                before = originals.get(key)
                if key in rechecked and key in revised and before and before != q:
                    samples["accepted_revision"] = dict(_example(story, q), user_id=uid, key=key,
                        before_query=before["query"], before_gold=before["sets"] or before["stop"],
                        previous_reason=initial["question"][key]["reason"], reason=q["reason"])
                    break
    return (tables, stats, reviews, final, blind, third, third_original, final_screen, memory_screen,
            extra_counts, extra_authors, snapshots, errors, history, samples)


def _usage(root, config):
    usage = Provider(root, config).usage()
    models = {}
    format_skips = []
    for path in (root / "cache" / "responses").glob("*.json"):
        if ".failed-" in path.name:
            continue
        record = read(path)
        models[(record["stage"], record["model"], record["model_digest"], record["ollama_version"])] = True
        if record["stage"] == "annotation" and "/revision/" in record["key"]:
            answers = json.loads(record["response"])
            if isinstance(answers, dict):
                format_skips.extend([record["key"].split("/")[0], key] for key, value in answers.items()
                                    if isinstance(value, dict) and "skip_reason" in value)
    usage["models"] = [dict(stage=stage, model=model, digest=digest, ollama=ollama)
                       for stage, model, digest, ollama in sorted(models)]
    usage["cached_format_skips"] = sorted(format_skips)
    return usage


def _smoke(directory, stats):
    output = {}
    for split in SPLITS:
        n = stats[split]["accepted"]["states"]
        seen = {r["state_id"] for r in iter_inputs(directory, split)}
        supervised = {r["state_id"] for r in iter_examples(directory, split)}
        targets = 0
        for r in iter_examples(directory, split, action="READ"):
            options = r["target"]["acceptable_next_memory_ids"]
            bank = {m["memory_id"] for m in r["input"]["memories"]}
            if not options or not set(options) <= bank:
                raise ValueError(f"{r['state_id']}: FM target does not resolve to a real memory")
            targets += 1
        if len(seen) != n or seen != supervised or targets != stats[split]["actions"]["READ"]:
            raise ValueError(f"{split}: loader counts differ from serialized states")
        output[split] = {"states": len(seen), "read_with_real_targets": targets}
    return output


def _personalized(tables):
    annotations = {r["query_id"]: r for r in tables["annotations"]}
    bank = {r["memory_id"]: r["text"] for r in tables["memories"]}
    stems = defaultdict(list)
    for q in tables["queries"]:
        annotation = annotations[q["query_id"]]
        options = [[bank[mid] for mid in group] for group in annotation["sufficient_evidence_sets"]]
        if options:
            stems[q["query"]].append({"user_id": q["user_id"], "evidence": options})
    return [{"query": key, "users": values} for key, values in stems.items()
            if len({v["user_id"] for v in values}) > 1 and
            len({json.dumps(v["evidence"], ensure_ascii=False) for v in values}) > 1]


def _bridge_example(directory):
    """Follow one released path from the JSONL state and answer tables."""
    decisions = {d["user_id"]: d for d in _rows(directory, "review_decisions")}
    preferred = decisions.get("u14", {}).get("released_queries", {}).get("q6")
    annotations = [a for a in _rows(directory, "annotations") if a["type"] == "bridge" and a["requires"]]
    if not annotations:
        return None
    answers = {a["state_id"]: a for a in _rows(directory, "answers")}
    states = defaultdict(dict)
    for state in _rows(directory, "states"):
        states[state["query_id"]][tuple(state["selected_memory_ids"])] = state
    queries = {q["query_id"]: q for q in _rows(directory, "queries")}
    memories = {m["memory_id"]: m for m in _rows(directory, "memories")}
    messages = {m["message_id"]: m for m in _rows(directory, "messages")}
    for a in sorted(annotations, key=lambda row: row["query_id"] != preferred):
        qid = a["query_id"]
        q = queries[qid]
        for path, terminal in states[qid].items():
            if (answers[terminal["state_id"]]["stop_reason"] != "sufficient_evidence" or
                    not any(node in path and set(prereqs) <= set(path[:path.index(node)])
                            for node, prereqs in a["requires"].items() if prereqs)):
                continue
            steps = []
            for i in range(len(path) + 1):
                state = states[qid][path[:i]]
                answer = answers[state["state_id"]]
                mid = path[i] if i < len(path) else None
                if mid and mid not in answer["acceptable_next_memory_ids"]:
                    raise ValueError(f"{qid}: published example has an unreachable transition")
                steps.append({**state, **answer, "chosen_memory_id": mid,
                              "chosen_text": memories[mid]["text"] if mid else None})
            key = next(k for k, v in decisions[q["user_id"]]["released_queries"].items() if v == qid)
            refs = dict.fromkeys(ref for mid in path for ref in memories[mid]["source_message_ids"])
            return {**q, "key": key, "steps": steps, "sources": [messages[ref] for ref in refs],
                    "recent": [messages[ref] for ref in q["recent_message_ids"]]}
    raise ValueError("no released bridge terminal exhibits its published prerequisite")


def _overlap(root, inputs, pilot):
    path = root / ("semantic_overlap.pilot.json" if pilot else "semantic_overlap.json")
    if not path.exists():
        return None
    report = read(path)
    dialogue_hashes = {uid: entry.get("dialogue.json") for uid, entry in inputs["users"].items()}
    if (report["source_dialogue_sha256"] != dialogue_hashes or report["pilot"] != pilot or
            report["version"] != inputs["config"]["version"]):
        raise ValueError("embedding-overlap report is bound to a different set of dialogues")
    return report


def _table(headers, values):
    def row(xs):
        return "| " + " | ".join(str(x).replace("|", "\\|").replace("\n", " ") for x in xs) + " |"
    return [row(headers), row(["---"] * len(headers)), *(row(v) for v in values)]


def _report(stats, config, pilot):
    by, total = stats["splits"], stats["total"]
    props, accepted = total["proposed"], total["accepted"]
    version, usage = config["version"], stats["usage"]
    n = props["users"]
    sessions = n * config["sessions_per_user"]
    lo, hi = config["messages_per_session"]
    mlo, mhi = config["memories_per_user"]
    title = "파일럿" if pilot else "초기 데이터"
    lines = [f"# 초불이 순차 기억 회수 {title} 검증 보고서", "",
             f"데이터 버전 `{version}`. 독립 검수를 통과한 기억 {accepted['memories']}개와 "
             f"문항 {accepted['queries']}개에서 순서가 있는 탐색 상태 {accepted['states']}개를 얻었다.",
             "", "## 생성 목표와 실제 규모", ""]
    metrics = [("사용자", n, props["users"], accepted["personas"]),
               ("세션", sessions, props["sessions"], accepted["sessions"]),
               ("메시지", f"{sessions*lo}–{sessions*hi}", props["messages"], accepted["messages"]),
               ("기억", f"{n*mlo}–{n*mhi}", props["memories"], accepted["memories"]),
               ("회수 문항", n*config["questions_per_user"], props["queries"], accepted["queries"]),
               ("탐색 상태", "경로에 따라 결정", "검수 후 계산", accepted["states"])]
    lines += _table(["단위", "설정 목표", "검수 전 생성", "공개 데이터"], metrics)
    lines += ["", f"이 버전의 사용자별 원안, 추가 문항과 생성 이력에서 집계한 기억 초안은 "
              f"{props['memory_drafts']}개, 문항 초안은 "
              f"{props['question_drafts']}개였다. 같은 문항의 재시도도 초안 수에 포함했다. "
              "표의 검수 전 생성 수는 생성 단계에서 참조와 형식을 확인한 뒤 남은 제안이다. "
              "이전 파일럿 교정본은 이 표의 수량에서 제외하며, 그때 발생한 실제 호출은 원장 누계에 들어 있다."]
    if props["supplemental_queries"]:
        lines += ["", f"검수 전 문항 {props['queries']}개 중 기본 원안은 {props['primary_queries']}개, "
                  f"7번째 세션이 끝나는 시점에 새로 작성한 문항은 {props['supplemental_queries']}개다. "
                  "추가 문항은 기존 실패 문항의 교정 횟수에서 제외했다. 질문 작성 시 기존 원문·분할을 고정했다."]
    if stats["memory_profiles"]:
        c = stats["memory_profiles"]
        lines += ["", f"공개 기억 수는 사용자당 최소 {min(c.values())}개, 최대 {max(c.values())}개다. "
                  f"사건 날짜·시각이 명시된 기억은 {stats['dated_memories']}개다. 날짜가 모호한 경우 "
                  "`event_time`을 비워 두었다."]
    if stats["relations"]:
        lines += ["", "공개 기억의 변경 관계", ""]
        lines += _table(["변경 유형", "건수"], sorted(stats["relations"].items()))
    lines += ["", "## 분할별 데이터", ""]
    fields = ("personas", "sessions", "messages", "memories", "queries", "states")
    lines += _table(["분할", "사용자", "세션", "메시지", "기억", "문항", "상태"],
                    [[s, *[by[s]["accepted"][f] for f in fields]] for s in SPLITS])
    lines += ["", "각 문항은 주 유형 하나를 갖는다. 충분한 정보를 읽은 뒤의 종료는 "
              "각 유형에서 도달하는 탐색 상태로 센다.", ""]
    lines += _table(["문항 유형", *SPLITS, "합계"],
                    [[k, *[by[s]["types"][k] for s in SPLITS], total["types"][k]]
                     for k in dict.fromkeys([*QUESTION_TYPES, *sorted(total["types"])])])
    profiles = stats["question_profiles"]
    if profiles:
        missing = [uid for uid, count in profiles.items() if count == 0]
        lines += ["", f"사용자별 통과 문항은 최소 {min(profiles.values())}개, 최대 {max(profiles.values())}개다. "
                  f"통과 문항이 0개인 사용자는 {', '.join(missing) if missing else '없다'}.", ""]
        lines += _table(["사용자", "통과 문항"], sorted(profiles.items()))
    lines += ["", "## 읽기와 종료", ""]
    metrics = []
    for group, keys in (("actions", ("READ", "STOP")),
                        ("stops", ("sufficient_evidence", "no_useful_memory", "current_context_sufficient"))):
        metrics.extend([k, *[by[s][group][k] for s in SPLITS], total[group][k]] for k in keys)
    lines += _table(["상태 또는 종료 이유", *SPLITS, "합계"], metrics)
    coverage = stats["coverage"]
    lines += ["", f"대체 충분 근거 집합이 있는 문항 {coverage['alternative_sets']}개, "
              f"여러 기억이 필요한 문항 {coverage['multi_memory']}개, 선행 읽기 조건이 있는 문항 "
              f"{coverage['gated']}개다. 다음 정답이 두 개 이상인 상태는 {coverage['multiple_next']}개다.",
              "", "## 자동 검증", "",
              f"JSON 스키마, 참조, 계보, 시간, 모든 허용 경로 및 STOP 검사에서 위반은 "
              f"{stats['structural_errors']}건이었다. 이름·숫자를 치환한 복사는 숫자 정규화와 "
              "문자열 유사도(0.87)를 이용해 대화 이력·세션·출처를 붙인 질문 단위로 검사했다. "
              f"탐지한 일치 쌍은 {stats['duplicate_matches']}쌍이었다. 질문 문구만 같고 실제 근거가 "
              "다른 개인화 사례는 허용했다.",
              "", f"저장한 세 분할을 로더로 다시 읽어 탐색 상태 {sum(v['states'] for v in stats['loader'].values())}개를 "
              "대조했다. READ의 허용 목표마다 실제 기억 텍스트가 존재하는지 검사했다. "
              "개별 검사 횟수는 `structural_validation.json`, 파일별 SHA-256은 `hashes.json`에 있다.",
              "", "## 의미 검수와 격리", "",
              "기억 검수에는 원문과 당시 알 수 있던 기억을 제공했다. 질문 검수에는 질의 시각까지의 "
              "대화, 당시 후보 기억, 최근 대화와 제안한 정답을 제공했다. 별도 프롬프트를 사용한 LLM 자동 검수다.",
              ""]
    if stats["same_query_personalized"]:
        item = stats["same_query_personalized"][0]
        lines += [f"여러 사용자에게 같은 발화를 주고 서로 다른 근거를 얻은 질문 문구가 "
                  f"{len(stats['same_query_personalized'])}개다. 예시「{item['query']}」", ""]
        for v in item["users"][:2]:
            lines.append(f"- {v['user_id']}의 한 충분 집합 · " + " / ".join(v["evidence"][0]))
        lines += [""]
    if stats["overlap"]:
        o = stats["overlap"]
        lines += [f"기존 {o['model']} 인코더로 분할을 넘는 사용자 이력 {o['histories']}쌍과 "
                  f"세션 {o['sessions']}쌍을 비교했다. 코사인 유사도 상위 쌍과 원문은 "
                  "`semantic_overlap.json`에 있다.", ""]
    lines += _table(["단위", "판정 기록", "통과", "실패", "미확정"],
                    [[label, sum(count.values()), count["pass"], count["fail"], count["uncertain"]]
                     for label, count in stats["reviews"].items()])
    if stats["blind"]["attempts"]:
        b = stats["blind"]
        lines += ["", f"질문 판정 {b['attempts']}건에서는 제안 정답을 숨긴 채 후보 기억과 질문·최근 대화만 "
                  "주고 별도로 풀게 했다. 이 풀이를 원문 대조 판정과 결합해 "
                  f"{b['changed_status']}건의 상태가 달라졌다. 표에는 결합 판정 한 건으로 집계했다."]
    if stats["third_model"]:
        c = stats["third_model"]
        lines += ["", f"구조 검사를 통과한 수정안 가운데 1·2차 결합 판정에서 통과하지 못한 문항 "
                  f"{sum(c.values())}개를 별도 모델 `{config['provider']['models']['adjudicate']}`로 판정했다. "
                  "제안한 각 충분 집합의 최소성과 대안, 읽기 순서, 각 기억의 원문 인용을 확인했다. "
                  f"3차 판정은 통과 {c['pass']}개, 실패 {c['fail']}개, 미확정 {c['uncertain']}개다. "
                  "위 1·2차 판정 횟수와 분리했다."]
    if stats["third_original"]:
        c = stats["third_original"]
        lines += ["", f"수정자가 대안을 제안하지 못했고 1차 두 의견이 엇갈린 원래 문항 {sum(c.values())}개도 "
                  f"제3 모델이 별도로 확인했다. 원안 증명 통과 {c['pass']}개, 실패 {c['fail']}개, "
                  f"미확정 {c['uncertain']}개다. 원본 인용·최소 집합·선행 조건과 최종 Codex 근거 대조까지 "
                  f"모두 통과해 공개한 원안은 {stats['confirmed_originals']}개다."]
    if stats["supplemental_review"]:
        c = stats["supplemental_review"]
        lines += ["", "세션 7 신규 문항은 현재 Codex 세션의 작성 역할별로 만들었다. "
                  "이 작성 작업의 Ollama 요청은 0건이며 세션 내부 토큰 수는 미계측이다.", ""]
        lines += _table(["작성자", "신규 문항 수"], sorted(stats["supplemental_authors"].items()))
        lines += ["", f"구조 검사 제외 {c['excluded_structural']}개. 나머지는 독립 27B 모델에 제안 정답을 "
                  f"보여주지 않고 풀게 했고, 본문·원문 인용과 최소 충분 집합을 대조했다. 통과 {c['pass']}개, "
                  f"실패 {c['fail']}개, 미확정 {c['uncertain']}개다. 이후 최종 근거 대조까지 통과한 "
                  f"추가 문항은 {stats['accepted_supplemental']}개다."]
        if stats["supplemental_unquoted_stop"]:
            lines += ["", f"신규 문항 중 {stats['supplemental_unquoted_stop']}개는 27B도 "
                      "`no_useful_memory`를 선택했으나, 현재 질의나 최근 발화의 정확한 인용을 "
                      "증명에 담지 못해 미확정으로 격리했다."]
    if stats["final_screen"]:
        c = stats["final_screen"]
        lines += ["", f"상위 검수에서 잠정 통과한 문항 전부({sum(c.values())}개)를 Codex(현재 세션)가 "
                  "질의 시점의 원문·후보·제안 정답과 대조했다. "
                  f"통과 {c['pass']}건, 실패 {c['fail']}건, 미확정 {c['uncertain']}건이다. "
                  "최종 공개 문항은 이 대조까지 통과했다. 이 대조의 Ollama 요청은 0건이며 "
                  "현재 세션의 개별 입력·출력 토큰 수는 제공되지 않았다."]
    if stats["memory_screen"]:
        c = stats["memory_screen"]
        lines += ["", f"질문 검수에 앞서 Codex(현재 세션)가 변경 관계의 원문과 변경 대상 기억을 "
                  f"{sum(c.values())}건 대조했다. 통과 {c['pass']}건, 실패 {c['fail']}건, 미확정 "
                  f"{c['uncertain']}건이다. 이 세션 대조의 Ollama 호출은 0건이며 토큰은 미계측이다."]
    if stats["final_memory_screen"]:
        lines += ["", f"최종 원문 대조에서 짧은 호응이나 대화 진행 발언 {stats['final_memory_screen']}개를 "
                  "기억에서 제외했다. 원래 발화와 직전 판정은 이력에 보존했다."]
    lines += ["", "위 판정 기록은 최초 의미 검수와 수정 후 의미 재검수를 각각 센다. 아래 표는 "
              "동일 항목의 마지막 상태를 한 번 센다. 참조 오류로 모델에 보내지 못한 항목도 별도로 표시한다.", ""]
    lines += _table(["단위", "최종 통과 판정", "최종 실패", "최종 미확정", "구조 검사 제외"],
                    [[key, *[c[k] for k in ("pass", "fail", "uncertain", "excluded_structural")]]
                     for key, c in stats["final_decisions"].items()])
    lines += ["", f"최종 격리 항목은 {stats['quarantine_count']}개다. 항목마다 판정 사유와 제안된 원본을 "
              f"`quarantine.jsonl`에 저장했다. 생성·수정 이력 {stats['history_count']}건은 "
              "`revision_history.jsonl`, 사용자별 최종 판정은 `review_decisions.jsonl`에서 확인할 수 있다."]
    if stats["attributed_edits"]:
        lines += ["", "수정 이력에 작성 주체가 지정된 제안", ""]
        lines += _table(["작성 주체", "수정 제안"], sorted(stats["attributed_edits"].items()))
    fmt = stats["format_recovery"]
    if fmt["no_candidate_format"]:
        lines += ["", f"최초 편집 응답 {fmt['no_candidate_format']}건에서는 편집된 본문·근거가 없는 "
                  "skip_reason만 반환됐다. 해당 응답을 보존하고 명시적 질문 필드를 갖춘 형식으로 한 번씩 "
                  "복구를 요청했다. 이 수는 문항별 형식 복구 수이며 사용량 표의 묶음 요청 수와 단위가 다르다. "
                  f"최종 형식에서 편집자가 실제 대안 부재를 명시한 건수는 {fmt['editor_declined']}건이다. "
                  "이유만 담긴 형식 응답은 실질적인 수정안으로 세지 않았다."]
        if fmt["uncounted_cached_skips"]:
            lines += ["", f"추가로 중단 시점에 사용자별 수정 파일에 반영되기 전에 캐시에만 남은 "
                      f"초기 형식 응답은 {len(fmt['uncounted_cached_skips'])}건이다. "
                      f"전체 응답 캐시의 skip_reason 문항 수는 {fmt['cached_format_skips']}건이다."]
    if stats["failure_reasons"]:
        lines += ["", "격리 사유 예시", ""]
        lines.extend(f"- {reason} ({count}건)" for reason, count in stats["failure_reasons"])
    if stats["revision_examples"]:
        lines += ["", "기록된 수정·생성 이력 예시", ""]
        for h in stats["revision_examples"]:
            event = h["record"]
            if isinstance(event, dict):
                summary = event.get("reason") or (event.get("result") or {}).get("reason") or event.get("step")
                lines.append(f"- {h['user_id']} · {event.get('key', '')} · "
                             f"{event.get('outcome') or event.get('step') or h['stage']} · {summary or ''}")
            else:
                lines.append(f"- {h['user_id']} · {event}")
    for tag, example in stats["examples"].items():
        section = {"pass": "통과 문항", "issue_question": "격리된 제안 문항", "issue_memory": "격리된 제안 기억",
                   "accepted_revision": "실제 수정 후 통과한 문항"}[tag]
        lines += ["", f"### {section} · {example['user_id']}", ""]
        if tag == "accepted_revision":
            lines += [f"- 수정 전 발화「{example['before_query']}」",
                      "- 수정 전 제안 근거 " + json.dumps(example["before_gold"], ensure_ascii=False),
                      f"- 수정 전 판정 근거 · {example['previous_reason']}"]
        lines.extend(f"- 출처 {ref}「{utterance}」" for ref, utterance in example["source"])
        lines.extend(f"- 기억 {key}「{fact}」" for key, fact in example["memories"])
        if not example["memories"]:
            lines.append("- 제안한 근거 기억이 없다.")
        if example["query"]:
            lines += [f"- 현재 발화「{example['query']}」",
                      f"- 질의 기준 · {example['at']} 발화 직후",
                      "- " + ("통과 정답 " if tag in {"pass", "accepted_revision"} else "제안 정답 ") +
                      json.dumps(example["gold"], ensure_ascii=False)]
            if example["requires"]:
                lines.append("- 기억별 선행 조건 " + json.dumps(example["requires"], ensure_ascii=False))
        else:
            lines.append("- 이 기억을 정답으로 참조한 제안 문항은 없다.")
        lines.append(f"- 사유 · {example['reason']}")
    if stats["bridge_example"]:
        e = stats["bridge_example"]
        lines += ["", f"### 순차 회수 경로 · {e['user_id']}/{e['key']}", "",
                  f"현재 발화「{e['query']}」 · 질의 시각 `{e['as_of']}` · 질의 ID `{e['query_id']}`", ""]
        for m in e["recent"]:
            lines.append(f"- 최근 발화 · {m['role']}「{m['text']}」")
        for m in e["sources"]:
            lines.append(f"- 원문 `{m['message_id']}` · {m['role']}「{m['text']}」")
        lines += ["", "공개한 상태·정답 테이블에 저장된 경로를 순서대로 읽었다.", ""]
        lines += _table(["선택한 기억 수", "행동", "허용되는 다음 기억 ID", "이 단계에서 읽은 내용", "종료 이유"],
                        [[len(step["selected_memory_ids"]), step["action"],
                          ", ".join(step["acceptable_next_memory_ids"]) or "—", step["chosen_text"] or "—",
                          step["stop_reason"] or "—"] for step in e["steps"]])
    lines += ["", "## 모델과 실행량", ""]
    for m in usage["models"]:
        lines.append(f"- {m['stage']} · {m['model']} · Ollama {m['ollama']} · SHA-256 `{m['digest']}`")
    lines += ["", "요청 수는 요청 원장의 시점별 누계다. 캐시 재사용은 별도로 센다. "
              "토큰 합계는 Ollama가 반환한 입력·출력 카운트이며 응답 카운트가 없는 요청은 별도 열에 표시한다.", ""]
    lines += _table(["단계", "모델", "결과", "요청", "입력 토큰", "출력 토큰", "출력 미계측"],
                    [[r[k] if r[k] is not None else "미계측" for k in
                      ("stage", "model", "status", "requests", "input_tokens", "output_tokens", "unmetered_requests")]
                     for r in usage["requests"]])
    limits = config["provider"]
    lines += ["", f"캐시 재사용 {sum(usage['cache_hits'].values())}회. 실행 설정은 동시 요청 "
              f"{limits['concurrency']}개, 총 요청 {limits['max_requests']}회, 요청당 출력 최대 "
              f"{limits['max_output_tokens']}토큰, 총 출력 예산 {limits['max_total_output_tokens']}토큰, "
              f"전송 재시도 {limits['retries']}회다.", "", "## 재검증과 후속 학습", ""]
    release_path = f"runs/{version}/pilot" if pilot else f"data/{version}"
    command_link = "../commands.ko.md" if pilot else f"../../runs/{version}/commands.ko.md"
    lines += [f"생성·단계별 재개·검수 때 실제 사용한 명령은 실행 기록에 있다. [실행 기록]({command_link})", ""]
    lines += ["`mindmap_fintris` 폴더에서 다음 명령으로 무결성을 다시 확인할 수 있다.", "",
              "```shell", f"python -B validate.py {release_path}",
              "python -B -m unittest test_validation test_release", "```", "",
              "원래 실행의 파일 검증 결과는 "
              f"`runs/{version}/{'pilot' if pilot else 'full'}.verification.json`에 저장했다. "
              "별도 테스트는 다른 사용자의 기억과 미래 정정 정보를 주입하거나 STOP에 가짜 목표를 "
              "붙인 fixture가 검증에서 거절되는지 확인한다.", "",
              f"데이터 경로는 `{release_path}`다. `loader.iter_inputs`는 입력을 읽고 "
              "`loader.iter_examples`는 상태별 정답을 별도로 반환한다. `action=\"READ\"`로 "
              "실제 다음 기억이 있는 상태를 선택할 수 있다. 분할 키, 시간 기준과 예제 코드는 "
              "`CONTRACT.ko.md`에 있다.", "", "## 범위와 한계", "",
              "모든 등장인물과 발화는 합성 데이터다. 의미 검수에는 모델이 놓친 대체 근거나 "
              "원문의 함의가 남을 수 있다. 문자열 유사도는 자유로운 패러프레이즈를 전부 알아내지 못한다. "
              "탐색 상태는 허용된 기억을 차례로 선택한 경로에서 만들었으므로 잘못된 기억을 먼저 고른 "
              "상태에서의 복구는 별도 검증이 필요하다. "
              "서비스 사용자 분포나 실제 회상 성능은 측정하지 않았다. 기준선·FM 학습과 제품 연결은 후속 단계다."]
    if not coverage["gated"] or not coverage["alternative_sets"]:
        lines += ["", "이번 통과분에는 순차 의존 또는 대체 충분 근거 문항이 없는 항목이 있다. "
                  "위의 문항 수와 상태 수를 확인한 뒤 해당 동작을 평가해야 한다."]
    if stats["residual_role_markers"]["messages"]:
        marker = stats["residual_role_markers"]
        lines += ["", f"원본 발화 {stats['total']['accepted']['messages']:,}개 중 "
                  f"{marker['messages']}개 끝에 생성 모델의 역할 표식 `b_assistant_`가 붙어 있다. "
                  f"원문을 보존했으며 이 발화를 최근 문맥에 포함하는 공개 문항은 {marker['queries']}개다."]
    if not stats["same_query_personalized"]:
        lines += ["", "이 통과본에는 질문 문구가 완전히 같고 충분 근거 본문이 서로 다른 사용자 쌍이 없다."]
    if stats["overlap"] and stats["overlap"].get("closest_session"):
        pair = stats["overlap"]["closest_session"]
        lines += ["", f"분할이 다른 세션 중 {pair['ids'][0]}와 {pair['ids'][1]}의 코사인 유사도가 "
                  f"{pair['cosine']:.5f}로 가장 높았다. 사용자 원문의 문자 4-그램 자카드 유사도는 "
                  f"{pair['user_text_4gram_jaccard']:.6f}다."]
        if set(pair["ids"]) == {"u09/8", "u19/8"} and pair["cosine"] == 0.88184:
            lines.append("두 사용자의 앞선 사건과 주변 사정은 다르지만, 바다 휴가 후기를 말하고 "
                         "일상으로 돌아오는 부분은 분할 사이에 공통으로 남아 있다.")
    return "\n".join(lines) + "\n"


def release(root, selected_users, config, pilot=False):
    root = Path(root)
    version = config["version"]
    if not version or Path(version).name != version or version in {".", ".."}:
        raise ValueError("version must name a single release directory")
    destination = root / "pilot" if pilot else HERE / "data" / version
    verification_path = root / ("pilot.verification.json" if pilot else "full.verification.json")
    fingerprint, inputs = _signature(root, selected_users, config)
    if destination.exists():
        if read(destination / "provenance.json")["source_sha256"] != fingerprint:
            raise ValueError(f"{destination}: frozen inputs changed; assign a new version")
        check = validate_directory(destination)
        if not check["passed"]:
            raise ValueError(f"frozen release verification failed: {check['errors'][:3]}")
        dump(verification_path, check)
        return destination
    fixed = read(root / "split_manifest.json")
    (data, by, reviews, final, blind, third, original, screen, memory_screen, extra, authors,
     decisions, quarantine, history, examples) = _collect(root, selected_users, verify_final=True)
    structural = validate_tables(data, manifest=fixed)
    log = root / ("pilot.structural.json" if pilot else "full.structural.json")
    dump(log, structural)
    if not structural["passed"]:
        raise ValueError(f"structural validation failed; see {log}: {structural['errors'][:3]}")
    total = {key: sum((by[s][key] for s in SPLITS), Counter()) for key in by["train"]}
    coverage = {
        "alternative_sets": sum(len(a["sufficient_evidence_sets"]) > 1 for a in data["annotations"]),
        "multi_memory": sum(bool(a["sufficient_evidence_sets"]) and
                            all(len(s) > 1 for s in a["sufficient_evidence_sets"]) for a in data["annotations"]),
        "gated": sum(bool(a["requires"]) for a in data["annotations"]),
        "multiple_next": sum(len(a["acceptable_next_memory_ids"]) > 1 for a in data["answers"]),
    }
    reasons = Counter(x.get("reason", "") for x in quarantine)
    overlap = _overlap(root, inputs, pilot)
    overview = ({"model": overlap["encoder"]["model"],
                 "histories": overlap["history_pairs"]["comparisons"],
                 "sessions": overlap["session_pairs"]["comparisons"],
                 "closest_session": next(iter(overlap["session_pairs"]["top_cosine"]), None)}
                if overlap else None)
    stats = {"splits": by, "total": total, "coverage": coverage, "reviews": reviews, "final_decisions": final,
             "blind": blind, "third_model": third, "third_original": original,
             "supplemental_review": extra, "supplemental_authors": authors,
             "accepted_supplemental": sum(bool(v.get("additional_proof") and v["status"] == "pass")
                                          for decision in decisions for v in decision["question"].values()),
             "confirmed_originals": sum(bool(v.get("requires_final_screen") and v["status"] == "pass")
                                        for decision in decisions for v in decision["question"].values()),
             "final_screen": screen, "memory_screen": memory_screen,
             "structural_errors": len(structural["errors"]), "duplicate_matches": len(structural["duplicate_matches"]),
             "quarantine_count": len(quarantine), "history_count": len(history), "examples": examples,
             "failure_reasons": reasons.most_common(3), "revision_examples": history[:2],
             "usage": _usage(root, config), "same_query_personalized": _personalized(data),
             "overlap": overview}
    stats["memory_profiles"] = {p["user_id"]: 0 for p in data["personas"]}
    stats["question_profiles"] = {p["user_id"]: 0 for p in data["personas"]}
    for m in data["memories"]:
        stats["memory_profiles"][m["user_id"]] += 1
    for q in data["queries"]:
        stats["question_profiles"][q["user_id"]] += 1
    stats["dated_memories"] = sum(m["event_time"] is not None for m in data["memories"])
    marked = {m["message_id"] for m in data["messages"] if m["text"].rstrip().endswith("b_assistant_")}
    stats["residual_role_markers"] = {"messages": len(marked), "queries": sum(
        bool(marked.intersection(q["recent_message_ids"])) for q in data["queries"])}
    stats["final_memory_screen"] = sum(h["stage"] == "audit" and h["record"].get("step") == "final_memory_screen"
                                       for h in history if isinstance(h["record"], dict))
    supplemental_checks = (h["record"]["result"] for h in history if isinstance(h["record"], dict)
                           and h["record"].get("step") == "additional_review")
    stats["supplemental_unquoted_stop"] = sum(
        r["status"] == "uncertain" and (r.get("proof") or {}).get("decision") == "no_useful_memory"
        and "STOP을 뒷받침하는 현재 발화/최근 대화 인용 오류" in r["reason"]
        for r in supplemental_checks)
    stats["relations"] = Counter(m["relation"]["kind"] for m in data["memories"] if m["relation"])
    stats["attributed_edits"] = Counter(h["record"]["author"] for h in history
                                       if isinstance(h["record"], dict) and h["record"].get("author")
                                       and h["record"].get("step") != "additional_review")
    stats["format_recovery"] = {
        "no_candidate_format": sum(isinstance(h["record"], dict) and h["record"].get("step") == "format_no_candidate" for h in history),
        "editor_declined": sum(isinstance(h["record"], dict) and h["record"].get("outcome") == "no_candidate" for h in history),
    }
    checked = {(h["user_id"], h["record"]["key"]) for h in history if
               isinstance(h["record"], dict) and h["record"].get("step") == "format_no_candidate"}
    users = {u["user_id"] for u in selected_users}
    cached = [tuple(k) for k in stats["usage"]["cached_format_skips"] if k[0] in users]
    stats["format_recovery"].update(cached_format_skips=len(cached),
                                    uncounted_cached_skips=sorted(set(cached) - checked))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".fintris-", dir=destination.parent) as scratch:
        stage = Path(scratch) / "release"
        stage.mkdir()
        for table in TABLES:
            rows(stage / f"{table}.jsonl", data[table])
        rows(stage / "quarantine.jsonl", quarantine)
        rows(stage / "revision_history.jsonl", history)
        rows(stage / "review_decisions.jsonl", decisions)
        dump(stage / "split_manifest.json", fixed)
        dump(stage / "provenance.json", {"source_sha256": fingerprint, "source": inputs, "synthetic": True,
                                        "version": version, "pilot": pilot})
        dump(stage / "structural_validation.json", structural)
        if overlap:
            dump(stage / "semantic_overlap.json", overlap)
        stats["loader"] = _smoke(stage, by)
        stats["bridge_example"] = _bridge_example(stage)
        dump(stage / "dataset_stats.json", stats)
        (stage / "REPORT.md").write_text(_report(stats, config, pilot), encoding="utf-8")
        dump(stage / "hashes.json", {"version": version, "sha256": {
            p.name: sha(p) for p in sorted(stage.iterdir()) if p.is_file()}})
        check = validate_directory(stage)
        if not check["passed"]:
            raise ValueError(f"persisted release verification failed: {check['errors'][:3]}")
        if _signature(root, selected_users, config)[0] != fingerprint:
            raise ValueError("source files changed during release; retry after generation completes")
        # An existing release is never overwritten. The staged files are on the same volume.
        try:
            os.rename(stage, destination)
        except OSError:
            if not destination.exists():
                raise
            frozen = read(destination / "provenance.json")
            check = validate_directory(destination)
            if frozen["source_sha256"] != fingerprint or not check["passed"]:
                raise
            dump(verification_path, check)
            return destination
    dump(verification_path, check)
    return destination
