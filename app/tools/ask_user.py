"""Collect a user's answer inside the current chat job."""
from collections.abc import Awaitable, Callable

from app.modules.agent.tools import Tool, ToolContext
from app.schemas.jobs import QuestionInput


def build_ask_user_tool(ask: Callable[[str, int, str, dict], Awaitable[dict]]) -> Tool:
    def validate(arguments: dict) -> dict:
        return QuestionInput.model_validate(arguments).model_dump(by_alias=True)

    async def ask_user(arguments: dict, context: ToolContext) -> dict:
        return await ask(context.request_id, context.user_id, context.session_id, arguments)

    def answered(result) -> bool:
        return isinstance(result, dict) and isinstance(result.get("answer"), str) and "interruptedBy" not in result

    return Tool(
        "ask_user",
        "사용자의 추가 답변이 있어야 현재 작업을 계속할 수 있을 때 질문한다. "
        "선택지를 제시하거나 자유 입력을 받을 수 있다. 답변이 도착하면 그 값으로 같은 작업을 이어간다.",
        QuestionInput.model_json_schema(), validate, ask_user,
        reusable_across_inputs=answered,
    )
