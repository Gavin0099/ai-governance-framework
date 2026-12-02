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

Historical operator calls that omit a scoped grant retain their existing
behavior and explicitly make no isolation claim. Scoped model read, command
and write requests HOLD before launch. Agent entrypoints always select scoped
mode and cannot supply operator commands or callbacks. Route-source metadata
does not authenticate a human caller or create a security boundary.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

from .model_select_router import (
    ACCOUNT_MODES,
    DEFAULT_POLICY_PATH,
    PROFILE_REGISTRY,
    escalate_route,
    select_route,
)


_KINDS = {
    "T0": {"git_sha", "sha", "git_status", "status", "git_diff", "ci", "test_run", "arithmetic"},
    "T1": {"summary", "summarize", "list", "format", "lookup"},
    "T2": {"implement", "implementation", "bugfix", "refactor", "review", "test_author"},
    "T3": {"security", "architecture", "governance_authority", "ambiguous_root_cause"},
}
_PATTERNS = (
    ("T3", r"\b(?:security|architecture|data integrity|governance[-_ ]authority|root[-_ ]cause)\b"),
    ("T2", r"\b(?:implement(?:ation)?|bugfix|fix(?:ing)?|refactor(?:ing)?|review|test[-_ ]author|write tests?|author tests?)\b"),
    ("T1", r"\b(?:summary|summarize|list|format|lookup|look up)\b"),
    ("T0", r"\b(?:git\s+(?:sha|status|diff|rev-parse)|commit\s+sha|ci\s+(?:status|query)|query\s+ci|check\s+ci|test[-_ ]run|run\s+(?:the\s+)?tests?|pytest|arithmetic)\b"),
)
_USAGE_ALIASES = {
    "input_tokens": ("input_tokens",),
    "output_tokens": ("output_tokens",),
    "cache_read_tokens": ("cache_read_tokens", "cache_read_input_tokens", "cached_input_tokens"),
    "reasoning_tokens": ("reasoning_tokens",),
    "cost_usd": ("cost_usd", "total_cost_usd"),
    "duration_ms": ("duration_ms",),
}


def classify_task_tier(task_description, *, task_kind=None, risk_level=None) -> tuple[str, str]:
    """Use explicit task kinds, then conservative text heuristics, without a model.

    Kinds describe the operation being performed, not topics mentioned in its
    inputs. L2 raises model work to T3 but never raises deterministic T0 work.
    Unrecognized kinds fall back to the description; unknown text uses T2.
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
        if tier is None and re.fullmatch(r"(?:calculate|compute)\s+[\d\s.+*/%()=-]+[?.]?", description):
            tier = "T0"
        if tier is None and re.fullmatch(r"[\d\s.+*/%()=-]+", description) and re.search(r"\d", description):
            tier = "T0"
        reason = f"description: {tier}" if tier else "conservative fallback: T2"
        tier = tier or "T2"
    if tier != "T0" and risk_level and risk_level.strip().upper() == "L2":
        return "T3", f"{reason}; L2 judgment requires T3"
    return tier, reason


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        if isinstance(value, int) or math.isfinite(value):
            return value
    return None


def _json_events(stdout):
    try:
        payload = json.loads(stdout)
        events = payload if isinstance(payload, list) else [payload]
    except (ValueError, TypeError):
        events = []
        for line in stdout.splitlines():
            try:
                events.append(json.loads(line))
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
    events = [json.loads(line, object_pairs_hook=_unique_fields)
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
    models = set()
    for path in paths:
        if not path.resolve().is_relative_to(root):
            raise ValueError("codex_rollout_path_mismatch")
        events = _read_jsonl(path)
        for event in events:
            payload = event.get("payload")
            for holder in (event, payload if isinstance(payload, dict) else {}):
                if "model" in holder and (not isinstance(holder["model"], str) or not holder["model"].strip()):
                    raise ValueError("codex_model_metadata_malformed")
            if (event.get("type") == "session_meta" and isinstance(payload, dict)
                    and "id" in payload and payload["id"] != sid):
                raise ValueError("codex_rollout_session_mismatch")
        models.update(_models(events))
    return {"provider": "codex", "session_id": sid, "paths": [str(path) for path in paths],
            "observed_models": sorted(models), "stdout_models": sorted(_models(_json_events(stdout)))}


_COPILOT_TOKENS = {
    "input_tokens": "inputTokens", "output_tokens": "outputTokens",
    "cache_read_tokens": "cacheReadTokens", "reasoning_tokens": "reasoningTokens",
}


def _copilot_agents(agent_metrics, model_metrics):
    """Attribute every billed model and its usage to the agent that called it.

    Shutdown ``agentMetrics`` split the session ``modelMetrics`` into ``main``
    and one entry per subagent. Attribution holds only when the agents account
    for exactly the billed models and for all of their measured usage; any
    remainder is unattributed, never assigned to the main agent.
    """
    if (not isinstance(agent_metrics, dict) or not isinstance(model_metrics, dict)
            or not isinstance(agent_metrics.get("main"), dict)):
        raise ValueError("copilot_model_unattributed")
    agents, totals = {}, {}
    for agent_id, entry in agent_metrics.items():
        metrics = entry.get("modelMetrics") if isinstance(entry, dict) else None
        name = entry.get("agentName", "main" if agent_id == "main" else None) if isinstance(entry, dict) else None
        if (not isinstance(agent_id, str) or not agent_id.strip() or not isinstance(metrics, dict) or not metrics
                or not isinstance(name, str) or not name.strip()):
            raise ValueError("copilot_model_unattributed")
        rows = {}
        for model, metric in metrics.items():
            usage = metric.get("usage") if isinstance(metric, dict) else None
            if not isinstance(model, str) or not model.strip() or not isinstance(usage, dict):
                raise ValueError("copilot_model_unattributed")
            rows[model] = {**{key: _number(usage.get(alias)) for key, alias in _COPILOT_TOKENS.items()},
                           "nano_aiu": _number(metric.get("totalNanoAiu"))}
            totals.setdefault(model, []).append(rows[model])
        agents[agent_id] = {"agent_name": name, "models": rows}
    if set(totals) != set(model_metrics):
        raise ValueError("copilot_model_unattributed")
    for model, parts in totals.items():
        metric = model_metrics[model]
        usage = metric.get("usage", {}) if isinstance(metric, dict) else {}
        billed = {**{key: _number(usage.get(alias)) for key, alias in _COPILOT_TOKENS.items()},
                  "nano_aiu": _number(metric.get("totalNanoAiu")) if isinstance(metric, dict) else None}
        for key, value in billed.items():
            values = [part[key] for part in parts]
            # Usage measured at session level must be fully covered by agents.
            if value is not None and (any(v is None for v in values) or abs(sum(values) - value) > 0.5):
                raise ValueError("copilot_model_unattributed")
    return agents


def _copilot_root(state_root):
    from .copilot_session_state import copilot_home
    return (Path(state_root).expanduser() if state_root is not None
            else copilot_home() / "session-state").resolve()


def _copilot_telemetry(repo_root, session_id, *, provider, expected_profile, state_root):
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
    if sum(event.get("type") == "session.shutdown" for event in events) > 1:
        raise ValueError("copilot_shutdown_ambiguous")
    turns, shutdowns, agent_metrics, model_metrics = [], [], None, None
    for event in events:
        data = event.get("data")
        if not isinstance(data, dict):
            raise ValueError("copilot_event_data_malformed")
        if "id" in event:
            if not isinstance(event["id"], str) or not event["id"] or event["id"] in event_ids:
                raise ValueError("copilot_event_id_ambiguous")
            event_ids.add(event["id"])
        inner, context = data.get("input", {}), data.get("context", {})
        for holder in (event, data, inner if isinstance(inner, dict) else {}):
            for key in ("sessionId", "session_id"):
                if key in holder and holder[key] != sid:
                    raise ValueError("copilot_event_session_mismatch")
        for holder, keys in ((data, ("workingDirectory",)), (inner, ("cwd",)), (context, ("cwd", "gitRoot"))):
            if isinstance(holder, dict):
                for key in keys:
                    if key in holder and (not isinstance(holder[key], str) or not holder[key].strip()
                                          or Path(holder[key]).resolve() != root):
                        raise ValueError("copilot_event_repository_mismatch")
        # Message content and tool output cannot supply model/usage evidence.
        if event.get("type") not in {"session.start", "session.resume", "session.model_change",
                                     "assistant.message", "assistant.usage", "session.shutdown"}:
            continue
        for key, target in (("selectedModel", selected), ("responseModel", responses), ("autoTier", auto_tiers)):
            if key in data:
                if not isinstance(data[key], str) or not data[key].strip():
                    raise ValueError("copilot_model_metadata_malformed")
                target.add(data[key])
        if event["type"] == "assistant.usage":
            if "model" in data:
                if not isinstance(data["model"], str) or not data["model"].strip():
                    raise ValueError("copilot_model_metadata_malformed")
                responses.add(data["model"])
            turns.append({key: _number(data.get(alias)) for key, alias in _COPILOT_TOKENS.items()})
        if event["type"] == "session.shutdown":
            metrics, model_metrics = data.get("modelMetrics"), data.get("modelMetrics")
            agent_metrics = data.get("agentMetrics")
            if metrics is not None:
                if not isinstance(metrics, dict) or not metrics:
                    raise ValueError("copilot_model_metrics_malformed")
                measurements = []
                for model, metric in metrics.items():
                    if not isinstance(model, str) or not model.strip() or not isinstance(metric, dict):
                        raise ValueError("copilot_model_metrics_malformed")
                    responses.add(model)
                    usage = metric.get("usage", {})
                    measurements.append({key: _number(usage.get(alias)) if isinstance(usage, dict) else None
                                         for key, alias in _COPILOT_TOKENS.items()})
                shutdowns.append(measurements)
            elif any(alias in data for alias in _COPILOT_TOKENS.values()):
                shutdowns.append([{key: _number(data.get(alias)) for key, alias in _COPILOT_TOKENS.items()}])
    markers = {"auto", "auto:balance", "auto:intelligence"}
    models = responses | (selected - markers)
    if (not models or not responses or responses & markers or "deterministic" in models
            or any(model.startswith("auto:") for model in models)):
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
        elif models != {expected_profile} or selected & markers:
            # A fixed model is a restriction on every agent, subagents included.
            raise ValueError("copilot_profile_mismatch")
    agents = None
    if len(models) > 1 or agent_metrics is not None:
        # Auto may legitimately run subagents on other models; each one must be
        # attributable. The main agent's single model is the effective model.
        agents = _copilot_agents(agent_metrics, model_metrics)
        attributed = {name for agent in agents.values() for name in agent["models"]}
        main = set(agents["main"]["models"])
        if models - attributed or len(main) != 1:
            raise ValueError("copilot_model_unattributed")
        model = next(iter(main))
    else:
        model = next(iter(models))
    if len(auto_tiers) > 1 or len(selected & (markers - {"auto"})) > 1:
        raise ValueError("copilot_auto_tier_conflict")
    if any(name.startswith("auto:") and auto_tiers - {name.split(":")[1]} for name in selected):
        raise ValueError("copilot_auto_tier_conflict")
    measurements = shutdowns[0] if shutdowns else turns
    usage = dict.fromkeys(_USAGE_ALIASES)
    for key in _COPILOT_TOKENS:
        values = [measurement[key] for measurement in measurements]
        usage[key] = _number(sum(values)) if values and all(value is not None for value in values) else None
    return {"effective_model": model, "usage": usage,
            "model_evidence": {"provider": provider, "session_id": sid, "events_path": str(path),
                               "workspace_path": str(workspace),
                               "selected_models": sorted(selected), "response_models": sorted(responses),
                               "auto_tiers": sorted(auto_tiers), "agents": agents}}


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


def _observations(result, *, parse_stdout=True):
    """Read Claude JSON, Codex JSONL, or normalized executor observations.

    Codex's turn usage is per turn; a missing measurement makes its sum unknown.
    Metadata-only events do not contribute usage. Every model observation must
    agree, including Claude modelUsage keys and normalized executor evidence.
    No requested profile is used as evidence of an effective model.
    """
    stdout = result.get("stdout", "") if parse_stdout else ""
    events = _json_events(stdout)
    models = _models([*events, result])
    evidence = result.get("model_evidence")
    if isinstance(evidence, dict):
        models.update(evidence.get("observed_models", []))
    measurements = []
    for event in events:
        if (event.get("type") not in ("turn.completed", "turn.failed", "result")
                and "usage" not in event
                and not any(name in event for aliases in _USAGE_ALIASES.values() for name in aliases)):
            continue
        source = event.get("usage")
        source = source if isinstance(source, dict) else {}
        details = source.get("output_tokens_details")
        if isinstance(details, dict):
            source = {**details, **source}
        measurement = {}
        for key, aliases in _USAGE_ALIASES.items():
            value = next((_number(source[name]) for name in aliases if name in source), None)
            if value is None:
                value = next((_number(event[name]) for name in aliases if name in event), None)
            measurement[key] = value
        measurements.append(measurement)
    usage = {
        key: None if not measurements or any(turn[key] is None for turn in measurements)
        else _number(sum(turn[key] for turn in measurements))
        for key in _USAGE_ALIASES
    }
    normalized = result.get("usage")
    if isinstance(normalized, Mapping):
        for key in usage:
            # Executor timing can measure the whole attempt independently.
            # Normalized cost/tokens must not hide an unknown contributing turn.
            if key in normalized and (not measurements or usage[key] is not None or key == "duration_ms"):
                usage[key] = _number(normalized[key])
    return (next(iter(models)) if len(models) == 1 else None), {key: _number(value) for key, value in usage.items()}


def _model_matches(platform, profile, model):
    if not isinstance(model, str):
        return False
    if platform == "claude" and profile in ("haiku", "sonnet"):
        return model.startswith(f"claude-{profile}-") and len(model) > len(f"claude-{profile}-")
    if platform == "copilot" and profile in ("auto:balance", "auto:intelligence"):
        return bool(model.strip()) and model not in ("auto", "auto:balance", "auto:intelligence", "deterministic")
    return model == profile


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


TOOL_GRANTS = ("read", "verify", "write")
DEFAULT_TIMEOUT_SECONDS = 1800
_COMMAND_PREFIX = re.compile(r"[A-Za-z0-9._-]+(?: [A-Za-z0-9._-]+)*")
_AGENT_FILESYSTEM_INPUTS = ("cwd", "policy_path", "codex_sessions_root", "copilot_state_root")


def _validate_tool_grant(platform_name, tool_grant, allowed_commands, allow_code_execution=False):
    """Validate request shape, without treating it as confinement evidence.

    Every command prefix requests code execution, including versioned or
    suffixed interpreters, test runners, build recipes and unknown programs.
    A program-name blacklist cannot turn those capabilities into read-only
    verification. ``allow_code_execution`` is retained for caller compatibility;
    a caller boolean never establishes a native isolation boundary.
    """
    if tool_grant is not None and tool_grant not in TOOL_GRANTS:
        raise ValueError(f"tool_grant must be one of {', '.join(TOOL_GRANTS)} or None")
    if isinstance(allowed_commands, (str, bytes)) or not isinstance(allowed_commands, Sequence):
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
    return commands


def _execution_request(tool_grant, invocation_source):
    """Select a compatibility route; this is not caller authentication."""
    if invocation_source not in ("operator", "agent"):
        raise ValueError("invocation_source must be operator or agent")
    if invocation_source == "agent":
        return "read" if tool_grant is None else tool_grant, "scoped_agent"
    return tool_grant, "legacy_operator" if tool_grant is None else "scoped_operator"


def _execution_boundary_hold(route, *, tool_grant, allowed_commands, executor,
                             allow_code_execution=False, execution_mode="scoped_operator"):
    """Refuse capabilities for which this dispatcher has no native boundary.

    Tier selection and an injected executor cannot grant model code execution
    or workspace writes. Fixed T0 argv is a separate, trusted Orchestrator input;
    it is never assembled from a model response or a command prefix grant.
    """
    if (execution_mode == "legacy_operator" and tool_grant is None
            and not allowed_commands and not allow_code_execution):
        return None
    if tool_grant != "read" or allowed_commands or allow_code_execution:
        return "tool_grant_isolation_unavailable"
    if execution_mode == "scoped_agent" and route["tier"] == "T0":
        return "agent_execution_requires_operator"
    if route["tier"] == "T0":
        return "scoped_t0_requires_operator"
    return None


def _native_read_preflight(route, *, timeout_seconds=DEFAULT_TIMEOUT_SECONDS):
    """Fail closed until a native adapter confines data and ambient authority.

    Shell/write tool denies and a read-only write sandbox do not constrain
    reads, persisted provider grants, credentials, configuration or extensions.
    None of the built-in plaintext CLI adapters currently provides the required
    boundary. Do not discover a provider, inspect its home, or launch it here.
    A future adapter needs independently verified native isolation; a caller
    boolean, prompt, sanitized environment or command blacklist cannot supply it.
    """
    return "native_isolation_unavailable"


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def answer_text(attempt) -> str:
    """Return the top-level agent's final answer from executor output.

    Copilot JSONL ``assistant.message`` (not a subagent's), Claude ``result``
    and Codex ``agent_message`` are recognized; otherwise raw stdout is used.
    """
    stdout = attempt.get("stdout", "") if isinstance(attempt, Mapping) else ""
    answer = None
    for event in _json_events(stdout):
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if (event.get("type") == "assistant.message" and isinstance(data.get("content"), str)
                and data["content"].strip() and not data.get("parentToolCallId")):
            answer = data["content"]
        elif event.get("type") == "result" and isinstance(event.get("result"), str):
            answer = event["result"]
        elif item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            answer = item["text"]
    return stdout if answer is None else answer


def cli_acceptance_check(patterns=(), command=None, *, cwd=None, timeout_seconds=DEFAULT_TIMEOUT_SECONDS):
    """Build a product-semantic acceptance check for the CLI.

    Every regex must match the final answer; ``command`` (an argv list) then
    receives the attempt record as JSON on stdin and accepts only with exit 0.
    A rejection makes the dispatcher escalate within its bounded cap.
    """
    try:
        compiled = [re.compile(pattern) for pattern in patterns]
    except re.error as exc:
        raise ValueError(f"invalid acceptance pattern: {exc}") from exc
    if command is not None and (not isinstance(command, list) or not command
                                or any(not isinstance(arg, str) or not arg for arg in command)):
        raise ValueError("acceptance command must be a non-empty JSON array of strings")
    if not compiled and command is None:
        return None

    def check(attempt):
        text = answer_text(attempt)
        for pattern in compiled:
            if not pattern.search(text):
                return False, f"acceptance_pattern_missing: {pattern.pattern}"
        if command is not None:
            try:
                done = subprocess.run(command, input=json.dumps(attempt, default=str), cwd=cwd, text=True,
                                      encoding="utf-8", errors="replace", capture_output=True,
                                      shell=False, timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                return False, "acceptance_command_timeout"
            if done.returncode != 0:
                return False, f"acceptance_command_failed: {done.returncode}"
        return True, None
    return check


def _live_executor(route, task_description, *, cwd, deterministic_cmd,
                   codex_sessions_root=None, copilot_state_root=None,
                   timeout_seconds=DEFAULT_TIMEOUT_SECONDS, tool_grant=None, allowed_commands=(),
                   execution_mode="legacy_operator"):
    """Invoke only the selected adapter, without shell interpolation."""
    hold = _execution_boundary_hold(route, tool_grant=tool_grant,
                                    allowed_commands=allowed_commands, executor=None,
                                    execution_mode=execution_mode)
    if hold:
        raise ValueError(hold)
    native_hold = (_native_read_preflight(route, timeout_seconds=timeout_seconds)
                   if tool_grant is not None else None)
    if native_hold:
        raise ValueError(native_hold)
    profile = route["effective_profile"]
    if route["tier"] == "T0":
        if not deterministic_cmd:
            raise ValueError("T0 requires deterministic_cmd (an argument sequence)")
        command, prompt = list(deterministic_cmd), None
    elif route["platform"] == "claude":
        command = ["claude.cmd", "-p", "--model", profile, "--output-format", "json"]
        prompt = task_description
    elif route["platform"] == "codex":
        command = ["codex.cmd", "exec", "-m", profile, "-C", cwd, "-s", "read-only", "--json", "-"]
        prompt = task_description
    elif route["platform"] == "copilot":
        sid = str(uuid.uuid4())
        if (_copilot_root(copilot_state_root) / sid).exists():
            raise ValueError("copilot_session_already_exists")
        executable = shutil.which("copilot.exe" if os.name == "nt" else "copilot")
        if executable is None and os.name == "nt":
            executable = _npm_native_copilot(shutil.which("copilot.cmd"))
        if executable is None:
            raise ValueError("copilot_native_executable_required")
        executable = Path(executable).resolve()
        if executable.suffix.casefold() in {".cmd", ".bat"}:
            raise ValueError("copilot_native_executable_required")
        # shell=False still lets Windows interpret .cmd/.bat arguments. Only a
        # native executable may receive untrusted prompt text in argv.
        command = [str(executable), "--session-id", sid, "--output-format", "json",
                   "-p", task_description]
        if profile in ("auto:balance", "auto:intelligence"):
            command += ["--model", "auto", "--auto-tier", profile.split(":")[1]]
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", profile) and profile not in ("auto", "deterministic"):
            command += ["--model", profile]
        else:
            raise ValueError("unsupported_copilot_profile")
        prompt = None
    else:
        raise ValueError(f"No built-in executor for {route['platform']}")
    start = time.perf_counter()
    try:
        completed = subprocess.run(command, input=prompt, cwd=cwd, text=True, encoding="utf-8",
                                   errors="replace", capture_output=True, shell=False, timeout=timeout_seconds)
        result = {"rc": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
    except subprocess.TimeoutExpired as exc:
        # The stalled process is killed; its partial output and any usage it
        # already recorded are kept, and the attempt is rejected as a timeout.
        completed = subprocess.CompletedProcess(command, 124, _text(exc.stdout), _text(exc.stderr))
        result = {"rc": 124, "stdout": completed.stdout, "timed_out": True,
                  "stderr": completed.stderr + f"\nexecutor_timeout after {timeout_seconds}s"}
    _, usage = _observations(result, parse_stdout=route["tier"] != "T0" and route["platform"] != "copilot")
    if route["tier"] == "T0":
        result["effective_model"] = "deterministic"
        usage = {key: 0 for key in _USAGE_ALIASES}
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
            else:
                telemetry = _copilot_telemetry(cwd, sid, provider="github-copilot",
                                               expected_profile=profile, state_root=copilot_state_root)
                usage = telemetry.pop("usage")
                result.update(telemetry)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
            result["telemetry_error"] = f"{type(exc).__name__}: {exc}"
    if usage["duration_ms"] is None or route["tier"] == "T0":
        usage["duration_ms"] = round((time.perf_counter() - start) * 1000, 3)
    result["usage"] = usage
    return result


def _attempt(route, task_description, cwd, deterministic_cmd, executor, acceptance_check, *, require_model=False):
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
        model, usage = _observations(result, parse_stdout=route["tier"] != "T0" and route["platform"] != "copilot")
        for key in ("model_evidence", "telemetry_error", "timed_out"):
            if key in result:
                attempt[key] = copy.deepcopy(result[key])
    except Exception as exc:
        rc, stdout, stderr = 1, "", f"{type(exc).__name__}: {exc}"
        model, usage = None, dict.fromkeys(_USAGE_ALIASES)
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
        except Exception as exc:
            accepted, reason = False, f"acceptance_check_error: {type(exc).__name__}: {exc}"
    attempt.update(accepted=accepted, acceptance_reason=reason)
    return attempt


def _audit(status, initial_tier, tier_reason, route, attempts, escalation_count, hold_reason=None,
           tool_grant=None, allowed_commands=(), execution_mode="legacy_operator"):
    last = attempts[-1] if attempts else None

    def total(key):
        values = [attempt["usage"][key] for attempt in attempts]
        return None if any(value is None for value in values) else _number(sum(values))

    return {
        "status": status,
        "executed": bool(attempts),
        "initial_tier": initial_tier,
        "final_tier": route["tier"],
        "tier_reason": tier_reason,
        "escalated": escalation_count > 0,
        "escalation_count": escalation_count,
        "final_profile": last["route"]["effective_profile"] if last else route["effective_profile"],
        "final_effective_model": last["effective_model"] if last else None,
        "model_verified": last["model_verified"] if last else False,
        "hold_reason": hold_reason,
        "capability_limit": route["capability_limit"],
        "total_cost_usd": total("cost_usd"),
        "total_duration_ms": total("duration_ms"),
        "tool_grant": tool_grant,
        "execution_mode": execution_mode,
        "allowed_commands": list(allowed_commands),
        "attempts": attempts,
    }


def dispatch_task(task_description, *, platform, cwd=None, task_kind=None, risk_level=None,
                  requested_profile=None, strict_profile=False, available_profiles=None,
                  policy_path=DEFAULT_POLICY_PATH, executor=None, acceptance_check=None,
                  max_escalations=2, deterministic_cmd=None,
                  codex_sessions_root=None, copilot_state_root=None, account_mode="full",
                  timeout_seconds=DEFAULT_TIMEOUT_SECONDS, tool_grant=None, allowed_commands=(),
                  allow_code_execution=False, invocation_source="operator") -> dict:
    """Select before execution; replace failed/rejected attempts within the cap.

    Invalid caller arguments raise ValueError. Executor/check failures become
    audited attempts. A T0 fallback to a model is held to guarantee zero LLM
    calls. Built-in Codex/Copilot executors require bound native model evidence;
    injected executors report unverified observations unless their acceptance
    check requires verification. A strict explicit profile requires model
    verification and holds after failure instead of executing a replacement.
    Copilot explicit native names require requested_profile and an explicit
    available_profiles inventory; no relative strength is inferred for them.
    Auto-only Copilot accounts hold unsupported strict requests before invoking
    any executor, and retain their capability restriction during escalation.
    Each built-in executor call is bounded by ``timeout_seconds``; a timeout is
    a rejected attempt. ``tool_grant``/``allowed_commands`` come from the task
    authorization and apply unchanged at every tier. Model command-prefix and
    write requests are held before any executor because this dispatcher has no
    native boundary that confines those capabilities. This includes injected
    executors: dependency injection does not attest isolation. The T0 command
    is exact argv supplied by the trusted Orchestrator, never model output.
    Explicit model read requests hold even with injected executors until a
    native adapter confines data and ambient provider authority. Historical
    operator calls that omit a grant retain their existing behavior; their
    audit is ``legacy_operator`` with no read or isolation claim. Agent routes
    always select a scoped request and cannot supply operator code. The source
    selects behavior; it does not authenticate the caller. Externally confined
    agents must not be given the general operator API/CLI or shell.
    """
    tool_grant, execution_mode = _execution_request(tool_grant, invocation_source)
    if invocation_source == "agent":
        for name, value in (("deterministic_cmd", deterministic_cmd), ("executor", executor),
                            ("acceptance_check", acceptance_check)):
            if value is not None:
                raise ValueError(f"agent routes cannot supply operator {name}")
        if policy_path != DEFAULT_POLICY_PATH:
            raise ValueError("agent routes cannot override operator policy_path")
        for name, value in (("cwd", cwd), ("codex_sessions_root", codex_sessions_root),
                            ("copilot_state_root", copilot_state_root)):
            if value is not None:
                raise ValueError(f"agent routes cannot override operator {name}")
    tier, reason = classify_task_tier(task_description, task_kind=task_kind, risk_level=risk_level)
    allowed_commands = _validate_tool_grant(platform, tool_grant, allowed_commands, allow_code_execution)
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("timeout_seconds must be a positive number")
    audit = partial(_audit, tool_grant=tool_grant, allowed_commands=allowed_commands,
                    execution_mode=execution_mode)
    if not isinstance(max_escalations, int) or isinstance(max_escalations, bool) or max_escalations < 0:
        raise ValueError("max_escalations must be a non-negative integer")
    for name, callback in (("executor", executor), ("acceptance_check", acceptance_check)):
        if callback is not None and not callable(callback):
            raise ValueError(f"{name} must be callable or None")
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
                         policy_path=policy_path, account_mode=account_mode)
    attempts, escalations = [], 0
    while True:
        hold_reason = route["hold_reason"]
        if route["decision"] == "HOLD" or (tier == "T0" and route["effective_profile"] != "deterministic"):
            return audit("HOLD", tier, reason, route, attempts, escalations,
                          hold_reason or "t0_requires_deterministic")
        boundary_hold = _execution_boundary_hold(
            route, tool_grant=tool_grant, allowed_commands=allowed_commands,
            executor=executor, allow_code_execution=allow_code_execution,
            execution_mode=execution_mode)
        if boundary_hold:
            return audit("HOLD", tier, reason, route, attempts, escalations, boundary_hold)
        if tool_grant is not None:
            native_hold = _native_read_preflight(route, timeout_seconds=timeout_seconds)
            if native_hold:
                return audit("HOLD", tier, reason, route, attempts, escalations, native_hold)
        attempt = _attempt(route, task_description, str(Path.cwd() if cwd is None else cwd),
                           deterministic_cmd, partial(_live_executor, codex_sessions_root=codex_sessions_root,
                                                      copilot_state_root=copilot_state_root,
                                                      timeout_seconds=timeout_seconds, tool_grant=tool_grant,
                                                      allowed_commands=allowed_commands,
                                                      execution_mode=execution_mode)
                           if executor is None else executor, acceptance_check,
                           require_model=strict_profile and requested_profile is not None)
        attempts.append(attempt)
        if str(attempt.get("telemetry_error", "")).endswith("copilot_model_unattributed"):
            # Usage already spent on an unattributed model is not retried away.
            return audit("HOLD", tier, reason, route, attempts, escalations, "copilot_model_unattributed")
        if attempt["accepted"]:
            return audit("COMPLETED", tier, reason, route, attempts, escalations)
        if strict_profile and requested_profile is not None:
            return audit("HOLD", tier, reason, route, attempts, escalations,
                          "strict_profile_escalation_blocked")
        if escalations >= max_escalations:
            return audit("FAILED", tier, reason, route, attempts, escalations)
        route = escalate_route(route, available_profiles=available_profiles, account_mode=account_mode)
        if route["decision"] != "HOLD":
            escalations += 1


def dispatch_agent_task(task_description, *, tool_grant="read", **kwargs) -> dict:
    """Dedicated guarded route; the surrounding tool must withhold operator APIs.

    Only expose task/routing data through a model-facing tool schema. Trusted
    platform configuration may supply the remaining data options. This wrapper
    cannot authenticate callers or prevent arbitrary Python code from invoking
    the separate operator API; external confinement must enforce that boundary.
    """
    if tool_grant is None:
        raise ValueError("agent tool_grant cannot be None")
    if "invocation_source" in kwargs:
        raise ValueError("agent invocation_source is reserved")
    for name in _AGENT_FILESYSTEM_INPUTS:
        if name in kwargs:
            raise ValueError(f"agent {name} is reserved for the operator")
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
    parser.add_argument("--policy-path", type=Path, default=None)
    parser.add_argument("--cwd", type=Path)
    parser.add_argument("--codex-sessions-root", type=Path)
    parser.add_argument("--copilot-state-root", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--max-escalations", type=int, default=2)
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS,
                        help="bound on each executor and acceptance command")
    parser.add_argument("--agent", action="store_const", const="agent", dest="invocation_source",
                        default="operator", help="guarded agent route; never permits operator code inputs")
    parser.add_argument("--tool-grant", choices=TOOL_GRANTS, default=None,
                        help="explicit scoped capability; omission is legacy operator mode, not read/isolation")
    parser.add_argument("--allow-command", dest="allowed_commands", action="append", default=[],
                        help="requested command prefix; execution grants HOLD without native isolation")
    parser.add_argument("--allow-code-execution", action="store_true",
                        help="legacy execution request; cannot attest isolation and will HOLD")
    parser.add_argument("--accept-pattern", action="append", default=[],
                        help="regex the final answer must match; a miss triggers escalation")
    parser.add_argument("--accept-cmd-json",
                        help="JSON argv run with the attempt on stdin; non-zero exit triggers escalation")
    parser.add_argument("--deterministic-cmd", nargs=argparse.REMAINDER,
                        help="trusted Orchestrator's exact T0 argv, never model output; must be last")
    args = vars(parser.parse_args(argv))
    dry_run, out = args.pop("dry_run"), args.pop("out")
    task = args.pop("task")
    patterns, accept_cmd = args.pop("accept_pattern"), args.pop("accept_cmd_json")
    try:
        if args["invocation_source"] == "agent" and (
                args["deterministic_cmd"] is not None or accept_cmd is not None or patterns or out is not None
                or any(args[name] is not None for name in _AGENT_FILESYSTEM_INPUTS)):
            raise ValueError("agent CLI cannot supply operator commands, acceptance helpers or filesystem inputs")
        if args["policy_path"] is None:
            args["policy_path"] = DEFAULT_POLICY_PATH
        command = json.loads(accept_cmd) if accept_cmd is not None else None
        args["acceptance_check"] = cli_acceptance_check(
            patterns, command, cwd=None if args["cwd"] is None else str(args["cwd"]),
            timeout_seconds=args["timeout_seconds"])
        if dry_run:
            args["tool_grant"], execution_mode = _execution_request(
                args["tool_grant"], args["invocation_source"])
            tier, reason = classify_task_tier(task, task_kind=args["task_kind"], risk_level=args["risk_level"])
            if args["max_escalations"] < 0:
                raise ValueError("max_escalations must be a non-negative integer")
            route = select_route(args["platform"], tier, requested_profile=args["requested_profile"],
                                 strict_profile=args["strict_profile"], available_profiles=args["available_profiles"],
                                 policy_path=args["policy_path"], account_mode=args["account_mode"])
            hold = route["hold_reason"]
            if tier == "T0" and route["effective_profile"] not in (None, "deterministic"):
                hold = "t0_requires_deterministic"
            grant = _validate_tool_grant(args["platform"], args["tool_grant"], args["allowed_commands"],
                                         args["allow_code_execution"])
            hold = hold or _execution_boundary_hold(
                route, tool_grant=args["tool_grant"], allowed_commands=grant, executor=None,
                allow_code_execution=args["allow_code_execution"], execution_mode=execution_mode)
            if args["tool_grant"] is not None:
                hold = hold or _native_read_preflight(route, timeout_seconds=args["timeout_seconds"])
            status = "HOLD" if route["decision"] == "HOLD" or hold else "DRY_RUN"
            result = _audit(status, tier, reason, route, [], 0, hold,
                            tool_grant=args["tool_grant"], allowed_commands=grant,
                            execution_mode=execution_mode)
        else:
            result = dispatch_task(task, **args)
        rendered = json.dumps(result, sort_keys=True, allow_nan=False) + "\n"
        if out:
            out.write_text(rendered, encoding="utf-8")
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}, sort_keys=True))
        return 1
    print(rendered, end="")
    return {"COMPLETED": 0, "DRY_RUN": 0, "HOLD": 2, "FAILED": 1}[result["status"]]


def agent_main(argv: list[str] | None = None) -> int:
    """Fixed CLI wrapper for a confined caller; source selection is reserved."""
    import sys
    return main(["--agent", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    raise SystemExit(main())
