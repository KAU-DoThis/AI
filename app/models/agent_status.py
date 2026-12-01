"""Status representation of a user's logical agent and receive-only inbox."""

from pydantic import BaseModel


class AgentStatus(BaseModel):
    user_id: int
    agent_id: str
    created_at: str
    pending_events: int
    status: str = "idle_stub"
