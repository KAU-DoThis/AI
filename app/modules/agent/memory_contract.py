"""Host-owned references for a single executor, never shared across Jobs or stored in history."""
from __future__ import annotations

import json
from copy import deepcopy
from secrets import token_hex

from jsonschema import Draft202012Validator
from referencing import Registry


class TurnReferences:
    def __init__(self):
        self.version = None
        self.sources = {}
        self.targets = {}

    def bind(self, version: int):
        if self.version == version:
            return
        self.version = version
        self.targets.clear()
        self.sources = {f"m{i}_{token_hex(4)}": i for i in range(1, version + 1)} if version > 1 else {}

    def label(self, messages, version, *, first_wrapped):
        """Only modify the current inference copy, never user text or prior turns."""
        self.bind(version)
        if not self.sources:
            return
        current = [m for m in messages if m["role"] == "user"]
        first = current[0]["content"]
        data = json.loads(first) if first_wrapped else {"request": first}
        # Do not wrap follow-ups or duplicate full large inputs. Bind by host order, not by text.
        data["currentJobMessages"] = [
            {"sourceId": ref, "text": (data.get("request", "") if i == 1 else current[i - 1]["content"])[:120]}
            for ref, i in self.sources.items()
        ]
        current[0]["content"] = json.dumps(data, ensure_ascii=False)

    def describe(self, schema, *, planner_context=None, answers=frozenset()):
        schema = deepcopy(schema)
        props = schema["properties"]
        props.pop("sourceMessageSeq", None)
        if self.sources:
            props["sourceId"] = {"type": "string", "enum": list(self.sources)}
            if not answers:
                schema["required"] = ["sourceId"]
        # A bad question ID must reach the shared tool gate so the model can
        # receive INVALID_MEMORY_SOURCE and the original tool receipt stays valid.
        if planner_context is not None:
            # Avoid asking the decoder to reproduce a random UUID and optimistic-lock version.
            props.pop("targetId", None)
            props.pop("targetVersion", None)
            self.targets.clear()
            for rows in planner_context.get("memory", {}).values():
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict) or "id" not in row or "version" not in row:
                        continue
                    ref = f"r{len(self.targets)+1}"
                    self.targets[ref] = (row.pop("id"), row.pop("version"))
                    row["target"] = ref
                    note = {"ENDED": "이 활동은 이미 그만두었음. 본문은 중단 전 기록",
                            "SUPERSEDED": "변경 전 과거 사실. 현재는 아님",
                            "RESOLVED": "이미 해결된 과거 기록",
                            "CANCELLED": "취소한 계획. 현재 계획 아님",
                            "COMPLETED": "이미 완료한 계획"}.get(row.get("status"))
                    if note and row.get("kind") != "topic" and "current" not in row:
                        row["stateMeaning"] = note
            if self.targets:
                schema["properties"] = {"action": props.pop("action"), "kind": props.pop("kind"),
                                        "target": {"type": "string", "enum": list(self.targets)}, **props}
        if self.sources:
            fields = schema["properties"]
            schema["properties"] = {"sourceId": fields.pop("sourceId"), **fields}
        return schema

    def resolve(self, raw, version, *, planner=False):
        if not isinstance(raw, dict) or (self.version is not None and self.version != version):
            raise ValueError("Invalid memory reference scope")
        action = deepcopy(raw)
        if "sourceMessageSeq" in action and type(action["sourceMessageSeq"]) is not int:
            raise ValueError("Invalid memory ordinal")
        if "sourceId" in action:
            ref = action.pop("sourceId")
            if ref not in self.sources or "sourceMessageSeq" in action or "questionId" in action:
                raise ValueError("Invalid memory source")
            action["sourceMessageSeq"] = self.sources[ref]
        if "target" in action:
            ref = action.pop("target")
            if not planner or ref not in self.targets or "targetId" in action or "targetVersion" in action:
                raise ValueError("Invalid memory target")
            action["targetId"], action["targetVersion"] = self.targets[ref]
        return action


def validation_view(raw: dict, schema: dict) -> dict:
    """Validate a legacy ordinal without modifying the data passed to the source gate."""
    if "sourceMessageSeq" not in raw:
        return raw
    view = raw.copy()
    seq = view.pop("sourceMessageSeq")
    refs = schema.get("properties", {}).get("sourceId", {}).get("enum", [])
    if (type(seq) is int and 1 <= seq <= len(refs)
            and not {"sourceId", "questionId"}.intersection(view)):
        view["sourceId"] = refs[seq - 1]
    return view


def proposal_envelope(schema: dict, value: dict) -> dict:
    """Separate optional DIRECT proposals from the strict decision contract.

    A legacy explicit ordinal is checked by the same host source gate. It is never
    generated by the new schema. This function returns a *validation view* only.
    """
    if not isinstance(value, dict) or "memoryActions" not in value:
        return value
    branches = schema.get("oneOf", [])
    item = branches[0].get("properties", {}).get("memoryActions", {}).get("items") if branches else None
    actions = value["memoryActions"]
    if (not isinstance(item, dict) or not {"action", "kind", "questionId"} <= item.get("properties", {}).keys()
            or not isinstance(actions, list) or len(actions) > 8):
        return value
    validator = Draft202012Validator(item, registry=Registry())
    checked = []
    for raw in actions:
        if not isinstance(raw, dict):
            return value
        candidate = validation_view(raw, item)
        if set(candidate) - item["properties"].keys():
            return value  # Never soften identity injection or unexpected fields.
        if value.get("type") == "DIRECT" and not validator.is_valid(candidate):
            # The entire proposal must still be validated before use by planner_memory.
            continue
        checked.append(candidate)
    return {**value, "memoryActions": checked}
