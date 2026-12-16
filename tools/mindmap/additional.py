"""Blindly solve newly authored session-seven questions once per user before freezing."""
import hashlib
import json
from pathlib import Path

if __package__:
    from .adjudicate import _proof, _schema
    from .release import dump, read, sha
    from .review import _Story
    from .screen import _load_screen_inputs, digest
else:
    from adjudicate import _proof, _schema
    from release import dump, read, sha
    from review import _Story
    from screen import _load_screen_inputs, digest


HERE = Path(__file__).resolve().parent
PROMPT = HERE / "prompts" / "additional_blind.txt"
METHOD = "independent_blind_27b_with_literal_sources"


def _identity(meta, raw, folder, authored, view):
    uid = meta["user_id"]
    at = authored["at"]
    if at != f"7.{len(raw['sessions'][6])}":
        raise ValueError(f"{uid}: newly authored questions require the seventh session cutoff")
    source_sha = hashlib.sha256(json.dumps(raw,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    if source_sha != authored["story_sha256"]:
        raise ValueError(f"{uid}: additional author used a different source")
    questions = authored["questions"]
    if len(questions)>8 or [q["key"] for q in questions] != [f"x{i+1}" for i in range(len(questions))]:
        raise ValueError(f"{uid}: new question keys or batch size invalid")
    if any(q["at"] != at for q in questions) or not authored["author"].strip():
        raise ValueError(f"{uid}: additional author or cutoff missing")
    path = folder.parent.parent / "additional_questions" / f"{uid}.json"
    end = view.source[at]["timestamp"]
    return dict(story_sha256=source_sha,authored_sha256=sha(path),bank_sha256=digest(view.snapshot(end)),
                prompt_sha256=sha(PROMPT),method=METHOD)


def check_saved(meta, raw, folder, authored, saved, view):
    identity = _identity(meta, raw, folder, authored, view)
    if any(saved.get(k) != v for k,v in identity.items()):
        raise ValueError(f"{meta['user_id']}: stale additional review")
    results = saved["results"]
    if set(results) != {q["key"] for q in authored["questions"]}:
        raise ValueError("incomplete additional review")
    bank = {m["key"]:m for m in view.snapshot(view.source[authored["at"]]["timestamp"])}
    for q in authored["questions"]:
        decision = results[q["key"]]
        if decision.get("status") not in {"pass","fail","uncertain","excluded_structural"} or not decision.get("reason"):
            raise ValueError(f"{q['key']}: invalid additional review")
        if decision["status"] == "pass" and _proof(decision["proof"],q,bank,view) != "pass":
            raise ValueError(f"{q['key']}: missing independent grounded solution")


def _solve(provider, meta, raw, folder, authored, view, memories):
    if __package__:
        from .compiler import compile_user
        from .audit import structural
    else:
        from compiler import compile_user
        from audit import structural
    uid = meta["user_id"]
    at = authored["at"]
    end = view.source[at]["timestamp"]
    bank = {m["key"]:m for m in view.snapshot(end)}
    results, eligible = {}, []
    source = view.transcript(end)
    messages = {row[0]:row for row in source}
    earlier = {q["query"].strip() for q in raw["questions"]}
    revised = read(folder/"revisions.json")
    earlier.update(q["query"].strip() for q in revised["proposals"].values())
    for q in authored["questions"]:
        problem = structural(meta,memories,raw["sessions"],q)
        if q["query"].strip() in earlier:
            problem = "이전에 제안한 질문과 문장이 동일함"
        earlier.add(q["query"].strip())
        if problem:
            results[q["key"]] = dict(status="excluded_structural",reason=problem,proof=None)
        else:
            eligible.append(q)
    if eligible:
        compile_user(meta,dict(sessions=raw["sessions"],memories=memories,questions=eligible))
        inputs = [dict(key=q["key"],query=q["query"],recent=[messages[k] for k in q["recent"]]) for q in eligible]
        payload = dict(as_of=end,questions=inputs,available_memories=list(bank.values()),source_dialogue=source)
        prompt = PROMPT.read_text(encoding="utf-8") + "\n" + json.dumps(payload,ensure_ascii=False,separators=(",",":"))
        try:
            answers = provider.call("adjudicate",f"{uid}/additional/{at}",prompt,
                                    schema=_schema((q["key"] for q in eligible),compact=True),
                                    max_tokens=min(8192,1500*len(eligible)+512))
        except RuntimeError as exc:
            if "JSONDecodeError" not in str(exc) and "incomplete response" not in str(exc):
                raise
            answers = {}
            for q in eligible:
                results[q["key"]] = dict(status="uncertain",reason=f"완결된 독립 JSON 풀이를 받지 못함 · {exc}",proof=None)
        for q in eligible:
            if q["key"] not in answers:
                results.setdefault(q["key"],dict(status="uncertain",reason="독립 모델에서 이 문항의 풀이가 누락됨",proof=None))
                continue
            proof = answers[q["key"]]
            try:
                status = _proof(proof,q,bank,view)
                reason = proof["reason"]
            except (KeyError,TypeError,ValueError,AttributeError) as exc:
                status, reason = "uncertain", f"독립 풀이와 출처·최소 근거 검증 불일치 · {exc}"
            results[q["key"]] = dict(status=status,reason=reason,proof=proof)
    saved = dict(**_identity(meta,raw,folder,authored,view),model=provider.models["adjudicate"],results=results)
    check_saved(meta,raw,folder,authored,saved,view)
    dump(folder/"additional_review.json",saved)
    return saved


def additional(provider, meta, raw, folder, config):
    folder = Path(folder)
    path = folder.parent.parent/"additional_questions"/f"{meta['user_id']}.json"
    if not path.exists():
        return
    authored = read(path)
    approved, audit, _ = _load_screen_inputs(meta,raw,folder)
    view = _Story(meta,approved)
    _identity(meta,raw,folder,authored,view)
    if (folder/"additional_review.json").exists():
        saved = read(folder/"additional_review.json")
        check_saved(meta,raw,folder,authored,saved,view)
        if saved.get("model") != provider.models["adjudicate"]:
            raise ValueError("추가 질문을 검수한 모델이 현재 버전 설정과 다릅니다.")
    else:
        saved = _solve(provider,meta,raw,folder,authored,view,approved["memories"])
    prior = {h["key"]:h for h in audit["history"] if h.get("step")=="additional_review"}
    for q in authored["questions"]:
        key = q["key"]
        result = saved["results"][key]
        if key in prior:
            if prior[key]["result"] != result:
                raise ValueError(f"{key}: saved additional review changed")
            continue
        audit["question"][key] = dict(status=result["status"],reason=result["reason"],additional_proof=result,
                                      author=authored["author"],method=METHOD)
        audit["history"].append(dict(step="additional_review",kind="question",key=key,author=authored["author"],result=result))
        if result["status"]!="pass":
            audit["quarantined"].append(dict(kind="question",key=key,record=q,reason=result["reason"],stage="additional_review"))
    # Rebuild the small suffix from the ledger. A worker interrupted between the
    # two atomic writes cannot introduce duplicate questions when it resumes.
    extra_keys = set(saved["results"])
    approved["questions"] = [q for q in approved["questions"] if q["key"] not in extra_keys] + [
        q for q in authored["questions"] if audit["question"][q["key"]]["status"]=="pass"]
    dump(folder/"accepted.json",approved)
    dump(folder/"audit.json",audit)
