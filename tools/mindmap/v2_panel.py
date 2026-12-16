"""Prepare supplementary Codex blind review packets with no proposed labels or storyline keys."""
import argparse
from pathlib import Path

from mindmap_fintris.release import dump, read, sha
from mindmap_fintris.review import _Story
from mindmap_fintris.v2_review import ROOT, assess, opaque


def mappings(uid, view, questions):
    cards = opaque(view.cards,uid+"/independent-cards","R")
    prompts = opaque([q["key"] for q in questions],uid+"/independent-queries","Q")
    return cards,prompts


def material(meta, story):
    uid = meta["user_id"]
    view = _Story(meta,story)
    cards,prompts = mappings(uid,view,story["questions"])
    snapshots = {}
    tasks = {}
    for q in story["questions"]:
        at = view.source[q["at"]]["timestamp"]
        if at not in snapshots:
            rows = []
            for m in view.snapshot(at):
                rel = m["relation"]
                rows.append({"id":cards[m["key"]],"text":m["text"],"status":m["status"],"available_at":m["available_at"],
                             "change":[rel["kind"],cards[rel["target"]]] if rel else None})
            snapshots[at]=sorted(rows,key=lambda r:r["id"])
        tasks[prompts[q["key"]]]={"at":at,"question":q["query"],"recent":[[view.source[r]["role"],view.source[r]["text"]]
                                                  for r in q["recent"]]}
    return {"snapshots":snapshots,"questions":dict(sorted(tasks.items()))}


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root",type=Path,default=ROOT)
    cli.add_argument("--users",nargs="+",required=True)
    cli.add_argument("--score",action="store_true")
    args=cli.parse_args()
    people={p["user_id"]:p for p in read(args.root/"split_manifest.json")["users"]}
    out=args.root/"codex_blind"
    for subdir in ("packets","responses","scored"):
        (out/subdir).mkdir(parents=True,exist_ok=True)
    for uid in args.users:
        story=read(args.root/"users"/uid/"story.json")
        packet=out/"packets"/f"{uid}.json"
        if not args.score:
            dump(packet,material(people[uid],story))
            print(packet,flush=True)
            continue
        if read(packet)!=material(people[uid],story):
            raise ValueError("blind packet no longer matches the source")
        response=out/"responses"/f"{uid}.json"
        solutions=read(response)["solutions"]
        view=_Story(people[uid],story)
        cards,prompts=mappings(uid,view,story["questions"])
        ids={alias:k for k,alias in cards.items()}
        if set(solutions)!=set(prompts.values()):
            raise ValueError("missing or extra independent solutions")
        verdicts={}
        for q in story["questions"]:
            bank={m["key"]:m for m in view.snapshot(view.source[q["at"]]["timestamp"])}
            verdicts[q["key"]]=assess(q,solutions[prompts[q["key"]]],ids,bank,view)
        dump(out/"scored"/f"{uid}.json",{"packet_sha256":sha(packet),"response_sha256":sha(response),"questions":verdicts})
        print(uid,sum(v["status"]=="pass" for v in verdicts.values()),"/",len(verdicts))


if __name__=="__main__":
    main()
