"""Replay every real v2 source and blind review offline, then freeze a loader-compatible release."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import itertools
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

if __package__:
    from .compiler import TABLES, compile_user
    from .loader import iter_examples, iter_inputs
    from .release import _table, dump, read, rows, sha
    from .review import _Story
    from .v2_review import BLIND, CONFIG, HERE, ROOT, SOURCE, digest, judge_user, simple
    from .v2_consensus import agreement
    from .v2_context_families import checked_assignment, checked_destinations
    from .v2_syntax_recovery import closed_response
    from .validate import validate_directory, validate_tables
else:
    from compiler import TABLES, compile_user
    from loader import iter_examples, iter_inputs
    from release import _table, dump, read, rows, sha
    from review import _Story
    from v2_review import BLIND, CONFIG, HERE, ROOT, SOURCE, digest, judge_user, simple
    from v2_consensus import agreement
    from v2_context_families import checked_assignment, checked_destinations
    from v2_syntax_recovery import closed_response
    from validate import validate_directory, validate_tables

SPLITS = ("train", "validation", "test")
AUTHOR_CONFIG = HERE / "v2_sources" / "config.json"


class RecordedResponses:
    """Read only content-addressed, successful local runs. A missing response raises immediately."""
    def __init__(self, root, cfg):
        self.root,self.provider_cfg=root,cfg["provider"]
        self.models = cfg["provider"]["models"]
        self.pins = cfg["provider"]["model_digests"]
        self.records = {}
        self.used = {}
        for f in (root / "cache" / "responses").glob("*.json"):
            if ".failed-" in f.name:
                continue
            record = read(f)
            fingerprint = (record["key"], digest(record["request"]["prompt"]), digest(record["request"]["format"]))
            self.records[fingerprint] = f

    def call(self, stage, key, prompt, *, schema, max_tokens):
        fixed=closed_response(self.root,stage,key,prompt,schema,max_tokens,self.provider_cfg)
        if fixed is not None:
            result,files=fixed
            self.used.update(files)
            return result
        f = self.records.get((key, digest(prompt), digest(schema)))
        if f is None and key.startswith(("v2u001/v2/reconstruct/", "v2u002/v2/reconstruct/")):
            # Pilot floating-point tie ordering varied with Python's set hash salt.
            # Replay the actual recorded shortlist; all other model-visible fields must match.
            def unrank(text):
                instruction, data = text.rsplit("\n",1)
                payload=json.loads(data)
                for task in payload["questions"].values():
                    task.pop("lexical_neighbors")
                return instruction,payload
            permissible=[p for (job,_,form),p in self.records.items() if job==key and form==digest(schema)
                         and unrank(read(p)["request"]["prompt"])==unrank(prompt)]
            if len(permissible)==1:
                f=permissible[0]
        if f is None:
            raise ValueError(f"{key}: no recorded review for this content")
        r = read(f)
        if (r["stage"] != stage or r["model"] != self.models[stage] or r["model_digest"] != self.pins[r["model"]]
                or not r["done"] or r["done_reason"] != "stop" or r["request"]["options"]["num_predict"] != max_tokens):
            raise ValueError(f"{key}: model, budget or completion does not match review")
        self.used[f.name] = sha(f)
        return json.loads(r["response"])


def normalized_case(question, first, second):
    w = question["witness"]
    # Keep the disambiguating situation and what happened, masking its resolved name/value.
    def mask(text):
        for value, slot in sorted([(w["entity"], " CONNECTOR "), (w["answer"], " RESULT ")],
                                  key=lambda pair: -len(pair[0])):
            text = text.replace(value, slot)
        return re.sub(r"\d+", "0", simple(text))
    return digest([mask(question["query"]), mask(first), mask(second)])


def contrasts(tables):
    answers = {a["state_id"]: a for a in tables["answers"]}
    grouped = defaultdict(list)
    initial = {q["query_id"]:digest([q["query"],q["recent_message_ids"],q["as_of"],q["available_memory_ids"]])
               for q in tables["queries"]}
    for state in tables["states"]:
        grouped[state["query_id"]].append(state)
    output = []
    for qid, states in grouped.items():
        found = set()
        for a, b in itertools.combinations(states, 2):
            aa, ab = answers[a["state_id"]], answers[b["state_id"]]
            if (aa["action"], set(aa["acceptable_next_memory_ids"])) == (ab["action"], set(ab["acceptable_next_memory_ids"])):
                continue
            x, y = a["selected_memory_ids"], b["selected_memory_ids"]
            kind = "equal_depth" if len(x) == len(y) else "progress"
            if kind in found:
                continue
            found.add(kind)
            output.append({"query_id": qid, "initial_input_sha256": initial[qid], "kind": kind, "states": [
                {"state_id": s["state_id"], "selected_memory_ids": s["selected_memory_ids"], "action": out["action"],
                 "acceptable_next_memory_ids": out["acceptable_next_memory_ids"], "stop_reason": out["stop_reason"]}
                for s, out in ((a, aa), (b, ab))]})
    return output


def ledger(root):
    with sqlite3.connect(root / "runs" / "provider.sqlite3") as db:
        groups = db.execute("""SELECT model,status,COUNT(*),SUM(input_tokens),SUM(output_tokens),
                            SUM(output_tokens IS NULL) FROM requests GROUP BY model,status""").fetchall()
        hits = db.execute("SELECT COALESCE(SUM(hits),0) FROM cache_hits").fetchone()[0]
    return {"calls": [dict(zip(("model","status","requests","input_tokens","output_tokens","unmetered"), vals))
                      for vals in groups], "cache_hits": hits}


def protocol_inputs(root):
    protocol=read(root/"review_protocol.json")
    for name,expected in protocol["sha256"].items():
        p=(HERE/"prompts"/name) if name.endswith(".txt") else HERE/name
        if sha(p)!=expected:
            raise ValueError(f"production review protocol differs from its train-only calibration: {name}")
    protected=("review_protocol.json","proposal_structural.json","semantic_overlap.json","overlap_review.json",
               "counterexample_review.json","codex_blind/reader.py","codex_blind/replay.json",
               "context_activity_assignment.json","destination_assignment.json","session_overlap.json",
               "bridge_position_audit.json","validation_commands.ko.md")
    evidence={name:sha(root/name) for name in protected}
    calibration=("initial/v2u001.json","initial/v2u002.json","initial/v2_review.py","initial/v2_review_config.json",
                 "initial/v2_blind_retrieval.txt","initial/v2_source_review.txt","focused/v2u001.json","focused/v2u002.json")
    evidence.update({f"calibration/{name}":sha(root/"calibration"/name) for name in calibration})
    return evidence


def compile_reviewed(root, manifest, cfg):
    replay = RecordedResponses(root, cfg)
    tables = {t: [] for t in TABLES}
    issues, bridge, reviews, inputs = [], [], [], {}
    episodes, masked, shared = {}, {}, {}
    source_root = AUTHOR_CONFIG.parent
    for name, expected in manifest["source_sha256"].items():
        if Path(name).name != name or sha(source_root/name) != expected:
            raise ValueError(f"authored split source changed: {name}")
    category = {kind: Counter() for kind in ("memory", "question")}
    activity_owner=checked_assignment(root)["assignment"]["activities"]
    destinations=checked_destinations(root)["assignment"]["groups"]
    proposed = Counter()
    # Origin duplicates within a split retain the first registered independent user/case.
    full_check=read(root/"proposal_structural.json")
    dup_ids=set()
    for match in full_check["duplicate_matches"]:
        if match["accepted"]:
            continue
        if match["unit"]!="grounded_query" or not match["same_split"]:
            raise ValueError(f"unresolved shared source origin: {match}")
        dup_ids.add(match["right"])
    for meta in manifest["users"]:
        uid = meta["user_id"]
        folder = root / "users" / uid
        raw, audit = read(folder / "story.json"), read(folder / "semantic_review.json")
        # Rejected questions can still expose their origin through the surviving dialogue.
        # Check every submitted episode before applying semantic decisions to its labels.
        raw_bank = _Story(meta, raw).cards
        proposed_bridges = [q for q in raw["questions"] if q["type"] == "bridge"]
        details = {q["witness"]["second"]:q["witness"] for q in proposed_bridges}
        claimed = [q["witness"]["episode_id"] for q in proposed_bridges]
        if len(set(claimed)) != len(claimed) or set(claimed) != set(meta["episode_origins"]):
            raise ValueError(f"{uid}: independent episodes differ from their preassigned origin")
        for origin in meta["shared_daybook_origins"]:
            prefix, topic = origin.split("/", 1)
            if prefix != meta["split"] or shared.setdefault(simple(topic),prefix) != prefix:
                raise ValueError(f"{uid}: secondary dialogue origin crosses splits: {origin}")
        for q in raw["questions"]:
            if q["type"] == "bridge":
                w = q["witness"]
                if (set(w["competing_seconds"]) != set(details)-{w["second"]} or
                    set(q["requires"].get(w["second"],[])) != {w["first"]}):
                    raise ValueError(f"{uid}/{q['key']}: competing-result lineage or gate mismatch")
                for k in w["competing_seconds"]:
                    other = details[k]
                    if (other["entity"] == w["entity"] or other["answer"] == w["answer"] or
                            simple(other["entity"]) not in simple(raw_bank[k]["text"]) or
                            simple(other["answer"]) not in simple(raw_bank[k]["text"])):
                        raise ValueError(f"{uid}/{q['key']}: rival has no distinct source-backed answer")
                signature = normalized_case(q, raw_bank[w["first"]]["text"], raw_bank[w["second"]]["text"])
                ep = w["episode_id"]
                prev = episodes.get(ep) or masked.get(signature)
                if prev is not None:
                    raise ValueError(f"repeated submitted bridge origin: {uid}/{q['key']} and {prev}")
                episodes[ep] = masked[signature] = (uid, q["key"])
        if judge_user(replay, meta, raw, cfg) != audit:
            raise ValueError(f"{uid}: stored review differs from offline replay")
        inputs[uid] = {"story_sha256": sha(folder/"story.json"), "semantic_review_sha256": sha(folder/"semantic_review.json")}
        panel, panel_hashes = agreement(root,meta,raw,audit)
        inputs[uid]["peer"] = panel_hashes
        all_queries=compile_user(meta,raw)["queries"]
        for q,compiled_q in zip(raw["questions"],all_queries):
            filters=[]
            if compiled_q["query_id"] in dup_ids:
                filters.append(("원안근접중복","같은 분할에서 질문과 출처가 이름·값 치환 수준으로 겹치는 이미 등록된 사례가 있음"))
            if q["type"]=="current_context_sufficient" and activity_owner[q["answer_text"]]!=meta["split"]:
                filters.append(("최근활동분할","같은 저녁 활동이 다른 분할의 정답으로 귀속됨"))
            if q["key"]=="newsite":
                duplicate=destinations.get(digest([q["query"],q["answer_text"]]))
                if duplicate and duplicate["owner"]!=meta["split"]:
                    filters.append(("동일목적지분할","같은 질문과 변경 후 목적지 조합이 다른 분할에 귀속됨"))
            if filters:
                k=q["key"]
                panel[k]={**panel[k],"status":"excluded_structural","category":filters[0][0],
                          "reason":filters[0][1],"structural_filters":[dict(category=c,reason=r) for c,r in filters]}
        audit={**audit,"question":panel}
        proposed.update(users=1, memories=len(raw["memories"]), queries=len(raw["questions"]),
                        bridges=sum(q["type"] == "bridge" for q in raw["questions"]))
        kept = {}
        for kind, name in (("memory", "memories"), ("question", "questions")):
            kept[name] = []
            for row in raw[name]:
                k = row["key"]
                result = audit[kind][k]
                category[kind][result["status"]] += 1
                reviews.append({"user_id": uid, "kind": kind, "key": k, **result})
                if result["status"] == "pass":
                    kept[name].append(row)
                else:
                    issues.append({"user_id": uid, "kind": kind, "key": k, "record": row,
                                   "status": result["status"], "reason": result["reason"],
                                   "category": result.get("category", "출처")})
        compiled = compile_user(meta, {**raw, **kept})
        for t in TABLES:
            tables[t].extend(compiled[t])
        mem = {a["key"]: m for a, m in zip(kept["memories"], compiled["memories"])}
        for q, actual in zip(kept["questions"], compiled["queries"]):
            if q["type"] != "bridge":
                continue
            w = q["witness"]
            first, second = mem[w["first"]], mem[w["second"]]
            signature = normalized_case(q, first["text"], second["text"])
            ep = w["episode_id"]
            bridge.append({"query_id": actual["query_id"], "user_id": uid, "split": meta["split"],
                           "episode_id": ep, "normalized_episode_sha256": signature, "query": q["query"],
                           "cue": w["clue"], "connector": w["entity"], "answer": w["answer"], "reason": w["why"],
                           "first_memory_id": first["memory_id"], "second_memory_id": second["memory_id"],
                           "first_text": first["text"], "second_text": second["text"],
                           "first_available_at":first["available_at"],"second_available_at":second["available_at"],
                           "distinct_source_sessions":w["first_source"].split(".")[0]!=w["second_source"].split(".")[0],
                           "source_message_ids": first["source_message_ids"] + second["source_message_ids"],
                           "competing_memory_ids": [mem[k]["memory_id"] for k in w["competing_seconds"] if k in mem],
                           "independent_solution": audit["question"][q["key"]]["solution"]})
    return tables, issues, bridge, reviews, inputs, replay.used, category, proposed


def split_data(data, people, split):
    users = {p["user_id"] for p in people if p["split"] == split}
    queries = {q["query_id"] for q in data["queries"] if q["user_id"] in users}
    states = {s["state_id"] for s in data["states"] if s["query_id"] in queries}
    return {t: [r for r in data[t] if (r["user_id"] in users if "user_id" in r
                else r["query_id"] in queries if "query_id" in r else r["state_id"] in states)] for t in TABLES}


def summarize(data, bridge, pairs):
    qids = {q["query_id"] for q in data["queries"]}
    return {**{t: len(rows) for t, rows in data.items()},
            "independent_bridges": sum(row["query_id"] in qids for row in bridge),
            "separate_session_bridges":sum(row["query_id"] in qids and row["distinct_source_sessions"] for row in bridge),
            "reverse_time_bridges":sum(row["query_id"] in qids and row["first_available_at"]>row["second_available_at"] for row in bridge),
            "question_types": dict(Counter(a["type"] for a in data["annotations"])),
            "actions": dict(Counter(a["action"] for a in data["answers"])),
            "stop_reasons": dict(Counter(a["stop_reason"] for a in data["answers"] if a["action"] == "STOP")),
            "contrast_queries": len({row["query_id"] for row in pairs if row["query_id"] in qids}),
            "equal_depth_contrast_queries": sum(row["query_id"] in qids and row["kind"] == "equal_depth" for row in pairs)}


def supervised_families(root, manifest, decisions):
    status={(d["user_id"],d["key"]):d["status"] for d in decisions if d["kind"]=="question"}
    seen=defaultdict(set)
    kept=defaultdict(Counter)
    for p in manifest["users"]:
        uid,split=p["user_id"],p["split"]
        for q in read(root/"users"/uid/"story.json")["questions"]:
            k=q["key"]
            if k not in {"recent","newsite"} or status[uid,k]!="pass":
                continue
            signature=q["answer_text"] if k=="recent" else digest([q["query"],q["answer_text"]])
            seen[k,signature].add(split)
            kept[k][split]+=1
    if any(len(splits)>1 for splits in seen.values()):
        raise ValueError("supervised context activity or repeated revised destination crosses held-out splits")
    return {k:dict(c) for k,c in kept.items()}


def report(stats, frozen, manifests, example, issue):
    total = stats["total"]
    lines = ["# Fintris v2 데이터 검증", "", f"새 가상 사용자 {total['personas']}명의 이력에서 "
             f"기억 {total['memories']:,}개, 문항 {total['queries']:,}개, 탐색 상태 {total['states']:,}개를 공개했다. "
             f"서로 다른 두 출처 사이의 단서를 검증한 독립 순차 문항은 {total['independent_bridges']}개다.",
             "", "## 설정 목표와 실측", ""]
    observed = dict(users=total["personas"], memories=total["memories"], queries=total["queries"],
                    independent_bridges=total["independent_bridges"], states=total["states"],
                    validation_bridges=stats["splits"]["validation"]["independent_bridges"],
                    test_bridges=stats["splits"]["test"]["independent_bridges"])
    lines += _table(["단위","목표","확보"], [[k,v,observed[k]] for k,v in stats["targets"].items()])
    p = stats["proposed"]
    lines += ["", f"검수 전 원안은 기억 {p['memories']:,}개, 문항 {p['queries']:,}개, "
              f"그중 순차 근거를 제안한 문항은 {p['bridges']}개였다. "
              f"공개본에서 질문 문구가 같고 다른 사용자의 실제 충분 근거 본문이 다른 질문 표현은 "
              f"{stats['shared_personalized_queries']}개다."]
    lines += ["", "## 분할과 탐색 상태", ""]
    cols = ("personas","sessions","messages","memories","queries","independent_bridges","states","equal_depth_contrast_queries")
    lines += _table(["분할","사용자","세션","발화","기억","문항","독립 순차","상태","같은 길이의 이력 대조 문항"],
                    [[s,*[stats["splits"][s][k] for k in cols]] for s in SPLITS])
    lines += ["",f"순차 문항 {total['independent_bridges']}개 중 두 근거가 서로 다른 세션에 있는 사례는 "
              f"{total['separate_session_bridges']}개다. 질문에서 먼저 읽어야 하는 식별 기억이 후속 기억보다 "
              f"늦게 공개된 사례도 {total['reverse_time_bridges']}개다."]
    for name,title in (("question_types","문항 유형"),("actions","행동"),("stop_reasons","종료 사유")):
        lines += [""] + _table([title,*SPLITS,"합계"],[[k,*[stats["splits"][s][name].get(k,0) for s in SPLITS],v]
                                                        for k,v in sorted(total[name].items())])
    lines += ["","## 독립 의미 검수", "",
              "사용자별 새 합성 원문과 기억을 원문 검수 프롬프트로 비교했다. 변경 관계는 해당 원문과 변경 대상에 대조했다. "
              "원문 검수를 통과한 기억을 시점별로 잘라, 별도 호출에 현재 질문·최근 대화·후보 본문과 공개 시각만 제시했다. "
              "작성자가 붙인 정답과 순서, 질문 유형 및 계보를 숨기고 기억·문항 ID와 제시 순서를 바꿨다. "
              "Qwen3.5 9B의 풀이와 제안이 일치하는지 최소 충분 집합·순서·원문 인용별로 검사했다. "
              "각 bridge에는 첫 카드의 식별 상황, 두 카드가 공유하는 대상, 후속 답과 경쟁 카드를 대조했다. "
              "순서가 필요 없는 다중 근거와 같은 문항의 여러 상태는 독립 bridge 수에서 제외했다.", ""]
    lines += _table(["최종 단위","원안","통과","실패","미확정","중복·활동 귀속 격리"],
                    [[k,sum(c.values()),c.get("pass",0),c.get("fail",0),c.get("uncertain",0),c.get("excluded_structural",0)]
                     for k,c in stats["semantic_decisions"].items()])
    agreement_stats=stats["agreement"]
    raw_pass = stats["original_peer_decisions"].get("pass",0)
    both = agreement_stats.get("both",0)
    lines += ["","독립 Codex 판독은 각 질문의 질의 시점 후보·최근 문맥만 제공하고 정답·유형·계보를 가렸다. "
              "파일럿과 분할별 고정 표본 8명의 원문은 독립 검수자가 직접 읽었다. 나머지 100명은 같은 입력에서 "
              "구문 검색으로 연결 대상과 원문 구절을 찾아 질문별 제시 근거를 판독했다. "
              "이 절차는 반복되는 한국어 문형과 명시적인 이름·값에 유리하다. "
              f"격리 전 전체 후보로는 {raw_pass:,}/{p['queries']:,}문항에서 원 제안과 독립 풀이가 일치했다. "
              "최종 통과에는 독립 Codex 풀이의 원문·대상·최종 답·모든 최소 집합·순서가 일치해야 한다. "
              f"원문 검수로 후보나 상태가 달라진 {stats['different_review_banks']:,}문항을 포함해 "
              "모든 독립 풀이를 공개 시점의 통과 후보와 실제 원문에 다시 대조했다. "
              "아래 수치는 구조 중복 제거 이전의 독립 판정 조합이다.", ""]
    lines += _table(["9B 및 Codex 가린 풀이", "문항 수"],
              [[label,agreement_stats.get(k,0)] for k,label in (("both","양쪽 모두 일치"),("peer","Codex만 일치"),
                                                                ("ollama","9B만 일치"),("neither","양쪽 모두 미확정·불일치"))])
    lines += ["",f"전체 {p['queries']:,}문항 중 양쪽 증명 모두 일치한 비율은 {both:,}/{p['queries']:,} "
              f"({100*both/p['queries']:.1f}%)다. 원안 검증에서 근접 중복으로 마지막에 제외한 사례는 "
              f"{stats['question_exclusions'].get('원안근접중복',0)}개다. "
              "독립 Codex 검수에는 Ollama 호출이 없으며 해당 세션의 토큰 수는 계측되지 않았다."]
    lines += ["","9B 가린 풀이에서 원문 구절을 복원할 수 없는 경우와 노드를 골라도 "
              "새 대상·후속 답·필요한 근거가 맞지 않는 경우를 개별 기록에 구분했다. "
              "공백·따옴표 표시만 다른 인용은 실제 원문 범위로 돌려 표준화했다. "
              "정답과의 대조 전에 가린 답 구절이 원문에서 유일할 때에는 카드 식별자도 복원했다.", ""]
    lines += _table(["9B 독립 풀이 판정","문항"],sorted(stats["ollama_question_decisions"].items()))
    lines += [""] + _table(["9B 독립 풀이 세부 사유","문항"],sorted(stats["ollama_question_categories"].items()))
    lines += ["","첫 실패 단계가 인용 오류로 기록되어도 실제 선택이나 후속 답까지 맞았다는 뜻은 아니다. "
              "원시 응답이 지목한 행동·카드·연결명·답을 다시 비교한 결과는 다음과 같다.",""]
    diagnostics=dict.fromkeys(("행동·카드·답 일치 후 엄격 인용 실패","카드 일치·연결 대상 또는 순서 다름",
                               "카드 일치·최종 내용 미확정"),0)
    diagnostics.update(stats["ollama_raw_reason"])
    lines += _table(["9B가 제출한 답의 근거 대조","문항"],sorted(diagnostics.items()))
    lines += ["","훈련 사용자 두 명의 첫 보정에서 기존 인용 형식으로 28개 중 5개가 통과했다. "
              "형식과 연결 단서를 분리한 뒤 같은 두 사용자의 순차 10개 중 2개, 문항 28개 중 7개가 "
              "9B 단독 검사를 통과했다. 이때 고정한 9B 검수 프롬프트·설정·코드 해시와 UTC 시각은 "
              "`review_protocol.json`에 있으며 보정 전 응답도 실행 폴더에 보관했다."]
    lines += ["","전체 가용 후보에서 최근 대화가 대신 답하는 경우, 제안 밖 기억에 같은 대상·답이나 상황·대상이 "
              "함께 있는 경우, 동일 일기 제목·주제와 변경 장소 등 다른 충분 근거를 검색했다. "
              f"공개 전 대체 근거 후보를 발견한 문항은 {stats['alternative_challenges']}개다. "
              "9B가 최근 문맥이나 제안 밖 카드를 선택한 실제 불일치 등 훈련 사례 16개는 원문과 직접 대조했다. "
              "우쿨렐레 합주 약속에서는 9B가 기억에만 있는 정류장 위치를 최근 문맥으로 인용했다. "
              "별도 요청에서 카드 공개 시각을 사용자의 귀가 시각으로 답했다. "
              "각 대안의 출처·판독 사유는 `counterexample_review.json`에 있다. "
              "이 검색은 문자 표현과 관계 참조를 이용해 단서를 찾으므로 뜻만 같은 모든 표현을 다 포착하지는 못한다."]
    lines += ["",f"검수 모델은 `{manifests['model']}`, SHA-256 `{manifests['model_digest']}`다. "
              "Ollama가 반환한 계측치를 사용했다.", ""]
    lines += _table(["호출 상태","호출","입력 토큰","출력 토큰","출력 미계측"],
                    [[r[k] if r[k] is not None else "미계측" for k in
                      ("status","requests","input_tokens","output_tokens","unmetered")] for r in stats["usage"]["calls"]])
    lines += ["", f"응답 캐시 재사용은 {stats['usage']['cache_hits']}회다. "
              "`review_decisions.jsonl`에 실제 독립 풀이, `quarantine.jsonl`에 제외된 원안과 사유를 보존했다."]
    lines += ["",f"출력 토큰 상한에서 여섯 항목의 필드가 모두 완결된 뒤 바깥쪽 JSON 중괄호 하나만 "
              f"빠진 응답 등에서 구문 복원을 {stats['syntax_recoveries']}회 사용했다. "
              "최외곽 닫는 중괄호 한 글자를 붙여 실제 스키마 전체를 통과하는 경우에 한했고, "
              "원 응답·지문·처리 내역을 실행 폴더의 `format_recovery/`에 남겼다."]
    lines += ["","출처 검수도 보수적으로 작동했다. 훈련 사용자 v2u036의 m12는 "
              "‘다른 얘기도 하나 있어.’ 뒤의 독립된 주방 행주 메모를 원문 그대로 담았지만, "
              "9B는 화제 전환 표현을 생략했다는 이유로 실패 처리했다. "
              "출처 판단 실패를 모두 사실 오류로 해석할 수 없다. 이 기억은 공개 후보에서 제외했다. "
              "각 원문 요청은 모든 기억의 판정을 받되 자세한 사유는 최대 6개, 각 65자로 제한했다. "
              "그보다 많은 기억이 보류된 경우 개별 상세 설명이 없을 수 있다."]
    if stats["question_exclusions"]:
        lines += [""] + _table(["질문 격리 사유","수"],sorted(stats["question_exclusions"].items()))
    if example:
        lines += ["","## 실제 순차 문항", "",f"현재 질문「{example['query']}」", "",
                  f"1. `{example['first_memory_id']}`에서「{example['first_text']}」를 읽어 "
                  f"「{example['cue']}」가 가리키는 대상을「{example['connector']}」로 좁힌다.",
                  f"2. `{example['second_memory_id']}`에서「{example['second_text']}」를 읽어 답「{example['answer']}」를 얻는다.",
                  "3. 이 충분 집합을 읽은 뒤에는 `sufficient_evidence`로 종료한다.", "",
                  f"같은 종류의 경쟁 후보 {len(example['competing_memory_ids'])}개가 있었다. "
                  "각 출처와 근거는 `bridge_evidence.jsonl`에 있다."]
    if issue:
        lines += ["","## 격리 예시","",f"원안「{issue['record'].get('query',issue['record'].get('text',''))}」", "",
                  f"{issue['status']} · {issue['reason']}"]
    overlap = stats["overlap"]
    lines += ["", "## 분할 간 원본 중복 점검", "",
              f"이름·장소 명칭을 가린 두 근거 발화를 묶어 서로 다른 분할의 사건 {overlap['episode_pairs']:,}쌍과 "
              f"사용자별 상황·결과 {overlap['user_pairs']:,}쌍을 기존 고정 임베딩 모델로 비교했다. "
              "상위 후보의 코사인·문자 4그램 유사도와 원문은 `semantic_overlap.json`에 있다. "
              "가까운 사건의 구체적 비교는 `overlap_review.json`에 기록했다."]
    lines += ["",f"별도 세션 비교는 분할 간 {overlap['sessions_comparison']:,}쌍, 전체 사용자 이력 비교는 "
              f"{overlap['histories_comparison']:,}쌍을 검사했다. 주변 기억에는 ‘나중에 다시 읽으려고 페이지 "
              "모서리에 작은 별을 그렸어.’처럼 여러 사용자에게 반복되는 표현이 있다. "
              "모델이 한국어 표현을 반복해서 보는 효과는 보존된 제한이다. "
              "[세션과 사용자 이력 비교](../../runs/fintris-recall-ko-v2/session_overlap.json)"]
    lines += ["","즉시 종료 원안은 저녁 활동 8개를 여러 사용자에게 재사용했다. 원안에서 문구와 답 활동까지 "
              "같은 조합 24개 중 19개가 분할을 넘었다. 학습 전에 활동 4개를 훈련, 2개를 검증, 2개를 시험에 "
              "귀속했다. 후보 배정 중 검증·시험의 더 작은 문항 수, 전체 유지 수 순서로 최대화하고 "
              "동점은 고정 SHA-256로 풀었다. 출처 검수 전 유지 가능 수는 훈련 45·검증 7·시험 6개다. "
              "또한 질문과 변경 후 목적지가 모두 같은 11개 조합은 가장 자주 나온 분할에만 귀속하고 "
              "동점은 고정 SHA-256로 풀었다. 두 귀속에서 사용자·기억 원문은 유지하고 감독 문항을 격리했다. "
              "다른 분할 사용자의 후보나 발화에는 귀속 활동이 주변 내용으로 등장할 수 있다. "
              "부재 문항은 사용자별 경험·시점·후보가 다르나 요구하는 누락 정보의 문형 여덟 개를 반복한다. "
              "동결한 배정과 원안 빈도는 `context_activity_assignment.json`, `destination_assignment.json`에 있다."]
    lines += ["", "## 동결과 재검증", "",
              f"시험 분할은 `{frozen['utc']}`에 동결했다. 시험 테이블 내용 해시는 `{frozen['test_sha256']}`다. "
              "사용자와 생성 계보의 분할, 후보 접근 가능 시각, 정정 상태, 모든 READ/STOP 경로와 근거 참조를 "
              "기존 v1 자동 검증기로 검사했다. 구조 위반은 0건이다. "
              "원문과 분할 명세, 검수 응답·프롬프트·실행 코드 지문은 `provenance.json`에 있다. "
              "`history_contrasts.jsonl`은 동일한 질문·최근 문맥·후보에서 선택 이력만 바뀌는 쌍을 담는다. "
              "[검수·동결 실행 기록](../../runs/fintris-recall-ko-v2/validation_commands.ko.md)",
              "", "`mindmap_fintris`에서 재검증한다.", "", "```shell",
              "python -B validate.py data/fintris-recall-ko-v2", "python -B v2_release.py --verify", "```", "",
              "## 해석 범위", "", "작성한 합성 시나리오, 단일 로컬 언어모델의 원문 검수·가린 풀이, "
              "별도 Codex 판독의 합성어·구문 매칭에 근거한다. "
              "독립 순차 수는 고유한 사건·질문 단위다. 같은 사용자 안의 여러 사건은 동일한 소재와 발화 형식을 "
              "공유한다. 새 대상과 결과를 담아도 같은 출발 문형을 반복하므로 자연 발생한 대화로의 일반화에는 "
              "별도 실험이 필요하다. 엄격한 정확 인용 또는 연결 명칭 검사에서 타당한 표현도 보류될 수 있다. "
              "유사도와 이름·결과값을 가린 사건 지문으로도 모든 패러프레이즈를 식별할 수는 없다. "
              "각 분할 수와 유형은 위 표의 실제 통과분이다. v1과 새로운 실사용자의 성능은 여기서 측정하지 않았다."]
    return "\n".join(lines)+"\n"


def freeze(root=ROOT, destination=None, verify_only=False):
    cfg = read(CONFIG)
    dst = Path(destination or HERE / "data" / cfg["version"])
    if dst.exists():
        check = validate_directory(dst)
        if not check["passed"]:
            raise ValueError(f"existing release is corrupt: {check['errors'][:2]}")
        if verify_only:
            manifest = read(root / "split_manifest.json")
            tables, issues, bridge, decisions, inputs, caches, _, _ = compile_reviewed(root, manifest, cfg)
            prov = read(dst / "provenance.json")
            if (prov["users"] != inputs or prov["responses"] != caches or read(dst/"split_manifest.json") != manifest
                    or prov["run_evidence"]!=protocol_inputs(root)
                    or any(sha(HERE/name)!=value for name,value in prov["pipeline"].items())):
                raise ValueError("original sources, responses or split manifest changed")
            frozen = read(dst/"freeze.json")
            if digest(split_data(tables, manifest["users"], "test")) != frozen["test_sha256"]:
                raise ValueError("held-out table hash differs after source replay")
            for table, expected in {**tables,"quarantine":issues,"bridge_evidence":bridge,"review_decisions":decisions,
                                    "history_contrasts":contrasts(tables)}.items():
                with (dst/f"{table}.jsonl").open(encoding="utf8") as f:
                    if expected != [json.loads(line) for line in f]:
                        raise ValueError(f"{table}: replayed rows differ from the frozen artifact")
        return dst
    if verify_only:
        raise FileNotFoundError(dst)
    manifest = read(root / "split_manifest.json")
    if manifest["version"] != cfg["version"]:
        raise ValueError("incorrect source manifest version")
    tables, issues, bridge, decisions, inputs, caches, counts, proposed = compile_reviewed(root, manifest, cfg)
    check = validate_tables(tables, manifest)
    if not check["passed"]:
        dump(root / "pre_freeze_errors.json", check)
        raise ValueError(f"structural validation failed: {check['errors'][:3]}")
    split_tables = {s: split_data(tables, manifest["users"], s) for s in SPLITS}
    pairs = contrasts(tables)
    frozen = {"version": cfg["version"], "utc": datetime.now(timezone.utc).isoformat(),
              "test_sha256": digest(split_tables["test"]), "test_table_sha256":
              {t:digest(r) for t,r in split_tables["test"].items()}, "manifest_sha256": sha(root/"split_manifest.json")}
    stats = {"total": summarize(tables, bridge, pairs), "splits": {s:summarize(d,bridge,pairs) for s,d in split_tables.items()},
             "usage": ledger(root), "semantic_decisions": counts, "proposed": proposed,
             "syntax_recoveries":sum(k.startswith("format_recovery/") for k in caches),
             "supervised_family_counts":supervised_families(root,manifest,decisions),
             "targets": read(AUTHOR_CONFIG)["targets"],
             "question_exclusions": Counter(i["category"] for i in issues if i["kind"] == "question"),
             "agreement":Counter(d["evidence_origin"] for d in decisions if d["kind"]=="question"),
             "different_review_banks":sum(not d["same_review_bank"] for d in decisions if d["kind"]=="question"),
             "alternative_challenges":sum(bool(d["alternative_witnesses"]) for d in decisions if d["kind"]=="question"),
             "ollama_raw_reason":Counter(d["ollama_stated_reason"] for d in decisions if d["kind"]=="question"),
             "original_peer_decisions":Counter(d["original_bank_peer_score"]["status"] for d in decisions if d["kind"]=="question"),
             "ollama_question_decisions":Counter(d["ollama"]["status"] for d in decisions if d["kind"]=="question"),
             "ollama_question_categories":Counter(d["ollama"]["category"] for d in decisions if d["kind"]=="question")}
    model = cfg["provider"]["models"]["review"]
    overlap = read(root/"semantic_overlap.json")
    overlap_review = read(root/"overlap_review.json")
    if (overlap["story_sha256"] != {uid:v["story_sha256"] for uid,v in inputs.items()} or
            overlap_review["overlap_sha256"] != sha(root/"semantic_overlap.json") or not overlap_review["passed"]):
        raise ValueError("cross-split episode comparisons are stale or unresolved")
    stats["overlap"] = {k:overlap[k]["comparisons"] for k in ("episode_pairs","user_pairs")}
    session_overlap=read(root/"session_overlap.json")
    if (session_overlap["stories_sha256"]!=overlap["story_sha256"] or
            session_overlap["split_manifest_sha256"]!=sha(root/"split_manifest.json")):
        raise ValueError("cross-split session comparisons use different raw sources")
    stats["overlap"].update({k:session_overlap[k]["comparisons"] for k in ("sessions_comparison","histories_comparison")})
    cards = {m["memory_id"]:m["text"] for m in tables["memories"]}
    annotations = {a["query_id"]:a for a in tables["annotations"]}
    same = defaultdict(list)
    for q in tables["queries"]:
        sets = annotations[q["query_id"]]["sufficient_evidence_sets"]
        if sets:
            value = tuple(sorted(tuple(sorted(cards[k] for k in g)) for g in sets))
            same[q["query"]].append((q["user_id"], value))
    stats["shared_personalized_queries"] = sum(len({u for u,_ in g}) > 1 and len({v for _,v in g}) > 1
                                               for g in same.values())
    files = [CONFIG,AUTHOR_CONFIG,SOURCE,BLIND,HERE/"prompts"/"v2_reconstruct.txt",HERE/"v2_reconstruct.py",
             HERE/"v2_consensus.py",HERE/"v2_panel.py",HERE/"v2_review.py",HERE/"v2_overlap.py",HERE/"generate_v2.py",
             HERE/"v2_story.py",Path(__file__),HERE/"compiler.py",HERE/"loader.py",
             HERE/"validate.py",HERE/"schema.json",HERE/"review.py",HERE/"v2_alternatives.py",HERE/"provider.py",
             HERE/"v2_context_families.py",HERE/"release.py",HERE/"semantic_overlap.py",HERE/"v2_position_audit.py",
             HERE/"v2_syntax_recovery.py"]
    files.extend(sorted(HERE.glob("v2_logistics*.py")))
    files.extend(sorted(AUTHOR_CONFIG.parent.glob("*.txt")))
    provenance = {"version":cfg["version"],"model":model,"model_digest":cfg["provider"]["model_digests"][model],
                  "users":inputs,"responses":caches,"run_evidence":protocol_inputs(root),
                  "pipeline":{p.relative_to(HERE).as_posix():sha(p) for p in files}}
    dst.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".recall-v2-",dir=dst.parent) as temp:
        stage = Path(temp)/"release"
        stage.mkdir()
        for t, records in tables.items():
            rows(stage/f"{t}.jsonl",records)
        rows(stage/"bridge_evidence.jsonl",bridge)
        rows(stage/"history_contrasts.jsonl",pairs)
        rows(stage/"review_decisions.jsonl",decisions)
        rows(stage/"quarantine.jsonl",issues)
        dump(stage/"split_manifest.json",manifest)
        dump(stage/"freeze.json",frozen)
        dump(stage/"provenance.json",provenance)
        dump(stage/"structural_validation.json",check)
        dump(stage/"semantic_overlap.json",overlap)
        dump(stage/"overlap_review.json",overlap_review)
        dump(stage/"review_protocol.json",read(root/"review_protocol.json"))
        dump(stage/"counterexample_review.json",read(root/"counterexample_review.json"))
        for name in ("context_activity_assignment.json","destination_assignment.json"):
            dump(stage/name,read(root/name))
        dump(stage/"dataset_stats.json",stats)
        (stage/"REPORT.md").write_text(report(stats,frozen,provenance,next(iter(bridge),None),
                   next((i for i in issues if i["kind"]=="question"),None)),encoding="utf8")
        for s in SPLITS:
            n = stats["splits"][s]["states"]
            if sum(1 for _ in iter_inputs(stage,s)) != n or sum(1 for _ in iter_examples(stage,s)) != n:
                raise ValueError(f"{s}: persisted loader state mismatch")
        dump(stage/"hashes.json",{"version":cfg["version"],"sha256":{p.name:sha(p) for p in sorted(stage.iterdir())}})
        check=validate_directory(stage)
        if not check["passed"]:
            raise ValueError(f"serialized tables failed: {check['errors'][:2]}")
        os.rename(stage,dst)
    dump(root/"full.verification.json",check)
    return dst


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify",action="store_true")
    args=parser.parse_args()
    print(freeze(verify_only=args.verify))
