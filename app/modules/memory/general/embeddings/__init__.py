"""Synchronous encoders. Load and run from the memory worker, outside database transactions."""
from typing import Protocol, TypeVar

from ...engines.vector import encoder
from ..retrieval.ranking import tokens
from .qwen import DEFAULT_REVISION, QwenEncoder

__all__ = ["EmbeddingEncoder", "HashingEncoder", "QwenEncoder", "DEFAULT_REVISION"]

Query = TypeVar("Query")


class EmbeddingEncoder(Protocol[Query]):
    name: str
    version: str
    dimension: int
    threshold: float

    def encode_documents(self, texts: list[str]) -> list[bytes]: ...
    def encode_query(self, text: str) -> Query: ...
    def similarity(self, query: Query, data: bytes) -> float: ...
    def close(self) -> None: ...


class HashingEncoder:
    """Preserve the legacy sparse encoding, including its Unicode normalization."""
    name = "hashing"
    version = str(encoder.ENCODER_VERSION)
    dimension = encoder._DIMENSIONS
    threshold = 0.22

    def encode_documents(self, texts: list[str]) -> list[bytes]:
        return [encoder.encode(text) for text in texts]

    def encode_query(self, text: str) -> dict[int, float]:
        # Very frequent conversational words can yield strong accidental
        # matches against unrelated, short Korean records.
        return encoder.vector(" ".join(tokens(text)))

    def similarity(self, query: dict[int, float], data: bytes) -> float:
        return encoder.similarity(query, data)

    def close(self) -> None:
        pass
