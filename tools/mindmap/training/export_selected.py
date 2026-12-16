"""Save a CPU-loadable checkpoint with the exact validation-selected inference settings."""
import argparse
from pathlib import Path

from .evaluate import HERE, checkpoint, digest, read, read_lock
from .policy import load_policy


def export(data, artifacts):
    decision = read_lock(artifacts,data)
    name = decision["selected"]
    seed = decision["representative_seeds"][name]
    kind = "D" if name.startswith("D") else name
    source = checkpoint(artifacts/f"seed_{seed}",kind)
    policy = load_policy(source,"cpu")
    if kind=="D":
        policy.config["flow_steps"] = int(name[1:])
    output = artifacts/"selected.pt"
    policy.save(output,{**policy.metadata,"selected_variant":name,"source_checkpoint_sha256":digest(source),
                        "selection_sha256":digest(artifacts/"evaluation"/"validation_selection.json"),
                        "inference_graph_degree":read(HERE/"protocol.json")["graph_degree"] if name=="B_graph" else None})
    return output


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("data",type=Path)
    cli.add_argument("--artifacts",type=Path)
    args = cli.parse_args()
    print(export(args.data,args.artifacts or HERE/"artifacts"/args.data.name))
