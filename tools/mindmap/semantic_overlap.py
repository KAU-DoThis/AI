"""Compare session and whole-history embeddings across the preassigned splits, offline."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import unicodedata


HERE = Path(__file__).resolve().parent
CONTROL = HERE.parent / "mindmap_mvp" / "pretrained_control"


def load_encoder_module():
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("existing_qwen_control", CONTROL / "run.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ngrams(text):
    norm = unicodedata.normalize("NFKC", text).lower()
    norm = re.sub(r"\d+", "#", norm)
    norm = re.sub(r"[^a-z가-힣0-9#]+", "", norm)
    return {norm[i:i+4] for i in range(len(norm) - 3)}


def jaccard(a, b):
    return len(a & b) / max(len(a | b), 1)


def document(user, split, sessions, number):
    lines = []
    quotes = []
    for si, turns in sessions:
        for ti, text in enumerate(turns, 1):
            lines.append(("사용자" if ti % 2 else "초불이") + " " + text)
            if ti % 2:
                quotes.append((f"{si}.{ti}", text))
    return {"id": f"{user}/{number}" if number else user, "uid": user, "split": split,
            "text": "\n".join(lines), "grams": ngrams(" ".join(t for _, t in quotes)), "quotes": quotes}


def compare(docs, vectors, same_split=False):
    similarities = (vectors @ vectors.T).tolist()
    pairs = []
    for i, a in enumerate(docs):
        for j in range(i + 1, len(docs)):
            b = docs[j]
            if a["uid"] == b["uid"] or (a["split"] == b["split"]) != same_split:
                continue
            lex = jaccard(a["grams"], b["grams"])
            pairs.append((i, j, round(similarities[i][j], 6), round(lex, 6)))

    def describe(pair):
        i, j, sim, lex = pair
        a, b = docs[i], docs[j]
        left = [(ref, t, ngrams(t)) for ref, t in a["quotes"]]
        right = [(ref, t, ngrams(t)) for ref, t in b["quotes"]]
        score, x, y = max((jaccard(l[2], r[2]), l[:2], r[:2]) for l in left for r in right)
        return {"ids": [a["id"], b["id"]], "splits": [a["split"], b["split"]],
                "cosine": sim, "user_text_4gram_jaccard": lex,
                "first_user_turns": [a["quotes"][0], b["quotes"][0]],
                "closest_user_turns_by_4gram": [x, y], "closest_turn_jaccard": round(score, 6)}

    order = sorted(pairs, key=lambda r: (-r[2], -r[3], r[0], r[1]))
    lexical = sorted(pairs, key=lambda r: (-r[3], -r[2], r[0], r[1]))
    return {"comparisons": len(pairs), "top_cosine": list(map(describe, order[:8])),
            "top_lexical": list(map(describe, lexical[:5])),
            "lexically_close_pairs": [describe(p) for p in lexical if p[3] >= 0.50]}


def encode(module, docs, snapshot, cache, dtype, batch_size):
    import numpy as np
    import torch
    import transformers
    expected = json.loads((CONTROL / "snapshot_hashes.json").read_text(encoding="utf-8"))
    hashes = {name: module.digest(snapshot / name) for name in expected}
    if hashes != expected:
        raise ValueError("encoder snapshot differs from the six pinned artifact hashes")
    metadata = {"model": "Qwen/Qwen3-Embedding-0.6B", "revision": module.REVISION,
                "snapshot_sha256": hashes, "encoder_source_sha256": module.digest(CONTROL / "run.py"),
                "torch": str(torch.__version__), "transformers": transformers.__version__, "device": "cpu",
                "dtype": dtype, "pooling": "last token, left padding; FP32 L2-normalization",
                "inputs": "speaker-prefixed session or full history; no query instruction; no truncation"}
    signature = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
    cache.mkdir(parents=True, exist_ok=True)
    paths = [cache / (sha(signature + "\n" + doc["text"]) + ".npy") for doc in docs]
    missing = [idx for idx, path in enumerate(paths) if not path.is_file()]
    if missing:
        tokenizer = module.AutoTokenizer.from_pretrained(snapshot, padding_side="left", local_files_only=True,
                                                         trust_remote_code=False)
        model = module.AutoModel.from_pretrained(snapshot, dtype=getattr(torch, dtype), attn_implementation="sdpa",
                                                 local_files_only=True, trust_remote_code=False).eval()
        # Length grouping limits padding overhead in the original embed() implementation on CPU.
        missing.sort(key=lambda idx: len(docs[idx]["text"]))
        for start in range(0, len(missing), batch_size):
            batch = missing[start:start + batch_size]
            vecs, _ = module.embed([docs[idx]["text"] for idx in batch], tokenizer, model, "cpu")
            for idx, vec in zip(batch, vecs):
                tmp = paths[idx].with_suffix(f".{os.getpid()}.tmp")
                with tmp.open("wb") as f:
                    np.save(f, vec.numpy(), allow_pickle=False)
                os.replace(tmp, paths[idx])
    return torch.from_numpy(np.stack([np.load(p, allow_pickle=False) for p in paths])), metadata


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", type=Path, default=HERE / "config.json")
    cli.add_argument("--pilot", action="store_true")
    cli.add_argument("--snapshot", type=Path)
    cli.add_argument("--threads", type=int, default=4)
    cli.add_argument("--batch-size", type=int, default=2)
    cli.add_argument("--dtype", choices=["float32", "bfloat16"], default="bfloat16")
    args = cli.parse_args()
    if min(args.threads, args.batch_size) < 1:
        cli.error("threads and batch size must be positive")
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    root = HERE / "runs" / cfg["version"]
    users = json.loads((root / "split_manifest.json").read_text(encoding="utf-8"))["users"]
    if args.pilot:
        users = users[:cfg["pilot_users"]]
    sessions, histories, checksums = [], [], {}
    for user in users:
        uid, split = user["user_id"], user["split"]
        path = root / "users" / uid / "dialogue.json"
        turns = list(enumerate(json.loads(path.read_text(encoding="utf-8")), 1))
        checksums[uid] = hashlib.sha256(path.read_bytes()).hexdigest()
        sessions.extend(document(uid, split, [t], t[0]) for t in turns)
        histories.append(document(uid, split, turns, None))
    module = load_encoder_module()
    module.torch.set_num_threads(args.threads)
    snapshot = args.snapshot or (Path.home() / ".cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B"
                                 / "snapshots" / module.REVISION)
    vecs, provenance = encode(module, sessions + histories, snapshot, root / "cache" / "overlap_vectors",
                              args.dtype, args.batch_size)
    sv, hv = vecs[:len(sessions)], vecs[len(sessions):]
    report = {"version": cfg["version"], "pilot": args.pilot, "encoder": provenance,
              "source_dialogue_sha256": checksums, "users": len(users), "sessions": len(sessions),
              "session_pairs": compare(sessions, sv), "history_pairs": compare(histories, hv),
              "lexical_method": "Jaccard on user utterance character 4-grams; NFKC, punctuation/space removal, digit masking",
              "purpose": "분할이 다른 모든 사용자·세션 쌍의 유사도 순위와 원문. 코사인 단독으로 중복 판정하거나 제외하지 않는다."}
    if args.pilot and len({u["split"] for u in users}) == 1:
        report["pilot_same_split_only"] = {"session_pairs": compare(sessions, sv, True),
                                           "history_pairs": compare(histories, hv, True)}
    output = root / ("semantic_overlap.pilot.json" if args.pilot else "semantic_overlap.json")
    tmp = output.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, output)
    print(f"{output.name}: {len(users)} users, {len(sessions)} sessions; "
          f"{report['history_pairs']['comparisons']} history and {report['session_pairs']['comparisons']} session cross-split pairs")


if __name__ == "__main__":
    main()
