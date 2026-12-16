"""Inference-only D8 from tools/mindmap/training/policy.py, fintris-recall-ko-v2."""
import hashlib
import math
from pathlib import Path

import torch
from torch import nn
from torch.nn.functional import normalize

CHECKSUM = "778854d67a5177b833470d9c307ccd48d115be744a0bc30be1e0995bc3d40505"
DIM = 1024
REASONS = ("no_useful_memory", "current_context_sufficient", "sufficient_evidence")
PREFIX = "Instruct: Retrieve past conversational memories that help answer this user's question.\nQuery: "


def unit(value):
    return normalize(value, dim=-1)


class FlowRecall(nn.Module):
    """Identical parameters and ordered GRU state, specialized to one owner and one query."""
    def __init__(self, width):
        super().__init__()
        self.project = nn.Linear(DIM, width, bias=False)
        self.history_gru = nn.GRUCell(width, width)
        self.context = nn.Sequential(nn.Linear(4 * width, width), nn.LayerNorm(width), nn.SiLU())
        self.predict = nn.Sequential(nn.Linear(2 * width + 3, width), nn.SiLU(), nn.Linear(width, DIM))
        self.stop_head = nn.Sequential(nn.Linear(width + 8, width // 2), nn.SiLU(), nn.Linear(width // 2, 4))

    @torch.inference_mode()
    def retrieve(self, query, recent, documents, limit):
        device = self.project.weight.device
        q, r = (torch.as_tensor(x, device=device, dtype=torch.float32).reshape(1, DIM) for x in (query, recent))
        memories = torch.as_tensor(documents, dtype=torch.float32, device=device).reshape(-1, DIM)
        if not all(torch.isfinite(x).all() for x in (q, r, memories)):
            raise ValueError("Nonfinite MindMap feature")
        taken = torch.zeros(len(memories), dtype=torch.bool, device=device)
        selected = []
        current = unit(q + 0.20 * r)
        hidden = torch.zeros_like(self.project(q))
        last = torch.zeros_like(q)
        original = memories @ q[0]
        for n in range(min(6, limit)):
            if taken.all():
                return selected, "empty_candidates"
            h = self.context(torch.cat((self.project(q), self.project(r), self.project(current), hidden), -1))
            anchor = unit(q + 0.20 * r + 0.55 * last)
            x = current
            for i in range(8):
                t = q.new_full((1, 1), i / 8)
                when = torch.cat((t, torch.sin(math.pi * t), torch.cos(math.pi * t)), -1)
                velocity = anchor - current + self.predict(torch.cat((h, self.project(x), when), -1))
                x = x + velocity / 8
            current_next = unit(x)
            scores = memories @ current_next[0]
            ordered = scores.masked_fill(taken, -1).sort(descending=True).values
            first = ordered[0]
            second = ordered[1] if len(ordered) > 1 else q.new_tensor(-1)
            features = torch.stack((first, second, first - second, original.masked_fill(taken, -1).amax(),
                                    original.masked_fill(~taken, -1).amax(), (q * r).sum(),
                                    (q * current).sum(), q.new_tensor(n / 4)))
            logits = self.stop_head(torch.cat((h, features[None]), -1))[0]
            if not torch.isfinite(logits).all():
                raise ValueError("Invalid MindMap logits")
            if torch.sigmoid(logits[0]).item() >= 0.35:
                return selected, REASONS[logits[1:].argmax().item()]
            pick = scores.masked_fill(taken, -torch.inf).argmax().item()
            selected.append((pick, scores[pick].item()))
            taken[pick] = True
            last = memories[pick:pick + 1]
            hidden = self.history_gru(self.project(last), hidden)
            current = current_next
        return selected, "max_steps" if limit >= 6 else "recall_limit"


def load(path, device):
    path = Path(path)
    if path.is_dir():
        path = path / "selected.pt"
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != CHECKSUM:
            raise ValueError("MindMap checkpoint integrity failure")
        stream.seek(0)
        ckpt = torch.load(stream, weights_only=True, map_location="cpu")
    meta, cfg, encoder = ckpt["metadata"], ckpt["config"], ckpt["encoder"]
    if (ckpt["format"] != "fintris-retrieval-policy-v1" or ckpt["kind"] != "D"
            or meta["selected_variant"] != "D8" or meta["seed"] != 11 or cfg["width"] != 128
            or cfg["flow_steps"] != 8 or cfg["max_steps"] != 6 or cfg["stop_threshold"] != 0.35
            or encoder["dimension"] != DIM or encoder["query_prefix"] != PREFIX):
        raise ValueError("Unexpected MindMap format")
    model = FlowRecall(cfg["width"])
    model.load_state_dict(ckpt["weights"], strict=True)
    return model.eval().requires_grad_(False).to(device), encoder
