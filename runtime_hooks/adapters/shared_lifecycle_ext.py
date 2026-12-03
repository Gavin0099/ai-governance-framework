"""Opt-in memory delivery and best-effort subagent lifecycle observation."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter


def _emit(result):
    try:
        sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:
        pass


def _record(payload, platform, event, started):
    def field(snake, camel):
        return payload.get(snake) or payload.get(camel)

    session = field("session_id", "sessionId")
    agent = field("agent_id", "agentId")
    parent = field("parent_agent_id", "parentAgentId")
    bound = parent or session or agent
    if not isinstance(bound, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", bound):
        return
    root = Path(payload.get("cwd") or os.getcwd()).resolve()
    obs_root = (root / "artifacts" / "runtime" / "hook-observations").resolve()
    sessions = (root / "artifacts" / "runtime" / "sessions").resolve()
    if not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions):
        return
    target = obs_root / bound / "subagent-events.jsonl"
    if not target.resolve().is_relative_to(obs_root) or target.resolve().is_relative_to(sessions):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if (obs_root.resolve().is_relative_to(sessions)
            or not target.resolve().is_relative_to(obs_root)
            or target.resolve().is_relative_to(sessions)):
        return
    agent_name = field("agent_name", "agentName") or field("agent_display_name", "agentDisplayName")
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "platform": platform,
              "event": event, "session_id": session, "agent_id": agent,
              "parent_agent_id": parent, "agent_type": field("agent_type", "agentType") or agent_name,
              "agent_name": agent_name,
              "model": payload.get("model"),
              "handler_elapsed_ms": round((perf_counter() - started) * 1000, 3)}
    with target.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def _delivery(payload, platform):
    if platform == "vscode":
        return {}
    # Direct script invocation starts with adapters/ on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from runtime_hooks.core.memory_delivery import build_memory_delivery

    root = Path(payload.get("cwd") or os.getcwd()).resolve()
    delivery = build_memory_delivery(root)
    text = delivery.get("payload") if delivery.get("inject") is True else None
    if not isinstance(text, str) or not text:
        return {}
    if platform in ("claude", "codex"):
        return {"hookSpecificOutput": {"hookEventName": "PreCompact", "additionalContext": text}}
    return {"additionalContext": text}


def main(argv=None):
    started = perf_counter()
    result = {}
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--platform", required=True, choices=("claude", "codex", "copilot", "vscode"))
        parser.add_argument("--event", required=True, choices=("subagent_start", "subagent_stop", "pre_compact"))
        parser.add_argument("--enable-memory-delivery", action="store_true")
        args = parser.parse_args(argv)
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("expected object")
        if args.event == "pre_compact":
            if args.enable_memory_delivery or os.environ.get("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY") == "1":
                result = _delivery(payload, args.platform)
        else:
            _record(payload, args.platform, args.event, started)
    except (Exception, SystemExit):
        pass
    _emit(result)
    return 0


if __name__ == "__main__":
    main()
