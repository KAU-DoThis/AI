"""Vector, iterative, directly learned and flow-matching retrieval policies."""
from dataclasses import dataclass
import math
from pathlib import Path

import torch
from torch import nn
from torch.nn import functional as F

from .encoding import DIM, ENCODER


REASONS = ("no_useful_memory", "current_context_sufficient", "sufficient_evidence")
FORMAT = "fintris-retrieval-policy-v1"


def unit(x):
    return F.normalize(x, dim=-1)


def initial_vector(query, recent, kind):
    return query if kind == "A" else unit(query + 0.20 * recent)


def iterative_update(query, recent, previous, selected):
    return unit(0.65 * query + 0.15 * recent + 0.25 * previous + 0.55 * selected)


@dataclass
class Step:
    action: str
    stop_reason: str | None
    ranking: list
    next_state: torch.Tensor
    stop_prob: float
    forced: str | None


class RetrievalNetwork(nn.Module):
    """C and D share the ordered context encoder, output head and stopping head."""
    def __init__(self, kind, cfg):
        super().__init__()
        self.kind = kind
        width = cfg["width"]
        self.project = nn.Linear(DIM,width,bias=False)
        self.history_gru = nn.GRUCell(width,width)
        self.context = nn.Sequential(nn.Linear(4*width,width),nn.LayerNorm(width),nn.SiLU())
        extra = 3 if kind == "D" else 0
        self.predict = nn.Sequential(nn.Linear(2*width+extra,width),nn.SiLU(),nn.Linear(width,DIM))
        nn.init.normal_(self.predict[-1].weight,std=0.001)
        nn.init.zeros_(self.predict[-1].bias)
        self.stop_head = nn.Sequential(nn.Linear(width+8,width//2),nn.SiLU(),nn.Linear(width//2,4))

    def encode(self,q,r,current,history,length):
        hidden = q.new_zeros((q.shape[0],self.project.out_features))
        for i in range(history.shape[1]):
            proposed = self.history_gru(self.project(history[:,i]),hidden)
            hidden = torch.where((length>i).unsqueeze(1),proposed,hidden)
        h = self.context(torch.cat([self.project(q),self.project(r),self.project(current),hidden],dim=-1))
        if history.shape[1]:
            last = history[torch.arange(len(q),device=q.device),(length-1).clamp_min(0)]
            last = last * (length>0).unsqueeze(1)
        else:
            last = torch.zeros_like(q)
        anchor = unit(q + 0.20*r + 0.55*last)
        return h, anchor

    def velocity(self,h,current,anchor,position,t):
        when = torch.cat((t,torch.sin(math.pi*t),torch.cos(math.pi*t)),dim=-1)
        residual = self.predict(torch.cat((h,self.project(position),when),dim=-1))
        return anchor-current+residual

    def destination(self,h,current,anchor,flow_steps):
        if self.kind == "C":
            return unit(anchor+self.predict(torch.cat((h,self.project(current)),dim=-1)))
        if isinstance(flow_steps,bool) or not isinstance(flow_steps,int) or flow_steps<1:
            raise ValueError("flow_steps must be a positive integer")
        x = current
        for i in range(flow_steps):
            t = current.new_full((len(current),1),i/flow_steps)
            x = x + self.velocity(h,current,anchor,x,t)/flow_steps
        return unit(x)

    def stop(self,h,q,r,current,memories,available,chosen,length,scores):
        if scores.shape[1]:
            ordered = scores.masked_fill(~available,-1).sort(dim=1,descending=True).values
            first = ordered[:,0]
            second = ordered[:,1] if scores.shape[1]>1 else torch.full_like(first,-1)
            original = torch.einsum("bnd,bd->bn",memories,q)
            original_best = original.masked_fill(~available,-1).amax(dim=1)
            chosen_best = original.masked_fill(~chosen,-1).amax(dim=1)
        else:
            first = second = original_best = chosen_best = q.new_full((len(q),),-1)
        features = torch.stack((first,second,first-second,original_best,chosen_best,
                                (q*r).sum(-1),(q*current).sum(-1),length.float().clamp(max=8)/4),dim=1)
        return self.stop_head(torch.cat((h,features),dim=-1))


class Policy:
    def __init__(self,kind,config,device="cpu"):
        if kind not in {"A","B","C","D"}:
            raise ValueError("unknown policy")
        self.kind, self.config, self.device = kind, dict(config), torch.device(device)
        self.network = RetrievalNetwork(kind,config).to(self.device) if kind in {"C","D"} else None

    @property
    def parameter_count(self):
        return sum(p.numel() for p in self.network.parameters()) if self.network is not None else 0

    def initial(self,bank):
        return initial_vector(bank.query.to(self.device),bank.recent.to(self.device),self.kind)

    def _indices(self,bank,selected):
        index = {mid:i for i,mid in enumerate(bank.ids)}
        if len(set(selected)) != len(selected) or any(mid not in index for mid in selected):
            raise ValueError("selected path must contain distinct, currently visible memories")
        return [index[mid] for mid in selected]

    def teacher_state(self,bank,selected_ids):
        indices = self._indices(bank,selected_ids)
        x = self.initial(bank)
        if not indices or self.kind == "A":
            return x
        if self.kind == "B":
            q,r = bank.query.to(self.device),bank.recent.to(self.device)
            for i in indices:
                x = iterative_update(q,r,x,bank.memories[i].to(self.device))
            return x
        return bank.memories[indices[-1]].to(self.device)

    @torch.inference_mode()
    def step(self,bank,selected_ids,current=None,flow_steps=None):
        indices = self._indices(bank,selected_ids)
        q,r,m = bank.query.to(self.device),bank.recent.to(self.device),bank.memories.to(self.device)
        x = self.teacher_state(bank,selected_ids) if current is None else current.to(self.device)
        if x.shape != q.shape or not torch.isfinite(x).all():
            raise ValueError("invalid current retrieval vector")
        n = len(indices)
        available = torch.ones(len(bank.ids),dtype=torch.bool,device=self.device)
        if indices:
            available[indices] = False
        if self.network is not None:
            length = torch.tensor([n],device=self.device)
            history = m[indices].reshape(1,n,DIM)
            h,anchor = self.network.encode(q[None],r[None],x[None],history,length)
            y = self.network.destination(h,x[None],anchor,self.config["flow_steps"] if flow_steps is None else flow_steps)[0]
            scores = m @ y
            logits = self.network.stop(h,q[None],r[None],x[None],m[None],available[None],
                                       (~available)[None],length,scores[None])[0]
            prob = torch.sigmoid(logits[0]).item()
            reason = REASONS[logits[1:].argmax().item()]
        else:
            y = q if self.kind=="A" else x
            scores = m @ y
            threshold = self.config["next_threshold"] if n else self.config["initial_threshold"]
            top = scores.masked_fill(~available,-1).amax().item() if len(m) else -1
            prob = 1 / (1 + math.exp(12*(top-threshold)))
            if n:
                reason = "sufficient_evidence"
            else:
                reason = "current_context_sufficient" if r.norm()>0 and (q*r).sum().item()>=self.config["recent_threshold"] else "no_useful_memory"
        cpu_scores = scores.cpu().tolist()
        ranking = [(bank.ids[i],cpu_scores[i]) for i in scores.masked_fill(~available,-float("inf")).argsort(descending=True,stable=True).tolist() if bank.ids[i] not in selected_ids]
        forced = "empty_candidates" if not ranking else "max_steps" if n >= self.config["max_steps"] else None
        stop = forced is not None or prob >= self.config.get("stop_threshold",0.5)
        if self.kind=="B" and ranking and not stop:
            y = iterative_update(q,r,x,m[bank.ids.index(ranking[0][0])])
        return Step("STOP" if stop else "READ", (forced or reason) if stop else None,ranking,y,prob,forced)

    def save(self,path,metadata):
        path = Path(path)
        path.parent.mkdir(parents=True,exist_ok=True)
        tmp = path.with_suffix(".tmp")
        torch.save({"format":FORMAT,"kind":self.kind,"config":self.config,
                    "encoder":ENCODER,"metadata":metadata,
                    "weights":self.network.state_dict() if self.network is not None else {}},tmp)
        tmp.replace(path)


def load_policy(path,device="cpu"):
    data = torch.load(path,map_location=device,weights_only=True)
    if data["format"]!=FORMAT or data["encoder"]!=ENCODER:
        raise ValueError("incompatible checkpoint format or text encoder")
    policy = Policy(data["kind"],data["config"],device)
    if policy.network is not None:
        policy.network.load_state_dict(data["weights"])
        policy.network.eval()
    policy.metadata = data["metadata"]
    return policy
