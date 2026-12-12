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
library with no production call sites. Passing library tests do not establish
an enforceable provider spending limit.

The [Track D execution report in issue #334](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7253473126)
reports that an accidental script import reran two Copilot CLI tasks, consuming
six premium requests against the planned four. The original script and provider
billing evidence have yet to be independently verified.

```text
RECOVERY: ExperimentBudgetGuard.run_guarded accounting for a charged-then-failed call
A runner can preserve an attempt across process exit with a stable state_path.
The guard records the attempt before dispatch and refuses new calls until it
has a known disposition. RequestNotSentError requires evidence of a pre-send
failure. RequestSentError or an ambiguous exception retains unknown spend.
A caller-verified SpendReceipt must cover the same attempt and every configured
cost unit before reconcile_spend can reopen any remaining budget. The same
billing line cannot settle two attempts in one budget scope.
The runner still owns verification of billing evidence and selection of the
state file for the entire budget scope. The tests use local stubs.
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
RISK: the library tests cover the guard's own logic, but nothing shows that a real
  runner refuses the (N+1)th call, that a cap reaches the guard from the command
  line, or that a snapshot is persisted beside the run's artifacts. A reader can
  mistake the unit-test count for working budget control.
REMEDIATION: closed when a runner is wired, with one integration test per wired
  runner that drives the real entrypoint with a stubbed model_call and asserts
  the (N+1)th call never executes. Mandatory at that point, not optional.
```

```text
GAP: ExperimentBudgetGuard independently configured callers
REASON: run_guarded serializes admission for one instance or one shared state
  file. Separate state files represent separate budgets. check_before_call
  remains advisory and does not create an in-flight record.
RISK: a runner that independently configures multiple state files for the same
  budget, or uses check_before_call as dispatch authorization, can still admit
  overlapping calls. Before guarded admission was serialized, a local test
  admitted eight overlapping stubs against a premium-request cap of one.
REMEDIATION: require real runners to share a state file for a shared budget and
  drive run_guarded through each runner's integration test. A runner that needs
  multiple in-flight calls under one cap needs explicit spending reservations.
```
