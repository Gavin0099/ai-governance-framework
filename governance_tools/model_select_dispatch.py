"""Classify, route, execute and audit tasks using the existing routing policy.

An injected executor has signature ``executor(route, task_description, *, cwd,
deterministic_cmd)`` and returns a mapping with ``rc`` (or ``returncode``),
``stdout`` and ``stderr``. It may supply ``effective_model`` and ``usage`` in
normalized form. A subprocess.CompletedProcess is also accepted. Acceptance
checks receive an isolated attempt dict and return ``(bool, reason)``.

Unknown usage stays None, including totals containing unknown measurements.
Escalation count counts successful route replacements, not refused requests.
The final tier is the last routing tier; final model/profile describe the last
execution (or the selected profile when no execution occurred).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import http.client
import json
import math
import os
import platform
import re
import shutil
import signal
import ssl
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from fractions import Fraction
from decimal import Decimal
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from tempfile import TemporaryFile

# Runnable as `python <framework>/governance_tools/model_select_dispatch.py`
# without PYTHONPATH: an env-prefixed command did not match a consumer's
# `python ...` allow rule and was denied in Antigravity headless mode (D11).
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools.dispatch_support import mark_support_applied, read_dispatch_support, support_for_route
from governance_tools.model_select_router import (
    ACCOUNT_MODES,
    CODEX_SOL_MEDIUM_PROFILE,
    COPILOT_FUSION_PROFILES,
    DEFAULT_POLICY_PATH,
    PROFILE_REGISTRY,
    escalate_route,
    is_fusion_request,
    parse_vscode_profiles,
    select_route,
)


_KINDS = {
    "T0": {"git_sha", "sha", "git_status", "status", "git_diff", "ci", "test_run", "arithmetic"},
    "T1": {"summary", "summarize", "list", "format", "lookup"},
    "T2": {"implement", "implementation", "bugfix", "refactor", "review", "code_review", "test_author", "spec_analysis", "integration", "performance", "ui"},
    "T3": {"security", "architecture", "governance_authority", "ambiguous_root_cause"},
}
_PATTERNS = (
    ("T3", r"\b(?:security|architecture|data integrity|governance[-_ ]authority|root[-_ ]cause)\b"),
    # Chinese task wording (the owner writes zh-TW); \b does not apply to CJK.
    ("T3", r"安全(?:審查|性|漏洞|風險)|漏洞|資安|架構|資料完整性|治理權限|根本原因|根因"),
    ("T2", r"\b(?:implement(?:ation)?|bugfix|fix(?:ing)?|refactor(?:ing)?|review|test[-_ ]author|write\s+(?:(?:a|an|the|new)\s+)?tests?|author tests?|debug(?:ging)?)\b"),
    ("T2", r"(?<!不)(?<!不要)(?<!勿)(?<!不得)(?<!已)(?:實作|修正|修好|修復|修改|重構|審查|檢閱|除錯|寫測試|補測試)"),
    ("T1", r"\b(?:summary|summarize|list|format|lookup|look up)\b"),
    ("T0", r"\b(?:git\s+(?:sha|status|diff|rev-parse)|commit\s+sha|ci\s+(?:status|query)|query\s+ci|check\s+ci|test[-_ ]run|run\s+(?:the\s+)?(?:(?:approved|tracked)\s+)*tests?|pytest|arithmetic)\b"),
    # Only a request that IS the sum ("Sum the weekly readings..."), not one that builds it.
    ("T0", r"^\s*(?:please\s+)?(?:sum|average)\s+(?:the\s+)?(?:\w+\s+)*readings\b"),
    ("T1", r"摘要|總結|列出|清單|格式化|查詢|查找"),
    ("T0", r"跑測試|執行測試|提交\s*sha"),
)
_USAGE_ALIASES = {
    "input_tokens": ("input_tokens",),
    "output_tokens": ("output_tokens",),
    "cache_read_tokens": ("cache_read_tokens", "cache_read_input_tokens", "cached_input_tokens"),
    "reasoning_tokens": ("reasoning_tokens",),
    "cost_usd": ("cost_usd", "total_cost_usd"),
    "duration_ms": ("duration_ms",),
}
_CREATION_PATTERN = re.compile(
    r"(?:"
    r"(?<!不)(?<!勿)(?<!已)(?<!不要)(?<!不得)(?<!不需)(?<!不用)(?<!無需)"
    r"(?:新增(?!的)|建立|加入)"
    r"|(?:^\s*|[.,;:!?\n][^\S\n]*|\b(?:please|then|and|also|to|you|first) )"
    r"(?:add|create)\b"
    r")(?!\s*(?:(?:a|an|the|new|git|一個|新)\s*)*"
    r"(?:commits|commit|branches|branch|分支|提交)(?=$|-(?!\w)|[^\w\s-]|\s*(?:後|並|再|然後|接著)|\s+(?:and|then)\b))"
)


def classify_task_tier(task_description, *, task_kind=None, risk_level=None) -> tuple[str, str]:
    """Use explicit task kinds, then conservative text heuristics, without a model.

    Kinds describe the operation being performed, not topics mentioned in its
    inputs. L2 raises model work to T3 but never raises deterministic T0 work.
    Unrecognized kinds fall back to the description and are named in the reason; unknown text uses T2.
    """
    if not isinstance(task_description, str) or not task_description.strip():
        raise ValueError("task_description must be a non-empty string")
    for name, value in (("task_kind", task_kind), ("risk_level", risk_level)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{name} must be a non-empty string or None")
    kind = re.sub(r"[-\s]+", "_", task_kind.strip().casefold()) if task_kind else None
    tier = next((tier for tier, kinds in _KINDS.items() if kind in kinds), None)
    reason = f"task_kind: {kind}"
    if tier is None:
        description = task_description.casefold()
        label = re.sub(r"[-\s]+", "_", description.strip())
        tier = next((tier for tier, kinds in _KINDS.items() if label in kinds), None)
        tier = tier or next((tier for tier, pattern in _PATTERNS if re.search(pattern, description)), None)
        # Creation requests that also mention test execution require model work.
        if label not in _KINDS["T0"] and tier == "T0" and _CREATION_PATTERN.search(description):
            tier = "T2"
        if tier is None and re.fullmatch(r"(?:calculate|compute)\s+[\d\s.+*/%()=-]+[?.]?", description):
            tier = "T0"
        if tier is None and re.fullmatch(r"[\d\s.+*/%()=-]+", description) and re.search(r"\d", description):
            tier = "T0"
        reason = f"description: {tier}" if tier else "conservative fallback: T2"
        if kind is not None:
            reason += f"; unrecognized task_kind: {kind}"
        tier = tier or "T2"
    if tier != "T0" and risk_level and risk_level.strip().upper() == "L2":
        return "T3", f"{reason}; L2 judgment requires T3"
    return tier, reason


def _number(value):
    if isinstance(value, (int, float, Decimal, Fraction)) and not isinstance(value, bool):
        if (isinstance(value, int) or math.isfinite(value)) and value >= 0:
            return value
    return None


def _json_events(stdout):
    try:
        payload = json.loads(stdout, parse_float=Decimal)
        events = payload if isinstance(payload, list) else [payload]
    except (ValueError, TypeError):
        events = []
        for line in stdout.splitlines():
            try:
                events.append(json.loads(line, parse_float=Decimal))
            except ValueError:
                continue
    return [event for event in events if isinstance(event, dict)]


def _models(events):
    models = set()
    for event in events:
        payload = event.get("payload")
        for holder in (event, payload if isinstance(payload, dict) else {}):
            for field in ("effective_model", "model"):
                model = holder.get(field)
                if isinstance(model, str) and model.strip():
                    models.add(model)
        model_usage = event.get("modelUsage")
        if isinstance(model_usage, dict):
            models.update(name for name in model_usage if isinstance(name, str) and name.strip())
    return models


def _safe_session_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
        raise ValueError("invalid_session_id")
    return value


def _read_jsonl(path):
    # Native evidence is stricter than incidental stdout: a truncated or corrupt
    # record must not hide a later conflicting observation.
    events = [json.loads(line, object_pairs_hook=_unique_fields, parse_float=Decimal)
              for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not events or any(not isinstance(event, dict) for event in events):
        raise ValueError("malformed_or_empty_telemetry")
    return events


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_telemetry_field")
        result[key] = value
    return result


def _codex_assistant_phases(events, session_id):
    """Capture ordered message identities from the rollout already read for model evidence."""
    session_ids = []
    messages = []
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if event.get("type") == "session_meta":
            session_ids.append(payload.get("id"))
        if (event.get("type") == "response_item" and payload.get("type") == "message"
                and payload.get("role") == "assistant"):
            messages.append(payload)
    if not any(message.get("phase") is not None for message in messages):
        return None
    if session_ids != [session_id]:
        return []
    phases = []
    for message in messages:
        content = message.get("content")
        if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
                or content[0].get("type") != "output_text" or not isinstance(content[0].get("text"), str)):
            return []
        phases.append([message.get("phase"), hashlib.sha256(content[0]["text"].encode("utf-8")).hexdigest()])
    return phases


def _codex_model_evidence(stdout, sessions_root):
    started = [event for event in _json_events(stdout) if event.get("type") == "thread.started"]
    if len(started) != 1:
        raise ValueError("codex_thread_binding_missing_or_ambiguous")
    sid = _safe_session_id(started[0].get("thread_id"))
    root = (Path(sessions_root).expanduser() if sessions_root is not None
            else Path.home() / ".codex/sessions").resolve()
    paths, directories = [], [root]
    while directories:
        directory = directories.pop()
        # Validate before scandir, rather than filtering files after a recursive
        # glob has already traversed a junction or another redirected directory.
        metadata = os.lstat(directory)
        if (stat.S_ISLNK(metadata.st_mode)
                or getattr(metadata, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            continue
        resolved = directory.resolve()
        if directory == root:
            if resolved != root:
                raise ValueError("codex_rollout_path_mismatch")
        elif resolved == root or not resolved.is_relative_to(root):
            continue
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    directories.append(Path(entry.path))
                elif (entry.is_file(follow_symlinks=False)
                      and Path(entry.name).match(f"rollout-*-{sid}.jsonl")):
                    paths.append(Path(entry.path))
    paths.sort()
    if not paths:
        raise ValueError("codex_rollout_missing")
    models: set[str] = set()
    efforts: set[str] = set()
    assistant_phases = None
    for path in paths:
        if not path.resolve().is_relative_to(root):
            raise ValueError("codex_rollout_path_mismatch")
        events = _read_jsonl(path)
        for event in events:
            payload = event.get("payload")
            for holder in (event, payload if isinstance(payload, dict) else {}):
                if "model" in holder and (not isinstance(holder["model"], str) or not holder["model"].strip()):
                    raise ValueError("codex_model_metadata_malformed")
            if event.get("type") == "turn_context" and isinstance(payload, dict):
                effort = payload.get("effort")
                if effort is not None:
                    if not isinstance(effort, str) or not effort.strip():
                        raise ValueError("codex_effort_metadata_malformed")
                    efforts.add(effort.strip().casefold())
            if (event.get("type") == "session_meta" and isinstance(payload, dict)
                    and "id" in payload and payload["id"] != sid):
                raise ValueError("codex_rollout_session_mismatch")
        models.update(_models(events))
        phases = _codex_assistant_phases(events, sid)
        if phases is not None:
            assistant_phases = phases if len(paths) == 1 else []
    evidence = {"provider": "codex", "session_id": sid, "paths": [str(path) for path in paths],
                "observed_models": sorted(models), "stdout_models": sorted(_models(_json_events(stdout))),
                "observed_efforts": sorted(efforts)}
    if assistant_phases is not None:
        evidence["assistant_phases"] = assistant_phases
    return evidence


_COPILOT_TOKENS = {
    "input_tokens": "inputTokens", "output_tokens": "outputTokens",
    "cache_read_tokens": "cacheReadTokens", "reasoning_tokens": "reasoningTokens",
}
_COPILOT_FIELDS = {**_COPILOT_TOKENS, "cache_write_tokens": "cacheWriteTokens"}
_COPILOT_USAGE_KEYS = (*_COPILOT_FIELDS, "nano_aiu")


def _copilot_is_subagent(event, data):
    return (event.get("agentId") not in (None, "main")
            or data.get("agentId") not in (None, "main")
            or data.get("parentToolCallId") is not None
            or data.get("initiator") == "sub-agent")


def _sum_usage(measurements, keys):
    return {key: sum(row[key] for row in measurements)
            if measurements and all(row.get(key) is not None for row in measurements) else None
            for key in keys}


def _copilot_usage(data, *, summary=False, error="copilot_model_unattributed"):
    """Normalize present fields. A missing field is unknown; explicit null is invalid."""
    fields = {alias: key for key, alias in _COPILOT_FIELDS.items()}
    if summary:
        fields.update({"total" + alias[0].upper() + alias[1:]: key
                       for key, alias in _COPILOT_FIELDS.items()})
        fields.update({key: key for key in _COPILOT_FIELDS})
    fields.update({"aiu": "nano_aiu", "totalNanoAiu": "nano_aiu"})
    usage = {}
    sources = (data, data["usage"]) if summary and "usage" in data else (data,)
    if isinstance(data.get("copilotUsage"), dict) and "totalNanoAiu" in data["copilotUsage"]:
        sources += ({"totalNanoAiu": data["copilotUsage"]["totalNanoAiu"]},)
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError(error)
        for alias in fields.keys() & source.keys():
            key, value = fields[alias], source[alias]
            if key == "nano_aiu":
                if _number(value) is None or value > sys.maxsize:
                    raise ValueError(error)
                # Compare decimal quantities in the same unit without float rounding.
                value = Fraction(str(value)) * (10**9 if alias == "aiu" else 1)
                if value > sys.maxsize:
                    raise ValueError(error)
            elif type(value) is not int or not 0 <= value <= sys.maxsize:
                raise ValueError(error)
            if key in usage and usage[key] != value:
                raise ValueError(error)
            usage[key] = value
    return usage


def _copilot_usage_number(value):
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else float(value)
    return value


def _reconcile_copilot_usage(settled, rows, *, exact=False, require_observed=False, error="copilot_model_unattributed"):
    for key in _COPILOT_USAGE_KEYS:
        values = [row[key] for row in rows if key in row]
        if not values:
            continue
        value = settled.get(key)
        measured = sum(values)
        if value is None:
            if require_observed:
                raise ValueError(error)
        elif value < measured or (exact and len(values) == len(rows) and value != measured):
            raise ValueError(error)


def _copilot_observed_agent(agent_id, invocation, is_subagent, invocation_agents, *, single_agent):
    if invocation is not None:
        candidates = invocation_agents.get(invocation, set())
        if len(candidates) != 1 or (agent_id is not None and agent_id not in candidates):
            raise ValueError("copilot_model_unattributed")
        return next(iter(candidates))
    if agent_id is None and not is_subagent and single_agent:
        return "main"
    return agent_id


def _reconcile_copilot_agent_usage(agents, observations, invocation_agents, *, native):
    by_agent_model, by_model = {}, {}
    for agent_id, invocation, is_subagent, model, _, usage in observations:
        if not usage:
            continue
        agent_id = _copilot_observed_agent(
            agent_id, invocation, is_subagent, invocation_agents, single_agent=agents.keys() == {"main"},
        )
        if agent_id not in agents:
            raise ValueError("copilot_model_unattributed")
        models = agents[agent_id]["models"]
        if model is None and len(models) == 1:
            model = next(iter(models))
        if model not in models:
            raise ValueError("copilot_model_unattributed")
        by_agent_model.setdefault((agent_id, model), []).append(usage)
        by_model.setdefault(model, []).append(usage)

    for (agent_id, model), rows in by_agent_model.items():
        settled = agents[agent_id]["models"][model]
        _reconcile_copilot_usage(settled, rows, exact=True, require_observed=True)
    if native:
        for model, rows in by_model.items():
            totals = _sum_usage(rows, _COPILOT_USAGE_KEYS)
            complete = {key: value for key, value in totals.items() if value is not None}
            parts = [agent["models"][model] for agent in agents.values() if model in agent["models"]]
            if _sum_usage(parts, complete) != complete:
                raise ValueError("copilot_model_unattributed")


def _reconcile_copilot_call_usage(calls, native_observations, legacy_observations,
                                  invocation_agents, *, single_agent):
    """Check legacy rows against validated native calls when they share an ID."""
    error = "copilot_usage_call_mismatch"
    api_ids = {call["api_call_id"]: index for index, call in enumerate(calls)}
    provider_ids = {call["provider_call_id"]: index for index, call in enumerate(calls)}
    for agent, invocation, is_subagent, model, holders, usage in legacy_observations:
        matches = []
        for holder in holders:
            for key, index in (("apiCallId", api_ids), ("providerCallId", provider_ids),
                               ("callId", None), ("call_id", None)):
                if key not in holder:
                    continue
                value = holder[key]
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(error)
                if index is None:
                    candidates = {lookup[value] for lookup in (api_ids, provider_ids) if value in lookup}
                    if len(candidates) > 1:
                        raise ValueError(error)
                    matches.append(next(iter(candidates), None))
                else:
                    matches.append(index.get(value))
            accounting = holder.get("accounting")
            if isinstance(accounting, dict) and "usageId" in accounting:
                value = accounting["usageId"]
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(error)
                matches.append(api_ids.get(value))
        matched = set(matches) - {None}
        if not matched:
            if matches:
                raise ValueError(error)
            continue
        if len(matched) != 1 or None in matches:
            raise ValueError(error)

        call_index = matched.pop()
        native_agent, native_invocation, native_is_subagent, native_model, native_holders, native_usage = (
            native_observations[call_index]
        )
        providers = [holder["provider"] for holder in (*holders, *native_holders) if "provider" in holder]
        if (any(not isinstance(value, str) or not value.strip() for value in providers)
                or len(set(providers)) > 1 or model not in (None, native_model)):
            raise ValueError(error)
        agent = _copilot_observed_agent(agent, invocation, is_subagent, invocation_agents, single_agent=single_agent)
        native_agent = _copilot_observed_agent(
            native_agent, native_invocation, native_is_subagent, invocation_agents, single_agent=single_agent,
        )
        if (agent is None or agent != native_agent
                or (invocation is not None and native_invocation is not None and invocation != native_invocation)
                or any(usage[key] != native_usage[key] for key in usage.keys() & native_usage.keys())):
            raise ValueError(error)


def _copilot_agents(agent_metrics, model_metrics, session_usage, models, observed_subagents):
    """Require participant coverage and reconcile it to every settled model total."""
    if not isinstance(agent_metrics, dict) or "main" not in agent_metrics:
        raise ValueError("copilot_model_unattributed")
    agents, parts = {}, {}
    for agent_id, entry in agent_metrics.items():
        metrics = entry.get("modelMetrics") if isinstance(entry, dict) else None
        name = entry.get("agentName", "main" if agent_id == "main" else None) if isinstance(entry, dict) else None
        if (not isinstance(agent_id, str) or not agent_id.strip() or not isinstance(metrics, dict) or not metrics
                or not isinstance(name, str) or not name.strip()):
            raise ValueError("copilot_model_unattributed")
        rows = {}
        for model, metric in metrics.items():
            usage = metric.get("usage") if isinstance(metric, dict) else None
            if model not in models or not isinstance(usage, dict):
                raise ValueError("copilot_model_unattributed")
            tokens = _copilot_usage(metric, summary=True)
            if not {"input_tokens", "output_tokens"} <= tokens.keys():
                raise ValueError("copilot_model_unattributed")
            rows[model] = tokens
            parts.setdefault(model, []).append(tokens)
        agents[agent_id] = {"agent_name": name, "models": rows}

    subagents = {agent_id: agent["agent_name"] for agent_id, agent in agents.items() if agent_id != "main"}
    for agent_id, name in observed_subagents:
        matches = [attributed_id for attributed_id, attributed_name in subagents.items()
                   if (agent_id is None or agent_id == attributed_id) and (name is None or name == attributed_name)]
        if len(matches) != 1:
            raise ValueError("copilot_model_unattributed")
    if parts.keys() != models or len(agents["main"]["models"]) != 1:
        raise ValueError("copilot_model_unattributed")
    if model_metrics is not None:
        if parts.keys() != model_metrics.keys():
            raise ValueError("copilot_model_unattributed")
        for model, settled in model_metrics.items():
            if _sum_usage(parts[model], settled) != settled:
                raise ValueError("copilot_model_unattributed")
    if _sum_usage([row for rows in parts.values() for row in rows], session_usage) != session_usage:
        raise ValueError("copilot_model_unattributed")
    return agents


def _copilot_event_agent(event):
    """The one agent that emitted an event, from every place the verifier reads it; None means main.

    Hook input is not read here: main's subagentStart/subagentStop hooks name
    the sub-agent they describe in input.agentId.
    """
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    holders = [event, data]
    if isinstance(data.get("usage"), dict):
        holders.append(data["usage"])
    if any(value is not None and (not isinstance(value, str) or not value.strip())
           for value in (holder.get("agentId") for holder in holders)):
        raise ValueError("copilot_model_unattributed")
    agents = {holder["agentId"] for holder in holders if holder.get("agentId") is not None}
    if len(agents) > 1:
        raise ValueError("copilot_model_unattributed")
    agent = next(iter(agents), None)
    return None if agent == "main" else agent


def _copilot_bound_subagents(events):
    """Sub-agents started exactly once by an earlier main-agent task call, one agent per call."""
    tasks, starts, duplicates = set(), {}, set()
    for event in events:
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        agent = _copilot_event_agent(event)
        if (event.get("type") == "tool.execution_start" and agent is None and data.get("toolName") == "task"
                and isinstance(data.get("toolCallId"), str) and data["toolCallId"].strip()):
            if data["toolCallId"] in tasks: duplicates.add(data["toolCallId"])
            tasks.add(data["toolCallId"])
        elif event.get("type") == "subagent.started" and isinstance(agent, str) and agent.strip() and agent != "main":
            starts.setdefault(agent, []).append(data.get("toolCallId") if data.get("toolCallId") in tasks else None)
    calls = [ids[0] for ids in starts.values() if len(ids) == 1 and ids[0] is not None]
    return {agent: ids[0] for agent, ids in starts.items()
            if len(ids) == 1 and ids[0] is not None and ids[0] not in duplicates and calls.count(ids[0]) == 1}


def _copilot_subagent_native_sessions(events, bindings):
    """Native session each bound sub-agent's own tool calls ran in; None when unrecorded."""
    owners = {agent: set() for agent in bindings}
    for event in events:
        data = event.get("data")
        agent = _copilot_event_agent(event)
        if (agent in owners and isinstance(data, dict)
                and event.get("type") in {"tool.execution_start", "tool.execution_complete"}
                and "ownerNativeSessionId" in data):
            owners[agent].add(data["ownerNativeSessionId"])
    if any(len(ids) > 1 or any(not isinstance(i, str) or not i.strip() for i in ids) for ids in owners.values()):
        raise ValueError("vscode_native_call_mismatch")
    return {agent: next(iter(ids)) if ids else None for agent, ids in owners.items()}


def _copilot_agents_from_calls(calls, call_agents, events, models):
    grouped = {}
    for call in calls:
        agent = call_agents.get(call["api_call_id"])
        if agent is None:
            raise ValueError("copilot_model_unattributed")
        grouped.setdefault(agent, {}).setdefault(call["model"], []).append(call["usage"])
    if "main" not in grouped or len(grouped["main"]) != 1 or set().union(*(set(m) for m in grouped.values())) != models:
        raise ValueError("copilot_model_unattributed")
    bindings = _copilot_bound_subagents(events)
    native_sessions = _copilot_subagent_native_sessions(events, bindings)
    # A started sub-agent without usage records is still reported, with no
    # billed model, so its usage stays visibly unknown instead of vanishing.
    for agent in bindings:
        grouped.setdefault(agent, {})
    agents = {}
    for agent, model_rows in grouped.items():
        rows = {model: _sum_usage(usages, _COPILOT_USAGE_KEYS) for model, usages in model_rows.items()}
        if agent == "main":
            agents[agent] = {"agent_name": "main", "models": rows}
            continue
        if agent not in bindings:
            raise ValueError("copilot_model_unattributed")
        lifecycle = {}
        for event in events:
            if _copilot_event_agent(event) == agent and event.get("type") in {
                    "subagent.started", "subagent.completed", "subagent.configured"}:
                lifecycle.setdefault(event["type"], []).append(event["data"])
        # A repeated lifecycle event is ambiguous; report its fields as unknown.
        lifecycle = {kind: rows[0] if len(rows) == 1 else {} for kind, rows in lifecycle.items()}
        started = lifecycle.get("subagent.started", {})
        name = started.get("agentName")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("copilot_model_unattributed")
        source = started.get("modelSelectionSource")
        requested = started.get("model") if source == "explicit_override" else None
        agents[agent] = {"agent_name": name, "models": rows,
                         "tool_call_id": bindings[agent], "display_name": started.get("agentDisplayName"),
                         "requested_model": requested, "selection_source": source,
                         "dispatched_model": lifecycle.get("subagent.completed", {}).get("firstDispatchedModel"),
                         "configured_effort": lifecycle.get("subagent.configured", {}).get("reasoningEffort"),
                         # True: the accounting stream equals the native session of the
                         # agent's own tool calls; None: no tool call recorded it.
                         "accounting_source_bound": True if rows and native_sessions[agent] is not None else None,
                         "model_matches_request": None if requested is None or not rows else set(rows) == {requested}}
    return agents


def _copilot_root(state_root):
    from .copilot_session_state import copilot_home
    return (Path(state_root).expanduser() if state_root is not None
            else copilot_home() / "session-state").resolve()


def _match_vscode_dispatch_usage(events, session_id, model_calls=None, attribution=None, checkpoint=None):
    """Validate native accounting and match it to every AHP call when supplied."""
    pending = {} if model_calls is None else {call["apiCallId"]: call for call in model_calls}
    if model_calls is not None and (len(pending) != len(model_calls)
                                    or len({call["providerCallId"] for call in model_calls}) != len(model_calls)):
        raise ValueError("vscode_model_call_duplicate")

    verified = []
    api_ids, provider_ids = set(), set()
    turns = {}
    bindings = _copilot_bound_subagents(events)
    native_sessions = _copilot_subagent_native_sessions(events, bindings)
    sources = {None: session_id}
    counts = {session_id: 0}
    watermarks = None
    shutdown = False
    checkpointed = False
    started = set()
    for event in events:
        kind, data = event.get("type"), event["data"]
        if shutdown:
            raise ValueError("vscode_event_after_shutdown")
        agent = _copilot_event_agent(event)
        if kind == "subagent.started" and agent in bindings:
            started.add(agent)
        if kind in {"assistant.turn_start", "assistant.turn_end", "session.usage_record"}:
            if agent is not None and agent not in started:
                raise ValueError("vscode_native_turn_mismatch")
            state = turns.setdefault(agent, {"active": None, "completed": False, "usage": False, "seen": set()})
        if kind == "assistant.turn_start":
            if state["active"] is not None and not state["completed"]:
                raise ValueError("vscode_native_turn_mismatch")
            turn = data.get("turnId")
            if not isinstance(turn, str) or not turn or turn in state["seen"]:
                raise ValueError("vscode_native_turn_invalid")
            state.update(active=turn, completed=False, usage=False)
            state["seen"].add(turn)
        elif kind == "assistant.turn_end":
            if (state["active"] is None or data.get("turnId") != state["active"]
                    or state["completed"] or not state["usage"]):
                raise ValueError("vscode_native_turn_mismatch")
            state["completed"] = True
        elif kind == "session.usage_checkpoint" and "totalNanoAiu" in data:
            checkpointed = True
            rows = [call["usage"] for call in verified]
            if isinstance(checkpoint, dict):
                checkpoint["covered_calls"] = len(rows)
            if any(row.get("nano_aiu") is None for row in rows):
                raise ValueError("vscode_native_usage_checkpoint_unverifiable")
            try:
                total = Fraction(str(data["totalNanoAiu"]))
            except (ValueError, TypeError, ZeroDivisionError):
                raise ValueError("vscode_native_usage_checkpoint_mismatch") from None
            if total != sum(row["nano_aiu"] for row in rows):
                raise ValueError("vscode_native_usage_checkpoint_mismatch")
        elif kind == "session.shutdown":
            shutdown = True
            if "usageAccountingWatermarks" in data:
                watermarks = data["usageAccountingWatermarks"]
                if (not isinstance(watermarks, dict) or watermarks.keys() != counts.keys()
                        or any(type(value) is not int for value in watermarks.values())):
                    raise ValueError("vscode_native_usage_watermark_invalid")
        elif kind == "session.usage_record":
            usage = data.get("usage")
            accounting = usage.get("accounting") if isinstance(usage, dict) else None
            api_call_id = accounting.get("usageId") if isinstance(accounting, dict) else None
            if not isinstance(api_call_id, str) or not api_call_id.strip():
                raise ValueError("vscode_native_call_mismatch")
            provider_call_id, model = usage.get("providerCallId"), usage.get("model")
            if (not isinstance(provider_call_id, str) or not provider_call_id.strip()
                    or not isinstance(model, str) or not model.strip()
                    or api_call_id in api_ids or provider_call_id in provider_ids):
                raise ValueError("vscode_native_call_mismatch")
            api_ids.add(api_call_id)
            provider_ids.add(provider_call_id)
            source = accounting.get("sourceSessionId")
            if agent is not None:
                if (model_calls is not None or not isinstance(source, str) or not source.strip()
                        or source == session_id or (agent in sources and sources[agent] != source)
                        or any(other != agent and value == source for other, value in sources.items())):
                    raise ValueError("vscode_native_call_mismatch")
                if native_sessions[agent] is not None and source != native_sessions[agent]:
                    raise ValueError("vscode_native_call_mismatch")
                sources[agent] = source
                counts.setdefault(source, 0)
            elif source != session_id:
                raise ValueError("vscode_native_call_mismatch")
            sequence = counts[source] + 1
            if (state["active"] is None or state["completed"]
                    or type(accounting.get("sequence")) is not int or accounting["sequence"] != sequence
                    or any(type(usage.get(field)) is not int for field in ("inputTokens", "outputTokens"))):
                raise ValueError("vscode_native_call_mismatch")
            if model_calls is not None:
                call = pending.pop(api_call_id, None)
                if call is None or any(usage.get(field) != call[field]
                                       for field in ("providerCallId", "model", "inputTokens", "outputTokens")):
                    raise ValueError("vscode_native_call_mismatch")
            if any(field.endswith("Tokens") and value is not None and
                   (type(value) is not int or not 0 <= value <= sys.maxsize) for field, value in usage.items()):
                raise ValueError("vscode_native_token_invalid")
            verified.append({
                "api_call_id": api_call_id,
                "provider_call_id": provider_call_id,
                "sequence": sequence,
                "model": model,
                "usage": _copilot_usage(usage, error="vscode_native_token_invalid"),
            })
            counts[source] = sequence
            if isinstance(attribution, dict):
                attribution[api_call_id] = agent if agent is not None else "main"
            state["usage"] = True
            state["completed"] = False

    if isinstance(checkpoint, dict):
        checkpoint["total_calls"] = len(verified)
    if checkpointed and any(call["usage"].get("nano_aiu") is None for call in verified):
        raise ValueError("vscode_native_usage_checkpoint_unverifiable")
    if (pending or not verified or any(not state["completed"] for state in turns.values())
            or (watermarks is not None and any(counts[source] != value for source, value in watermarks.items()))):
        raise ValueError("vscode_native_usage_missing_or_ambiguous")
    if shutdown:
        error = "vscode_shutdown_usage_mismatch"
        rows = [call["usage"] for call in verified]
        _reconcile_copilot_usage(_copilot_usage(data, summary=True, error=error), rows, exact=True, error=error)
        if "modelMetrics" in data:
            metrics = data["modelMetrics"]
            if not isinstance(metrics, dict) or metrics.keys() != {call["model"] for call in verified}:
                raise ValueError("vscode_shutdown_usage_invalid")
            for model, metric in metrics.items():
                if not isinstance(metric, dict):
                    raise ValueError("vscode_shutdown_usage_invalid")
                model_rows = [call["usage"] for call in verified if call["model"] == model]
                _reconcile_copilot_usage(_copilot_usage(metric, summary=True, error=error),
                                         model_rows, exact=True, error=error)
    return verified


def _copilot_telemetry(repo_root, session_id, *, provider, expected_profile, state_root, model_calls=None):
    """Read only the named native session, never the newest session or stdout.

    workspace.yaml distinguishes CLI from VS Code in their shared runtime.
    Shutdown modelMetrics are cumulative; assistant.usage is a fallback, never
    added to those same totals. Missing measurements remain unknown.
    """
    from .copilot_session_state import PROVIDER_BY_CLIENT
    sid = _safe_session_id(session_id)
    root = Path(repo_root).resolve()
    directory = _copilot_root(state_root) / sid
    if directory.resolve() != directory:
        raise ValueError("copilot_session_path_mismatch")
    fields = {}
    workspace = directory / "workspace.yaml"
    if workspace.resolve() != workspace:
        raise ValueError("copilot_workspace_path_mismatch")
    for line in workspace.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"(id|client_name):\s*(.*?)\s*", line)
        if match:
            key, value = match.groups()
            if key in fields:
                raise ValueError("copilot_workspace_ambiguous")
            fields[key] = value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value
    if fields.get("id") != sid or PROVIDER_BY_CLIENT.get(fields.get("client_name")) != provider:
        raise ValueError("copilot_session_or_provider_mismatch")
    path = directory / "events.jsonl"
    if path.resolve() != path:
        raise ValueError("copilot_transcript_path_mismatch")
    events = _read_jsonl(path)
    starts = [event for event in events if event.get("type") == "session.start"]
    if len(starts) != 1 or events[0] is not starts[0] or starts[0].get("data", {}).get("sessionId") != sid:
        raise ValueError("copilot_session_binding_missing_or_ambiguous")
    context = starts[0]["data"].get("context")
    if not isinstance(context, dict) or not (context.get("cwd") or context.get("gitRoot")):
        raise ValueError("copilot_repository_binding_missing")
    selected, responses, auto_tiers, event_ids = set(), set(), set(), set()
    fusion_tiers = set()
    if sum(event.get("type") == "session.shutdown" for event in events) > 1:
        raise ValueError("copilot_shutdown_ambiguous")
    session_usage, agent_metrics, model_metrics = {}, None, None
    observed_subagents, subagent_invocations = set(), set()
    invocation_agents = {}
    bound_subagents = _copilot_bound_subagents(events)
    started_subagents = set()
    legacy_observations, native_observations = [], []
    for event in events:
        data = event.get("data")
        if not isinstance(data, dict):
            raise ValueError("copilot_event_data_malformed")
        if "id" in event:
            if not isinstance(event["id"], str) or not event["id"] or event["id"] in event_ids:
                raise ValueError("copilot_event_id_ambiguous")
            event_ids.add(event["id"])
        inner, context = data.get("input", {}), data.get("context", {})
        agent = _copilot_event_agent(event)
        if event.get("type") == "subagent.started" and agent in bound_subagents:
            started_subagents.add(agent)
        own_hook = None
        if agent in bound_subagents:
            # A bound sub-agent's events start after its subagent.started. Its
            # hooks carry its own sessionId and must name main as parent and
            # its own task call, whatever sessionId they carry.
            if agent not in started_subagents:
                raise ValueError("copilot_event_session_mismatch")
            if event.get("type") == "hook.start":
                if (not isinstance(inner, dict) or inner.get("sessionId", agent) != agent
                        or inner.get("agentId", agent) != agent or inner.get("parentAgentId", sid) != sid
                        or data.get("parentToolCallId") != bound_subagents[agent]):
                    raise ValueError("copilot_event_session_mismatch")
                own_hook = inner
        elif (event.get("type") == "hook.start" and isinstance(inner, dict)
              and inner.get("agentId") not in (None, "main")):
            # A main hook about a sub-agent must name a started bound sub-agent of this session.
            if (inner["agentId"] not in started_subagents or inner.get("parentAgentId") != sid
                    or inner.get("sessionId", sid) != sid):
                raise ValueError("copilot_event_session_mismatch")
        for holder in (event, data, inner if isinstance(inner, dict) else {}):
            for key in ("sessionId", "session_id"):
                if key in holder and holder[key] != sid and not (holder is own_hook and key == "sessionId"):
                    raise ValueError("copilot_event_session_mismatch")
        for holder, keys in ((data, ("workingDirectory",)), (inner, ("cwd",)), (context, ("cwd", "gitRoot"))):
            if isinstance(holder, dict):
                for key in keys:
                    if key in holder and (not isinstance(holder[key], str) or not holder[key].strip()
                                          or Path(holder[key]).resolve() != root):
                        raise ValueError("copilot_event_repository_mismatch")
        kind = event.get("type")
        lifecycle = isinstance(kind, str) and kind.startswith("subagent.")
        usage_record = data.get("usage") if kind == "session.usage_record" else None
        if kind == "session.usage_record" and not isinstance(usage_record, dict):
            raise ValueError("copilot_model_unattributed")
        holders = (event, data, usage_record) if usage_record is not None else (event, data)
        agent_ids = [holder["agentId"] for holder in holders if "agentId" in holder]
        invocations = [holder["parentToolCallId"] for holder in holders if "parentToolCallId" in holder]
        if (any(value is not None and (not isinstance(value, str) or not value.strip())
                for value in (*agent_ids, *invocations))
                or len(set(agent_ids) - {None}) > 1 or len(set(invocations) - {None}) > 1):
            raise ValueError("copilot_model_unattributed")
        agent_id = next((value for value in agent_ids if value is not None), None)
        invocation = next((value for value in invocations if value is not None), None)
        is_subagent = lifecycle or any(_copilot_is_subagent(event, holder) for holder in holders)
        if any(holder.get("initiator") == "main-agent" for holder in holders):
            if is_subagent:
                raise ValueError("copilot_model_unattributed")
            agent_id = "main"
        if is_subagent:
            name = data.get("agentName") if lifecycle else None
            if agent_id == "main" or (name is not None and (not isinstance(name, str) or not name.strip())):
                raise ValueError("copilot_model_unattributed")
            observed_subagents.add((agent_id, name))
            if invocation is not None:
                subagent_invocations.add(invocation)
                if agent_id is not None:
                    invocation_agents.setdefault(invocation, set()).add(agent_id)
        if usage_record is not None or kind == "assistant.usage":
            source = usage_record if usage_record is not None else data
            model = source.get("model")
            if "model" in source:
                if not isinstance(model, str) or not model.strip():
                    raise ValueError("copilot_model_metadata_malformed")
                responses.add(model)
            observations = native_observations if usage_record is not None else legacy_observations
            observations.append((agent_id, invocation, is_subagent, model, holders, _copilot_usage(source)))
        # Message content and tool output cannot supply model/usage evidence.
        if kind not in {"session.start", "session.resume", "session.model_change",
                                     "assistant.message", "assistant.usage", "session.shutdown"}:
            continue
        model_change = kind == "session.model_change" and "newModel" in data
        metadata = [("selectedModel", selected), ("responseModel", responses), ("autoTier", auto_tiers)]
        if data.get("fusionTier") is not None:
            metadata.append(("fusionTier", fusion_tiers))
        if model_change:
            metadata.append(("newModel", selected))
        for key, target in metadata:
            if key in data and not (model_change and key == "autoTier" and data[key] is None):
                if not isinstance(data[key], str) or not data[key].strip():
                    raise ValueError("copilot_model_metadata_malformed")
                target.add(data[key])
        if kind == "session.shutdown":
            agent_metrics = data.get("agentMetrics")
            if "agentMetrics" in data and not isinstance(agent_metrics, dict):
                raise ValueError("copilot_model_unattributed")
            session_usage = _copilot_usage(data, summary=True)
            if "modelMetrics" in data:
                metrics = data["modelMetrics"]
                if not isinstance(metrics, dict) or not metrics:
                    raise ValueError("copilot_model_metrics_malformed")
                model_metrics = {}
                for model, metric in metrics.items():
                    if not isinstance(model, str) or not model.strip() or not isinstance(metric, dict):
                        raise ValueError("copilot_model_metrics_malformed")
                    responses.add(model)
                    model_metrics[model] = _copilot_usage(metric, summary=True)
    native_calls = None
    call_agents, call_checkpoint = {}, {}
    if model_calls is not None or native_observations:
        try:
            native_calls = _match_vscode_dispatch_usage(events, sid, model_calls, call_agents, call_checkpoint)
            _reconcile_copilot_call_usage(
                native_calls, native_observations, legacy_observations, invocation_agents,
                single_agent=not observed_subagents and (agent_metrics is None or agent_metrics.keys() == {"main"}),
            )
        except ValueError as exc:
            if provider == "github-copilot":
                # Use the existing CLI hold path for invalid accounting evidence.
                raise ValueError(f"{exc}: copilot_model_unattributed") from exc
            raise
    fusion = expected_profile in COPILOT_FUSION_PROFILES
    if fusion:
        tier = expected_profile.split(":")[1]
        start = starts[0]["data"]
        if (provider != "github-copilot" or start.get("selectedModel") != "fusion"
                or start.get("fusionTier") != tier or fusion_tiers != {tier}
                or selected != {"fusion"} or auto_tiers):
            raise ValueError("copilot_fusion_tier_unverified")
    elif fusion_tiers or any(is_fusion_request(name) for name in selected):
        raise ValueError("copilot_fusion_profile_mismatch")
    markers = {"auto", "auto:balance", "auto:intelligence", "fusion"}
    models = responses | (selected - markers)
    if (not models or not responses or responses & markers or "deterministic" in models
            or any(model.startswith("auto:") or is_fusion_request(model) for model in models)):
        raise ValueError("copilot_model_missing_or_conflicting")
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) for name in models):
        raise ValueError("copilot_concrete_model_invalid")
    if expected_profile is not None:
        if not isinstance(expected_profile, str) or not expected_profile.strip():
            raise ValueError("expected_profile_invalid")
        if expected_profile in ("auto:balance", "auto:intelligence"):
            tier = expected_profile.split(":")[1]
            if selected & (markers - {"auto", expected_profile}) or auto_tiers - {tier}:
                raise ValueError("copilot_auto_tier_mismatch")
            if auto_tiers != {tier} and expected_profile not in selected:
                raise ValueError("copilot_auto_tier_missing")
        elif not fusion and (models != {expected_profile} or selected & markers):
            # A fixed model is a restriction on every agent, subagents included.
            raise ValueError("copilot_profile_mismatch")
    if native_calls is not None and models != {call["model"] for call in native_calls}:
        raise ValueError("copilot_model_unattributed")

    if model_metrics is not None:
        _reconcile_copilot_usage(session_usage, list(model_metrics.values()), exact=True)
    streams = (native_observations, legacy_observations)
    # Reconcile each stream with settlement without adding the two streams together.
    for observations in streams:
        native = observations is native_observations
        error = "vscode_shutdown_usage_mismatch" if native and native_calls is not None else "copilot_model_unattributed"
        _reconcile_copilot_usage(session_usage, [row[-1] for row in observations], exact=native, error=error)
        if model_metrics is not None:
            for model, settled in model_metrics.items():
                rows = [usage for _, _, _, observed_model, _, usage in observations
                        if observed_model == model or (observed_model is None and len(models) == 1)]
                _reconcile_copilot_usage(settled, rows, exact=native, error=error)

    agents, from_calls = None, False
    if observed_subagents or agent_metrics is not None or len(models) > 1:
        if model_metrics is None and not native_observations and not (len(models) == 1 and session_usage):
            raise ValueError("copilot_model_unattributed")
        from_calls = agent_metrics is None and native_calls is not None and not legacy_observations
        if from_calls:
            # Without shutdown agent metrics, every agent must be main or a bound sub-agent.
            for event in events:
                agent_id = _copilot_event_agent(event)
                if agent_id is not None and agent_id not in bound_subagents:
                    raise ValueError("copilot_model_unattributed")
            agents = _copilot_agents_from_calls(native_calls, call_agents, events, models)
        else:
            agents = _copilot_agents(agent_metrics, model_metrics, session_usage, models, observed_subagents)
        if len(subagent_invocations) > len(agents) - 1 or any(len(ids) != 1 for ids in invocation_agents.values()):
            raise ValueError("copilot_model_unattributed")
        for observations in streams:
            if from_calls and observations is native_observations:
                continue
            _reconcile_copilot_agent_usage(agents, observations, invocation_agents,
                                           native=observations is native_observations)
        model = next(iter(agents["main"]["models"]))
    else:
        model = next(iter(models))
    if len(auto_tiers) > 1 or len(selected & (markers - {"auto"})) > 1:
        raise ValueError("copilot_auto_tier_conflict")
    if any(name.startswith("auto:") and auto_tiers - {name.split(":")[1]} for name in selected):
        raise ValueError("copilot_auto_tier_conflict")
    # Prefer native per-call usage. Legacy shutdown totals replace turn usage
    # when present; an omitted measurement in the selected source stays unknown.
    measurements = ([call["usage"] for call in native_calls] if native_calls is not None
                    else list(model_metrics.values()) if model_metrics is not None
                    else [session_usage] if session_usage
                    else [observation[-1] for observation in legacy_observations])
    totals = _sum_usage(measurements, _COPILOT_USAGE_KEYS)
    usage = dict.fromkeys(_USAGE_ALIASES)
    for key, total in totals.items():
        if native_calls is not None and total is not None and total > sys.maxsize:
            raise ValueError("vscode_native_token_invalid")
        if key in usage or total is not None:
            usage[key] = _copilot_usage_number(total)
    for agent in (agents or {}).values():
        for usage_row in agent["models"].values():
            for key in _COPILOT_USAGE_KEYS:
                usage_row[key] = _copilot_usage_number(usage_row.get(key))
    evidence = {"provider": provider, "session_id": sid, "events_path": str(path),
                "workspace_path": str(workspace), "selected_models": sorted(selected),
                "response_models": sorted(responses), "auto_tiers": sorted(auto_tiers), "agents": agents}
    if fusion:
        if not measurements or any(usage.get(k) is None for k in ("input_tokens", "output_tokens")):
            raise ValueError("copilot_model_unattributed")
        evidence["fusion_tier"] = tier
    if from_calls:
        # True only when the last nano-AIU checkpoint covers every call; otherwise unknown.
        covered = call_checkpoint.get("covered_calls")
        evidence["usage_checkpoint_reconciled"] = (
            True if covered is not None and covered == call_checkpoint.get("total_calls") else None)
    if model_calls is not None:
        for call in native_calls:
            call["usage"] = {key: _copilot_usage_number(call["usage"].get(key)) for key in _COPILOT_USAGE_KEYS}
        evidence["model_calls"] = native_calls
        if len(native_calls) == 1:
            evidence["api_call_id"] = native_calls[0]["api_call_id"]
            evidence["provider_call_id"] = native_calls[0]["provider_call_id"]
    return {"effective_model": model, "usage": usage, "model_evidence": evidence}


def verify_vscode_session_telemetry(repo_root, session_id, *, expected_profile=None, copilot_state_root=None) -> dict:
    """Verify one VS Code envelope against that session's native telemetry.

    This is a read-only verifier, never a Copilot CLI launch or lifecycle proof.
    The state-root override names the session-state directory, not COPILOT_HOME.
    """
    result = {"verified": False, "model_verified": False, "effective_model": None,
              "usage": dict.fromkeys(_USAGE_ALIASES), "reason": None}
    try:
        sid = _safe_session_id(session_id)
        root = Path(repo_root).resolve()
        path = root / "artifacts/runtime/sessions" / sid / "session-envelope.json"
        if path.resolve() != path:
            raise ValueError("vscode_envelope_path_mismatch")
        envelope = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
        if (not isinstance(envelope, dict) or envelope.get("session_id") != sid
                or envelope.get("provider") != "github-copilot-vscode"):
            raise ValueError("vscode_envelope_session_or_provider_mismatch")
        binding = envelope.get("repo_binding")
        if binding is not None or envelope.get("schema_version") == "1.1":
            if (not isinstance(binding, dict) or binding.get("source") != "vscode_session_start"
                    or not isinstance(binding.get("consumer_root"), str)
                    or not binding["consumer_root"].strip() or Path(binding["consumer_root"]).resolve() != root):
                raise ValueError("vscode_envelope_repository_mismatch")
        telemetry = _copilot_telemetry(root, sid, provider="github-copilot-vscode",
                                       expected_profile=expected_profile, state_root=copilot_state_root)
        telemetry["model_evidence"]["envelope_path"] = str(path)
        result.update(telemetry, verified=True, model_verified=True)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        result["reason"] = f"{type(exc).__name__}: {exc}"
    return result


def read_vscode_chat_session(path, *, expected_profile=None) -> dict:
    """Replay a VS Code chatSessions/<sid>.jsonl log and report its models.

    Main requests carry the server's resolvedModel. Sub-agent models are what
    VS Code dispatched (host record), never a server-confirmed model, so
    host_record_match can be True while verified stays False.
    """
    state = {}
    with open(path, encoding="utf-8") as session:
        for line in session:
            o = json.loads(line)
            kind = o["kind"]
            if kind == 0:
                state = o["v"]
            elif kind in (1, 2):
                parent = state
                for key in o["k"][:-1]:
                    parent = parent[key]
                last = o["k"][-1]
                if kind == 1:
                    if "v" in o:
                        parent[last] = o["v"]
                    elif isinstance(parent, list):
                        if -len(parent) <= last < len(parent):
                            del parent[last]
                    else:
                        parent.pop(last, None)
                else:
                    arr = parent[last]
                    if o.get("i") is not None:
                        del arr[o["i"]:]
                    # VS Code pushes the items of v (push(...v)), so a list is spread.
                    if "v" in o:
                        value = o["v"]
                        arr.extend(value if isinstance(value, list) else [value])
            else:
                raise ValueError(f"Unknown session operation kind: {kind}")

    requests = []
    subagents = []
    for n, req in enumerate(state["requests"]):
        requests.append({
            "index": n,
            "requested_model": req.get("modelId"),
            "resolved_model": ((req.get("result") or {}).get("metadata") or {}).get("resolvedModel"),
            "prompt_tokens": req.get("promptTokens"),
            "output_tokens": req.get("completionTokens"),
            "credits": req.get("copilotCredits"),
        })
        for item in req.get("response") or []:
            if not isinstance(item, dict):
                continue
            tsd = item.get("toolSpecificData")
            if not isinstance(tsd, dict) or tsd.get("kind") != "subagent":
                continue
            host = tsd.get("modelId")
            bare = host.split("/", 1)[-1] if host else None
            matches = None if expected_profile is None or bare in (None, "auto") else bare == expected_profile
            subagents.append({
                "request_index": n,
                "agent_name": tsd.get("agentName"),
                "host_model": host,
                "host_model_name": tsd.get("modelName"),
                "matches_expected": matches,
                "model_verified": False,
            })

    matches = [agent["matches_expected"] for agent in subagents]
    host_record_match = (None if expected_profile is None or not subagents or None in matches
                         else all(matches))
    if False in matches:
        host_record_match = False
    # verified means every model in the session is server-confirmed. Sub-agents
    # carry only the host record, so a session with any sub-agent never is.
    if not requests:
        reason = "no_requests"
    elif any(not req["resolved_model"] for req in requests):
        reason = "request_model_unresolved"
    elif expected_profile is not None and not subagents:
        reason = "no_subagents"
    elif False in matches:
        reason = "subagent_model_mismatch"
    elif expected_profile is not None and None in matches:
        reason = "subagent_model_unknown"
    elif subagents:
        reason = "subagent_model_host_record_only"
    else:
        reason = None
    return {
        "source": "vscode_chat_session",
        "session_id": state.get("sessionId"),
        "expected_profile": expected_profile,
        "requests": requests,
        "subagents": subagents,
        "subagent_model_evidence": "host_record",
        "host_record_match": host_record_match,
        "verified": reason is None,
        "reason": reason,
    }


_CLAUDE_MODEL_USAGE = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_tokens": "cacheReadInputTokens",
    "cache_write_tokens": "cacheCreationInputTokens",
    "cost_usd": "costUSD",
}


def _usage_value(sources, aliases):
    """Return presence and value, preserving invalid or conflicting observations."""
    values = [_number(source[name]) for source in sources for name in aliases if name in source]
    if not values:
        return False, None
    if any(value is None for value in values):
        return True, None
    exact = [Fraction(str(value)) for value in values]
    return True, values[0] if all(value == exact[0] for value in exact) else None


def _observations(result, *, parse_stdout=True):
    """Read Claude JSON, Codex JSONL, or normalized executor observations.

    Codex's turn usage is per turn; a missing measurement makes its sum unknown.
    Metadata-only events do not contribute usage. Every model observation must
    agree, including Claude modelUsage keys and normalized executor evidence.
    No requested profile is used as evidence of an effective model.
    """
    stdout = result.get("stdout", "") if parse_stdout else ""
    events = _json_events(stdout)
    aliases = dict(_USAGE_ALIASES)
    if any(any(name in event or isinstance(event.get("usage"), dict) and name in event["usage"]
               for name in ("cache_write_tokens", "cache_creation_input_tokens"))
           or isinstance(event.get("modelUsage"), dict) and any(
               isinstance(row, dict) and "cacheCreationInputTokens" in row
               for row in event["modelUsage"].values()) for event in events):
        aliases["cache_write_tokens"] = ("cache_write_tokens", "cache_creation_input_tokens")
    models = _models([*events, result])
    evidence = result.get("model_evidence")
    if isinstance(evidence, dict):
        models.update(evidence.get("observed_models", []))
    measurements = []
    for event in events:
        model_usage = event.get("modelUsage")
        has_model_usage = isinstance(model_usage, dict) and any(
            isinstance(row, dict) and any(name in row for name in _CLAUDE_MODEL_USAGE.values())
            for row in model_usage.values())
        if (event.get("type") not in ("turn.completed", "turn.failed", "result")
                and "usage" not in event and not has_model_usage
                and not any(name in event for names in aliases.values() for name in names)):
            continue
        source = event.get("usage")
        source = source if isinstance(source, dict) else {}
        details = source.get("output_tokens_details")
        sources = [source, event]
        if isinstance(details, dict):
            sources.append(details)
        measurement = {}
        for key, names in aliases.items():
            present, value = _usage_value(sources, names)
            model_field = _CLAUDE_MODEL_USAGE.get(key)
            if model_field and "modelUsage" in event:
                model_usage = event["modelUsage"]
                if not isinstance(model_usage, dict) or not model_usage:
                    value = None
                else:
                    rows = list(model_usage.values())
                    if any(not isinstance(row, dict) for row in rows):
                        value = None
                    elif any(model_field in row for row in rows):
                        values = [_number(row.get(model_field)) for row in rows]
                        if any(item is None for item in values):
                            value = None
                        else:
                            total = sum((Fraction(str(item)) for item in values), Fraction())
                            if present:
                                if value is None or Fraction(str(value)) != total:
                                    value = None
                            else:
                                value = _number(total if key == "cost_usd" else sum(values))
            measurement[key] = value
        measurements.append(measurement)
    usage = {
        key: None if not measurements or any(turn[key] is None for turn in measurements)
        else _number(sum((Fraction(str(turn[key])) for turn in measurements), Fraction()) if key == "cost_usd"
                     else sum(turn[key] for turn in measurements))
        for key in aliases
    }
    normalized = result.get("usage")
    if isinstance(normalized, Mapping):
        for key in usage:
            # Executor timing can measure the whole attempt independently.
            # Normalized cost/tokens must not hide an unknown contributing turn.
            if key in normalized and (not measurements or usage[key] is not None or key == "duration_ms"):
                reported = _number(normalized[key])
                if measurements and key != "duration_ms" and (reported is None or Fraction(str(reported)) != Fraction(str(usage[key]))):
                    usage[key] = None
                else:
                    usage[key] = reported
    return (next(iter(models)) if len(models) == 1 else None), {key: (float(value) if isinstance(value, (Decimal, Fraction)) else _number(value)) for key, value in usage.items()}


def _model_matches(platform, profile, model):
    if not isinstance(model, str):
        return False
    if platform == "claude" and profile in ("haiku", "sonnet", "opus"):
        return model.startswith(f"claude-{profile}-") and len(model) > len(f"claude-{profile}-")
    if platform == "copilot" and profile in ("auto:balance", "auto:intelligence", *COPILOT_FUSION_PROFILES):
        return (bool(model.strip()) and not is_fusion_request(model)
                and model not in ("auto", "auto:balance", "auto:intelligence", "deterministic"))
    return model == profile


_AGY_MODEL_RE = re.compile(rb"gemini-[0-9.]+-[a-z]+(?:-[a-z]+)*|claude-[a-z]+-5-5(?:-[a-z]+)*")
# agy 1.5.10 conversation records: each generation row names only the base
# model it called; one large row holds the session's configuration, including
# the configured model id (base + effort). Observed, not a documented format.
_AGY_GENERATION_ROW_MAX = 20000


def _antigravity_result(stdout):
    lines = [line for line in stdout.splitlines() if line.strip().startswith("{")]
    try:
        payload = json.loads(lines[-1])
    except (ValueError, IndexError) as exc:
        raise ValueError("antigravity_result_missing") from exc
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise ValueError("antigravity_result_not_success")
    return payload


def _antigravity_evidence(stdout, conversations_root, profile):
    """Bind the run to its conversation record and verify the called model."""
    payload = _antigravity_result(stdout)
    cid = _safe_session_id(payload.get("conversation_id"))
    root = (Path(conversations_root).expanduser() if conversations_root is not None
            else Path.home() / ".gemini" / "antigravity-cli" / "conversations").resolve()
    path = root / f"{cid}.db"
    if path.resolve() != path or not path.is_file():
        raise ValueError("antigravity_conversation_missing")
    import sqlite3
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        blobs = [row[0] for row in db.execute("select data from gen_metadata")]
    except sqlite3.Error as exc:
        raise ValueError("antigravity_conversation_unreadable") from exc
    finally:
        db.close()
    generations, configured = [], set()
    for blob in blobs:
        blob = blob if isinstance(blob, bytes) else str(blob).encode()
        names = {m.decode() for m in _AGY_MODEL_RE.findall(blob)}
        if len(blob) < _AGY_GENERATION_ROW_MAX:
            generations.append(names)
        else:
            configured |= names
    base = re.sub(r"-(?:low|medium|high|xhigh)$", "", profile)
    called = set().union(*generations) if generations else set()
    if not generations or not called or called - {base, profile} or profile not in configured:
        raise ValueError("antigravity_profile_mismatch")
    tokens = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    usage = dict.fromkeys(_USAGE_ALIASES)
    for key, alias in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                       ("cache_read_tokens", "cache_read_tokens"), ("reasoning_tokens", "thinking_tokens")):
        usage[key] = _number(tokens.get(alias))
    return profile, usage, {"provider": "antigravity", "session_id": cid, "path": str(path),
                            "generations": len(generations), "called_models": sorted(called),
                            "configured_model": profile}


def _cli(name):
    """Resolve a model CLI: MODEL_SELECT_<NAME>_BIN, else PATH (.cmd shim first).

    The prompt goes to these CLIs on stdin, never argv, so a .cmd shim cannot
    reinterpret task text.
    """
    found = (os.environ.get(f"MODEL_SELECT_{name.upper()}_BIN") or shutil.which(f"{name}.cmd")
             or shutil.which(name))
    if not found:
        raise ValueError(f"{name}_executable_required")
    return found


_NPM_COPILOT_ARCH = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def _npm_native_copilot(shim):
    """Return the native binary an npm ``copilot.cmd`` shim would launch.

    npm installs only batch/PowerShell shims on PATH; the shim runs
    ``npm-loader.js``, which spawns ``@github/copilot-win32-<arch>/copilot.exe``.
    The candidates are fixed paths next to the shim, never derived from task
    text, and the shim itself is never executed.
    """
    arch = _NPM_COPILOT_ARCH.get(platform.machine().casefold())
    if shim is None or arch is None:
        return None
    modules = Path(shim).resolve().parent / "node_modules" / "@github"
    package = f"copilot-win32-{arch}"
    for candidate in (modules / "copilot" / "node_modules" / "@github" / package / "copilot.exe",
                      modules / package / "copilot.exe"):
        if not candidate.is_symlink() and candidate.is_file():
            return str(candidate)
    return None


def _vscode_node(cwd):
    if os.name != "nt":
        return shutil.which("node")
    excluded = {os.path.normcase(os.path.realpath(os.getcwd())),
                os.path.normcase(os.path.realpath(cwd))}
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        directory = os.path.realpath(entry)
        if os.path.normcase(directory) in excluded:
            continue
        candidate = os.path.join(directory, "node.exe")
        if os.path.isfile(candidate):
            return candidate
    return None


def _vscode_executor(profile, task, cwd, state_root):
    """Send one turn to an operator-selected local Agent Host and verify SDK evidence."""
    endpoint = os.environ.get("MODEL_SELECT_VSCODE_ENDPOINT")
    connection_token = os.environ.get("MODEL_SELECT_VSCODE_CONNECTION_TOKEN")
    if not endpoint or not connection_token:
        return {"rc": 1, "stderr": "vscode_host_configuration_required"}
    node = _vscode_node(cwd)
    if node is None or Path(node).suffix.casefold() in {".bat", ".cmd"}:
        return {"rc": 1, "stderr": "vscode_native_node_required"}
    workspace = Path(cwd).resolve()
    request = {
        "endpoint": endpoint, "connection_token": connection_token,
        "github_token": os.environ.get("MODEL_SELECT_VSCODE_GITHUB_TOKEN"),
        "workspace": str(workspace), "model": profile, "task": task,
    }
    excluded = {
        "NODE_OPTIONS", "NODE_DEBUG", "NODE_DEBUG_NATIVE", "NODE_USE_ENV_PROXY",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    }
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in excluded and not key.upper().startswith("MODEL_SELECT_VSCODE_")}
    adapter = Path(__file__).resolve().with_name("model_select_vscode_ahp.mjs")
    start = time.perf_counter()
    uncertain = {"rc": 1, "dispatch_uncertain": True, "telemetry_error": "vscode_host_result_unconfirmed"}
    try:
        completed = subprocess.run([node, str(adapter)], cwd=workspace, env=env, input=json.dumps(request),
                                   encoding="utf-8", errors="strict", capture_output=True,
                                   shell=False, timeout=135)
        payload = json.loads(completed.stdout, object_pairs_hook=_unique_fields)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return uncertain
    if completed.returncode or not isinstance(payload, dict):
        return uncertain
    status = payload.get("status")
    if status != "completed":
        reason = payload.get("reason")
        if not isinstance(reason, str) or not re.fullmatch(r"[a-z_]{1,64}", reason):
            return uncertain
        if status == "failed":
            return {"rc": 1, "stderr": reason}
        return dict(uncertain, telemetry_error=f"vscode_host_result_unconfirmed: {reason}")

    try:
        calls = payload.get("model_calls")
        if not isinstance(calls, list) or not calls or not isinstance(payload.get("stdout"), str):
            raise ValueError("vscode_model_calls_invalid")
        session_ids = set()
        for call in calls:
            if (not isinstance(call, dict) or type(call.get("schemaVersion")) is not int
                    or call["schemaVersion"] != 1 or call.get("model") != profile
                    or any(not isinstance(call.get(field), str) or not call[field].strip()
                           for field in ("apiCallId", "providerCallId"))
                    or any(type(call.get(field)) is not int or call[field] < 0
                           for field in ("inputTokens", "outputTokens"))):
                raise ValueError("vscode_model_call_invalid")
            session_ids.add(_safe_session_id(call.get("sdkSessionId")))
        if len(session_ids) != 1:
            raise ValueError("vscode_model_call_session_mismatch")
        session_id = next(iter(session_ids))
        for field, scheme in (("session_uri", "ahp-session:/"), ("chat_uri", "ahp-chat:/"), ("turn_id", "")):
            identifier = payload.get(field)
            if not isinstance(identifier, str) or not identifier.startswith(scheme) or identifier == scheme:
                raise ValueError("vscode_turn_binding_invalid")
        telemetry = _copilot_telemetry(workspace, session_id, provider="github-copilot-vscode",
                                       expected_profile=profile, state_root=state_root, model_calls=calls)
    except Exception:
        return dict(uncertain, telemetry_error="vscode_native_telemetry_unconfirmed")
    telemetry["model_evidence"].update(
        ahp_session=payload["session_uri"], ahp_chat=payload["chat_uri"], ahp_turn=payload["turn_id"],
    )
    telemetry["usage"]["duration_ms"] = round((time.perf_counter() - start) * 1000, 3)
    return dict(telemetry, rc=0, stdout=payload["stdout"])


_NATIVE_OUTPUT_LIMIT = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 1800
TOOL_GRANTS = ("read", "verify", "write")
_COMMAND_PREFIX = re.compile(r"[A-Za-z0-9._-]+(?: [A-Za-z0-9._-]+)*")


def _read_native_output(stream, limit=_NATIVE_OUTPUT_LIMIT):
    size = os.fstat(stream.fileno()).st_size
    if size > limit:
        raise ValueError("native_output_limit_exceeded")
    stream.seek(0)
    return stream.read(size).decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


class _ProcessLaunchHeld(ValueError):
    """The controller withheld authority before any process was started."""


def _run_bounded_codex(command, prompt, cwd, timeout, *, env=None, output_limit=_NATIVE_OUTPUT_LIMIT,
                       spawn_context=nullcontext):
    # On Windows a descendant may hold inherited output pipes open even
    # after the parent has been killed. Files avoid an unbounded pipe drain.
    with TemporaryFile() as stdin, TemporaryFile() as stdout, TemporaryFile() as stderr:
        stdin.write(prompt.encode("utf-8"))
        stdin.seek(0)
        with spawn_context():
            proc = subprocess.Popen(command, stdin=stdin, stdout=stdout, stderr=stderr,
                                    cwd=cwd, shell=False, env=env, start_new_session=os.name != "nt")
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            stopped = _stop_native_process_tree(proc)
            error = subprocess.TimeoutExpired if stopped else _NativeProcessTreeUnconfirmed
            raise error(command, timeout) from exc
        except BaseException:
            try:
                _stop_native_process_tree(proc)
            except BaseException:
                pass
            raise
        return subprocess.CompletedProcess(command, rc,
                                           _read_native_output(stdout, output_limit), _read_native_output(stderr, output_limit))


class _NativeProcessTreeUnconfirmed(subprocess.TimeoutExpired):
    """Timeout cleanup could not confirm termination of the process tree."""


def _stop_native_process_tree(process) -> bool:
    try:
        if os.name == "nt":
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            completed = subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, shell=False, timeout=1)
            stopped = completed.returncode == 0
        else:
            os.killpg(process.pid, signal.SIGKILL)
            # A descendant can escape the process group with setsid().
            # Reap the direct child, but do not claim the tree is gone.
            process.wait(timeout=0.5)
            return False
        if stopped:
            process.wait(timeout=0.5)
            return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        process.kill()
        process.wait(timeout=0.5)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return False


def _run_native_command(command, *, input, cwd, timeout, env=None):
    with TemporaryFile() as stdin, TemporaryFile() as stdout, TemporaryFile() as stderr:
        if input is not None:
            stdin.write(input.encode("utf-8"))
            stdin.seek(0)
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=stdin if input is not None else None,
                                   stdout=stdout, stderr=stderr, shell=False, start_new_session=os.name != "nt")
        try:
            rc = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            stopped = _stop_native_process_tree(process)
            error = subprocess.TimeoutExpired if stopped else _NativeProcessTreeUnconfirmed
            try:
                out, err = _read_native_output(stdout), _read_native_output(stderr)
            except ValueError:
                out, err = "", "native_output_limit_exceeded"
            raise error(command, timeout, output=out, stderr=err) from exc
        return subprocess.CompletedProcess(command, rc, _read_native_output(stdout), _read_native_output(stderr))


_AGENT_FILESYSTEM_INPUTS = ("cwd", "policy_path", "codex_sessions_root", "copilot_state_root",
                            "antigravity_conversations_root")
_SCOPED_REPLY_LIMIT = 1024 * 1024
_SCOPED_CONFINEMENT = "inference_only_no_workspace_tools_or_ambient_credentials"


def _execution_request(tool_grant, allowed_commands, allow_code_execution, invocation_source):
    if invocation_source not in ("operator", "agent"):
        raise ValueError("invocation_source must be operator or agent")
    if invocation_source == "agent" and tool_grant is None:
        tool_grant = "read"
    if tool_grant is not None and tool_grant not in TOOL_GRANTS:
        raise ValueError("invalid tool_grant")
    if not isinstance(allowed_commands, Sequence) or isinstance(allowed_commands, (str, bytes)):
        raise ValueError("allowed_commands must be a sequence of command prefixes")
    commands = tuple(allowed_commands)
    if any(not isinstance(cmd, str) or not _COMMAND_PREFIX.fullmatch(cmd) for cmd in commands):
        raise ValueError("allowed_commands entries must be plain command prefixes")
    if not isinstance(allow_code_execution, bool):
        raise ValueError("allow_code_execution must be a bool")
    if tool_grant is None and (commands or allow_code_execution):
        raise ValueError("execution requests require an explicit tool_grant")
    if tool_grant == "read" and commands:
        raise ValueError("allowed_commands require tool_grant verify or write")
    if tool_grant == "verify" and not commands:
        raise ValueError("tool_grant verify requires allowed_commands")
    return tool_grant, commands, f"scoped_{invocation_source}" if tool_grant is not None else "legacy_operator"


def _scoped_read_config(platform):
    """Load the operator's independent confinement attestation for this endpoint."""
    setting = f"MODEL_SELECT_SCOPED_READ_{platform.upper()}"
    try:
        config = json.loads(os.environ.get(setting, "null"), object_pairs_hook=_unique_fields)
        proof = json.loads(os.environ.get(f"{setting}_ATTESTATION", "null"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        return None
    if not isinstance(config, dict) or config.keys() != {"port", "profiles"}:
        return None
    port, profiles = config["port"], config["profiles"]
    if (type(port) is not int or not 1 <= port <= 65535 or not isinstance(profiles, list)
            or not profiles or any(not isinstance(profile, str) or not profile.strip() for profile in profiles)):
        return None
    if (not isinstance(proof, dict)
            or proof.keys() != {"port", "profiles", "confinement", "evidence_ref", "certificate_sha256"}
            or type(proof["port"]) is not int or proof["port"] != port or proof["profiles"] != profiles
            or proof["confinement"] != _SCOPED_CONFINEMENT
            or not isinstance(proof["evidence_ref"], str) or not proof["evidence_ref"].strip()
            or not isinstance(proof["certificate_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", proof["certificate_sha256"])):
        return None
    evidence_path = Path(proof["evidence_ref"])
    try:
        if not evidence_path.is_absolute() or not evidence_path.is_file():
            return None
        record = json.loads(evidence_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    except (OSError, ValueError, RecursionError):
        return None
    expected_record = {key: proof[key] for key in ("port", "profiles", "confinement", "certificate_sha256")}
    if record != expected_record or type(record["port"]) is not int:
        return None
    return proof


def _scoped_read_executor(route, task_description, *, proof, timeout_seconds, cwd, deterministic_cmd):
    """Send one text-only inference request and never execute response content."""
    payload = {"model": route["effective_profile"], "stream": False,
               "messages": [{"role": "user", "content": task_description}]}
    if route.get("effective_effort"):
        payload["reasoning_effort"] = route["effective_effort"]
    # The operator pins the attested endpoint's leaf certificate. Authenticate
    # the peer before sending task data and forbid implicit reconnection.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection("127.0.0.1", proof["port"], timeout=timeout_seconds, context=context)
    connection.auto_open = False
    start = time.perf_counter()
    unconfirmed = {"rc": 1, "scoped_hold": "scoped_inference_unconfirmed"}
    try:
        isolation_unavailable = {"rc": 1, "scoped_hold": "native_isolation_unavailable"}
        try:
            connection.connect()
            certificate = connection.sock.getpeercert(binary_form=True)
        except OSError:
            return isolation_unavailable
        if not certificate or hashlib.sha256(certificate).hexdigest() != proof["certificate_sha256"]:
            return isolation_unavailable
        connection.request("POST", "/v1/chat/completions", json.dumps(payload),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return unconfirmed
        body = response.read(_SCOPED_REPLY_LIMIT + 1)
        if len(body) > _SCOPED_REPLY_LIMIT:
            return unconfirmed
        reply = json.loads(body)
        choice, = reply["choices"]
        message = choice["message"]
        if (message.get("tool_calls") not in (None, []) or message.get("function_call") is not None
                or choice.get("finish_reason") in ("tool_calls", "function_call")):
            return {"rc": 1, "scoped_hold": "scoped_operation_disallowed"}
        content, model = message.get("content"), reply.get("model")
        if (choice.get("finish_reason") != "stop" or message.get("role") != "assistant"
                or not isinstance(content, str) or not content.strip()):
            return unconfirmed
        # Auto profiles cannot establish which concrete model was approved for
        # scoped inference; the legacy matcher intentionally accepts any model.
        if ((route["platform"] == "copilot" and route["effective_profile"] in ("auto:balance", "auto:intelligence"))
                or not _model_matches(route["platform"], route["effective_profile"], model)):
            return {"rc": 1, "scoped_hold": "scoped_model_unverified"}
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return unconfirmed
    finally:
        connection.close()
    usage = reply.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    return {"rc": 0, "stdout": content, "effective_model": model,
            "isolation_evidence": dict(proof),
            "usage": {"input_tokens": usage.get("prompt_tokens"),
                      "output_tokens": usage.get("completion_tokens"),
                      "duration_ms": round((time.perf_counter() - start) * 1000, 3)}}


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _answer_text(attempt) -> str | None:
    if not isinstance(attempt, Mapping):
        return ""
    stdout = attempt.get("stdout", "")
    evidence = attempt.get("model_evidence")
    if isinstance(evidence, Mapping) and evidence.get("provider") == "antigravity":
        try:
            response = _antigravity_result(stdout).get("response")
        except ValueError:
            return None
        return response if isinstance(response, str) else None

    answer = None
    events = _json_events(stdout)
    for event in events:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if event.get("type") == "assistant.message":
            subagent = (event.get("agentId") not in (None, "main") or data.get("agentId") not in (None, "main")
                        or data.get("parentToolCallId") is not None or data.get("initiator") == "sub-agent")
            if not subagent and isinstance(data.get("content"), str) and data["content"].strip():
                answer = data["content"]
        elif event.get("type") == "result" and isinstance(event.get("result"), str):
            answer = event["result"]
        elif item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            answer = item["text"]
    return ("" if events else _text(stdout)) if answer is None else answer


def answer_text(attempt) -> str:
    return _answer_text(attempt) or ""


def cli_acceptance_check(patterns=(), command=None, *, format_patterns=(), cwd=None,
                         timeout_seconds=DEFAULT_TIMEOUT_SECONDS):
    """Build an acceptance check from content patterns, format patterns and a command.

    A missing format pattern (for example a required ``VERDICT:`` line) is
    reported as ``format: ...`` and is re-asked at the same tier; a missing
    content pattern stays ``acceptance_pattern_missing: ...`` and escalates.
    """
    try:
        compiled = [re.compile(pattern) for pattern in patterns]
        formats = [re.compile(pattern) for pattern in format_patterns]
    except (re.error, TypeError) as exc:
        raise ValueError(f"invalid acceptance pattern: {exc}") from exc
    if command is not None and (not isinstance(command, list) or not command
                                or any(not isinstance(arg, str) or not arg for arg in command)):
        raise ValueError("acceptance command must be a non-empty JSON array of strings")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a positive finite number")
    if not compiled and not formats and command is None:
        return None

    def check(attempt):
        text = _answer_text(attempt)
        if text is None and (formats or compiled):
            return False, "format: missing or invalid Antigravity response"
        for pattern in formats:
            if not pattern.search(text):
                return False, f"format: missing pattern {pattern.pattern}"
        for pattern in compiled:
            if not pattern.search(text):
                return False, f"acceptance_pattern_missing: {pattern.pattern}"
        if command is not None:
            try:
                done = _run_native_command(command, input=json.dumps(attempt, default=str), cwd=cwd,
                                           timeout=timeout_seconds)
            except _NativeProcessTreeUnconfirmed:
                raise
            except subprocess.TimeoutExpired:
                return False, "acceptance_command_timeout"
            if done.returncode != 0:
                return False, f"acceptance_command_failed: {done.returncode}"
        return True, None
    return check


def _live_executor(route, task_description, *, cwd, deterministic_cmd,
                   codex_sessions_root=None, copilot_state_root=None, antigravity_conversations_root=None, timeout=None,
                   timeout_seconds=DEFAULT_TIMEOUT_SECONDS, spawn_context=None):
    """Invoke only the selected adapter, without shell interpolation."""
    profile = route["effective_profile"]
    effort = route.get("effective_effort")
    native_options = {}
    if route["tier"] == "T0":
        if not deterministic_cmd:
            raise ValueError("T0 requires deterministic_cmd (an argument sequence)")
        command, prompt = list(deterministic_cmd), None
    elif route["platform"] == "vscode":
        return _vscode_executor(profile, task_description, cwd, copilot_state_root)
    elif route["platform"] == "claude":
        command = [_cli("claude"), "-p", "--model", profile, "--output-format", "json"]
        if effort:
            command += ["--effort", effort]
        prompt = task_description
    elif route["platform"] == "codex":
        command = [_cli("codex"), "exec", "-m", profile]
        if os.name == "nt" and os.getenv("AGF_TRIAL_MXC") == "1":
            command[1:1] = ["-c", "windows.sandbox=mxc"]
            command += ["--no-subagents", "--web-search", "disabled"]
        if effort:
            command += ["-c", f"model_reasoning_effort={effort}"]
        # These features add input to every model call and are not needed by a read-only worker.
        # Newer Codex versions let the model start sub-agents unless agents.enabled is false.
        command += ["-c", "agents.enabled=false", "--disable", "multi_agent", "--disable", "memories", "--disable", "plugins", "--disable", "apps", "-C", cwd, "-s", "read-only", "--json", "-"]
        prompt = task_description
    elif route["platform"] == "copilot":
        native_options["env"] = {**os.environ, "AI_GOVERNANCE_COPILOT_ROUTED": "1"}
        sid = str(uuid.uuid4())
        if (_copilot_root(copilot_state_root) / sid).exists():
            raise ValueError("copilot_session_already_exists")
        executable = (os.environ.get("MODEL_SELECT_COPILOT_BIN")
                      or shutil.which("copilot.exe" if os.name == "nt" else "copilot"))
        if executable is None and os.name == "nt":
            executable = _npm_native_copilot(shutil.which("copilot.cmd"))
        if executable is None:
            raise ValueError("copilot_native_executable_required")
        executable = Path(executable).resolve()
        if executable.suffix.casefold() in {".cmd", ".bat"}:
            raise ValueError("copilot_native_executable_required")
        # shell=False still lets Windows interpret .cmd/.bat arguments. Only a
        # native executable may receive untrusted prompt text in argv.
        command = [str(executable), "--session-id", sid, "--output-format", "json", "-p", task_description]
        if profile in ("auto:balance", "auto:intelligence"):
            command += ["--model", "auto", "--auto-tier", profile.split(":")[1]]
        elif profile in COPILOT_FUSION_PROFILES:
            command += ["--model", "fusion", "--fusion-tier", profile.split(":")[1]]
        elif is_fusion_request(profile):
            raise ValueError("invalid_copilot_fusion_tier")
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", profile) and profile not in ("auto", "deterministic"):
            command += ["--model", profile]
            if effort:
                command += ["--reasoning-effort", effort]
        else:
            raise ValueError("unsupported_copilot_profile")
        prompt = None
    elif route["platform"] == "antigravity":
        # agy takes the prompt in argv; only a native executable may receive it.
        executable = os.environ.get("MODEL_SELECT_AGY_BIN") or shutil.which("agy.exe" if os.name == "nt" else "agy")
        if executable is None or Path(executable).suffix.casefold() in {".cmd", ".bat"}:
            raise ValueError("antigravity_native_executable_required")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", profile):
            raise ValueError("unsupported_antigravity_profile")
        command = [str(executable), "-p", task_description, "--model", profile,
                   "--output-format", "json", "--print-timeout", "1800s"]
        prompt = None
    else:
        raise ValueError(f"No built-in executor for {route['platform']}")
    start = time.perf_counter()
    timed_out = False
    if timeout is None:
        try:
            completed = _run_native_command(command, input=prompt, cwd=cwd, timeout=timeout_seconds, **native_options)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            tree_unconfirmed = isinstance(exc, _NativeProcessTreeUnconfirmed)
            completed = subprocess.CompletedProcess(command, 124, _text(exc.stdout), _text(exc.stderr))
    else:
        try:
            spawn_options = {} if spawn_context is None else {"spawn_context": spawn_context}
            completed = _run_bounded_codex(command, prompt, cwd, timeout, **spawn_options)
        except subprocess.TimeoutExpired as exc:
            return {"rc": 1, "stderr": "native dispatch timed out", "dispatch_uncertain": True,
                    "process_tree_stopped": not isinstance(exc, _NativeProcessTreeUnconfirmed)}
    result = {"rc": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
    if timed_out:
        result["timed_out"] = True
        result["stderr"] += f"\nexecutor_timeout after {timeout_seconds}s"
        if tree_unconfirmed:
            result["stderr"] += "\nnative_process_tree_termination_unconfirmed"
            result["dispatch_uncertain"] = True
            return result
    _, usage = _observations(result, parse_stdout=route["tier"] != "T0"
                             and route["platform"] not in ("copilot", "antigravity", "vscode"))
    if route["tier"] == "T0":
        result["effective_model"] = "deterministic"
        usage = {key: 0 for key in _USAGE_ALIASES}
    elif route["platform"] == "antigravity":
        try:
            model, usage, evidence = _antigravity_evidence(completed.stdout, antigravity_conversations_root, profile)
            result.update(effective_model=model, model_evidence=evidence)
        except (OSError, ValueError, TypeError) as exc:
            result["telemetry_error"] = f"{type(exc).__name__}: {exc}"
    elif route["platform"] in ("codex", "copilot"):
        # Keep accounting and process output even when identity verification
        # fails; an unverified call may already have consumed provider usage.
        try:
            if route["platform"] == "codex":
                evidence = _codex_model_evidence(completed.stdout, codex_sessions_root)
                result["model_evidence"] = evidence
                if not evidence["observed_models"] or len(set(evidence["observed_models"] + evidence["stdout_models"])) != 1:
                    raise ValueError("codex_model_missing_or_conflicting")
                model = evidence["observed_models"][0]
                result.update(effective_model=model, model_evidence=evidence)
                if not _model_matches("codex", profile, model):
                    raise ValueError("codex_profile_mismatch")
                efforts = evidence["observed_efforts"]
                if len(efforts) > 1:
                    raise ValueError("codex_effort_conflicting")
                # Legacy rollouts can attest the model without recording effort.
                if efforts and effort and efforts[0] != effort.strip().casefold():
                    raise ValueError("codex_effort_mismatch")
            else:
                telemetry = _copilot_telemetry(cwd, sid, provider="github-copilot",
                                               expected_profile=profile, state_root=copilot_state_root)
                usage = telemetry.pop("usage")
                result.update(telemetry)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
            result["telemetry_error"] = f"{type(exc).__name__}: {exc}"
        if route["platform"] == "codex":
            # Sub-agent threads spend usage this audit never sees. Check it
            # independently of model evidence so neither error hides the other.
            try:
                collab = any(isinstance(event.get("item"), dict) and event["item"].get("type") == "collab_tool_call"
                             for event in _json_events(completed.stdout))
            except (ValueError, TypeError, AttributeError):
                collab = False
            if collab:
                prior = result.get("telemetry_error")
                marker = "ValueError: codex_subagent_usage_unattributed"
                result["telemetry_error"] = f"{prior}; {marker}" if prior else marker
    if usage["duration_ms"] is None or route["tier"] == "T0":
        usage["duration_ms"] = round((time.perf_counter() - start) * 1000, 3)
    result["usage"] = usage
    return result


def _attempt(route, task_description, cwd, deterministic_cmd, executor, acceptance_check, *,
             require_model=False, require_codex_effort=False, scoped_read=False):
    attempt = {"route": dict(route)}
    try:
        result = executor(dict(route), task_description, cwd=cwd, deterministic_cmd=deterministic_cmd)
        if isinstance(result, subprocess.CompletedProcess):
            result = {"rc": result.returncode, "stdout": result.stdout or "", "stderr": result.stderr or ""}
        if not isinstance(result, Mapping):
            raise ValueError("executor must return a mapping or CompletedProcess")
        rc = result.get("rc", result.get("returncode"))
        if not isinstance(rc, int) or isinstance(rc, bool):
            raise ValueError("executor must report an integer rc")
        stdout, stderr = result.get("stdout", ""), result.get("stderr", "")
        if not isinstance(stdout, str) or not isinstance(stderr, str):
            raise ValueError("executor stdout and stderr must be strings")
        model, usage = _observations(result, parse_stdout=not scoped_read and route["tier"] != "T0"
                                     and route["platform"] not in ("copilot", "antigravity", "vscode"))
        reported_usage = result.get("usage")
        if (route["platform"] in ("copilot", "vscode") and result.get("model_evidence")
                and isinstance(reported_usage, dict)):
            for key in ("cache_write_tokens", "nano_aiu"):
                if key in reported_usage:
                    usage[key] = _number(reported_usage[key])
        if scoped_read:
            for key in ("scoped_hold", "isolation_evidence"):
                if key in result:
                    attempt[key] = copy.deepcopy(result[key])
        for key in ("model_evidence", "telemetry_error", "dispatch_uncertain", "timed_out",
                    "process_tree_stopped"):
            if key in result:
                attempt[key] = copy.deepcopy(result[key])
    except _ProcessLaunchHeld:
        raise
    except Exception as exc:
        rc, stdout, stderr = 1, "", f"{type(exc).__name__}: {exc}"
        model, usage = None, dict.fromkeys(_USAGE_ALIASES)
        if route["platform"] == "vscode" and route["tier"] != "T0":
            attempt["dispatch_uncertain"] = True
    # Native Codex reports model evidence or a telemetry error. Operator test
    # executors may omit evidence, and failed exits keep their own classification.
    if (rc == 0 and require_codex_effort and (scoped_read or "model_evidence" in attempt)
            and not attempt.get("telemetry_error")
            and _model_matches("codex", route["effective_profile"], model)):
        evidence = attempt.get("model_evidence")
        observed = evidence.get("observed_efforts") if isinstance(evidence, Mapping) else None
        expected = [route["effective_effort"].strip().casefold()]
        if observed != expected:
            reason = "codex_effort_missing" if not observed else "codex_effort_mismatch"
            attempt["telemetry_error"] = f"ValueError: {reason}"
    attempt.update(rc=rc, stdout=stdout, stderr=stderr, effective_model=model, usage=usage,
                   model_verified=not attempt.get("telemetry_error") and _model_matches(route["platform"], route["effective_profile"], model))
    accepted, reason = rc == 0, None if rc == 0 else f"executor_exit: {rc}"
    if attempt.get("timed_out") is True:
        accepted, reason = False, "executor_timeout"
    if accepted and attempt.get("telemetry_error"):
        accepted, reason = False, f"telemetry_verification_failed: {attempt['telemetry_error']}"
    if accepted and require_model and not attempt["model_verified"]:
        accepted, reason = False, "model_verification_required"
    if accepted and acceptance_check is not None:
        try:
            verdict = acceptance_check(copy.deepcopy(attempt))
            if (not isinstance(verdict, tuple) or len(verdict) != 2
                    or not isinstance(verdict[0], bool)
                    or (verdict[1] is not None and not isinstance(verdict[1], str))):
                raise ValueError("acceptance_check must return (bool, str or None)")
            accepted, reason = verdict
        except _NativeProcessTreeUnconfirmed:
            attempt["dispatch_uncertain"] = True
            accepted, reason = False, "acceptance_process_tree_unconfirmed"
        except Exception as exc:
            accepted, reason = False, f"acceptance_check_error: {type(exc).__name__}: {exc}"
    attempt.update(accepted=accepted, acceptance_reason=reason)
    return attempt


def _failure_class(attempt):
    """Classify a rejected attempt without inferring capability from infrastructure failures."""
    reason = (attempt.get("acceptance_reason") or "").lower()
    if attempt["rc"] == 0:
        if reason.startswith("format:"):
            return "format"
        if (
            reason
            and reason != "acceptance_command_timeout"
            and not reason.startswith(("acceptance_check_error:", "telemetry_verification_failed:"))
        ):
            return "capability"
    else:
        stderr = attempt["stderr"].lower()
        if any(signal in stderr for signal in (
            "permissionerror", "permission denied", "access is denied", "eacces", "eperm",
            "unauthorized", "forbidden",
        )) or re.search(r"\b(?:401|403)\b", stderr):
            return "permission"
        if any(signal in stderr for signal in (
            "filenotfounderror", "modulenotfounderror", "no module named", "command not found",
            "is not recognized as an internal or external command", "enoent",
        )):
            return "dependency"
        if any(signal in stderr for signal in (
            "econnreset", "econnrefused", "etimedout", "could not resolve host",
            "temporary failure in name resolution",
        )) or re.search(r"\b(?:502|503|504)\b", stderr):
            return "transient"
    return "unknown"


def _audit(status, initial_tier, tier_reason, route, attempts, escalation_count, hold_reason=None, *,
           same_tier_retry_count=0, tool_grant=None, allowed_commands=(), execution_mode="legacy_operator"):
    last = attempts[-1] if attempts else None

    def total(key):
        values = [attempt["usage"][key] for attempt in attempts]
        return None if any(value is None for value in values) else (
            float(sum((Fraction(str(value)) for value in values), Fraction()))
            if key == "cost_usd" and values else _number(sum(values)))

    return {
        "status": status,
        "executed": bool(attempts),
        "initial_tier": initial_tier,
        "final_tier": route["tier"],
        "tier_reason": tier_reason,
        "escalated": escalation_count > 0,
        "escalation_count": escalation_count,
        "same_tier_retry_count": same_tier_retry_count,
        "final_profile": last["route"]["effective_profile"] if last else route["effective_profile"],
        # The registered effort to apply; None when the profile sets none.
        "final_effort": (last["route"] if last else route).get("effective_effort"),
        "final_effective_model": last["effective_model"] if last else None,
        "model_verified": last["model_verified"] if last else False,
        "hold_reason": hold_reason,
        "capability_limit": route["capability_limit"],
        "total_cost_usd": total("cost_usd"),
        "total_duration_ms": total("duration_ms"),
        "execution_mode": execution_mode,
        "tool_grant": tool_grant,
        "allowed_commands": list(allowed_commands),
        "attempts": attempts,
    }


def dispatch_task(task_description, *, platform, cwd=None, task_kind=None, risk_level=None,
                  requested_profile=None, strict_profile=False, available_profiles=None,
                  policy_path=DEFAULT_POLICY_PATH, executor=None, acceptance_check=None,
                  max_escalations=2, deterministic_cmd=None,
                  codex_sessions_root=None, copilot_state_root=None, account_mode="full",
                  antigravity_conversations_root=None, vscode_profiles=None, codex_timeout=None,
                  timeout_seconds=DEFAULT_TIMEOUT_SECONDS, tool_grant=None, allowed_commands=(),
                  allow_code_execution=False, invocation_source="operator", dry_run=False,
                  allow_same_tier_retry=True, dispatch_support=None, spawn_context=None) -> dict:
    """Select before execution; replace failed/rejected attempts within the cap.

    Invalid caller arguments raise ValueError. Executor/check failures become
    audited attempts. A T0 fallback to a model is held to guarantee zero LLM
    calls. Built-in Codex/Copilot/VS Code executors use bound native evidence;
    injected executors report unverified observations unless their acceptance
    check requires verification. A strict explicit profile requires model
    verification and holds after failure instead of executing a replacement.
    Copilot explicit native names require requested_profile and an explicit
    available_profiles inventory; no relative strength is inferred for them.
    Auto-only Copilot accounts hold unsupported strict requests before invoking
    any executor, and retain their capability restriction during escalation.
    VS Code uses explicitly configured tier profiles and an Agent Host.
    An unconfirmed turn stops further dispatch for that task. Scoped read
    only processes supplied text, even when a native operator executor exists.
    An operator may supply Task Packet briefing support with approved capability
    observations. The support can revise the briefing sent to an existing
    route. It never grants executor rights or changes route selection.
    """
    tool_grant, allowed_commands, execution_mode = _execution_request(
        tool_grant, allowed_commands, allow_code_execution, invocation_source)
    scoped_read = tool_grant == "read"
    if dispatch_support is not None and invocation_source != "operator":
        raise ValueError("agent dispatch reserves operator briefing support")
    filesystem_overrides = (cwd, codex_sessions_root, copilot_state_root, antigravity_conversations_root)
    operator_inputs = (executor, acceptance_check, deterministic_cmd, codex_timeout, spawn_context, *filesystem_overrides)
    if invocation_source == "agent" and (
        policy_path != DEFAULT_POLICY_PATH or any(value is not None for value in operator_inputs)
    ):
        raise ValueError("agent dispatch reserves operator commands, callbacks and filesystem arguments")
    tier, reason = classify_task_tier(task_description, task_kind=task_kind, risk_level=risk_level)
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("timeout_seconds must be a positive finite number")
    if not isinstance(max_escalations, int) or isinstance(max_escalations, bool) or max_escalations < 0:
        raise ValueError("max_escalations must be a non-negative integer")
    if codex_timeout is not None and (platform != "codex" or tier == "T0" or executor is not None
                                      or type(codex_timeout) is not int or codex_timeout < 1):
        raise ValueError("codex_timeout requires a positive integer and the built-in Codex model executor")
    executor_limits = {"timeout_seconds": timeout_seconds}
    if spawn_context is not None:
        if codex_timeout is None or tool_grant is not None or not callable(spawn_context):
            raise ValueError("spawn_context requires bounded built-in Codex execution")
        executor_limits["spawn_context"] = spawn_context
    if codex_timeout is not None:
        executor_limits["timeout"] = codex_timeout
    for name, callback in (("executor", executor), ("acceptance_check", acceptance_check)):
        if callback is not None and not callable(callback):
            raise ValueError(f"{name} must be callable or None")
    if tool_grant is None and platform == "vscode" and tier != "T0" and executor is not None:
        raise ValueError("VS Code model dispatch requires the built-in native executor")
    if isinstance(vscode_profiles, Mapping):
        vscode_profiles = dict(vscode_profiles)
    if deterministic_cmd is not None and (
        not isinstance(deterministic_cmd, Sequence) or isinstance(deterministic_cmd, (str, bytes))
        or not deterministic_cmd or any(not isinstance(arg, str) or not arg for arg in deterministic_cmd)
    ):
        raise ValueError("deterministic_cmd must be a non-empty sequence of strings")
    # Materialize single-use inventories once for selection and every escalation.
    if available_profiles is not None and not isinstance(available_profiles, (str, bytes)):
        try:
            available_profiles = tuple(available_profiles)
        except TypeError as exc:
            raise ValueError("available_profiles must be an iterable of profile names") from exc
    route = select_route(platform, tier, requested_profile=requested_profile,
                         strict_profile=strict_profile, available_profiles=available_profiles,
                         policy_path=policy_path, account_mode=account_mode, vscode_profiles=vscode_profiles)
    explicit_strict_profile = requested_profile is not None and (
        strict_profile or (platform == "codex" and requested_profile == CODEX_SOL_MEDIUM_PROFILE)
    )
    attempts, escalations, same_tier_retries = [], 0, 0
    support_audit = None
    support_task_kind = None
    if dispatch_support is not None:
        dispatch_support = read_dispatch_support(dispatch_support)
        support_audit = {
            "task_packet_ref": dispatch_support["task_packet_ref"],
            "enabled": dispatch_support["enabled"], "decisions": [],
        }
        if task_kind is not None:
            support_task_kind = re.sub(r"[-\s]+", "_", task_kind.strip().casefold())

    def audit(*args, **kwargs):
        result = _audit(*args, same_tier_retry_count=same_tier_retries, tool_grant=tool_grant,
                        allowed_commands=allowed_commands, execution_mode=execution_mode, **kwargs)
        if support_audit is not None:
            result["dispatch_support"] = support_audit
        return result

    attempt_task = task_description
    while True:
        hold_reason = route["hold_reason"]
        if route["decision"] == "HOLD" or (tier == "T0" and route["effective_profile"] != "deterministic"):
            return audit("HOLD", tier, reason, route, attempts, escalations,
                         hold_reason or "t0_requires_deterministic")
        if tool_grant is not None:
            if not scoped_read or allow_code_execution:
                return audit("HOLD", tier, reason, route, attempts, escalations, "tool_grant_isolation_unavailable")
            if tier == "T0":
                hold_reason = ("agent_execution_requires_operator" if invocation_source == "agent"
                               else "scoped_t0_requires_operator")
                return audit("HOLD", tier, reason, route, attempts, escalations, hold_reason)
            if any(value is not None for value in operator_inputs):
                return audit("HOLD", tier, reason, route, attempts, escalations, "scoped_operator_inputs_disallowed")
            scoped_config = _scoped_read_config(platform)
            if scoped_config is None or route["effective_profile"] not in scoped_config["profiles"]:
                return audit("HOLD", tier, reason, route, attempts, escalations, "native_isolation_unavailable")
        fusion = platform == "copilot" and route["effective_profile"] in COPILOT_FUSION_PROFILES
        if fusion and executor is not None and not dry_run:
            return audit("HOLD", tier, reason, route, attempts, escalations, "copilot_fusion_native_required")

        support_decision = None
        prompt = attempt_task
        if dispatch_support is not None:
            support_decision, support_hold, briefing = support_for_route(
                dispatch_support, route, support_task_kind, injected=executor is not None,
                scoped_read=scoped_read, dry_run=dry_run,
            )
            support_audit["decisions"].append(support_decision)
            if support_hold:
                return audit("HOLD", tier, reason, route, attempts, escalations, support_hold)
            if briefing is not None:
                prompt = f"{attempt_task}\n\n{briefing}"
        if dry_run:
            return audit("DRY_RUN", tier, reason, route, attempts, escalations)

        if scoped_read:
            execute = partial(_scoped_read_executor, proof=scoped_config, timeout_seconds=timeout_seconds)
            execution_cwd = None
        else:
            execute = executor if executor is not None else partial(
                _live_executor, codex_sessions_root=codex_sessions_root, copilot_state_root=copilot_state_root,
                antigravity_conversations_root=antigravity_conversations_root, **executor_limits)
            execution_cwd = str(Path.cwd() if cwd is None else cwd)
        attempt = _attempt(route, prompt, execution_cwd, deterministic_cmd, execute, acceptance_check,
                           require_model=fusion or scoped_read or explicit_strict_profile,
                           require_codex_effort=explicit_strict_profile and platform == "codex"
                           and route.get("effective_effort") is not None,
                           scoped_read=scoped_read)
        if support_decision is not None:
            mark_support_applied(support_decision, prompt, attempt, len(attempts), acceptance_check is not None)
        attempts.append(attempt)
        attempt_task = task_description
        if not attempt["accepted"]:
            attempt["failure_class"] = _failure_class(attempt)
        if scoped_read and not attempt["accepted"]:
            return audit("HOLD", tier, reason, route, attempts, escalations,
                         attempt.get("scoped_hold", "scoped_inference_unconfirmed"))
        telemetry_error = str(attempt.get("telemetry_error", ""))
        if telemetry_error.endswith("copilot_model_unattributed"):
            return audit("HOLD", tier, reason, route, attempts, escalations, "copilot_model_unattributed")
        if telemetry_error.startswith("ValueError: copilot_fusion_"):
            return audit("HOLD", tier, reason, route, attempts, escalations,
                         telemetry_error.removeprefix("ValueError: "))
        if telemetry_error.endswith("codex_subagent_usage_unattributed"):
            return audit("HOLD", tier, reason, route, attempts, escalations, "codex_subagent_usage_unattributed")
        if telemetry_error.startswith("ValueError: codex_effort_"):
            # A transient process error does not make a known effort mismatch retryable.
            return audit("HOLD", tier, reason, route, attempts, escalations,
                         telemetry_error.removeprefix("ValueError: "))
        if attempt["accepted"]:
            return audit("COMPLETED", tier, reason, route, attempts, escalations)
        if attempt.get("dispatch_uncertain") is True:
            hold = "executor_timeout_unconfirmed_cleanup" if attempt.get("timed_out") else f"{platform}_dispatch_unconfirmed"
            return audit("HOLD", tier, reason, route, attempts, escalations, hold)
        if fusion:
            # The native strategy already owns internal attempts. Never buy a
            # second attempt or silently switch models after an uncertain result.
            return audit("HOLD", tier, reason, route, attempts, escalations,
                         "copilot_fusion_unverified" if not attempt["model_verified"] else "copilot_fusion_rejected")
        cls = attempt["failure_class"]
        # A deterministic T0 command has no model to retry or replace: its exit
        # status is the product verdict, so it keeps the terminal-tier path.
        if cls != "capability" and route["effective_profile"] != "deterministic":
            holds = {"permission": "permission_denied", "dependency": "environment_dependency_missing",
                     "unknown": "unclassified_failure"}
            if cls in holds:
                return audit("HOLD", tier, reason, route, attempts, escalations, holds[cls])
            if not allow_same_tier_retry:
                return audit("HOLD", tier, reason, route, attempts, escalations, "same_tier_retry_disabled")
            if same_tier_retries:
                hold = ("transient_environment_failure_persisted" if cls == "transient"
                        else "format_failure_persisted")
                return audit("HOLD", tier, reason, route, attempts, escalations, hold)
            same_tier_retries = 1
            if cls == "format":
                attempt_task = (f"{task_description}\n\nYour previous answer did not meet the required output "
                                f"format ({attempt['acceptance_reason']}). Do the same task again and follow "
                                "that format exactly.")
            continue
        if explicit_strict_profile:
            return audit("HOLD", tier, reason, route, attempts, escalations, "strict_profile_escalation_blocked")
        if escalations >= max_escalations:
            return audit("FAILED", tier, reason, route, attempts, escalations)
        route = escalate_route(route, available_profiles=available_profiles, account_mode=account_mode,
                               vscode_profiles=vscode_profiles)
        if route["decision"] != "HOLD":
            escalations += 1


def dispatch_agent_task(task_description, *, tool_grant="read", **kwargs) -> dict:
    """Select the scoped agent route without exposing operator configuration."""
    if tool_grant is None:
        raise ValueError("agent dispatch requires an explicit tool_grant")
    for name in ("invocation_source", *_AGENT_FILESYSTEM_INPUTS):
        if name in kwargs:
            raise ValueError(f"agent dispatch reserves {name}")
    return dispatch_task(task_description, tool_grant=tool_grant, invocation_source="agent", **kwargs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True)
    parser.add_argument("--platform", required=True, choices=tuple(PROFILE_REGISTRY))
    parser.add_argument("--task-kind")
    parser.add_argument("--risk-level")
    parser.add_argument("--available-profiles", nargs="*", default=None)
    parser.add_argument("--requested-profile")
    parser.add_argument("--strict-profile", action="store_true")
    parser.add_argument("--account-mode", choices=ACCOUNT_MODES, default="full")
    parser.add_argument("--policy-path", type=Path)
    parser.add_argument("--agent", action="store_const", const="agent",
                        dest="invocation_source", default="operator")
    parser.add_argument("--tool-grant", choices=TOOL_GRANTS)
    parser.add_argument("--allow-command", dest="allowed_commands", action="append", default=[])
    parser.add_argument("--allow-code-execution", action="store_true")
    parser.add_argument("--cwd", type=Path)
    parser.add_argument("--codex-sessions-root", type=Path)
    parser.add_argument("--copilot-state-root", type=Path)
    parser.add_argument("--vscode-profile", dest="vscode_profiles", action="append", metavar="TIER=MODEL")
    parser.add_argument("--require-output-text", help="VS Code acceptance requires this literal text in the verified reply")
    parser.add_argument("--dispatch-support", type=Path, metavar="JSON",
                        help="operator-supplied Task Packet briefing support")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--max-escalations", type=int, default=2)
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--accept-pattern", action="append", default=[])
    parser.add_argument("--format-pattern", action="append", default=[],
                        help="required output-format regex; a miss is re-asked once at the same tier")
    parser.add_argument("--accept-cmd-json")
    parser.add_argument("--deterministic-cmd", nargs=argparse.REMAINDER,
                        help="T0 command argv; must be the last option")
    args = vars(parser.parse_args(argv))
    if args["invocation_source"] == "operator":
        scoped_flags = [flag for flag, requested in (
            ("--tool-grant", args["tool_grant"]), ("--allow-command", args["allowed_commands"]),
            ("--allow-code-execution", args["allow_code_execution"]),
        ) if requested]
        if scoped_flags:
            parser.error(f"unrecognized arguments: {' '.join(scoped_flags)}")
    dry_run, out = args.pop("dry_run"), args.pop("out")
    task = args.pop("task")
    required_text = args.pop("require_output_text")
    patterns, accept_cmd = args.pop("accept_pattern"), args.pop("accept_cmd_json")
    format_patterns = args.pop("format_pattern")
    support_path = args.pop("dispatch_support")
    try:
        if args["invocation_source"] == "agent" and (
            support_path is not None or out is not None or patterns or format_patterns
            or accept_cmd is not None or required_text is not None
            or args["deterministic_cmd"] is not None
            or any(args.get(name) is not None for name in _AGENT_FILESYSTEM_INPUTS)
        ):
            raise ValueError("agent dispatch reserves operator commands, acceptance and filesystem arguments")
        if args["policy_path"] is None:
            args["policy_path"] = DEFAULT_POLICY_PATH
        if support_path is not None:
            try:
                support = json.loads(support_path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
            except ValueError as exc:
                raise ValueError("invalid dispatch support JSON") from exc
            if not isinstance(support, Mapping):
                raise ValueError("dispatch support JSON must be an object")
            args["dispatch_support"] = support
        command = json.loads(accept_cmd) if accept_cmd is not None else None
        cli_check = cli_acceptance_check(patterns, command, format_patterns=format_patterns, cwd=args["cwd"],
                                         timeout_seconds=args["timeout_seconds"])
        if required_text is not None and (not required_text or args["platform"] != "vscode"):
            raise ValueError("--require-output-text requires platform vscode and non-empty text")
        args["vscode_profiles"] = parse_vscode_profiles(args["vscode_profiles"])

        def accept_output(attempt):
            if required_text is not None and required_text not in attempt["stdout"]:
                return False, "required_output_text_missing"
            return cli_check(attempt) if cli_check is not None else (True, None)

        result = dispatch_task(
            task, dry_run=dry_run,
            acceptance_check=accept_output if required_text is not None or cli_check is not None else None,
            **args,
        )
        rendered = json.dumps(result, sort_keys=True, allow_nan=False) + "\n"
        if out:
            out.write_text(rendered, encoding="utf-8")
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}, sort_keys=True))
        return 1
    print(rendered, end="")
    return {"COMPLETED": 0, "DRY_RUN": 0, "HOLD": 2, "FAILED": 1}[result["status"]]


def agent_main(argv: list[str] | None = None) -> int:
    return main(["--agent", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    raise SystemExit(main())
