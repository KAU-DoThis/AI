import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.v1 import agent_events, initial_blocks, jobs
from app.core.internal_auth import require_internal_token
from app.core.runtime import Runtime, create_sqs
from app.core.settings import Settings
from app.schemas.finance import MAX_CHAT_BYTES


class ChatBodyLimit:
    """Limit actual bytes before JSON decoding, including chunked submissions."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") != "/internal/ai/coach/chat":
            return await self.app(scope, receive, send)
        remaining = MAX_CHAT_BYTES

        async def bounded():
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, detail="Chat body too large")
            return message

        await self.app(scope, bounded, send)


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
    app.add_middleware(ChatBodyLimit)
    for router in (jobs.router, agent_events.router, initial_blocks.router):
        app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Extra keys and decoder messages can themselves contain private input.
        errors = [{"loc": error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"],
                   "type": error["type"], "msg": "Invalid request field"} for error in exc.errors()[:20]]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.get("/health")
    async def health():
        return {"status": "ok", "agent_runtime": "in_memory"}

    @app.get("/internal/ai/memory/status", dependencies=[Depends(require_internal_token)])
    async def memory_status(request: Request):
        runtime = request.app.state.runtime
        return {"generalEnabled": bool(runtime.general_memory), "generalState": runtime.general_memory_state,
                "mindmap": dict(runtime.mindmap_status)}

    return app


app = create_app()
