"""Assign each recent-context answer activity to exactly one supervised split before training."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import combinations

if __package__:
    from .release import dump, read, sha
    from .v2_review import ROOT, digest
else:
    from release import dump, read, sha
    from v2_review import ROOT, digest


def assignment(root):
    manifest=read(root/"split_manifest.json")
    totals=defaultdict(Counter)
    for m in manifest["users"]:
        uid=m["user_id"]
        story=read(root/"users"/uid/"story.json")
        current=[q for q in story["questions"] if q["type"]=="current_context_sufficient"]
        if len(current)!=1:
            raise ValueError(f"{uid}: expected one original recent-context activity")
        totals[current[0]["answer_text"]][m["split"]]+=1
    activities=sorted(totals)
    if len(activities)!=8:
        raise ValueError("expected the eight authored recent-context answer activities")
    best,best_key=None,None
    for val in combinations(activities,2):
        for test in combinations(sorted(set(activities)-set(val)),2):
            split={s:("validation" if s in val else "test" if s in test else "train") for s in activities}
            counts=Counter()
            for text,owner in split.items():
                counts[owner]+=totals[text][owner]
            tie=digest(["v2-context-activity-tie-v1",split])
            key=(-min(counts["validation"],counts["test"]),-sum(counts.values()),tie)
            if best_key is None or key<best_key:
                best_key=key
                best={"activities":split,"expected_retained_counts":dict(counts),"tie_sha256":tie}
    return {"version":manifest["version"],"split_manifest_sha256":sha(root/"split_manifest.json"),
            "source_counts":dict(totals),"rule":"train 4, validation 2, test 2; maximize minimum held-out retained "
            "count, then total retained count, then lexicographically minimize salted SHA-256",**best}


def checked_assignment(root, initialize=False):
    path=root/"context_activity_assignment.json"
    policy=assignment(root)
    if not path.exists() and initialize:
        dump(path,{"utc":datetime.now(timezone.utc).isoformat(),"assignment":policy})
    stored=read(path)
    if stored["assignment"]!=policy:
        raise ValueError("frozen recent-context activity split differs from source-only assignment")
    return stored


def checked_destinations(root, initialize=False):
    manifest=read(root/"split_manifest.json")
    groups=defaultdict(Counter)
    for m in manifest["users"]:
        q=next(q for q in read(root/"users"/m["user_id"]/"story.json")["questions"] if q["key"]=="newsite")
        groups[(q["query"],q["answer_text"])][m["split"]]+=1
    shared={}
    for (query,value),counts in groups.items():
        if len(counts)<2:
            continue
        gid=digest([query,value])
        owner=min(counts,key=lambda s:(-counts[s],digest(["v2-same-destination-v1",gid,s])))
        shared[gid]={"query":query,"destination":value,"source_counts":dict(counts),"owner":owner}
    policy={"version":manifest["version"],"split_manifest_sha256":sha(root/"split_manifest.json"),"groups":shared,
            "rule":"keep most frequent source split for exact query and destination; tie by smallest salted SHA-256"}
    path=root/"destination_assignment.json"
    if not path.exists() and initialize:
        dump(path,{"utc":datetime.now(timezone.utc).isoformat(),"assignment":policy})
    stored=read(path)
    if stored["assignment"]!=policy:
        raise ValueError("frozen destination split differs from source-only assignment")
    return stored


if __name__=="__main__":
    print(checked_assignment(ROOT,initialize=True)["assignment"]["expected_retained_counts"])
    print(len(checked_destinations(ROOT,initialize=True)["assignment"]["groups"]))
