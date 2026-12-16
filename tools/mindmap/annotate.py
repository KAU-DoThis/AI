"""Extract sourced memories, then author questions using only chronological prefixes."""
import json
import random
import re
from pathlib import Path

if __package__:
    from .compiler import RELATION_STATUS, compile_user
else:
    from compiler import RELATION_STATUS, compile_user

PROMPTS = Path(__file__).resolve().parent / "prompts"
STRING = {"type": "string"}
NULLABLE_TEXT = {"type": ["string", "null"]}
PAIR = "모임에 가져가기로 한 물건이 뭐였지?"
TYPES = [
    "direct", "contextual", "lexical_distractor", "no_useful_memory",
    "multi", "change", "current_context_sufficient", "direct",
    "bridge", "polarity", "multi", "contextual",
]
CALIBRATION_USERS = {"u01", "u02"}


def _obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _array(item, **options):
    return {"type": "array", "items": item, **options}


def _prompt(name, payload):
    template = (PROMPTS / f"annotation_{name}.txt").read_text(encoding="utf-8").strip()
    return template + "\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _turns(sessions):
    return [
        [f"{s}.{t}", "사용자" if t % 2 else "초불이", text]
        for s, turns in enumerate(sessions, 1) for t, text in enumerate(turns, 1)
    ]


def _log(story, key, stage, outcome, reason, raw):
    story["history"].append(dict(key=key, stage=stage, outcome=outcome, reason=reason, candidate=raw))


def _memories(provider, meta, story, config):
    turns = _turns(story["sessions"])
    users = [(key, text) for key, role, text in turns if role == "사용자"]
    bounds = {key: [0, *(m.end() for m in re.finditer(r"(?<=[.!?…])\s+", t)), len(t)]
              for key, t in users}
    # Even if an earlier slot is rejected, the later memory IDs remain stable.
    labels = {key: [f"m{2*i+1}", f"m{2*i+2}"] for i, (key, _) in enumerate(users)}
    n = len(story["sessions"])
    start = 0
    for end in sorted({max(1, (n+1)//2), n}):
        current = [(k, t) for k, t in users if start < int(k.split(".")[0]) <= end]
        prior = [m["key"] for m in story["memories"]]
        fields, sections = {}, []
        for source, text in current:
            offsets = bounds[source]
            pieces = [text[a:b].strip() for a, b in zip(offsets, offsets[1:])]
            sections.append([source, labels[source], pieces])
            number = {"type": "integer", "minimum": 1, "maximum": len(pieces)}
            item = _obj(first=number, last=number, event_time=NULLABLE_TEXT,
                        kind={"enum": [None, *RELATION_STATUS]}, target={"enum": [None, *prior]})
            fields[source] = _array(item, maxItems=2)
            prior.extend(labels[source])
        payload = {"전체 세션 수": n, "전체 목표 기억 범위": config["memories_per_user"],
                   "기존 기억": [[m["key"], m["text"]] for m in story["memories"]],
                   "이번 구간 원문": [t for t in turns if start < int(t[0].split(".")[0]) <= end],
                   "검토할 사용자 발화 [출처, 사용 가능한 기억 키, 문장 배열]": sections}
        raw = provider.call("annotation", f"{meta['user_id']}-memory-slots-{end}",
                            _prompt("memories", payload), schema=_obj(**fields), max_tokens=5500)
        for source, text in current:
            used_sentences = set()
            for key, proposal in zip(labels[source], raw[source]):
                offsets = bounds[source]
                a, b = proposal["first"], proposal["last"]
                excerpt = text[offsets[a-1]:offsets[b]].strip()
                memory = dict(key=key, source=[source], text=excerpt, event_time=proposal["event_time"])
                if proposal["kind"] or proposal["target"]:
                    memory["relation"] = {"kind": proposal["kind"], "target": proposal["target"]}
                try:
                    if not 1 <= a <= b < len(offsets) or used_sentences.intersection(range(a, b+1)):
                        raise ValueError("같은 출처의 구절이 겹치거나 올바르지 않은 범위")
                    if all(text[offsets[i]:offsets[i+1]].strip().endswith("?") for i in range(a-1,b)):
                        raise ValueError("질문만으로 구성된 구절")
                    compile_user(meta, {**story, "memories": story["memories"] + [memory]})
                except (ValueError, KeyError, TypeError) as exc:
                    _log(story, key, "memory", "excluded", str(exc), {"source": source, **proposal})
                    continue
                used_sentences.update(range(a, b+1))
                story["memories"].append(memory)
        start = end


def _batches(n_sessions, n_questions, user_id, seed):
    # Use early, middle and final snapshots even when the configured session count changes.
    cuts = [max(1, round(n_sessions * f)) for f in (3/8, 6/8, 1)]
    times = [cuts[min(2, i * 3 // n_questions)] for i in range(n_questions)]
    types = [TYPES[i % len(TYPES)] for i in range(n_questions)]
    if user_id not in CALIBRATION_USERS:
        rng = random.Random(f"{seed}/as-of-assignment/{user_id}")
        rng.shuffle(types)
        # Changes and genuine reference chains need enough prior events. STOP
        # labels are free to occur at every snapshot.
        late_types = {"change", "bridge"}
        for i, cutoff in enumerate(times):
            if cutoff == cuts[0] and types[i] in late_types:
                later = [j for j, time in enumerate(times) if time > cutoff and types[j] not in late_types]
                if later:
                    j = rng.choice(later)
                    types[i], types[j] = types[j], types[i]
    grouped = {}
    for i, (cut, kind) in enumerate(zip(times, types)):
        grouped.setdefault(cut, {})[f"q{i + 1}"] = kind
    return grouped


def _question_batch(provider, meta, story, cut, tasks, retry=None):
    sessions = story["sessions"][:cut]
    turns = _turns(sessions)
    last_turns = [t for t in turns if t[0].startswith(f"{cut}.")][-2:]
    at, recent = turns[-1][0], [t[0] for t in last_turns]
    prefix = [m for m in story["memories"] if int(m["source"][0].split(".")[0]) <= cut]
    deleted = {m["relation"]["target"] for m in prefix if (m.get("relation") or {}).get("kind") == "deletes"}
    candidates = [m for m in prefix if m["key"] not in deleted]
    memory_id = {"enum": [m["key"] for m in candidates]} if candidates else STRING
    witness = _obj(id=memory_id, quote=STRING)
    edge = _obj(first=memory_id, then=memory_id)
    skip = _obj(query={"const": ""}, sets=_array(witness, maxItems=0),
                dependencies=_array(edge, maxItems=0), reason=STRING)
    fields = {}
    for key, kind in tasks.items():
        negative = kind in {"no_useful_memory", "current_context_sufficient"}
        group = _array(witness, minItems=2 if kind in {"multi", "bridge"} else 1, maxItems=4)
        groups = _array(group, minItems=0 if negative else 1, maxItems=0 if negative else 8)
        gates = _array(edge, minItems=int(kind == "bridge"), maxItems=4 if kind == "bridge" else 0)
        proposal = _obj(query={"type": "string", "minLength": 1}, sets=groups, dependencies=gates, reason=STRING)
        fields[key] = {"anyOf": [proposal, skip]}
    schema = _obj(**fields)
    memory_text = {m["key"]: m["text"] for m in candidates}
    request = {"대화": turns, "입력에 제공할 최근 발화": last_turns,
               "후보 기억 [ID, 정확한 내용, 출처, 변경 관계]": [
                   [m["key"], m["text"], m["source"], m.get("relation")] for m in candidates],
               "질문별 요청 유형": tasks}
    shared = meta["user_id"] in CALIBRATION_USERS and "q1" in tasks
    if shared:
        request["q1 지정 발화"] = PAIR + " — 근거가 있을 경우 지정 발화를 한 글자도 바꾸지 마라."
    if retry:
        request["직전 후보와 제외 사유"] = retry
    prompt = _prompt("questions", request)
    if meta["user_id"] not in CALIBRATION_USERS:
        prompt += "\n" + (PROMPTS / "annotation_question_checks.txt").read_text(encoding="utf-8").strip()
    job = f"{meta['user_id']}-s{cut}-questions" + ("-repair" if retry else "")
    raw = provider.call("annotation", job, prompt, schema=schema, max_tokens=3200)
    invalid = {}
    for key, kind in tasks.items():
        proposal = raw[key]
        try:
            query = proposal["query"].strip()
            if not query:
                raise ValueError(proposal["reason"] or "원문에서 요청한 유형의 근거를 찾지 못함")
            if shared and key == "q1" and query != PAIR:
                raise ValueError("대조쌍의 공통 발화 불일치")
            if query in {q["query"] for q in story["questions"]}:
                raise ValueError("사용자 내 다른 문제와 같은 발화")
            requires = {}
            for edge in proposal["dependencies"]:
                requires.setdefault(edge["then"], []).append(edge["first"])
            negative = kind in {"no_useful_memory", "current_context_sufficient"}
            groups = []
            for option in proposal["sets"]:
                group = []
                for witness in option:
                    node, quote = witness["id"], witness["quote"].strip()
                    if len(quote) < 2 or quote not in memory_text[node]:
                        raise ValueError(f"{node} 정답으로 제시한 구절이 해당 기억에 없음")
                    group.append(node)
                groups.append(group)
            if not negative and not groups:
                raise ValueError("READ 문제의 근거 집합 누락")
            if kind in {"multi", "bridge"} and any(len(group) < 2 for group in groups):
                raise ValueError("다중 기억 요청에 단일 근거를 제시")
            if kind == "bridge" and not requires:
                raise ValueError("연쇄 회수 문제에 선행 근거가 없음")
            question = dict(key=key, type=kind, at=at, recent=recent, query=query, sets=groups,
                            requires=requires, reason=proposal["reason"], stop=kind if negative else None)
            compile_user(meta, {**story, "questions": [question]})
        except (ValueError, KeyError, TypeError) as exc:
            invalid[key] = {"candidate": proposal, "reason": str(exc)}
            _log(story, key, "question", "rejected_candidate", str(exc), proposal)
        else:
            story["questions"].append(question)
            if retry:
                _log(story, key, "question", "repaired", "시점·근거 제약에 맞게 다시 생성", proposal)
    return invalid


def annotate(provider, meta, sessions, config):
    story = {"sessions": sessions, "memories": [], "questions": [], "history": []}
    _memories(provider, meta, story, config)
    repairs_left = min(1, config.get("semantic_repairs", 1))
    batches = _batches(len(sessions), config["questions_per_user"], meta["user_id"], config["seed"])
    for cut, tasks in batches.items():
        failed = _question_batch(provider, meta, story, cut, tasks)
        if failed and repairs_left > 0:
            repairs_left -= 1
            failed = _question_batch(provider, meta, story, cut, {k: tasks[k] for k in failed}, retry=failed)
        for key, failure in failed.items():
            _log(story, key, "question", "excluded", failure["reason"], failure["candidate"])
    story["questions"].sort(key=lambda q: int(q["key"][1:]))
    return story
