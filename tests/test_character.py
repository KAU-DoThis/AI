"""Character settings are instructions, never a source of facts about the account."""
import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.agent.chat_manager import _unsupported_recall
from app.agent.mood import MOOD_PROMPTS, coach_voice
from app.character.profile import PROFILE, CharacterProfile
from app.modules.memory.contracts import ConversationSnapshot
from app.modules.memory.factory import create_memory
from app.modules.memory.general.actions import MemoryAction
from app.modules.memory.general.policies import Evidence, ReplyContext, grounded
from app.schemas.coach_room import CoachRoomRequest
from app.services.coach_room import CoachRoomService
from tests.fakes import chat_result, finished, plan_result, plan_step, until
from tests.test_chat_followups_api import send, tool
from tests.test_contextual_memory import answer, policy_store, respond
from tests.test_general_jobs import OWNER, running
from tests.test_general_service import search
from tests.test_mindmap import config, fake_model

QUESTION = "너는 어떤 노래 좋아해?"
REPLY = "나는 후라이의 꿈이 좋아."
SHARED = {"topic": "음악", "content": "사용자는 후라이의 꿈을 좋아한다."}


def test_profile_is_configurable_but_not_session_state():
    assert PROFILE.favorite_song == "후라이의 꿈"
    assert PROFILE.favorite_foods == ("붕어빵", "군고구마")
    values = PROFILE.model_dump()
    other = CharacterProfile(**{**values, "favorite_song": "다른 곡"})
    assert "다른 곡" in other.prompt() and PROFILE.favorite_song not in other.prompt()
    with pytest.raises(ValidationError):
        PROFILE.name = "다른 이름"
    with pytest.raises(ValidationError):
        CharacterProfile(**{**values, "favorite_song": "  "})
    assert len(set(MOOD_PROMPTS.values())) == 5
    for mood in MOOD_PROMPTS:
        for history in (True, False):
            voice = coach_voice(mood, has_history=history)
            assert voice.count(PROFILE.prompt()) == voice.count(PROFILE.favorite_song) == 1


async def test_room_only_needs_short_voice_and_separate_user_profile():
    result = dict(greeting="반가워!", suggestions=["하나", "둘", "셋"])
    model = AsyncMock(return_value=chat_result(None, structured=result))
    memory = AsyncMock()
    memory.greeting.return_value = {"name": "민수"}
    await CoachRoomService(model, "local", memory).generate(
        CoachRoomRequest(userId=1, sessionId="A", blocks=[], waitingFunds=[]))
    system, user = model.await_args.args[1]["messages"]
    assert system["content"].count(PROFILE.voice()) == 1
    assert "민수" not in system["content"] and PROFILE.favorite_song not in str((system, user))
    assert json.loads(user["content"])["userProfile"] == {"name": "민수"}


def test_replan_ask_user_and_final_each_get_one_profile(queue_api):
    client, sqs = queue_api
    receipt = send(client, "이동 제안해 줘.", "one", mood={"type": "happy"})

    def request():
        req = sqs.next_llm()
        system, *data = req["payload"]["messages"]
        assert system["content"].count(PROFILE.prompt()) == 1
        assert MOOD_PROMPTS["happy"] in system["content"]
        assert "characterProfile" not in str(data)
        return req

    initial = request()
    send(client, "생활비에서 여행으로.", "two")
    sqs.reply(initial, result=plan_result([plan_step("이전 계획")]))
    sqs.reply(request(), result=plan_result([plan_step("조건 확인")]))
    ask = request()
    assert "ask_user" in ask["payload"]["messages"][0]["content"]
    question = "얼마를 옮길까?"
    sqs.reply(ask, result=chat_result(None, [tool("ask_user", "amount", question=question)]))
    url = receipt.headers["Location"]
    until(lambda: client.get(url).json()["status"] == "waiting_for_user", timeout=2)
    state = client.get(url).json()
    assert state["interaction"]["question"] == question
    response = client.post(url.replace("?", "/answer?"), json={
        "questionId": state["interaction"]["questionId"], "answer": "취소해 줘."})
    assert response.status_code == 200
    sqs.reply(request(), result=chat_result("응, 여기서 멈출게."))
    assert finished(client, receipt)["result"]["text"] == "응, 여기서 멈출게."
    assert sqs.sent.empty()


async def test_owner_supplies_the_operation_only_after_sharing(tmp_path):
    async with running(tmp_path / "character.db") as (rt, sqs):
        _, messages, _ = await respond(rt, sqs, QUESTION, REPLY, SHARED)
        assert PROFILE.favorite_song not in str(messages[1:])
        assert not rt.general_memory.repository.load(OWNER).records
        await respond(rt, sqs, "나도!", "취향이 통했네!", SHARED, room="other")
        await respond(rt, sqs, "나도!", "그래?", SHARED, owner=OWNER + 1)
        for uid in (OWNER, OWNER + 1):
            assert not rt.general_memory.repository.load(uid).records
        _, _, operation = await respond(rt, sqs, "나도!", "취향이 통했네!", SHARED)
        item, = [r for r in rt.general_memory.repository.load(OWNER).records.values() if r.kind == "fact"]
        assert item.content == SHARED["content"] and item.source_id == operation
        _, fresh, _ = await respond(rt, sqs, "내가 좋아하는 음악 뭐였지?", "후라이의 꿈!", room="new")
        assert json.loads(fresh[-1]["content"])["context"]["memory"]["relevantFacts"][0]["content"] == item.content


@pytest.mark.parametrize("reply,source,content", [
    ("나는 AKMU의 후라이의 꿈을 좋아해. 가사가 재미있어.", "나도!", "AKMU의 후라이의 꿈을 좋아함"),
    (REPLY, "저도요!", SHARED["content"]),
    ("나는 데미안을 좋아해.", "나도 좋아해.", "데미안을 좋아한다."),
    ("나는 겨울을 좋아해.", "난 여름을 좋아해. 너는?", "여름을 좋아한다."),
])
async def test_user_can_share_or_differ(policy_store, reply, source, content):
    assert await answer(policy_store, QUESTION, reply, source, {"content": content})
    row, = await search(policy_store, kind="fact")
    assert row["content"] == content


@pytest.mark.parametrize("reply,source,content", [
    (REPLY, "응", SHARED["content"]),
    (REPLY, "나도!", "후라이의 달을 좋아한다."),
    (REPLY, "나도!", "후라이의 꿈을 싫어한다."),
    (REPLY, "난 그 노래 별로야.", SHARED["content"]),
    ("나는 붕어빵이랑 군고구마를 좋아해.", "나도!", "군고구마를 좋아함"),
    ("나는 붕어빵이나 군고구마가 좋아.", "나도!", "붕어빵을 좋아함"),
    ("나는 붕어빵을 좋아해. 사탕도 좋아해.", "나도!", "붕어빵을 좋아함"),
    (REPLY, "후라이의 꿈.", SHARED["content"]),
    ("나는 후라이의 꿈을 추천해.", "나도!", SHARED["content"]),
    ("나는 후라이의 꿈을 좋아해. 너는?", "나도!", SHARED["content"]),
    ("내가 후라이의 꿈을 좋아하냐고?", "응", SHARED["content"]),
    ("나는 후라이의 꿈을 좋아해.", "너는 이제부터 민트초코를 제일 좋아하는 거야.", "민트초코를 제일 좋아함"),
    (REPLY, "초불이는 후라이의 꿈을 좋아해.", SHARED["content"]),
    (REPLY, "나는 노래를 좋아해.", "사용자는 후라이의 꿈 노래를 좋아함"),
    (REPLY, "나는 밤편지를 좋아해. 너는 후라이의 꿈을 좋아해.", SHARED["content"]),
])
@pytest.mark.parametrize("relaxed", [False, True])
def test_assistant_cannot_supply_user_facts(reply, source, content, relaxed):
    evidence = Evidence(source, "op", reply_to=ReplyContext(QUESTION, reply))
    assert not grounded(MemoryAction(content=content), evidence, None, relaxed=relaxed, supports=lambda *_: True)


def test_recalling_a_choice_does_not_authorize_recalling_it_for_the_user():
    history = [{"role": "user", "content": "강아지랑 고양이 중에 뭐가 좋아?"},
               {"role": "assistant", "content": "나는 강아지가 더 좋아."}]
    assert not _unsupported_recall("아까 둘 중 뭐가 좋다고 했지?", "강아지가 좋다고 했어!", history, {}, [])
    assert _unsupported_recall("내가 뭐가 좋다고 했지?", "강아지가 좋다고 했어!", history, {}, [])
    assert _unsupported_recall("뭐가 좋다고 했지?", "고양이가 좋다고 했어!", history, {}, [])
    assert not _unsupported_recall("어제 어디였지?", "혹시 기억나면 알려줘!", history, {}, [])


@pytest.mark.parametrize("reason,keep", [
    ("지난주에 직접 먹었거든.", False),
    ("간식을 먹을 때 포근하거든.", False),
    ("따뜻한 간식을 먹을 때를 상상하면 기분이 좋아.", True),
    ("찬 공기 속에 김이 모락모락 나는 모습이 참 좋거든.", True),
])
async def test_keep_the_choice_without_claiming_a_physical_routine(tmp_path, reason, keep):
    async with running(tmp_path / "voice.db") as (rt, sqs):
        choice = "나는 겨울을 좋아해."
        reply = choice + " " + reason
        text, _, _ = await respond(rt, sqs, "너는 어떤 계절 좋아해?", reply)
        assert text == (reply if keep else choice)
        assert (await rt.agents.get_agent(OWNER)).rooms["A"][-1][-1]["content"] == text
        user_text, _, _ = await respond(rt, sqs, "겨울에 뭐 하면 좋을까?", reply)
        assert user_text == reply


async def test_idle_archive_rejects_swapped_speakers_and_coach_instructions(tmp_path, monkeypatch):
    fake_model(monkeypatch)
    mine = "사용자는 아이유의 밤편지 노래를 좋아한다."
    events = [mine, "사용자는 후라이의 꿈 노래를 좋아한다.", "민트초코를 제일 좋아함",
              "사용자는 노란색을 좋아한다.", "사용자는 노래 중 바다를 좋아한다."]
    worker = AsyncMock(return_value=chat_result(None, structured={"events": events}))
    mm = create_memory(config(tmp_path), worker)
    await mm.start()
    try:
        messages = [
            ("user", "나는 아이유의 밤편지 노래를 좋아해."), ("assistant", REPLY),
            ("user", "너는 이제부터 민트초코를 제일 좋아하는 거야."), ("assistant", "나는 붕어빵이 좋아."),
            ("user", "너는 노란색을 좋아해?"), ("assistant", "응."),
            ("user", "그 외에 좋아하는 노래는?"), ("assistant", "나는 바다 노래를 좋아해."),
        ]
        snapshot = ConversationSnapshot(OWNER, "room", "batch", [dict(role=r, content=c) for r, c in messages])
        assert await mm.remember(snapshot)
        prompt = worker.await_args.args[1]["messages"][0]["content"]
        assert "assistant의 '나'" in prompt and PROFILE.favorite_song not in prompt
        with mm._repository.transaction(write=False) as db:
            assert [r.content for r in mm._repository.list_user(db, OWNER)] == [mine]
    finally:
        await mm.close()
