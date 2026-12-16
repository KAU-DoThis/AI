"""Label-side scoring. The policy receives none of these annotations."""
from collections import Counter, defaultdict
from itertools import combinations


STOP_REASONS = ("sufficient_evidence", "no_useful_memory", "current_context_sufficient")


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def mean(values):
    values = [v for v in values if v is not None]
    return ratio(sum(values), len(values))


def prf(gold, predicted, label):
    tp = sum(a == b == label for a, b in zip(gold, predicted))
    positives = gold.count(label)
    predictions = predicted.count(label)
    return {"support": positives, "predicted": predictions,
            "precision": ratio(tp, predictions), "recall": ratio(tp, positives),
            "f1": ratio(2 * tp, positives + predictions)}


def next_gold(annotation, path):
    """Valid next nodes on at least one minimal path, even after an unrelated read."""
    have = set(path)
    options = [set(group) for group in annotation["sufficient_evidence_sets"]]
    if not options or any(group <= have for group in options):
        return set()
    remaining = [group - have for group in options]
    smallest = [group for group in remaining if not any(other < group for other in remaining)]
    return {mid for group in smallest for mid in group if set(annotation["requires"].get(mid, ())) <= have}


def score_step(target, predicted_action, reason, ranking, forced=None):
    gold = set(target["acceptable_next_memory_ids"])
    rank = next((i for i, mid in enumerate(ranking, 1) if mid in gold), None)
    correct = (predicted_action == "READ" and rank == 1 if target["action"] == "READ"
               else predicted_action == "STOP" and reason == target["stop_reason"] and forced is None)
    return {"gold_action": target["action"], "gold_reason": target["stop_reason"],
            "valid_next": sorted(gold), "action": predicted_action, "reason": reason, "forced": forced,
            "rank": rank, "correct": correct,
            "set_recall": {str(k): ratio(len(gold.intersection(ranking[:k])), len(gold)) for k in (1,3,5)}}


def aggregate_steps(records):
    reads = [r for r in records if r["gold_action"] == "READ"]
    actions = [r["action"] for r in records]
    gold = [r["gold_action"] for r in records]
    reasons = [r["gold_reason"] or "READ" for r in records]
    pred_reasons = [r["reason"] if r["action"] == "STOP" and not r["forced"] else r["forced"] or "READ"
                    for r in records]
    pr = {label:prf(gold, actions, label) for label in ("READ","STOP")}
    hits = {str(k): mean(int(r["rank"] is not None and r["rank"] <= k) for r in reads) for k in (1,3,5)}
    groups = defaultdict(list)
    for r in records:
        groups[r["query_id"]].append(r)
    pair_n = pair_ok = read_pairs = read_ok = equal_depth = equal_ok = 0
    per_query = []
    for rows in groups.values():
        eligible = []
        for left, right in combinations(rows,2):
            if left["selected"] == right["selected"]:
                continue
            both_read = left["gold_action"] == right["gold_action"] == "READ"
            disjoint_read = both_read and set(left["valid_next"]).isdisjoint(right["valid_next"])
            if left["gold_action"] == right["gold_action"] and not disjoint_read:
                continue
            ok = bool(left["correct"] and right["correct"])
            eligible.append(ok)
            pair_n += 1
            pair_ok += ok
            if disjoint_read:
                read_pairs += 1
                read_ok += ok
            if len(left["selected"]) == len(right["selected"]):
                equal_depth += 1
                equal_ok += ok
        if eligible:
            per_query.append(mean(eligible))
    return {"states": len(records), "read_states": len(reads), "next_accuracy": hits["1"],
            "recall_at_k_any": hits, "recall_at_k_set": {str(k):mean(r["set_recall"][str(k)] for r in reads)
                                                         for k in (1,3,5)},
            "mrr": mean(1/r["rank"] if r["rank"] else 0 for r in reads),
            "action_accuracy": mean(a == b for a,b in zip(actions,gold)),
            "action": pr, "action_macro_f1": mean(v["f1"] for v in pr.values()),
            "stop_reason": {s:prf(reasons,pred_reasons,s) for s in STOP_REASONS},
            "history_contrast": {"queries":len(per_query),"pairs":pair_n,"both_correct":ratio(pair_ok,pair_n),
                                 "query_macro":mean(per_query),"read_vs_read_pairs":read_pairs,
                                 "read_vs_read_both_correct":ratio(read_ok,read_pairs),
                                 "same_depth_pairs":equal_depth,"same_depth_both_correct":ratio(equal_ok,equal_depth)}}


def score_trajectory(annotation, selected, end_reason, forced, repeat_attempts=0):
    options = [set(group) for group in annotation["sufficient_evidence_sets"]]
    have = set()
    previous = []
    unnecessary = extra = order_violations = 0
    for mid in selected:
        if not options or any(group <= have for group in options):
            extra += 1
        if mid not in next_gold(annotation,previous):
            unnecessary += 1
        if not set(annotation["requires"].get(mid, ())) <= have:
            order_violations += 1
        previous.append(mid)
        have.add(mid)
    positions = {mid:i for i,mid in enumerate(selected)}
    acquired = [g for g in options if g <= have]
    ordered = any(all(positions[first] < positions[mid] for mid in group
                      for first in annotation["requires"].get(mid, ())) for group in acquired)
    expected_stop = "sufficient_evidence" if options else annotation["empty_stop_reason"]
    correct_stop = forced is None and end_reason == expected_stop
    strict = bool(correct_stop and (ordered if options else not selected) and unnecessary == 0)
    return {"kind":annotation["type"], "positive":bool(options), "gated":bool(annotation["requires"]),
            "acquired":bool(acquired), "ordered":ordered, "strict":strict, "correct_stop":correct_stop,
            "early_stop":bool(options and not acquired and forced is None),
            "extra_reads":extra, "unnecessary_reads":unnecessary, "reads":len(selected),
            "repeat_attempts":repeat_attempts, "order_violations":order_violations, "forced":forced,
            "stop_reason":end_reason}


def aggregate_trajectories(rows):
    positive = [r for r in rows if r["positive"]]
    gated = [r for r in rows if r["gated"]]
    updated = [r for r in rows if r.get("changed_fact_case")]
    explicit = [r for r in rows if r.get("explicit_correction_cancel")]
    kinds = sorted({r["kind"] for r in rows})
    return {"queries":len(rows), "positive_queries":len(positive), "gated_queries":len(gated),
            "strict_success":mean(r["strict"] for r in rows),
            "evidence_set_success":mean(r["acquired"] for r in positive),
            "ordered_evidence_success":mean(r["ordered"] for r in positive),
            "gated_success":mean(r["strict"] for r in gated),
            "gated_ordered_acquisition":mean(r["ordered"] for r in gated),
            "unnecessary_read_rate":ratio(sum(r["unnecessary_reads"] for r in rows),sum(r["reads"] for r in rows)),
            "premature_stop_rate":mean(r["early_stop"] for r in positive),
            "extra_search_rate":mean(r["extra_reads"] > 0 for r in rows),
            "mean_reads":mean(r["reads"] for r in rows),
            "repeat_attempts":sum(r["repeat_attempts"] for r in rows),
            "forced":dict(Counter(r["forced"] for r in rows if r["forced"])),
            "learned_or_policy_stops":sum(r["forced"] is None for r in rows),
            "change_cancel_queries":len(updated),"change_cancel_accuracy":mean(r["strict"] for r in updated),
            "explicit_correction_cancel_queries":len(explicit),
            "explicit_correction_cancel_accuracy":mean(r["strict"] for r in explicit),
            "by_type":{kind:{"n":sum(r["kind"]==kind for r in rows),
                             "strict_success":mean(r["strict"] for r in rows if r["kind"]==kind)} for kind in kinds}}
