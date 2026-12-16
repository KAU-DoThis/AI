"""Check that training logs, released weights, locked evaluation and traces describe one run."""
import gzip
import json
import torch

from .evaluate import HERE, digest, lines, read, read_lock, save
from .policy import load_policy


def main():
    project = HERE.parent
    v1 = project/"data"/"fintris-recall-ko-v1"
    v2 = project/"data"/"fintris-recall-ko-v2"
    protocol = read(HERE/"protocol.json")
    if digest(v1/"hashes.json") != protocol["frozen_v1_hash_manifest_sha256"]:
        raise ValueError("v1 release manifest changed")
    verified = {}
    for data in (v1,v2):
        art = HERE/"artifacts"/data.name
        evaluation = art/"evaluation"
        decision = read_lock(art,data)
        seeds = [str(s) for s in read(HERE/"config.json")["seeds"]]
        if data == v1:
            seeds = seeds[:1]
        test = read(evaluation/"test.json")
        val = read(evaluation/"validation.json")
        if set(test) != set(seeds) or set(val)!=set(seeds):
            raise ValueError("seed coverage")
        users = {p["user_id"] for p in lines(data/"personas.jsonl") if p["split"]=="test"}
        qids = {q["query_id"] for q in lines(data/"queries.jsonl") if q["user_id"] in users}
        checks = []
        for seed in seeds:
            folder = art/f"seed_{seed}"
            trained = read(folder/"training.json")
            if set(trained["models"])!=set("ABCD") or trained["metadata"]["splits_used"]!=["train","validation"]:
                raise ValueError(f"incomplete training {folder}")
            for kind in "ABCD":
                p = load_policy(folder/f"{kind}.pt",device="cpu")
                log = trained["models"][kind]
                if p.parameter_count!=log["parameters"] or p.metadata["frozen_hashes_sha256"]!=decision["hash_manifest"]:
                    raise ValueError("policy/log mismatch")
                if kind in "CD" and (len(log["epochs"])!=trained["config"]["epochs"] or
                                      p.metadata["epoch"]!=log["selected_epoch"]):
                    raise ValueError("incomplete learned epochs")
            variants = {"A","B","B_graph","C",*("D"+str(i) for i in protocol["flow_steps"])}
            if set(test[seed])!=variants or set(val[seed])!=variants:
                raise ValueError("missing comparison")
            for kind in sorted(variants):
                path = evaluation/f"trace-test-{seed}-{kind}.jsonl.gz"
                with gzip.open(path,"rt",encoding="utf-8") as stream:
                    rows = [json.loads(line) for line in stream]
                if (len(rows)!=len(qids) or {r["query_id"] for r in rows}!=qids or
                        any(not r["steps"] or r["steps"][0]["selected"]!=[] for r in rows)):
                    raise ValueError(f"incomplete independent rollout {path}")
                checks.append(path)
            checks.extend(folder/f"{kind}.pt" for kind in "ABCD")
            checks.append(folder/"training.json")
        lat = read(evaluation/"latency.json")
        if (lat["validation_lock_sha256"] != digest(evaluation/"validation_selection.json") or
                set(lat["devices"])!={"cpu","cuda"} or
                any(set(v["variants"])!=variants for v in lat["devices"].values())):
            raise ValueError("incomplete timing results")
        if data==v2:
            portable = art/"selected.pt"
            exported = load_policy(portable,device="cpu")
            variant = decision["selected"]
            src = art/f"seed_{decision['representative_seeds'][variant]}"/(exported.kind+".pt")
            original = load_policy(src,device="cpu")
            if (exported.metadata["source_checkpoint_sha256"]!=digest(src)
                    or exported.metadata["selection_sha256"]!=digest(evaluation/"validation_selection.json")
                    or exported.metadata["selected_variant"]!=variant
                    or (variant.startswith("D") and exported.config["flow_steps"]!=int(variant[1:]))):
                raise ValueError("selected inference settings")
            if exported.network is not None and not all(torch.equal(v,original.network.state_dict()[k])
                    for k,v in exported.network.state_dict().items()):
                raise ValueError("exported weights changed")
            checks.append(portable)
            for filename,expected in (("new_user_demo.json",decision["selected"]),("new_user_demo_fm.json",decision["best_flow"]),
                                      ("new_user_demo_direct.json","C")):
                path = evaluation/filename
                demo = read(path)
                kind = "D" if expected.startswith("D") else "B" if expected=="B_graph" else expected
                signature = (digest(portable) if filename=="new_user_demo.json" else
                             decision["checkpoint_sha256"][f"seed_{demo['seed']}/{kind}.pt"])
                if (not demo["sha256_before"]==demo["sha256_after"]==signature or demo["model"]!=expected or
                        demo["demo_source_sha256"]!=digest(HERE/"demo_users.json") or len(demo["cases"])!=8):
                    raise ValueError("inconsistent unseen-user trace")
                checks.append(path)
        checks.extend(evaluation/name for name in ("validation_selection.json","test.json","validation.json","latency.json"))
        verified[data.name]={"manifest_sha256":decision["hash_manifest"],"test_queries":len(qids),"seeds":seeds,
                              "files_sha256":{p.relative_to(art).as_posix():digest(p) for p in checks}}
    files = sorted(p for p in HERE.iterdir() if p.suffix in {".py",".json"})
    save(HERE/"artifacts"/"verified_run.json",{"datasets":verified,"source_sha256":{p.name:digest(p) for p in files}})
    print("Verified frozen releases, checkpoints, logs, every test trajectory, timings and new-user demonstrations.")


if __name__ == "__main__":
    main()
