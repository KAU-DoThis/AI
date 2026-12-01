import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.v1 import agent_events, initial_blocks, jobs
from app.core.runtime import Runtime, create_sqs
from app.core.settings import Settings


def create_app(settings=None, sqs_factory=create_sqs):
    @asynccontextmanager
    async def lifespan(app):
        if not os.getenv("FINTRIS_INTERNAL_TOKEN"):
            raise RuntimeError("Set FINTRIS_INTERNAL_TOKEN")
        runtime = Runtime(settings or Settings.from_env(), sqs_factory)
        app.state.runtime = runtime
        try:
            await runtime.start()
            yield
        finally:
            await runtime.close()

    app = FastAPI(title="Fintris AI Server", version="1.0", lifespan=lifespan)
    for router in (jobs.router, agent_events.router, initial_blocks.router):
        app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = [{key: error[key] for key in ("loc", "type", "msg")} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.get("/health")
    async def health():
        return {"status": "ok", "agent_runtime": "in_memory"}

    return app


app = create_app()
