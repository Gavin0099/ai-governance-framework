# G4 Acceleration Mission Batch 1: scale acceptance report (W16), 2026-12-10

**Scope:** the 16 units W01–W16 approved by the owner on 2026-12-10. The work was option A: the controller implements, tests and reviews, opens the PRs, and asks for exact-HEAD merge authorization once for the whole batch.

**What this is not:**
- It is not G4 evidence. M6 is unchanged.
- It is not #401 R2 acceptance.
- It does not change #426 or the H5 freeze.

**Raw data:** the per-run artefacts (packets, Run States, receipts, adv.json, diffs) are kept outside the repo under the controller's mission folder. This report quotes their results.

## Outcome per unit

| Unit | Result | Delivered in | Codex runs | Rework |
|---|---|---|---|---|
| W01 PLAN sync | done | #479 | 0 | 6 inventory-test ranges re-pinned by a difflib line map |
| W02 capability matrix | done | #479 | 0 | none |
| W03 registry consistency | done | #479 | 0 | scope reduced: "Neon High not in REGISTRY" was stale |
| W04 tier accuracy | PR | #481 | 2 | 2 review rounds (T2 widening, anchored readings term) |
| W05 Claude sub-agent verifier | PR | #481 | 1 | 1 wrong test expectation fixed from fixture evidence |
| W06 patch format retry | PR | #481 | 2 | 1 review round (fixed-text retry prompt) |
| W07 cost baseline | done (report) | this file | 0 | none |
| W08 main-agent token sources | done (report) | this file | 0 | none |
| W09 T0 delivery status | PR | #480 | 5 | 5 review rounds, all fail-open cases |
| W10 repeated-read report | PR | #480 | 5 | 3 review rounds |
| W11 AGENTS.md slimming | closed, no change | — | 0 | — |
| W12 rekor `tuf` skip | closed, no change | — | 0 | — |
| W13 #327 / #299 evidence | done (report) | this file | 0 | none |
| W14 multi-packet status | PR | #480 | 1 | 1 review round (duplicate attempts) |
| W15 reviewer answer key | done (report) | this file | 5 review runs | none |
| W16 this report | done | this file | 0 | none |

- **Completion:** 16 of 16 units reached a terminal state. 10 were delivered or reported, 2 closed without change, and 6 are in open PRs waiting for exact-HEAD merge authorization.
- **Loss:** no unit was lost. No unit is blocked.

## Loss and recovery inside Common Flow

The packet ends HOLD, which is terminal. Recovery was always a new packet built at the new test HEAD.

There were 21 Codex implement or review dispatches across W04, W05, W06, W09, W10 and W14, plus 5 W15 review runs:

| Failure | Count | Cause | Recovery in this batch | Fixed by |
|---|---|---|---|---|
| Patch format HOLD | 3 | New-file diff without `new file mode`, and one corrupt hunk | New packet | W06 (one bounded retry) |
| Implementer returned no patch | 3 | Codex believed it could not read tests or create temp files | Packet task text made explicit | Prompt text only |
| Review CHANGES_REQUESTED | 11 | Real defects, mostly fail-open on unknown data | Tests first, then a new packet or a controller fix | Normal review flow |
| Reviewer evidence-contract HOLD | 3 | Reviewer's `inspected_evidence_refs` did not match the supplied evidence | None automatic | Open, see #329 |

- **Native resume** was not observed and is not claimed. After a HOLD, a packet cannot continue.
- **Batch status** is now available from W14: `orchestrator_status --task-packet` can be given more than once. It replaces the hand-kept ledger for *status*. It does not *resume*.

## Cost

- **Codex:** credits balance went from 31,723.17 before the first Batch 1 dispatch to 31,555.24 after the last W15 review. That is about 168 credits across 30 Codex sessions.
  - The weekly window was already at 100%, so all of this ran on credits.
  - The planned "15 weekly points" budget was not consumed, because the weekly window did not reset during the batch.
- **Codex sessions by unit:**

| Unit | W09 | W10 | W06 | W04 | W14 | W05 | W15 |
|---|---|---|---|---|---|---|---|
| Sessions | 9 | 7 | 3 | 3 | 2 | 1 | 5 |

- **Claude (controller):** UNKNOWN per unit. Session-level USD exists, but there is no per-item attribution.
- **W07 baseline** (2026-12-01..09, 62 merged PRs, #411–#478): only a minority of PRs can be linked to Claude or Codex usage at all. Branch-matched Codex rollouts cover 38 PRs. Per-PR USD is UNKNOWN. Unlinkable is reported as UNKNOWN, never 0.
- **W08 main-agent breakdown** (one 1,983-call session):
  - **Fixed context:** about 48% of cache-read is the fixed context floor (about 107k tokens) re-read on every call. Fewer main-agent turns is the largest lever.
  - **Tool output:** tool results entering context are about 12% of cache-read, and Bash output is 10.1% of that.
  - **Status calls:** 164 separate `gh` status calls were made in that session. W09 targets this.

## Rework and review quality

- **Main source of rework:** independent Codex review of Codex implementations. W09 needed four rounds, each finding a new way that missing or unknown CI data could still report green or ready. Every finding became a test before the fix.
- **Controller fixes:** the controller fixed small review findings directly after Codex had done the bulk of the work. The commit messages say which.
- **Final review:** every final candidate was re-reviewed by an independent reviewer outside Common Flow.
  - Accepted: W05, W06, W09, W14 and W10 (`860ec0a3`).
  - W04's last finding was fixed in `6fc226fc`.
- **Not taken:**
  - **W04:** that summing supplied readings needs proof the numbers are given. Summing supplied readings is deterministic by policy.
  - **W09:** that a missing PR head should be ready. Kept fail-closed, and pinned by a test.

## W15: reviewer answer-key test (#329)

- **Reviewer:** the production `review_patch`, given 4 injected single-line defects in the merged #478 change plus a clean control.
- **Detection:** it found all 3 defects the existing 35 tests miss, each as its single P1 with the right mechanism.
- **Evidence contract:** one run (the defect the tests already catch) ended in an evidence-contract HOLD with no verdict.
- **Control:** no false positive. Its 2 findings are real in `main@f8e920c2`, and both are low impact. They are recorded as follow-ups, not fixed here:
  - **Duplicate task call ids:** `_copilot_bound_subagents` collapses duplicate task call IDs.
  - **Unhashable agentId:** `_copilot_event_agent` raises TypeError, not ValueError, on an unhashable agentId.
- **For #329:** the reviewer triggers and is accurate on these cases. Its output fails the evidence contract in about 1 run in 5, and nothing re-asks automatically.

## W11, W12, W13

- **W11 (no change):** about 0.6% of framework `AGENTS.md` is safely removable. About 43% of the file is generated or projected blocks. The owner ruled S1-A NO_FRAMEWORK_CHANGE on 2026-11-27.
- **W12 (no change):** `tuf==7.0.0` is a pinned requirement and a security boundary, and CI installs it. The local collection failure was a missing package, not a defect.
- **W13:** evidence packs for #327 and #299. Both recommend keeping the issue open.
  - **#327:** has an untracked gap. `diagnose_hooks()` has no interpreter-version or missing-Python check.
  - **#299:** Bookstore has not applied #458, and R2 is still OWNED.
  - No issue was closed.

## Owner interventions

There was 1 intervention during the batch: the owner told the controller to use available Codex credits instead of waiting for the weekly reset.

There were no stops for scope, budget, trust structure or a blocked unit.

## Findings for the owner

1. **Codex T3 default.** The Codex T3 default `gpt-6.2-sol/xhigh` is an owner-adopted route whose 2026-12-02 independent qualification review failed. W03 lists it as the only unqualified adopted route.
2. **AGENTS.md wording.** The Memory section's "Update PLAN and memory after phase or milestone transitions" may conflict with Core Rule 4.
3. **Antigravity truncation.** Antigravity truncates `AGENTS.md` at 23,877 bytes (the known #334 risk).
4. **#327 gap.** #327 has the untracked interpreter-readiness gap described above.
5. **Latent `main` defects.** The two low-impact defects that W15 surfaced in `main` (above).
6. **Pre-existing test failures.** 27 tests fail on a clean `main@f8e920c2` checkout on this Windows host, in the same way with or without Batch 1. They are in `test_governance_workflow_contract`, `test_required_memory_obligation`, `test_drift_gate_policy`, `test_hook_memory_policy` and `test_self_smoke_target_isolation`. `test_closeout_completion_integrity` fails with varying parameters.
