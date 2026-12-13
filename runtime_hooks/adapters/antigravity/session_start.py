"""Antigravity SessionStart identity adapter with opt-in memory delivery; never runs closeout."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from runtime_hooks.core._bound_session_start import establish_bound_session, git_toplevel, has_memory_delivery_opt_in


def run(payload: dict, project_root: Path) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Expected a SessionStart payload")
    if (any(payload[key] != "SessionStart" for key in ("hookEventName", "hook_event_name") if key in payload)
            or any(key in payload for key in ("executionNum", "terminationReason", "fullyIdle",
                                              "invocationNum", "toolCall", "stepIdx"))):
        raise ValueError("Only SessionStart may bind an Antigravity conversation")
    cwd = payload.get("cwd")
    if "workspacePaths" in payload:
        workspaces = payload["workspacePaths"]
        expected = project_root.resolve()
        if not isinstance(workspaces, list) or not workspaces or any(
            not isinstance(path, str) or git_toplevel(path) != expected for path in workspaces
        ):
            raise ValueError("Payload workspacePaths do not match the installed Git worktree")
        if "cwd" not in payload:
            cwd = workspaces[0]
    sid = payload.get("session_id", payload.get("conversation_id", payload.get("conversationId")))
    return establish_bound_session(
        sid, project_root, cwd,
        provider="antigravity", lock_name=".antigravity-start.lock",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--enable-memory-delivery", action="store_true",
                        help="Deliver verified memory context (also enabled by AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY=1)")
    parser.add_argument("--memory-delivery-max-chars", type=int, default=600)
    args = parser.parse_args()
    try:
        result = run(json.load(sys.stdin), args.project_root)
    except (ValueError, OSError, subprocess.SubprocessError, TypeError, AttributeError) as exc:
        print(json.dumps({"systemMessage": f"Governance SessionStart failed: {exc}"}))
        return 1
    output = "{}"
    if (args.enable_memory_delivery or os.environ.get("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY") == "1"
            or has_memory_delivery_opt_in(Path(result["project_root"]), "antigravity")):
        # Optional imports and delivery failures stay after mandatory identity binding.
        try:
            from runtime_hooks.core.memory_delivery import build_memory_delivery, format_platform_envelope

            delivery = build_memory_delivery(Path(result["project_root"]),
                                             session_id=None,
                                             max_chars=args.memory_delivery_max_chars)
            envelope = format_platform_envelope(delivery, "antigravity")
            inject = delivery["inject"] is True and bool(envelope)
            source = delivery.get("source") or next(
                (line[len("source: "):] for line in delivery.get("payload", "").splitlines()
                 if line.startswith("source: ")), None,
            )
            result["memory_delivery"] = {
                "inject": inject,
                "reason": "empty_envelope" if delivery["inject"] is True and not envelope else delivery["reason"],
                "source": source,
                "self_cost": delivery.get("self_cost", delivery.get("telemetry", {})),
            }
            if inject:
                output = json.dumps(envelope)
        except Exception as exc:
            # Memory delivery is optional; identity failures never reach this block.
            result["memory_delivery"] = {
                "inject": False, "reason": f"unexpected_error:{type(exc).__name__}",
                "source": None, "self_cost": {},
            }
    print(json.dumps(result), file=sys.stderr)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
