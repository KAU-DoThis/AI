import asyncio
from contextlib import suppress

from app.agent.chat_manager import AgentManager, ManagerLimits
from app.agent.plans import PlanStore
from app.core.jobs import JobManager
from app.core.model_requests import RequestManager
from app.core.model_requests.transport import create_sqs
from app.core.settings import Settings
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.services.coach_chat import (
    ChatModel, FINTRIS_CHAT_PROMPT, FINTRIS_PLANNER_PROMPT, finalize_chat_execution, summarize_chat_tools,
)
from app.services.handlers import Services
from app.tools.fintris_chat import build_fintris_chat_tools


class Runtime:
    def __init__(self, settings: Settings, sqs_factory=create_sqs):
        self.settings, self.sqs_factory = settings, sqs_factory
        self.jobs = JobManager(settings)
        self.plans = PlanStore(settings)
        self.models = None
        self._maintenance = None
        self.agents = AgentManager(tools=build_fintris_chat_tools(),
                                   limits=ManagerLimits(idle_seconds=settings.chat_idle_seconds),
                                   has_pending=self._chat_pending,
                                   agent_factory=self._agent if settings.llm_requests_url else None,
                                   result_processor=finalize_chat_execution)

    def _chat_pending(self, user_id):
        return any(job.user == user_id and job.type == "coach.chat" and job.status in {"queued", "running"}
                   for job in self.jobs.store.jobs.values())

    def _agent(self):
        settings = self.settings
        model = ChatModel(self.models.request, settings.llm_alias)
        return PlanningAgent(
            SimpleAgent(model.complete, FINTRIS_CHAT_PROMPT), model.decide, FINTRIS_PLANNER_PROMPT,
            max_plan_steps=settings.chat_plan_max_steps, max_model_calls=settings.chat_max_model_calls,
            max_tool_calls=settings.chat_max_tool_calls, summarize_tools=summarize_chat_tools,
        )

    async def start(self):
        s = self.settings
        if s.routes:
            sqs = await asyncio.to_thread(self.sqs_factory, s)
            self.models = RequestManager(sqs, s.routes, s.model_replies_url, capacity=s.max_pending,
                                        timeout=s.model_timeout, wait_seconds=s.sqs_wait_seconds)
            self.models.start()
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
        await self.agents.aclose()
        if self._maintenance:
            self._maintenance.cancel()
            with suppress(asyncio.CancelledError):
                await self._maintenance
        if self.models:
            await self.models.close()
