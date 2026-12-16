"""Application-level keyword rankings shared by both database dialects."""
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable

_WORDS = re.compile(r"\d{4}-\d{2}-\d{2}|[^\W_]+")
_PARTICLES = ("에서", "으로", "에게", "부터", "까지", "마다", "은", "는", "이", "가", "을", "를", "의", "에", "로")
_FILLERS = frozenset(
    "나 난 내가 나는 내 저 전 제가 저는 제 사용자 뭐 뭐야 뭐였지 다시 알려줘 해줘 어때 언제 어디 "
    "있어 있어요 있는 있다 한다 기억 기억해 기억나 했지 전에 이전 최근 지금 요즘 오늘 어제 내일 "
    "좋아해 좋아하는 좋아한다고 어떻게 하는 어떤 있지 알려 줘 "
    "the this that a an of to in for and is am are my i me what when user".split()
)


def tokens(text: str) -> list[str]:
    result = []
    for word in _WORDS.findall(unicodedata.normalize("NFKC", text).casefold()):
        if word in _FILLERS:
            continue
        for suffix in _PARTICLES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 2:
                word = word[:-len(suffix)]
                break
        if word not in _FILLERS:
            result.append(word)
    return result


def bm25(query: str, documents: dict[str, str]) -> list[str]:
    """Rank positive matches using BM25 with k1=1.2, b=0.75."""
    terms = set(tokens(query))
    counts = {key: Counter(tokens(document)) for key, document in documents.items()}
    n = len(counts)
    total = sum(doc.total() for doc in counts.values())
    if not total or not terms:
        return []
    average = total / n
    frequency = Counter(term for doc in counts.values() for term in doc.keys() & terms)
    idf = {term: math.log1p((n - df + 0.5) / (df + 0.5)) for term, df in frequency.items()}
    scores = {}
    for key, doc in counts.items():
        common = doc.keys() & terms
        if common:
            norm = 1.2 * (0.25 + 0.75 * doc.total() / average)
            scores[key] = math.fsum(idf[t] * 2.2 * doc[t] / (doc[t] + norm) for t in common)
    return sorted(scores, key=scores.get, reverse=True)


def rrf(*rankings: Iterable[str], k: int = 60) -> dict[str, float]:
    """Each list contributes at most one reciprocal rank per document."""
    scores = Counter()
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), start=1):
            scores[key] += 1 / (k + rank)
    return dict(scores)
