"""Reconcile local Antigravity observations with a Consumer's ACP capture.

Use one trusted ACP channel per capture. Native session/update notifications
do not carry the session cwd. Supply the Consumer's sessionId-to-cwd binding
from session creation, or attach its cwd/worktree as notification metadata.
The hook's working directory and command arguments cannot supply that binding.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
import json
from pathlib import Path

from runtime_hooks.adapters.shared_tool_hook import (
    SHELLS,
    _local_absolute_path,
    _unique_identifier,
    _unique_object,
)


_STOP_STATUSES = {
    "canceled": "canceled", "cancelled": "canceled",
    "timeout": "timeout", "timed_out": "timeout",
}
_TERMINAL_STATUSES = {"completed", "failed", "error", *_STOP_STATUSES}
_PROGRESS_STATUSES = (None, "pending", "in_progress")
_COMMAND_EXIT_FIELDS = ("command_exit_code", "inner_exit_code")
_DUPLICATE_EXIT_CODE = object()


def _acp_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            if key != "exit_code":
                raise ValueError("duplicate JSON field")
            value = _DUPLICATE_EXIT_CODE
        result[key] = value
    return result


def _has_duplicate_exit(value):
    if value is _DUPLICATE_EXIT_CODE:
        return True
    if isinstance(value, dict):
        return any(_has_duplicate_exit(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_duplicate_exit(item) for item in value)
    return False


def _object(value):
    return value if isinstance(value, dict) else {}


def _worktree(*records, session_worktree=None):
    values = [record[key] for record in records for key in ("worktree", "cwd") if key in record]
    if session_worktree is not None:
        values.append(session_worktree)
    paths = set()
    for value in values:
        if not isinstance(value, (str, Path)):
            raise ValueError("invalid worktree")
        path = Path(value)
        if not _local_absolute_path(path):
            raise ValueError("worktree must be an absolute local path")
        resolved = path.resolve(strict=True)
        if not resolved.is_dir():
            raise ValueError("worktree must be a directory")
        paths.add(resolved)
    if len(paths) > 1:
        raise ValueError("conflicting worktrees")
    return next(iter(paths), None)


def _signals(record):
    signals = set()
    status = record.get("status")
    if isinstance(status, str) and status in _STOP_STATUSES:
        signals.add(_STOP_STATUSES[status])
    if record.get("canceled") is True or record.get("cancelled") is True:
        signals.add("canceled")
    if any(record.get(key) is True for key in ("timeout", "timed_out", "timedOut")):
        signals.add("timeout")
    if status in ("failed", "error") or any(record.get(key) for key in ("error", "has_error", "is_error", "tool_error")):
        signals.add("error")
    return signals


def _observation_key(observation):
    return (_unique_identifier(observation.get("session_id"), observation.get("conversationId")),
            _unique_identifier(observation.get("tool_call_id")))


def _outcome(observation, observation_count, updates, session_worktree, result):
    if observation.get("exit_code_conflict"):
        return "unknown", "hook_exit_code_conflict"
    if None in _observation_key(observation):
        return "unknown", "missing_or_ambiguous_observation_identity"
    if observation_count != 1:
        return "unknown", "duplicate_observation"
    try:
        worktree = _worktree(observation)
        if worktree is None:
            return "unknown", "missing_observation_worktree"
        result["worktree"] = str(worktree)
        completions = []
        signals = _signals(observation)
        for event, params, update in updates:
            if _has_duplicate_exit(event):
                return "unknown", "duplicate_acp_exit_code"
            bound_worktree = _worktree(event, params, update, session_worktree=session_worktree)
            if bound_worktree is not None and bound_worktree != worktree:
                return "unknown", "worktree_mismatch"
            raw_output = _object(update.get("rawOutput"))
            signals.update(_signals(update), _signals(raw_output))
            status = update.get("status")
            if completions and status in _PROGRESS_STATUSES:
                return "unknown", "progress_after_completion"
            if isinstance(status, str) and status in _TERMINAL_STATUSES:
                completions.append((bound_worktree, update, raw_output))
            elif (status not in _PROGRESS_STATUSES or "exit_code" in raw_output
                  or any(key in update or key in raw_output for key in _COMMAND_EXIT_FIELDS)):
                return "unknown", "invalid_acp_update"
    except (ValueError, OSError, RuntimeError):
        return "unknown", "invalid_or_conflicting_worktree"

    if len(completions) > 1:
        return "unknown", "duplicate_acp_completion"
    if not completions:
        return "unknown", "missing_acp_completion"
    bound_worktree, update, raw_output = completions[0]
    if bound_worktree is None:
        return "unknown", "missing_acp_worktree"

    outer = raw_output.get("exit_code")
    hook = observation.get("exit_code")
    command_codes = [source[key] for source in (observation, update, raw_output)
                     for key in _COMMAND_EXIT_FIELDS if source.get(key) is not None]
    if any(type(code) is not int for code in (outer, hook, *command_codes) if code is not None):
        return "unknown", "invalid_exit_code"
    if len(set(command_codes)) > 1:
        return "unknown", "conflicting_command_exit_codes"
    inner = command_codes[0] if command_codes else None
    if hook is not None and outer is not None and hook != outer and hook != inner:
        return "unknown", "conflicting_hook_and_acp_exit_codes"
    result.update(acp_exit_code=outer, command_exit_code=inner)
    if inner is not None:
        result["outcome_scope"] = "outer_and_inner_command"

    stopped = signals & {"canceled", "timeout"}
    if len(stopped) > 1:
        return "unknown", "conflicting_stop_signals"
    if stopped:
        outcome = stopped.pop()
        return outcome, outcome
    if outer is None:
        return "unknown", "missing_acp_exit_code"
    if outer != 0:
        return "failed", "nonzero_acp_exit_code"
    if inner not in (None, 0):
        return "failed", "nonzero_command_exit_code"
    if "error" in signals:
        return "unknown", "error_with_zero_exit_code"
    return "success", "verified_acp_exit_code"


def reconcile(
    observations: Iterable[dict],
    acp_events: Iterable[dict],
    *,
    session_worktrees: Mapping[str, str | Path] | None = None,
) -> list[dict]:
    """Return one result per Antigravity shell PostToolUse observation, in input order.

    `session_worktrees` maps ACP session IDs to Consumer-captured absolute paths.
    Missing observations produce an unknown result with null IDs. The returned
    `acp_exit_code` is the outer run_command code. `command_exit_code` is only
    populated by a separately reported structured command code.
    """
    shell_observations = [row for row in observations if row.get("platform") == "antigravity"
                          and row.get("event") == "post_tool_use"
                          and str(row.get("tool_name", "")).casefold() in SHELLS]
    counts = Counter(map(_observation_key, shell_observations))
    updates = defaultdict(list)
    for event in acp_events:
        if event.get("method") != "session/update":
            continue
        params = _object(event.get("params"))
        update = _object(params.get("update"))
        if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
            key = (_unique_identifier(params.get("sessionId")), _unique_identifier(update.get("toolCallId")))
            if None not in key:
                updates[key].append((event, params, update))

    session_worktrees = session_worktrees or {}
    results = []
    for observation in shell_observations:
        key = _observation_key(observation)
        result = _result(*key)
        result["outcome"], result["reason"] = _outcome(
            observation, counts[key], updates.get(key, ()), session_worktrees.get(key[0]), result,
        )
        results.append(result)
    return results or [_result(None, None)]


def _result(session_id, tool_call_id):
    return {"session_id": session_id, "tool_call_id": tool_call_id, "worktree": None,
            "outcome": "unknown", "reason": "missing_observation",
            "acp_exit_code": None, "command_exit_code": None, "outcome_scope": "outer_acp_tool"}


def _read_records(path, *, acp=False):
    try:
        content = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    if content.lstrip().startswith("["):
        rows = json.loads(content, object_pairs_hook=_acp_object if acp else _unique_object)
    else:
        rows = [json.loads(line, object_pairs_hook=_acp_object if acp else _unique_object)
                for line in content.split("\n") if line.strip()]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("expected JSON objects in capture")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0],
                                     epilog="The CLI exit status reports whether a report was produced. "
                                            "Success attests the outer ACP tool exit only unless a structured "
                                            "inner command exit code is present; outcome_scope states the scope.")
    parser.add_argument("--observations", required=True, type=Path, help="tool-events.jsonl or its session directory")
    parser.add_argument("--acp-events", required=True, type=Path, help="Trusted ACP JSONL capture or JSON array")
    parser.add_argument("--session-worktree", action="append", default=[], metavar="SESSION_ID=PATH",
                        help="Consumer-captured cwd bound to an ACP session. May be repeated for distinct sessions.")
    parser.add_argument("--json", action="store_true", help="Print a JSON array of outcomes")
    args = parser.parse_args(argv)
    session_worktrees = {}
    for binding in args.session_worktree:
        session_id, separator, path = binding.partition("=")
        if not separator or not _unique_identifier(session_id) or not path or session_id in session_worktrees:
            parser.error("--session-worktree requires a unique SESSION_ID=PATH binding")
        session_worktrees[session_id] = path

    try:
        observations = args.observations
        if observations.is_dir():
            observations /= "tool-events.jsonl"
        results = reconcile(_read_records(observations), _read_records(args.acp_events, acp=True),
                            session_worktrees=session_worktrees)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(f"could not read reconciliation inputs: {exc}")

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for row in results:
            identity = "/".join(value or "?" for value in (row["session_id"], row["tool_call_id"]))
            print(f"{identity}: {row['outcome']} ({row['reason']}; scope={row['outcome_scope']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
