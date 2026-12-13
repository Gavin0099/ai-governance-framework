"""Best-effort lifecycle observation and optional Claude compaction instructions."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter


_SUBAGENT_EVENTS = ("subagent_start", "subagent_stop")
_COMPACT_EVENTS = ("pre_compact", "post_compact")
_TASK_EVENTS = ("task_created", "task_completed", "teammate_idle")
_WORKTREE_EVENTS = ("worktree_create", "worktree_remove")
_CONFIG_EVENTS = ("instructions_loaded", "config_change")


def _emit(context):
    try:
        stream = sys.stdout.buffer
        output = ((context or "{}") + "\n").encode("utf-8")
        bytes_written = stream.write(output)
        stream.flush()
    except Exception:
        return False
    return bool(context) and bytes_written == len(output)


def _observation_target(root, bound, filename):
    runtime = root / "artifacts" / "runtime"
    obs_root = (runtime / "hook-observations").resolve()
    sessions = (runtime / "sessions").resolve()
    if not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions):
        return None
    target = obs_root / bound / filename
    parent = target.parent.resolve()
    destination = target.resolve()
    if (not parent.is_relative_to(obs_root) or parent.is_relative_to(sessions)
            or not destination.is_relative_to(obs_root) or destination.is_relative_to(sessions)):
        return None
    return target, destination


def _record(payload, platform, event, started, context_emitted):
    def field(*names):
        for name in names[:-1]:
            value = payload.get(name)
            if value:
                return value
        return payload.get(names[-1])

    session = field("session_id", "sessionId")
    bound = session
    if event in _SUBAGENT_EVENTS:
        filename = "subagent-events.jsonl"
        agent = field("agent_id", "agentId")
        parent = field("parent_agent_id", "parentAgentId")
        bound = parent or session or agent
        agent_name = field("agent_name", "agentName") or field("agent_display_name", "agentDisplayName")
        details = {"agent_id": agent, "parent_agent_id": parent,
                   "agent_type": field("agent_type", "agentType") or agent_name,
                   "agent_name": agent_name, "model": payload.get("model")}
    elif event in _COMPACT_EVENTS:
        filename = "compact-events.jsonl"
        details = {
            "trigger": field("trigger", "source"),
            "notification_only": not _supports_compaction_instructions(platform, event),
            "context_emitted": context_emitted,
            # The hook can observe its stdout write, not model receipt.
            "memory_delivered": False,
        }
    elif event in _TASK_EVENTS:
        filename = "task-events.jsonl"
        subject = field("subject", "title", "task_subject")
        details = {"task_id": field("task_id", "taskId", "id"),
                   "subject": subject[:240] if isinstance(subject, str) else None,
                   "status": field("status", "state"),
                   "teammate_id": field("teammate_id", "teammateId", "agent_id")}
    elif event in _WORKTREE_EVENTS:
        filename = "worktree-events.jsonl"
        details = {"worktree_path": field("worktree_path", "worktreePath", "path"),
                   "branch": field("branch", "branch_name", "branchName")}
    else:
        filename = "config-events.jsonl"
        details = {"file_path": field("file_path", "filePath", "path", "source"),
                   "change_type": field("change_type", "reason", "source")}

    if not isinstance(bound, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", bound):
        return
    root = Path(payload.get("cwd") or os.getcwd()).resolve()
    paths = _observation_target(root, bound, filename)
    if paths is None:
        return
    target, destination = paths
    target.parent.mkdir(parents=True, exist_ok=True)
    # Recheck both roots after directory creation before opening the log.
    if _observation_target(root, bound, filename) != paths:
        return
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "platform": platform,
              "event": event, "session_id": session, **details,
              "handler_elapsed_ms": round((perf_counter() - started) * 1000, 3)}
    with destination.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def _supports_compaction_instructions(platform, event):
    # Codex delivers recovery context through SessionStart(source="compact").
    # Claude consumes plain stdout from PreCompact as summary instructions.
    return platform == "claude" and event == "pre_compact"


def _compaction_instructions(payload):
    # Direct script invocation starts with adapters/ on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from runtime_hooks.core.memory_delivery import build_memory_delivery

    root = Path(payload.get("cwd") or os.getcwd()).resolve()
    delivery = build_memory_delivery(root)
    text = delivery.get("payload") if delivery.get("inject") is True else None
    return text if isinstance(text, str) else ""


def main(argv=None):
    started = perf_counter()
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--platform", required=True, choices=("claude", "codex", "copilot", "vscode"))
        parser.add_argument("--event", required=True,
                            choices=(*_SUBAGENT_EVENTS, *_COMPACT_EVENTS, *_TASK_EVENTS,
                                     *_WORKTREE_EVENTS, *_CONFIG_EVENTS))
        parser.add_argument("--enable-memory-delivery", action="store_true")
        args = parser.parse_args(argv)
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("expected object")
    except (Exception, SystemExit):
        _emit("")
        return 0

    context = ""
    if _supports_compaction_instructions(args.platform, args.event) and (
        args.enable_memory_delivery or os.environ.get("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY") == "1"
    ):
        try:
            context = _compaction_instructions(payload)
        except (Exception, SystemExit):
            pass
    context_emitted = _emit(context)
    try:
        _record(payload, args.platform, args.event, started, context_emitted)
    except (Exception, SystemExit):
        pass
    return 0


if __name__ == "__main__":
    main()
