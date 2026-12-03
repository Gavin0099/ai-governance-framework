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
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

# Runnable as `python <framework>/governance_tools/model_select_dispatch.py`
# without PYTHONPATH: an env-prefixed command did not match a consumer's
# `python ...` allow rule and was denied in Antigravity headless mode (D11).
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools.model_select_router import (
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
    # Chinese task wording (the owner writes zh-TW); \b does not apply to CJK.
    ("T3", r"安全(?:審查|性|漏洞|風險)|資安|架構|資料完整性|治理權限|根本原因|根因"),
    ("T2", r"實作|修正|修好|修復|修改|重構|審查|檢閱|除錯|寫測試|補測試"),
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
    turns, shutdowns = [], []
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
            metrics = data.get("modelMetrics")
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
    if (len(models) != 1 or not responses or responses & markers or "deterministic" in models
            or any(model.startswith("auto:") for model in models)):
        raise ValueError("copilot_model_missing_or_conflicting")
    model = next(iter(models))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model):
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
        elif model != expected_profile or selected & markers:
            raise ValueError("copilot_profile_mismatch")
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
                               "auto_tiers": sorted(auto_tiers)}}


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
    if platform == "claude" and profile in ("haiku", "sonnet", "opus"):
        return model.startswith(f"claude-{profile}-") and len(model) > len(f"claude-{profile}-")
    if platform == "copilot" and profile in ("auto:balance", "auto:intelligence"):
        return bool(model.strip()) and model not in ("auto", "auto:balance", "auto:intelligence", "deterministic")
    return model == profile


_AGY_MODEL_RE = re.compile(rb"gemini-[0-9.]+-[a-z]+(?:-[a-z]+)*|claude-[a-z]+-5-5(?:-[a-z]+)*")
# agy 1.5.10 conversation records: each generation row names only the base
# model it called; one large row holds the session's configuration, including
# the configured model id (base + effort). Observed, not a documented format.
_AGY_GENERATION_ROW_MAX = 20000


def _antigravity_evidence(stdout, conversations_root, profile):
    """Bind the run to its conversation record and verify the called model."""
    lines = [line for line in stdout.splitlines() if line.strip().startswith("{")]
    try:
        payload = json.loads(lines[-1])
    except (ValueError, IndexError) as exc:
        raise ValueError("antigravity_result_missing") from exc
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise ValueError("antigravity_result_not_success")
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


def _live_executor(route, task_description, *, cwd, deterministic_cmd,
                   codex_sessions_root=None, copilot_state_root=None, antigravity_conversations_root=None):
    """Invoke only the selected adapter, without shell interpolation."""
    profile = route["effective_profile"]
    effort = route.get("effective_effort")
    if route["tier"] == "T0":
        if not deterministic_cmd:
            raise ValueError("T0 requires deterministic_cmd (an argument sequence)")
        command, prompt = list(deterministic_cmd), None
    elif route["platform"] == "claude":
        command = [_cli("claude"), "-p", "--model", profile, "--output-format", "json"]
        if effort:
            command += ["--effort", effort]
        prompt = task_description
    elif route["platform"] == "codex":
        command = [_cli("codex"), "exec", "-m", profile]
        if effort:
            command += ["-c", f"model_reasoning_effort={effort}"]
        command += ["-C", cwd, "-s", "read-only", "--json", "-"]
        prompt = task_description
    elif route["platform"] == "copilot":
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
    completed = subprocess.run(command, input=prompt, cwd=cwd, text=True,
                               encoding="utf-8", errors="replace", capture_output=True, shell=False)
    result = {"rc": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
    _, usage = _observations(result, parse_stdout=route["tier"] != "T0"
                             and route["platform"] not in ("copilot", "antigravity"))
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
        model, usage = _observations(result, parse_stdout=route["tier"] != "T0"
                                     and route["platform"] not in ("copilot", "antigravity"))
        for key in ("model_evidence", "telemetry_error"):
            if key in result:
                attempt[key] = copy.deepcopy(result[key])
    except Exception as exc:
        rc, stdout, stderr = 1, "", f"{type(exc).__name__}: {exc}"
        model, usage = None, dict.fromkeys(_USAGE_ALIASES)
    attempt.update(rc=rc, stdout=stdout, stderr=stderr, effective_model=model, usage=usage,
                   model_verified=not attempt.get("telemetry_error") and _model_matches(route["platform"], route["effective_profile"], model))
    accepted, reason = rc == 0, None if rc == 0 else f"executor_exit: {rc}"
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


def _audit(status, initial_tier, tier_reason, route, attempts, escalation_count, hold_reason=None):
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
        # The registered effort to apply; None when the profile sets none.
        "final_effort": (last["route"] if last else route).get("effective_effort"),
        "final_effective_model": last["effective_model"] if last else None,
        "model_verified": last["model_verified"] if last else False,
        "hold_reason": hold_reason,
        "capability_limit": route["capability_limit"],
        "total_cost_usd": total("cost_usd"),
        "total_duration_ms": total("duration_ms"),
        "attempts": attempts,
    }


def dispatch_task(task_description, *, platform, cwd=None, task_kind=None, risk_level=None,
                  requested_profile=None, strict_profile=False, available_profiles=None,
                  policy_path=DEFAULT_POLICY_PATH, executor=None, acceptance_check=None,
                  max_escalations=2, deterministic_cmd=None,
                  codex_sessions_root=None, copilot_state_root=None, account_mode="full",
                  antigravity_conversations_root=None) -> dict:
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
    """
    tier, reason = classify_task_tier(task_description, task_kind=task_kind, risk_level=risk_level)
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
            return _audit("HOLD", tier, reason, route, attempts, escalations,
                          hold_reason or "t0_requires_deterministic")
        attempt = _attempt(route, task_description, str(Path.cwd() if cwd is None else cwd),
                           deterministic_cmd, partial(_live_executor, codex_sessions_root=codex_sessions_root,
                                                      copilot_state_root=copilot_state_root,
                                                      antigravity_conversations_root=antigravity_conversations_root)
                           if executor is None else executor, acceptance_check,
                           require_model=strict_profile and requested_profile is not None)
        attempts.append(attempt)
        if attempt["accepted"]:
            return _audit("COMPLETED", tier, reason, route, attempts, escalations)
        if strict_profile and requested_profile is not None:
            return _audit("HOLD", tier, reason, route, attempts, escalations,
                          "strict_profile_escalation_blocked")
        if escalations >= max_escalations:
            return _audit("FAILED", tier, reason, route, attempts, escalations)
        route = escalate_route(route, available_profiles=available_profiles, account_mode=account_mode)
        if route["decision"] != "HOLD":
            escalations += 1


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
    parser.add_argument("--policy-path", type=Path, default=DEFAULT_POLICY_PATH)
    parser.add_argument("--cwd", type=Path)
    parser.add_argument("--codex-sessions-root", type=Path)
    parser.add_argument("--copilot-state-root", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--max-escalations", type=int, default=2)
    parser.add_argument("--deterministic-cmd", nargs=argparse.REMAINDER,
                        help="T0 command argv; must be the last option")
    args = vars(parser.parse_args(argv))
    dry_run, out = args.pop("dry_run"), args.pop("out")
    task = args.pop("task")
    try:
        if dry_run:
            tier, reason = classify_task_tier(task, task_kind=args["task_kind"], risk_level=args["risk_level"])
            if args["max_escalations"] < 0:
                raise ValueError("max_escalations must be a non-negative integer")
            route = select_route(args["platform"], tier, requested_profile=args["requested_profile"],
                                 strict_profile=args["strict_profile"], available_profiles=args["available_profiles"],
                                 policy_path=args["policy_path"], account_mode=args["account_mode"])
            hold = route["hold_reason"]
            if tier == "T0" and route["effective_profile"] not in (None, "deterministic"):
                hold = "t0_requires_deterministic"
            status = "HOLD" if route["decision"] == "HOLD" or hold else "DRY_RUN"
            result = _audit(status, tier, reason, route, [], 0, hold)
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


if __name__ == "__main__":
    raise SystemExit(main())
