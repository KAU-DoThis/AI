"""Load one validation-selected checkpoint and search new, time-versioned user banks."""
import argparse
from pathlib import Path

import torch

from mindmap_fintris.compiler import compile_user, memory_snapshot
from .evaluate import HERE, PROTOCOL, adjacency, checkpoint, digest, lines, read, read_lock, run_search, save
from .metrics import score_trajectory


def demo_cases(path):
    for user in read(path)["users"]:
        uid=user["user_id"]
        meta=dict(user_id=uid,persona_id=uid,scenario_family_id=uid,generation_parent_id=uid,split="test",traits={})
        questions=[dict(q,key=q["case"],recent=[],reason="별도 시연의 기대 근거") for q in user["cases"]]
        corpus=compile_user(meta,dict(sessions=user["sessions"],memories=user["memories"],questions=questions))
        memories={m["memory_id"]:m for m in corpus["memories"]}
        turns={m["message_id"]:m for m in corpus["messages"]}
        for case,query,annotation in zip(user["cases"],corpus["queries"],corpus["annotations"]):
            status=memory_snapshot(memories.values(),uid,query["as_of"])
            ids=query["available_memory_ids"]
            cards=[{k:memories[m][k] for k in ("memory_id","text","available_at","event_time","relation")}|
                   {"status":status[m]} for m in ids]
            observable={"query":query["query"],"recent_turns":[],"as_of":query["as_of"],"available_memory_ids":ids,
                        "selected_memory_ids":[],"memories":cards}
            citations={mid:[{"message_id":ref,"text":turns[ref]["text"]} for ref in memories[mid]["source_message_ids"]]
                       for mid in ids}
            yield uid,case["case"],observable,annotation,citations


def main():
    from .encoding import EmbeddingCache
    from .policy import load_policy
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory",type=Path)
    cli.add_argument("--artifacts",type=Path)
    cli.add_argument("--device",default="cpu")
    cli.add_argument("--model",choices=("selected","flow","direct"),default="selected")
    args=cli.parse_args()
    torch.set_num_threads(read(PROTOCOL)["latency_cpu_threads"])
    artifacts=args.artifacts or HERE/"artifacts"/args.directory.name
    decision=read_lock(artifacts,args.directory)
    label={"selected":decision["selected"],"flow":decision["best_flow"],"direct":"C"}[args.model]
    key="D" if label.startswith("D") else label
    steps=int(label[1:]) if key=="D" else None
    seed=decision["representative_seeds"][label]
    path=checkpoint(artifacts/f"seed_{seed}",key)
    exported = artifacts/"selected.pt"
    use_export = args.model=="selected" and exported.exists()
    if use_export:
        path=exported
    before=digest(path)
    policy=load_policy(path,device=args.device)
    if use_export:
        if (policy.metadata["selection_sha256"]!=digest(artifacts/"evaluation"/"validation_selection.json")
                or policy.metadata["selected_variant"]!=label):
            raise ValueError("Exported checkpoint differs from the validation selection")
        steps=None
    source=HERE/"demo_users.json"
    cases=list(demo_cases(source))
    training_users={p["user_id"] for p in lines(args.directory/"personas.jsonl")}
    if any(uid in training_users for uid,*_ in cases):
        raise ValueError("Demo user already exists in the dataset")
    cache=EmbeddingCache(artifacts/"demo_embeddings.sqlite",device=args.device)
    records=[]
    for uid,scenario,obs,annotation,citations in cases:
        bank=cache.encode(obs)
        graph=adjacency(bank) if key=="B_graph" else None
        with torch.inference_mode():
            picks,reason,forced,repeats,trace=run_search(policy,bank,steps,graph,True)
        for step in trace:
            step["source"]=citations.get(step["picked"],[])
            if step["picked"]:
                step["selected_text"]=next(m["text"] for m in obs["memories"] if m["memory_id"]==step["picked"])
        expected=[[{"id":mid,"source":citations[mid]} for mid in group] for group in annotation["sufficient_evidence_sets"]]
        records.append({"user":uid,"case":scenario,"query":obs["query"],"as_of":obs["as_of"],
                        "available_ids":list(bank.ids),"expected":expected,"expected_stop":annotation["empty_stop_reason"],
                        "trace":trace,"score":score_trajectory(annotation,picks,reason,forced,repeats)})
    cache.close()
    if digest(path)!=before:
        raise ValueError("Checkpoint changed during the demonstration")
    result={"checkpoint":str(path),"sha256_before":before,"sha256_after":digest(path),"model":label,"seed":seed,"device":args.device,
            "demo_source_sha256":digest(source),"cases":records}
    filename={"selected":"new_user_demo.json","flow":"new_user_demo_fm.json","direct":"new_user_demo_direct.json"}[args.model]
    save(artifacts/"evaluation"/filename,result)
    for r in records:
        print(f"\n{r['user']} · {r['case']} · {r['query']} · strict={r['score']['strict']}")
        for step in r["trace"]:
            if step["action"] == "READ":
                score = next(value for mid,value in step["ranking_head"] if mid == step["picked"])
                print(f"  READ {step['picked']} ({score:.4f}) {step['selected_text']}")
                for source_turn in step["source"]:
                    print(f"    {source_turn['message_id']} {source_turn['text']}")
            else:
                print(f"  STOP {step['reason']} (p={step['stop_probability']:.4f}, forced={step['forced']})")


if __name__=="__main__":
    main()
