"""Search for visible witnesses that would make an authored route nonminimal or incomplete."""
import re

if __package__:
    from .v2_review import simple
else:
    from v2_review import simple


def alternative_witnesses(q, story, pool, view):
    gold={k for group in q["sets"] for k in group}
    targets=q.get("answer_text",[])
    targets=targets if isinstance(targets,list) else [targets]
    targets=[simple(t) for t in targets if t]
    candidates={k:m["text"] for k,m in pool.items() if k not in gold}
    recent={f"recent/{r}":view.source[r]["text"] for r in q["recent"]}
    evidence={**candidates,**recent}
    problems=[]

    def find(reason, terms, bank):
        if not terms or any(not s for s in terms):
            return
        for key,text in bank.items():
            if all(simple(term) in simple(text) for term in terms):
                problems.append({"reason":reason,"witness":key,"text":text,"terms":terms})

    # An actual matching fact in recent dialogue shortens even an unordered multi-hop route.
    if q["sets"]:
        for t in targets:
            find("최근 발화에서 기억 대신 사용할 수 있는 답 구절", [t], recent)
    kind=q["type"]
    if kind=="bridge":
        w=q["witness"]
        for terms,why in (([w["clue"],w["entity"]],"식별 근거를 대체하는 상황·대상"),
                          ([w["entity"],w["answer"]],"후속 근거를 대체하는 대상·답"),
                          ([w["clue"],w["answer"]],"두 단계를 건너뛰는 상황·답")):
            find(why,terms,evidence)
    elif q["key"] in ("pairdetail","pairname","explicit"):
        for other in story["questions"]:
            w=other.get("witness")
            if not w:
                continue
            if w["second"] in gold:
                find("같은 대상·속성 답이 다른 카드에 있음",[w["entity"],w["answer"]],candidates)
            if w["first"] in gold:
                find("같은 상황·식별 대상이 다른 카드에 있음",[w["clue"],w["entity"]],candidates)
    elif kind in ("change","historical_vs_current"):
        for value in targets:
            find("지정된 장소를 함께 언급하는 다른 기억",[value],candidates)
    elif q["key"]=="diary":
        name=re.search(r"노트\s*‘([^’]+)’",q["query"])
        topic=re.search(r"내\s+(.+?)\s+노트",q["query"])
        if name and topic:
            find("질문과 같은 제목·주제의 다른 메모",[name[1],topic[1]],evidence)
    elif kind=="polarity":
        for k,m in pool.items():
            rel=m.get("relation")
            if k not in gold and rel and rel.get("target") in gold:
                problems.append({"reason":"다른 변경 기억도 같은 일정을 대상으로 삼음","witness":k,"text":m["text"]})
    elif kind=="no_useful_memory":
        # Flag even a potential match for a source-level judgement. A name near a number alone is insufficient.
        objects=(("창밖 기온",["기온"]),("시계가 몇 시",["시계","분"]),("버스 기사님",["기사","이름"]),
                 ("물의 브랜드",["물","브랜드"]),("양말에 그려진",["양말","무늬"]),("첫 통화",["통화","분"]),
                 ("가방의 제조번호",["가방","번호"]),("복권 번호",["복권","번호"]))
        for pattern,terms in objects:
            if pattern in q["query"]:
                find("부재 질의가 묻는 속성과 일치할 가능성이 있는 원문",terms,evidence)
    return problems


def stated_reason_status(q, verdict):
    """Separate a failed citation check from a wrong action, card, connector or final answer."""
    if verdict["status"]=="pass":
        return "원문·경로 일치"
    if verdict["category"]=="출처격리":
        return "필요한 원문 기억 격리"
    raw,ids=verdict["blind_result"],verdict["aliases"]
    op=raw.get("op")
    groups=[set(g) for g in q["sets"]]
    if not groups:
        expected="LOCAL" if q["type"]=="current_context_sufficient" else "MISSING"
        if op!=expected:
            return "행동·종료 결정 다름"
        return "종료 증명·인용 미확정"
    if op in {"MISSING","LOCAL","HOLD"}:
        return "행동·종료 결정 다름"
    facts={ids.get(f["id"]) for f in raw.get("facts",[])}
    first=ids.get(raw.get("first"))
    selected=facts|({first} if first and op=="CHAIN" else set())
    expected_op=("CHAIN" if q["type"]=="bridge" else "ANY" if len(groups)>1 else
                 "ALL" if len(groups[0])>1 else "ONE")
    if selected!=set.union(*groups):
        return "원문 인용 전 선택 카드 다름"
    if op!=expected_op:
        return "카드 일치·필수 순서 또는 집합 해석 다름"
    if op=="CHAIN":
        w=q["witness"]
        if first!=w["first"] or simple(w["entity"]) not in simple(raw.get("who","")):
            return "카드 일치·연결 대상 또는 순서 다름"
    targets=q.get("answer_text")
    expected=targets if isinstance(targets,list) else [targets] if targets else []
    answer=simple(raw.get("answer",""))
    values=[simple(t) in answer or (expected_op=="ANY" and len(answer)>=3 and answer in simple(t))
            for t in expected]
    if expected and not (any(values) if expected_op=="ANY" else all(values)):
        return "카드 일치·최종 내용 미확정"
    if verdict["category"]=="인용형식":
        return "행동·카드·답 일치 후 엄격 인용 실패"
    return "행동·카드·답 일치 후 기타 증명 미확정"
