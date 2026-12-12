import hashlib
import math
import re
import struct
import unicodedata
from collections import Counter


ENCODER_VERSION = 1
_DIMENSIONS = 4096
_COMPONENT = struct.Struct("<Hf")
_WORDS = re.compile(r"[^\W_]+")
_FILLERS = frozenset("나는 저는 난 내가 제가 내 제 뭐 뭐야 뭐였지 알려줘 해줘 다시 이전 전에 기억 기억해 "
                     "기억나 했지 좋아해 좋아하는 좋아한다고 있어 있어요".split())
_PARTICLES = ("에서", "으로", "에게", "부터", "까지", "은", "는", "이", "가", "을", "를", "의", "에", "로")


def vector(text: str) -> dict[int, float]:
    """Hash words and character shingles so Korean words with different endings overlap."""
    words = set()
    for word in _WORDS.findall(unicodedata.normalize("NFKC", text).casefold()):
        if word in _FILLERS:
            continue
        # A small particle normalizer matches e.g. "이름은" to "이름" and "음식을" to "음식이".
        for suffix in _PARTICLES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 2:
                word = word[:-len(suffix)]
                break
        words.add(word)
    features = {("w", word) for word in words}
    for word in words:
        for width in (2, 3):
            features.update(("c", word[i:i + width]) for i in range(len(word) - width + 1))
    weights: Counter[int] = Counter()
    for kind, token in features:
        digest = hashlib.blake2s((kind + token).encode("utf-8"), digest_size=4).digest()
        number = int.from_bytes(digest, "little")
        # Integer accumulation makes sign collisions independent of Python's hash seed.
        weight = 2 if kind == "w" else 1
        weights[number % _DIMENSIONS] += weight if number & (1 << 31) else -weight
    norm = math.sqrt(sum(value * value for value in weights.values()))
    return {i: value / norm for i, value in weights.items() if value} if norm else {}


def encode(text: str) -> bytes:
    components = vector(text)
    return b"".join(_COMPONENT.pack(i, components[i]) for i in sorted(components))


def similarity(query: dict[int, float], encoded: bytes) -> float:
    return sum(query.get(i, 0.0) * weight for i, weight in _COMPONENT.iter_unpack(encoded))
