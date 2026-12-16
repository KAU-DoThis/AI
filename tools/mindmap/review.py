"""Independent semantic review of grounded memories and as-of retrieval labels."""
from collections import defaultdict
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path

if __package__:
    from .compiler import TABLES, _dialogue, _memory_rows, memory_snapshot
else:
    from compiler import TABLES, _dialogue, _memory_rows, memory_snapshot


HERE = Path(__file__).resolve().parent
STATUSES = ("pass", "fail", "uncertain")


def _review(provider, user, name, group, payload, keys):
    item = {"type": "object", "properties": {
        "status": {"type": "string", "enum": list(STATUSES)}, "reason": {"type": "string"},
    }, "required": ["status", "reason"], "additionalProperties": False}
    schema = {"type": "object", "properties": {k: item for k in keys},
              "required": keys, "additionalProperties": False}
    prompt = (HERE / "prompts" / f"review_{name}.txt").read_text(encoding="utf-8")
    prompt += "\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Transport/budget failures abort so a run can be resumed. They never grant a pass.
    response = provider.call("review", f"{user}/{name}/{group}", prompt, schema=schema,
                             max_tokens=180 * len(keys) + 150)
    results = {}
    for key in keys:
        value = response.get(key) if isinstance(response, dict) else None
        if (not isinstance(value, dict) or value.get("status") not in STATUSES
                or not isinstance(value.get("reason"), str) or not value["reason"].strip()):
            results[key] = {"status": "uncertain", "reason": "검수 모델 응답에서 이 항목의 유효한 판정 또는 사유가 누락됨."}
        else:
            results[key] = {"status": value["status"], "reason": value["reason"].strip()}
    return results


class _Story:
    def __init__(self, meta, story):
        self.user = meta["user_id"]
        self.source = _dialogue({name: [] for name in TABLES}, self.user, story["sessions"])
        self.memories = _memory_rows(story["memories"], self.user, self.source)
        self.source_keys = {msg["message_id"]: k for k, msg in self.source.items()}
        self.memory_keys = {m["memory_id"]: k for k, m in self.memories.items()}
        self.messages = [(m["timestamp"], [k, m["role"], m["text"]]) for k, m in self.source.items()]
        self.cards = {}
        for key, m in self.memories.items():
            relation = m["relation"]
            self.cards[key] = {
                "key": key, "text": m["text"], "source": [self.source_keys[s] for s in m["source_message_ids"]],
                "available_at": m["available_at"], "event_time": m["event_time"],
                "relation": ({"kind": relation["kind"], "target": self.memory_keys[relation["target_memory_id"]]}
                             if relation else None),
            }

    def transcript(self, end, after=""):
        return [row for ts, row in self.messages if after < ts <= end]

    def snapshot(self, end):
        ids = memory_snapshot(self.memories.values(), self.user, end)
        return [dict(self.cards[self.memory_keys[mid]], status=status) for mid, status in ids.items()]


def review_memories(provider, meta, story):
    view = _Story(meta, story)
    keys = sorted(view.memories, key=lambda k: view.cards[k]["available_at"])
    results = {}
    batch = int(getattr(provider, "cfg", {}).get("review_memory_batch_size", 8))
    if batch < 1:
        raise ValueError("review_memory_batch_size must be positive")
    for index in range(0, len(keys), batch):
        group = keys[index:index + batch]
        earliest = view.cards[group[0]]["available_at"]
        cards = []
        for key in group:
            candidate = view.cards[key]
            end = candidate["available_at"]
            before = (datetime.fromisoformat(end) - timedelta(microseconds=1)).isoformat()
            prior = [[m["key"], m["text"], m["status"]] for m in view.snapshot(before)]
            cards.append({"candidate": candidate, "continuation": view.transcript(end, earliest),
                          "known_before": prior})
        data = {"common_dialogue": view.transcript(earliest), "cards": cards}
        results.update(_review(provider, view.user, "memories", index // batch + 1, data, group))
    return results


def _check_solution(solution, memories, item):
    """The blind solver and the annotated label must agree before admitting a row."""
    if not isinstance(solution, dict):
        return "블라인드 풀이 누락"
    try:
        action, stop = solution["action"], solution["stop"]
        groups, gates = solution["sets"], solution["gates"]
        if action == "HOLD":
            return "블라인드 풀이로 의도를 확정할 수 없음"
        if action not in {"STOP", "READ"} or not isinstance(groups, list) or not isinstance(gates, list):
            return "블라인드 행동/근거 형식 오류"
        expected = item["gold"]
        if action != ("READ" if expected["sufficient_sets"] else "STOP"):
            return f"행동 불일치: 블라인드 {action}, 제안 근거 {expected['sufficient_sets']}"
        if stop != (expected["empty_stop_reason"] or "none"):
            return f"종료 사유 불일치: 블라인드 {stop}, 제안 {expected['empty_stop_reason']}"
        if stop == "current_context_sufficient":
            quote = solution["context_quote"].strip()
            texts = [item["query"]] + [msg[2] for msg in item["recent"]]
            if not quote or not any(quote in text for text in texts):
                return "현재 맥락 STOP을 뒷받침하는 실제 최근/현재 인용 누락"
        actual = []
        for group in groups:
            nodes = []
            for witness in group:
                mid, quote = witness["id"], witness["quote"].strip()
                if mid not in memories or not quote or quote not in memories[mid]["text"]:
                    return f"블라인드 인용이 실제 기억 {mid} 본문에서 확인되지 않음: {quote}"
                nodes.append(mid)
            if not nodes or len(set(nodes)) != len(nodes):
                return "빈 근거 집합 또는 반복된 기억"
            actual.append(frozenset(nodes))
        if set(actual) != {frozenset(g) for g in expected["sufficient_sets"]}:
            return f"최소 근거 집합 불일치: 블라인드 {[sorted(g) for g in actual]}, 제안 {expected['sufficient_sets']}"
        if len(set(actual)) != len(actual):
            return "같은 블라인드 근거 집합 반복"
        edges = {(a, b) for a, b in gates}
        gold_edges = {(a, b) for b, ids in expected["requires"].items() for a in ids}
        if edges != gold_edges:
            return f"필수 읽기 순서 불일치: 블라인드 {sorted(edges)}, 제안 {sorted(gold_edges)}"
        if not isinstance(solution["reason"], str) or not solution["reason"].strip():
            return "블라인드 판정 사유 누락"
    except (KeyError, TypeError, ValueError, AttributeError):
        return "블라인드 풀이 형식 오류"
    return None


def _blind(provider, user, at, as_of, snapshot, items):
    # Global card order and task indices are annotation conveniences. Shuffle the candidate
    # presentation deterministically; the inference loader exposes opaque IDs as well.
    items_by_key = {q["key"]: q for q in items}
    mem = {m["key"]: m for m in snapshot}
    def order(k):
        return hashlib.sha256((user + "/" + k).encode()).digest()
    candidates = [{k:v for k,v in mem[key].items() if k != "source"} for key in sorted(mem, key=order)]
    questions = [{"key": q["key"], "query": q["query"], "recent": q["recent"]} for q in items]
    ident = {"type": "string", **({"enum": list(mem)} if mem else {})}
    string = {"type": "string"}
    def obj(**fields):
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    def array(item, **kw):
        return {"type": "array", "items": item, **kw}
    decisions = {"READ": ("READ","none"), "STOP_CONTEXT": ("STOP","current_context_sufficient"),
                 "STOP_NO_MEMORY": ("STOP","no_useful_memory"), "HOLD": ("HOLD","ambiguous")}
    item = obj(decision={"enum":list(decisions),"type":"string"},
               sets=array(array(obj(id=ident, quote=string))), gates=array(array(ident, minItems=2, maxItems=2)),
               context_quote=string, reason=string)
    schema = obj(**{key: item for key in items_by_key})
    data = {"as_of": as_of, "available_memories": candidates, "questions": questions}
    prompt = (HERE / "prompts" / "blind_retrieval.txt").read_text(encoding="utf-8")
    prompt += "\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    answer = provider.call("review", f"{user}/blind/{at}", prompt, schema=schema, max_tokens=340*len(items)+160)
    output = {}
    for key, question in items_by_key.items():
        result = answer.get(key) if isinstance(answer, dict) else None
        if not isinstance(result, dict) or result.get("decision") not in decisions:
            output[key] = (result, "유효한 단일 블라인드 결정을 받지 못함")
            continue
        action, stop = decisions[result["decision"]]
        solution = dict(result, action=action, stop=stop)
        output[key] = (solution, _check_solution(solution, mem, question))
    return output


def review_questions(provider, meta, story):
    view = _Story(meta, story)
    groups = defaultdict(list)
    assigned = set()
    for i, question in enumerate(story["questions"], 1):
        key = question.get("key", f"q{i}")
        if key in assigned:
            raise ValueError(f"duplicate question review key {key}")
        assigned.add(key)
        groups[question["at"]].append((key, question))
    results = {}
    for at, questions in groups.items():
        end = view.source[at]["timestamp"]
        items = []
        for key, q in questions:
            recent = []
            for ref in q["recent"]:
                msg = view.source[ref]
                if msg["timestamp"] > end:
                    raise ValueError(f"future recent message {ref} in {key}")
                recent.append([ref, msg["role"], msg["text"]])
            items.append({"key": key, "query": q["query"], "recent": recent,
                          "gold": {"sufficient_sets": q["sets"], "requires": q.get("requires", {}),
                                   "empty_stop_reason": q.get("stop"), "proposed_reason": q["reason"]}})
            if q.get("type"):
                items[-1]["gold"]["question_type"] = q["type"]
        snapshot = view.snapshot(end)
        blind = _blind(provider, view.user, at, end, snapshot, items)
        data = {"as_of": end, "original_dialogue": view.transcript(end),
                "available_memories": snapshot, "questions": items}
        verdicts = _review(provider, view.user, "questions", at, data, [key for key, _ in questions])
        for key, verdict in verdicts.items():
            solution, mismatch = blind[key]
            combined = dict(verdict, source_verdict=dict(verdict), blind_solution=solution)
            if mismatch:
                combined["status"] = "fail" if verdict["status"] == "fail" else "uncertain"
                combined["reason"] = f"{mismatch}. 원문 대조 검수: {verdict['reason']}"
            results[key] = combined
    return results
