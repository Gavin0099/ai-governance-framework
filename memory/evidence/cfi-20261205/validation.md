# CFI isolated candidate validation

Base commit `77923ddc7b58d8ca2de370575b0cbbd9bfea50cb`.

## Prior closeout batch

The broad local run of `tests/test_prepare_closeout_candidate.py` and
`tests/test_agent_closeout_receipt.py` completed with 144 passing cases and
two failures. Both failing child processes reached the 30-second fixture
timeout.

| Case | Original batch | Focused rerun |
| --- | --- | --- |
| `test_other_session_cannot_replace_prepared_owner` | Timeout | Pass |
| `test_partial_write_retains_hold_and_retry_appends[candidate]` | Timeout | Pass |

The focused rerun reported 2 passing cases. The original batch remains
144 passed and 2 timed out. The rerun supplies separate evidence.

## Native host

The Codex native read-only probe reported that the app runtime provisioning
service was unavailable and refused the helper fallback. Git did not start
through that probe. CFI delivery keeps the model launch downstream of the
native T0 probe and the exact-HEAD check.

## Current candidate

The combined local Packet, native transport, foreground delivery,
Orchestrator status, and instruction projection suites reported 138 passing
cases and one skipped Windows symlink fixture. The separate Packet and
Memory Delivery run reported 143 passing cases and one skipped fixture.

The product-flow fixture uses the actual Packet compiler, Git patch
application, pytest, Run State, and canonical Memory Delivery. Native
launches and native worker replies are fixtures. The independent local
review reproduced rejection of replay when any completed implementation,
test, or review receipt was modified.

The hosted end-to-end run and exact-HEAD CI remain pending.

## Candidate freeze and preflight

The first frozen candidate was recorded as
`978716017c41a08964c92402f227c640c53bdacdcfcbb3b0a406841d1e2d6dba`.
Its first full local run stopped during collection because `tuf` was absent
from the host interpreter. The separate regression environment was populated
from the existing `requirements.txt`; the original collection log is retained.

Independent review reproduced a Git-normalized patch with different on-disk
bytes, Git commands running local filter or fsmonitor programs during status,
and a Codex lifecycle preview accepting invalid configuration. Corrections
bind scoped file bytes, suppress filesystem monitor callbacks and reject
applicable external filters, and validate Codex configuration before the
explicit hook installer writes shared files. Focused checks passed.

The native Codex T0 probe still returned exit 1 with the application runtime
provisioning service unavailable. Git did not start and no model was launched.
The native delivery entry supports one implementation per revision and a
repair lane after verified review feedback. A failed product test stops that
branch. The generic dependency scheduler's parallel fixture does not qualify
parallel native implementation in one delivery Packet.

A separate correction check reproduced raw-byte drift in a tracked oracle
test despite identical normalized Git state. The controller now rechecks
the approved test blobs at entry and binds test-file bytes to the candidate
through testing, review and replay without adding test files to the writable
scope. The earlier Windows regression attempt was stopped after that
candidate was superseded. The archive and partial log are retained.

## Full-regression fixture compatibility

The first Ubuntu run reported 21 Claude checkpoint fixture failures because
it archived the base HEAD and overlaid the candidate lifecycle without its
current shared binding dependency. The fixture now overlays both files.
The corrected module passed all 21 tests in a separate scoped run.

The Codex closeout fixture also required a locally installed native Codex
schema probe even though it uses no model or native launcher. The fixture
now provides a controlled SessionStart-capable host response and runs the
actual installer and lifecycle. The install gate remains unchanged.

Onboarding smoke tests require a clean framework Git source. Full local
validation therefore uses a disposable Ubuntu checkout with a synthetic
test commit of the archived candidate. That commit is local to the fixture
and does not change the actual delivery branch or constitute hosted CI.

The clean Linux diagnostic reproduced a T0 launcher bug. Resolving the
virtual environment's Python symlink selected the base interpreter, which
had no pytest. The controller uses the actual running interpreter path
without dereferencing the final symlink. All 14 controller tests passed
in the Linux/Python 3.11 targeted rerun. The clean preflight also passed
the four Claude, Codex, and external onboarding reports before the older
snapshot was superseded.

## CFI-10A final local regression

Frozen file manifest SHA-256: `03355411be8777a811ea34d839e2014aa6ce5b5e0355759c0cb570eca4edb09c`. All 38 source and evidence files matched the archive before recording these results.

The full Ubuntu/Python 3.11.18 default suite passed in the disposable clean checkout `e4d9b9944491072563a603f731e7b6df04feadb2`: 11692 passed, 174 skipped, 33 deselected, 1 warning in 827.90s (0:13:47). The test commit is local to that fixture. The delivery worktree is still based on `77923ddc7b58d8ca2de370575b0cbbd9bfea50cb` with an unstaged candidate.

The Windows Node 22 and PowerShell complement reported 53 passed in 294.71s (0:04:54). Ubuntu skips and the live integration deselections remain recorded in the original logs.

The earlier Ubuntu working-tree run completed with 11,664 passes, 28 failures, 174 skips and 33 deselections. That run used the mixed Claude fixture, a host-dependent Codex fixture, a dirty framework root for onboarding smoke, and the old Linux T0 Python launcher. The clean corrected result is a separate full run.

Artifacts are in `E:/BackUp/CodexScratch/cfi-freeze-20261205/03355411be8777a8`. Hosted exact-HEAD CI and native Agent qualification remain pending.


## CFI-05B and CFI-06C final local candidate

Candidate manifest SHA-256: `7e5a1781c8be58f028371cf136c6b9bf5c909deaeba0658154b63d4b168fdd97`. All 40 archived file hashes
matched the working tree before appending this result. The previous
`03355411be8777a8` archive and all of its receipts remain intact.

CFI-05B exercises two read-only implementation workers at the same time, with
verified scopes and a common base. The Controller tests the joined patch after
checking predicted versus actual file bytes and executable bits. A held
worker leaves an independent sibling's proposal intact. Worktree drift before
or during the join holds the result before product tests. The worker transport
in the isolation test is a fixture.

CFI-06C uses the original tracked pytest oracle and allows one repair after a
qualified product assertion failure. The original failed test and blocked
review remain visible. A passing exact retest opens the independent review.
Runner, sandbox, permission, dependency wait, and ambiguous results hold.

Independent local review requested changes for assertion-wrapped environment
failures, join-window drift, and rereading the approved Task Packet. The
reviewer confirmed the fixes on the final working bytes, with three actual
Git/pytest regressions and 25 classifier cases passing in targeted reruns.
The combined Ubuntu focus reported 209 passes.

- Ubuntu/Python 3.11.18 default suite: 11753 passed, 174 skipped, 33 deselected, 1 warning in 791.26s (0:13:11).
- Windows platform complement and scoped delivery: 62 passed, 1 skipped in 495.27s (0:08:15).
- Disposable clean validation commit: `8cd3c626f0b29fb93245311e3ee5cb3f58bcf2ad`.
- The superseded `022a6a4de6e1269e` regression was stopped after the candidate
  changed. Its exit 143 and partial log are retained.
- Native Codex still lacks a healthy authorized carrier. The prior provisioning
  failure remains the exact-carrier evidence. No additional model retry ran.
- The delivery branch remains based on `77923ddc7b58d8ca2de370575b0cbbd9bfea50cb`
  with an unstaged candidate. H5 remains OPEN and #426 remains DEFERRED.

```yaml
mode: VALIDATION
mode_source: validation_command
task: CFI-05B and CFI-06C
task_authority: user_request
scope:
  - parallel implementation proposals and exact integration
  - single test-triggered correction through the existing repair lane
done:
  - candidate implementations and local integration validated
  - independent review findings verified closed for frozen working bytes
claim_ceiling:
  - local fixture validation against frozen candidate bytes
not_claimed:
  - authorized healthy native full flow
  - hosted GitHub CI or formal delivery exact-HEAD
  - commit, push, merge, H5 closure, or Consumer cost certification
evidence_refs:
  - artifact: "E:/BackUp/CodexScratch/cfi-freeze-20261205/7e5a1781c8be58f0/ubuntu-python311-clean-regression.log"
    result: PASS
  - artifact: "E:/BackUp/CodexScratch/cfi-freeze-20261205/7e5a1781c8be58f0/windows-complement-and-05b-06c.log"
    result: PASS
  - artifact: "E:/BackUp/CodexScratch/cfi-freeze-20261205/7e5a1781c8be58f0/candidate.zip"
    result: PASS
risk:
  - partial flow acceptance pending healthy native Codex and release authorization
next_action: resume native acceptance when an authorized carrier passes T0
```
