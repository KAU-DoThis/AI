import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


def validate_queue_routes(routes: dict[str, str], reply: str) -> None:
    groups = {}
    for task, url in routes.items():
        group = "web" if task in ("web.search", "web.fetch") else task
        if not url or groups.setdefault(group, url) != url:
            raise ValueError("Tasks for one worker must use one request queue")
    queues = [*groups.values(), reply]
    if bool(routes) != bool(reply) or len(set(queues)) != len(queues):
        raise ValueError("Configure distinct worker queues and a shared result queue")


class Settings(BaseModel):
    """Environment variable names are uppercase versions of these fields."""
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    aws_region: str = "ap-northeast-2"
    jeff_requests_url: str = ""
    llm_requests_url: str = ""
    search_requests_url: str = ""
    model_replies_url: str = ""
    llm_alias: str = Field(default="default", min_length=1)
    jeff_alias: str = Field(default="merchant-route", min_length=1)
    model_timeout: float = Field(default=45, gt=0)
    max_pending: int = Field(default=128, ge=1)
    sqs_wait_seconds: int = Field(default=10, ge=1, le=20)
    sqs_connect_timeout: float = Field(default=3, gt=0)
    sqs_read_timeout: float = Field(default=15, gt=0)
    job_queue_size: int = Field(default=128, ge=1)
    job_concurrency: int = Field(default=8, ge=1)
    job_user_limit: int = Field(default=16, ge=1)
    job_timeout: float = Field(default=120, gt=0)
    user_answer_timeout: float = Field(default=300, gt=0)
    job_ttl: float = Field(default=3600, gt=0)
    job_capacity: int = Field(default=2048, ge=1)
    event_ttl: float = Field(default=1800, gt=0)
    event_limit: int = Field(default=256, ge=1)
    plan_ttl: float = Field(default=86400, gt=0)
    plan_limit: int = Field(default=512, ge=1)
    chat_idle_seconds: float = Field(default=1800, gt=0)
    chat_memory_path: str = "data/agent-memory.sqlite3"
    memory_enabled: bool = True
    memory_engine: str = "vector"
    mindmap_enabled: bool = False
    mindmap_model_path: str = "models/mindmap/selected.pt"
    mindmap_device: Literal["cpu", "cuda"] = "cpu"
    mindmap_recall_limit: int = Field(default=5, ge=1, le=6)
    memory_recall_limit: int = Field(default=3, ge=1)
    memory_recall_scope: Literal["user", "session"] = "user"
    memory_max_per_user: int = Field(default=256, ge=1)
    memory_max_total: int = Field(default=20000, ge=1)
    general_memory_enabled: bool = False
    memory_db_type: Literal["sqlite", "mysql"] = "sqlite"
    memory_db_path: str = "data/general-memory.sqlite3"
    memory_db_auto_create: bool = True
    memory_db_host: str = ""
    memory_db_port: int = Field(default=3306, gt=0, le=65535)
    memory_db_name: str = "fintris_ai"
    memory_db_user: str = ""
    memory_db_password: SecretStr = SecretStr("")
    memory_db_ssl_ca: str = ""
    memory_db_pool_size: int = Field(default=4, gt=0)
    memory_db_max_overflow: int = Field(default=2, ge=0)
    memory_db_pool_timeout: int = Field(default=3, gt=0)
    memory_db_connect_timeout: int = Field(default=3, gt=0)
    memory_db_read_timeout: int = Field(default=5, gt=0)
    memory_db_write_timeout: int = Field(default=5, gt=0)
    memory_embedding_provider: Literal["hashing", "qwen"] = "hashing"
    memory_embedding_model: str = "Qwen/Qwen3-Embedding-0.6B"
    memory_embedding_revision: str = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
    memory_embedding_device: str = "cpu"
    general_memory_recall_limit: int = Field(default=5, ge=1, le=10)
    general_memory_topic_limit: int = Field(default=2, ge=1, le=10)
    general_memory_active_plan_limit: int = Field(default=3, ge=1, le=10)
    general_memory_context_max_chars: int = Field(default=3200, ge=256, le=8000)
    general_memory_write_policy: Literal["auto", "classic", "open"] = "auto"
    general_memory_search_policy: Literal["auto", "classic", "wide", "all", "dynamic"] = "auto"
    general_memory_bm25_candidates: int = Field(default=30, ge=1, le=200)
    general_memory_vector_candidates: int = Field(default=30, ge=1, le=200)
    general_memory_recent_candidates: int = Field(default=10, ge=1, le=100)
    general_memory_auto_limit: int = Field(default=15, ge=1, le=100)
    general_memory_tool_limit: int = Field(default=20, ge=1, le=20)
    general_memory_small_records: int = Field(default=30, ge=0, le=1000)
    general_memory_medium_records: int = Field(default=100, ge=1, le=10000)
    general_memory_vector_min_score: float = Field(default=0.20, ge=-1, le=1)
    general_memory_context_max_tokens: int = Field(default=6144, ge=256, le=32768)
    general_memory_tokenizer_path: str = ""
    general_memory_consolidation_enabled: bool = True
    general_memory_consolidation_timeout: float = Field(default=5, gt=0, le=30)
    chat_input_limit: int = Field(default=256, ge=1)
    chat_input_chars: int = Field(default=32000, ge=1, le=32000)
    chat_plan_max_steps: int = Field(default=6, ge=1, le=128)
    chat_plan_use_model_titles: bool = True
    chat_max_model_calls: int = Field(default=12, ge=1)
    chat_max_tool_calls: int = Field(default=12, ge=1)
    classify_question_threshold: float = Field(default=0.7, ge=0, le=1)
    classify_fuzzy_min_score: int = Field(default=90, ge=0, le=100)
    jeff_timeout: float = Field(default=5, gt=0)
    slm_timeout: float = Field(default=10, gt=0)
    jeff_cooldown: float = Field(default=60, ge=0)
    slm_cooldown: float = Field(default=60, ge=0)
    jeff_ask_threshold: float = Field(default=0.2, ge=0, le=1)

    @model_validator(mode="after")
    def queues(self):
        if self.general_memory_medium_records <= self.general_memory_small_records:
            raise ValueError("Invalid GeneralMemory retrieval bands")
        validate_queue_routes(self.routes, self.model_replies_url)
        if self.sqs_read_timeout <= self.sqs_wait_seconds:
            raise ValueError("SQS read timeout must exceed long polling duration")
        return self

    @property
    def open_memory(self) -> bool:
        if self.general_memory_write_policy == "auto":
            return False  # Keep the measured writer until the open policy has been evaluated.
        return self.general_memory_write_policy == "open"

    @property
    def memory_selection(self) -> str:
        if self.general_memory_search_policy == "auto":
            return "dynamic" if self.memory_embedding_provider == "qwen" else "classic"
        return self.general_memory_search_policy

    @property
    def routes(self):
        return {k: v for k, v in {"jeff.decide": self.jeff_requests_url,
                                  "llm.chat": self.llm_requests_url,
                                  "web.search": self.search_requests_url,
                                  "web.fetch": self.search_requests_url}.items() if v}

    @classmethod
    def from_env(cls):
        return cls(**{k: os.environ[k.upper()] for k in cls.model_fields if k.upper() in os.environ})
