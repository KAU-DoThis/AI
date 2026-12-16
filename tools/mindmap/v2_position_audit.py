"""Inspect chronological and exported candidate ordering of unique authored v2 episodes."""
import argparse
import json
from collections import Counter
from pathlib import Path

from compiler import compile_user

HERE = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def measure(root):
    counts = {}
    registered = set()
    for meta in read(root/"split_manifest.json")["users"]:
        uid, fold = meta["user_id"], meta["split"]
        story = read(root/"users"/uid/"story.json")
        raw = {m["key"]:m for m in story["memories"]}
        tables = compile_user(meta,story)
        mid = {m["key"]:row["memory_id"] for m,row in zip(story["memories"],tables["memories"])}
        order = {m["key"]:i for i,m in enumerate(story["memories"])}
        for q,query in zip(story["questions"],tables["queries"]):
            if q["type"] != "bridge":
                continue
            w=q["witness"]
            event = w["episode_id"]
            if event in registered or event not in meta["episode_origins"]:
                raise ValueError(f"duplicate or unknown independent episode: {event}")
            registered.add(event)
            a,b = w["first"],w["second"]
            rival_keys = [b,*w["competing_seconds"]]
            candidates = query["available_memory_ids"]
            position = {k:candidates.index(mid[k]) for k in [a,*rival_keys]}
            def source(k):
                return tuple(map(int,raw[k]["source"][0].split(".")))
            text = query["query"]
            recent = [story["sessions"][int(ref.split(".")[0])-1][int(ref.split(".")[1])-1] for ref in q["recent"]]
            if (len(set(rival_keys)) != 5 or w["clue"] not in text or w["clue"] not in raw[a]["text"]
                or w["entity"] not in raw[a]["text"] or w["entity"] not in raw[b]["text"]
                or any(w["answer"] in s or w["entity"] in s for s in [text,*recent])
                or w["answer"] in raw[a]["text"]
                or [k for k in rival_keys if w["answer"] in raw[k]["text"]] != [b]):
                raise ValueError(f"invalid clue isolation or missing actual competitor {uid} {q['key']}")
            # Count all tied winners fractionally, independent of which item happens to come first.
            def nearest(mapping):
                distances={k:abs(mapping[a]-mapping[k]) for k in rival_keys}
                best=min(distances.values())
                return (1/sum(x==best for x in distances.values()) if distances[b]==best else 0)
            for group in [fold, "all"]:
                slot=counts.setdefault(group, {"counts":Counter(),"users":set(),"roots":set(),"histogram":Counter()})
                metrics=slot["counts"]
                slot["users"].add(uid)
                slot["roots"].add(meta["scenario_family_id"])
                metrics["episodes"]+=1
                metrics["second_earlier_source"]+=source(b)<source(a)
                metrics["second_earlier_uuid_rank"]+=position[b]<position[a]
                metrics["same_source_session"]+=source(a)[0] == source(b)[0]
                metrics["nearest_chronological_among_five"]+=nearest(order)
                metrics["nearest_uuid_rank_among_five"]+=nearest(position)
                metrics["first_chronological_among_five"]+=source(b)==min(source(k) for k in rival_keys)
                metrics["first_uuid_rank_among_five"]+=position[b]==min(position[k] for k in rival_keys)
                slot["histogram"][str(sorted(rival_keys,key=position.__getitem__).index(b)+1)]+=1
    out={}
    for split,slot in counts.items():
        metrics=slot["counts"]
        n=metrics["episodes"]
        out[split]={"independent_episodes":n,"users":len(slot["users"]),"distinct_story_roots":len(slot["roots"]),
                    "events":{k:round(v,6) for k,v in metrics.items() if k!="episodes"},
                    "rates":{k:round(v/n,6) for k,v in metrics.items() if k!="episodes"},
                    "second_rank_among_five_by_exported_id":dict(sorted(slot["histogram"].items()))}
    return out


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path,default=HERE/"runs"/"fintris-recall-ko-v2")
    p.add_argument("--write",action="store_true")
    args=p.parse_args()
    out=measure(args.root)
    result=json.dumps(out,ensure_ascii=False,indent=2)+"\n"
    if args.write:
        (args.root/"bridge_position_audit.json").write_text(result,encoding="utf-8")
    print(result)
