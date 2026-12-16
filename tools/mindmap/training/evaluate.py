"""Validate configurations, lock a selection, and score a held-out corpus without teacher hints."""
import argparse
from collections import defaultdict
from dataclasses import dataclass, replace
import gzip
import hashlib
import json
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory

import torch
from torch.nn import functional as F

from mindmap_fintris.loader import iter_inputs
from .metrics import aggregate_steps, aggregate_trajectories, mean, score_step, score_trajectory


HERE = Path(__file__).resolve().parent
PROTOCOL = HERE / "protocol.json"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    tmp.replace(path)


def lines(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def verified_manifest(root):
    manifest = read(root/"hashes.json")
    for name, expected in manifest["sha256"].items():
        if digest(root/name) != expected:
            raise ValueError(f"Changed release file: {name}")
    return digest(root/"hashes.json")


@dataclass
class Case:
    qid: str
    observable: dict
    annotation: dict
    states: list


def load_cases(root, split):
    state_rows = {s["state_id"]:s for s in lines(root/"states.jsonl")}
    targets = {s["state_id"]:s for s in lines(root/"answers.jsonl")}
    annotation = {q["query_id"]:q for q in lines(root/"annotations.jsonl")}
    cases = {}
    for row in iter_inputs(root,split):
        sid = row["state_id"]
        qid = state_rows[sid]["query_id"]
        obs = row["input"]
        if qid not in cases:
            cases[qid] = Case(qid,{**obs,"selected_memory_ids":[]},annotation[qid],[])
        cases[qid].states.append((sid,obs["selected_memory_ids"],targets[sid]))
    if not cases:
        raise ValueError(f"{split}: no evaluation questions")
    return list(cases.values())


def adjacency(bank, degree=4):
    """Construct directed cosine neighbours exclusively from the accessible snapshot."""
    if len(bank.ids)<2:
        return {}
    vectors = F.normalize(bank.memories,dim=-1)
    similarities = vectors @ vectors.T
    similarities.fill_diagonal_(float("-inf"))
    neighbors = similarities.argsort(dim=-1,descending=True,stable=True)[:,:min(degree,len(bank.ids)-1)].tolist()
    return {mid:{bank.ids[j] for j in row} for mid,row in zip(bank.ids,neighbors)}


def current_ranking(out, selected, graph):
    if graph is None or not selected:
        return out.ranking
    frontier = graph.get(selected[-1],set())
    return [entry for entry in out.ranking if entry[0] in frontier] + [
        entry for entry in out.ranking if entry[0] not in frontier]


def advance(policy, bank, current, out, picked, graph):
    if graph is not None and picked!=out.ranking[0][0]:
        from .policy import iterative_update
        return iterative_update(bank.query.to(policy.device),bank.recent.to(policy.device),current,
                                bank.memories[bank.ids.index(picked)].to(policy.device))
    return out.next_state


def run_search(policy, bank, flow_steps, graph=None, keep_steps=False):
    """Policy-only rollout. All evidence and annotation comparisons happen after this returns."""
    selected, transcript = [], []
    current = policy.initial(bank)
    max_steps = int(policy.config["max_steps"])
    for _ in range(max_steps+1):
        out = policy.step(bank,selected,current=current,flow_steps=flow_steps)
        ranked = current_ranking(out,selected,graph)
        pick = ranked[0][0] if out.action=="READ" and ranked else None
        if keep_steps:
            transcript.append({"selected":list(selected),"action":out.action,"reason":out.stop_reason,
                               "forced":out.forced,"stop_probability":float(out.stop_prob),
                               "ranking_head":[[m,float(score)] for m,score in ranked[:5]],
                               "picked":pick})
        if out.forced or out.action=="STOP":
            return selected,out.stop_reason,out.forced,0,transcript
        if pick is None or pick not in bank.ids:
            return selected,None,"invalid_or_empty_ranking",0,transcript
        if pick in selected:
            return selected,None,"repeated_selection",1,transcript
        if len(selected)>=max_steps:
            return selected,None,"max_steps",0,transcript
        current = advance(policy,bank,current,out,pick,graph)
        selected.append(pick)
    raise AssertionError("unreachable search termination")


def score_policy(policy, cases, banks, kind, flow_steps, graph_degree, keep_traces=False):
    stage, trajectories, traces = [], [], []
    drift_sum, drift_count, off_path, comparisons = 0.0,0,0,0
    history_probes = []
    for case in cases:
        bank = banks[case.qid]
        graph = adjacency(bank,graph_degree) if kind=="B_graph" else None
        legal_prefixes = set()
        for sid,selected,target in case.states:
            legal_prefixes.add(tuple(selected))
            teacher = policy.teacher_state(bank,selected)
            out = policy.step(bank,selected,current=teacher,flow_steps=flow_steps)
            ranked = current_ranking(out,selected,graph)
            result = score_step(target,out.action,out.stop_reason,[v[0] for v in ranked],out.forced)
            stage.append(dict(result,query_id=case.qid,state_id=sid,selected=selected))
            if case.annotation["requires"] and selected and target["action"]=="READ":
                # A diagnostic intervention on previous reads only. Identities, candidate
                # mask, query, selection order and all still-retrievable vectors stay fixed.
                donors=sorted((i for i,mid in enumerate(bank.ids) if mid not in selected),
                              key=lambda i:hashlib.sha256(f"{sid}/{bank.ids[i]}".encode()).digest())
                if donors:
                    altered=bank.memories.clone()
                    for j,mid in enumerate(selected):
                        altered[bank.ids.index(mid)]=bank.memories[donors[j%len(donors)]]
                    altered_bank=replace(bank,memories=altered)
                    alt_graph=adjacency(altered_bank,graph_degree) if graph is not None else None
                    alternative=policy.step(altered_bank,selected,current=policy.teacher_state(altered_bank,selected),
                                            flow_steps=flow_steps)
                    alt_rank=current_ranking(alternative,selected,alt_graph)
                    history_probes.append((result["rank"]==1,bool(alt_rank and alt_rank[0][0] in target["acceptable_next_memory_ids"])))
        picked,reason,forced,repeats,trace = run_search(policy,bank,flow_steps,graph,True)
        summary = score_trajectory(case.annotation,picked,reason,forced,repeats)
        evidence = {m for group in case.annotation["sufficient_evidence_sets"] for m in group}
        summary["explicit_correction_cancel"] = any(
            m["memory_id"] in evidence and (
                (m.get("relation") or {}).get("kind") in {"corrects","cancels","supersedes"}
                or m.get("status") in {"corrected","cancelled","superseded"})
            for m in case.observable["memories"])
        summary["changed_fact_case"] = (case.annotation["type"] in {"change","polarity"}
            or any(m["memory_id"] in evidence and (m.get("relation") or m.get("status") in
                {"corrected","cancelled","superseded","deleted","completed"}) for m in case.observable["memories"]))
        trajectories.append(summary)
        current = policy.initial(bank)
        for hop in trace:
            history = hop["selected"]
            if history:
                comparisons += 1
                if tuple(history) not in legal_prefixes:
                    off_path += 1
                teacher = policy.teacher_state(bank,history)
                similarity = F.cosine_similarity(current.reshape(1,-1),teacher.reshape(1,-1)).item()
                drift_sum += similarity
                drift_count += 1
            if hop["action"]=="READ" and hop["picked"]:
                prediction = policy.step(bank,history,current=current,flow_steps=flow_steps)
                current = advance(policy,bank,current,prediction,hop["picked"],graph)
        if keep_traces:
            traces.append(dict(query_id=case.qid,selected=picked,steps=trace,scoring=summary))
    return {"step":aggregate_steps(stage),"rollout":aggregate_trajectories(trajectories),
            "distribution":{"self_history_states":comparisons,"outside_teacher_prefixes":off_path,
                            "mean_teacher_self_state_cosine":drift_sum/drift_count if drift_count else None},
            "history_content_probe":{"gated_continuation_states":len(history_probes),
                                     "actual_next_top1":mean(a for a,b in history_probes),
                                     "replaced_history_next_top1":mean(b for a,b in history_probes)}},traces


def variants():
    return [(kind,n) for kind in ("A","B","B_graph","C","D") for n in
            (read(PROTOCOL)["flow_steps"] if kind=="D" else [None])]


def name(kind,steps):
    return f"D{steps}" if kind=="D" else kind


def seed_paths(artifacts):
    answer = sorted((p for p in artifacts.glob("seed_*") if p.is_dir()),key=lambda p:int(p.name[5:]))
    if not answer:
        raise FileNotFoundError(f"No trained checkpoints under {artifacts}")
    return answer


def checkpoint(path,kind):
    return path/(("B" if kind=="B_graph" else kind)+".pt")


def scores(result):
    return (result["rollout"]["strict_success"] or 0, result["rollout"]["gated_success"] or 0,
            result["step"]["action"]["STOP"]["f1"] or 0)


def lock_selection(all_results, artifacts, root):
    keys = list(next(iter(all_results.values())))
    by_variant = {key:list(zip(*(scores(r[key]) for r in all_results.values()))) for key in keys}
    def compare(key):
        record=next(iter(all_results.values()))[key]
        return tuple(statistics.mean(v) for v in by_variant[key]) + (
            -record["field_evaluations_per_read"],-record["parameters"])
    best_flow = max((key for key in keys if key.startswith("D")),key=compare)
    chosen = max([k for k in keys if not k.startswith("D")]+[best_flow],key=compare)
    best_seed = {key:max(all_results,key=lambda seed:(scores(all_results[seed][key]),-int(seed))) for key in keys}
    return {"dataset":root.name,"hash_manifest":digest(root/"hashes.json"),"protocol_sha256":digest(PROTOCOL),
            "checkpoint_sha256":{f"{d.name}/{k}.pt":digest(d/(k+".pt")) for d in seed_paths(artifacts)
                                  for k in ("A","B","C","D")},
            "best_flow":best_flow,"selected":chosen,"representative_seeds":best_seed,
            "criterion":read(PROTOCOL)["selection_order"]}


def read_lock(artifacts,root):
    locked = read(artifacts/"evaluation"/"validation_selection.json")
    if (locked["dataset"] != root.name or locked["protocol_sha256"] != digest(PROTOCOL)
            or locked["hash_manifest"] != verified_manifest(root)
            or any(digest(artifacts/f)!=v for f,v in locked["checkpoint_sha256"].items())):
        raise ValueError("Dataset, weights or evaluation protocol differ from the validation selection")
    return locked


def evaluate(root, artifacts, split, device):
    from .encoding import EmbeddingCache
    from .policy import load_policy
    from .train import training_slice
    protocol=read(PROTOCOL)
    manifest_sha = read_lock(artifacts,root)["hash_manifest"] if split=="test" else verified_manifest(root)
    if split=="validation":
        with TemporaryDirectory(prefix="fintris-eval-") as folder:
            view=Path(folder)
            training_slice(root,view,splits=(split,))
            cases=load_cases(view,split)
    else:
        cases=load_cases(root,split)
    cache=EmbeddingCache(artifacts/"embeddings.sqlite",device=device)
    cache.prepare([c.observable for c in cases])
    banks={c.qid:cache.encode(c.observable) for c in cases}
    results={}
    output=artifacts/"evaluation"
    output.mkdir(parents=True,exist_ok=True)
    for d in seed_paths(artifacts):
        seed=d.name[5:]
        results[seed]={}
        for kind,n in variants():
            policy=load_policy(checkpoint(d,kind),device=device)
            if policy.metadata["frozen_hashes_sha256"] != manifest_sha or policy.metadata["data_version"] != root.name:
                raise ValueError(f"{d.name}/{kind}: checkpoint was fitted to a different dataset")
            key=name(kind,n)
            with torch.inference_mode():
                result,traces=score_policy(policy,cases,banks,kind,n,protocol["graph_degree"],split=="test")
            result.update(parameters=int(policy.parameter_count),checkpoint_bytes=checkpoint(d,kind).stat().st_size,
                          field_evaluations_per_read=n or int(kind=="C"))
            results[seed][key]=result
            if split=="test":
                with gzip.open(output/f"trace-{split}-{seed}-{key}.jsonl.gz","wt",encoding="utf-8") as stream:
                    for row in traces:
                        stream.write(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n")
            print(root.name,split,seed,key,round(result["rollout"]["strict_success"],4),flush=True)
    save(output/f"{split}.json",results)
    if split=="validation":
        locked=lock_selection(results,artifacts,root)
        lockfile=output/"validation_selection.json"
        if lockfile.exists() and read(lockfile)!=locked:
            raise ValueError("Existing validation lock differs. Use a distinct experiment directory.")
        save(lockfile,locked)
    return results


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory",type=Path)
    cli.add_argument("--artifacts",type=Path)
    cli.add_argument("--split",choices=("validation","test"),required=True)
    cli.add_argument("--device",default="cpu")
    args=cli.parse_args()
    torch.set_num_threads(read(PROTOCOL)["latency_cpu_threads"])
    evaluate(args.directory,args.artifacts or HERE/"artifacts"/args.directory.name,args.split,args.device)


if __name__=="__main__":
    main()
