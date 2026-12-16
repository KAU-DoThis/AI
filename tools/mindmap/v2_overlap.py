"""Rank cross-split source episodes and user histories with the pinned local Korean-capable encoder."""
import argparse
import hashlib
from itertools import combinations
import json
from pathlib import Path

if __package__:
    from .review import _Story
    from .semantic_overlap import encode, load_encoder_module, ngrams, jaccard
else:
    from review import _Story
    from semantic_overlap import encode, load_encoder_module, ngrams, jaccard

ROOT = Path(__file__).resolve().parent / "runs" / "fintris-recall-ko-v2"


def rank(documents, vectors):
    sim = (vectors @ vectors.T).tolist()
    pairs = [(sim[i][j],i,j) for i,j in combinations(range(len(documents)),2)
             if documents[i]["split"] != documents[j]["split"]]
    top = []
    for score,i,j in sorted(pairs,reverse=True)[:12]:
        a,b = documents[i],documents[j]
        top.append({"left":a["id"],"right":b["id"],"splits":[a["split"],b["split"]],
                    "cosine":round(score,6),"jaccard_4gram":round(jaccard(ngrams(a["text"]),ngrams(b["text"])),6),
                    "source":[a["text"],b["text"]]})
    return {"comparisons":len(pairs),"top":top}


def run(root, threads, batch):
    manifest = json.loads((root/"split_manifest.json").read_bytes())
    episodes, histories, hashes = [], [], {}
    for meta in manifest["users"]:
        uid = meta["user_id"]
        file = root/"users"/uid/"story.json"
        story = json.loads(file.read_bytes())
        view = _Story(meta,story)
        hashes[uid] = hashlib.sha256(file.read_bytes()).hexdigest()
        core = []
        for q in story["questions"]:
            if q["type"] != "bridge":
                continue
            w = q["witness"]
            texts = [view.cards[w[k]]["text"].replace(w["entity"],"그 대상") for k in ("first","second")]
            episodes.append({"id":f"{uid}/{q['key']}","split":meta["split"],"text":"\n".join(texts)})
            core.extend([w["clue"],w["answer"]])
        histories.append({"id":uid,"split":meta["split"],"text":"\n".join(core)})
    module = load_encoder_module()
    module.torch.set_num_threads(threads)
    model = Path.home()/".cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B"/"snapshots"/module.REVISION
    vecs, provenance = encode(module,episodes+histories,model,root/"cache"/"overlap_vectors","bfloat16",batch)
    result = {"version":manifest["version"],"story_sha256":hashes,"encoder":provenance,
              "description":"원안 전수의 두 출처에서 연결 명칭을 마스킹한 사건 단위와, 상황·결과 본문을 묶은 사용자 단위 비교",
              "episode_pairs":rank(episodes,vecs[:len(episodes)]),"user_pairs":rank(histories,vecs[len(episodes):])}
    target = root/"semantic_overlap.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    tmp.replace(target)
    print("cross-split episode and user comparisons",result["episode_pairs"]["comparisons"],result["user_pairs"]["comparisons"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--threads",type=int,default=4)
    parser.add_argument("--batch",type=int,default=8)
    args=parser.parse_args()
    run(ROOT,args.threads,args.batch)
