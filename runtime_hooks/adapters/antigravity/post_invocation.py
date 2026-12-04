"""Record a fail-open Antigravity invocation observation and optional guard."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
import sys
import time
from pathlib import Path


def main() -> int:
    started = time.perf_counter()
    output = {}
    try:
        parser = argparse.ArgumentParser(add_help=False, exit_on_error=False)
        parser.add_argument("--max-invocations", type=int, default=None)
        args = parser.parse_args()
        limit = args.max_invocations
        if limit is None and os.environ.get("AI_GOVERNANCE_MAX_INVOCATIONS"):
            limit = int(os.environ["AI_GOVERNANCE_MAX_INVOCATIONS"])

        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected an object")
        sid = payload.get("conversationId")
        cwd = payload.get("cwd")
        invocation_num = payload.get("invocationNum")
        initial_num_steps = payload.get("initialNumSteps")
        if (not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid)
                or not isinstance(cwd, str) or not cwd or not Path(cwd).is_dir()
                or type(invocation_num) is not int or type(initial_num_steps) is not int):
            raise ValueError("Invalid invocation payload")

        triggered = limit is not None and limit > 0 and invocation_num >= limit
        root = Path(cwd).resolve()
        obs_root = (root / "artifacts" / "runtime" / "hook-observations").resolve()
        sessions = (root / "artifacts" / "runtime" / "sessions").resolve()
        target = root / "artifacts" / "runtime" / "hook-observations" / sid / "invocation-events.jsonl"
        if (not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions)
                or not target.resolve().is_relative_to(obs_root)
                or target.resolve().is_relative_to(sessions)):
            raise ValueError("Observation path escapes project root")
        target.parent.mkdir(parents=True, exist_ok=True)
        obs_root = (root / "artifacts" / "runtime" / "hook-observations").resolve()
        if (not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions)
                or not target.resolve().is_relative_to(obs_root)
                or target.resolve().is_relative_to(sessions)):
            raise ValueError("Observation path escapes isolation boundary")
        observation = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "platform": "antigravity",
            "event": "post_invocation",
            "conversation_id": sid,
            "invocation_num": invocation_num,
            "initial_num_steps": initial_num_steps,
            "model_name": payload.get("modelName"),
            "max_invocations_triggered": triggered,
            "handler_elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(observation, ensure_ascii=False) + "\n")
        output = {"injectSteps": [], "terminationBehavior": ""}
        if triggered:
            output = {"injectSteps": [{"errorMessage": {"userMessage": (
                f"Governance PostInvocation guard: invocationNum {invocation_num} "
                f"reached max-invocations limit ({limit}).")}}], "terminationBehavior": "terminate"}
    except Exception:  # noqa: BLE001 - optional hook must never block the host
        pass
    except SystemExit:  # argparse errors must also fail open
        pass
    try:
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - broken stdout must not change the exit status
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
