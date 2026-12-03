"""Record fail-open error and interrupt observations for native hook adapters."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import time


def _resolve_observation_target(root: Path, observation_dir: Path, target: Path) -> tuple[Path, Path]:
    obs_root = observation_dir.resolve()
    sessions = (observation_dir.parent / "sessions").resolve()
    parent = target.parent.resolve()
    resolved_target = target.resolve()
    if (obs_root == root or not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions)
            or any(not path.is_relative_to(obs_root) or path.is_relative_to(sessions)
                   for path in (parent, resolved_target))):
        raise ValueError("Observation path escapes isolation boundary")
    return parent, resolved_target


def observation_target(project_root: object, sid: object, filename: str) -> Path:
    """Prepare an observation file path isolated from the R2 session registry."""
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
        raise ValueError("Invalid observation session ID")
    if not isinstance(project_root, str) or not project_root or not Path(project_root).is_dir():
        raise ValueError("Invalid observation project root")

    root = Path(project_root).resolve()
    observation_dir = root / "artifacts" / "runtime" / "hook-observations"
    target = observation_dir / sid / filename
    parent, _ = _resolve_observation_target(root, observation_dir, target)
    parent.mkdir(parents=True, exist_ok=True)
    _, resolved_target = _resolve_observation_target(root, observation_dir, target)
    return resolved_target


def main() -> int:
    started = time.perf_counter()
    try:
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        parser.add_argument("--platform", choices=("codex", "claude", "copilot", "vscode", "antigravity"),
                            required=True)
        parser.add_argument("--event", choices=("stop_failure", "error_occurred", "interrupt"), required=True)
        args = parser.parse_args()

        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected an error hook payload object")
        sid = (payload.get("session_id") or payload.get("sessionId")
               or payload.get("conversation_id") or payload.get("conversationId"))
        project_root = payload.get("project_root") or payload.get("cwd")
        target = observation_target(project_root, sid, "error-events.jsonl")

        native_error = payload.get("error")
        error = native_error or payload.get("message") or payload.get("details") or ""
        error_type = (payload.get("error_type") or payload.get("errorType")
                      or payload.get("reason") or payload.get("terminationReason") or None)
        # Claude puts the StopFailure category in "error", which other hooks use for a message.
        if (args.platform == "claude" and args.event == "stop_failure"
                and payload.get("hook_event_name") == "StopFailure"
                and isinstance(native_error, str)
                and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", native_error)):
            error_type = native_error
        preview = error if isinstance(error, str) else json.dumps(error, ensure_ascii=False)
        observation = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "platform": args.platform,
            "event": args.event,
            "session_id": sid,
            "error_type": error_type,
            "error_preview": preview[:240],
            "incomplete_session": True,
            "formal_closeout": False,
            "handler_elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(observation, ensure_ascii=False) + "\n")
    except (Exception, SystemExit):  # Optional observation and CLI errors must fail open.
        pass
    try:
        sys.stdout.buffer.write(b"{}\n")
    except Exception:  # noqa: BLE001 - broken stdout must not change the exit status
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
