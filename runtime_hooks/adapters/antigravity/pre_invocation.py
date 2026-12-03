"""Provide a fail-open model-routing hint for Antigravity's first invocation."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected an object")
        # A supplied invocation number lets us avoid repeating the hint on
        # subsequent model steps. Some host versions omit the counter.
        number = payload.get("invocationNum", payload.get("invocationNumber"))
        output = {}
        if number is None or (type(number) is int and number == 0):
            sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
            from runtime_hooks.adapters.claude_code.model_route_hint import route_hint

            hint = route_hint(payload.get("lastUserInput"), platform="antigravity")
            if hint:
                output = {"injectSteps": [{"systemMessage": {"systemMessage": hint}}]}
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - optional hook must never block the host
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
