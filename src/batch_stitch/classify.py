"""Conservative dispositions for one decoded Batch API result.

No model text, error messages or user-provided codes enter the reason labels.
"""

import json

_BATCH_RETRIES = {
    "batch_expired": "batch_expired",
    "request_timeout": "request_timeout",
    "server_error": "server_error",
}
_QUOTA = {
    "insufficient_quota",
    "credit_balance_exhausted",
    "billing_hard_limit_reached",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
}
_RATE = {"rate_limit_exceeded", "rate_limit_error", "slow_down"}
_SERVER = {
    "server_error",
    "internal_server_error",
    "service_unavailable_error",
    "server_is_overloaded",
    "request_timeout",
    "timeout",
}


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _failure(error, status: int | None) -> tuple[str, str]:
    """A missing HTTP status identifies a batch-level error."""
    if not isinstance(error, dict):
        return "review", "malformed_error"
    code, kind = error.get("code"), error.get("type")
    if any(v is not None and not _text(v) for v in (code, kind)):
        return "review", "malformed_error"
    if code in _QUOTA or kind in _QUOTA:
        return "review", "quota_exceeded"
    if status is None:
        if code in _BATCH_RETRIES and kind in (None, code):
            return "retry", _BATCH_RETRIES[code]
        return "review", "unknown_error"
    # A 429 can indicate an exhausted budget. Require a rate-limit signal.
    if status == 429:
        if (
            (code in _RATE or kind in _RATE)
            and (code is None or code in _RATE)
            and (kind in (None, "tokens", "requests") or kind in _RATE)
        ):
            return "retry", "rate_limited"
        return "review", "unknown_error"
    if status == 408 or 500 <= status < 600:
        if error and code is None and kind is None:
            return "review", "unknown_error"
        if any(v is not None and v not in _SERVER for v in (code, kind)):
            return "review", "unknown_error"
        return "retry", "http_timeout" if status == 408 else "http_server_error"
    return "review", "http_error"


def _signal(obj) -> str | None:
    if not isinstance(obj, dict):
        return "malformed_output"
    if obj.get("error") is not None:
        return "response_error"
    if obj.get("refusal") is not None or obj.get("type") == "refusal":
        return "refusal"
    if obj.get("status", "completed") != "completed" or obj.get("incomplete_details") is not None:
        return "incomplete"
    return None


def _invalid_constant(_):
    raise ValueError("Non-JSON numeric constant")


def _function(call) -> bool:
    if _signal(call) or not _text(call.get("name")) or not _text(call.get("arguments")):
        return False
    try:
        args = json.loads(call["arguments"], parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return False
    return isinstance(args, dict)


def _responses(body: dict) -> str | None:
    """Return a review reason, or None for complete text or function output."""
    if body.get("status") != "completed":
        return "incomplete"
    output = body.get("output")
    if not isinstance(output, list):
        return "malformed_output"
    found = False
    for item in output:
        if reason := _signal(item):
            return reason
        if item.get("type") == "reasoning":
            continue
        if item.get("type") == "function_call":
            if not _text(item.get("call_id")) or not _function(item):
                return "invalid_function_call"
        elif item.get("type") == "message":
            if item.get("role", "assistant") != "assistant":
                return "malformed_output"
            content = item.get("content")
            if not isinstance(content, list) or not content:
                return "empty_output"
            for part in content:
                if reason := _signal(part):
                    return reason
                if part.get("type") != "output_text" or not _text(part.get("text")):
                    return "empty_output"
        else:
            return "unsupported_output"
        found = True
    return None if found else "empty_output"


def _chat(body: dict) -> str | None:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return "empty_output"
    for choice in choices:
        if reason := _signal(choice):
            return reason
        finish = choice.get("finish_reason")
        if finish == "length":
            return "truncated"
        if finish == "content_filter":
            return "content_filter"
        message = choice.get("message")
        if reason := _signal(message):
            return reason
        if message.get("role", "assistant") != "assistant":
            return "malformed_output"
        calls, legacy = message.get("tool_calls"), message.get("function_call")
        if message.get("content") is not None and not isinstance(message["content"], str):
            return "malformed_output"
        if finish == "stop":
            if calls not in (None, []) or legacy is not None:
                return "conflicting_result"
            if not _text(message.get("content")):
                return "empty_output"
        elif finish == "tool_calls":
            if not isinstance(calls, list) or not calls or legacy is not None:
                return "invalid_function_call"
            for call in calls:
                if (
                    _signal(call)
                    or call.get("type") != "function"
                    or not _text(call.get("id"))
                    or not _function(call.get("function"))
                ):
                    return "invalid_function_call"
        elif finish == "function_call":
            if calls not in (None, []) or not _function(legacy):
                return "invalid_function_call"
        else:
            return "incomplete"
    return None


def classify(item: dict, endpoint: str) -> tuple[str, str]:
    """Classify a result after the caller has matched its custom_id."""
    if endpoint not in ("/v1/responses", "/v1/chat/completions"):
        return "review", "unsupported_endpoint"
    if not isinstance(item, dict):
        return "review", "malformed_result"
    response, error = item.get("response"), item.get("error")
    if error is not None:
        if response is not None:
            return "review", "conflicting_result"
        return _failure(error, None)
    if not isinstance(response, dict) or type(response.get("status_code")) is not int:
        return "review", "malformed_response"
    if _signal(response):
        return "review", "conflicting_result"
    status, body = response["status_code"], response.get("body")
    if not 200 <= status < 300:
        if body is None or body == {}:
            return _failure({}, status)
        if not isinstance(body, dict) or "error" not in body:
            return "review", "malformed_response"
        if any(k in body for k in ("output", "choices", "output_text", "status", "refusal")):
            return "review", "conflicting_result"
        return _failure(body["error"], status)
    if reason := _signal(body):
        return "review", reason
    if endpoint == "/v1/responses":
        if "choices" in body or body.get("object", "response") != "response":
            return "review", "conflicting_result"
        reason = _responses(body)
    else:
        if "output" in body or body.get("object", "chat.completion") != "chat.completion":
            return "review", "conflicting_result"
        reason = _chat(body)
    return ("review", reason) if reason else ("accepted", "completed")
