"""Keep handoff examples executable, including the dev baseline example."""
import json
import re
from datetime import date
from pathlib import Path

from app.schemas.classify import ClassifyRequest, ClassifyResponse, InitialClassifyRequest, InitialClassifyResponse
from app.schemas.coach_chat import CoachChatRequest, CoachChatResponse
from app.schemas.coach_room import CoachRoomRequest, CoachRoomResponse
from app.schemas.jobs import ChatAccepted, JobSnapshot, QuestionInteraction, UserAnswer
from app.schemas.messages import GeneratedMessage, MessageGenerationRequest
from app.services.classify import classify, classify_initial
from app.services.messages import MessageGenerationService
from app.tools.finance import GoalArguments, propose_saving_goal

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
    chat._today = date(2026, 12, 12)
    expected = examples["CoachChatResponse"][-1]["savingGoalProposal"]
    args = GoalArguments.model_validate({k: expected[k] for k in ("categoryId", "targetAmount", "linkedBlockId")})
    proposal = propose_saving_goal(args, chat.finance_snapshot(), chat.snapshot()["blocks"])
    assert proposal["savingGoalProposal"] == expected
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
    request._today = date(2026, 12, 12)
    args = GoalArguments(categoryId=33, targetAmount=20000, suggestionId=59)
    proposal = propose_saving_goal(args, request.finance_snapshot(), None)
    assert proposal["savingGoalProposal"] == examples["CoachChatResponse"][0]["savingGoalProposal"]

    async def worker(task, payload):
        return {"structured_output": {"question": "어떤 용도로 보낸 돈이야?"}}

    message = MessageGenerationRequest.model_validate(examples["MessageGenerationRequest"][0])
    generated = await MessageGenerationService(worker, "test").generate(message)
    assert generated.model_dump() == examples["GeneratedMessage"][0]
