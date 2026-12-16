"""Strict JSON boundaries for result envelopes and raw structured worker output."""
import json
import math


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def strict_object(text: str | bytes) -> dict:
    """A syntax error is distinct from a duplicate field, non-object or invalid number."""
    obj = json.loads(text, object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj
