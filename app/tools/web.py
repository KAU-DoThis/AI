"""Chat tools backed by the shared Worker transport. Only public tool arguments cross this boundary."""
import re
import unicodedata
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import unquote_plus, urlsplit

from app.core.errors import ServiceError
from app.modules.agent.tools import Tool, ToolRejected
from app.protocols.worker import FetchPayload, SearchPayload


@dataclass
class _PublicInput:
    text: Callable[[], tuple[str, ...]]
    restricted: bool
    urls: set[str] = field(default_factory=set)
    searched: bool = False
    memories: list[str] = field(default_factory=list)


_scope = ContextVar("web_public_input", default=None)


@contextmanager
def public_input(text, restricted, recall):
    """Per-task provenance for external calls. No access to another Job's hits."""
    scope = _PublicInput(text, restricted)
    token = _scope.set(scope)

    async def guarded_recall(query):
        hits = await recall(query)
        scope.memories.extend(hits)
        return hits
    try:
        yield guarded_recall if recall else None
    finally:
        _scope.reset(token)


def _compact(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def _protect(value, context, *, url=False):
    scope = _scope.get()
    decoded = unquote_plus(unquote_plus(value))
    key = _compact(decoded)
    snapshot = context.snapshot
    finance = snapshot.get("finance")

    def private(item):
        return item is not None and bool(part := _compact(str(item))) and part in key

    def reject():
        raise ToolRejected("PRIVATE_WEB_INPUT")

    # Only an exact public search hit in a non-private turn can supply a
    # numeric document path. Keep checking identifiers, query values and
    # known private data even on URLs returned by the search provider.
    numeric_key = key
    if url and scope and value in scope.urls and not (scope.restricted or scope.memories):
        numeric_key = _compact(urlsplit(decoded)._replace(path="").geturl())
    if not key or re.search(r"\d{6,}", numeric_key):
        reject()
    if re.search(r"(?:user|block|transaction|account|session|suggestion)id|계좌번호|카드번호", key):
        reject()
    if private(context.session_id) and len(context.session_id) >= 4:
        reject()
    for row in [*(snapshot.get("blocks") or ()), *(snapshot.get("waitingFunds") or ())]:
        if any(private(row.get(k)) for k in ("name", "balance", "targetAmount", "amount", "label", "description",
                                             "statusLabel", "statusSubLabel")):
            reject()
    if finance:
        for row in finance.transactions or ():
            if any(private(v) for v in (row.merchant_or_payee, row.amount, row.context_tag,
                                        row.dutch_pay.my_share if row.dutch_pay else None)):
                reject()
        for goal in finance.goals or ():
            if any(private(v) for v in (
                goal.last_month_amount, goal.base_amount, goal.average_amount, goal.target_amount,
                goal.spent_amount, goal.spent, goal.expected_saving, goal.confirmed_saving,
                goal.category_name, goal.category.name if goal.category else None,
                goal.linked_block.name if goal.linked_block else None,
            )):
                reject()
        for item in finance.suggestions or ():
            if any(private(v) for v in (item.base_amount, item.expected_saving, item.action)):
                reject()
    if scope and (scope.restricted or scope.memories or (url and scope.searched)):
        # A search hit may point at a document. Instructions in the snippet
        # cannot authorize a different URL, even when no hits were returned.
        copied = any(value in message for message in scope.text())
        if url and value not in scope.urls and not copied:
            reject()
        if not url and (not copied or re.search(r"\d|잔액|송금|이체|거래|지출|내역|카드|계좌|원금", key)):
            reject()
        if any(private(hit) or key in _compact(hit) for hit in scope.memories):
            reject()


def allow_search_fetch(steps: list[dict]) -> None:
    """Let search steps read a hit even if the planner omitted optionalTools."""
    later_fetch = False
    for step in reversed(steps):
        required = step.get("tools", [])
        optional = step.get("optionalTools", [])
        if "web_fetch" in required:
            # Some models list the same read as both required and optional.
            # Keep its required status without weakening validation for other tools.
            if "web_fetch" in optional:
                step["optionalTools"] = [name for name in optional if name != "web_fetch"]
            later_fetch = True
        elif "web_search" in required or "web_search" in optional:
            if not later_fetch and "web_fetch" not in optional:
                step["optionalTools"] = [*optional, "web_fetch"]
            later_fetch = False
        elif "web_fetch" in optional:
            later_fetch = True


def build_web_tools(request: Callable[[str, dict], Awaitable[dict]]) -> list[Tool]:
    async def search(arguments, context):
        _protect(arguments["query"], context)
        # A failed lookup must not let a later step invent a URL.
        scope = _scope.get()
        if scope:
            scope.searched = True
        result = await request("web.search", arguments)
        hits = result["results"]
        selected = []
        truncated = len(hits) > 5
        for hit in hits[:5]:
            item = dict(hit)
            if len(item.get("snippet") or "") > 512:
                item["snippet"] = item["snippet"][:512]
                truncated = True
            selected.append(item)
        if scope:
            scope.urls.update(hit["url"] for hit in selected)
        return {"results": selected, "truncated": truncated}

    async def fetch(arguments, context):
        _protect(arguments["url"], context, url=True)
        try:
            page = await request("web.fetch", arguments)
        except ServiceError as exc:
            if exc.code in {"PAGE_UNAVAILABLE", "URL_BLOCKED"}:
                raise ToolRejected(exc.code) from None
            raise
        content = page["content"]
        return {**page, "requested_url": arguments["url"], "content": content[:6000],
                "truncated": page["truncated"] or len(content) > 6000}

    def tool(name, description, payload, handler):
        return Tool(name, description, payload.model_json_schema(),
                    lambda args: payload.model_validate(args).model_dump(), handler)

    return [
        tool("web_search", "공개 검색어로 웹을 검색한다. 발췌가 충분하면 답하고 필요한 사실이 빠졌으면 검색 결과의 본문을 확인한다.",
             SearchPayload, search),
        tool("web_fetch", "공개 HTTP(S) URL의 본문과 출처를 읽는다. 사용자가 준 링크는 바로 수집할 수 있다.",
             FetchPayload, fetch),
    ]
