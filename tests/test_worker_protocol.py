import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from app.protocols.schemas import schemas
from app.protocols.worker import REQUEST, RESPONSE, Failure, validate_result

ROOT = Path(__file__).resolve().parents[1] / "docs" / "worker"


def example(name):
    return json.loads((ROOT / "examples" / (name + ".json")).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", list(schemas()))
def test_exported_schema_matches_runtime(name):
    schema = json.loads((ROOT / "schemas" / (name + ".json")).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema == schemas()[name]


@pytest.mark.parametrize("name", ["chat", "tool-call", "tool-result", "structured", "jeff-success", "jeff-failure",
                                  "web-search", "web-fetch", "web-fetch-failure"])
def test_handoff_example(name):
    pair = example(name)
    for direction, obj in pair.items():
        Draft202012Validator(schemas()[direction]).validate(obj)
    request, response = REQUEST.validate_python(pair["request"]), RESPONSE.validate_python(pair["response"])
    assert response.request_id == request.request_id
    if not isinstance(response, Failure):
        validate_result(request, response.result)


@pytest.mark.parametrize("change", [{"version": True}, {"version": 2}, {"request_id": "job-1"},
                                   {"ok": "false"}, {"ok": 1}, {"error": {}}, {"result": None},
                                   {"ok": False}, {"ok": False, "result": None, "error": None}])
def test_strict_envelope(change):
    with pytest.raises(ValueError):
        RESPONSE.validate_python({**example("chat")["response"], **change})


@pytest.mark.parametrize("change", [{"content": " "}, {"finish_reason": "length"}, {"finish_reason": "unknown"},
                                   {"structured_output": {}}, {"tool_calls": [{}]}])
def test_invalid_text_result(change):
    pair = example("chat")
    with pytest.raises(ValueError):
        validate_result(REQUEST.validate_python(pair["request"]), {**pair["response"]["result"], **change})


@pytest.mark.parametrize("mode", ["duplicate", "unknown", "string", "schema", "unmatched", "reused", "both"])
def test_invalid_tool_calls(mode):
    pair = example("tool-result" if mode in {"unmatched", "reused"} else "tool-call")
    req, res = pair["request"], pair["response"]["result"]
    if mode == "unmatched":
        req["payload"]["messages"][-1]["tool_call_id"] = "other"
    elif mode == "both":
        req["payload"]["response_format"] = example("structured")["request"]["payload"]["response_format"]
    elif mode == "reused":
        res = example("tool-call")["response"]["result"]
    else:
        call = res["tool_calls"][0]
        if mode == "duplicate":
            res["tool_calls"].append(call)
        elif mode == "unknown":
            call["name"] = "write_balance"
        elif mode == "string":
            call["arguments"] = "{}"
        else:
            call["arguments"] = {"unexpected": True}
    with pytest.raises(ValueError):
        validate_result(REQUEST.validate_python(req), res)


@pytest.mark.parametrize("choice,probabilities", [("other", {"slm": 1, "ask": 0}), ("ask", {"ask": 1}),
    ("slm", {"slm": .5, "ask": .1}), ("ask", {"ask": 1.1, "slm": -.1}), ("ask", {"ask": True, "slm": 0})])
def test_invalid_distribution(choice, probabilities):
    with pytest.raises(ValueError):
        validate_result(REQUEST.validate_python(example("jeff-success")["request"]),
                        dict(choice=choice, probabilities=probabilities))


def test_schema_result_and_options_validated():
    req = example("structured")["request"]
    res = example("structured")["response"]["result"]
    with pytest.raises(ValueError):
        validate_result(REQUEST.validate_python(req), dict(res, structured_output={"category": 42}))
    for options in [{"temperature": 2.5}, {"max_tokens": 0}, {"think": False}]:
        with pytest.raises(ValueError):
            REQUEST.validate_python({**req, "payload": {**req["payload"], "options": options}})
