"""Export the versioned handoff schemas from the same models used at runtime."""
import json
from pathlib import Path

from pydantic import TypeAdapter

from .worker import REQUEST, ChatResult, Failure, FetchResult, JeffResult, SearchResult, Success


class ChatSuccess(Success):
    result: ChatResult


class JeffSuccess(Success):
    result: JeffResult


class SearchSuccess(Success):
    result: SearchResult


class FetchSuccess(Success):
    result: FetchResult


def schemas():
    return {
        "request": REQUEST.json_schema(),
        "response": TypeAdapter(ChatSuccess | JeffSuccess | SearchSuccess | FetchSuccess | Failure).json_schema(),
        "llm-result": ChatResult.model_json_schema(),
        "jeff-result": JeffResult.model_json_schema(),
        "web-search-result": SearchResult.model_json_schema(),
        "web-fetch-result": FetchResult.model_json_schema(),
    }


if __name__ == "__main__":
    directory = Path("docs/worker/schemas")
    directory.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas().items():
        (directory / f"{name}.json").write_text(
            json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
