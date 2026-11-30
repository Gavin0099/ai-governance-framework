# Model Routing

Use this guide at the [Orchestrator dispatch step](roles/orchestrator.md#dispatch).
Record decisions and evidence links in the existing [task packet](templates/task_packet.md#routing).
Keep the work item's governance level under [AGENT.md](../governance/AGENT.md).
Assign a capability tier to each stage based on the demands of that stage.
For example, checking a commit SHA is T0 even during an L2 work item.

## Task Routing Table

| Tier | Work and verification |
| --- | --- |
| T0 | Run a deterministic tool for SHA and diff retrieval, CI queries, test execution, and arithmetic over measured data. Preserve the exact target, command, and result. Route interpretation that requires judgment separately. |
| T1 | Use a model for bounded summaries, formatting, or copy with clear inputs. Check source fidelity and preserve uncertainty. |
| T2 | Use a model for localized implementation, focused tests, or ordinary independent review with a profile supported for that role. Use the same applicable acceptance checks and independently verify the evidence. |
| T3 | Use a strong approved profile for ambiguous root causes, cross-module design, and judgment about security, data integrity, or governance authority. Apply the required tests, independent review, and Owner gates. |

## Model Capability Registry

| Platform and provider | Model and effort | Fit and evidence |
| --- | --- | --- |
| Codex Desktop native subagent, OpenAI | `gpt-6.2-sol` / `max` | Advertised by the native dispatch tool. Use within the current task's explicit model and role authorization. This availability provides no general engineering qualification. |
| Codex CLI 0.163.0, OpenAI | `gpt-6.1-sol` / `medium` or `max` | Historical D2 fixture evidence. Both efforts passed the two bounded Python fixtures. Applicability to routine work or Desktop subagents is unverified. |
| Claude Code, Anthropic | Native model alias `haiku` | T1 candidate for a source-checked read-only audit. The archived Haiku 4.5 run passed 5/5. On the bounded T2 fixture it passed 6/6, cost $0.1543 and took 95.49 s. |
| Claude Code, Anthropic | Native model alias `sonnet` | T2 candidate for localized implementation with tests. The archived Sonnet 5 run passed the same 6/6, cost $0.2104 and took 29.37 s. Use the task's time and cost constraints when both choices are authorized. |
| Copilot CLI 1.0.117, native auto routing | `--model auto`, supported `--auto-tier balance` or `intelligence` | Both settings routed the T1 audit to `mai-code-2-flash` (5/5) and the T2 fixture to `gpt-6-luna` (6/6). Use native auto on an authorized flexible route. A task that requires an exact profile still needs that profile. |

Use evidence appropriate to the stage and role when selecting a profile. Check
platform support, access, tools, and applicable data and usage limits. Prefer
the lowest-cost profile that meets those requirements when comparable cost
evidence exists. The existing authorized configuration remains available for
work it is allowed to perform. Keep new or materially changed profiles as
candidates until task- and platform-specific evidence and authorization support
adoption. Recheck on changes to support, availability, or the underlying model.
Record unobserved cost or quota usage as unknown. [D1 design](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7234469571), [D1 inventory](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7236598572), [D2 fixture record](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7237373571), [cross-platform pilot record](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7253473126)

## Codex Desktop dispatch

To apply an explicitly selected profile on a session that exposes `spawn_agent`
and permits overrides, use `fork_turns: "none"` and pass the profile in the
tool's `model` and `reasoning_effort` arguments. For an authorized inherited
or default route, omit both arguments. Give the agent its role, approved
worktree, fixed target, scope, required checks, and return format.

For a task authorizing `gpt-6.2-sol` at `max`, a reviewer call uses these arguments.

```json
{
  "task_name": "review",
  "fork_turns": "none",
  "model": "gpt-6.2-sol",
  "reasoning_effort": "max",
  "message": "<reviewer role and scoped handoff with exact review target>"
}
```

Capture the dispatch acknowledgement separately from evidence of the effective
model and effort. Record effective settings as unknown when unobservable.
When the task requires a specific profile and the session cannot apply it,
use a fallback only if that profile also meets the task's explicit requirements.

For review, pass the [reviewer role](roles/reviewer.md), the exact commit or
frozen patch and base, and the in-scope verification evidence. Use
`fork_turns: "none"` for independent review, including on the default route.
Require read-only work and an inline verdict, and verify the returned target
before using it. A fresh subagent has separate conversation context and shares
the workspace. Use the existing approved reviewer path or hold if the required
read-only boundary cannot be met in the current environment.

## Replacement and hold

If the selected profile is unavailable, use an authorized fallback meeting the
same role and capability requirements. If concrete evidence shows a capability
mismatch, such as a review conclusion contradicted by pinned sources or a
proposed root cause disproved by a reproducible check, stop that attempt and
consider a stronger authorized profile. Diagnose environment, permission, and
ordinary test failures on their own evidence. Carry the same scope and acceptance
checks into the replacement.

Keep replacement attempts within the task's existing authorization and limits.
Carry prior attempts into a restated handoff, and reassess the route and its
evidence if capability failures recur. Record the failure or mismatch,
replacement profile and result, or blocker in the existing packet. Hold when an
explicit profile requirement or an applicable hard limit cannot be satisfied
through an authorized route. On the existing authorized default route, record
unobserved model settings or quota as unknown. Reassess risk and use the existing
Owner process if the scope or required authority expands.
