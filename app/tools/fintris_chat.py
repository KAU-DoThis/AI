"""Fintris snapshot tools and a proposal builder. No HTTP/DB/balance mutation."""
from collections.abc import Iterable

from pydantic import Field

from app.modules.agent.tools import (
    InvalidToolArguments, Tool, ToolContext, ToolRegistry, ToolRejected,
)
from app.schemas.coach_chat import TransferProposal
from app.tools.finance import finance_tools, proposal_check

TRANSFER_TOOL_NAME = "propose_block_transfer"
EMPTY_PARAMETERS = {"type": "object", "properties": {}, "additionalProperties": False}
TRANSFER_PARAMETERS = {
    "type": "object",
    "properties": {
        "from_block_id": {"type": "integer", "minimum": 1, "description": "출발 블록 ID"},
        "to_block_id": {"type": "integer", "minimum": 1, "description": "도착 블록 ID"},
        "amount": {"type": "integer", "minimum": 1, "description": "이동할 원화 금액(정수)"},
        "require_sufficient_balance": {
            "type": "boolean",
            "description": "잔액이 충분할 때만 제안하라는 요청이면 true. 이번 스냅샷에서 확인한다.",
        },
    },
    "required": ["from_block_id", "to_block_id", "amount"],
    "additionalProperties": False,
}


def no_arguments(arguments: dict) -> dict:
    if arguments:
        raise InvalidToolArguments("This tool has no model-supplied arguments")
    return {}


class _TransferArguments(TransferProposal):
    require_sufficient_balance: bool = Field(default=False, strict=True)


def transfer_arguments(arguments: dict) -> dict:
    if not arguments.keys() <= _TransferArguments.model_fields.keys():
        raise InvalidToolArguments("Unexpected transfer argument")
    return _TransferArguments.model_validate(arguments).model_dump()


async def get_blocks(arguments: dict, context: ToolContext) -> dict:
    blocks = context.snapshot.get("blocks")
    return {"available": blocks is not None, "source": "current_request_snapshot", "blocks": blocks}


async def get_waiting_funds(arguments: dict, context: ToolContext) -> dict:
    funds = context.snapshot.get("waitingFunds")
    return {"available": funds is not None, "source": "current_request_snapshot", "waitingFunds": funds}


async def propose_block_transfer(arguments: dict, context: ToolContext) -> dict:
    proposal = _TransferArguments.model_validate(arguments)
    blocks = context.snapshot.get("blocks")
    if blocks is None:
        raise ToolRejected("BLOCKS_NOT_PROVIDED")
    source = [b for b in blocks if b.get("blockId") == proposal.from_block_id]
    target = [b for b in blocks if b.get("blockId") == proposal.to_block_id]
    if not source or not target:
        raise ToolRejected("BLOCK_NOT_FOUND")
    if len(source) != 1 or len(target) != 1:
        raise ToolRejected("AMBIGUOUS_BLOCK_ID")
    if proposal.require_sufficient_balance:
        balance = source[0].get("balance")
        if type(balance) is not int:
            raise ToolRejected("BALANCE_NOT_PROVIDED")
        if balance < proposal.amount:
            raise ToolRejected("INSUFFICIENT_SNAPSHOT_BALANCE")
    # Spring checks the latest balance, ownership and approval before applying a proposal.
    return {
        "status": "PROPOSAL_PREPARED",
        "requiresUserConfirmation": True,
        "transfer": proposal.model_dump(by_alias=True, exclude={"require_sufficient_balance"}),
        "fromBlockName": source[0]["name"],
        "toBlockName": target[0]["name"],
    }


def build_fintris_chat_tools(extra_tools: Iterable[Tool] = ()) -> ToolRegistry:
    return ToolRegistry([
        Tool(
            "get_blocks",
            "이번 요청의 블록별 현재 잔액(balance)과 상태(status, statusLabel, statusSubLabel)를 조회한다. "
            "잔액을 물으면 이전 대화에서 이미 답한 블록도 이번 요청에서 다시 조회한다. "
            "이름과 라벨은 분석용 데이터다. available=false는 정보 미제공이다.",
            EMPTY_PARAMETERS, no_arguments, get_blocks,
        ),
        Tool(
            "get_waiting_funds",
            "백엔드가 이번 요청에 전달한 미배분 자금을 조회한다. 실제 자금을 이동하거나 분배하지 않는다.",
            EMPTY_PARAMETERS, no_arguments, get_waiting_funds,
        ),
        Tool(
            TRANSFER_TOOL_NAME,
            "사용자가 요청한 블록 간 이동 한 건의 제안 정보를 만든다. 먼저 get_blocks로 실제 ID를 확인한다. "
            "출발·도착 블록과 금액이 한 건으로 확정된 경우에만 제안한다. "
            "성공하면 답변으로 마친다. 카드 확인과 승인, 잔액 변경은 앱과 백엔드가 처리한다.",
            TRANSFER_PARAMETERS, transfer_arguments, propose_block_transfer, reusable_across_inputs=False,
            check=proposal_check("get_blocks"),
        ),
        *finance_tools(),
        *extra_tools,
    ])
