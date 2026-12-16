"""Offline Qwen3-Embedding-0.6B. All heavy dependencies are optional."""
import hashlib
import struct
from pathlib import Path
from threading import Lock

DEFAULT_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
_QUERY = "Instruct: Retrieve the user's personal memories relevant to the question.\nQuery: "
_VECTOR = struct.Struct("<1024f")


class QwenEncoder:
    name = "qwen3"
    dimension = 1024
    threshold = 0.39

    def __init__(self, model: str = "Qwen/Qwen3-Embedding-0.6B", device: str = "cpu",
                 revision: str = DEFAULT_REVISION, *, trained_precision: bool = False):
        self.trained_precision = trained_precision
        self.model, self.device, self.revision = model, device, revision
        # Version covers pooling, truncation, instruction and binary format as well as weights.
        fingerprint = hashlib.sha256(model.encode()).hexdigest()
        self.version = f"v1-{fingerprint[:16]}-{revision}"
        if trained_precision:
            self.version += "-bf16"
        self._lock = Lock()
        self._model = self._tokenizer = None

    def prepare_mindmap(self, hashes: dict[str, str]) -> None:
        """Only load the exact local snapshot used to train D8."""
        with self._lock:
            if self.revision != DEFAULT_REVISION or not self.trained_precision:
                raise ValueError("Incompatible MindMap encoder")
            path = self._snapshot()
            for name, expected in hashes.items():
                with (path / name).open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError("Incompatible MindMap snapshot")
            if self._model is None:
                self._load()

    def _snapshot(self):
        from huggingface_hub import try_to_load_from_cache

        path = Path(self.model)
        if not path.is_dir():
            config = try_to_load_from_cache(self.model, "config.json", revision=self.revision)
            if not isinstance(config, str):
                raise FileNotFoundError("Local Qwen snapshot missing")
            path = Path(config).parent
        return path

    def _load(self):
        import torch
        from transformers import AutoModel, AutoTokenizer

        device = self.device
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        # Resolve to a local directory first. Some tokenizer versions still check
        # Hub metadata for a model identifier even with local_files_only=True.
        path = self._snapshot()
        options = dict(local_files_only=True, trust_remote_code=False)
        tokenizer = AutoTokenizer.from_pretrained(path, padding_side="left", **options)
        if self.trained_precision:
            options.update(dtype=torch.bfloat16, attn_implementation="sdpa")
        model = AutoModel.from_pretrained(path, use_safetensors=True, **options)
        if model.config.hidden_size != self.dimension:
            raise ValueError("Unexpected Qwen embedding dimension")
        self._model = model.to(device).eval().requires_grad_(False)
        self._tokenizer = tokenizer

    def _encode(self, texts: list[str], *, max_length: int = 512) -> list[list[float]]:
        import torch

        # Serialize the lazy load and inference so concurrent users do not each
        # allocate a model or a full batch of GPU activations.
        with self._lock, torch.inference_mode():
            if self._model is None:
                self._load()
            result = []
            for start in range(0, len(texts), 8):
                batch = self._tokenizer(texts[start:start + 8], padding=True, truncation=True,
                                        max_length=max_length, return_tensors="pt").to(self._model.device)
                # Padding on the left makes the last column the last real token in every row.
                last = self._model(**batch, use_cache=False).last_hidden_state[:, -1].float()
                result.extend(torch.nn.functional.normalize(last, p=2, dim=-1).cpu().tolist())
            return result

    def encode_mindmap(self, texts: list[str]) -> list[list[float]]:
        if not self.trained_precision:
            raise ValueError("Unexpected encoder precision")
        return self._encode(texts, max_length=2048)

    def encode_documents(self, texts: list[str]) -> list[bytes]:
        return [_VECTOR.pack(*row) for row in self._encode(texts)]

    def encode_query(self, text: str) -> list[float]:
        return self._encode([_QUERY + text])[0]

    def similarity(self, query: list[float], data: bytes) -> float:
        return sum(a * b for a, b in zip(query, _VECTOR.unpack(data), strict=True))

    def close(self) -> None:
        with self._lock:
            self._model = self._tokenizer = None
