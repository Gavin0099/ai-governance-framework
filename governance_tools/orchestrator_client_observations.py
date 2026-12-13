"""Read model attribution from supplied Claude and Copilot client events."""

from collections.abc import Mapping
from datetime import datetime


_MISSING = (None, None)
_COPILOT_PLATFORMS = {"copilot_cli", "vscode_copilot"}
_COPILOT_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
_NON_MODEL_VALUES = {
    "unknown", "auto", "fusion", "synthetic", "<synthetic>", "default", "inherit",
}


def _text(value) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip() and value.isprintable()


def _matches(actual, expected) -> bool:
    return _text(expected) and actual == expected


def _bound_time(value, record, invocation) -> bool:
    try:
        started, occurred, observed = (
            datetime.fromisoformat(item.replace("Z", "+00:00"))
            for item in (invocation["started_at"], value, record["observed_at"])
        )
        return all(item.utcoffset() is not None for item in (started, occurred, observed)) and (
            started <= occurred <= observed
        )
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return False


def concrete_model(value) -> str | None:
    if _text(value) and value.casefold() not in _NON_MODEL_VALUES:
        return value
    return None


def _claude(event, record, invocation) -> tuple[str | None, str | None]:
    # SDKAssistantMessage wraps the native Anthropic BetaMessage.
    if (
        event.get("type") != "assistant"
        or event.get("error") is not None
        or event.get("aborted")
        or event.get("isSynthetic")
        or event.get("usage_report") is not None
        or event.get("context_usage") is not None
        or not _matches(event.get("session_id"), invocation.get("native_session_id"))
        or not _matches(event.get("uuid"), invocation.get("native_event_id"))
        or ("timestamp" in event and not _bound_time(event["timestamp"], record, invocation))
    ):
        return _MISSING
    parent = event.get("parent_tool_use_id")
    if invocation["role"] == "main":
        if "parent_tool_use_id" not in event or parent is not None or event.get("agent_id") is not None:
            return _MISSING
    elif not _matches(parent, invocation.get("native_parent_tool_use_id")):
        return _MISSING

    message = event.get("message")
    if (
        not isinstance(message, Mapping)
        or message.get("type") != "message"
        or message.get("role") != "assistant"
        or not _matches(message.get("id"), invocation.get("native_message_id"))
    ):
        return _MISSING
    return concrete_model(message.get("model")), None


def _copilot(notification, record, invocation) -> tuple[str | None, str | None]:
    # The SDK notification carries sessionId; the inner session event carries
    # the native event ID and the instance-specific subagent attribution.
    params = notification.get("params")
    if (
        notification.get("jsonrpc") != "2.0"
        or notification.get("method") != "session.event"
        or "id" in notification
        or not isinstance(params, Mapping)
        or not _matches(params.get("sessionId"), invocation.get("native_session_id"))
    ):
        return _MISSING
    event = params.get("event")
    if (
        not isinstance(event, Mapping)
        or event.get("type") != "assistant.usage"
        or not _matches(event.get("id"), invocation.get("native_event_id"))
        or not _bound_time(event.get("timestamp"), record, invocation)
        or ("ephemeral" in event and event["ephemeral"] is not True)
    ):
        return _MISSING
    usage = event.get("data")
    if not isinstance(usage, Mapping):
        return _MISSING
    parent = usage.get("parentToolCallId")
    initiator = usage.get("initiator")
    if initiator is not None and not _text(initiator):
        return _MISSING
    if invocation["role"] == "main":
        if event.get("agentId") is not None or parent is not None or initiator == "sub-agent":
            return _MISSING
    elif (
        not _matches(event.get("agentId"), invocation.get("native_agent_id"))
        or not _text(invocation.get("native_parent_tool_use_id"))
        or (parent is not None and parent != invocation["native_parent_tool_use_id"])
        or initiator not in (None, "sub-agent")
    ):
        return _MISSING

    model = concrete_model(usage.get("model"))
    effort = usage.get("reasoningEffort")
    return model, effort if model and isinstance(effort, str) and effort in _COPILOT_EFFORTS else None


def client_observation(record, invocation) -> tuple[str | None, str | None]:
    """Match raw client evidence against the independently recorded invocation.

    Provenance is cooperative. The caller admits evidence by task, invocation
    and authority and resolves conflicts across records. This predicate never
    infers an effective value from a request, a model default or token totals.
    """
    platform = invocation.get("platform")
    event = record.get("event")
    if (
        not isinstance(platform, str)
        or record.get("platform") != platform
        or not _matches(record.get("role"), invocation.get("role"))
        or record.get("synthetic")
        or not isinstance(event, Mapping)
    ):
        return _MISSING
    if platform == "claude_code":
        return _claude(event, record, invocation)
    if platform in _COPILOT_PLATFORMS:
        return _copilot(event, record, invocation)
    return _MISSING
