"""Keep handoff examples executable, including the category-only proposal."""
import json
import re
from pathlib import Path

from app.schemas.classify import ClassifyRequest, ClassifyResponse, InitialClassifyRequest, InitialClassifyResponse
from app.schemas.coach_chat import CoachChatRequest, CoachChatResponse
from app.schemas.coach_room import CoachRoomRequest, CoachRoomResponse
from app.schemas.jobs import ChatAccepted, JobSnapshot, QuestionInteraction, UserAnswer
from app.schemas.messages import GeneratedMessage, MessageGenerationRequest
from app.services.classify import classify, classify_initial
from app.services.messages import MessageGenerationService
from app.agent.chat_session import ChatExecution
from app.modules.agent.contracts import AgentResult
from app.modules.agent.tools import ToolContext, ToolExecutor
from app.services.coach_chat import build_chat_response
from app.tools.fintris_chat import build_fintris_chat_tools

ROOT = Path(__file__).resolve().parents[1] / "docs"
MODELS = [ChatAccepted, JobSnapshot, CoachRoomRequest, CoachRoomResponse, CoachChatRequest, CoachChatResponse,
          ClassifyRequest, ClassifyResponse, InitialClassifyRequest, InitialClassifyResponse,
          MessageGenerationRequest, GeneratedMessage, QuestionInteraction, UserAnswer]


def load_examples(path, before=None):
    source = path.read_text(encoding="utf-8")
    if before:
        source = source.split(before, 1)[0]
    schemas = {model.__name__: model for model in MODELS}
    examples = {}
    blocks = re.findall(r"<!-- schema (\w+) -->\s*```json\n(.*?)\n```", source, re.S)
    assert len(blocks) == source.count("```json") > 0
    for name, block in blocks:
        value = json.loads(block)
        schemas[name].model_validate(value)
        examples.setdefault(name, []).append(value)
    return examples


async def test_handoff_examples(classifier):
    examples = load_examples(ROOT / "integration" / "BACKEND_AI_FINAL_HANDOFF.ko.md")
    assert set(examples) == {model.__name__ for model in MODELS}
    chat = CoachChatRequest.model_validate(examples["CoachChatRequest"][0])
    await check_proposal(chat, examples["CoachChatResponse"][-1])
    batch = ClassifyRequest.model_validate(examples["ClassifyRequest"][0])
    result = ClassifyResponse(results=await classify(classifier, batch.transactions))
    assert result.model_dump(mode="json") == examples["ClassifyResponse"][0]
    initial = InitialClassifyRequest.model_validate(examples["InitialClassifyRequest"][0])
    assert (await classify_initial(classifier, initial.transactions)).model_dump(mode="json") == examples["InitialClassifyResponse"][0]

    async def worker(task, payload):
        return {"structured_output": {"question": "어떤 걸 구매했는지 알려줄래?"}}

    message = MessageGenerationRequest.model_validate(examples["MessageGenerationRequest"][0])
    generated = await MessageGenerationService(worker, "test").generate(message)
    assert generated.model_dump() == examples["GeneratedMessage"][0]


async def test_public_examples():
    examples = load_examples(ROOT / "BACKEND_API_EXAMPLES.md", '<a id="coach">')
    request = CoachChatRequest.model_validate(examples["CoachChatRequest"][0])
    await check_proposal(request, examples["CoachChatResponse"][0])

    async def worker(task, payload):
        return {"structured_output": {"question": "어떤 용도로 보낸 돈이야?"}}

    message = MessageGenerationRequest.model_validate(examples["MessageGenerationRequest"][0])
    generated = await MessageGenerationService(worker, "test").generate(message)
    assert generated.model_dump() == examples["GeneratedMessage"][0]


async def check_proposal(chat, expected):
    context = ToolContext(chat.user_id, chat.session_id, "example", chat.snapshot())
    executor = ToolExecutor(build_fintris_chat_tools(), context)
    args = expected["savingGoalProposal"]
    receipt = await executor.execute("propose_saving_goal", args, input_version=1)
    assert receipt["ok"] and receipt["data"]["savingGoalProposal"] == args
    execution = ChatExecution("example", chat.user_id, chat.session_id, "agent",
                              AgentResult("제안", [], input_version=1), executor.executions(),
                              mood=chat.mood.type if chat.mood else "neutral")
    assert build_chat_response(execution).model_dump(by_alias=True) == expected


async def test_latest_chat_contract():
    examples = load_examples(ROOT / "integration" / "COACH_CHAT_INTEGRATION.ko.md")
    body, = examples["CoachChatRequest"]
    assert json.loads((ROOT.parent / "examples" / "coach_chat_request.json").read_text(encoding="utf-8")) == body
    chat = CoachChatRequest.model_validate(body)
    normal, transfer, saving = examples["CoachChatResponse"]
    assert normal["transfer"] is None and "savingGoalProposal" not in normal
    assert transfer["transfer"]["amount"] == 50000 and "savingGoalProposal" not in transfer
    await check_proposal(chat, saving)
