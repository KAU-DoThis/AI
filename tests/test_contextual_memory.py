"""Cross-Job answers use just the adjacent exchange, never as an extra source."""
import asyncio
import json
from uuid import uuid4

import pytest

from app.agent.chat_manager import ChatExecution, _guard_reply
from app.agent.mood import MOOD_PROMPTS
from app.modules.agent.contracts import AgentResult
from app.modules.memory.coordinator import MemoryCoordinator
from app.modules.memory.factory import create_general_memory
from app.modules.memory.general.policies import ReplyContext
from app.modules.memory.general.service import Outcome, evidence
from tests.fakes import chat_result, plan_result, plan_step
from tests.test_general_jobs import OWNER, running, submit, wait_for
from tests.test_general_service import USER, config, memory, profile, say, search, target
from tests.test_memory_improvement import open_memory

SONG = {"topic": "음악", "content": "사용자는 아이유의 밤편지를 좋아한다."}
FOOD = {"topic": "음식", "content": "사용자는 마라탕을 좋아한다."}
QUIZ = "내가 좋아하는 노래는 뭘까요?"
CONFIRM = "그러면 네가 가장 좋아하는 음식은 마라탕이야?"


async def respond(runtime, sqs, text, reply, *actions, room="A", owner=OWNER):
    key = uuid4().hex
    job = submit(runtime, text, room, user=owner, key=key)
    request = await asyncio.to_thread(sqs.next_llm)
    decision = {"type": "DIRECT", "text": reply, "memoryActions": list(actions)}
    sqs.reply(request, result=chat_result(None, structured=decision))
    await wait_for(job)
    assert sqs.sent.empty()
    return job.result["text"], request["payload"]["messages"], evidence(room, key, text).operation


async def test_quiz_two_jobs_immediate_sqlite_commit_then_new_session(tmp_path):
    async with running(tmp_path / "quiz.db") as (rt, sqs):
        assert rt.memory is None
        await respond(rt, sqs, QUIZ, "무슨 노래야?", SONG)
        service = rt.general_memory
        assert not service.repository.load(OWNER).records
        answer, messages, operation = await respond(
            rt, sqs, "아이유의 밤편지야.", "조용한 밤에 듣기 좋은 곡이지! 기억해 둘게.", SONG)
        assert [m["content"] for m in messages[1:]] == [QUIZ, "무슨 노래야?", "아이유의 밤편지야."]
        assert answer == "조용한 밤에 듣기 좋은 곡이지!"
        user = await rt.agents.get_agent(OWNER)
        assert user.rooms["A"][-1][-1]["content"] == answer
        row, = [r for r in service.repository.load(OWNER).records.values() if r.kind == "fact"]
        assert row.content == SONG["content"] and row.source_id == operation and row.session_id == "A"
        _, fresh, _ = await respond(rt, sqs, "내가 좋아하는 노래 뭐였지?", "아이유의 밤편지!", room="B")
        assert len(fresh) == 2
        assert json.loads(fresh[1]["content"])["context"]["memory"]["relevantFacts"][0]["content"] == row.content
        assert service.repository.load(OWNER).version == 1


async def answer(service, prior, question, text, *actions):
    history = []
    if prior:
        history.append({"role": "user", "content": prior})
    history.append({"role": "assistant", "content": question})
    turn = MemoryCoordinator(service.settings, service).recall_for(USER, "room", history)
    await turn(text)
    source = evidence("room", uuid4().hex, text)
    result = await turn.commit([source], actions, [])
    return result.accepted


@pytest.fixture(params=["classic", "open"])
async def policy_store(tmp_path, request):
    service = create_general_memory(config(tmp_path, general_memory_write_policy=request.param))
    await service.start()
    try:
        yield service
    finally:
        await service.close()


@pytest.mark.parametrize("prior,question,text,action", [
    (QUIZ, "힌트 좀 줘!", "아이유의 밤편지야.", SONG),
    ("", "어떤 음식 좋아해?", "마라탕!", FOOD),
    ("", "어떤 음식 좋아해", "마라탕!", FOOD),
    ("나 요즘 새로운 취미 생겼어.", "뭔데?", "클라이밍.", {"content": "클라이밍을 취미로 시작했다."}),
    ("", "친구 이름이 뭐야?", "지훈이.", {"content": "사용자의 친구 이름은 지훈이다."}),
    ("나 이번에 이사했어.", "어디로 이사했어?", "부산!", {"content": "부산으로 이사했다."}),
    ("나 다음 달에 여행 가려고.", "어디로 갈 생각이야?", "제주도.",
     {"kind": "plan", "title": "제주도 여행", "content": "다음 달에 제주도 여행을 계획하고 있다."}),
    ("", CONFIRM, "응, 맞아.", FOOD),
    ("", "어떤 향이 싫어?", "라벤더.", {"content": "라벤더 향을 싫어한다."}),
    ("", "가장 아끼는 소설은?", "데미안!", {"topic": "소설", "content": "데미안을 좋아한다."}),
    ("", "네 이름이 뭐야?", "지훈이.", profile("지훈")),
    ("", "직업은 뭐야?", "번역가.", profile("번역가", "job")),
])
async def test_adjacent_answer(policy_store, prior, question, text, action):
    assert await answer(policy_store, prior, question, text, action)
    item, = await search(policy_store, kind=action.get("kind", "fact"))
    assert item["content"] == action.get("content", action.get("value"))


@pytest.mark.parametrize("prior,question,text,action", [
    ("", CONFIRM, "아니, 그건 아니야.", FOOD),
    ("", CONFIRM, "응, 맞아.", {"content": "피자를 좋아한다."}),
    ("", CONFIRM, "응, 맞아.", {"content": "마라탕을 싫어한다."}),
    ("", CONFIRM, "잘 모르겠어.", FOOD),
    ("", CONFIRM + " 매운 걸 잘 먹어?", "응!", FOOD),
    ("", "좋아하는 음식이 피자야? 아니면 마라탕이야?", "맞아.", FOOD),
    ("", "어떤 음식 좋아해? 친구는?", "마라탕!", FOOD),
    ("", "넌 마라탕을 좋아해.", "응.", FOOD),
    ("", "마라탕 먹어볼래?", "응, 맞아.", FOOD),
    ("오늘 음식 추천해 줘.", "마라탕 어때?", "마라탕 한번 먹어볼게.", FOOD),
    ("아이유 노래 추천해 줘.", "밤편지 어때?", "한번 들어볼게.", SONG),
    ("", "어떤 음식 좋아해?", "김치찌개!", FOOD),
    ("", "어떤 음식 좋아해?", "마라탕은 싫어해.", FOOD),
    ("", "친구 이름이 뭐야?", "지훈이.", profile("지훈")),
    ("", "친구 이름이 뭐야?", "지훈이.", {"content": "친구 이름은 준호다."}),
    ("내 친구가 좋아하는 음식 맞혀 봐.", "뭔데?", "마라탕!", FOOD),
    ("역할극을 해 보자.", "어디로 이사했어?", "부산!", {"content": "부산으로 이사했다."}),
    ("", "어떤 음식 좋아해?", "마라탕. 이건 기억하지 마.", FOOD),
    ("", "어떤 음식 좋아해?", "마라탕!", {"content": "마라탕을 매주 3번 먹는다."}),
    ("", "어떤 음식 좋아해?", "마라탕!", {**FOOD, "sourceMessageSeq": 2}),
    ("", "어떤 음식 좋아해?", "마라탕!", {**FOOD, "questionId": "fake"}),
    ("", "그러면 기타를 아예 그만둔 거야?", "아니, 학원만 그만둔 거야.", {"content": "기타를 그만뒀다."}),
])
async def test_context_never_substitutes_for_user_evidence(open_memory, prior, question, text, action):
    open_memory._supports = lambda *_: True
    assert not await answer(open_memory, prior, question, text, action)
    assert not open_memory.repository.load(USER).records


async def test_corrections_preserve_scope_and_versions(memory):
    assert not await say(memory, "내 친구는 마라탕을 좋아해.", FOOD)
    assert await say(memory, "서울에 살고 있어.", {"content": "서울에 살고 있다."})
    assert await answer(memory, "", "서울에 살고 있다고 했었나?", "아니, 부산이야.",
                        {"action": "update", "content": "부산에 살고 있다."})
    current, = await search(memory, kind="fact")
    assert "부산" in current["content"]
    assert "서울" in (await search(memory, status="SUPERSEDED"))[0]["content"]
    for item in ("기타 학원에 다닌다.", "기타를 연주한다."):
        assert await say(memory, item, {"content": item, "topic": "음악"})
    rows = await search(memory, kind="fact")
    lesson = next(r for r in rows if "학원" in r["content"])
    playing = next(r for r in rows if "연주" in r["content"])
    args = (memory, "", "그러면 기타를 아예 그만둔 거야?", "아니, 학원만 그만둔 거야.")
    assert not await answer(*args, target(playing, "end"))
    assert await answer(*args, target(lesson, "end"))
    assert (await memory.get(USER, playing["id"])).status == "ACTIVE"


async def test_context_is_bounded_and_cannot_be_reused_on_an_append(memory):
    old = [{"role": "user", "content": QUIZ}, {"role": "assistant", "content": "어떤 노래야?"}]
    history = old + [{"role": "user", "content": "배고파."}, {"role": "assistant", "content": "뭐 먹을까?"}]
    turn = MemoryCoordinator(memory.settings, memory).recall_for(USER, "room", history)
    await turn("아이유의 밤편지야.")
    source = evidence("room", "1", "아이유의 밤편지야.")
    assert not (await turn.commit([source], [SONG], [])).accepted
    assert ReplyContext.from_history(old + [{"role": "assistant", "content": "x" * 513 + "?"}]) is None
    turn = MemoryCoordinator(memory.settings, memory).recall_for(USER, "room", old)
    await turn(source.text)
    messages = [evidence("room", "2", "다른 얘기 하자."), source]
    assert not (await turn.commit(messages, [{**SONG, "sourceMessageSeq": 2}], [])).accepted


async def test_no_context_leak_across_rooms_users_or_skipped_exchanges(tmp_path):
    async with running(tmp_path / "isolation.db") as (rt, sqs):
        await respond(rt, sqs, "퀴즈 할까?", CONFIRM)
        await respond(rt, sqs, "응, 맞아.", "오!", FOOD, room="B")
        await respond(rt, sqs, "응, 맞아.", "오!", FOOD, owner=OWNER + 1)
        await respond(rt, sqs, "이건 기억하지 마.", "알겠어.")
        await respond(rt, sqs, "응, 맞아.", "오!", FOOD)
        for owner in (OWNER, OWNER + 1):
            assert not rt.general_memory.repository.load(owner).records


async def test_deletion_and_cancel_do_not_reconnect_an_older_question(tmp_path):
    async with running(tmp_path / "delete.db") as (rt, sqs):
        await respond(rt, sqs, "음식 얘기 하자.", CONFIRM)
        pending = submit(rt, "응, 맞아.")
        old = await asyncio.to_thread(sqs.next_llm)
        await rt.jobs.cancel(pending)
        await wait_for(pending, "cancelled")
        sqs.reply(old, result=chat_result(None, structured={"type": "DIRECT", "text": "오!", "memoryActions": [FOOD]}))
        await respond(rt, sqs, "응, 맞아.", "응.", FOOD)
        assert not rt.general_memory.repository.load(OWNER).records
        await respond(rt, sqs, "나 마라탕 좋아해.", CONFIRM, FOOD)
        item = next(r for r in rt.general_memory.repository.load(OWNER).records.values() if r.kind == "fact")
        await rt.memory_coordinator.delete(OWNER, item.id)
        await respond(rt, sqs, "응, 맞아.", "응.", FOOD)
        assert not rt.general_memory.repository.load(OWNER).records


def guarded(text, reply, outcome):
    ex = ChatExecution("job", 1, "room", "agent", AgentResult(reply, [{"role": "assistant", "content": reply}]))
    result = _guard_reply(ex, outcome, (text,), context={}).result
    assert result.messages[-1]["content"] == result.message
    return result.message


@pytest.mark.parametrize("reply", ["무슨 일 있었어?", "어떤 노래야?", "혹시 발라드야?", "힌트 좀 줘!",
                                    "피아노 배웠었어?", "응? 피아노 배웠었어?", "그래? 언제 배웠어?",
                                    "피아노 배웠던 거 기억나? 라고 물었는데, 어떤 곡이었어?"])
def test_curiosity_is_not_a_recall_claim(reply):
    assert guarded("나 피아노 배웠던 거 기억나?", reply, Outcome(False)) == reply


def test_explicit_recall_claim_needs_evidence_about_the_right_person():
    reply = "마라탕 좋아한다고 했잖아!"
    ex = ChatExecution("job", 1, "room", "agent", AgentResult(reply, []))
    for subject, supported in [("사용자", True), ("사용자의 친구", False)]:
        fact = {"content": f"{subject}는 마라탕을 좋아한다."}
        context = {"memory": {"relevantFacts": [fact]}}
        out = _guard_reply(ex, Outcome(False), ("내가 좋아하는 음식 뭐였지?",), context=context)
        assert (out.result.message == reply) == supported
    assert "기억나!" not in guarded("나 피아노 배웠던 거 기억나?", "응, 기억나!", Outcome(False))


@pytest.mark.parametrize("accepted", [True, False])
def test_unsolicited_claims_stay_out_of_chat_even_when_accepted(accepted):
    for claim in ("기억해 둘게.", "앞으로 기억할게.", "네 정보에 저장했어.", "다음에도 기억하고 있을게."):
        assert guarded("마라탕!", "얼큰한 국물 좋지! " + claim, Outcome(accepted)) == "얼큰한 국물 좋지!"
        assert "기억" not in guarded("마라탕!", claim, Outcome(accepted))
    assert guarded("이거 기억해 줘.", "기억했어!", Outcome(accepted)).startswith("기억했어") == accepted
    assert guarded("그 얘기 잊어줘.", "지웠어.", Outcome(accepted, deleted=accepted)).startswith("지웠어") == accepted
    assert "지웠어" not in guarded("기억해 줘.", "지웠어.", Outcome(True))
    assert "기억했어" not in guarded("잊어 줘.", "기억했어.", Outcome(True, deleted=True))
    assert "부를게" not in guarded("앞으로 나를 민수라고 불러줘.", "민수라고 부를게.", Outcome(False))


async def test_final_worker_prompts_share_voice_without_duplicate_instructions(tmp_path):
    async with running(tmp_path / "prompts.db") as (rt, sqs):
        job = submit(rt, "내가 말한 별명과 식비 잔액 알려줘.")
        planner = await asyncio.to_thread(sqs.next_llm)
        sqs.reply(planner, result=plan_result([plan_step("확인")]))
        step = await asyncio.to_thread(sqs.next_llm)
        for request in (planner, step):
            system = request["payload"]["messages"][0]["content"]
            assert system.count(MOOD_PROMPTS["neutral"]) == 1
            assert system.count("현재 한국 날짜와 시각") == 1
            assert "기억나지 않는다고" not in system and "모른다고 답해" not in system
            assert ("memoryActions" in system) == (request is planner)
            assert ("save_memory" in system) == (request is step)
        sqs.reply(step, result=chat_result("별명이 뭐야?"))
        await wait_for(job)
