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

## Candidate Profile Registry

Each row is a candidate profile, not an authorization. Tiers weigh coding,
reasoning, tool use, cost and platform availability rather than price or
model name alone. The authorized defaults in `PROFILE_REGISTRY`
(`governance_tools/model_select_router.py`) apply until a candidate passes a
live qualification task on its platform, with the actual model and effort
verified from native telemetry. A passing profile is marked `qualified`, which
is still not an authorized default: adoption uses the existing Owner process.
A model that starts successfully is not qualified. Choose the lowest-cost profile
that meets the task's quality requirements. Do not downgrade security
review, complex architecture or other high-risk work to save cost. The
rows mirror `PROFILE_CANDIDATES`. List them with
`python -m governance_tools.model_select_router --list-profiles`.

| Platform | Model ID | Tier | Effort | Roles | Availability | Cost | Fallback | Evidence | Last verified | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| codex | `gpt-6-luna` | T1 | low | inventory, summary, simple_edit | Codex CLI 0.167 (plugin app-server build); the 0.171 sandbox build lacks code-mode-host | USD 0.10/0.50 per 1M in/out | gpt-6.1-terra | D03b live qualification 2026-12-02 n=1: K2 inventory accepted; rollout turn_context gpt-6-luna/low | 2026-12-02 | qualified |
| codex | `gpt-6.1-terra` | T2 | medium | implement, debug, unit_test, code_review | Codex CLI 0.167 (plugin app-server build); the 0.171 sandbox build lacks code-mode-host | unknown (official price not checked) | gpt-6.2-sol medium | D03b live qualification 2026-12-02 n=1: Q2 debug fix accepted (patch applied, tests pass); rollout turn_context gpt-6.1-terra/medium | 2026-12-02 | qualified |
| codex | `gpt-6.2-sol` | T2 | medium | implement, debug, unit_test, code_review | Codex CLI 0.167 (plugin app-server build); the 0.171 sandbox build lacks code-mode-host | USD 2/10 per 1M in/out | gpt-6.2-sol xhigh | official model docs and pricing as of 2026-12-02 | 2026-12-02 | candidate |
| codex | `gpt-6.2-sol` | T3 | xhigh | architecture, complex_bug, security_review, cross_module | Codex CLI 0.167 (plugin app-server build); the 0.171 sandbox build lacks code-mode-host | USD 2/10 per 1M in/out | gpt-6.2-astra high | D03b live qualification 2026-12-02 n=1: K3 accepted by rubric (python run, turn_context gpt-6.2-sol/xhigh) but independent review by gpt-6.2-astra/high FAIL: claimed bypass not reproduced | 2026-12-02 | candidate |
| codex | `gpt-6.2-astra` | T3 | high | architecture, complex_bug, security_review, cross_module | Codex CLI 0.167 (plugin app-server build); the 0.171 sandbox build lacks code-mode-host | USD 8/40 per 1M in/out | hold | D03b used as reviewer; turn_context gpt-6.2-astra/high | 2026-12-02 | candidate |
| claude | `claude-haiku-5-5` | T1 | default | inventory, summary, simple_edit | Claude Code native subagent model haiku; claude CLI not on PATH | from USD 0.10/0.50 per 1M in/out | claude-sonnet-5-5 | D03b live qualification 2026-12-02 n=1: K2 inventory accepted; transcript model claude-haiku-5-5; effort not recorded | 2026-12-02 | qualified |
| claude | `claude-sonnet-5-5` | T2 | default | implement, debug, unit_test, code_review | Claude Code native subagent model sonnet; claude CLI not on PATH | USD 2/10 per 1M in/out | claude-opus-5-5 | D03b live qualification 2026-12-02 n=1: Q2 debug fix accepted (patch applied, 4 tests pass); transcript model claude-sonnet-5-5 | 2026-12-02 | qualified |
| claude | `claude-opus-5-5` | T3 | default | architecture, complex_bug, security_review, cross_module | Claude Code native subagent model opus; claude CLI not on PATH | USD 4/20 per 1M in/out | claude-fable-5-2 | D03b live qualification 2026-12-02 n=1: K3 security review with python reproduction accepted; independent review by claude-sonnet-5-5 PASS | 2026-12-02 | qualified |
| claude | `claude-fable-5-2` | T3 | high | architecture, complex_bug, security_review, cross_module | Claude Code native subagent alias fable; claude CLI not on PATH | USD 8/40 per 1M in/out | hold | official model docs and pricing as of 2026-12-02 | 2026-12-02 | candidate |
| copilot | `claude-haiku-5.5` | T1 | medium | inventory, summary, simple_edit | Copilot CLI 1.0.105 billed; effort medium in usage_record | USD 0.10/0.50 per 1M in/out up to 100K; K2 0.74 AIU | gpt-6-luna | D03b live qualification 2026-12-02 n=1: K2 inventory accepted; usage_record claude-haiku-5.5/medium | 2026-12-02 | qualified |
| copilot | `gpt-6-luna` | T1 | low | inventory, summary, simple_edit | Copilot CLI 1.0.105 billed | USD 0.10/0.50 per 1M in/out | mai-code-2-flash | S45 billed usage; official model docs and pricing as of 2026-12-02 | 2026-12-02 | candidate |
| copilot | `mai-code-2-flash` | T1 | default | inventory, summary | Copilot CLI auto availableModels | unknown | claude-haiku-5.5 | auto-routed T1 audit 5/5 in the cross-platform pilot | 2026-12-02 | candidate |
| copilot | `claude-sonnet-5.5` | T2 | medium | implement, debug, unit_test, code_review | Copilot CLI 1.0.105 billed | unknown | gpt-6.2-sol | S54 billed usage | 2026-12-02 | candidate |
| copilot | `gpt-6.2-sol` | T2 | medium | implement, debug, unit_test, code_review | Copilot CLI 1.0.105 billed | USD 2/10 per 1M in/out | gemini-4-hydrogen | S54 billed usage; official model docs and pricing as of 2026-12-02 | 2026-12-02 | candidate |
| copilot | `gemini-4-hydrogen` | T2 | medium | implement, debug, unit_test | Copilot CLI 1.0.105 billed; effort medium in usage_record | USD 1.50/7.50 per 1M in/out; Q2 7.19 + rework 7.72 AIU | claude-sonnet-5.5 | D03b live qualification 2026-12-02 n=1: Q2 first attempt cited a wrong line, accepted after one rework; usage_record gemini-4-hydrogen/medium | 2026-12-02 | qualified |
| copilot | `gemini-4-neon` | T3 | high | architecture, complex_bug, security_review, cross_module | Copilot CLI 1.0.105 billed; effort high in usage_record | USD 3/15 per 1M in/out; K3 25.15 AIU, review 17.72 AIU | gemini-4-carbon | D03b live qualification 2026-12-02 n=1: K3 with python reproduction accepted; independent review by claude-sonnet-5.5/high PASS | 2026-12-02 | qualified |
| copilot | `gemini-4-carbon` | T3 | high | architecture, complex_bug, security_review, cross_module | Copilot CLI 1.0.105 billed | USD 4/20 per 1M in/out after the promotion ended 2026-12-01; S54 233.3 AIU | hold | S54 T3 security review passed acceptance, n=1 | 2026-12-02 | candidate |
| copilot | `gpt-6.2-astra` | T3 | high | architecture, security_review | rejected by Copilot CLI 1.0.105 --model for this account | USD 8/40 per 1M in/out | gemini-4-neon | local probe rejection | 2026-12-02 | unavailable |
| copilot | `claude-opus-5.5` | T3 | high | architecture, security_review | listed by CLI config help but rejected by --model for this account | USD 4/20 per 1M in/out | gemini-4-neon | local probe rejection | 2026-12-02 | unavailable |
| antigravity | `gemini-4-hydrogen-low` | T1 | low | inventory, summary, simple_edit | agy 1.5.10 models; main model recorded in conversation gen_metadata | plan quota; per-task cost unknown | gemini-4-hydrogen-medium | D03b live qualification 2026-12-02 n=1: K2 inventory accepted; gen_metadata gemini-4-hydrogen per generation | 2026-12-02 | qualified |
| antigravity | `gemini-4-hydrogen-medium` | T2 | medium | implement, debug, unit_test, code_review | agy 1.5.10 models | plan quota; per-task cost unknown | gemini-4-hydrogen-high | D03b live qualification 2026-12-02 n=1: Q2 debug fix accepted (patch applied, 4 tests pass); gen_metadata gemini-4-hydrogen | 2026-12-02 | qualified |
| antigravity | `gemini-4-neon-high` | T3 | high | architecture, complex_bug, security_review, cross_module | agy 1.5.10 models; neon main model recorded in conversation gen_metadata | plan quota; per-task cost unknown | gemini-pro-orchestrator | D03b live qualification 2026-12-02 n=1: K3 with python reproduction accepted; independent review by claude-sonnet-5-5-high PASS | 2026-12-02 | qualified |
| antigravity | `gemini-4-hydrogen-xhigh` | T3 | xhigh | architecture, complex_bug, security_review, cross_module | agy 1.5.10 main session; commands ran only after the standard sandbox failed and the agent chose BypassSandbox | plan quota; per-task cost unknown | gemini-4-neon-high | D03b live qualification 2026-12-02 n=1: K3 with python reproduction accepted; independent review PASS; gen_metadata gemini-4-hydrogen | 2026-12-02 | qualified |
| antigravity | `gemini-3.5-flash-lite` | T1 | default | inventory, summary | native subagent alias flash_lite; subagents cannot execute commands | plan quota; per-task cost unknown | gemini-4-hydrogen-low | D03b live qualification 2026-12-02 n=1: subagent K2 inventory accepted; child conversation gen_metadata gemini-3.5-flash-lite | 2026-12-02 | qualified |
| antigravity | `gemini-4-hydrogen-tiered-high` | T2 | high | code_review | native subagent alias flash; command execution denied by pre-tool hook | plan quota; per-task cost unknown | gemini-4-hydrogen-medium | D03b live qualification 2026-12-02 n=1: subagent Q2 accepted statically only; tests could not run | 2026-12-02 | candidate |
| antigravity | `gemini-4-hydrogen-tiered-xhigh` | T3 | xhigh | architecture | native subagent alias pro; not Neon; command execution denied | plan quota; per-task cost unknown | gemini-4-hydrogen-xhigh | D03b live qualification 2026-12-02 n=1: subagent K3 rejected: no reproduction possible without command execution | 2026-12-02 | unavailable |
| antigravity | `claude-opus-5-5-high` | T3 | high | architecture, security_review | agy 1.5.10 models | plan quota; per-task cost unknown | gemini-4-neon-xhigh | agy models listing | 2026-12-02 | candidate |

Antigravity subagent frontmatter aliases resolve to fixed models in agy 1.5.10,
the same under Hydrogen and Neon main sessions: `flash_lite` is
`gemini-3.5-flash-lite`, `flash` is `gemini-4-hydrogen-tiered-high`, and `pro`
is `gemini-4-hydrogen-tiered-xhigh`. No alias reaches Neon, Carbon or Opus, so
a T3 Antigravity route must set the main session model instead. In agy 1.5.10 a
subagent cannot run commands (its sandbox bypass is denied), so a stage that
must run tests or reproduce a defect stays in the main session.

## Routed defaults

`model_select_dispatch` routes each tier to the `PROFILE_REGISTRY` profile and
passes its effort where the platform accepts one: Codex
`luna/low`, `terra/medium`, `sol/xhigh`; Claude `haiku`, `sonnet`, `opus` with
`--effort` unset; Copilot `claude-haiku-5.5/medium`, `gemini-4-hydrogen/medium`,
`gemini-4-neon/high`; Antigravity `gemini-4-hydrogen-low`, `-medium`, `-xhigh`
(effort is part of the model ID). `gemini-4-neon-high` is an authorized Antigravity T3 alternative for an explicit request or fallback; `gemini-4-hydrogen-xhigh` remains the default. An account limited to Copilot auto routing
uses `auto:balance` and `auto:intelligence` instead. Report effort as observed
only when native telemetry records it: Codex rollout `turn_context`, Copilot
`usage_record`, and the Antigravity configured model ID. Claude Code subagent
transcripts and Copilot custom agents do not record or apply effort, so report
it as unknown there.

Copilot CLI accepts an explicit `--requested-profile fusion:standard`,
`fusion:high` or `fusion:max` only with the matching authorized inventory
entry in `--available-profiles` and a full account. This maps to `--model
fusion --fusion-tier <level>`. A Fusion tier describes the native strategy,
not a fixed model or reasoning effort. Keep the packet budget and model
qualification checks. The dispatcher requires the CLI session to identify
Fusion and the matching tier, concrete responses and attributable usage.
Missing evidence holds that attempt without retry or fallback. A routed CLI
child gets no second model recommendation. With no assignment metadata, the
prompt hint is a manual reference only and grants no authority to delegate.

When a CLI is not on `PATH`, point `MODEL_SELECT_CLAUDE_BIN`,
`MODEL_SELECT_CODEX_BIN`, `MODEL_SELECT_COPILOT_BIN` or `MODEL_SELECT_AGY_BIN`
at it. Copilot and Antigravity take the prompt in argv, so they need the
native executable, not a `.cmd` shim.

Daily dispatch differs by platform (isolated consumer runs, 2026-12-02/03,
owner naming no model). Claude Code delegated only with the per-prompt route
hint (`python -m governance_tools.model_select_hooks install --repo <consumer>`);
with the entry rule alone it kept the work on its session model. Antigravity
classified and dispatched through the executor on its own. Codex CLI classified
and called the executor, but inside a `workspace-write` sandbox without network
the nested `codex exec` never started, and `codex exec` has no native subagent
tool; report the stage model as unknown there. Copilot CLI kept the work on its
session model; it had no prompt-context hook in those runs. A per-prompt route
hint is now installed with `python -m governance_tools.model_select_hooks install
--platform copilot --repo <consumer>`; whether Copilot CLI then routes without
a model hint is not yet observed (#401 R2).

## VS Code Agent Host dispatch

Use `--platform vscode` with a running local VS Code Agent Host that exposes
AHP 1.1 and a native Node.js 22+ executable on `PATH`. Point
`MODEL_SELECT_VSCODE_ENDPOINT` at the host's trusted loopback WebSocket
address (`ws://127.0.0.1:PORT`). Supply its connection token in
`MODEL_SELECT_VSCODE_CONNECTION_TOKEN` and, if the host needs separate
GitHub-resource authentication, supply the authorized credential in
`MODEL_SELECT_VSCODE_GITHUB_TOKEN`. Keep tokens out of command arguments.

Pass one `--vscode-profile TIER=MODEL` per authorized tier, or pass the same
mapping as `vscode_profiles` to `dispatch_task`. Set `--copilot-state-root`
(`copilot_state_root` in Python) if the host uses a nondefault native
`session-state` directory. VS Code has no built-in model defaults. The
dispatcher checks the selected concrete model against the host's catalog.
The existing `--max-escalations` option bounds replacement through the
specified tiers. With the CLI, add `--require-output-text TEXT` to treat a
verified reply missing that literal text as rejected. Auto-only accounts hold
model work on this route.

The headless route checks each model call in a turn against the local Copilot
SDK transcript using the native session and both call IDs. Repeated host
notifications for the same call count once. The dispatcher sums the matched
native token records, and missing or conflicting evidence holds further
dispatch.
A turn that needs interactive input or approval is held for the operator.
The native host controls model transport retries and tool permissions.

## Codex Desktop dispatch

Before each native `spawn_agent` call, obtain the selected profile through
Model Select and explicitly pass its `model` and `reasoning_effort`, including
on the default route. Do not rely on the hook to infer them from task text.
Only omit both arguments when the task authorizes inheriting the parent
profile, and record that inheritance in the dispatch record.

On a Codex host with function-tool input rewriting, a project can use its
existing tool hook to apply Model Select. Install with
`python -m governance_tools.hook_infra_installer install --repo <repo> --platform codex --enable-tool-hooks --enable-codex-model-select`
and use Codex's standard hook trust flow. Include any other managed options
that the project already uses.

If a scoped launcher sets a spawn-only matcher, use
`^(spawn_agent|collaborationspawn_agent)$`. Codex 0.177.1 flattens its
`collaboration` namespace into `collaborationspawn_agent` for this hook.

A trusted launcher can give the hook an approved Task Packet by setting
`AI_GOVERNANCE_CODEX_TASK_PACKET` to its absolute path and
`AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256` to its exact digest in the Codex
process environment. The launch must use the packet's worktree and HEAD.
Set `spawn_agent.task_name` to the packet's task ID. When exactly one
qualified route is READY, the bound route can supply the model and effort
even for task text the classifier cannot read. Treat these environment values
as controller inputs. A mismatched or ambiguous binding preserves the native
arguments. This binding was not verified in the native run described below;
it does not replace the explicit-argument rule.

When the hook can read and classify the task text, it fills in the Router's
qualified profile for a `fork_turns: "none"` call that has no overrides. Calls
with a custom role, explicit overrides, or inherited history keep their
original parameters. Confirm effective model and effort from native evidence
after dispatch.

In the 2026-12-22 native test of Codex Desktop `0.179.0-alpha.5.1`,
PreToolUse fired but received encrypted `tool_input.message` values starting
with `gAAAA`. Text classification fell to the conservative fallback, emitted
no routing hint, and preserved the native arguments. An isolated spawn with
`fork_turns: "none"` and no overrides inherited the parent's
`gpt-6.2-sol/xhigh`. Other versions remain unverified. See the
[native test record](https://github.com/Gavin0099/ai-governance-framework/issues/401#issuecomment-7934718897).
In [earlier natural dispatches](https://github.com/Gavin0099/ai-governance-framework/issues/401#issuecomment-7933655982),
all seven explicit-profile calls with a readable child session ran the
requested model and effort.

For an isolated dispatch, use `fork_turns: "none"` with the selected profile's
explicit arguments. Give the agent its role, approved worktree, fixed target,
scope, required checks, and return format.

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
`fork_turns: "none"` for independent review. The same explicit-profile rule
applies to review, including on the default route.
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
