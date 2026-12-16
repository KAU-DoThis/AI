from __future__ import annotations

import math
from ipaddress import ip_address
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, SchemaError
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, JsonValue, TypeAdapter, field_validator, model_validator
from pydantic_core import PydanticCustomError
from referencing import Registry
from app.modules.agent.memory_contract import proposal_envelope, validation_view

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")]
RequestId = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]
Object = dict[str, JsonValue]


class Wire(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


def object_schema(schema: Object) -> Object:
    if schema.get("type") != "object":
        raise ValueError("Expected an object schema")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ValueError("Invalid JSON Schema") from None
    return schema


def matches(schema: Object, value: Object) -> None:
    # An empty registry permits local definitions and disables network retrieval.
    validator = Draft202012Validator(schema, registry=Registry())
    try:
        valid = validator.is_valid(value)
    except Exception as exc:
        raise ValueError("Unresolvable schema") from exc
    if not valid:
        raise ValueError("Value does not satisfy requested schema")


class ToolCall(Wire):
    id: Identifier
    name: Identifier
    arguments: Object

    def validation_arguments(self, parameters):
        return validation_view(self.arguments, parameters) if self.name == "save_memory" else self.arguments


class TextMessage(Wire):
    role: Literal["system", "user"]
    content: Text


class AssistantMessage(Wire):
    role: Literal["assistant"]
    content: str | None
    tool_calls: list[ToolCall] = Field(default_factory=list)

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if not self.tool_calls and not (self.content or "").strip():
            raise ValueError("Empty assistant message")
        return self


class ToolMessage(Wire):
    role: Literal["tool"]
    tool_call_id: Identifier
    content: Text


Message = Annotated[TextMessage | AssistantMessage | ToolMessage, Field(discriminator="role")]


class Tool(Wire):
    name: Identifier
    description: Text
    parameters: Object
    _validate_schema = field_validator("parameters")(object_schema)


class Format(Wire):
    type: Literal["json_schema"]
    json_schema: Object = Field(alias="schema")
    _validate_schema = field_validator("json_schema")(object_schema)


class Options(Wire):
    temperature: float = Field(default=0.3, ge=0, le=2)
    max_tokens: int = Field(default=1024, ge=1, le=32768)
    top_p: float = Field(default=1, gt=0, le=1)


class ChatPayload(Wire):
    model: Text
    messages: list[Message] = Field(min_length=1)
    tools: list[Tool] = Field(default_factory=list)
    options: Options = Field(default_factory=Options)
    response_format: Format | None = None

    @model_validator(mode="after")
    def check_conversation(self) -> Self:
        names = {t.name: t for t in self.tools}
        if len(names) != len(self.tools):
            raise ValueError("Duplicate tool names")
        if self.tools and self.response_format:
            raise PydanticCustomError("unsupported_feature", "v1 cannot combine tools and structured output")
        pending = set()
        seen = set()
        for msg in self.messages:
            if isinstance(msg, ToolMessage):
                if msg.tool_call_id not in pending:
                    raise ValueError("Unmatched tool result")
                pending.remove(msg.tool_call_id)
            else:
                if pending:
                    raise ValueError("Missing tool results")
                if isinstance(msg, AssistantMessage):
                    for call in msg.tool_calls:
                        if call.id in seen or call.name not in names:
                            raise ValueError("Invalid historical tool call")
                        params = names[call.name].parameters
                        matches(params, call.validation_arguments(params))
                        pending.add(call.id)
                        seen.add(call.id)
        if pending:
            raise ValueError("Missing tool results")
        return self


class Choice(Wire):
    id: Identifier
    description: Text


class JeffPayload(Wire):
    model: Text
    state: Object
    choices: list[Choice] = Field(min_length=2)
    instructions: Text | None = None

    @field_validator("choices")
    @classmethod
    def unique(cls, value):
        if len({c.id for c in value}) != len(value):
            raise ValueError("Duplicate choices")
        return value


class Envelope(Wire):
    version: Literal[1]
    request_id: RequestId

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("Expected integer version")
        return value


class Request(Envelope):
    reply_to: Text
    expires_at: int = Field(gt=0)


class ChatRequest(Request):
    task: Literal["llm.chat"]
    payload: ChatPayload


class JeffRequest(Request):
    task: Literal["jeff.decide"]
    payload: JeffPayload


def public_web_url(value: str) -> str:
    # Syntax and literal destinations only. DNS and redirect checks belong at the connection.
    if "\\" in value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid URL characters")
    authority = urlsplit(value).netloc
    if not authority or "@" in authority:
        raise ValueError("Expected a host without credentials")
    url = HttpUrl(value)
    host = (url.host or "").strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Expected a public host")
    try:
        address = ip_address(host)
    except ValueError:
        if "." not in host:
            raise ValueError("Expected a public host") from None
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("Expected a public address")
    return value


WebUrl = Annotated[str, Field(max_length=2048, pattern=r"^[Hh][Tt][Tt][Pp][Ss]?://"), AfterValidator(public_web_url)]


class SearchPayload(Wire):
    query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]


class FetchPayload(Wire):
    url: WebUrl


class SearchRequest(Request):
    task: Literal["web.search"]
    payload: SearchPayload


class FetchRequest(Request):
    task: Literal["web.fetch"]
    payload: FetchPayload


WorkerRequest = Annotated[ChatRequest | JeffRequest | SearchRequest | FetchRequest, Field(discriminator="task")]
REQUEST = TypeAdapter(WorkerRequest)


class WorkerError(Wire):
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
    message: Text
    retryable: bool


class Response(Envelope):
    ok: bool

    @field_validator("ok", mode="before")
    @classmethod
    def boolean_ok(cls, value):
        if type(value) is not bool:
            raise ValueError("Expected boolean ok")
        return value


class Success(Response):
    ok: Literal[True]
    result: Object
    error: None


class Failure(Response):
    ok: Literal[False]
    result: None
    error: WorkerError


RESPONSE = TypeAdapter(Success | Failure)


class ChatResult(Wire):
    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: Literal["stop", "tool_calls", "length"]
    structured_output: Object | None = None


class JeffResult(Wire):
    choice: Identifier
    probabilities: dict[Identifier, Annotated[float, Field(ge=0, le=1)]] = Field(
        min_length=2, json_schema_extra={"additionalProperties": False})


class SearchHit(Wire):
    url: WebUrl
    title: str | None = Field(default=None, max_length=512)
    snippet: str | None = Field(default=None, max_length=4096)
    source: str | None = Field(default=None, max_length=256)
    published_at: str | None = Field(default=None, max_length=64)


class SearchResult(Wire):
    results: list[SearchHit] = Field(max_length=20)


class FetchResult(Wire):
    url: WebUrl
    content: str = Field(min_length=1, pattern=r"\S", max_length=65536)
    title: str | None = Field(default=None, max_length=512)
    content_type: str | None = Field(default=None, max_length=128)
    fetched_at: str | None = Field(default=None, max_length=64)
    truncated: bool = False


def validate_result(request: WorkerRequest, raw: dict) -> dict:
    if isinstance(request, SearchRequest):
        return SearchResult.model_validate(raw).model_dump(exclude_none=True)
    if isinstance(request, FetchRequest):
        return FetchResult.model_validate(raw).model_dump(exclude_none=True)
    if isinstance(request, JeffRequest):
        result = JeffResult.model_validate(raw)
        choices = {c.id for c in request.payload.choices}
        if (result.choice not in choices or set(result.probabilities) != choices
                or not math.isclose(sum(result.probabilities.values()), 1, abs_tol=1e-6)):
            raise ValueError("Invalid choice or probability distribution")
    else:
        result = ChatResult.model_validate(raw)
        if result.finish_reason == "length":
            raise ValueError("Incomplete generation")
        tools = {t.name: t for t in request.payload.tools}
        seen = {c.id for m in request.payload.messages if isinstance(m, AssistantMessage) for c in m.tool_calls}
        for call in result.tool_calls:
            if call.name not in tools or call.id in seen:
                raise ValueError("Unrequested tool or duplicate call ID")
            params = tools[call.name].parameters
            matches(params, call.validation_arguments(params))
            seen.add(call.id)
        if bool(result.tool_calls) != (result.finish_reason == "tool_calls"):
            raise ValueError("Unexpected finish reason")
        fmt = request.payload.response_format
        if (fmt is None) != (result.structured_output is None):
            raise ValueError("Unexpected or missing structured output")
        if fmt:
            matches(fmt.json_schema, proposal_envelope(fmt.json_schema, result.structured_output))
        elif not result.tool_calls and not (result.content or "").strip():
            raise ValueError("Empty generation")
    return result.model_dump(mode="json")
