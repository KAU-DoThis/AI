"""Bounded, third-model audit of disputed revisions with source-backed evidence."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing

if __package__:
    from .release import dump, read
    from .review import _Story, _check_solution
else:
    from release import dump, read
    from review import _Story, _check_solution


PROMPT = Path(__file__).resolve().parent / "prompts" / "adjudicate.txt"
CHECKS = ("clear_intent", "type_matches", "minimal", "all_alternatives")


def _schema(keys, compact=False):
    string = {"type": "string"}

    def obj(fields):
        return {"type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False}

    def array(items):
        return {"type": "array", "items": items}

    item = obj({
        "verdict": {"enum": ["PASS", "FAIL", "UNCERTAIN"]},
        "decision": {"enum": ["READ", "current_context_sufficient", "no_useful_memory", "ambiguous"]},
        "sets": array(array(string)),
        "witnesses": array(obj({k: string for k in ("id", "source", "quote", "need")})),
        "gates": array(obj({k: string for k in ("first", "then", "why")})),
        "checks": obj({k: {"type": "boolean"} for k in CHECKS}),
        **{k: string for k in ("context_ref", "context_quote", "distractor_id", "distractor_quote", "reason")},
    })
    if compact:
        # Limit narrative fields so two long explanations cannot truncate another case.
        props = item["properties"]
        props["reason"] = {"type": "string", "maxLength": 220}
        props["gates"]["items"]["properties"]["why"] = {"type": "string", "maxLength": 100}
        witness = props["witnesses"]["items"]["properties"]
        witness["need"] = {"type": "string", "maxLength": 100}
        witness["quote"] = {"type": "string", "maxLength": 130}
        for key in ("context_quote", "distractor_quote"):
            props[key] = {"type": "string", "maxLength": 130}
    return obj({key: item for key in keys})


def _message(view, ref):
    return view.source[ref]["text"]


def _groups(raw):
    if not isinstance(raw, list) or any(not isinstance(s, list) or not s or
                                        not all(isinstance(k, str) for k in s) or
                                        len(s) != len(set(s)) for s in raw):
        raise ValueError("충분 집합 형식 오류")
    result = {frozenset(group) for group in raw}
    if len(raw) != len(result) or any(a < b for a in result for b in result):
        raise ValueError("중복이거나 불필요한 포함 관계가 있는 충분 집합")
    return result


def _proof(value, q, snapshot, view):
    """Evaluate against the actual visible bank and raw sources, without trusting prose labels."""
    if not isinstance(value, dict) or not isinstance(value.get("reason"), str) or not value["reason"].strip():
        raise ValueError("판정 사유 누락")
    if value["verdict"] != "PASS":
        return "fail" if value["verdict"] == "FAIL" else "uncertain"
    if not all(value["checks"].get(k) is True for k in CHECKS):
        raise ValueError("의도·유형·최소성·대체 근거 중 확인되지 않은 항목")
    target_sets = _groups(q["sets"])
    expected = "READ" if target_sets else q["stop"]
    if value["decision"] != expected or _groups(value["sets"]) != target_sets:
        raise ValueError("독립 선정한 행동·충분 집합과 제안이 다름")
    targets = set().union(*target_sets)
    witnesses = {}
    for witness in value["witnesses"]:
        mid, ref, quote = (witness[k] for k in ("id", "source", "quote"))
        item = snapshot.get(mid)
        if (mid in witnesses or not item or ref not in item["source"] or
                not quote.strip() or quote not in item["text"] or quote not in _message(view, ref) or
                not witness["need"].strip()):
            raise ValueError("기억 인용·원문 참조·필요성 증명 오류")
        witnesses[mid] = witness
    if targets != witnesses.keys():
        raise ValueError("충분 집합의 노드와 인용된 노드가 다름")
    expected_edges = {(first, then) for then, refs in q.get("requires", {}).items() for first in refs}
    edges = set()
    for gate in value["gates"]:
        pair = (gate["first"], gate["then"])
        if (not gate["why"].strip() or pair in edges or not set(pair) <= witnesses.keys()):
            raise ValueError("선행 조건의 원문 증명 누락")
        edges.add(pair)
    if edges != expected_edges:
        raise ValueError("독립 선정한 선행 조건 불일치")
    context = {"query": q["query"], **{ref: _message(view, ref) for ref in q["recent"]}}
    ref, quote = value["context_ref"], value["context_quote"]
    mid, rejected_quote = value["distractor_id"], value["distractor_quote"]
    if expected == "READ":
        if (ref or quote) and (ref not in context or not quote.strip() or quote not in context[ref]):
            raise ValueError("READ의 부가 맥락 인용이 질의 또는 최근 발화에서 확인되지 않음")
        if (mid or rejected_quote) and (mid not in snapshot or mid in targets or not rejected_quote.strip()
                                        or rejected_quote not in snapshot[mid]["text"]):
            raise ValueError("READ의 부가 방해 기억 인용이 실제 비정답 후보에서 확인되지 않음")
    else:
        if ref not in context or not quote.strip() or quote not in context[ref]:
            raise ValueError("STOP을 뒷받침하는 현재 발화/최근 대화 인용 오류")
        if expected == "no_useful_memory" and snapshot:
            if mid not in snapshot or not rejected_quote.strip() or rejected_quote not in snapshot[mid]["text"]:
                raise ValueError("가장 근접한 실제 후보와 인용 누락")
        elif mid or rejected_quote:
            raise ValueError("STOP 유형과 맞지 않는 방해 기억 인용")
    return "pass"


def _one(provider, uid, cutoff, questions, previous, view):
    end = view.source[cutoff]["timestamp"]
    snapshot = {m["key"]: m for m in view.snapshot(end)}
    items = []
    for q in questions:
        k = q["key"]
        items.append({
            "key": k, "query": q["query"], "type": q["type"],
            "recent": [[ref, view.source[ref]["role"], _message(view, ref)] for ref in q["recent"]],
            "gold_sets": [[[mid, snapshot[mid]["text"]] for mid in group] for group in q["sets"]],
            "gold_gates": [[first, then, snapshot[first]["text"], snapshot[then]["text"]]
                           for then, keys in q.get("requires", {}).items() for first in keys],
            "gold_stop": q.get("stop"), "blind_solution": previous[k].get("blind_solution"),
        })
    payload = {"as_of": end, "original_dialogue": view.transcript(end),
               "available_memories": list(snapshot.values()), "questions": items}
    prompt = PROMPT.read_text(encoding="utf-8") + "\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    keys = [q["key"] for q in questions]
    job = f"{uid}/{cutoff}"
    schema = _schema(keys, compact=True)
    cap = min(8192, max(3000, 1350 * len(keys) + 900))
    # Preserve successful assessments made before the output budget was calibrated.
    if hasattr(provider, "database"):
        with closing(sqlite3.connect(provider.database)) as db:
            signatures = db.execute("SELECT signature FROM requests WHERE stage='adjudicate' AND job=? "
                                    "AND status='ok' AND model=?", (job, provider.models["adjudicate"])).fetchall()
        legacy = _schema(keys)
        for (signature,) in signatures:
            path = provider.cache / f"{signature}.json"
            if path.is_file():
                request = read(path)["request"]
                if request["prompt"] == prompt and request["format"] == legacy:
                    schema, cap = legacy, request["options"]["num_predict"]
                    break
    try:
        reply = provider.call("adjudicate", job, prompt, schema=schema, max_tokens=cap)
    except RuntimeError as exc:
        if "JSONDecodeError" not in str(exc) and "incomplete response" not in str(exc):
            raise
        # The transport ledger retains the malformed outputs. A partial JSON verdict
        # cannot qualify any individual case, including the first key in the object.
        return {k: {"status": "uncertain", "reason": "3차 응답의 JSON 완결성을 확인할 수 없음 · " + str(exc),
                    "proof": None} for k in keys}
    results = {}
    for q in questions:
        evidence = reply.get(q["key"]) if isinstance(reply, dict) else None
        try:
            status = _proof(evidence, q, snapshot, view)
            reason = evidence["reason"]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            status, reason = "uncertain", f"3차 인용·형식 검증 실패 · {exc}"
        results[q["key"]] = {"status": status, "reason": reason, "proof": evidence}
    return results


def _original_disputes(story, revision, decisions, view):
    """A declined edit is not evidence. Require affirmative independent support for the original."""
    declined = {h["key"] for h in revision.get("history", []) if h.get("outcome") == "no_candidate"}
    eligible = {}
    for q in story["questions"]:
        k = q["key"]
        verdict = decisions[k]
        if (k not in declined or k in revision["proposals"] or
                verdict["status"] not in {"fail", "uncertain"} or "source_verdict" not in verdict):
            continue
        end = view.source[q["at"]]["timestamp"]
        bank = {m["key"]: m for m in view.snapshot(end)}
        if any(mid not in bank for group in q["sets"] for mid in group):
            continue
        item = {"query": q["query"], "recent": [[ref, view.source[ref]["role"], _message(view, ref)]
                                                for ref in q["recent"]],
                "gold": {"sufficient_sets": q["sets"], "requires": q.get("requires", {}),
                         "empty_stop_reason": q.get("stop")}}
        blind_agrees = _check_solution(verdict.get("blind_solution"), bank, item) is None
        if verdict["source_verdict"]["status"] == "pass" or blind_agrees:
            eligible[k] = q
    return eligible


def adjudicate(provider, meta, story, folder, config):
    folder = Path(folder)
    record = read(folder / "audit.json")
    revision = read(folder / "revisions.json")
    accepted = read(folder / "accepted.json")
    digest = hashlib.sha256(json.dumps(story, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if not all(r.get("story_sha256") == digest for r in (record, revision)):
        raise ValueError("3차 검수의 원본 지문이 다름")
    if provider.models["adjudicate"] in {provider.models["review"], provider.models["annotation"]}:
        raise ValueError("독립 제3 모델 이름을 설정하세요")
    proposals = revision["proposals"]
    rechecked = {h["key"]: h["result"] for h in record["history"] if h.get("step") == "recheck"}
    adjudicated = {h["key"] for h in record["history"] if h.get("step") in {"adjudicate", "adjudicate_original"}}
    if not set(proposals) <= rechecked.keys():
        raise ValueError("수정 후 2차 검수를 먼저 실행하세요")
    groups = defaultdict(list)
    for k, q in proposals.items():
        last = rechecked[k]
        if k not in adjudicated and last["status"] != "pass":
            groups[q["at"]].append(q)
    view = _Story(meta, {"sessions": story["sessions"], "memories": accepted["memories"]})
    originals = _original_disputes(story, revision, record["question"], view)
    for k, q in originals.items():
        if k not in adjudicated:
            groups[q["at"]].append(q)
    if len(groups) > 3:
        raise ValueError("사용자별 3차 검수 시점 묶음 한도(3) 초과")
    # A prior parser treated any auxiliary citation on READ as invalid. Recheck those
    # already stored proofs locally. Never elicit a second third-model opinion for a key.
    normalized = {h["key"] for h in record["history"] if h.get("step") == "adjudicate_proof_check"}
    needs_reparse = any(h.get("step") == "adjudicate" and h["key"] not in normalized and
                        h["result"].get("reason") == "3차 인용·형식 검증 실패 · READ의 STOP 전용 정보 혼재"
                        for h in record["history"])
    if not groups and not needs_reparse:
        return
    for h in tuple(record["history"]):
        k = h.get("key")
        if h.get("step") != "adjudicate" or k in normalized:
            continue
        old = h["result"]
        if old.get("reason") != "3차 인용·형식 검증 실패 · READ의 STOP 전용 정보 혼재":
            continue
        q = proposals[k]
        snapshot = {m["key"]: m for m in view.snapshot(view.source[q["at"]]["timestamp"])}
        proof = old["proof"]
        try:
            status, reason = _proof(proof, q, snapshot, view), proof["reason"]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            status, reason = "uncertain", f"3차 인용·형식 검증 실패 · {exc}"
        result = {"status": status, "reason": reason, "proof": proof}
        record["history"].append({"kind": "question", "key": k, "step": "adjudicate_proof_check",
                                  "previous": old, "result": result})
        record["question"][k].update(status=status, reason=reason, adjudication=result)
    for at, batch in groups.items():
        for k, result in _one(provider, meta["user_id"], at, batch, record["question"], view).items():
            previous = record["question"][k]
            if k in originals:
                status, reason = result["status"], result["reason"]
                record["history"].append({"kind": "question", "key": k, "step": "adjudicate_original",
                                          "attempt": 1, "model": provider.models["adjudicate"],
                                          "previous": previous, "result": result})
                record["question"][k] = {**previous, "status": status, "reason": reason,
                                         "original_adjudication": result,
                                         "requires_final_screen": status == "pass"}
                continue
            decision = {**previous, "status": result["status"], "reason": result["reason"],
                        "adjudication": result}
            record["history"].append({"kind": "question", "key": k, "step": "adjudicate",
                                      "attempt": 1, "model": provider.models["adjudicate"],
                                      "previous": previous, "result": result})
            record["question"][k] = decision
    questions = [proposals.get(q["key"], q) for q in story["questions"]]
    base = {q["key"] for q in questions}
    additional = [q for q in accepted["questions"] if q["key"] not in base]
    accepted["questions"] = [q for q in questions if record["question"][q["key"]]["status"] == "pass"] + additional
    record["quarantined"] = [r for r in record["quarantined"] if r["kind"] != "question" or
                              r["key"] not in base or r.get("stage") == "final_screen"]
    retained = {r["key"] for r in record["quarantined"] if r["kind"] == "question"}
    for q in questions:
        verdict = record["question"][q["key"]]
        if verdict["status"] != "pass" and q["key"] not in retained:
            record["quarantined"].append({"kind": "question", "key": q["key"], "record": q,
                                          "reason": verdict["reason"]})
    dump(folder / "accepted.json", accepted)
    dump(folder / "audit.json", record)
