"""The body of a chat call: strict JSON, then the released form (CON-MODEL-001, v1alpha1) as far as this service serves it."""

import json
import math

MOST_BYTES = 1 << 20
_FIELDS = {"model", "stream", "temperature", "messages", "max_completion_tokens", "n", "stream_options", "response_format", "tools", "tool_choice",
           "parallel_tool_calls"}
_ROLES = ("system", "developer", "user", "assistant")


class Refused(Exception):
    """Status and code of the released error list."""


def _bad(code="INVALID_REQUEST", status=422):
    raise Refused(status, code)


def _object(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError
    return out


def _number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError
    return value


def _depth(value, left=16):
    if isinstance(value, (dict, list)):
        if not left:
            raise ValueError
        for v in value.values() if isinstance(value, dict) else value:
            _depth(v, left - 1)


def parse(data):
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_object, parse_float=_number, parse_constant=_number)
        _depth(value)
        json.dumps(value, ensure_ascii=False).encode("utf-8")       # half of a surrogate pair
        return value
    except (ValueError, RecursionError):
        _bad("MALFORMED_JSON", 400)


def chat(b):
    """The checked call: model, messages, tokens, temperature."""
    if not isinstance(b, dict) or not set(b) <= _FIELDS or not {"model", "messages"} <= set(b):
        _bad()
    whole = lambda v, low, high: type(v) is int and low <= v <= high
    if type(b.get("stream", False)) is not bool or not isinstance(b.get("tool_choice", "none"), str):
        _bad()
    if b.get("stream") or "stream_options" in b or "tools" in b or b.get("tool_choice", "none") != "none" or b.get("response_format", {"type": "text"}) != {"type": "text"}:
        _bad("UNSUPPORTED_CAPABILITY")
    model, messages, tokens, heat = b["model"], b["messages"], b.get("max_completion_tokens", 1024), b.get("temperature", 1)
    if not isinstance(model, str) or not 1 <= len(model) <= 128 or not whole(b.get("n", 1), 1, 1) or b.get("parallel_tool_calls", False) is not False:
        _bad()
    if not whole(tokens, 1, 32768) or type(heat) not in (int, float) or not 0 <= heat <= 2:
        _bad()
    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        _bad()
    for m in messages:
        if isinstance(m, dict) and (m.get("role") == "tool" or "tool_calls" in m):
            _bad("UNSUPPORTED_CAPABILITY")
        if not isinstance(m, dict) or set(m) != {"role", "content"} or m["role"] not in _ROLES:
            _bad()
        if not isinstance(m["content"], str) or not 1 <= len(m["content"]) <= 32768:
            _bad()
    if sum(len(m["content"]) for m in messages) > 131072:
        _bad()
    return model, messages, tokens, heat
