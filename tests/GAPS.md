# Test Gap Records

Records required by `governance/TESTING.md` section 8: a meaningful test that
cannot be written today must carry its reason, its risk, and the condition that
closes it. A gap without a REMEDIATION condition is hidden technical debt by
that section's own definition.

Section 8 allows these to live either in `TESTING.md` itself or in this file.
This file is the chosen location, so that recording a gap does not require
editing a canonical governance document, and so an implementer reading the
tests encounters them.

A gap record is not an exemption. It states what is not covered so that a later
reader does not mistake passing tests for proof the behaviour is safe.

---

## governance_tools/experiment_budget_guard.py

Delivered as D3 tranche 1 (PR #393, merged at `fbb95590`). The module is a
library with no call sites; these four gaps are why "the tests pass" does not
mean the model-experiment budget-control gap is closed.

The [Track D execution report in issue #334](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7253473126)
reports that an accidental script import reran two Copilot CLI tasks, consuming
six premium requests against the planned four. The original script and provider
billing evidence have yet to be independently verified. The reproduction below
covers overlapping calls in the guard.

```text
GAP: ExperimentBudgetGuard.run_guarded accounting for a charged-then-failed call
REASON: fn() runs outside the accounting try block, because a callable that
  charged and then raised cannot be distinguished from one that never charged
  without provider-side cost data.
RISK: a call that charges and then raises leaves no recorded spend, call count,
  or audit event, so another call can be admitted. In a local simulation, two
  attempts that raised against a cap of 1.0 left call_count 0,
  unknown_spend_calls 0, exhausted False, and zero audit events. The exception
  path is separate from the post-return accounting failure fixed in 472e4c71.
  The proposed wiring target, skill_evaluation_lite_live.py model_call, raises
  on a 600-second subprocess timeout. Such a timeout can occur after provider
  usage. The simulation and the timeout path establish no actual provider
  charges or frequency of charged failures.
REMEDIATION: closed when a per-call cost signal from the provider, or an
  explicit audited reconcile operation, lets a call that fails be accounted
  for if it incurred a charge. MUST BE RESOLVED BEFORE ANY WIRING SLICE.
```

```text
GAP: ExperimentBudgetGuard max_usd enforcement
REASON: nothing in governance_tools measures dollars or premium requests. With
  no cost source there is no extractor to write, so run_guarded falls back to
  recording the caller's estimates as actuals.
RISK: a max_usd cap is enforced against numbers the caller invented, and a
  persisted snapshot's spent_usd reads as measurement rather than as an echo of
  an estimate. A reviewer treating that figure as evidence of real spend would
  be wrong, and nothing in the artifact says so.
REMEDIATION: closed when a real per-call cost source exists and an extractor
  reads it. A runner can count its own model_call invocations. Provider billing
  units and USD spend require provider evidence.
```

```text
GAP: ExperimentBudgetGuard integration evidence
REASON: the guard has no call sites, so there is no entrypoint to drive. TESTING.md
  section 6.3 is explicit that two passing unit tests are not integration evidence.
RISK: 74 unit tests cover the guard's own logic, but nothing shows that a real
  runner refuses the (N+1)th call, that a cap reaches the guard from the command
  line, or that a snapshot is persisted beside the run's artifacts. A reader can
  mistake the unit-test count for working budget control.
REMEDIATION: closed when a runner is wired, with one integration test per wired
  runner that drives the real entrypoint with a stubbed model_call and asserts
  the (N+1)th call never executes. Mandatory at that point, not optional.
```

```text
GAP: ExperimentBudgetGuard concurrent callers
REASON: the module disclaims synchronisation by design and reserves nothing at
  check time; no concurrent or async experiment runner exists in this repository
  to write an integration test against.
RISK: check_before_call reserves nothing. Its decision can become stale before
  record_spend because fn() runs between the check and accounting. On Windows
  with CPython 3.12, eight threads each passed the check against a
  max_premium_requests cap of 1.0 while a 50ms stub stood in for the request.
  An independent check held the same eight stubs at a barrier until all had
  entered fn(). Neither run contacted a provider. In the barrier check, spend
  was 0 before release and 8.0 after accounting, eight times the configured cap.
  A subsequent ninth call was blocked. The observed factor depends on how many
  calls overlap and how much each records.
REMEDIATION: closed when either admission atomically reserves an estimate and
  settles it on completion, or explicit locking serializes the check, call,
  and accounting for the same budget, together with a concurrent integration
  test. Until then the guard is for sequential runners.
```
