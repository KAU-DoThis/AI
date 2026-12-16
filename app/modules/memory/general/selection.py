"""Project owner-local records into a bounded model context, without additional LLM calls."""
from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from itertools import zip_longest

from .actions import MemorySearch
from .manager import KST, public_record
from .policies import forbidden_memory
from .retrieval import is_current


@lru_cache(maxsize=2)
def _local_tokenizer(path):
    # Never resolve a remote model identifier or run custom tokenizer code.
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(path)
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


def fits_memory(data, settings):
    text = json.dumps(data, ensure_ascii=False)
    if len(text) > settings.general_memory_context_max_chars:
        return False
    path = settings.general_memory_tokenizer_path
    if path:
        size = len(_local_tokenizer(path).encode(text, add_special_tokens=False).ids)
    else:
        # Conservative byte-fallback bound when only the remote Worker has the tokenizer.
        size = len(text.encode("utf8"))
    return size <= settings.general_memory_context_max_tokens


def _interleave(*groups):
    for batch in zip_longest(*groups):
        yield from (item for item in batch if item is not None)


def selection_mode(settings, count):
    mode = settings.memory_selection
    if mode != "dynamic":
        return mode
    if count <= settings.general_memory_small_records:
        return "all"
    if count <= settings.general_memory_medium_records:
        return "medium"
    return "wide"


def project(state, retriever, settings, message, recent, profile):
    """Topics are derived summaries. Carry their titles on children instead of repeating private text."""
    today = datetime.now(KST).date()
    rows = [r for r in state.records.values() if r.kind in {"fact", "plan"} and not forbidden_memory(r.content)
            and not forbidden_memory(r.title or "") and not (r.topic_id and forbidden_memory(state.records[r.topic_id].title or ""))]
    rows.sort(key=lambda r: (r.updated_at, r.created_at, r.id), reverse=True)
    mode = selection_mode(settings, len(rows) + len(profile))
    mem = {}
    for key, value in profile.items():
        if mode != "all" and len(mem.get("userProfile", {})) >= settings.general_memory_auto_limit:
            break
        if forbidden_memory(value):
            continue
        proposal = {**mem.get("userProfile", {}), key: value}
        if fits_memory({"memory": {"userProfile": proposal}}, settings):
            mem["userProfile"] = proposal
    live = [r for r in rows if r.kind == "plan" and is_current(r, today)]
    live_ids = {r.id for r in live}
    by_id = {r.id: r for r in rows}
    recent_rows = rows[:settings.general_memory_recent_candidates]
    hits = []
    if mode == "all":
        candidates = iter(rows)
    else:
        # Retrieve older and closed evidence too. The model sees explicit state and dates.
        query = message[-512:].strip()
        if recent and (len(query) < 36 or len(query.split()) < 6):
            query = (recent[-120:] + " " + query)[-512:]
        hits = retriever.search(state, MemorySearch(query=query or None, limit=20, includePast=True))
        direct = [r for r in hits if r.id in by_id]
        topics = {r.id for r in hits if r.kind == "topic"}
        children = [r for r in rows if r.topic_id in topics]
        if mode == "medium":
            candidates = _interleave(direct, recent_rows, live, children, rows)
        else:
            candidates = _interleave(direct, recent_rows, live, children)
    recent_ids = {r.id for r in recent_rows}
    match_ids = {r.id for r in hits}
    seen = set()
    for r in candidates:
        if r.id in seen:
            continue
        if mode != "all" and len(seen) + len(mem.get("userProfile", {})) >= settings.general_memory_auto_limit:
            break
        field = ("activePlans" if r.id in live_ids else "pastPlans") if r.kind == "plan" else "relevantFacts"
        row = public_record(r, state)
        row["asOf"] = r.updated_at.astimezone(KST).date().isoformat()
        row["current"] = is_current(r, today)
        if r.id in recent_ids:
            row["recent"] = True
        if r.id in match_ids:
            row["retrieved"] = True
        # Do not truncate a sentence into a different claim.
        projected = {**mem, field: [*mem.get(field, []), row]}
        if fits_memory({"memory": projected}, settings):
            mem = projected
            seen.add(r.id)
    return {"memory": mem} if mem else {}
