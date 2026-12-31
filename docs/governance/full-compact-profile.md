# Full and Compact governance profiles

The context profile selects how an AGF-enabled Git worktree receives optional,
verified working state. It is separate from provider capability profiles and
hook installation. Run the CLI from a checkout of AGF that supports profile
schema version 1. Supply the exact consumer Git worktree root as `--repo`.

```console
python -m governance_tools.governance_profile status --repo <path>
python -m governance_tools.governance_profile set --repo <path> --profile compact --max-projection-chars 600
python -m governance_tools.governance_profile verify --repo <path>
python -m governance_tools.governance_profile set --repo <path> --profile full
python -m governance_tools.governance_profile rollback --repo <path>
```

## Profile contract

| Profile | Working-state delivery |
| --- | --- |
| Full | The default when configuration is absent. It retains existing startup behavior, including separately enabled Memory Delivery. |
| Compact | Opts in to the existing verified Memory Delivery projection on SessionStart for Codex, Claude, Copilot, VS Code Copilot, Gemini and Antigravity where the corresponding delivery-capable entry is installed and invoked. The default budget is 600 characters. A repo may lower it to a positive integer. |

The budget applies only to the verified working-state projection. The
existing reader verifies source provenance, session and worktree binding,
freshness and evidence digests before rendering. The source digest travels
with the projection. If source verification fails or required fields exceed
the budget, the reader delivers no working state and uses its existing
original read flow. Entry points retain their provider-specific trust checks,
identity checks and existing eligibility for startup or recovery events.
Unsupported providers keep their existing entry points.

Task-aware consumers can pass approved, exact repository-relative paths to
the existing Memory Delivery reader. It delivers context only when those
paths match a live artifact referenced by the verified source. Dispatch,
base and symbol validation, and scope amendments are owned by the existing
Task Packet and work-order flow. A stale or missing match supplies no compact
context. Any expansion goes through the existing authority checks.

## Storage and rollback

Each worktree reads its own `.governance/profile.json`. The CLI writes a
versioned record with an active profile, one previous explicit profile, and
a SHA-256 checksum of the canonical record for detecting inconsistent edits.
The checksum does not authenticate the author. A valid selection carries no
authority to modify hook configuration, validator scope, Mission Grants,
memory verification or independent review.

Writes are serialized between CLI invocations and published by atomic file
replacement. Repeating the same selection preserves rollback history.
Rollback consumes one saved selection, or restores the implicit Full default
by removing the selector. A malformed, unsupported or redirected selector
causes status, verify and mutation commands to fail. The runtime withholds
the optional verified projection when the selector is invalid. Gemini also
skips legacy summary readback in this case. A symlink or junction at
`.governance` is intentionally rejected fail-closed even if the target
directory has no selector. Restore known valid configuration before retrying
a mutation. Older AGF pins do not
interpret this file and continue their legacy behavior.

`security_core_intact=true` in CLI output means the selector passed the
closed profile schema and contains no security-policy override. The separate
hook installation validator and provider-specific runtime evidence establish
the effective installation and loaded hooks. Selecting a profile neither
installs nor trusts any hook.

## Reused entry points

- `runtime_hooks/core/memory_delivery.py` and `_bound_session_start.py`
  own bounded projection, root-bound session identity and existing opt-ins.
- `orchestrator_packet`, `work_order`, and runtime Context Selection own
  dispatch constraints and governance document selection.
- `manage_agent_closeout` and existing closeout readers own canonical memory
  evidence. `framework_versioning`, F-7 and the hook installer own pin and
  installation checks.
- `runtime_profile_validator`, `governance_tools/profiles/` and
  `instruction_context_budget` cover provider enforcement profiles and
  instruction accounting.
