#!/usr/bin/env python3
"""Claude Code UserPromptSubmit hook: put the Model Select route in front of the agent.

Entry-file instructions alone did not make a Claude Code session delegate: in
an isolated consumer run (2026-12-02, D11) an Opus session fixed a T2 bug
itself twice, with the routing rule in CLAUDE.md. With this hook's per-prompt
context the same session sent the work to a ``sonnet`` subagent.

The hook classifies the prompt with the framework router and emits the route as
``additionalContext``. It never blocks a prompt: any failure exits 0 with no
output, and the request continues without a hint.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

FRAMEWORK_ROOT = Path(__file__).resolve().parents[3]


def route_hint(prompt: str, platform: str = "claude", *, native_assigned: bool = False) -> str | None:
    """Return the context line for one prompt, or None when nothing applies."""
    if str(FRAMEWORK_ROOT) not in sys.path:
        sys.path.insert(0, str(FRAMEWORK_ROOT))
    from governance_tools.model_select_dispatch import classify_task_tier, select_route

    if not isinstance(prompt, str) or not prompt.strip():
        return None
    tier, reason = classify_task_tier(prompt)
    if reason.startswith("conservative fallback"):
        # Unrecognized text ("ok", "continue", a follow-up) gives no task signal;
        # a T2 instruction there would be noise. The entry rule still applies.
        return None
    route = select_route(platform, tier)
    profile = route.get("effective_profile")
    if route.get("decision") == "HOLD" or not profile:
        return (f"[Model Select] This request routes to {tier} ({reason}), but no authorized "
                f"profile is available: HOLD ({route.get('hold_reason')}). Do not substitute a model.")
    if tier == "T0":
        return (f"[Model Select] This request routes to T0 ({reason}). Run the deterministic "
                "command yourself; do not use a model or a subagent for it.")
    if native_assigned:
        return None
    effort = route.get("effective_effort")
    target = f"`{profile}`" + (f" at effort `{effort}`" if effort else "")
    prefix = f"[Model Select] This request routes to {tier} -> {target} ({reason}). "
    if platform == "antigravity":
        # agy subagent aliases cannot select these profiles or execute commands.
        return (prefix + "Main-session profile only. Keep commands, tests and reproductions in "
                "the authorized main session. Do not spawn a subagent or change models from this hint.")
    if platform == "copilot":
        args = f", and `reasoning_effort` `{effort}`" if effort else ""
        return (prefix + "Reference only for separately authorized manual routing "
                f"with the `task` tool and model `{profile}`{args}. Do not dispatch from this hint. "
                "Keep Auto, Fusion and fixed assignments intact. Hold manual dispatch if "
                "account eligibility, model availability or budget is unknown.")
    return (prefix +
            f"Standing project rule from the owner: unless your session model is `{profile}`, "
            f"hand the work to a subagent with the Agent tool and model `{profile}`, also when "
            "your session model is stronger. Give it the full task, scope and checks, verify "
            "its result, and report the tier with the requested and effective model. "
            "If the owner's own message assigns this work to another executor (for example Codex), follow that assignment instead.")


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 - a routing hint must never block the prompt
        return 0
    try:
        text = route_hint(payload.get("prompt") if isinstance(payload, dict) else None)
    except Exception:  # Preserve the existing empty response on route failure.
        text = None
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    if project_dir and isinstance(payload, dict) and payload.get("hook_event_name") == "UserPromptSubmit":
        try:
            project_root = Path(project_dir)
            if project_root.is_absolute() and project_root.is_dir():
                from runtime_hooks.adapters.codex.user_prompt_submit import record_claude_prompt

                record_claude_prompt(project_root, payload, text)
        except (Exception, SystemExit):
            pass  # Report-only evidence has no effect on the routing hint.
    if text:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": text}}, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
