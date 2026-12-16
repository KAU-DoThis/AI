"""Chat tools backed by the shared Worker transport."""
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.core.errors import ServiceError
from app.modules.agent.tools import Tool, ToolExecution, ToolRejected
from app.protocols.worker import FetchPayload, SearchPayload


@dataclass
class _WebSources:
    user_texts: Callable[[], tuple[str, ...]]
    urls: set[str] = field(default_factory=set)


_scope: ContextVar[_WebSources | None] = ContextVar("web_sources", default=None)


def reply_sources(receipts: tuple[ToolExecution, ...]) -> list[dict]:
    """Keep references for a follow-up without carrying page content or fetch permissions."""
    sources = {}
    for receipt in reversed(receipts):
        if not receipt.output.get("ok") or receipt.name not in {"web_fetch", "web_search"}:
            continue
        data = receipt.output["data"]
        pages = [data] if receipt.name == "web_fetch" else data["results"]
        for page in pages:
            url = page["url"]
            item = sources.setdefault(url, {"url": url, "read": False})
            if receipt.name == "web_fetch":
                item["read"] = True
            for field in ("title", "source"):
                if page.get(field):
                    item.setdefault(field, page[field][:160])
    return sorted(sources.values(), key=lambda item: not item["read"])[:5]


@contextmanager
def web_sources(user_texts):
    """Keep fetchable links local to this Job, including across follow-ups."""
    token = _scope.set(_WebSources(user_texts))
    try:
        yield
    finally:
        _scope.reset(token)


def build_web_tools(request: Callable[[str, dict], Awaitable[dict]]) -> list[Tool]:
    async def search(arguments, context):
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
        if scope := _scope.get():
            scope.urls.update(hit["url"] for hit in selected)
        return {"results": selected, "truncated": truncated}

    async def fetch(arguments, context):
        # Snippets and page contents cannot authorize additional destinations.
        scope = _scope.get()
        url = arguments["url"]
        if scope is None or (url not in scope.urls and not any(url in text for text in scope.user_texts())):
            raise ToolRejected("URL_BLOCKED")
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
