"""Review fresh v2 histories from source, then solve their questions without gold labels."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata

if __package__:
    from .provider import Provider
    from .release import dump, read, sha
    from .review import _Story, _check_solution
    from .v2_reconstruct import hints, reconstruct
else:
    from provider import Provider
    from release import dump, read, sha
    from review import _Story, _check_solution
    from v2_reconstruct import hints, reconstruct

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "v2_review_config.json"
ROOT = HERE / "runs" / "fintris-recall-ko-v2"
SOURCE = HERE / "prompts" / "v2_source_review.txt"
BLIND = HERE / "prompts" / "v2_blind_retrieval.txt"
RECONSTRUCT = HERE / "prompts" / "v2_reconstruct.txt"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def identity(meta, story, cfg):
    return {"story_sha256": digest(story), "meta_sha256": digest(meta), "config_sha256": digest(cfg),
            "source_prompt_sha256": sha(SOURCE), "blind_prompt_sha256": sha(RECONSTRUCT)}


def opaque(keys, salt, prefix):
    shuffled = sorted(keys, key=lambda key: digest([salt, key]))
    return {key: f"{prefix}{i+1}" for i, key in enumerate(shuffled)}


def obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def arr(items, **kw):
    return {"type": "array", "items": items, **kw}


def short(n):
    return {"type": "string", "maxLength": n}


def enum(options):
    return {"type": "string", "enum": list(options)}


def call(provider, key, file, payload, schema, cap):
    prompt = file.read_text(encoding="utf8") + "\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return provider.call("review", key, prompt, schema=schema, max_tokens=cap)


def source_screen(provider, meta, story, cfg):
    uid = meta["user_id"]
    view = _Story(meta, story)
    a = opaque(view.cards, uid + "/source", "M")
    if not a:
        return {}
    bank = []
    for key in sorted(a, key=a.get):
        record = view.cards[key]
        rel = record["relation"]
        bank.append({"id": a[key], "original":[[ref,view.source[ref]["role"],view.source[ref]["text"]] for ref in record["source"]],
                     "memory": record["text"], "time": record["available_at"], "relation":
                     {"kind":rel["kind"],"prior":view.cards[rel["target"]]["text"]} if rel else None})
    schema = obj(a_verdicts=obj(**{alias:enum(["pass","fail","uncertain"]) for alias in sorted(a.values())}),
                 b_issues=arr(obj(id=enum(a.values()), reason=short(65)),maxItems=6))
    reply = call(provider, f"{uid}/v2/source", SOURCE, {"dialogue": [r for _, r in view.messages], "memories": bank},
                 schema, cfg["memory_review_output_tokens_per_card"] * len(bank) + 300)
    verdicts = reply.get("a_verdicts", {})
    issues = {row["id"]: row["reason"] for row in reply.get("b_issues", [])}
    out = {}
    for key, alias in a.items():
        record = view.cards[key]
        refs = record["source"]
        texts = [view.source[r]["text"] for r in refs if view.source[r]["role"] == "user"]
        attested = any(record["text"] in t for t in texts)
        if verdicts.get(alias) in ("fail","uncertain"):
            state, why = verdicts[alias], issues.get(alias) or "원문 검수 모델이 해당 기억을 보류/거절함"
        elif verdicts.get(alias) != "pass" or alias in issues:
            state, why = "uncertain", "원문 판정 누락 또는 세부 사유와 판정이 일치하지 않음"
        elif not attested:
            state, why = "uncertain", "기억 전문이 사용자 출처의 연속 인용으로 확인되지 않음"
        else:
            state, why = "pass", "독립 모델의 원문 대조와 사용자 출처의 연속 본문이 일치함"
        out[key] = {"status": state, "reason": why, "source": refs, "text": record["text"]}
    # Source-verified relation targets must also survive filtering.
    for key in sorted(view.cards, key=lambda k: view.cards[k]["available_at"]):
        rel = view.cards[key]["relation"]
        if out[key]["status"] == "pass" and rel and out[rel["target"]]["status"] != "pass":
            out[key].update(status="uncertain", reason="변경 대상이 원문 검수에서 제외됨")
    return out


def simple(s):
    return "".join(re.findall(r"[가-힣a-z0-9]+", unicodedata.normalize("NFKC", s).lower()))


def _convert(proof, ids):
    decisions = {"READ": ("READ", "none"), "CONTEXT": ("STOP", "current_context_sufficient"),
                 "ABSENT": ("STOP", "no_useful_memory"), "HOLD": ("HOLD", "ambiguous")}
    action, stop = decisions[proof["decision"]]
    sets = [[{"id": ids[w["id"]], "quote": w["quote"]} for w in group] for group in proof["sets"]]
    gates = [[ids[g["first"]], ids[g["next"]]] for g in proof["links"]]
    return dict(action=action, stop=stop, sets=sets, gates=gates, context_quote=proof["context_quote"],
                reason=proof["answer"])


def _gate(q, proof, ids, bank, recent):
    """Check the first-to-second clue against both visible cards and its alternatives."""
    w = q.get("witness")
    if not isinstance(w, dict):
        return "구조", "bridge 원안에 에피소드/식별 단서 증명이 없음"
    first, second = w["first"], w["second"]
    rivals = w["competing_seconds"]
    if (not w["episode_id"] or not w["why"].strip() or not set(rivals).intersection(bank)
            or len(set(rivals)) != len(rivals) or set(rivals).intersection({first, second})):
        return "구조", "독립 사건·경쟁 결과 기억·필요성 증명이 불완전함"
    cue, name, answer = (simple(w[k]) for k in ("clue", "entity", "answer"))
    a, b = simple(bank[first]["text"]), simple(bank[second]["text"])
    visible = simple(q["query"] + "".join(r[2] for r in recent))
    if (not cue or not name or not answer or cue not in a or cue not in visible or name not in a or name not in b or answer not in b
            or name in visible or answer in visible or answer in a):
        return "순서필요성", "질의→첫 식별 단서→대상별 결과의 경계나 원문에 문제가 있음"
    links = [g for g in proof["links"] if ids[g["first"]] == first and ids[g["next"]] == second]
    if len(links) != 1 or name not in simple(links[0]["clue"]):
        return "의미불일치", "올바른 노드를 선택해도 독립 풀이가 밝힌 중간 대상이 다름"
    if answer not in simple(proof["answer"]):
        return "답내용미확정", "노드·순서는 맞지만 독립 풀이의 실제 답에서 제안 결과값을 확인하기 어려움"
    return None


def assess(q, proof, ids, bank, view):
    recent = [[ref, view.source[ref]["role"], view.source[ref]["text"]] for ref in q["recent"]]
    if any(mid not in bank for group in q["sets"] for mid in group):
        return {"status": "fail", "category": "출처격리", "reason": "제안 근거가 이 시점의 검수 통과 기억에 없음"}
    item = {"query": q["query"], "recent": recent, "gold": {"sufficient_sets": q["sets"],
            "requires": q.get("requires", {}), "empty_stop_reason": q.get("stop")}}
    try:
        solved = _convert(proof, ids)
        why = _check_solution(solved, bank, item)
        if why:
            actual = {frozenset(w["id"] for w in group) for group in solved["sets"]}
            same = actual == {frozenset(g) for g in q["sets"]}
            if "인용" in why and same:
                cat = "인용형식"
            elif "순서" in why:
                cat = "순서불일치"
            elif solved["action"] == "HOLD":
                cat = "모호함"
            else:
                cat = "의미불일치"
            return {"status": "uncertain", "category": cat, "reason": why, "solution": solved}
        if q["type"] == "bridge":
            issue = _gate(q, proof, ids, bank, recent)
            if issue:
                return {"status": "uncertain", "category": issue[0], "reason": issue[1], "solution": solved}
    except (TypeError, KeyError, ValueError, AttributeError) as exc:
        return {"status": "uncertain", "category": "판정형식", "reason": f"증명·참조를 복원할 수 없음 · {exc}"}
    return {"status": "pass", "category": "통과", "reason": "독립 풀이·출처·최소 집합·필수 순서 일치",
            "solution": solved}


def solve_batch(provider, uid, at, batch, view, cfg, no):
    end = view.source[at]["timestamp"]
    bank = {m["key"]: m for m in view.snapshot(end)}
    # Blinding also conceals authoring order, memory families and question type.
    names = opaque(bank, uid + "/blind", "C")
    ids = {a: k for k, a in names.items()}
    qnames = opaque([q["key"] for q in batch], f"{uid}/questions/{at}", "P")
    cards = []
    for key in sorted(names, key=names.get):
        m = bank[key]
        rel = m["relation"]
        cards.append([names[key], m["text"], m["status"], m["available_at"],
                      [rel["kind"], names.get(rel["target"])] if rel else None])
    tasks = {}
    for q in sorted(batch,key=lambda q:qnames[q["key"]]):
        tasks[qnames[q["key"]]] = {"query":q["query"], "recent":[[view.source[ref]["role"],view.source[ref]["text"]]
            for ref in q["recent"]], "lexical_neighbors":[[names[k] for k in g] for g in hints(q["query"],bank)]}
    identifier = enum(ids) if ids else short(6)
    item = obj(op=enum(["CHAIN","ONE","ALL","ANY","LOCAL","MISSING","HOLD"]), first=enum(["",*ids]),
               cue=short(65),who=short(35),facts=arr(obj(id=identifier,value=short(100))),
               answer=short(140),local=short(105))
    schema = obj(**{a: item for a in sorted(qnames.values())})
    reply = call(provider, f"{uid}/v2/reconstruct/{at}/{no}", RECONSTRUCT,
                 {"as_of": end, "cards": cards, "questions": tasks}, schema,
                 320 + cfg["blind_output_tokens_per_question"] * len(tasks))
    result = {}
    for q in batch:
        proof = reply.get(qnames[q["key"]], {})
        result[q["key"]] = {**assess_reconstruction(q, proof, ids, bank, view), "blind_result": proof,
                            "aliases": ids, "snapshot_sha256": digest(list(bank.values()))}
    return result


def assess_reconstruction(q, proof, ids, bank, view):
    recent=[[ref,view.source[ref]["role"],view.source[ref]["text"]] for ref in q["recent"]]
    if any(k not in bank for g in q["sets"] for k in g):
        return {"status":"fail","category":"출처격리","reason":"제안 근거가 이 시점의 검수 통과 기억에 없음"}
    item={"query":q["query"],"recent":recent,"gold":{"sufficient_sets":q["sets"],
          "requires":q.get("requires",{}),"empty_stop_reason":q.get("stop")}}
    try:
        solved,category,reason=reconstruct(proof,q,ids,bank,recent)
        if solved:
            reason=_check_solution(solved,bank,item)
            if reason:
                category="순서불일치" if "순서" in reason else "의미불일치"
            if not reason and q["type"]=="bridge":
                g=solved["gates"][0]
                check={"links":[{"first":g[0],"next":g[1],"clue":proof["who"]}], "answer":proof["answer"]}
                error=_gate(q,check,{k:k for k in bank},bank,recent)
                if error:category,reason=error
            if not reason and q["type"] in {"direct","multi","historical_vs_current","change","polarity"}:
                expected=q.get("answer_text")
                values=expected if isinstance(expected,list) else [expected] if expected else []
                actual=simple(proof["answer"])
                if any(simple(v) not in actual for v in values):
                    category,reason="답내용미확정","카드 경로는 일치하지만 독립 최종 답에서 모든 요청 값을 확인하지 못함"
    except (ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:
        return {"status":"uncertain","category":"판정형식","reason":f"독립 구조 풀이 해석 실패 · {exc}"}
    return {"status":"uncertain" if reason else "pass","category":category if reason else "통과",
            "reason":reason or "가린 원문 구절·최종 답·최소 충분 집합·선행 조건이 함께 일치함","solution":solved}


def judge_user(provider, meta, story, cfg):
    uid = meta["user_id"]
    memories = source_screen(provider, meta, story, cfg)
    approved = [m for m in story["memories"] if memories[m["key"]]["status"] == "pass"]
    view = _Story(meta, {**story, "memories": approved})
    groups = defaultdict(list)
    for q in story["questions"]:
        groups[q["at"]].append(q)
    decisions = {}
    cap = cfg["blind_batch_size"]
    for at, qs in groups.items():
        for i in range(0, len(qs), cap):
            decisions.update(solve_batch(provider, uid, at, qs[i:i+cap], view, cfg, i//cap + 1))
    return {"user_id": uid, "identity": identity(meta, story, cfg), "reviewer": provider.models["review"],
            "memory": memories, "question": decisions}


def review_user(provider, root, meta, cfg):
    uid = meta["user_id"]
    folder = root / "users" / uid
    output = folder / "semantic_review.json"
    story = read(folder / "story.json")
    if output.exists():
        saved = read(output)
        if saved["identity"] == identity(meta, story, cfg):
            return saved
        pilot=root/"calibration"/"initial"/f"{uid}.json"
        if not (meta["split"]=="train" and pilot.is_file() and read(pilot)==saved):
            raise ValueError(f"{uid}: semantic review needs a matching immutable source")
    saved = judge_user(provider, meta, story, cfg)
    dump(output, saved)
    return saved


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--users", nargs="+")
    args = p.parse_args()
    cfg = read(CONFIG)
    provider = Provider(args.root, cfg)
    manifest = read(args.root / "split_manifest.json")
    selected = set(args.users or [m["user_id"] for m in manifest["users"]])
    for meta in manifest["users"]:
        if meta["user_id"] in selected:
            record = review_user(provider, args.root, meta, cfg)
            print(meta["user_id"], {k: dict(Counter(v["status"] for v in record[k].values()))
                                    for k in ("memory", "question")}, flush=True)


if __name__ == "__main__":
    main()
