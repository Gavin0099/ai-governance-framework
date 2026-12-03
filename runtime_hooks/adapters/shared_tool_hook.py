"""Opt-in tool event adapter; no hook engine or platform wiring."""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import sys
import time

SHELLS = {"bash", "powershell", "run_command", "run_in_terminal", "exec_command",
          "shell", "shell_command", "local_shell", "terminal"}
SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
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


def exit_code(data, platform, name, event_type):
    # Exit status has meaning only for a shell tool, not file contents or
    # arbitrary API error codes from another tool.
    if not isinstance(name, str) or name.casefold() not in SHELLS:
        return None
    response = data.get("tool_response")
    result = data.get("result")
    response = response if isinstance(response, dict) else {}
    result = result if isinstance(result, dict) else {}
    for value in (data.get("exit_code"), data.get("exitCode"),
                  response.get("exit_code"), response.get("exitCode"),
                  result.get("exitCode")):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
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
        elapsed = round((time.monotonic() - started) * 1000, 3)
        event = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 "platform": platform, "event": event_type, "tool_name": name,
                 "handler_elapsed_ms": elapsed}
        if event_type.startswith("permission_"):
            event.update(session_id=sid, decision=data.get("decision"),
                         reason_preview=preview((data.get("reason"), data.get("message"),
                                                       data.get("error"))),
                         auto_approved=False)
        else:
            code = exit_code(data, platform, name, event_type)
            # A nonzero error code remains failure evidence even when it is
            # not trustworthy as a shell process exit status.
            reported_error_code = data.get("error_code")
            has_error = (event_type == "post_tool_use_failure" or bool(error) or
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


def main():
    started = time.monotonic()
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", required=True, choices=("claude", "copilot", "vscode", "antigravity", "codex"))
    parser.add_argument("--event", required=True, choices=("pre_tool_use", "post_tool_use", "post_tool_use_failure", "permission_request", "permission_denied"))
    parser.add_argument("--enable-destructive-guard", action="store_true")
    options = parser.parse_args()
    allow = {"decision": "allow"} if options.platform == "antigravity" else {}
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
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
    except Exception:
        pass
    emit({} if options.event != "pre_tool_use" else allow)


if __name__ == "__main__":
    main()
