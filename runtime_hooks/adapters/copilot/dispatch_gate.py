#!/usr/bin/env python3
"""Copilot dispatch gate: native subagent dispatch requires Model Select routing.

Copilot CLI's native ``task`` tool takes no model argument; a subagent it starts
inherits the session model or an agent-definition default (observed:
``taskModelSource: unset``). A routed profile therefore cannot be applied to it,
so this ``preToolUse`` hook denies the call before the subagent starts and names
the controlled dispatcher, which runs the stage on its routed model and records
the evidence.

The hook config limits it to the ``task`` tool (``matcher``), so other tool
calls pay nothing. Repository hooks run only in a trusted folder; where they do
not load, nothing is enforced and nothing here claims otherwise. Standard
library only: the gate must not depend on the framework import path.
"""

from __future__ import annotations

import json
import sys

GATED_TOOLS = frozenset({"task"})
DENY_REASON = (
    "Model Select: native subagent dispatch is blocked because Copilot's task tool "
    "cannot take a routed model. Do the stage yourself, or run it through the "
    "controlled dispatcher, which applies the routed model and records tier, model "
    "and usage: python -m governance_tools.model_select_dispatch --platform copilot "
    "--task \"<stage>\" (with the ai-governance-framework checkout on PYTHONPATH)."
)


def decide(raw: str) -> dict | None:
    """Return the deny decision, or None to leave the call to Copilot."""
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        # The tool cannot be identified; a gated call must not slip through.
        return {"permissionDecision": "deny", "permissionDecisionReason": DENY_REASON}
    tool = payload.get("toolName", payload.get("tool_name"))
    if not isinstance(tool, str) or tool.strip().casefold() in GATED_TOOLS:
        return {"permissionDecision": "deny", "permissionDecisionReason": DENY_REASON}
    return None


def main() -> int:
    decision = decide(sys.stdin.read())
    if decision is not None:
        sys.stdout.write(json.dumps(decision) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
