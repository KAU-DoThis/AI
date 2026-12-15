import asyncio
from contextlib import suppress

from app.agent.chat_manager import AgentManager, ManagerLimits
from app.agent.plans import PlanStore
from app.core.jobs import JobManager
from app.core.jobs.store import TERMINAL
from app.core.model_requests import ModelError, RequestManager
from app.core.model_requests.transport import create_sqs
from app.core.settings import Settings
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.services.coach_chat import (
    ChatModel, FINTRIS_CHAT_PROMPT, FINTRIS_PLANNER_PROMPT, fallback_chat_answer, finalize_chat_execution,
    PROPOSAL_TOOLS, summarize_chat_tools,
)
from app.services.handlers import Services
from app.modules.memory.factory import create_memory
from app.modules.memory.service import MemoryService
from app.tools.ask_user import build_ask_user_tool
from app.tools.fintris_chat import build_fintris_chat_tools
from app.tools.web import build_web_tools


class Runtime:
    def __init__(self, settings: Settings, sqs_factory=create_sqs):
        self.settings, self.sqs_factory = settings, sqs_factory
        self.jobs = JobManager(settings)
        self.plans = PlanStore(settings)
        self.models = None
        self._maintenance = None
        self.agents: AgentManager | None = None
        self.memory: MemoryService | None = None

    def _chat_pending(self, user_id):
        return any(job.user == user_id and job.type == "coach.chat" and job.status not in TERMINAL
                   for job in self.jobs.store.jobs.values())

    def _agent(self):
        settings = self.settings
        model = ChatModel(self.models.request, settings.llm_alias)
        return PlanningAgent(
            SimpleAgent(model.complete, FINTRIS_CHAT_PROMPT), model.decide,
            FINTRIS_PLANNER_PROMPT + (
                "공개 웹 검색과 문서 열람을 지원해. 사용자가 검색을 원하거나 최신 공개 정보, 출처, 링크 확인이 "
                "필요하면 PLAN이야. 날씨, 행사, 운영 시간, 뉴스, 제품 정보 등 주제에 관계없이 적용해. "
                "필수 조건이 빠져도 PLAN이야. 예를 들어 날씨 질문에 지역이 빠졌다면 지역도 확인해야 해. "
                "검색을 금지한 요청은 그 제한을 지켜."
                if settings.search_requests_url else "현재 공개 웹 검색과 문서 열람은 지원하지 않아. 필요하면 한계를 알려 줘."
            ),
            max_plan_steps=settings.chat_plan_max_steps, max_model_calls=settings.chat_max_model_calls,
            max_tool_calls=settings.chat_max_tool_calls, summarize_tools=summarize_chat_tools,
            model_errors=(ModelError,), fallback_answer=fallback_chat_answer,
        )

    async def start(self):
        s = self.settings
        if s.routes:
            sqs = await asyncio.to_thread(self.sqs_factory, s)
            self.models = RequestManager(sqs, s.routes, s.model_replies_url, capacity=s.max_pending,
                                        timeout=s.model_timeout, wait_seconds=s.sqs_wait_seconds)
            self.models.start()
        self.memory = create_memory(s, self.models.request if s.llm_requests_url else None)
        if self.memory:
            await self.memory.start()
        extra_tools = [build_ask_user_tool(self.jobs.ask_user, proposal_tools=PROPOSAL_TOOLS)]
        if s.search_requests_url:
            extra_tools.extend(build_web_tools(self.models.request))
        self.agents = AgentManager(tools=build_fintris_chat_tools(extra_tools),
                                   limits=ManagerLimits(idle_seconds=s.chat_idle_seconds),
                                   has_pending=self._chat_pending,
                                   agent_factory=self._agent if s.llm_requests_url else None,
                                   result_processor=finalize_chat_execution, memory=self.memory)
        Services(self).register()
        await self.agents.start()
        self._maintenance = asyncio.create_task(self._prune(), name="store-retention")

    async def _prune(self):
        while True:
            await asyncio.sleep(min(30, self.settings.job_ttl, self.settings.event_ttl, self.settings.plan_ttl))
            self.jobs.store.prune()
            self.plans.prune()

    async def close(self):
        await self.jobs.close()
        if self.agents:
            await self.agents.aclose()
        if self._maintenance:
            self._maintenance.cancel()
            with suppress(asyncio.CancelledError):
                await self._maintenance
        if self.models:
            await self.models.close()
