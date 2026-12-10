# O300 Batch 2 — R04 rework proposal and no-credit preparation (2026-12-10)

Status: PROPOSAL / PREPARATION ONLY. Owner decision 2026-12-10: no new Codex
dispatch and no PR until the owner releases budget. Nothing in this file has been
implemented. Base: main `89c236fe`; branch `o300b2/r04` (`b1ed07ab`) holds the
first R04 attempt, which this proposal replaces.

## 1. R03 — credit record (three parts, kept separate)

| Part | Credits | Treatment |
|---|---|---|
| Account balance drop since the batch started (30,015.29 → 29,034.18) | 981.11 | recorded as is |
| Batch 2 confirmed usage (local Codex CLI rollouts of this mission) | ≈ 55 | counted as this batch's cost |
| Unattributed (no local model call at the time) | ≈ 926 | **not** counted for this batch, and **not** assumed to be zero; source UNKNOWN |

Method and per-window table: `docs/status/o300-batch2-2026-12-10.md`, section
"R03".

**Gap for the existing cost acceptance (#334 cost attribution item 1, #401 R2
cost evidence).** The account balance is one number for every client, device,
cloud task and review. Local rollouts can attribute spend to a rollout, and
through its cwd to a Common Flow unit. They cannot attribute it to a Mission, an
Agent, a Session or the account as a whole. Until the provider exposes per-request
usage by client or task, every cost comparison must show this three-part split.
An "unattributed" remainder makes any net-benefit claim `INSUFFICIENT`. No new
billing or token-collection system is proposed. The existing rollouts and the
provider usage page are the only sources.

**PCIe Consumer "Usage UNKNOWN" case (same gap, Copilot side).** The natural
observation already recorded in #334 (section "2026-12-04 匿名 Consumer 後續觀察",
Framework pin `1d545ccc`) is a seven-slice PCIe tool batch: six T2 implementations
and one T3 review, all routed to T2 Gemini 4 Hydrogen. Its usage was reported
as UNKNOWN. Read-only checks on this machine:

- No Copilot CLI session (`~/.copilot/session-state`) and no VS Code
  `chatSessions` log for that work exists locally. The newest DeviceTraceKit
  logs are from 2026-11-19 and 2026-11-02. The evidence is on another machine or
  was not kept, so the verifier cannot be re-run here.
- Verifier adoption: the observation says the main session used the router in
  `--dry-run` as a reference and then dispatched explicitly. A dry run returns
  the route only. It never runs the native executor, so no bound native evidence
  (`model_evidence`, `usage`) is attached, and the audit's usage fields are
  `None`. The usage existed in the platform's own logs but was never read.
  `model_select_verify_vscode` (`--chat-session` for native chat,
  `--repo-root/--session-id` for Agent Host) and the Copilot
  `_copilot_telemetry` path exist for exactly this. They were not run.
- Native telemetry attribution: Agent Host `events.jsonl` carries a
  `usage_record` for each model, with the initiator (main or sub-agent). Native
  chat `chatSessions` carries the credits for each request and only a host
  record of the sub-agent's model (`host_record_match`, never `verified`). Per
  #401 comment 7548521494, interactive sessions with sub-agents needed the #478
  verifier fix, and only n=1 has been verified since.
- Acceptance item to add (reuse, no new tool): a Consumer dispatch that used
  `--dry-run` must either be followed by the read-only verifier on the native
  log, or be reported as `usage UNKNOWN (not verified)`. Never as zero, and never
  as the router's estimated cost.

## 2. R04 rework — minimal fix proposal (not implemented)

### Why the first attempt is replaced

`_failure_class()` on `o300b2/r04` returns `capability` for everything it does
not recognize. That keeps the old "unknown escalates to a stronger model"
behaviour. It also re-asks on a missing dependency and on a permission denial,
where a retry cannot help. The repository contract already rules this out.
`.agent/model-routing.md`, "Replacement and hold": escalate only when "concrete
evidence shows a capability mismatch", and "diagnose environment, permission,
and ordinary test failures on their own evidence". **The fix aligns the code
with the existing contract. The contract text does not change.**

### Required classification (owner, 2026-12-10)

Evaluated in this order on every rejected attempt. `rc` is the executor exit
code, `reason` the acceptance reason, `stderr` the executor stderr including
exception text.

| Class | Positive signal (case-insensitive) | Action | `hold_reason` |
|---|---|---|---|
| `permission` | rc ≠ 0 and stderr has `PermissionError`, `permission denied`, `access is denied`, `EACCES`, `EPERM`, `unauthorized`, `forbidden`, HTTP `401`/`403` | **HOLD immediately**, no retry | `permission_denied` |
| `dependency` | rc ≠ 0 and stderr has `ModuleNotFoundError`, `No module named`, `FileNotFoundError`, `command not found`, `is not recognized as an internal or external command`, `ENOENT` | **HOLD**, fix the environment first, no retry | `environment_dependency_missing` |
| `transient` | rc ≠ 0 and stderr has `ECONNRESET`, `ECONNREFUSED`, `ETIMEDOUT`, `Could not resolve host`, `Temporary failure in name resolution`, HTTP `502`/`503`/`504` | one same-tier retry (shared budget, see below); a second failure HOLDs | `transient_environment_failure_persisted` |
| `format` | rc = 0 and reason starts with `format:` (declared `--format-pattern`) | one same-tier retry with a reminder naming the format (kept from the first attempt) | `format_failure_persisted` |
| `capability` | rc = 0 and the acceptance check rejected with any other explicit reason (`acceptance_pattern_missing:` content pattern, `acceptance_command_failed:`, a custom `(False, reason)` without the `format:` prefix) | escalate within `max_escalations` (unchanged) | unchanged |
| `unknown` | everything else: rc ≠ 0 without a signal above, executor exceptions without a signal, `acceptance_check_error:`, `telemetry_verification_failed:` | **HOLD, never escalate** | `unclassified_failure` |

Rules that stay as they are:

- The same-tier retry budget is one per task, shared by `format` and
  `transient`.
- Unconfirmed dispatch (`dispatch_uncertain`) still HOLDs before classification.
  The completion-event requirement and the Wave C timeout handling are untouched.
  HTTP `429`/rate-limit is deliberately not `transient`: it falls to `unknown`
  and HOLDs, the same as the existing quota-short HOLD.
- Strict explicit profiles behave as today after the classification step.
  Scoped-read and telemetry HOLDs come first, as today.
- Audit: `failure_class` on every rejected attempt; `same_tier_retry_count` in
  every audit (kept).

Behaviour change to accept explicitly: a non-zero exit with no recognizable
cause used to escalate. It will now HOLD. This is cheaper and matches the
contract. Callers such as Common Flow see more HOLDs and fewer silent
escalations.

### Tests first (spec commit before any implementation)

New or changed in `tests/test_model_select_same_tier_reask.py` (the first
attempt's file, with its docstring rewritten to the table above):

1. permission signal (each listed token) → HOLD `permission_denied`, executor called once, no escalation.
2. dependency signal (each listed token, including a `FileNotFoundError` exception) → HOLD `environment_dependency_missing`, called once.
3. transient signal → one same-tier retry with the original task text → COMPLETED; twice → HOLD `transient_environment_failure_persisted`.
4. format (declared pattern) → kept from the first attempt (re-ask with reminder; persisted → HOLD).
5. capability: content pattern miss, `acceptance_command_failed`, custom non-format rejection → escalate; `failure_class == "capability"`.
6. unknown: rc ≠ 0 with stderr `failed`; an executor `RuntimeError`; `acceptance_check_error`; `telemetry_verification_failed` → HOLD `unclassified_failure`, no escalation, `escalate_route` not called.
7. HTTP 429 / `rate limit` → HOLD `unclassified_failure` (not transient).
8. ordering: stderr with both a permission and a dependency signal → `permission`.
9. shared budget: format re-ask, then transient → HOLD persisted, never a second retry.
10. `dispatch_uncertain` → HOLD before classification (kept).

Existing tests in `tests/test_model_select_dispatch.py` that pin
"unknown failure escalates or FAILs". Each is rewritten to use an explicit
capability rejection, or to expect the new HOLD:
`test_dispatch_nonzero_exit_escalates_without_running_acceptance_on_failure`,
`test_dispatch_escalation_remains_available_without_strict_explicit_request`,
`test_dispatch_escalation_cap_and_no_stronger_profile`,
`test_dispatch_terminal_tiers_hold_after_failure_without_reexecution`,
`test_dispatch_higher_initial_fallback_is_not_repeated_as_an_escalation`,
`test_dispatch_malformed_executor_result_is_audited_failure`,
`test_dispatch_executor_exception_is_recorded_then_replaced`,
`test_dispatch_bad_acceptance_result_is_rejected_and_audited`,
`test_dispatch_acceptance_exception_escalates_and_callbacks_cannot_mutate_audit`,
`test_native_spawn_failure_is_audited_and_capped`,
`test_antigravity_dispatch_escalates_through_each_native_profile`,
`test_auto_only_dispatch_escalates_balance_to_intelligence_then_holds_without_third_call`.
This list comes from reading the tests, so it may be incomplete. Running the
spec commit gives the exact red list. Any further test that fails only because
it relied on unknown→escalate gets the same treatment. Any other red test is a
real regression.

### Files touched

- `governance_tools/model_select_dispatch.py`: `_failure_class` and the
  non-capability branch in `dispatch_task` only.
- `tests/test_model_select_same_tier_reask.py`, `tests/test_model_select_dispatch.py`.
- `docs/status/o300-batch2-2026-12-10.md`: R04 paragraph updated.

### Codex task brief (ready to dispatch through Common Flow, unit `r4b`)

Write path: `governance_tools/model_select_dispatch.py`. Tests: the two test
files above, at the spec commit. Tier T2, `gpt-6.1-terra` medium, as before.

> You may read any file in the repository. Return your change as one valid unified diff touching only governance_tools/model_select_dispatch.py; keep 3 unchanged context lines before and after every hunk. Implement exactly the classification table in the module docstring of tests/test_model_select_same_tier_reask.py (READ that file and dispatch_task, _attempt, _failure_class in governance_tools/model_select_dispatch.py first). Change only _failure_class (return one of permission, dependency, transient, format, capability, unknown, checked in the docstring order) and the non-capability branch of dispatch_task: permission → HOLD permission_denied; dependency → HOLD environment_dependency_missing; unknown → HOLD unclassified_failure; transient and format → one same-tier retry per task (shared counter; format appends the existing reminder, transient reuses the task text), and a second one HOLDs as transient_environment_failure_persisted / format_failure_persisted; capability keeps the existing strict and escalation logic unchanged. Keep the dispatch_uncertain HOLD, the scoped-read and telemetry HOLDs, the audit fields and every other behaviour. Do not run tests and do not create files.

Reviewer brief: check the docstring table row by row, the evaluation order, that
`escalate_route` is reachable only from `capability`, and that the
`dispatch_uncertain` HOLD is unchanged. Evidence available: the diff and the T0
result for the two test files only.

**Credit estimate:** the first R04 run (implement + T0, 3 rollouts) cost 7.47
credits locally. A full implement + T0 + review pass is estimated at about 10–20
local credits. Opening the PR afterwards triggers one Codex cloud review, whose
cost is not separable from the account total (see R03): UNKNOWN.

## 3. No-credit preparation for the other units

### R06 — VS Code native routing and usage acceptance gaps

1. No route hook in VS Code, so the framework cannot choose the model. The best
   possible result is "native choice verified" (see
   `o300-batch2-r06-vscode-run-guide.md`).
2. The router table for `vscode` holds only `deterministic`. Real profiles come
   only from an operator's `--vscode-profile TIER=MODEL`, so the T2 reference is
   borrowed from the Copilot CLI table.
3. Native chat: only the main request's `resolvedModel` is verified. Sub-agent
   models are host records. `runSubagent` takes no effort parameter.
4. Agent Host: `verify_vscode_session_telemetry` needs a
   `session-envelope.json` from the VS Code session-start hook for that folder.
   Without it the result is `EVIDENCE UNVERIFIED`.
5. Usage: native chat gives credits for each request, and Agent Host gives AIU
   for each model through `usage_record`. Neither gives USD, so cost stays in
   platform units. They cannot be added to Codex credits.
6. Interactive sub-agent sessions: verified n=1 after #478. Copilot CLI
   sub-agent attribution remains unverified (capability matrix, gap 9).

### R07 — Claude route hook in Bookstore-Scraper: install scope and acceptance (not installed)

Facts (read-only): `model_select_hooks verify --repo wt-book` → `NOT_INSTALLED`.
Bookstore's framework pin `4a0f4089` (2026-11-22) does **not** contain
`runtime_hooks/adapters/claude_code/model_route_hint.py`. Bookstore's tracked
`.claude/settings.json` has only a `Stop` hook, whose command points at
`D:/Bookstore-Scraper/...`, a path that does not exist on this machine.

Scope, if the owner approves (a consumer settings change and a consumer commit):

1. Bump Bookstore's framework pin to a main that contains the hook. This is a
   consumer upgrade with its own checks (F-7 path; AGENTS.md is now 22,315 bytes,
   under the 32,768 Codex limit).
2. `python -m governance_tools.model_select_hooks install --repo <Bookstore>
   --framework-root <Bookstore>/.ai-governance-framework`. This adds one
   `UserPromptSubmit` group with a project-relative command and leaves the
   `Stop` hook untouched. The stale `D:/` Stop path is a separate decision.
3. Do not touch user-level `~/.claude/settings.json`.

Acceptance:

1. `model_select_hooks verify` → `CORRECTLY_INSTALLED`, `script_present: true`.
2. One zero-hint Bookstore prompt in Claude Code (a real work item, no model
   named). The transcript shows the hook's `[Model Select]` context.
3. The work goes to a sub-agent with the routed profile.
   `model_select_verify_claude` shows the sub-agent's model, `reconciled: true`.
4. A follow-up such as "continue" gets no hint (the fallback suppresses it).
5. Uses Claude only, no Codex credits. Any trust prompt is the owner's.

### R08 — timeout and T0 failure records (existing evidence only)

| Unit | Stage | Record | Cause | Verdict |
|---|---|---|---|---|
| s9b run-1/-2 (#487) | implement | `dispatch_uncertain`, native dispatch timed out | provider stream stalled before the completion event | root cause; fixed in Wave C |
| c1 | T0 | 1 failed / 12 passed: `test_bounded_codex_timeout_with_confirmed_tree_stop_raises_plain_timeout` | test depended on real `taskkill` inside the sandbox | test defect, made deterministic |
| b1 run-3 | T0 | `ERROR tests/test_snapshot_workflow_bash_lookup.py`, `No module named 'yaml'` | T0 runs `python -I`, so the user-site `yaml` is invisible | **environment false-HOLD**, open |
| r4 | T0 | 2 failed / 732 passed: the two tests that pinned the old escalation | expected red after a behaviour change | correct HOLD |

After the Wave C fix: no `dispatch_timeout_retry` record and no uncertain
dispatch in c2–c5, b2, r4. Recovery is implemented but has not run natively.

The T0 isolated-mode gap affects consumers whose test dependencies live in user
site-packages. Options, each a policy change for the owner: run T0 with the
consumer's declared interpreter or venv, or let a consumer declare that T0 may
see site-packages. Until then, consumer T0 results that report `No module named`
are environment HOLDs, not product failures. With R04 they would classify as
`dependency`.

### R09 — Bookstore real consumer work and closeout prerequisites

Undone real product work (open Draft PRs, last updated 2026-10-14…10-28):
#55, #56, #57 (C4.2e1–e3 publication/ISBN validation gates); #58, #59
(selection evidence, 雙美 drafts); #66, #67, #68, #70 (windmill series source
observation and fixes). #87/#88 are test infrastructure, not product outcomes.

Closeout prerequisites:

1. #299 (OPEN): the first ownership adoption fails with
   `AMBIGUOUS_LEGACY_STATE`. Tracked `artifacts/session-closeout.txt` is from
   2026-10-11 (`f06cc092`), and no `artifacts/runtime/` is tracked. Legacy state
   inventory, hashes and session relationships are still not established.
2. The `Stop` hook path points at `D:/Bookstore-Scraper`, so closeout cannot
   fire on this machine.
3. The framework pin `4a0f4089` is older than the closeout and route-hook work
   now on main.
4. Claude closeout on this platform is still governed by the existing rule
   (`manage_agent_closeout print-manual`); `NOT PERSISTED`/`UNKNOWN` must be
   reported as such.

### R10 — frozen A/B comparison conditions (for the #334 six metrics)

Frozen now. Running needs the owner's exact scope and budget, as #334 D334-S6
already requires:

- Metrics: the six #334 evaluation metrics (end-to-end time and human wait;
  token/tool/CI cost; human confirmations and why; first-pass rate, repair
  rounds and regressions; violation catch and false-catch; evidence completeness
  and rule maintenance cost).
- Pair: A = Batch 1 flow (controller-driven per unit, single PRs). B = Batch 2
  flow (Common Flow + batch integration + `--merge-check`). Same consumer,
  Bookstore-Scraper at a frozen base SHA. Same task list, fixed in advance:
  2–3 of the Draft-PR product items above, one factor changed at a time. Same
  models and efforts, same platform versions (record VS Code, Copilot CLI, agy,
  Codex CLI).
- Oracle: the consumer's own full `tests` suite plus the item's acceptance
  checks, frozen before the run. A positive control (a known-good item) and a
  negative control (an item touching auth, data deletion or schema must keep its
  escalation and authorization).
- Cost: report the three parts (confirmed / unattributed / UNKNOWN) separately
  for each provider. No cross-provider sum. N = 1 is a signal, not a stable
  saving. Stop at the cap or at any safety regression.
- The verdict is one of `ADOPT / REVISE / REJECT / INSUFFICIENT`. An
  unattributed remainder forces `INSUFFICIENT` for any net-benefit claim.

### R11 — formal acceptance gaps

- #401 R2: NOT ACCEPTED. Positive n=1 on Codex, Copilot CLI and Claude Code
  (framework task, not a consumer task). Antigravity: format failure (R04 is the
  fix, then one rerun, R05). VS Code: not run (R06). The four-platform consumer
  zero-hint run is missing everywhere.
- G4 samples: 2 of the 3–5 needed (#87, #88), both test infrastructure. No
  product-outcome sample yet.
- Cost: see R03. Every benefit claim is `INSUFFICIENT` while ≈ 926 credits are
  unattributed.

### R12 — #426 start gaps (stays on hold)

The #426 start checklist has three unchecked items: (1) #401 four-platform
real-consumer zero-hint dispatch with verified models, outcome, and
escalation/HOLD — not met; (2) #334 comparable benefit acceptance, with unknown
cost never counted as zero — not met (R03 gap, R10 not run); (3) owner
confirmation and a separate read-only authorization — not given. Nothing here
starts #426.

## 4. Decisions only the owner can make

1. **Budget:** release credits for the R04 re-fix (estimate 10–20 local credits
   plus one PR review of UNKNOWN cost)? And check the account usage page for the
   ≈ 926 unattributed credits.
2. **R04 policy:** approve the classification table in §2 (permission and
   dependency HOLD at once, transient and format get one shared retry, unknown
   HOLDs, only an explicit capability rejection escalates).
3. **VS Code native run:** run the two steps in `o300-batch2-r06-vscode-run-guide.md`
   yourself (about 10 minutes, no Codex credits).
4. **Bookstore hook setup:** approve the R07 scope (framework pin bump, route
   hook install, and whether to fix the stale `D:/` Stop hook path).
5. **Opening the two PRs:** framework R04 (after the re-fix) and Bookstore batch
   `79e8b8ed`. Each triggers one Codex cloud review.

## 5. Implementation (owner resumed Codex, 2026-12-10)

- Spec tests first: `tests/test_model_select_same_tier_reask.py` rewritten to the §2 classification (commit before the fix).
- Codex unit `r4b` through Common Flow + Model Select: implement COMPLETED, T0 COMPLETED (42/42 spec tests). The independent reviewer stopped at BLOCKED: the bounded evidence excerpt did not show the whole dispatch loop. That is a limit on what evidence the reviewer got, not a defect finding. Claude checked the full loop by hand: one `same_tier_retries` counter and a single `escalate_route` call, reachable only when `failure_class == "capability"` or the route is deterministic T0 (where escalation is a tier-limit HOLD, never a model call).
- Integration found one gap that the spec did not cover. A deterministic T0 route (no model) that exits non-zero was classified `unknown` and HOLDed. That broke Common Flow's product-test repair loop, which expects FAILED: 4 orchestrator and session-end test files failed, while all of them pass on clean main. Fix: deterministic routes keep the terminal-tier path. Their exit status is the product verdict. Pinned by `test_deterministic_t0_failure_keeps_product_verdict`.
- Old tests in `tests/test_model_select_dispatch.py` were changed to match the contract:
  - Escalation-mechanics tests now use explicit capability rejections, and every original assertion is kept.
  - Fail-closed tests now expect HOLD with the specific reason instead of FAILED.
  - No test was deleted.
- Follow-up, not done: a deterministic T0 run that fails with `ModuleNotFoundError` (the b1-3 `python -I` case in R08) is still reported as a product FAILED. Telling that apart from a real product import failure needs its own evidence rule.
- Cost: the r4b local Codex cost is UNKNOWN. No balance sample was taken after the run. The balance sample at the run's start was 29022.59.
