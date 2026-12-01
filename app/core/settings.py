import os

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Settings(BaseModel):
    """Environment variable names are uppercase versions of these fields."""
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    aws_region: str = "ap-northeast-2"
    jeff_requests_url: str = ""
    llm_requests_url: str = ""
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
    job_ttl: float = Field(default=3600, gt=0)
    job_capacity: int = Field(default=2048, ge=1)
    event_ttl: float = Field(default=1800, gt=0)
    event_limit: int = Field(default=256, ge=1)
    plan_ttl: float = Field(default=86400, gt=0)
    plan_limit: int = Field(default=512, ge=1)
    chat_idle_seconds: float = Field(default=1800, gt=0)
    chat_plan_max_steps: int = Field(default=6, ge=1, le=128)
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
        routes = list(self.routes.values())
        if bool(routes) != bool(self.model_replies_url):
            raise ValueError("Configure request and result queues together")
        if len(set([*routes, self.model_replies_url])) != len(routes) + 1:
            raise ValueError("Queue URLs must be distinct")
        if self.sqs_read_timeout <= self.sqs_wait_seconds:
            raise ValueError("SQS read timeout must exceed long polling duration")
        return self

    @property
    def routes(self):
        return {k: v for k, v in {"jeff.decide": self.jeff_requests_url,
                                  "llm.chat": self.llm_requests_url}.items() if v}

    @classmethod
    def from_env(cls):
        return cls(**{k: os.environ[k.upper()] for k in cls.model_fields if k.upper() in os.environ})
