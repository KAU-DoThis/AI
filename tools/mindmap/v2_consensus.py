"""Validate unblinded peer receipts against the immutable blind packet and the approved source bank."""
import re
if __package__:
    from .release import read, sha
    from .v2_alternatives import alternative_witnesses, stated_reason_status
    from .review import _Story
    from .v2_panel import material, mappings
    from .v2_review import assess, simple
else:
    from release import read, sha
    from v2_alternatives import alternative_witnesses, stated_reason_status
    from review import _Story
    # v2_panel may be run via the package or directly by the training environment.
    try:
        from v2_panel import material, mappings
    except ImportError:
        import sys
        from pathlib import Path
        sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
        from mindmap_fintris.v2_panel import material, mappings
    from v2_review import assess, simple


def agreement(root, meta, story, audit):
    uid=meta["user_id"]
    base=root/"codex_blind"
    packet=base/"packets"/f"{uid}.json"
    response=base/"responses"/f"{uid}.json"
    scored=base/"scored"/f"{uid}.json"
    if read(packet)!=material(meta,story):
        raise ValueError(f"{uid}: peer did not see the frozen original query inputs")
    receipt=read(scored)
    fingerprints={"packet_sha256":sha(packet),"response_sha256":sha(response)}
    if any(receipt.get(k)!=v for k,v in fingerprints.items()):
        raise ValueError(f"{uid}: peer evidence changed")
    peer_log=read(response)
    if not str(peer_log.get("reviewer","")).strip():
        raise ValueError(f"{uid}: missing independent reader attribution")
    solutions=peer_log["solutions"]
    original=_Story(meta,story)
    approved=[m for m in story["memories"] if audit["memory"][m["key"]]["status"]=="pass"]
    visible=_Story(meta,{**story,"memories":approved})
    cards,prompts=mappings(uid,original,story["questions"])
    ids={alias:key for key,alias in cards.items()}
    if set(solutions)!=set(prompts.values()) or set(receipt["questions"])!=set(prompts):
        raise ValueError(f"{uid}: incomplete independent peer coverage")
    output={}
    for q in story["questions"]:
        k=q["key"]
        raw=solutions[prompts[k]]
        end=original.source[q["at"]]["timestamp"]
        full_bank={m["key"]:m for m in original.snapshot(end)}
        given=assess(q,raw,ids,full_bank,original)
        if given!=receipt["questions"][k]:
            raise ValueError(f"{uid}/{k}: peer score differs after replay")
        pool={m["key"]:m for m in visible.snapshot(end)}
        peer=assess(q,raw,ids,pool,visible)
        # An exact node selection cannot justify contradicting the actual endpoint.
        if peer["status"]=="pass" and q["type"] in {"direct","multi","historical_vs_current","change"}:
            target=q.get("answer_text")
            facts=target if isinstance(target,list) else [target] if target else []
            answer=simple(raw["answer"])
            alternative = len(q["sets"])>1 and all(len(g)==1 for g in q["sets"])
            matches = [simple(fact) in answer or (alternative and len(answer)>=3 and answer in simple(fact))
                       for fact in facts]
            factual = (any(matches) if alternative else all(matches)) if matches else True
            if q["type"]=="multi" and factual:
                positions=[answer.find(simple(fact)) for fact in facts]
                factual=positions==sorted(positions)
            if q["key"]=="diary":
                # Before register rendering the author stored an entire card as answer_text.
                # The request asks for one complete note content; use its actual witnessed register.
                target_cards=[pool[g[0]]["text"] for g in q["sets"] if len(g)==1]
                facts=[re.split(r"\.\s+|기록에 남긴 일인데,\s*",t)[-1] for t in target_cards]
                factual=any(simple(fact) and simple(fact) in answer for fact in facts)
            if not factual:
                peer={**peer,"status":"uncertain","category":"답내용미확정",
                      "reason":"독립 출처 대조의 최종 답이 요청한 사실 일부를 확인하지 못함"}
        if peer["status"]=="pass" and q["type"]=="polarity" and q.get("answer_text")=="취소":
            a=simple(raw["answer"])
            if (not any(t in a for t in ("취소","모이지않","하지않","안하기","안해","안만나","무산"))
                    or any(t in a for t in ("취소하지않","취소안했","취소되지않"))):
                peer={**peer,"status":"uncertain","category":"답내용미확정","reason":"취소된 약속에 대한 독립 답의 극성을 확인할 수 없음"}
        challenges=alternative_witnesses(q,story,pool,visible)
        if challenges and peer["status"]=="pass":
            peer={**peer,"status":"uncertain","category":"대안근거","reason":challenges[0]["reason"]}
        llm=audit["question"][k]
        channel=("both" if llm["status"]=="pass" and peer["status"]=="pass" else
                 "peer" if peer["status"]=="pass" else "ollama" if llm["status"]=="pass" else "neither")
        same_bank = {n:(m["text"],m["status"],m["relation"]) for n,m in full_bank.items()} == {
            n:(m["text"],m["status"],m["relation"]) for n,m in pool.items()}
        output[k]={**peer,"evidence_origin":channel,"same_review_bank":same_bank,"ollama":llm,
                   "ollama_stated_reason":stated_reason_status(q,llm),"peer":peer,"raw_peer_proof":raw,
                   "alternative_witnesses":challenges,"original_bank_peer_score":given,
                   "peer_reviewer":peer_log["reviewer"]}
    return output,{**fingerprints,"scored_sha256":sha(scored)}
