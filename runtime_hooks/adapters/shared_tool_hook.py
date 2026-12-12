"""Opt-in tool event adapter; no hook engine or platform wiring."""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

SHELLS = {"bash", "powershell", "run_command", "run_in_terminal", "exec_command",
          "shell", "shell_command", "local_shell", "terminal"}
SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
CODEX_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
CODEX_ROLLOUT = re.compile(r"rollout-(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})-(.+)\.jsonl\Z", re.ASCII)
CODEX_HEADER_LIMIT = 128 * 1024
CODEX_ROLLOUT_LIMIT = 2 * 1024 * 1024
CODEX_COMPLETION_WINDOW_MS = 15_000
COMMAND_EXIT_FIELDS = ("command_exit_code", "inner_exit_code")
PATTERNS = (
    r"\bgit\s+push\b[^\n;&|]*?(?:--force(?:\s|$|=)|-f(?:\s|$))",
    r"\bgit\s+reset\s+--hard(?:\s|$)",
    r"\brm\s+-rf\s+['\"]?(?:/(?:\s|$|['\"])|~(?:/|\s|$|['\"]))",
    r"\bRemove-Item\b(?=[^\n;&|]*-Recurse\b)(?=[^\n;&|]*-Force\b)[^\n;&|]*?(?:['\"](?:[A-Za-z]:[\\/]|[\\/])['\"]|(?<![\w:])(?:[A-Za-z]:[\\/]|[\\/])(?=\s|$))",
)


def emit(value):
    try:
        sys.stdout.buffer.write((json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:
        pass


def extract(data):
    call = data.get("toolCall")
    call = call if isinstance(call, dict) else {}
    args = data.get("tool_input", data.get("toolArgs", call.get("args", {})))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, TypeError):
            args = {}
    args = args if isinstance(args, dict) else {}
    name = data.get("tool_name", data.get("toolName", call.get("name", "")))
    command = args.get("command", args.get("CommandLine", ""))
    return name if isinstance(name, str) else "", command if isinstance(command, str) else ""


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _unique_identifier(*values):
    identifiers = set()
    for value in values:
        if value is None:
            continue
        if not isinstance(value, str) or not value or not value.isprintable() or value != value.strip():
            return None
        identifiers.add(value)
    return next(iter(identifiers)) if len(identifiers) == 1 else None


def _tool_call_id(data):
    call = data.get("toolCall")
    return _unique_identifier(data.get("tool_call_id"), data.get("toolCallId"),
                              data.get("tool_use_id"), call.get("id") if isinstance(call, dict) else None)


def _local_absolute_path(path):
    return path.is_absolute() and not path.drive.startswith("\\") and path.root != "//"


def _codex_rollout_items(raw_path, session_id):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = Path(raw_path)
    root = home / "sessions"
    if not _local_absolute_path(home) or not _local_absolute_path(path) or not path.is_relative_to(root):
        raise ValueError("outside Codex sessions")
    match = CODEX_ROLLOUT.fullmatch(path.name)
    if (not match or match[7] != session_id
            or path.relative_to(root).parts[:-1] != match.groups()[:3]
            or path.resolve(strict=True) != path):
        raise ValueError("invalid Codex session path")
    datetime.datetime(*map(int, match.groups()[:6]))
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > CODEX_ROLLOUT_LIMIT:
        raise ValueError("invalid Codex session file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not os.path.samestat(opened, info) or not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1 or path.resolve(strict=True) != path):
            raise ValueError("Codex session file changed")
        header = stream.readline(CODEX_HEADER_LIMIT + 1)
        if len(header) > CODEX_HEADER_LIMIT or not header.endswith(b"\n"):
            raise ValueError("invalid Codex session header")
        # Read the full bounded remainder, since an unseen duplicate could make a tail match ambiguous.
        body = stream.read(CODEX_ROLLOUT_LIMIT + 1 - len(header))
        after = os.fstat(stream.fileno())
        if (len(header) + len(body) > CODEX_ROLLOUT_LIMIT or not body.endswith(b"\n")
                or after.st_size != len(header) + len(body) or after.st_mtime_ns != opened.st_mtime_ns
                or after.st_nlink != 1 or path.resolve(strict=True) != path or not os.path.samestat(after, path.stat())):
            raise ValueError("unstable or incomplete Codex session file")
    return json.loads(header, object_pairs_hook=_unique_object), body.splitlines()


def _codex_completion_exit_code(payload, item, session_id, cwd, command):
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    if (payload.get("thread_id") != session_id or item.get("source") != "unified_exec_startup"
            or not isinstance(item.get("process_id"), str)
            or not re.fullmatch(r"[1-9][0-9]{0,9}", item["process_id"])):
        return None
    command_cwd = urlsplit(item["cwd"])
    if (command_cwd.scheme != "file" or command_cwd.netloc or command_cwd.query or command_cwd.fragment
            or not command_cwd.path.startswith("/")):
        return None
    local_cwd = Path(url2pathname(command_cwd.path))
    if not _local_absolute_path(local_cwd) or local_cwd.resolve(strict=True) != cwd:
        return None
    argv = item.get("command")
    if not isinstance(argv, list) or not argv or argv[-1] != command:
        return None
    completed_at = payload.get("completed_at_ms")
    code = item.get("exit_code")
    if (type(completed_at) is int and 0 <= time.time_ns() // 1_000_000 - completed_at <= CODEX_COMPLETION_WINDOW_MS
            and type(code) is int and -(2**31) <= code < 2**31 and code != -1
            and item.get("status") == ("completed" if code == 0 else "failed")):
        return code
    return None


def _codex_rollout_exit_code(data, cwd):
    args = data.get("tool_input")
    session_id, turn_id, tool_id = (data.get(key) for key in ("session_id", "turn_id", "tool_use_id"))
    if (data.get("hook_event_name") != "PostToolUse" or data.get("tool_name") != "Bash"
            or not isinstance(data.get("tool_response"), str)
            or type(args) is not dict or set(args) != {"command"} or not isinstance(args["command"], str)
            or not args["command"] or not all(isinstance(i, str) and CODEX_ID.fullmatch(i) for i in (session_id, turn_id))
            or not isinstance(tool_id, str) or not tool_id or len(tool_id) > 256):
        return None
    try:
        hook_cwd = Path(data["cwd"])
        if not _local_absolute_path(hook_cwd) or hook_cwd.resolve(strict=True) != cwd:
            return None
        header, lines = _codex_rollout_items(data["transcript_path"], session_id)
        meta = header["payload"]
        session_cwd = Path(meta["cwd"])
        if (header["type"] != "session_meta" or meta["id"] != session_id or meta["session_id"] != session_id
                or not _local_absolute_path(session_cwd) or session_cwd.resolve(strict=True) != cwd):
            return None
        active_turn = None
        seen_turn = False
        found_call = False
        code = None
        for line in lines:
            row = json.loads(line, object_pairs_hook=_unique_object)
            if row["type"] == "session_meta":
                return None
            payload = row["payload"]
            kind = payload.get("type")
            if row["type"] == "event_msg" and kind == "task_started":
                active_turn = payload["turn_id"]
                if found_call or (seen_turn and active_turn == turn_id):
                    return None
                seen_turn = seen_turn or active_turn == turn_id
            elif row["type"] == "event_msg" and kind == "task_complete":
                active_turn = None
                if found_call:
                    return None
            elif row["type"] == "response_item" and payload.get("call_id") == tool_id:
                if (kind != "function_call" or active_turn != turn_id or found_call or payload.get("name") != "exec_command"
                        or json.loads(payload["arguments"], object_pairs_hook=_unique_object).get("cmd") != args["command"]):
                    return None
                found_call = True
            elif row["type"] == "event_msg" and kind == "item_completed" and payload.get("item", {}).get("id") == tool_id:
                item = payload["item"]
                if (not found_call or code is not None or active_turn != turn_id or payload.get("turn_id") != turn_id
                        or item.get("type") != "CommandExecution"):
                    return None
                code = _codex_completion_exit_code(payload, item, session_id, cwd, args["command"])
                if code is None:
                    return None
        return code if active_turn == turn_id else None
    except (AttributeError, KeyError, OSError, RecursionError, RuntimeError, TypeError, ValueError):
        return None


def _structured_exit_codes(data):
    response = data.get("tool_response")
    result = data.get("result")
    sources = (data, response if isinstance(response, dict) else {},
               result if isinstance(result, dict) else {})
    return [source[key] for source in sources for key in ("exit_code", "exitCode")
            if key in source and source[key] is not None]


def exit_code(data, platform, name, event_type, cwd):
    # Exit status has meaning only for a shell tool, not file contents or
    # arbitrary API error codes from another tool.
    if not isinstance(name, str) or name.casefold() not in SHELLS:
        return None
    response = data.get("tool_response")
    result = data.get("result")
    response = response if isinstance(response, dict) else {}
    result = result if isinstance(result, dict) else {}
    codes = _structured_exit_codes(data)
    if codes:
        return codes[0] if all(type(code) is int and code == codes[0] for code in codes) else None
    if platform == "codex" and event_type == "post_tool_use":
        return _codex_rollout_exit_code(data, cwd)
    tool_result = data.get("toolResult")
    tool_result = tool_result if isinstance(tool_result, dict) else {}
    if platform == "copilot":
        text = tool_result.get("textResultForLlm")
        if isinstance(text, str):
            match = re.search(r"(?:\A|\n)<shellId: [^<>\r\n]+ completed with exit code (-?\d+)>\s*\Z", text)
            if match:
                return int(match.group(1))
    if platform == "claude" and event_type == "post_tool_use_failure":
        error = data.get("error")
        if isinstance(error, str):
            match = re.fullmatch(r"\s*Exit code\s+(-?\d+)\s*", error, re.I)
            if match:
                return int(match.group(1))
    return None


def preview(keys):
    for value in keys:
        if value:
            return str(value)[:240]
    return ""


def record(data, platform, name, started, event_type):
    sid = data.get("session_id", data.get("sessionId", data.get("conversationId")))
    cwd = data.get("cwd")
    if not isinstance(sid, str) or not SESSION.fullmatch(sid) or not isinstance(cwd, str):
        return
    try:
        root = Path(cwd).resolve(strict=True)
        if not root.is_dir():
            return
        obs_root = (root / "artifacts" / "runtime" / "hook-observations").resolve()
        sessions = (root / "artifacts" / "runtime" / "sessions").resolve()
        if not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions):
            return
        target = obs_root / sid / ("permission-events.jsonl" if event_type.startswith("permission_") else "tool-events.jsonl")
        if not target.resolve().is_relative_to(obs_root) or target.resolve().is_relative_to(sessions):
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.resolve().is_relative_to(obs_root) or target.resolve().is_relative_to(sessions):
            return
        error = data.get("error") or data.get("tool_error") or data.get("is_error")
        response = data.get("tool_response")
        response = response if isinstance(response, dict) else {}
        tool_result = data.get("toolResult")
        tool_result = tool_result if isinstance(tool_result, dict) else {}
        event = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 "platform": platform, "event": event_type, "tool_name": name}
        if event_type.startswith("permission_"):
            event.update(session_id=sid, decision=data.get("decision"),
                         reason_preview=preview((data.get("reason"), data.get("message"),
                                                       data.get("error"))),
                         auto_approved=False)
        else:
            codes = _structured_exit_codes(data) if name.casefold() in SHELLS else []
            exit_conflict = bool(codes) and not all(
                type(code) is int and code == codes[0] for code in codes)
            code = exit_code(data, platform, name, event_type, root)
            # A nonzero error code remains failure evidence even when it is
            # not trustworthy as a shell process exit status.
            reported_error_code = data.get("error_code")
            has_error = (exit_conflict or event_type == "post_tool_use_failure" or bool(error) or
                         (code is not None and code != 0) or
                         (type(reported_error_code) is int and reported_error_code != 0) or
                         str(tool_result.get("resultType", "")).casefold() in {"failure", "error", "denied"})
            error_preview = preview((data.get("error"), data.get("tool_error"),
                                     data.get("message"), data.get("reason"),
                                     response.get("stderr"), data.get("is_error")))
            text_result = tool_result.get("textResultForLlm")
            if has_error and not error_preview and isinstance(text_result, str):
                error_preview = text_result.strip()[:240]
            event.update(has_error=has_error, error_preview=error_preview,
                         exit_code=code, exit_code_available=code is not None)
            if exit_conflict:
                event["exit_code_conflict"] = True
            tool_id = _tool_call_id(data)
            if tool_id is not None:
                event["tool_call_id"] = tool_id
            if platform == "antigravity":
                bound_session = _unique_identifier(data.get("session_id"), data.get("sessionId"),
                                                   data.get("conversationId"))
                if bound_session == sid and _local_absolute_path(Path(cwd)):
                    event.update(session_id=sid, worktree=str(root))
                if event_type == "post_tool_use" and name.casefold() in SHELLS:
                    result = data.get("result")
                    sources = (data, response, result if isinstance(result, dict) else {})
                    for field in COMMAND_EXIT_FIELDS:
                        values = [source[field] for source in sources if field in source]
                        if values:
                            # Keep invalid evidence distinguishable from absence without logging its payload.
                            event[field] = values[0] if all(
                                type(value) is int and value == values[0] for value in values
                            ) else "invalid_or_conflicting"
                for signal in ("canceled", "cancelled", "timeout", "timed_out", "timedOut"):
                    if data.get(signal) is True:
                        event[signal] = True
                if data.get("status") in ("failed", "error", "canceled", "cancelled", "timeout", "timed_out"):
                    event["status"] = data["status"]
        event["handler_elapsed_ms"] = round((time.monotonic() - started) * 1000, 3)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        if event_type == "post_tool_use" and platform == "antigravity" and name.casefold() in {"invoke_subagent", "send_message"}:
            target = obs_root / sid / "subagent-events.jsonl"
            if not target.resolve().is_relative_to(obs_root) or target.resolve().is_relative_to(sessions):
                return
            call = data.get("toolCall")
            args = call.get("args") if isinstance(call, dict) else None
            args = args if isinstance(args, dict) else {}
            observation = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                           "platform": platform, "event": "subagent_tool_observed",
                           "source": "post_tool_use_alternative", "session_id": sid,
                           "tool_name": name, "role": args.get("Role"),
                           "type_name": args.get("TypeName"), "model": args.get("Model"),
                           "recipient": args.get("Recipient"), "has_error": event["has_error"],
                           "handler_elapsed_ms": round((time.monotonic() - started) * 1000, 3)}
            with target.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(observation, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception:
        pass


def codex_model_select_update(data):
    """Apply the qualified default to an isolated spawn without explicit overrides."""
    args = data.get("tool_input")
    if not isinstance(args, dict) or args.get("fork_turns") != "none":
        return None
    if args.get("fork_context") or args.get("agent_type") not in (None, "default"):
        return None
    if "model" in args or "reasoning_effort" in args:
        return None
    task = args.get("message")
    if not isinstance(task, str) or not task.strip():
        return None

    framework = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(framework))
    from governance_tools.model_select_dispatch import classify_task_tier
    from governance_tools.model_select_router import profile_records, select_route

    tier, reason = classify_task_tier(task)
    if tier == "T0" or reason.startswith("conservative fallback"):
        return None
    route = select_route("codex", tier, strict_profile=True)
    if route["decision"] != "SELECTED":
        return None
    model, effort = route["effective_profile"], route["effective_effort"]
    if not any(
        (record["model_id"], record["tier"], record["effort"], record["status"])
        == (model, tier, effort, "qualified")
        for record in profile_records("codex")
    ):
        return None
    return {**args, "model": model, "reasoning_effort": effort}


def main():
    started = time.monotonic()
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", required=True, choices=("claude", "copilot", "vscode", "antigravity", "codex"))
    parser.add_argument("--event", required=True, choices=("pre_tool_use", "post_tool_use", "post_tool_use_failure", "permission_request", "permission_denied"))
    parser.add_argument("--enable-destructive-guard", action="store_true")
    parser.add_argument("--enable-codex-model-select", action="store_true")
    options = parser.parse_args()
    allow = {"decision": "allow"} if options.platform == "antigravity" else {}
    try:
        reject_duplicate_fields = options.platform == "antigravity" and options.event == "post_tool_use"
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"),
                          object_pairs_hook=_unique_object if reject_duplicate_fields else None)
        if not isinstance(data, dict):
            raise ValueError("expected object")
        name, command = extract(data)
        if options.event != "pre_tool_use":
            record(data, options.platform, name, started, options.event)
            emit({})
            return
        enabled = options.enable_destructive_guard or os.environ.get("AI_GOVERNANCE_ENABLE_DESTRUCTIVE_GUARD") == "1"
        if enabled and name.casefold() in SHELLS and any(re.search(p, command, re.I) for p in PATTERNS):
            reason = "Destructive shell command blocked by the opt-in guard."
            if options.platform in ("claude", "vscode", "codex"):
                emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}})
            elif options.platform == "antigravity":
                emit({"decision": "deny", "reason": reason})
            else:
                emit({"permissionDecision": "deny", "permissionDecisionReason": reason})
            return
        if (options.enable_codex_model_select and options.platform == "codex"
                and name == "spawn_agent" and data.get("hook_event_name") == "PreToolUse"):
            updated = codex_model_select_update(data)
            if updated is not None:
                # Codex requires allow for a rewrite. Its standard authorization still follows.
                emit({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "updatedInput": updated,
                }})
                return
    except Exception:
        pass
    emit({} if options.event != "pre_tool_use" else allow)


if __name__ == "__main__":
    main()
