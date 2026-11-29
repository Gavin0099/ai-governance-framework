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

```text
GAP: ExperimentBudgetGuard.run_guarded accounting for a charged-then-failed call
REASON: fn() runs outside the accounting try block, because a callable that
  charged and then raised cannot be distinguished from one that never charged
  without provider-side cost data. Exhausting the guard on every transient
  failure would make a long experiment unusable: one network blip would end the
  run. So the honest options are both wrong without a cost signal, and the
  module documents the current behaviour rather than guessing.
RISK: a paid call that charges and then raises is accounted for as nothing - no
  spend, no call count, no audit event - and the next call is admitted. Measured
  on an isolated copy: two paid attempts against a cap of 1.0 left
  call_count 0, unknown_spend_calls 0, exhausted False and zero audit events.
  This is the same money-loss shape as the fail-open defect fixed at `472e4c71`,
  reached by a different trigger. It is reachable in the recommended wiring
  target: skill_evaluation_lite_live.py model_call sets a 600-second timeout
  whose expiry raises after tokens have been consumed, which makes a timed-out
  run the most likely paid-then-failed event in the exact function the review
  recommended wiring.
REMEDIATION: closed when a per-call cost signal from the provider, or an
  explicit audited reconcile operation, lets a completed-but-failed call be
  accounted for. MUST BE RESOLVED BEFORE ANY WIRING SLICE: wiring the guard
  while this is open installs a control with a known money-loss hole on its
  most likely failure route.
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
  reads it. Until then max_premium_requests is the only unit this repository can
  defend, because one model_call is one request by construction.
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
RISK: the window between check_before_call and record_spend spans the entire
  paid call, so concurrent callers each pass the check before any of them
  records. Measured with eight threads against a cap of 1.0, each paid call
  taking 50ms to stand in for a model request: eight paid calls were made and
  the guard afterwards recorded spent 8.0, an eight-fold overrun. The ledger is
  honest after the fact, but the cap constrained nothing. The overrun scales
  with concurrency, so a parallel runner would be limited only by its own
  thread count.
REMEDIATION: closed when either a reservation protocol (deduct the estimate at
  check time and settle on completion) or explicit locking is added, together
  with a concurrent integration test. Until then the guard is only meaningful
  for sequential runners, which is what its module docstring says it is for.
```
