# CAP0 — Cross-platform capability inventory and four common contracts (CANDIDATE)

**Status:** CANDIDATE / NOT ADOPTED. A read-only inventory and proposed contract
and label scheme. Historical checks retain their original scope. CAP0 proposes
acceptance conditions and grants no authorization.

**Inventory baseline:** `main@c2bf2554` (merge of PR #406). The standalone
freshness fix subsequently merged in PR #408 at `main@b196c8c0`.

**Reproduce the inventory:**

```
python -I artifacts/experiments/cap0-platform-identity-inventory-20261130/inventory.py
```

That script derives the membership and hook-literal tables in §§2–3 from the source
files. Adapter directories must contain at least one Python implementation module
beyond package initialization. Cache directories and bytecode are excluded.
The scoped regressions run with
`python -I artifacts/experiments/cap0-platform-identity-inventory-20261130/test_inventory.py -v`.

---

## 1. Why this slice comes before any code

The stated goal is that four capabilities — Hook, Memory, Agent collaboration and
Model Select — work on every supported AI agent. That sentence cannot currently be
evaluated, because **this repository has no single definition of "every supported AI
agent."** Five governance surfaces each define their own platform set, and they
disagree on both membership and spelling.

## 2. Finding 1 — platform identity is fragmented across five surfaces

With the normalization below, eleven distinct identifiers appear across the five
surfaces. **Exactly one label, `codex`, appears on all five.**

| identifier | adapter dir | delivery allow-list | delivery call-site dir | closeout registry | model registry |
|---|---|---|---|---|---|
| `antigravity` | yes | yes | yes | — | — |
| `chatgpt-web` | — | — | — | yes | — |
| `claude` | — | — | — | yes | — |
| `claude_code` | yes | yes | yes | — | yes |
| `codex` | yes | yes | yes | yes | yes |
| `codex_cli` | — | — | — | — | yes |
| `copilot` | yes | yes | yes | yes | — |
| `copilot_cli` | — | yes | — | — | yes |
| `gemini` | yes | — | — | yes | — |
| `hermes` | yes | — | — | — | — |
| `vscode_copilot` | — | yes | — | — | — |

The five surfaces are `runtime_hooks/adapters/*`; the literal allow-list in
`runtime_hooks/core/memory_delivery.py::format_platform_envelope`; the adapters that
contain direct `build_memory_delivery` call sites; the `agent_id` values in
`governance_tools/manage_agent_closeout.py`; and the Model Capability Registry in
`.agent/model-routing.md`.

The call-site column uses directory names. The shared
[`copilot/lifecycle.py`](../../runtime_hooks/adapters/copilot/lifecycle.py) adapter
passes `copilot_cli` or `vscode_copilot` to the formatter according to the selected
surface. Both identities have opt-in delivery wiring through that one adapter.

For the model column, the inventory maps the registry's “Codex Desktop native
subagent” row to `codex` and its explicit “Codex CLI” row to the synthetic label
`codex_cli`. The closeout manager uses `codex` for its CLI adapter. These rows
describe different scopes. The union count and all-five match reflect this
normalization of names, and give no platform count or parity result.

Three consequences matter more than the table itself:

1. **Two spellings for Claude Code.** `claude_code` appears on four surfaces: adapter
   directory, delivery allow-list, delivery wiring, and normalized model registry.
   The closeout registry uses `claude`. A cross-surface join on
   the identifier alone would wrongly conclude that Claude Code has no closeout
   integration, and that `claude` has no adapter.
2. **The two "gap" platforms are different gaps.** `gemini` has adapters and a closeout
   entry but is absent from the delivery allow-list and unwired. `antigravity` has
   delivery wired and allow-listed but has no closeout entry and no model registry
   row. They are not two instances of one problem and will not be closed by one fix.
3. **Two single-surface entries sit outside first-round CAP5 automation.** The
   [Hermes adapter interface](../../runtime_hooks/adapters/hermes/HERMES_RUNTIME_INTERFACE.md)
   defines accepted input for a class of Hermes-like executors. It normalizes
   pre-task and post-task payloads for shared governance hooks. For example, its
   post-task input maps `output_file` to `response_file` for the shared evidence
   check. Fixtures establish the input shape. The separate
   [Hermes `no_agent` observer ledger](hermes-noagent-local-observer-claim-ledger-2026-06-25.md)
   records scheduled local checklist artifacts without an LLM turn, with an
   observation-only claim ceiling. The [Hermes governed-agent profile](../governed-agents/hermes.md)
   defines a Mode B attestation path for a deployed NousResearch Hermes instance.
   These records establish neither native adapter execution nor enforcement. The
   [closeout manager](../../governance_tools/manage_agent_closeout.py) registers
   `chatgpt-web` as Tier C manual-only. Its verification reports no installed
   binding and its manual entry prints a command for a person to run locally.
   This documents a fallback path. Both remain visible as exceptions outside the
   first-round CAP5 automation denominator (§7).

## 3. Finding 2 — the adapter lifecycle surface is uneven

Selected hook names present as Python string literals in each adapter directory:

| adapter dir | event-name literals found |
|---|---|
| `antigravity` | none |
| `claude_code` | `SessionStart`, `SessionEnd`, `session_start`, `session_end`, `pre_task`, `post_task` |
| `codex` | `SessionStart`, `UserPromptSubmit`, `post_task`, `pre_task` |
| `copilot` | `SessionStart`, `session_start`, `session_end`, `stop` |
| `gemini` | `SessionStart`, `SessionEnd`, `session_start`, `session_end`, `pre_task`, `post_task` |
| `hermes` | `pre_task`, `post_task` |

The script matches exact Python string values against its selected hook-name list.
Use the entrypoint implementation and configuration to assess dispatch.
`antigravity/session_start.py` contains a memory-delivery call and no matching hook
literal.

Two observations survive that limit, because they are about files that do not exist:

- The `codex` adapter directory contains `session_start.py` and
  `user_prompt_submit.py`, with no `session_lifecycle` module. The governed Stop
  binding is managed outside that directory by
  [the closeout manager](../../governance_tools/manage_agent_closeout.py).
- **`antigravity` has only `session_start.py` and `__init__.py`.** There is no
  pre-task, post-task, normalize-event or lifecycle module at all.

## 4. Finding 3 — the repository's own closeout tool already reports not-installed

`python -m governance_tools.manage_agent_closeout capabilities` already maintains a
tier classification (Tier A native lifecycle hooks, Tier C manual only). **CAP0 should
extend that registry rather than create a second matrix beside it** — the same "no
second system" rule already applied to Memory.

Its `status` output at this anchor reports **`✗` not installed for all four Tier A
agents in this layout**, each with a stated reason:

- Claude Code and Gemini CLI: `FRAMEWORK_NOT_INSIDE_PROJECT` — the declared
  save-progress command requires the framework to be a registered submodule of the
  project root.
- GitHub Copilot: VS Code Copilot Stop not installed; Copilot CLI sessionEnd not
  installed; legacy `session-end.json` binding `NOT_INSTALLED`.
- OpenAI Codex CLI: **"No formal Codex Stop closeout entry was identified."**

All four lines include the same sentence: *"Configuration binding only; native
execution is not verified."* That is the repository's own tooling agreeing with
`PLAN.md`'s standing limit, **"Merged code wiring is not acceptance"** — and it gives
CAP1 an existing evidence source instead of a new one to build.

For Codex, `Stop` fires at turn completion. Formal closeout depends on the governed
binding and a prepared candidate. The status above describes the inspected layout.
The separate VS Code precedent is [PR #211](https://github.com/Gavin0099/ai-governance-framework/pull/211),
titled `fix(hooks): retire VS Code Stop closeout wiring safely`, merged at
`82170f87` with Git subject
`Merge pull request #211 from Gavin0099/codex/fix-vscode-stop-lifecycle`.
Antigravity's Stop/checkpoint applicability remains A3 in PLAN.

## 5. Finding 4 — the proposed labels collide with existing PLAN slices

`PLAN.md` at this anchor already uses:

- **`C1`** — "verify reset/resume on the five target identities" (in `Next`).
- **`C2`** — "C2 minimal memory delivery", delivered by PR #385 (in `Now`).

Introducing a second `C0`–`C6` set would place two different `C1`s and two different
`C2`s in one PLAN and corrupt traceability. **This candidate therefore uses the
`CAP0`–`CAP6` prefix**. The mapping to the proposed work is one-to-one.

| CAP | work | completion condition |
|---|---|---|
| CAP0 | fix the cross-platform identity set and the four common contracts | native, automatic, manual and unsupported are distinguished per cell |
| CAP1 | Hook wiring and verification per applicable platform | positive and negative control, identity and closeout path each have a result |
| CAP2 | Memory handoff across session and agent | fresh, resume, wrong repository and expired state each have a checkable result |
| CAP3 | Agent division of work and review handoff | development to test to independent review reaches a bounded decision |
| CAP4 | Model Select and escalation | available-model filtering, tier matching, failure escalation and HOLD all pass |
| CAP5 | per-agent closed loop | all four capabilities accepted inside one workflow |
| CAP6 | real consumer verification | quality, time, human intervention and cost from natural work |

## 6. The four common contracts

Each contract states what every platform must satisfy, and separates what the platform
does natively from what a documented substitute does. **A substitute is a pass for L1
only, and must be reported as a substitute.**

### 6.1 Hook

Satisfied when a session can establish verifiable identity and scope, reach a task
entrypoint, and release state through a closeout path whose result can be checked
afterwards.

Acceptance is layered, and a lower layer never implies a higher one:

| layer | satisfied by |
|---|---|
| Installed | the binding exists in the platform's own configuration |
| Trusted | the platform will execute that binding in this layout |
| Triggered | the platform actually fired the event in a real session |
| Executed | the governance entrypoint ran and produced output |
| Effective | that output changed governed state in a way checkable later |

The closeout `status` output checks the local configuration binding for Installed.
Use platform trust evidence for Trusted and run artifacts for the later layers.
Existing records give CAP1 bounded baselines:

- [Codex native A→B lifecycle verification](../status/codex-native-ab-lifecycle-verification-english-vocab-trainer-2026-11-23.md)
  records Triggered, Executed and Effective for native `SessionStart` and prepared
  `Stop` in two real sessions. It records identity envelopes, successful closeout
  receipts, canonical memory writes and R2 release in both generations. This
  infrastructure PASS applies to the standalone Windows `english-vocab-trainer`
  clone at `b24921ea`, framework `6c7e24c3`, and interactive
  `codex-cli 0.171.0-alpha.13 --no-daemon` after the owner manually initialized hook
  trust with `/hooks`. G4 Natural Product Delivery Sample 001 remains
  `FAIL / NOT PERSISTED`. The sample ran under different conditions.
- [N7 native closeout acceptance](../../memory/evidence/n7-native-acceptance-20261119.md)
  records Windows Codex and VS Code Copilot prepared Stop and unprepared controls at
  `98142f55`, including R2 release for prepared closeout. [PLAN's N6/N7 section](../../PLAN.md#authorizations-and-owner-decisions)
  also records earlier revision-specific native closeout and tamper findings.
- [VS Code Copilot B5](../status/b5-vscode-native-memory-delivery-2026-11-29.md)
  records native fresh-session memory delivery on a controlled Windows fixture at
  `2c46f947`, with one observation per case and two controls.

Each result applies to its recorded configuration, revision and scenario. CAP1 has
its own acceptance conditions.

### 6.2 Memory

Satisfied when a new session obtains the correct current state, does not repeat a
failed operation, and does not act on an expired authorization. Reading a record is
not the acceptance condition; **behaving correctly after a session boundary is.**

Four cases, each needing a checkable result: fresh session, resume, wrong repository,
expired state. Reuse `memory_record`, R1/R2 and `memory_delivery.py`. No second memory
store.

CAP2 has an open freshness policy question. A fixed-clock explicit R1 fixture at
`a4024359` gave both public paths the same verified active-task file. With its
mtime ahead by 1 µs or exactly 2 seconds, the required-file guard tolerated the
skew, while `build_memory_delivery` skipped injection with `future_timestamp`
and returned `original_read_flow` as the fallback. At 2 seconds plus 1 µs, the
guard blocked and delivery skipped injection. This
comparison covers the explicit R1 fixture. Native canonical and R2 delivery
sources require their own evidence, and delivery checks semantic `exited_at`
and `closed_at` separately and rejects future values. CAP2 must establish which
mtime policy should apply to verified delivery sources before acceptance.

### 6.3 Agent collaboration

Satisfied when the Planner, Implementer, Tester and Reviewer roles in `.agent/roles/`
can each be reached — natively, or by handing the same Task Packet forward in sequence
— and when the Reviewer demonstrably inspected the candidate and its evidence. **A main
agent asserting "reviewed" is not a pass.** Completing the division of work grants no
commit, push or merge authority.

### 6.4 Model Select

Satisfied when a stage's capability tier (`T0`–`T3` in `.agent/model-routing.md`) is
matched against the models the user has actually authorized and that are actually
available, within a cost ceiling.

Two conditions follow from the registry as it stands:

- The registry has rows only for Codex Desktop, Codex CLI, Claude Code (`haiku`,
  `sonnet`) and Copilot CLI. **There is no Gemini or Antigravity row.** CAP4 on those
  two platforms therefore begins with zero evidence rows, and the registry's own
  sentence applies: advertised availability *"provides no general engineering
  qualification."* CAP4's completion condition must distinguish **"the platform can
  switch models"** from **"the registry holds evidence to route on."**
- Routing stays deterministic: capability requirement, available models, failure class,
  cost ceiling. An extra model call per decision is not acceptable as the default path.
  Reserve model-assisted decisions for cases the deterministic conditions cannot
  resolve.

[Issue #401 R0c](https://github.com/Gavin0099/ai-governance-framework/issues/401#issuecomment-7273456508)
supplies the read-only evidence requirements before automated model escalation is
evaluated. Record requested and effective model and effort separately for the Main
Agent and for each subagent dispatch. Bind effective values to the matching session
or dispatch and reliable native execution evidence. Report `UNKNOWN` where that
evidence is unavailable. Reuse the existing Task Packet and Orchestrator surfaces
for this planning work.

## 7. Two-layer completion definition

| layer | definition |
|---|---|
| **L1 — capability available** | all four capabilities execute on that platform, natively or by a documented substitute, with positive and negative cases both checked |
| **L2 — native automation complete** | the platform itself triggers, hands off, selects and closes out, with native evidence and no manual step |

Report them separately. A platform with no native session end may pass L1 through a
verified substitute; it must not be reported as L2.

The first-round CAP5 automation denominator is **six execution surfaces**: Codex,
Claude Code, VS Code Copilot, Copilot CLI, Gemini CLI and Antigravity. Keep both
Copilot clients distinct since their native event paths differ. Gemini CLI remains in
the denominator and its live model turn and handoff remain `BLOCKED_EXTERNAL`.
Keep Hermes (external executor or observer) and ChatGPT Web (manual closeout) visible
outside this denominator. The six-surface plan neither adopts the four candidate
contracts nor authorizes execution.

## 8. CAP2 dependency and execution limits

The owner selected a standalone `memory_freshness_guard` fix before CAP2 memory
handoff acceptance. At the CAP0 base `main@c2bf2554`, that defect still existed.
`PLAN.md` records Windows run-level failures of 7/12 and 9/12 on two hosts.
The fix and its validation were delivered by PR #408. CAP2 acceptance requires
its own authorization and evidence.

The owner excluded the Gemini paid API run from this work. Gemini stays in the
inventory. `GM-S1~S3` retain their `BLOCKED_EXTERNAL` status for the live model turn
and A→B handoff. Gemini has no delivery wiring at this anchor, and the inventory
establishes no Gemini CAP5 acceptance.

## 9. Claim ceiling

- CAP0 checks repository-side wiring and registry membership and cites historical
  native evidence at its recorded scope. CAP0 ran no native acceptance session and
  establishes no platform-wide capability pass.
- The event-literal column is a source inspection with the limits stated in §3.
- Mapping the free-text model registry rows onto identifiers is this slice's
  normalization, not an existing repository convention.
- Nothing here authorizes CAP1 to CAP6, a Gemini paid run, a PLAN re-sequencing, or any
  code change.
