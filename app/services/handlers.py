import asyncio
from contextvars import ContextVar

from app.agent.progress import Progress
from app.schemas.classify import ClassifyResponse
from app.services import classify
from app.services.coach_chat import build_chat_response
from app.services.coach_room import CoachRoomService


class Services:
    def __init__(self, runtime):
        self.runtime = runtime
        self.current_progress = ContextVar("service_progress")
        self.classifier = classify.build_classifier(runtime.settings, self.request)
        self.room = CoachRoomService(self.request, runtime.settings.llm_alias)

    async def request(self, task, payload, timeout=None):
        progress = self.current_progress.get()
        progress.model("request")
        try:
            result = await self.runtime.models.request(task, payload, timeout)
        except Exception:
            progress.model("failed")
            raise
        progress.model("response")
        return result

    def bind(self, service):
        async def handle(context, body):
            progress = Progress(context, self.runtime.plans)
            token = self.current_progress.set(progress)
            outcome = None
            try:
                progress.activity("working")
                result = await service(body, progress)
                return result.model_dump(by_alias=True, mode="json")
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception:
                outcome = "failed"
                raise
            finally:
                if context.job.stop_reason:
                    outcome = context.job.stop_reason[0]
                progress.release(outcome=outcome)
                self.current_progress.reset(token)
        return handle

    def register(self):
        jobs = self.runtime.jobs
        jobs.register("classify", self.bind(self.classify))
        jobs.register("classify.initial", self.bind(self.initial))
        if self.runtime.settings.llm_requests_url:
            jobs.register("coach.room", self.bind(self.enter_room))
            jobs.register("coach.chat", self.bind(self.chat), serialize_user=True)

    async def classify(self, body, progress):
        return ClassifyResponse(results=await classify.classify(self.classifier, body.transactions))

    async def initial(self, body, progress):
        return await classify.classify_initial(self.classifier, body.transactions)

    async def enter_room(self, body, progress):
        return await self.room.generate(body)

    async def chat(self, body, progress):
        execution = await self.runtime.agents.chat(body, job_id=progress.ctx.job.job_id, progress=progress)
        return build_chat_response(execution)
