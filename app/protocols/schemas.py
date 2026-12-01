"""Export the versioned handoff schemas from the same models used at runtime."""
import json
from pathlib import Path

from pydantic import TypeAdapter

from .worker import REQUEST, ChatResult, Failure, JeffResult, Success


class ChatSuccess(Success):
    result: ChatResult


class JeffSuccess(Success):
    result: JeffResult


def schemas():
    return {
        "request": REQUEST.json_schema(),
        "response": TypeAdapter(ChatSuccess | JeffSuccess | Failure).json_schema(),
        "llm-result": ChatResult.model_json_schema(),
        "jeff-result": JeffResult.model_json_schema(),
    }


if __name__ == "__main__":
    directory = Path("docs/worker/schemas")
    directory.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas().items():
        (directory / f"{name}.json").write_text(
            json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
