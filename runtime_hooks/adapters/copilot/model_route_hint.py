#!/usr/bin/env python3
"""Copilot CLI ``userPromptTransformed`` hook: put the Model Select route in front of the agent.

``userPromptSubmitted`` output is ignored by Copilot CLI, so it cannot carry a
routing hint. ``userPromptTransformed`` may return ``modifiedTransformedPrompt``,
which replaces the model-facing prompt. This hook reuses the Claude Code route
hint (same classifier, same ``select_route``) and appends it to that prompt.

Injecting a hint is not enforced dispatch. It never blocks a prompt: any
failure exits 0 with no output, and the prompt is left unchanged.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

FRAMEWORK_ROOT = Path(__file__).resolve().parents[3]
CLAUDE_ADAPTER = FRAMEWORK_ROOT / "runtime_hooks" / "adapters" / "claude_code"


def _route_hint(prompt: str) -> str | None:
    if str(CLAUDE_ADAPTER) not in sys.path:
        sys.path.insert(0, str(CLAUDE_ADAPTER))
    from model_route_hint import route_hint

    hint = route_hint(prompt, platform="copilot")
    if not hint:
        return hint
    hint = hint.replace("with the Agent tool", "with the `task` tool")
    route = re.search(r"routes to T\d+ -> `([^`]+)` at effort `([^`]+)`", hint)
    if route:
        profile, effort = route.groups()
        clause = f"with the `task` tool and model `{profile}`"
        hint = hint.replace(clause, f"{clause}, and `reasoning_effort` `{effort}`")
    return hint


def transform(payload: dict) -> dict:
    """Return the hook output for one payload; ``{}`` leaves the prompt unchanged."""
    # Subagent turns already carry the parent's routed model; re-injecting the
    # delegation hint inside a subagent causes recursive `task` spawning.
    if any(payload.get(k) for k in ("agentId", "parentAgentId", "agent_id", "parent_agent_id")):
        return {}
    prompt = payload.get("prompt")
    transformed = payload.get("transformedPrompt", payload.get("transformed_prompt"))
    if not isinstance(prompt, str) or not isinstance(transformed, str):
        return {}
    hint = _route_hint(prompt)
    if not hint:
        return {}
    return {"modifiedTransformedPrompt": f"{transformed}\n\n{hint}"}


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        output = transform(payload) if isinstance(payload, dict) else {}
        if output:
            sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
    except Exception:  # noqa: BLE001 - a routing hint must never block the prompt
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
