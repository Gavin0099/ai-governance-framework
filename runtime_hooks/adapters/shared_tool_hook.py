"""Opt-in tool event adapter; no hook engine or platform wiring."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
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


def observable_direct_codex_exec(command, _depth=0):
    """Recognize literal shell commands, not opaque programs or OS activity.

    This is not a shell interpreter or an OS isolation boundary.
    """
    if _depth > 4:
        return False
    # Command substitution still executes inside double quotes. Inspect its
    # literal contents independently while leaving ordinary quoted text inert.
    quote = None
    i = 0
    while i < len(command):
        char = command[i]
        if char == "\\" and quote != "'":
            i += 2
            continue
        if char in "'\"" and (quote is None or quote == char):
            quote = None if quote else char
        elif char == "`" and quote != "'":
            j = i + 1
            while j < len(command):
                if command[j] == "\\":
                    j += 2
                    continue
                if command[j] == "`":
                    break
                j += 1
            if j < len(command) and observable_direct_codex_exec(command[i + 1:j], _depth + 1):
                return True
            i = j + 1
            continue
        elif quote != "'" and command.startswith("$(", i):
            start, depth, inner_quote = i + 2, 1, None
            j = start
            while j < len(command) and depth:
                c = command[j]
                if c == "\\" and inner_quote != "'":
                    j += 2
                    continue
                if c in "'\"" and (inner_quote is None or inner_quote == c):
                    inner_quote = None if inner_quote else c
                elif inner_quote is None:
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                j += 1
            if depth == 0 and observable_direct_codex_exec(command[start:j - 1], _depth + 1):
                return True
            i = j
            continue
        i += 1
    # Protect quoted punctuation from being confused with shell separators.
    protected = {char: chr(0xE000 + i) for i, char in enumerate(";&|(){}\n'\" $")}
    masked, quote = [], None
    i = 0
    while i < len(command):
        char = command[i]
        if char == "\\" and quote != "'" and i + 1 < len(command) and command[i + 1] in protected:
            masked.append(protected[command[i + 1]])
            i += 2
            continue
        if char in "'\"" and (quote is None or quote == char):
            quote = None if quote else char
        masked.append(protected.get(char, char) if quote and char not in "'\"" else (";" if char == "\n" and not quote else char))
        i += 1
    try:
        lexer = shlex.shlex("".join(masked), posix=True, punctuation_chars=";&|(){}")
        lexer.whitespace_split = True
        lexer.commenters = ""
        lexer.escape = ""  # Preserve Windows executable paths.
        tokens = list(lexer)
    except ValueError:
        return False
    separators = set(";&|(){}")
    def boundary(token):
        return bool(token) and all(char in separators for char in token)

    def restore(token):
        for char, replacement in protected.items():
            token = token.replace(replacement, char)
        return token

    def command_position(index):
        start = index
        while start > 0 and not boundary(tokens[start - 1]):
            start -= 1
        pos = start
        while pos < index:
            tok = tokens[pos]
            if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", tok):
                pos += 1
            elif tok in ("nohup", "exec", "if", "while", "until", "then", "do", "else", "!"):
                pos += 1
            elif tok == "command":
                pos += 1
                while pos < index and tokens[pos] in ("-p", "-v", "-V"):
                    pos += 1
                if pos < index and tokens[pos] == "--":
                    pos += 1
            elif tok == "env":
                pos += 1
                while pos < index:
                    opt = tokens[pos]
                    if opt == "--":
                        pos += 1
                        break
                    if opt in ("-u", "--unset", "-C", "--chdir"):
                        pos += 2
                    elif opt.startswith("-") and opt != "-":
                        pos += 1
                    elif re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", opt):
                        pos += 1
                    else:
                        break
            else:
                return False
        return pos == index

    shell_names = {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "bash", "sh"}
    # Inspect literal shell payloads only; opaque executables such as Python
    # remain outside the hook's observation boundary.
    for i, token in enumerate(tokens):
        executable = token.replace("\\", "/").rsplit("/", 1)[-1].casefold()
        if executable == "env" and command_position(i):
            end = i + 1
            while end < len(tokens) and not boundary(tokens[end]):
                end += 1
            def _env_split_hits(head_str, tail_start):
                payload = restore(head_str)
                if tail_start < end:
                    payload = " ".join([payload] + [restore(t) for t in tokens[tail_start:end]])
                return observable_direct_codex_exec(payload, _depth + 1)

            j = i + 1
            while j < end:
                opt = tokens[j]
                if opt == "--":
                    break
                if opt in ("-S", "--split-string") and j + 1 < end:
                    if _env_split_hits(tokens[j + 1], j + 2):
                        return True
                    j += 2
                elif opt.startswith("--split-string="):
                    if _env_split_hits(opt.split("=", 1)[1], j + 1):
                        return True
                    j += 1
                elif opt.startswith("-") and not opt.startswith("--") and "S" in opt[1:]:
                    attached = opt[opt.index("S", 1) + 1:]
                    if attached:
                        if _env_split_hits(attached, j + 1):
                            return True
                        j += 1
                    elif j + 1 < end:
                        if _env_split_hits(tokens[j + 1], j + 2):
                            return True
                        j += 2
                    else:
                        j += 1
                elif opt in ("-u", "--unset", "-C", "--chdir"):
                    j += 2
                elif opt.startswith("-") and opt != "-":
                    j += 1
                elif re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", opt):
                    j += 1
                else:
                    break
        if executable in shell_names and command_position(i):
            end = i + 1
            while end < len(tokens) and not boundary(tokens[end]):
                end += 1
            for j in range(i + 1, end - 1):
                if tokens[j].casefold() in ("/c", "/k", "-c", "-lc", "-command"):
                    # A quoted shell program is one argument. Preserve that
                    # boundary; rejoining later arguments can turn text into code.
                    payload = restore(tokens[j + 1])
                    if tokens[j].casefold() in ("/c", "/k", "-command") and end > j + 2:
                        payload = " ".join(shlex.quote(restore(t)) for t in tokens[j + 1:end])
                    if observable_direct_codex_exec(payload, _depth + 1):
                        return True
                    break
    for i, token in enumerate(tokens[:-1]):
        name = token.replace("\\", "/").rsplit("/", 1)[-1].casefold()
        if name in ("codex", "codex.exe", "codex.cmd", "codex.bat") and tokens[i + 1].casefold() == "exec":
            # Do not mistake text passed as an argument to a program for a command.
            if command_position(i):
                return True
    return False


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


def _packet_spawn_route(data, args, packet_name, approved_sha):
    """Use only controller-supplied packet binding and a unique READY route."""
    if not re.fullmatch(r"[a-f0-9]{64}", approved_sha or "") or not packet_name:
        return None
    from governance_tools.composed_hook import _git_environment
    from governance_tools.orchestrator_status import (
        _advance_state, _dependencies, _json_block_match, _packet, _relative_parts, _route_key,
        _review_attempt_holds, _route_status, _section_match, validate_test_repair_sources,
    )
    from governance_tools.model_select_dispatch import classify_task_tier
    from governance_tools.model_select_router import profile_records, select_route

    root = Path.cwd().resolve(strict=True)
    if data.get("cwd") is not None and Path(data["cwd"]).resolve(strict=True) != root:
        return None
    def git(*arguments):
        return subprocess.run(["git", *arguments], cwd=root, env=_git_environment(),
                              capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    if Path(git("rev-parse", "--show-toplevel")).resolve(strict=True) != root:
        return None
    packet_path = Path(packet_name)
    if not packet_path.is_absolute():
        return None
    packet_path = packet_path.absolute()
    if (packet_path.resolve(strict=True) != packet_path or not packet_path.is_relative_to(root / "memory")
            or not packet_path.is_file() or packet_path.stat().st_nlink != 1):
        return None
    raw = packet_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != approved_sha:
        return None
    document = raw.decode("utf-8")
    if any(len(re.findall(rf"^## {name}[ \t]*\r?$", document, re.MULTILINE)) != 1
           for name in ("identity", "routing")):
        return None
    json.loads(_json_block_match(_section_match(document, "routing")[1])[1], object_pairs_hook=_unique_object)
    task_id, packet = _packet(document)
    if args.get("task_name") != task_id:
        return None
    identity = _section_match(document, "identity")[1]
    worktrees = re.findall(r"^- worktree:[ \t]*(.*?)[ \t]*\r?$", identity, re.MULTILINE)
    if len(worktrees) != 1:
        return None
    worktree = json.loads(worktrees[0])
    if not isinstance(worktree, str) or Path(worktree).resolve(strict=True) != root:
        return None
    heads = re.findall(r"^- base_commit:[ \t]*([a-f0-9]{40}|[a-f0-9]{64})[ \t]*\r?$", identity, re.MULTILINE)
    if heads != [git("rev-parse", "--verify", "HEAD^{commit}")]:
        return None
    state_path = packet_path.parent.joinpath(*_relative_parts(packet["run_state"]))
    if (state_path == packet_path or state_path.resolve(strict=True) != state_path
            or not state_path.is_file() or state_path.stat().st_nlink != 1):
        return None
    inspected_state = state_path.read_bytes()
    state_document = inspected_state.decode("utf-8")
    if len(re.findall(r"^## routing observations[ \t]*\r?$", state_document, re.MULTILINE)) != 1:
        return None
    observations = json.loads(_json_block_match(_section_match(state_document, "routing observations")[1])[1],
                              object_pairs_hook=_unique_object)
    ledger = observations.get("advance")
    authority = ledger.get("authority") if isinstance(ledger, dict) else None
    if authority is not None and not isinstance(authority, dict):
        return None
    dependencies = _dependencies(packet["routes"])
    validate_test_repair_sources(packet["routes"], dependencies)
    state_bytes, _, state, evaluated, attempts = _advance_state(
        state_path, task_id, packet, approved_sha, dependencies, authority, packet_path=packet_path)
    if state_bytes != inspected_state:
        return None
    observed = {_route_key(item) for item in evaluated["dispatches"]}
    held = _review_attempt_holds(packet, state, attempts, evaluated, packet_path)
    ready = []
    for route, selected in zip(packet["routes"], evaluated["routes"], strict=True):
        key = _route_key(route)
        status, _ = _route_status(key, dependencies[key], attempts, observed, route, packet, selected, held)
        if status == "READY":
            ready.append((route, selected))
    if len(ready) != 1:
        return None
    route, selected = ready[0]
    if "resume_from" in route:
        return None  # Evidence continuation requires controller preflight and a live grant.
    tier = route.get("tier")
    if (tier not in ("T1", "T2") or route.get("provider") != "openai"
            or route.get("risk_level") not in ("L0", "L1")):
        return None
    route_tier, route_reason = classify_task_tier(route["task"])
    if route_tier == "T3" and not route_reason.startswith("conservative fallback"):
        return None
    message_tier, reason = classify_task_tier(args["message"])
    if not reason.startswith("conservative fallback") and message_tier != tier:
        return None
    candidate = selected["profile"]
    chosen = select_route("codex", tier, requested_profile=candidate["model"], strict_profile=True)
    if (chosen["decision"] != "SELECTED" or chosen["effective_profile"] != candidate["model"]
            or chosen["effective_effort"] != candidate.get("effort")):
        return None
    model, effort = candidate["model"], candidate["effort"]
    if not any((record["model_id"], record["tier"], record["effort"], record["status"])
               == (model, tier, effort, "qualified") for record in profile_records("codex")):
        return None
    if (packet_path.read_bytes() != raw or state_path.read_bytes() != state_bytes
            or git("rev-parse", "--verify", "HEAD^{commit}") != heads[0]):
        return None
    return {**args, "model": model, "reasoning_effort": effort}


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

    packet_name = os.environ.get("AI_GOVERNANCE_CODEX_TASK_PACKET")
    packet_sha = os.environ.get("AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256")
    if packet_name is not None or packet_sha is not None:
        return _packet_spawn_route(data, args, packet_name, packet_sha)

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
        if (options.platform == "antigravity" and name.casefold() in SHELLS
                and observable_direct_codex_exec(command)):
            emit({"decision": "deny", "reason": "Direct agent codex exec is denied; use the existing isolated dispatch path. A routing receipt is not execution authorization. This hook cannot see subprocesses inside opaque programs."})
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
        # Codex flattens the collaboration namespace into the tool name.
        if (options.enable_codex_model_select and options.platform == "codex"
                and data.get("hook_event_name") == "PreToolUse"
                and name in ("spawn_agent", "collaborationspawn_agent")):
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
