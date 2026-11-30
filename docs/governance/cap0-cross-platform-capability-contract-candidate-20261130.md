# CAP0 — Cross-platform capability inventory and four common contracts (CANDIDATE)

**Status:** CANDIDATE / NOT ADOPTED. A read-only inventory plus a proposed contract and
label scheme. Nothing here is a capability claim, an acceptance result, or an
authorization. This slice adds no runtime code, adapter, guard or mechanism.

**Anchored at:** `main@c2bf2554` (merge of PR #406).

**Reproduce the inventory:**

```
python -I artifacts/experiments/cap0-platform-identity-inventory-20261130/inventory.py
```

That script derives every set below from the source files. The tables here are its
output, not hand-maintained copies.

---

## 1. Why this slice comes before any code

The stated goal is that four capabilities — Hook, Memory, Agent collaboration and
Model Select — work on every supported AI agent. That sentence cannot currently be
evaluated, because **this repository has no single definition of "every supported AI
agent."** Five governance surfaces each define their own platform set, and they
disagree on both membership and spelling.

## 2. Finding 1 — platform identity is fragmented across five surfaces

Eleven distinct identifiers appear across the five surfaces. **Exactly one, `codex`,
appears on all five.**

| identifier | adapter dir | delivery allow-list | delivery wired | closeout registry | model registry |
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
actually call `build_memory_delivery`; the `agent_id` values in
`governance_tools/manage_agent_closeout.py`; and the Model Capability Registry in
`.agent/model-routing.md`.

Three consequences matter more than the table itself:

1. **Two spellings for one vendor.** Claude Code is `claude_code` on the adapter and
   delivery surfaces and `claude` in the closeout registry. A cross-surface join on
   the identifier alone would wrongly conclude that Claude Code has no closeout
   integration, and that `claude` has no adapter.
2. **The two "gap" platforms are different gaps.** `gemini` has adapters and a closeout
   entry but is absent from the delivery allow-list and unwired. `antigravity` has
   delivery wired and allow-listed but has no closeout entry and no model registry
   row. They are not two instances of one problem and will not be closed by one fix.
3. **Two identifiers exist on exactly one surface each.** `hermes` (adapter only) and
   `chatgpt-web` (closeout only). Neither is in the proposed five-agent scope, so
   "every supported agent" needs an explicit in-or-out decision for both before CAP5
   can even be enumerated.

## 3. Finding 2 — the adapter lifecycle surface is uneven

Lifecycle event names present as string literals in each adapter directory:

| adapter dir | event-name literals found |
|---|---|
| `antigravity` | none |
| `claude_code` | `SessionStart`, `SessionEnd`, `session_start`, `session_end`, `pre_task`, `post_task` |
| `codex` | `SessionStart`, `pre_task`, `post_task` |
| `copilot` | `SessionStart`, `session_start`, `session_end`, `stop` |
| `gemini` | `SessionStart`, `SessionEnd`, `session_start`, `session_end`, `pre_task`, `post_task` |
| `hermes` | `pre_task`, `post_task` |

**Method limit, stated because it changes how the table reads:** this column reports
*string literals present in the module text*, not dispatch behaviour.
`antigravity/session_start.py` exists and does wire memory delivery, yet contains none
of these literals, so "none" means the method found nothing — not that the adapter
handles no event. Any per-platform conclusion needs the adapter read, not this column.

Two observations survive that limit, because they are about files that do not exist:

- **`codex` has no session-end or stop literal anywhere in its adapter directory** and
  no `session_lifecycle` module. Its only lifecycle entrypoint on disk is
  `session_start.py`.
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

All four lines end with the same sentence: *"Configuration binding only; native
execution is not verified."* That is the repository's own tooling agreeing with
`PLAN.md`'s standing limit, **"Merged code wiring is not acceptance"** — and it gives
CAP1 an existing evidence source instead of a new one to build.

It also reframes the Antigravity problem. The concern that a plain `Stop` must not be
presented as a formal session end is **not specific to Antigravity**: Codex's closeout
is declared on `Stop` as well, and this tool reports no formal Stop closeout entry for
it. The repository already carries a merge titled *"stop is not session end"*.
Antigravity is the clearest case of this class, not the only member of it.

## 5. Finding 4 — the proposed labels collide with existing PLAN slices

`PLAN.md` at this anchor already uses:

- **`C1`** — "verify reset/resume on the five target identities" (in `Next`).
- **`C2`** — "C2 minimal memory delivery", delivered by PR #385 (in `Now`).

Introducing a second `C0`–`C6` set would place two different `C1`s and two different
`C2`s in one PLAN and corrupt traceability. **This candidate therefore uses the
`CAP0`–`CAP6` prefix**, which has no existing occurrence in `PLAN.md`. The mapping to
the proposed work is one-to-one; only the prefix changes.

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

These five layer names do not yet occur anywhere in `governance/`, `.agent/` or
`runtime_hooks/`. Defining them is CAP0 work, not a relabelling of something existing.

The closeout `status` output maps onto Installed and Trusted. Nothing in this
repository currently evidences Triggered, Executed or Effective for the five
identities, with the single bounded exception `PLAN.md` already records for VS Code
Copilot (`B5`) — a controlled-fixture PASS that is explicitly not a platform
acceptance.

### 6.2 Memory

Satisfied when a new session obtains the correct current state, does not repeat a
failed operation, and does not act on an expired authorization. Reading a record is
not the acceptance condition; **behaving correctly after a session boundary is.**

Four cases, each needing a checkable result: fresh session, resume, wrong repository,
expired state. Reuse `memory_record`, R1/R2 and `memory_delivery.py`. No second memory
store.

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

## 7. Two-layer completion definition

| layer | definition |
|---|---|
| **L1 — capability available** | all four capabilities execute on that platform, natively or by a documented substitute, with positive and negative cases both checked |
| **L2 — native automation complete** | the platform itself triggers, hands off, selects and closes out, with native evidence and no manual step |

Report them separately. A platform with no native session end may pass L1 through a
verified substitute; it must not be reported as L2.

## 8. Open decisions that belong to the owner

1. **Gemini paid-API authorization.** `PLAN.md` records `GM-S1~S3` (live model turn and
   A to B handoff) as `BLOCKED_EXTERNAL` because no paid API run is authorized. Wiring
   delivery reaches L1-partial; steps 3 and 4 of the closed-loop scenario need a live
   model turn. Either authorize one bounded paid run, or define Gemini's CAP5 as
   L1-with-stub and report it as such.
2. **Scope of "every supported agent."** `hermes` and `chatgpt-web` each exist on one
   surface only. In or out.
3. **Whether `memory_freshness_guard` is fixed before CAP2.** `PLAN.md` records it as
   not reliably green on Windows (observed 7/12 and 9/12 run-level failures on two
   hosts), with root cause recorded and "Unfixed, and it needs its own slice." A memory
   handoff acceptance run that trips it yields an unattributable result. Fix it first,
   or accept a known confound in CAP2's evidence and record it as one.

## 9. Claim ceiling

- This document evidences **repository-side wiring and registry membership only.** It
  makes no claim about any vendor's native capabilities. Statements about what
  Antigravity, Gemini, Codex, Claude Code or Copilot support natively are owner input,
  were not verified here, and are not repository evidence.
- No capability is claimed to pass for any platform. No acceptance run was performed.
- The lifecycle event-literal column is a text search, with its limit stated in §3.
- `hermes` is inventoried, not understood; its purpose was not investigated.
- Mapping the free-text model registry rows onto identifiers is this slice's
  normalization, not an existing repository convention.
- Nothing here authorizes CAP1 to CAP6, a Gemini paid run, a PLAN re-sequencing, or any
  code change.
