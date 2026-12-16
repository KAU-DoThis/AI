"""Gate training rows on independent semantic verdicts and bounded revisions."""
from collections import defaultdict
import hashlib
import re
if __package__:
    from .compiler import compile_user
    from .generate import HERE, STR, array, compact, obj, prompt, read, save
    from .review import _Story, review_memories, review_questions
    from .screen import memory_source_screen
else:
    from compiler import compile_user
    from generate import HERE, STR, array, compact, obj, prompt, read, save
    from review import _Story, review_memories, review_questions
    from screen import memory_source_screen


def keyed(story, table):
    return {item["key"]:item for item in story[table]}


def source_digest(story):
    return hashlib.sha256(compact(story).encode("utf-8")).hexdigest()


def require_source(record, story):
    if record.get("story_sha256") != source_digest(story):
        raise ValueError("검수 원본이 바뀌었습니다. audit 단계를 다시 실행하세요.")


def structural(meta, memories, sessions, question):
    try:
        compile_user(meta, {"memories":memories, "sessions":sessions, "questions":[question]})
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        return str(exc)
    bank = {m["key"]:m for m in memories}
    recent = set(question["recent"])
    kind = question["type"]
    if kind in {"no_useful_memory","current_context_sufficient"}:
        if question["stop"] != kind:
            return "문제 유형과 빈 근거 종료 이유 불일치"
    elif not question["sets"]:
        return "이 유형에는 실제 READ 근거가 필요함"
    if kind in {"multi","bridge"} and any(len(group)<2 for group in question["sets"]):
        return "여러 기억을 요구하는 유형에 단일 기억만으로 충분한 경로가 있음"
    if kind=="bridge" and not question["requires"]:
        return "연쇄 회수 유형에 실제 선행 조건이 없음"
    if kind=="contextual" and not recent:
        return "최근 발화가 생략 표현을 해소하는 데 필요함"
    if question["recent"]:
        session, turn = map(int,question["at"].split("."))
        suffix = [f"{session}.{i}" for i in range(turn-len(recent)+1,turn+1)]
        if question["recent"] != suffix:
            return "recent는 질의 직전 같은 세션의 연속된 발화여야 함"
    for group in question["sets"]:
        if all(set(bank[k]["source"]) <= recent for k in group):
            return "충분 집합의 모든 출처가 최근 대화에 그대로 있음"
    return None


def _export(folder, story, approved_memories, questions, record):
    accepted = {**story, "memories":approved_memories,
                "questions":[q for q in questions if record["question"][q["key"]]["status"]=="pass"]}
    accepted.pop("history", None)
    save(folder/"accepted.json",accepted)
    save(folder/"audit.json",record)


def audit(provider, meta, story, folder, config):
    judgments = review_memories(provider,meta,story)
    judgments, memory_history = memory_source_screen(meta, story, folder, config, judgments)
    # A bare acknowledgement can be a useful conversation turn but has no fact
    # that can be read back from an isolated memory node.
    empty_replies = {
        "응","네","그래","그치","그쵸","그렇지","맞아","맞아요","그래야지","알고있어",
        "알겠어","고마워","고마워요","아마그럴거야","아직은모르겠어","아직요","거의그런느낌이야",
        "이번엔꼭챙겨야해","응그게첫단추거든","맞아요그게문제인것같아요",
    }
    for m in story["memories"]:
        key = m["key"]
        if re.sub(r"[\s.,!?~…]+","",m["text"]) in empty_replies and judgments[key]["status"]=="pass":
            previous = judgments[key]
            reason = "독립적으로 읽을 수 있는 사건·대상·취향이 없는 호응 또는 지시 표현"
            judgments[key] = {**previous,"status":"excluded_structural","reason":reason}
            memory_history.append(dict(kind="memory",key=key,step="empty_utterance",
                                       previous=previous,reason=reason,quote=m["text"]))
    # A relation cannot survive without its target, including a chain of revisions.
    active = {k for k,v in judgments.items() if v["status"]=="pass"}
    bank = keyed(story,"memories")
    while True:
        orphans = {k for k in active if bank[k].get("relation") and bank[k]["relation"]["target"] not in active}
        if not orphans:
            break
        active -= orphans
    memories = [m for m in story["memories"] if m["key"] in active]
    quarantine = []
    for k, m in bank.items():
        if k not in active:
            why = judgments[k]["reason"] if judgments[k]["status"]!="pass" else "관계 대상 기억이 격리됨"
            quarantine.append(dict(kind="memory",key=k,record=m,reason=why))
    qs, decisions, history = [], {}, memory_history
    for q in story["questions"]:
        error = structural(meta, memories, story["sessions"], q)
        if error:
            history.append(dict(kind="question",key=q["key"],step="precheck",reason=error))
            decisions[q["key"]] = {"status":"excluded_structural","reason":error}
        else:
            qs.append(q)
    decisions.update(review_questions(provider, meta, {**story,"questions":qs,"memories":memories}))
    for q in story["questions"]:
        verdict = decisions[q["key"]]
        if verdict["status"]!="pass":
            quarantine.append(dict(kind="question",key=q["key"],record=q,reason=verdict["reason"]))
    record = {"story_sha256":source_digest(story),"memory":judgments,"question":decisions,"quarantined":quarantine,"history":history,
              "method":"local_llm_automatic","review_model":provider.models["review"]}
    save(folder/"initial_audit.json",record)
    _export(folder, story, memories, story["questions"], record)


def repair(provider, meta, story, folder, config):
    """One revision maximum per question, grouped by the genuine query-time snapshot."""
    limit = config["semantic_repairs"]
    if limit not in (0, 1):
        raise ValueError("semantic_repairs supports 0 or 1")
    initial = read(folder/"initial_audit.json")
    require_source(initial, story)
    rejected = {r["key"] for r in initial["quarantined"] if r["kind"]=="memory"}
    memories = [m for m in story["memories"] if m["key"] not in rejected]
    groups = defaultdict(list)
    revisions, history = {}, []
    legacy = meta["user_id"] in config["pilot_dialogue_format_users"]
    previous_records = {}
    format_recoveries = set()
    if not legacy and (folder/"revisions.json").is_file():
        previous_run = read(folder/"revisions.json")
        require_source(previous_run, story)
        if previous_run["audit_sha256"] != source_digest(initial):
            raise ValueError("수정 대상의 최초 검수 결과가 바뀌었습니다.")
        if previous_run.get("format_version") == 2:
            return
        save(folder/"repair_format_v1.json", previous_run)
        previous_records = {h["key"]:h for h in previous_run["history"]}
    preset = read(HERE/"pilot_edits.json").get(meta["user_id"], {})
    editorial = folder.parent.parent/"reviewed_revisions"/(meta["user_id"]+".json")
    if editorial.is_file():
        preset = read(editorial)
    edits = preset.get("questions", {}) if preset.get("story_sha256")==source_digest(story) else {}
    for q in story["questions"]:
        key = q["key"]
        if not limit or (initial["question"][key]["status"]=="pass" and
                         (key not in edits or editorial.is_file())):
            continue
        if key in previous_records:
            prior = previous_records[key]
            if "proposal" in prior:
                history.append(prior)
                if key in previous_run["proposals"]:
                    revisions[key] = previous_run["proposals"][key]
                continue
            format_recoveries.add(key)
            history.append({**prior,"step":"format_no_candidate","attempt":0})
        if key in edits:
            candidate = {**q,"requires":{},**edits[key]}
            error = structural(meta,memories,story["sessions"],candidate)
            if not error:
                revisions[key] = candidate
            history.append(dict(kind="question",key=key,attempt=1,previous=q,proposal=candidate,
                                author=preset.get("author","Codex 파일럿 원문 대조"),reason=initial["question"][key]["reason"],
                                precheck_error=error))
        else:
            groups[q["at"]].append(q)
    view = _Story(meta,{**story,"memories":memories})
    for at, questions in groups.items():
        end = view.source[at]["timestamp"]
        payload = {"source_dialogue":view.transcript(end),"available_memories":view.snapshot(end),
                   "as_of":end,"failed":[[q,initial["question"][q["key"]]] for q in questions]}
        if legacy:
            item = obj(revise={"type":"boolean"},query=STR,recent=array(STR,maxItems=3),
                       sets=array(array(STR,minItems=1,maxItems=3),maxItems=5),
                       gates=array(array(STR,minItems=2,maxItems=2),maxItems=3),
                       stop={"enum":["none","no_useful_memory","current_context_sufficient"]},reason=STR)
            fields = {q["key"]:item for q in questions}
        else:
            fields = {}
            visible = [m["key"] for m in payload["available_memories"]]
            memory_id = {"enum":visible} if visible else STR
            payload["failed"] = [[q["key"],q["type"],q["query"],q["sets"],initial["question"][q["key"]]["reason"][:200]] for q in questions]
            payload["available_memories"] = [[m["key"],m["text"],m["status"],m["relation"],m["source"]] for m in payload["available_memories"]]
            for q in questions:
                kind = q["type"]
                neg = kind in {"no_useful_memory","current_context_sufficient"}
                size = 2 if kind in {"multi","bridge"} else 1
                sets = array(array(memory_id,minItems=size,maxItems=3),maxItems=0 if neg else 6)
                gates = array(array(memory_id,minItems=2,maxItems=2),maxItems=2 if kind=="bridge" else 0)
                fields[q["key"]] = obj(a_query=STR,b_recent_turn_count={"enum":[0,1,2,3]},
                                       c_sets=sets,d_gates=gates,e_reason=STR)
        result = provider.call("annotation",meta["user_id"]+"/revision/"+at,
                               prompt("repair" if legacy else "repair_production")+"\n"+compact(payload),
                               schema=obj(**fields),max_tokens=430*len(questions)+120)
        for old in questions:
            k = old["key"]
            proposal = result[k]
            if not legacy:
                if not proposal["a_query"].strip():
                    history.append(dict(kind="question",key=k,attempt=1,previous=old,outcome="no_candidate",
                                        reason=initial["question"][k]["reason"],precheck_error=proposal["e_reason"]))
                    continue
                count = proposal["b_recent_turn_count"]
                session,turn = map(int,at.split("."))
                proposal = dict(query=proposal["a_query"].strip(),recent=[f"{session}.{i}" for i in range(max(1,turn-count+1),turn+1)],
                                sets=proposal["c_sets"],gates=proposal["d_gates"],reason=proposal["e_reason"])
            requires = defaultdict(list)
            for later, first in proposal["gates"]:
                requires[later].append(first)
            q = {**old, **{p:proposal[p] for p in ("query","sets","recent","reason")},
                 "stop":old["stop"],"requires":dict(requires)}
            if legacy:
                q["stop"] = None if proposal["stop"]=="none" else proposal["stop"]
            error = structural(meta,memories,story["sessions"],q) if proposal.get("revise",True) else q["reason"]
            if proposal.get("revise",True) and not error:
                revisions[k] = q
            history.append(dict(kind="question",key=k,attempt=1,previous=old,proposal=q,
                                reason=initial["question"][k]["reason"],precheck_error=error))
    record = dict(story_sha256=source_digest(story),audit_sha256=source_digest(initial),proposals=revisions,history=history)
    if not legacy:
        record.update(format_version=2,format_recoveries=sorted(format_recoveries))
    save(folder/"revisions.json",record)


def reaudit(provider, meta, story, folder, config):
    record = read(folder/"initial_audit.json")
    revision = read(folder/"revisions.json")
    require_source(record, story)
    require_source(revision, story)
    if revision["audit_sha256"] != source_digest(record):
        raise ValueError("수정안 작성 후 1차 판정이 바뀌었습니다. repair 단계를 다시 실행하세요.")
    rejected = {r["key"] for r in record["quarantined"] if r["kind"]=="memory"}
    memories = [m for m in story["memories"] if m["key"] not in rejected]
    proposals = revision["proposals"]
    decisions = review_questions(provider, meta,{**story,"memories":memories,"questions":list(proposals.values())})
    record["history"].extend(revision["history"])
    for key, decision in decisions.items():
        record["history"].append(dict(kind="question",key=key,step="recheck",previous=record["question"][key],
                                      result=decision))
    record["question"].update(decisions)
    record["quarantined"] = [r for r in record["quarantined"] if r["kind"]!="question"]
    questions = [proposals.get(q["key"],q) for q in story["questions"]]
    for q in questions:
        k = q["key"]
        if record["question"][k]["status"]!="pass":
            record["quarantined"].append(dict(kind="question",key=k,record=q,reason=record["question"][k]["reason"]))
    _export(folder, story, memories, questions, record)
