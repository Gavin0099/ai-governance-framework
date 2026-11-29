# Native context recovery in Claude Code, Codex, and Copilot CLI

The Windows probes started from framework commit `2c46f947abba0aff85d01ff9780c4ae9e58f16f9`.
They compared the original and updated instructions in disposable Git repositories
using isolated profiles and loopback protocol stubs. Each successful turn made
one request to the stub. No paid provider or real model handled the probes.
The cross-worktree observations come from the first recovery-trigger candidate.
The final same-worktree checks include the ordering requirement for the full
Governance Contract.

| Client | Same-worktree resume after a PLAN change | Cross-worktree resume | Existing evidence |
| --- | --- | --- | --- |
| Claude Code 2.1.220 | The original requests included `CLAUDE.md` and lacked an explicit startup or resume recovery pointer. The updated carrier included the recovery steps at startup and exact-ID resume. | An exact-ID resume from a separate Git root returned “No conversation found” and made zero model requests. | [#335 native revalidation](https://github.com/Gavin0099/ai-governance-framework/pull/335) exercised tampered checkpoint refusal on two native resumes. |
| Codex CLI 0.163.0 | Both versions loaded `AGENTS.md`. The updated requests included the native-resume trigger and the current PLAN scope check. | The cross-worktree request contained instructions from both repositories and the original transcript. | [N7 B2](../../memory/evidence/n7-native-acceptance-20261119.md#b2--codex-prepared-stop-and-replay) records a successful exact-ID prepared resume on a prior pinned fixture. |
| Copilot CLI 1.0.117 | The original requests included `AGENTS.md` and `.github/copilot-instructions.md`. The updated requests included the native-resume trigger from `AGENTS.md`. | One resume resolved to the saved root. In the case that ran in the other root, SessionStart and the current instructions reflected that root, and the request still included the saved transcript. | [#376 cross-provider handoff](https://github.com/Gavin0099/ai-governance-framework/issues/376#issuecomment-7253572462) verified delivery of a bound state index without granting task authority. |

Every successful resume included the original task boundary and next-step
markers. The changed PLAN markers were absent from the first resumed model
request. The probes issued no file-read tool calls. The instruction update
requires checking current sources and measuring pressure for a full Governance
Contract or task action. Correct selection of the current next step by a real
model remains unverified. Native transcript isolation failed in the tested
Codex and Copilot cross-worktree cases. Verify the current Git worktree, PLAN
and task boundary before acting.
If the scope remains uncertain, start a clean session in the confirmed worktree
with the current authorized brief.

## Reproduce the same-worktree check

Seed an initial scope and next-step marker in the first user turn. Replace the
fixture `PLAN.md` between turns with different markers. Resume by the exact
session ID in the same worktree and compare the outgoing provider requests for
the instruction, original transcript, and changed PLAN markers.

- Claude Code used `claude --print --output-format json --model haiku --tools "" --no-chrome --setting-sources project`, adding `--resume <id>` for the second turn. `ANTHROPIC_BASE_URL` pointed to a local Messages stub.
- Codex used `codex --no-daemon -C <root> --sandbox read-only exec --json`, adding `resume <id>` for the second turn. The selected custom Responses provider pointed to loopback.
- Copilot used `copilot --no-auto-update --available-tools "" --output-format json -p <prompt>` with `COPILOT_OFFLINE=true` and a local Chat Completions provider. The initial run used `--trust-folder` and the same-worktree resume used `--resume <id>`. A temporary observation hook recorded the native SessionStart source and cwd.

Separately, 267 adapter and memory-delivery tests passed across the three
clients. Existing stale and wrong-root fixture cases check that the shared
adapter refuses to supply those sources. [Freshness fixture](../../tests/test_memory_delivery.py#L421)
and [wrong-root fixture](../../tests/test_memory_delivery.py#L529)
cover this framework boundary. [Recovery procedure](../../governance/SYSTEM_PROMPT.md#221-context-reset--compaction-recovery)
describes the agent decision required after transport.
