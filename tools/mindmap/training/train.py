"""Fit models on train states and select checkpoints using validation states only."""
import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random
import re
import tempfile
import time

import torch
from torch.nn import functional as F

from mindmap_fintris.loader import iter_examples, iter_inputs
from .encoding import DIM, EmbeddingCache
from .policy import Policy, REASONS, initial_vector, load_policy


HERE = Path(__file__).resolve().parent


@dataclass
class Sample:
    bank: object
    selected: list
    positives: list
    reason: int


def samples(data,split,cache):
    banks,states = {},[]
    for row in iter_examples(data,split):
        inp,t = row["input"],row["target"]
        k = (inp["query"],inp["as_of"],tuple(inp["available_memory_ids"]),
             tuple((r["role"],r["text"]) for r in inp["recent_turns"]))
        if k not in banks:
            banks[k] = cache.encode(inp)
        bank = banks[k]
        index = {mid:i for i,mid in enumerate(bank.ids)}
        selected = [index[mid] for mid in inp["selected_memory_ids"]]
        positives = [index[mid] for mid in t["acceptable_next_memory_ids"]]
        reason = -1 if t["action"]=="READ" else REASONS.index(t["stop_reason"])
        if bool(positives)!=(reason==-1) or set(selected)&set(positives):
            raise ValueError("inconsistent positive/selected bank in supervised state")
        states.append(Sample(bank,selected,positives,reason))
    if not states:
        raise ValueError(f"no states in {split}")
    return states


def collate(rows,device):
    b = len(rows)
    n = max(1,max(len(s.bank.ids) for s in rows))
    depth = max(len(s.selected) for s in rows)
    q = torch.stack([s.bank.query for s in rows])
    r = torch.stack([s.bank.recent for s in rows])
    memory = torch.zeros(b,n,DIM)
    history = torch.zeros(b,depth,DIM)
    chosen = torch.zeros(b,n,dtype=torch.bool)
    positive = torch.zeros_like(chosen)
    visible = torch.zeros_like(chosen)
    length = torch.tensor([len(s.selected) for s in rows])
    reasons = torch.tensor([s.reason for s in rows])
    current = initial_vector(q,r,"D")
    for i,s in enumerate(rows):
        count = len(s.bank.ids)
        memory[i,:count] = s.bank.memories
        visible[i,:count] = True
        if s.selected:
            history[i,:len(s.selected)] = s.bank.memories[s.selected]
            current[i] = s.bank.memories[s.selected[-1]]
            chosen[i,s.selected] = True
        positive[i,s.positives] = True
    return tuple(v.to(device) for v in (q,r,current,history,length,memory,visible&~chosen,chosen,positive,reasons))


def forward(net,values,cfg):
    q,r,current,history,length,m,available,chosen,positive,reasons = values
    h,anchor = net.encode(q,r,current,history,length)
    y = net.destination(h,current,anchor,cfg["flow_steps"])
    scores = torch.einsum("bnd,bd->bn",m,y)
    stop = net.stop(h,q,r,current,m,available,chosen,length,scores)
    return h,anchor,scores,stop


def positive_set_loss(scores,available,positives,temperature):
    scaled = scores/temperature
    # Probability assigned to the union of valid alternatives. No valid target is a negative.
    return (scaled.masked_fill(~available,-torch.inf).logsumexp(dim=1) -
            scaled.masked_fill(~positives,-torch.inf).logsumexp(dim=1)).mean()


def losses(net,values,cfg):
    q,r,current,history,length,m,available,chosen,positive,reasons = values
    h,anchor,scores,stop = forward(net,values,cfg)
    read = reasons == -1
    zero = stop.new_zeros(())
    stop_loss = F.binary_cross_entropy_with_logits(stop[:,0],(~read).float())
    if (~read).any():
        stop_loss = stop_loss + cfg["stop_reason_weight"]*F.cross_entropy(stop[~read,1:],reasons[~read])
    retrieval = fm = zero
    if read.any():
        retrieval = positive_set_loss(scores[read],available[read],positive[read],cfg["temperature"])
        if net.kind=="D":
            # Sample a real admissible memory each visit. There is no x1 for a STOP row.
            target = torch.multinomial(positive[read].float(),1)
            x1 = m[read].gather(1,target[:,:,None].expand(-1,1,DIM)).squeeze(1)
            x0 = current[read]
            t = torch.rand((len(x0),1),device=x0.device)
            position = (1-t)*x0+t*x1
            velocity = net.velocity(h[read],x0,anchor[read],position,t)
            fm = (velocity-(x1-x0)).square().sum(dim=1).mean()
    loss = cfg["retrieval_weight"]*retrieval + cfg["fm_weight"]*fm + cfg["stop_weight"]*stop_loss
    return loss,(fm,retrieval,stop_loss)


def summarized(rows,judge):
    right = joint = ranks = read_n = stop_right = reason_right = 0
    confusion = Counter()
    for row in rows:
        stopped, reason = judge(row)
        gold = row["reason"]>=0
        confusion[(stopped,gold)] += 1
        right += stopped==gold
        joint += (stopped and gold) or (not stopped and not gold and row["rank"]==1)
        if gold:
            stop_right += 1
            reason_right += stopped and reason==row["reason"]
        else:
            read_n += 1
            ranks += 1/row["rank"]
    f1s = []
    for flag in (True,False):
        tp = confusion[(flag,flag)]
        if 2*tp+confusion[(flag,not flag)]+confusion[(not flag,flag)]:
            f1s.append(2*tp/(2*tp+confusion[(flag,not flag)]+confusion[(not flag,flag)]))
    joint /= len(rows)
    macro = sum(f1s)/len(f1s)
    mrr = ranks/max(1,read_n)
    return {"states":len(rows),"joint_top1":joint,"read_stop_accuracy":right/len(rows),
            "read_stop_macro_f1":macro,"read_mrr":mrr,"stop_correct_reason":reason_right/max(1,stop_right),
            "selection_score":(joint+macro+mrr)/3}


@torch.inference_mode()
def validation_rows(policy,batches):
    net = policy.network
    net.eval()
    result = []
    for values in batches:
        _,_,_,_,length,m,available,_,pos,reasons = values
        _,_,scores,logits = forward(net,values,policy.config)
        ordered = scores.masked_fill(~available,-torch.inf).argsort(dim=1,descending=True,stable=True)
        rank = (pos.gather(1,ordered).long().argmax(dim=1)+1).tolist()
        for i,(p,z,y,r,n,has) in enumerate(zip(torch.sigmoid(logits[:,0]).tolist(),logits[:,1:].argmax(1).tolist(),
                                            reasons.tolist(),rank,length.tolist(),available.any(1).tolist())):
            result.append({"p":p,"pred_reason":z,"reason":y,"rank":r,
                           "forced":not has or n>=policy.config["max_steps"]})
    return result


def validate_learned(policy,batches):
    rows = validation_rows(policy,batches)
    best = None
    for threshold in policy.config["stop_threshold_grid"]:
        def judge(row):
            return row["forced"] or row["p"]>=threshold, -2 if row["forced"] else row["pred_reason"]
        stats = summarized(rows,judge)
        key = (stats["selection_score"],stats["stop_correct_reason"],-abs(threshold-0.5))
        if best is None or key>best[0]:
            best = key,threshold,stats
    return best[1],best[2]


def baseline_calibration(policy,rows):
    records = []
    for s in rows:
        ids = [s.bank.ids[i] for i in s.selected]
        output = policy.step(s.bank,ids)
        ranking = [key for key,_ in output.ranking]
        rank = min((ranking.index(s.bank.ids[k])+1 for k in s.positives),default=0)
        records.append({"rank":rank,"reason":s.reason,"depth":len(ids),"forced":bool(output.forced),
                        "recent":float(s.bank.query @ s.bank.recent) if s.bank.recent.norm()>0 else -2,
                        "top":output.ranking[0][1] if ranking else -1})
    def judge(row,start,later,recent):
        if row["forced"]:
            return True,-2
        threshold = later if row["depth"] else start
        reason = 2 if row["depth"] else int(row["recent"]>=recent)
        return row["top"]<=threshold,reason
    best = None
    grid = policy.config["baseline_threshold_grid"]
    # The reason threshold cannot change retrieval, READ/STOP, or the selection score.
    for initial in grid:
        for later in grid:
            vals = summarized(records,lambda r:judge(r,initial,later,0.55))
            key = (vals["selection_score"],-abs(initial-0.55)-abs(later-0.65))
            if best is None or key>best[0]:
                best = key,initial,later
    _,initial,later = best
    best_reason = None
    for recent in grid:
        vals = summarized(records,lambda r:judge(r,initial,later,recent))
        key = (vals["stop_correct_reason"],-abs(recent-0.55))
        if best_reason is None or key>best_reason[0]:
            best_reason = key,recent,vals
    _,recent,vals = best_reason
    policy.config.update(initial_threshold=initial,next_threshold=later,recent_threshold=recent)
    return vals


def write_json(path,value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)


def frozen_metadata(data):
    manifest_path = data/"hashes.json"
    frozen = json.loads(manifest_path.read_text("utf-8"))
    names = ("personas.jsonl","messages.jsonl","memories.jsonl","queries.jsonl","annotations.jsonl",
             "states.jsonl","answers.jsonl","split_manifest.json","structural_validation.json")
    for name in names:
        if hashlib.sha256((data/name).read_bytes()).hexdigest()!=frozen["sha256"].get(name):
            raise ValueError(f"changed or unsigned training table: {name}")
    version = json.loads((data/"split_manifest.json").read_text("utf-8"))["version"]
    if version!=frozen["version"] or not json.loads((data/"structural_validation.json").read_text("utf-8"))["passed"]:
        raise ValueError("dataset version or frozen structural validation is invalid")
    return version,hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def _copy_allowed(source,destination,field,allowed,collect=None):
    """Scan gate IDs as bytes; never decode a held-out question, memory, or target row."""
    pattern = re.compile(rb'"'+field.encode()+rb'"\s*:\s*"([^"\\]+)"')
    keys = {v.encode() for v in allowed}
    found = set()
    with source.open("rb") as src, destination.open("wb") as out:
        for line in src:
            if not line.strip():
                continue
            match = pattern.search(line)
            if match is None:
                raise ValueError(f"{source.name}: row has no JSON string {field}")
            if match.group(1) in keys:
                out.write(line)
                if collect:
                    found.add(json.loads(line)[collect])
    return found


def training_slice(data,destination,splits=("train","validation")):
    """Copy allowlisted train or validation rows for label-isolated fitting and selection."""
    splits = set(splits)
    if not splits or not splits <= {"train","validation"}:
        raise ValueError("fit/selection views allow only train and validation")
    destination.mkdir(parents=True,exist_ok=True)
    users = {u["user_id"] for u in json.loads((data/"split_manifest.json").read_bytes())["users"]
             if u["split"] in splits}
    def copy_table(name,field,allowed,collect=None):
        return _copy_allowed(data/(name+".jsonl"),destination/(name+".jsonl"),field,allowed,collect)
    for name in ("personas","messages","memories"):
        copy_table(name,"user_id",users)
    queries = copy_table("queries","user_id",users,"query_id")
    states = copy_table("states","query_id",queries,"state_id")
    copy_table("annotations","query_id",queries)
    copy_table("answers","state_id",states)


def train_one(train,valid,kind,cfg,seed,out,meta,device):
    torch.manual_seed(seed)
    policy = Policy(kind,cfg,device)
    dest = out/f"{kind}.pt"
    if policy.network is None:
        score = baseline_calibration(policy,valid)
        details = {**meta,"validation":score,"stopping":"fixed similarity rule with validation-selected thresholds"}
        policy.save(dest,details)
        return {"parameters":0,"checkpoint":dest.name,"bytes":dest.stat().st_size,"validation":score,
                "selected_config":policy.config,"epochs":[]}
    net = policy.network
    optimizer = torch.optim.AdamW(net.parameters(),lr=cfg["learning_rate"],weight_decay=cfg["weight_decay"])
    size = cfg["batch_size"]
    batches = [collate(valid[i:i+size],device) for i in range(0,len(valid),size)]
    trajectory = []
    best, best_epoch, best_val = None,None,None
    for epoch in range(1,cfg["epochs"]+1):
        net.train()
        perm = torch.randperm(len(train)).tolist()
        totals = [0.0]*4
        for start in range(0,len(perm),size):
            subset = [train[i] for i in perm[start:start+size]]
            values = collate(subset,device)
            loss,loss_parts = losses(net,values,cfg)
            if not torch.isfinite(loss):
                raise ValueError(f"{kind} nonfinite training loss")
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(),2.0)
            optimizer.step()
            for i,val in enumerate((loss,*loss_parts)):
                totals[i] += val.detach().item()*len(subset)
        threshold, validation = validate_learned(policy,batches)
        trajectory.append(dict(epoch=epoch,losses=dict(zip(("combined","fm","retrieval","stop"),
                                      (t/len(train) for t in totals))),validation=validation,stop_threshold=threshold))
        key = (validation["selection_score"],validation["stop_correct_reason"])
        if best is None or key>best:
            best,best_epoch,best_val = key,epoch,validation
            policy.config["stop_threshold"] = threshold
            policy.save(dest,{**meta,"epoch":epoch,"validation":validation,"stopping":"learned binary stop and reason heads"})
    loaded = load_policy(dest,device)
    return {"parameters":loaded.parameter_count,"checkpoint":dest.name,"bytes":dest.stat().st_size,
            "selected_epoch":best_epoch,"selected_config":loaded.config,"validation":best_val,"epochs":trajectory}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",required=True,type=Path)
    p.add_argument("--output",type=Path)
    p.add_argument("--config",type=Path,default=HERE/"config.json")
    p.add_argument("--device",default="cuda" if torch.cuda.is_available() else "cpu")
    p.add_argument("--seeds",nargs="+",type=int)
    p.add_argument("--smoke",action="store_true")
    args = p.parse_args()
    torch.set_num_threads(4)
    cfg = json.loads(args.config.read_text("utf-8"))
    if args.smoke:
        cfg["epochs"] = cfg["smoke_epochs"]
    seeds = args.seeds or (cfg["seeds"][:1] if args.smoke else cfg["seeds"])
    version,manifest_sha = frozen_metadata(args.data)
    out = args.output or HERE/"artifacts"/version
    cache = EmbeddingCache(out/"embeddings.sqlite",args.device)
    with tempfile.TemporaryDirectory(prefix=".fit-",dir=out) as temp:
        view = Path(temp)
        training_slice(args.data,view)
        for split in ("train","validation"):
            cache.prepare(iter_inputs(view,split))
        train,valid = (samples(view,split,cache) for split in ("train","validation"))
    encoding = dict(cache.metrics)
    cache.close()
    if args.device.startswith("cuda"):
        torch.cuda.empty_cache()
    meta = {"data_version":version,"frozen_hashes_sha256":manifest_sha,
            "device":args.device,"torch":str(torch.__version__),"dimensions":DIM,
            "training_states":len(train),"validation_states":len(valid),"splits_used":["train","validation"],
            "checkpoint_selection":"mean of validation joint top-1 action/ID accuracy, action macro-F1, and READ MRR; stop-reason accuracy breaks ties, then earliest epoch"}
    for seed in seeds:
        random.seed(seed)
        folder = out/f"seed_{seed}"
        folder.mkdir(parents=True,exist_ok=True)
        record = {"metadata":dict(**meta,seed=seed),"config":cfg,"embedding_cache_this_run":encoding,"models":{}}
        for kind in "ABCD":
            started = time.perf_counter()
            model = train_one(train,valid,kind,cfg,seed,folder,record["metadata"],args.device)
            model["elapsed_seconds"] = time.perf_counter()-started
            record["models"][kind] = model
            write_json(folder/"training.json",record)
            print(seed,kind,model.get("selected_epoch"),round(model["validation"]["selection_score"],4),flush=True)


if __name__ == "__main__":
    main()
