"""Apply the v1 cross-split dialogue screen to the new v2 source stories."""
import argparse
from pathlib import Path

from mindmap_fintris.semantic_overlap import compare, document, encode, load_encoder_module
from .evaluate import HERE, digest, read, save


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=HERE.parent/"runs"/"fintris-recall-ko-v2")
    args = cli.parse_args()
    root = args.root
    manifest = read(root/"split_manifest.json")
    sessions, histories, fingerprints = [], [], {}
    for persona in manifest["users"]:
        uid, split = persona["user_id"], persona["split"]
        path = root/"users"/uid/"story.json"
        turns = list(enumerate(read(path)["sessions"], 1))
        fingerprints[uid] = digest(path)
        histories.append(document(uid, split, turns, None))
        sessions.extend(document(uid, split, [turn], turn[0]) for turn in turns)
    engine = load_encoder_module()
    engine.torch.set_num_threads(4)
    snapshot = (Path.home()/".cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B"
                /"snapshots"/engine.REVISION)
    vectors, encoder = encode(engine, sessions + histories, snapshot, root/"cache"/"session_vectors",
                              "bfloat16", 2)
    output = {"stories_sha256": fingerprints, "split_manifest_sha256": digest(root/"split_manifest.json"),
              "encoder": encoder, "users": len(histories), "sessions": len(sessions)}
    for key, docs, vecs in (("sessions", sessions, vectors[:len(sessions)]),
                            ("histories", histories, vectors[len(sessions):])):
        result = compare(docs, vecs)
        close = result.pop("lexically_close_pairs")
        result["cross_split_pairs_ge_0_50_lexical"] = len(close)
        output[key + "_comparison"] = result
        print(key, result["comparisons"], "cross-split pairs,", len(close), "above lexical threshold", flush=True)
    save(root/"session_overlap.json", output)


if __name__ == "__main__":
    main()
