"""Record a best-effort Antigravity stop observation without blocking exit."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def _handover_state(error: object, reason: object, fully_idle: bool | None) -> str:
    if not error and reason in (None, "", "NO_TOOL_CALL") and fully_idle is not False:
        return "ready"
    if reason in ("USER_CANCELED", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS",
                  "MAX_TOKEN_BUDGET_EXCEEDED", "TERMINAL_CUSTOM_HOOK"):
        return "interrupted"
    if error or reason == "ERROR":
        return "error"
    return "incomplete"


def main() -> int:
    started = time.perf_counter()
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected a Stop payload object")

        if __package__ in (None, ""):
            sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        from runtime_hooks.adapters.shared_error_hook import observation_target

        target = observation_target(payload.get("cwd"), payload.get("conversationId"),
                                    "antigravity-stop.json")
        reason = payload.get("terminationReason")
        fully_idle = payload.get("fullyIdle")
        fully_idle = fully_idle if isinstance(fully_idle, bool) else None
        execution_num = payload.get("executionNum")
        observation = {key: payload.get(key) for key in
                       ("conversationId", "cwd", "continuationActive", "error")}
        observation.update({
            "terminationReason": reason,
            "fullyIdle": fully_idle,
            "executionNum": execution_num if type(execution_num) is int else None,
            "handover_state": _handover_state(observation["error"], reason, fully_idle),
            "formal_closeout": False,
            "handler_elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        })
        target.write_text(json.dumps(observation, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001 - observation failures cannot prevent stopping
        pass
    try:
        sys.stdout.buffer.write(b'{"decision": "stop"}\n')
    except Exception:  # noqa: BLE001 - broken stdout must not change the exit status
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
