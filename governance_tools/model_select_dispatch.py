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
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from .model_select_router import (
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


def _observations(result, *, parse_stdout=True):
    """Read Claude JSON, Codex JSONL, or normalized executor observations.

    Codex's turn usage is per turn; a missing measurement makes its sum unknown.
    Metadata-only events do not contribute usage. Every model observation must
    agree, including Claude modelUsage keys and normalized executor evidence.
    No requested profile is used as evidence of an effective model.
    """
    stdout = result.get("stdout", "") if parse_stdout else ""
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
    events = [event for event in events if isinstance(event, dict)]
    models = set()
    for event in [*events, result]:
        for field in ("effective_model", "model"):
            model = event.get(field)
            if isinstance(model, str) and model.strip():
                models.add(model)
        model_usage = event.get("modelUsage")
        if isinstance(model_usage, dict):
            models.update(name for name in model_usage if isinstance(name, str) and name.strip())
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
    return model == profile


def _live_executor(route, task_description, *, cwd, deterministic_cmd):
    """Invoke only the selected adapter. Prompts are stdin, never shell text."""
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
    else:
        raise ValueError(f"No built-in executor for {route['platform']}")
    start = time.perf_counter()
    completed = subprocess.run(command, input=prompt, cwd=cwd, text=True,
                               encoding="utf-8", errors="replace", capture_output=True, shell=False)
    result = {"rc": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
    _, usage = _observations(result, parse_stdout=route["tier"] != "T0")
    if route["tier"] == "T0":
        result["effective_model"] = "deterministic"
        usage = {key: 0 for key in _USAGE_ALIASES}
    if usage["duration_ms"] is None or route["tier"] == "T0":
        usage["duration_ms"] = round((time.perf_counter() - start) * 1000, 3)
    result["usage"] = usage
    return result


def _attempt(route, task_description, cwd, deterministic_cmd, executor, acceptance_check):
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
        model, usage = _observations(result, parse_stdout=route["tier"] != "T0")
    except Exception as exc:
        rc, stdout, stderr = 1, "", f"{type(exc).__name__}: {exc}"
        model, usage = None, dict.fromkeys(_USAGE_ALIASES)
    attempt.update(rc=rc, stdout=stdout, stderr=stderr, effective_model=model, usage=usage,
                   model_verified=_model_matches(route["platform"], route["effective_profile"], model))
    accepted, reason = rc == 0, None if rc == 0 else f"executor_exit: {rc}"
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
        "final_effective_model": last["effective_model"] if last else None,
        "model_verified": last["model_verified"] if last else False,
        "hold_reason": hold_reason,
        "total_cost_usd": total("cost_usd"),
        "total_duration_ms": total("duration_ms"),
        "attempts": attempts,
    }


def dispatch_task(task_description, *, platform, cwd=None, task_kind=None, risk_level=None,
                  requested_profile=None, strict_profile=False, available_profiles=None,
                  policy_path=DEFAULT_POLICY_PATH, executor=None, acceptance_check=None,
                  max_escalations=2, deterministic_cmd=None) -> dict:
    """Select before execution; replace failed/rejected attempts within the cap.

    Invalid caller arguments raise ValueError. Executor/check failures become
    audited attempts. A T0 fallback to a model is held to guarantee zero LLM
    calls. A model mismatch is reported, not silently treated as verification;
    callers may require verification in their acceptance check. A strict explicit
    profile request holds after failure instead of executing a replacement.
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
                         policy_path=policy_path)
    attempts, escalations = [], 0
    while True:
        hold_reason = route["hold_reason"]
        if route["decision"] == "HOLD" or (tier == "T0" and route["effective_profile"] != "deterministic"):
            return _audit("HOLD", tier, reason, route, attempts, escalations,
                          hold_reason or "t0_requires_deterministic")
        attempt = _attempt(route, task_description, str(Path.cwd() if cwd is None else cwd),
                           deterministic_cmd, _live_executor if executor is None else executor, acceptance_check)
        attempts.append(attempt)
        if attempt["accepted"]:
            return _audit("COMPLETED", tier, reason, route, attempts, escalations)
        if strict_profile and requested_profile is not None:
            return _audit("HOLD", tier, reason, route, attempts, escalations,
                          "strict_profile_escalation_blocked")
        if escalations >= max_escalations:
            return _audit("FAILED", tier, reason, route, attempts, escalations)
        route = escalate_route(route, available_profiles=available_profiles)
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
    parser.add_argument("--policy-path", type=Path, default=DEFAULT_POLICY_PATH)
    parser.add_argument("--cwd", type=Path)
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
                                 policy_path=args["policy_path"])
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
