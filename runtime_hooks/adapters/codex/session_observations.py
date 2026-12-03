"""Record Codex model-attempt telemetry and advisory root-session endings."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from runtime_hooks.adapters.shared_lifecycle_ext import _observation_target

EVENTS = {"SessionEnd": "session_end", "PostModelRequest": "post_model_request"}
_LABEL = re.compile(r"[A-Za-z0-9_.:/-]{1,160}")
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                 "output_tokens", "reasoning_output_tokens", "total_tokens")


def _label(value):
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else None


def _natural(value):
    return value if type(value) is int and 0 <= value <= (2**63 - 1) else None


def _model_attempt(payload):
    model = _label(payload.get("model"))
    turn = _label(payload.get("turn_id"))
    status = payload.get("status")
    if model is None or turn is None or status not in ("completed", "failed", "cancelled"):
        raise ValueError("invalid Codex model attempt")
    usage = payload.get("token_usage")
    tokens = {field: count for field in _TOKEN_FIELDS
              if isinstance(usage, dict) and (count := _natural(usage.get(field))) is not None}
    attempt = _natural(payload.get("attempt_number"))
    return {"turn_id": turn, "thread_id": _label(payload.get("thread_id")), "model": model,
            "request_id": _label(payload.get("request_id")), "attempt_number": attempt or None,
            "status": status, "error_present": bool(payload.get("error")),
            "token_usage": tokens or None}


def record(payload, root, event):
    if not isinstance(payload, dict) or payload.get("hook_event_name") != event:
        raise ValueError("unexpected Codex event")
    sid = payload.get("session_id")
    cwd = payload.get("cwd")
    root = root.resolve(strict=True)
    if not isinstance(sid, str) or not _SESSION.fullmatch(sid):
        raise ValueError("invalid session ID")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise ValueError("missing absolute working directory")
    directory = Path(cwd).resolve(strict=True)
    if not directory.is_dir() or not directory.is_relative_to(root):
        raise ValueError("working directory outside configured project")
    if event == "SessionEnd":
        if payload.get("reason") != "other":
            raise ValueError("unsupported SessionEnd reason")
        details = {"reason": "other", "formal_closeout": False}
        filename = "session-lifecycle-events.jsonl"
    else:
        details = _model_attempt(payload)
        filename = "model-request-events.jsonl"
    expected = root / "artifacts" / "runtime" / "hook-observations" / sid / filename
    paths = _observation_target(root, sid, filename)
    if paths != (expected, expected):
        raise ValueError("observation path redirects outside its binding")
    expected.parent.mkdir(parents=True, exist_ok=True)
    if _observation_target(root, sid, filename) != paths:
        raise ValueError("observation path changed")
    observation = {"timestamp": datetime.now(timezone.utc).isoformat(), "platform": "codex",
                   "session_id": sid, "event": EVENTS[event], **details}
    with expected.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(observation, ensure_ascii=False, separators=(",", ":")) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True, choices=tuple(EVENTS))
    parser.add_argument("--project-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        record(json.load(sys.stdin), args.project_root, args.event)
    except (OSError, ValueError, RuntimeError):
        print("Codex hook observation could not be recorded.", file=sys.stderr)
        return 1
    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
