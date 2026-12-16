"""Content-keyed caching of the pinned Qwen encoder, independent of labels and splits."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import time

import numpy as np
import torch

from mindmap_fintris.semantic_overlap import CONTROL, load_encoder_module
from mindmap_fintris.compiler import instant


REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
DIM = 1024
QUERY_PREFIX = "Instruct: Retrieve past conversational memories that help answer this user's question.\nQuery: "
STATUS_TEXT = {"corrected":"정정된 과거 사실", "superseded":"대체된 과거 사실",
               "completed":"완료된 계획", "cancelled":"취소된 계획"}
ENCODER = {"model":"Qwen/Qwen3-Embedding-0.6B", "revision":REVISION, "dimension":DIM,
           "snapshot_files":json.loads((CONTROL/"snapshot_hashes.json").read_text("utf-8")),
           "query_prefix":QUERY_PREFIX, "representation":"fintris-utterance-status-v1",
           "dtype":"bfloat16", "pooling":"left padded final token, FP32 unit vector"}


@dataclass
class EncodedInput:
    ids: list
    query: torch.Tensor
    recent: torch.Tensor
    memories: torch.Tensor
    candidate_text_hash: str | None = None


def _candidate_fingerprint(ids,docs):
    return hashlib.sha256(json.dumps(list(zip(ids,docs)),ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def _texts(value):
    data = value.get("input", value)
    candidates = {m["memory_id"]: m for m in data["memories"]}
    ids = data["available_memory_ids"]
    if len(ids) != len(set(ids)) or set(ids) != set(candidates) or len(ids) != len(data["memories"]):
        raise ValueError("candidate IDs must name exactly the visible memory rows")
    cutoff = instant(data["as_of"]) if data.get("as_of") else None
    if cutoff and any(r.get("timestamp") and instant(r["timestamp"])>cutoff for r in data["recent_turns"]):
        raise ValueError("recent turn is beyond the search cutoff")
    recent = "\n".join(("사용자" if r["role"]=="user" else "초불이") + " " + r["text"] for r in data["recent_turns"])
    docs = []
    for mid in ids:
        m = candidates[mid]
        if (m.get("status")=="deleted" or cutoff and m.get("available_at") and instant(m["available_at"])>cutoff):
            raise ValueError("a candidate is unavailable at the search cutoff")
        prefix = STATUS_TEXT.get(m.get("status"))
        docs.append((("[" + prefix + "] ") if prefix else "") + m["text"])
    return ids, QUERY_PREFIX + data["query"], recent, docs


class EmbeddingCache:
    def __init__(self, path, device="cpu", *, batch_size=32, snapshot=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.device = str(device)
        self.batch_size = batch_size
        self.snapshot = Path(snapshot) if snapshot else (Path.home()/".cache/huggingface/hub"/
                           "models--Qwen--Qwen3-Embedding-0.6B"/"snapshots"/REVISION)
        self.db = sqlite3.connect(self.path, timeout=90)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS vectors (k TEXT PRIMARY KEY, v BLOB NOT NULL)")
        self.signature = hashlib.sha256(json.dumps(ENCODER,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        self._present = {}
        self.model = self.tokenizer = self.engine = None
        self.metrics = {"vectors_encoded":0, "encoding_seconds":0.0, "model_load_seconds":0.0}

    def _load(self):
        if self.model is not None:
            return
        start = time.perf_counter()
        engine = load_encoder_module()
        hashes = {f:engine.digest(self.snapshot/f) for f in ENCODER["snapshot_files"]}
        if hashes != ENCODER["snapshot_files"] or engine.REVISION != REVISION:
            raise ValueError("local encoder snapshot differs from the pinned weights/tokenizer")
        self.tokenizer = engine.AutoTokenizer.from_pretrained(self.snapshot,padding_side="left",
                                                            local_files_only=True,trust_remote_code=False)
        self.model = engine.AutoModel.from_pretrained(self.snapshot,dtype=torch.bfloat16,
            attn_implementation="sdpa",local_files_only=True,trust_remote_code=False).to(self.device).eval()
        self.model.requires_grad_(False)
        self.engine = engine
        self.metrics["model_load_seconds"] += time.perf_counter() - start

    def _run(self, texts):
        self._load()
        start = time.perf_counter()
        values, _ = self.engine.embed(texts,self.tokenizer,self.model,self.device)
        if values.shape != (len(texts),DIM) or not torch.isfinite(values).all():
            raise ValueError("invalid encoder output")
        self.metrics["vectors_encoded"] += len(texts)
        self.metrics["encoding_seconds"] += time.perf_counter() - start
        return values

    def _key(self,text):
        return hashlib.sha256((self.signature+"\0"+text).encode()).hexdigest()

    def _lookup(self,text):
        if text in self._present:
            return True
        record = self.db.execute("SELECT v FROM vectors WHERE k=?",(self._key(text),)).fetchone()
        if record is None:
            return False
        array = np.frombuffer(record[0],dtype="<f4")
        if array.shape != (DIM,):
            raise ValueError("corrupt embedding cache")
        self._present[text] = torch.from_numpy(array.copy())
        return True

    def _fill(self,texts):
        missing = sorted((t for t in set(texts) if t and not self._lookup(t)),key=lambda t:(len(t),t))
        for i in range(0,len(missing),self.batch_size):
            batch = missing[i:i+self.batch_size]
            values = self._run(batch)
            with self.db:
                self.db.executemany("INSERT OR IGNORE INTO vectors VALUES (?,?)",(
                    (self._key(t),v.numpy().astype("<f4",copy=False).tobytes()) for t,v in zip(batch,values)))
            for t in batch:
                self._lookup(t)

    def prepare(self,inputs):
        texts = set()
        for row in inputs:
            _, query, recent, docs = _texts(row)
            texts.update([query,recent,*docs])
        self._fill(texts)

    @staticmethod
    def _bank(ids,query,recent,docs,vectors):
        return EncodedInput(list(ids),vectors[query],vectors[recent] if recent else torch.zeros(DIM),
                            torch.stack([vectors[t] for t in docs]) if docs else torch.empty((0,DIM)),
                            _candidate_fingerprint(ids,docs))

    def encode(self,input_dict):
        ids,query,recent,docs = _texts(input_dict)
        self._fill([query,recent,*docs])
        return self._bank(ids,query,recent,docs,self._present)

    def encode_uncached(self,input_dict):
        """Recompute every distinct input text, keeping the encoder loaded and bypassing SQLite."""
        ids,query,recent,docs = _texts(input_dict)
        texts = list(dict.fromkeys(t for t in [query,recent,*docs] if t))
        vectors = {}
        for i in range(0,len(texts),self.batch_size):
            batch = texts[i:i+self.batch_size]
            vectors.update(zip(batch,self._run(batch)))
        return self._bank(ids,query,recent,docs,vectors)

    def encode_query_uncached(self,input_dict,memory_bank):
        """Serve an unseen question and recent context against previously cached candidates."""
        ids,query,recent,docs = _texts(input_dict)
        if list(ids) != memory_bank.ids or _candidate_fingerprint(ids,docs)!=memory_bank.candidate_text_hash:
            raise ValueError("cached candidate IDs, text or time-dependent status changed")
        texts = [query,recent] if recent else [query]
        vectors = self._run(texts)
        return EncodedInput(list(ids),vectors[0],vectors[1] if recent else torch.zeros(DIM),
                            memory_bank.memories,memory_bank.candidate_text_hash)

    def close(self):
        self.db.close()
        self.model = self.tokenizer = self.engine = None


def main():
    from mindmap_fintris.loader import iter_inputs
    p = argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--cache",type=Path,required=True)
    p.add_argument("--device",default="cuda" if torch.cuda.is_available() else "cpu")
    p.add_argument("--splits",nargs="+",choices=["train","validation","test"],default=["train","validation"])
    args = p.parse_args()
    torch.set_num_threads(4)
    cache = EmbeddingCache(args.cache,args.device)
    for split in args.splits:
        start = time.perf_counter()
        cache.prepare(iter_inputs(args.data,split))
        print(split, round(time.perf_counter()-start,3), cache.metrics, flush=True)
    cache.close()


if __name__ == "__main__":
    main()
