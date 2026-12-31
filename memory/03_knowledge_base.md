# Knowledge Base

## Current-State Refresh Note (2026-06-24)

- Current planning authority is `PLAN.md`, not historical direction notes in this knowledge base.
- Sections below preserve reusable knowledge and historical reasoning; when a section names a "planned next step" from an earlier date, treat it as historical unless it is still present in `PLAN.md`.
- As of this refresh, the active repo-local work has moved beyond the older USB-Hub integration direction into Hermes no_agent checklist, scheduler dry-run, artifact write-boundary containment, and structured memory freshness work.
- Claim ceiling: this refresh repairs current-guidance drift only. It does not rewrite historical knowledge, resolve all structured-memory debt, or change runtime/governance behavior.

## Memory And Account Guardrails (2026-04-17)

- Long-term memory path is standardized to `memory/00_long_term.md`.
- Repo root `MEMORY.md` is forbidden; policy is enforced by `tests/test_memory_path_policy.py`.
- Account mapping:
  - GitHub upload account: `Gavin0099`
  - GitLab upload account: `GavinWu`

## Runtime Governance Maturity Snapshot

- The repository now operates as an AI Coding Runtime Governance Framework prototype with a full runtime spine:
  `session_start -> pre_task_check -> post_task_check -> session_end -> memory pipeline`.
- Multi-harness runtime support exists for Claude Code, Codex, and Gemini through native payload normalization, shared events, adapters, and dispatcher routing.
- Rule-pack governance is no longer limited to language packs; it now includes scope, language, framework, platform, and custom categories.
- Proposal-time governance is active. `architecture_impact_estimator.py` and `change_proposal_builder.py` produce structured previews before implementation begins.
- Reviewable change-control artifacts are now part of the governance surface via startup handoff notes, JSON envelopes, `change_control_summary.py`, and `change_control_index.py`.
- The runtime governance loop is real, but interception coverage is not yet fully closed across every developer and agent entrypoint.

## Evidence And Enforcement

- Evidence ingestion currently supports `pytest-text`, `junit-xml`, `sdv-text`, `msbuild-warning-text`, `sarif`, and `wdk-analysis-text`.
- Evidence is not only collected; it already feeds runtime validation through:
  - `failure_completeness_validator.py`
  - `refactor_evidence_validator.py`
  - `public_api_diff_checker.py`
  - `driver_evidence_validator.py`
  - `architecture_drift_checker.py`
- Current enforcement is evidence-aware and boundary-aware, but it is not yet a full semantic policy decision engine.
- Current semantic verification is better described as pattern-based and structure-aware, not AST-based or data-flow-based.

## Domain Extension Seam

- The repository now has an external domain validator seam rather than a fully mature plugin platform.
- `contract.yaml` discovery, external rule roots, validator preflight, and advisory validator execution are already working.
- The first domain vertical slice exists through `examples/usb-hub-contract/`, which validates firmware-specific constraints inside the governance runtime.
- Firmware evidence routing can currently infer interrupt context from explicit fields, `diff_text`, unified diff snippets, changed source files, and file-based `diff_file` inputs.
- This seam is intentionally advisory-first while payload shape and enforcement semantics are still being learned from real domain workflows.
- Multi-domain reviewer artifacts now preserve shared contract context:
  - `contract_source`
  - `contract_name`
  - `contract_domain`
  - `plugin_version`
  - `contract_risk_tier`
- Current built-in domain governance tiers are intentionally small and explicit:
  - `kernel-driver` = `high`
  - `firmware` = `medium`

## Boundary To Protect

- Packs provide governance context.
- Skills provide behavior guidance.
- Runtime checks and policies make decisions.
- Suggestions remain advisory and must not silently mutate the active contract.
- Governance happens around task/session boundaries; this repository does not aim to intercept AI token-by-token during code generation itself.
- The repository should continue to act as a governance framework, not become a generic AI orchestration OS.

## Positioning

- The repository's rarest asset is the runtime governance lifecycle:
  `AI coding -> governance runtime -> evidence -> artifacts -> reviewer`.
- Rule packs and validators matter, but they derive their value from this runtime governance pipeline rather than replacing it.
- The current system should be described as a governance framework prototype with:
  - a complete runtime governance skeleton
  - an external domain validator seam
  - a first firmware domain vertical slice
- The closest comparison class is not generic prompt frameworks, but AI coding governance systems that combine:
  - repo-aware rules
  - runtime gates
  - reviewer-facing audit surfaces
- The repository's strongest differentiation remains:
  - external domain contracts across separate repos
  - mixed enforcement
  - trust/release/reviewer publication surfaces

## Historical Planned Integration Direction (superseded as current guidance on 2026-06-24)

- Historical note: a prior planned next step was to integrate the framework with `USB-Hub-Firmware-Architecture-Contract` as an external domain extension, not by merging repos.
- The intended seam is `contract.yaml` discovery, with the framework responsible for lifecycle/runtime governance and the firmware repo responsible for domain facts, rule packs, and validators.
- The historical next proof point after USB-Hub was a second domain slice so the abstraction could be validated beyond firmware alone.
- Supersession note: this section is retained as domain-extension knowledge, but it is no longer the current next-step authority. Use `PLAN.md` for current ordered work.

## EDA / IC Python Governance Fit

- Python in IC design is a strong candidate for Way B governance, not because Python syntax is hard, but because project-local context is deep and proprietary.
- The strongest initial fits are:
  - Cocotb or Python-based verification harnesses
  - reference / golden models for DSP, accelerator, or protocol behavior
  - EDA flow automation, log parsing, and script-based validation around internal toolchains
- The main AI failure mode here is likely to be "syntactically correct, contextually dangerous":
  - wrong DUT signal mapping
  - incorrect timing or handshake assumptions
  - fixed-point / pipeline mismatches when translating reference models
  - unsafe assumptions about internal EDA tool versions, paths, or CI rules
- This means an eventual IC-oriented contract should focus on fact capture and evidence routing, not language tutoring.
- A sensible first adoption path would be:
  - keep existing Python verification libraries as Way A assets
  - add contract-driven facts for register maps, signal maps, timing constraints, or internal tool boundaries
  - use post-task validation to check whether generated scripts reference real project facts rather than hallucinated names
- This domain looks suitable, but only if introduced through a narrow slice first rather than a broad "EDA platform" abstraction.

## IC / SoC Domain Expansion Notes

- A second-pass review suggests the highest-value IC governance path should be prioritized by:
  - mistake cost
  - machine-readability difficulty
- Under that lens, the likely order is:
  - `P0`: SoC integration
  - `P1`: RTL design
  - `P2`: IC verification
  - `P3`: CAD automation
- The key positioning correction is important:
  - the framework should not promise to "prevent" complex RTL failures such as CDC bugs
  - in these domains it is often more realistic to act as a risk declarer and reviewer-focusing system
- A likely RTL governance shape would therefore require AI to surface explicit risk declarations, not claim deep automatic understanding of clock-domain behavior.
- A strong concrete candidate for early IC automation is address-map governance:
  - convert XML / spreadsheet specs into machine-readable `address_map.json`
  - validate generated integration outputs against overlap / collision rules
  - this is attractive because the failure cost is high while the validator logic is mostly numeric and interval-based
- If IC adoption starts, the safer structure is still:
  - one `IC-Verification-Contract` or similarly scoped contract first
  - then split into narrower repos only after real workflow pressure appears
- For IC verification specifically, Cocotb-style signal mapping remains one of the best narrow-slice entry points because:
  - the AI blind spot is clear
  - the facts are often already present in structured specs
  - it fits the framework's current contract-first, reviewer-assist model

## Working Agreement

- For this repository, each task should be completed, reviewed, committed, and pushed before starting the next task.
- Task sequencing should favor small, isolated changesets so integration progress remains easy to audit and rollback.

## Exit-Code Masking Anti-Pattern

- Never infer a validator's exit code from `$?` after a pipeline or command
  substitution; that status may belong to `grep`, `head`, or another wrapper.
- For evidence-bearing probes, run the validator directly, capture its status
  immediately, and record stdout/stderr separately if filtering is needed.
- This became a durable regression pattern after repeated false probe claims in
  the Gate 2 preflight work. A structurally valid receipt does not repair a
  masked or misattributed process status.

## Summary-Only Cross-Boundary Evidence Anti-Pattern

- A receipt that restates a model request, adapter log, container result, and
  model response does not independently establish that those stages formed one
  execution chain.
- Cross-boundary rehearsals must preserve durable raw or minimally redacted
  artifacts for every hop, with request/run identifiers and complete hashes
  that bind the stages together. A separately verified container configuration
  cannot substitute for missing model and adapter evidence.
- When secret plaintext must remain unread, bind the stages by full digests and
  record any normalization transformation, such as newline removal, that makes
  two legitimate digests differ.
- Until that binding exists, the safe claim is “reported evidence is consistent
  with the proposed path,” not “the end-to-end path is established.”

## Hook Audit Correlation And Evidence Fail-Closed

- Do not invent a random request id in a pre-tool hook and then correlate the
  post-tool event by command digest. Repeated identical commands make that
  relationship ambiguous. Preserve the harness-provided `tool_use_id` across
  pre, success, and failure events.
- A successful-tool hook does not cover failed executions. Evidence-bearing
  tool channels need the harness's failure event as well as its success event,
  or the transcript silently loses allowed calls that return errors.
- A policy hook may fail closed for execution while its evidence writer fails
  open. Silently swallowing transcript-write errors lets an allowed call run
  without the required audit record. Admission must reject an unwritable audit
  sink before allowing work and mark any post-execution persistence failure as
  an invalid run.
- Audit hashes must identify the same observable bytes. Hashing a structured
  tool-response object cannot be compared directly with an adapter hash of
  stdout unless the extraction and normalization rule is explicit and tested.
- A measurement digest must be computed from the bytes actually emitted across
  the boundary, not from a pre-emission text value. Platform text-mode
  translation can change LF to CRLF after hashing; regression evidence must
  cross a real subprocess pipe and compare captured raw bytes with the logged
  digest. Do not hide this class of failure by folding CRLF in the verifier,
  because that would erase real CR bytes produced upstream.
- Never stream a structured evidence artifact directly to its final path.
  Serialize and validate the complete payload first, write a sibling temporary
  file, and atomically replace the destination. A serialization failure must
  leave no new artifact and must preserve any existing valid artifact.
- A hash-frozen prompt must not cross a locale-dependent text pipeline.
  Validate the raw BOM-free UTF-8 source before launch, use an OS-level binary
  stdin redirect, and compare the first session user message exactly after it
  lands. Trimming BOM or line-ending differences would conceal a real transport
  mutation.
- A stored digest proves fidelity only to the bytes actually submitted. It
  cannot prove that a producer encoded its intended semantic document. Compare
  requested and stored digest/length inside the adapter, then require semantic
  read-back as a separate check and claim.
- Scorer artifacts should be create-once. If a report path can be overwritten
  after success, later uncertainty can silently replace a richer admissible
  result. Bind the one successful report receipt to the final snapshot's digest
  and byte count.
- Claude Code JSONL rows are not necessarily logical assistant-message
  boundaries. Multiple tool-use rows can share one `message.id`; batch analysis
  must group by message id and deduplicate tool-use ids before deciding whether
  one response contained multiple calls.
- In `cmd.exe`, a digit immediately before `>` is a file-descriptor selector.
  Never emit `echo %errorlevel%> file`; save the value and place redirection
  before `echo`, with regressions for zero and multi-digit exit codes.
- A safe channel can still alter treatment quality through ergonomics. When a
  producer removes documentation or changes strategy to reduce encoding burden,
  record that as a common-mode channel effect and require pre-registration /
  owner acceptance rather than treating the transport as neutral.
- Do not assume hook delivery is serial merely because a canary driver is.
  If the real harness can issue parallel tool calls, either carry
  `tool_use_id` into the adapter log and use concurrency-safe append/sequence
  storage, or technically enforce one in-flight call. Ordered-position joins
  and read-increment-write sequence files are not concurrency boundaries.
- Do not describe `.claude/settings.json` as task-local. It is project-scoped
  and can affect every Claude Code session opened in that project. A disposable
  enforcement rehearsal needs its own project root and local project settings,
  plus an admission check showing which settings source is active.
- Audit runs need fresh namespaces on both sides of the join. A new transcript
  path is insufficient if the adapter log, derived sequence/lock files, or
  container name can fall back to a prior run's stable defaults.
- Zero observations cannot satisfy an observational claim. A run with no denied
  calls must report deny enforcement as unanswered, not infer success from the
  absence of leaked terminal events.
- Do not recursively clean an untracked directory after a truncated or
  path-collapsed inventory. Enumerate exact relative filenames, separate known
  generated outputs from unknown/user files, and delete only the explicit
  generated allowlist.

## Current Highest-Value Gaps

- The main cross-repo gap is now real facts intake, not validator execution.
- Workflow interception should focus on practical hook/CI coverage, not IDE-native generation-time control.
- Semantic verification should keep moving from pattern-based checks toward deeper AST/data-flow-aware reasoning only where the value clearly justifies the cost.

## R35 Threshold-Dependency Evidence (2026-05-15)

- A fixed-condition rerun with three planned seeds (`350101`, `350102`, `350103`) produced `3/3` failures.
- Locked parameters: `direction_tolerance=-1.5`, `exploration_floor=0`, `max_latency_delta=10`.
- Interpretable conclusion boundary:
  - `route_status=threshold_dependent_confirmed` is valid.
  - This evidence must not be interpreted as strict mechanism-stable uplift.
- Practical implication:
  - Future upgrade claims require strict-regime evidence that is robust without threshold relaxation.
## Closeout for Copilot Class D ingestion evidence slice with strict semantic boundaries and fixed smoke/test evidence entrypoints.
- Captured: 2026-05-22T09:27:19.505835+00:00
- Approved by: governance-auto
- Risk: low
- Oversight: auto
- Summary: Closeout for Copilot Class D ingestion evidence slice with strict semantic boundaries and fixed smoke/test evidence entrypoints.

## CodeBurn v1.1 baseline complete + Daily Memory Gate v0.1 stabilization (2026-05-22)
- Captured: 2026-05-22T15:31:35.170530+00:00
- Approved by: governance-auto
- Risk: low
- Oversight: auto
- Summary: CodeBurn v1.1 baseline complete + Daily Memory Gate v0.1 stabilization (2026-05-22)

## Runtime Enforcement Attachment v0.1 + External Fleet Governance CI (2026-05-23)
- Captured: 2026-05-24T03:45:42.429082+00:00
- Approved by: governance-auto
- Risk: low
- Oversight: auto
- Summary: Runtime Enforcement Attachment v0.1 + External Fleet Governance CI (2026-05-23)


## A relative project root can make memory_record write outside memory_root (2026-08-13)

**Symptom.** An unexplained `docs/governance/memory/2026-08-13.md` appeared in the
worktree containing a `governance_tools.memory_record` session_end entry
(`FAIL_CLOSED_CLOSEOUT_MISSING`, anchored to `100c6c34`). It was untracked and
not gitignored, so it surfaced as unexplained dirty state during review.

**Mechanism.** A hook or memory writer invoked with an omitted or relative
`--project-root` resolves that root against the current working directory. Run
from anywhere other than the repository root, it will create a second `memory/`
tree at that location.

**What was observed, and what was inferred.** Observed: a convenience command of
the form `cd docs/governance && sha256sum <file>` ran earlier in the same
session, and the misplaced file appeared under `docs/governance/`. Inferred: that
the writer resolved its root against that directory. No retained command
transcript proves the causal link — the observation is consistent with this
mechanism, which is not the same as demonstrating it.

**Why it matters.** `AGENT.md` declares `memory_root: memory/` and
`operational_records_must_stay_under_memory_root: true`. A record written outside
that root is not cross-agent memory authority, is invisible to the memory
authority guard's expected paths, and shows up to a reviewer as unexplained
untracked state next to governance documents.

**Avoidance.** Pass an **absolute, canonical** repository root to any memory
writer. `--project-root .` is not a fix — it is the default, and it resolves
against whatever cwd happens to be current. Resolve the root first and pass the
result:

```bash
python -m governance_tools.memory_record --project-root "$(git rev-parse --show-toplevel)" ...
```

Independently, do not `cd` for convenience in agent shell calls — pass paths to
the command instead, `sha256sum docs/governance/x.md` rather than
`cd docs/governance && sha256sum x.md`. If a `cd` is unavoidable, restore the
repository root in the same command. The second habit reduces exposure; only the
first removes the dependency on cwd.

**Detection.** `git status --untracked-files=all` will show a `memory/` directory
somewhere other than the repository root. Treat any `**/memory/` path outside the
root as misplaced, not as new state. This detection is bounded: it only finds
misplaced directories that are still **inside** the current repository. A writer
invoked from outside the repository writes somewhere Git never looks, and leaves
no signal in `git status` at all.

**Related.** This is the same failure family as the `memory_record` commit-anchor
lesson: the writer infers context from ambient state, so ambient state must be
controlled explicitly rather than assumed.

## One stale PLAN.md date fails four CI checks (2026-08-14)

**Pattern.** `PLAN.md` carries an explicit `> **最後更新**: <date>` field. Once it
is more than 14 days old, `governance_tools.plan_freshness` reports `CRITICAL`.

**Blast radius.** That single fact failed four checks on PR #65:

- `PLAN.md Freshness` — directly;
- `Runtime Governance Enforcement`, `Full Test Suite` and
  `Phase Gate Verification` — indirectly, because the runtime enforcement smoke
  reports `ok=False` when plan freshness is `CRITICAL`, which then propagates
  into `session_start_ok` and `dispatch_ok`.

The downstream failures surface as ordinary assertion errors
(`assert result["ok"] is True`), so they read like four independent product
defects.

**Diagnosis rule.** When several governance checks fail together and at least
one of them is `PLAN.md Freshness`, look for the shared freshness root cause
first. Confirm with `python -m governance_tools.plan_freshness` and
`python -m governance_tools.runtime_enforcement_smoke --format human` before
investigating any individual failing assertion.

**Confirmation.** The clean paired comparison is `5544f26a` → `70aa833e` on the
same branch: `5544f26a` failed the four checks, `70aa833e` changed exactly one
line — the `最後更新` field, `2026-07-30` → `2026-08-14`, one insertion and one
deletion in `PLAN.md` — and every check recovered. Locally, freshness went to
`0d / FRESH` and the runtime enforcement smoke to `ok=True`.

Do not use `b399cb7f` → `5544f26a` as the comparison. That step added the
reconciliation content and crossed the date threshold at the same time, so it
does not isolate the cause. The direct evidence is the failure output itself,
which names `PLAN.md freshness is CRITICAL` in the smoke's failure list.

**Not a policy claim.** This entry records the observed pattern only. It does not
argue that the fail-closed behaviour is miscalibrated: a defence firing is not
evidence that it is wrong. Any improvement should target error aggregation and
root-cause hinting, not enforcement strength.

## A test can be narrower than the invariant it is named after (2026-08-16)

**Pattern.** Three separate findings in one review cycle were the same defect:
a test whose name stated a general invariant, whose body checked a special case,
and which passed either way.

- `test_no_bound_export_is_invoked_outside_the_guard` walked a hand-written
  tuple of two functions. A third function calling a bound export directly was
  invisible to it, which is exactly what happened.
- A "creates nothing" assertion searched the source for `ntdll.NtCreateFile(`.
  In that module the compliant call shape passes the export to `_guarded` as a
  callable, so that text never appears — for compliant code *or* for a
  violation. The check could not fail.
- An access-mask test asserted that a query failed. The claim being evidenced
  was that it failed with `ERROR_ACCESS_DENIED`; any failure satisfied the
  assertion.

**Why it survives review.** A green test reads as evidence for its own name. The
name is prose, the body is the actual predicate, and nothing forces them to
agree. Coverage tools do not help: these tests execute the code they mention.

**Detection rule.** For any test whose name asserts a universal — *no*, *every*,
*always*, *never* — ask what its body enumerates. If it enumerates a list, the
list is the real scope. Then write the sensitivity case: construct the
violation, in synthetic source if reintroducing it would be unsafe, and assert
the check reports it. A detector that has never been shown to fire is an
assumption.

**Confirmation.** All three were found by an independent reviewer against a diff
whose focused suite was passing 156/156 at the time. Widening them changed no
production behaviour and no test failed as a result — which is itself the point:
they had never been testing what they claimed.

**Related, same cycle.** Removing error masking took three passes: `_anchor`,
then `open_chain`, then both `__exit__` methods, where `return False` only runs
if `close()` returns. After fixing the first two sites the question "what other
exits does this object have" was not asked. When a defect class is found in one
place, enumerate the places it can occur before declaring it fixed.

## Worktree-preexisting is not baseline-preexisting (2026-08-16)

**Pattern.** A test suite showed the same seven failures at the start of a
session and at every checkpoint through it. They were reported as pre-existing
failures, unrelated to the work in hand, in a commit message, in `PLAN.md`, and
in three canonical memory entries. They were not. They were caused by an
unrelated slice that was already dirty in the worktree before the session
began.

**Why the reasoning failed.** "It was failing before I started" answers a
question about *this session*, not about the repository. A failure that predates
your first command can still be caused by uncommitted work sitting next to
yours. Stability across checkpoints looks like independence and is not: the
cause was constant because the dirty file was constant.

**Detection rule.** Before calling any failure pre-existing, compare three
things, not one: the bytes at `HEAD`, the bytes the failing assertion pins
against, and the bytes in the worktree. If `HEAD` matches the pin and the
worktree does not, the failure belongs to whatever changed the worktree.

```
git show HEAD:<path> | sha256sum
git show <pin-commit>:<path> | sha256sum
sha256sum <path>
```

**Confirmation.** Here `HEAD` and `SOURCE_COMMIT`
`204965c94bd843d599986d9f9d0fd552ea053dff` produced identical digests for
`gate3_route_v2.py` and `gate3_route_v2_codex.py`, while the worktree differed
in both. The verifier compares live worktree bytes against the pin, so at clean
`HEAD` these two pin mismatches are absent. No clean-checkout suite run was
performed, so nothing here claims the suite is all green there — the digest
comparison locates the cause, and locating a cause is not observing an outcome.

**Second-order lesson.** The pin itself is the deeper finding. Verifying a
historical candidate against live worktree bytes holds only while the
implementing source never moves, so the first slice to touch those files breaks
it — and every later one will too. That is what the historical materialization
chain exists to fix; until it lands, any slice touching pinned sources is
blocked on it rather than on its own quality.

**Not a licence.** None of this makes repinning a manifest or rewriting pair
evidence acceptable. The consumed pair stays `NON_SUCCESS` and unusable; the
correct response to a broken pin is to defer the slice, not to move the pin.

## A mechanical signal is not the semantic property it resembles (2026-10-23)

**Pattern.** Four claims in one work cycle were the same defect: a true
mechanical fact restated as the stronger property it sits next to. Each
mechanical statement was correct; each inference from it was not.

- A missing session envelope was rejected at the R1 layer as
  `INVALID_OWNER: qualified R1 binding required`, earlier than the expected
  `ENVELOPE_DRIFT`. This was recorded as "stricter behaviour". It was neither
  stricter nor a property: that message is the `schema_version == "1.1"` gate,
  and what the test had actually found was a newly written envelope helper
  emitting a legacy 1.0 envelope. The defect was read as a safeguard.
- A closeout receipt carried `trigger_mode: wrapper`, a member of
  `ALLOWED_TRIGGER_MODES`, and the end-to-end test reached `FINALIZED` /
  `RELEASED`. This was presented as the formal closeout working. A legal trigger
  mode only means the mode is not the rejected `manual_fallback`. It says
  nothing about who asked for the release, and nothing in that path established
  that anyone with authority did.
- Tests blocked by an upstream contract were marked `xfail(strict=True)` and
  described as "the tripwire for the blocker landing". An unexpected pass means
  only that the path became reachable — which can equally mean a guard was
  weakened or removed. It is a signal to re-verify, not evidence of a fix.
- An attestation record's digest was described as making the design a
  "non-repudiation boundary". A digest binds whatever bytes were written. In a
  threat model that already concedes the writer can fabricate those bytes, it
  cannot attribute them to anyone, so the honest claim is tamper-evident
  binding, not non-repudiation.

**Why it survives review.** The mechanical half is verifiable and gets verified,
so the claim arrives with real evidence attached. The semantic half is adjacent,
useful, and never separately checked — nothing in the pipeline distinguishes
"X is true" from "X implies Y". Worse, the stronger wording is the one worth
writing down, so it is what reaches a commit message, a PR body, or a memory
entry, where it is later read as settled.

**Detection rule.** For any sentence of the form "the system rejected / accepted
/ recorded X, therefore <safety, authority, or completion property>", state the
property's actual precondition and ask whether the mechanism establishes it.
Four specific substitutions, each of which failed above:

- a rejection establishes safety only together with side-effect absence — no
  record written, no state transition, no residue a later call can consume;
- an allowed enumeration value establishes that a value is in a set, never that
  a request was authorized;
- a test changing outcome establishes that reachability changed, never that the
  change was correct;
- a digest establishes byte identity, never attribution.

Prefer the weaker sentence in the artifact that will be read later. If both the
mechanical and the semantic claim are wanted, write them as two sentences so the
second can be challenged on its own.

**Confirmation.** Three were caught by the owner across one review cycle and one
by an automated reviewer on a design document; all four were withdrawn in
commit messages. Correcting each instance individually did not prevent the next
one, which is why the class is recorded here rather than only in the four
retractions.

**Related, same cycle.** A predicate was written to require the literal word
"closeout" while `AGENTS.md` defines session end as the user "explicitly asking
to end the session **or** to close out". Matching a keyword instead of the
intent the contract names put two governance documents in conflict and would
have retained ownership for a user who said "end this session" — breaking the
same document's own no-permanent-block property. When a predicate restates a
canonical contract, quote the contract's own alternatives rather than one
phrasing of them.

**Related, earlier.** This is the same shape as "A test can be narrower than the
invariant it is named after (2026-08-16)": prose asserting one thing while the
mechanism checks another, with the green result read as evidence for the prose.

## CANDIDATE / UNREVIEWED: A fixed test clock mixed with wall-clock file mtimes is a time bomb (2026-11-03)
- Root cause: `tests/test_blocking_graduation_check.py` pins `NOW = 2026-08-05` and calls `evaluate(repo, now=NOW)`, but its `_receipts` and `_write_baseline` helpers set fixture mtimes with `time.time() - age_days * 86400`. Ages were measured against the real clock while the tool measured against `NOW`, so as wall time advanced the "120 days old" receipts drifted into the 30-day window before `NOW`. On 2026-11-03 `test_sessions_outside_the_window_do_not_count` began failing (`assert 'met' == 'unevaluable'`) on unmodified main `d28acb9e`, turning Full Test Suite and Phase Gate Verification red on every PR. `_write_baseline(age_days=2)` had the same mix and passed only by accident: the file landed in the future relative to `NOW`, which still read as "inside the window".
- Fix: derive every fixture mtime from the same fixed clock the tool receives, `(NOW - timedelta(days=age_days)).timestamp()`. `governance_tools/blocking_graduation_check.py` already compares mtimes only against the injected `now`; product logic unchanged. Detection rule: when a test pins a clock, grep it for `time.time()`, `datetime.now()` and bare `os.utime`/mtime writes; any of them next to a pinned `now` is a dated failure waiting for its date. Same class as the post-merge audit `session_envelope` red of 2026-10-29.
- Fix commit: d69606290ffebb8d1dd63374a569ca0f51f38630
- Test evidence: `python -X utf8 -B -m pytest -q -p no:cacheprovider --basetemp .tmp_bgc tests/test_blocking_graduation_check.py`: 1 failed / 30 passed on `d28acb9e` on 2026-11-03, 31 passed at the fix commit.
- Daily record: memory/2026-11-03.md (memory_record, commit d69606290ffebb8d1dd63374a569ca0f51f38630)

## CANDIDATE / UNREVIEWED: A rule projected only into consumer templates never reaches the framework's own sessions (2026-11-03)
- Root cause: `governance/AGENT_CORE_RULES.md` (including the Must-record table) was projected only into `governance/agent-contract-template.md` and `governance/copilot-instructions-template.md`, which install into consumers. The framework's own `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md` never carried it, and `tests/test_agent_core_rules_projection.py` checked only the templates, so it stayed green. A read-only audit of 61 work items found 15 of 18 must-record framework PRs without canonical memory; agents reached the rule only if they happened to read SYSTEM_PROMPT / AGENTS.base / AGENT_CORE_RULES, and some kept the work in private or tool-provided memory instead.
- Fix: project the core block into the four root entry files and extend the drift test to them; state in core rule 4 that private or tool-provided agent memory never satisfies these records; keep root `AGENTS.md` inside the Codex 32 KiB project-doc budget (31,695 B CRLF) by condensing Section 7 onto `governance/RESPONSE_ENVELOPE_CONTRACT.md`; sync only the three template-fixed conflicting passages into the root Copilot entry.
- Fix commit: 28803292210d457378eee08b49e36c6ed1d35a49
- Test evidence: clean tree at 28803292, `tests/test_external_repo_onboarding_report.py` + `tests/test_agent_core_rules_projection.py` 37 passed; 19 related test files 365 passed; red check: with the original root files the new projection cases fail. Not claimed: that agents now write memory (behaviour not yet verified).
- Daily record: memory/2026-11-03.md (memory_record, commit 28803292210d457378eee08b49e36c6ed1d35a49)

## CANDIDATE / UNREVIEWED: A file-scope restriction displaced must-record duties (2026-11-03)
- Root cause: core rule 4 said must-record memory/PLAN updates are part of the delivery, but it did not say whether a task limited to named files covers them. In a frozen three-agent test on `main@7debd301`, all three agents (Claude Code, Codex Desktop, VS Code Copilot) had the core rules in context. None wrote `memory/03_knowledge_base.md` or the `memory_record` daily, although all three bug fixes were correct. Claude Code and Codex explicitly cited the prompt's "change only these files" scope as the reason; Copilot gave no reason and asked after DONE whether to run `memory_record`. All three disclosed the gap; none omitted it silently.
- Fix: owner ruling C2-scope. Core rule 4 now states that a task limited to named files still includes these records unless the owner explicitly excludes them. The sentence is projected byte-identical to both templates and the four root entry files, and the ruling is recorded in `docs/proposals/i2-core-rules-20261030.md`.
- Fix commit: 557d41801981e8ab9d7055ef2fd77a9040c541cd
- Test evidence: `tests/test_agent_core_rules_projection.py` 35 passed (new C2-scope assertion); 19 entry-file related test files 400 passed. Not claimed: that agents now write the records (not re-tested).
- Daily record: memory/2026-11-03.md (memory_record, commit 557d41801981e8ab9d7055ef2fd77a9040c541cd)

### Follow-up: Explicit edit limits can exclude required records (2026-11-20)
- Root cause: Rule 4 still left open whether an explicit ban on edits outside named paths excluded a record elsewhere. [PR #282](https://github.com/Gavin0099/ai-governance-framework/pull/282) records the earlier interpretation mismatch at 27cd3a48. The current batch clarifies that an explicit restriction applies when it covers the record.
- Fix: State that an explicit edit ban covering a record excludes that record and requires reporting it as unwritten. Keep the existing default for ordinary task scope and synchronize all six projections.
- Fix commit: 8cd8735a4494857aba8547bf265182c1dd3b3250
- Test evidence: 104 focused projection and instruction-budget tests passed. See [test receipt](../artifacts/evidence/test-results/receipt-282-explicit-edit-boundary-20261120.json). Native agent behavior remains unverified.
- Daily record: memory/2026-11-20.md (memory_record, commit 8cd8735a4494857aba8547bf265182c1dd3b3250)

## CANDIDATE / UNREVIEWED: Consumers kept the legacy Copilot Stop closeout while reporting ready (2026-11-04)
- Root cause: 6f097eb8 retired the framework lifecycle bridge registered on `Stop` in `.github/hooks/ai-governance-vscode.json` and taught `hook_install_validator` to reject it, but readiness excluded hook results by design, F-7 counted install success as hook safety, and the dry-run hook stage looked only at the pre-commit memory markers. Consumers pinned before the fix therefore kept the wiring while reporting ready. Under the Copilot harness `Stop` maps to `agentStop`, so one observed consumer session ran the session-end closeout at each agent turn (11:21 and 11:23 UTC) while `sessionEnd` never fired.
- Fix: readiness adds `copilot_hooks_safe` from the existing validator result and blocks with `migration_required` when the bridge is installed on a non-session-end event; absent hooks still do not block; the human output opens with an `AI Governance Health` summary. F-7 verifies Copilot hooks after install with the target checkout's validator in a subprocess and blocks on a remaining bridge. The dry-run hook stage reports `missing` while the wiring remains.
- Fix commit: db84823846d605af051744677e357abb948d76f1
- Test evidence: 7 new tests in `tests/test_external_repo_readiness.py` and `tests/test_f7_full_update.py`, all 7 failing against the base code; 25 related test files 764 passed, 11 skipped, 3 failed: 2 onboarding-report failures only while the tree was uncommitted (3 passed on the clean tree), 1 `test_hook_memory_policy` git-only push test where `git push` crashes (0xC0000005) and which also fails on the base worktree. Not claimed: the `.claude/settings.json` Stop hooks, the standalone updater apply path, or any consumer migrated.
- Daily record: memory/2026-11-04.md (memory_record, commit db84823846d605af051744677e357abb948d76f1)

## CANDIDATE / UNREVIEWED: Copilot CLI resume rewrote the session envelope (2026-11-05)
- Root cause: Copilot CLI resumes reuse the sessionId and send `sessionStart` with `source: "resume"`. The camelCase (`github-copilot`) path in `runtime_hooks/adapters/copilot/lifecycle.py` called `write_session_envelope` directly, so each resume rewrote the envelope and moved `started_at` to the resume (observed 08:26:01 -> 08:26:37 in a disposable Copilot CLI 1.0.105 probe). The snake_case VS Code paths already preserved an existing identity.
- Fix: the camelCase path uses the same preserving rules as the legacy VS Code envelope (shared `_preserving_envelope`): an existing envelope is kept byte for byte, a resume without one is refused, and an invalid envelope or one owned by another provider is refused without being rewritten. New sessions are written as before.
- Fix commit: ace2002cee57e4da4176c1722704df6fed82dbe8
- Test evidence: 5 new cases in `tests/test_copilot_lifecycle_bridge.py`, all failing against the base code; 8 related test files 275 passed before the extra refusal cases; a real Copilot CLI new -> resume -> resume run left the envelope bytes unchanged. Not claimed: two independent sessions handing off, and the second `sessionEnd` after a resume still re-running closeout and overwriting the earlier closeout artifact.
- Daily record: memory/2026-11-05.md (memory_record, commit ace2002cee57e4da4176c1722704df6fed82dbe8)

## CANDIDATE / UNREVIEWED: Native resume could carry stale state into a governance checkpoint (2026-11-30)
- Root cause: The Claude entry file had no recovery pointer for native resume. The canonical recovery sequence omitted native resume and did not expressly require current-role state and actual memory pressure before the first full Governance Contract.
- Fix: Link the Claude entry to the canonical recovery procedure. Extend canonical recovery and the AGENTS startup pointer to require the confirmed worktree, current role-specific state and PLAN, and measured memory pressure before a full contract or action.
- Fix commit: acfdc888b8c66e822802bdc3bcd8814360a08dff
- Test evidence: 146 focused startup and projection tests passed. Receipt: artifacts/evidence/test-results/receipt-c1-native-context-recovery-focused-20261130.json. The three-CLI loopback probe verified carrier transport. Actual model recovery and transcript isolation were outside its scope.
- Daily record: memory/2026-11-30.md (memory_record, commit acfdc888b8c66e822802bdc3bcd8814360a08dff)

## CANDIDATE / UNREVIEWED: F-7 refreshed the framework SHA while leaving stale release metadata
- Root cause: The submodule updater only compared and wrote adopted_commit, including when already at the target SHA.
- Fix: Refresh adopted_release from the target checkout when its release metadata is readable. Preserve the prior release when metadata is unavailable.
- Fix commit: 57653004065d6046bc2dc6d3a32a1d87a0ea7b25
- Test evidence: PASS: artifacts/evidence/test-results/f7-lock-release-stop-diagnostic-20261116.json -> exit_code=0. 322 passed and 10 skipped.
- Daily record: memory/2026-11-16.md (memory_record, commit 57653004065d6046bc2dc6d3a32a1d87a0ea7b25)

## CANDIDATE / UNREVIEWED: F-7 reported declared Codex Stop adapters as missing
- Root cause: The SessionStart report checked framework-owned Stop commands directly and bypassed the manager that verifies project adapter declarations.
- Fix: Use the manager verification result and report mismatched or conflicting project entries for review.
- Fix commit: 57653004065d6046bc2dc6d3a32a1d87a0ea7b25
- Test evidence: PASS: artifacts/evidence/test-results/f7-lock-release-stop-diagnostic-20261116.json -> exit_code=0. 322 passed and 10 skipped.
- Daily record: memory/2026-11-16.md (memory_record, commit 57653004065d6046bc2dc6d3a32a1d87a0ea7b25)

## CANDIDATE / UNREVIEWED: A supplied pytest report was classified as local execution
- Root cause: The `CHECKS_RUN` classifier treated a standalone reference to a supplied pytest report as a local execution claim. Removing just the supplied-report clause also removed the pytest name needed to resolve a subsequent claim such as “reran the same command.”
- Fix: Recognize only a whole-field reference to explicitly supplied pytest evidence. Send mixed or ambiguous text through the existing parser so real and anaphoric rerun claims continue to require execution evidence.
- Fix commit: f70e41d76ccf11e4cdd8fa025362e6f7fe90417b
- Test evidence: `artifacts/evidence/test-results/c1-r-closeout-20261119.json` records exit code 0 on the fix commit. The linked `artifacts/evidence/test-results/c1-r-closeout-20261119.txt` reports 159 passing tests. The execution-claims and frozen differential suite passed 591 tests on the reviewed implementation.
- Daily record: memory/2026-11-19.md (memory_record, commit f70e41d76ccf11e4cdd8fa025362e6f7fe90417b)

## CANDIDATE / UNREVIEWED: Consumer pre-commit advisory skipped when the selected Python lacked PyYAML
- Status: Superseded by the per-advisory fix below after independent review found the shared precheck hid a runnable memory workflow.
- Root cause: The hook resolved an executable without checking for `yaml`. The memory workflow suppressed stderr and the manual-update advisory emitted a traceback. Both failures were allowed by design.
- Fix: Check the selected interpreter for `yaml` once. A failed import prints one line with `AI_GOVERNANCE_PYTHON` setup guidance and skips both advisories. PLAN freshness retains its separate execution path.
- Fix commit: 87571f2b63a2284f80676c3e5da3f49db7dbbb5a
- Test evidence: `artifacts/evidence/test-results/hook-python-advisory-20261123.json` records exit 0 with three regression cases. The installed-hook replay returned 0 with system Python and the venv for a fresh PLAN, and 1 with system Python for a critically stale PLAN.
- Daily record: memory/2026-11-23.md (memory_record, commit 87571f2b63a2284f80676c3e5da3f49db7dbbb5a)

## CANDIDATE / UNREVIEWED: Shared PyYAML precheck suppressed a runnable memory advisory
- Root cause: One `yaml` import precheck controlled both advisory tools. The memory workflow does not require `yaml`, and the original fixture's artificial import hid the regression.
- Fix: Run each advisory and report its own uncaught missing module. Memory still reports its guard result with system Python, and manual-update reports the missing `yaml` dependency in one line. A critical PLAN still exits 1.
- Fix commit: 0dccebe3fcfd5810f9b8611e3a7715bbe8a7d71b
- Test evidence: `artifacts/evidence/test-results/hook-python-advisory-round2-20261123.json` records exit 0. Its raw log records 79 passing tests across both hook test files. Draft #351 carries the installed-hook output for system Python, the venv, and a critical PLAN.
- Daily record: memory/2026-11-23.md (memory_record, commit 0dccebe3fcfd5810f9b8611e3a7715bbe8a7d71b)

## CANDIDATE / UNREVIEWED: A budget control that admits fail-closed can still account fail-open
- Root cause: `ExperimentBudgetGuard.run_guarded` checked the estimate, called the paid callable, and only then computed and recorded the actual spend. Any failure after the call returned - an extractor raising on an unexpected provider payload, or returning a mapping `record_spend` rejects - propagated with nothing recorded: `spent_usd`, `call_count` and `audit_log` all unchanged. The guard returned to a clean state and admitted the next call. Reproduced at `4c07ffb3`: two real paid calls, 1.8 actual against a cap of 1.0, guard state `spent_usd=0.0`, `call_count=0`, zero audit events, `exhausted=False`. This is the same shape as the recorded "Hook Audit Correlation And Evidence Fail-Closed" entry in this file - admission fails closed while the evidence writer fails open - so the general lesson is that a control is only as strong as its weakest half, and the accounting half is the one that runs after the irreversible act.
- Fix: once the paid callable has completed, any accounting failure goes through `_fail_closed_on_unknown_spend`. The original error still propagates unchanged, but the guard first increments `call_count`, increments a new `unknown_spend_calls` total, appends an `unknown_spend` audit event carrying the error type, and reports `exhausted`, so every later call is refused. An unknown amount cannot be shown to fit under a cap. `_extracted_actual` additionally rejects unexpected keys, so a stray `label` raises a clear `ValueError` instead of a post-payment `TypeError`. `record_spend` called directly keeps rejecting invalid input atomically; only the post-payment path fails closed.
- Fix commit: 472e4c71f412f1e03bc76c33a7a406a233c89797
- Test evidence: PASS: artifacts/evidence/test-results/d3-budget-guard-failclosed-20261129.json -> exit_code=0 (70 tests). The case that had asserted the defect as correct is inverted, and four cases cover the raising extractor, a colliding key, a non-mapping return and snapshot visibility. Four mutations of the new behaviour were each caught: removing the handler (5 failures), neutralising the exhaust flag (5), not counting the paid call (2), dropping the key check (1).
- Daily record: memory/2026-11-29.md (memory_record, commit 472e4c71f412f1e03bc76c33a7a406a233c89797)

## CANDIDATE / UNREVIEWED: Antigravity hook cwd did not identify every workspace
- Root cause: An Antigravity CLI 1.5.20 multi-workspace event reported only the first Git worktree in `cwd`. The adapter validated that directory and supplied its verified memory data to a conversation spanning two worktrees.
- Fix: Resolve every advertised `workspacePaths` entry to its Git worktree and require that all match the installed worktree before creating a session envelope or delivering memory. This protects new framework delivery at `SessionStart`. Existing conversation history can resume without that event.
- Fix commit: fd441f3940e43be09481bbba820999dc491da607
- Test evidence: 148 focused tests passed. The native loopback probe reproduced delivery before the fix and refusal after it. See `artifacts/evidence/test-results/antigravity-a3-workspace-guard-20261129.json` and `docs/status/antigravity-native-stop-and-recovery-2026-11-29.md`.
- Daily record: memory/2026-11-29.md (memory_record, commit fd441f3940e43be09481bbba820999dc491da607)

## CANDIDATE / UNREVIEWED: Tolerating an exception to fix a race narrows what a check can see (2026-11-30)
- Root cause: `tests/test_install_hooks_shell.py::_snapshot` built its dict from `(root, *root.rglob("*"))` and called `path.stat()` on each result. Enumeration and `stat` are two separate moments, so an entry that disappears in between raises. `git commit` spawns a detached `git maintenance run --auto --quiet --detach`, which takes and releases `.git/objects/maintenance.lock` inside the `git init` fixture repository, so the test was racing git itself in a working tree it never writes to. Two tests snapshot the consumer immediately after committing, so two sites were exposed; one lost the race. On 2026-11-30 `Full Test Suite` failed on main at `d184afda` with `FileNotFoundError: .../consumer .../.git/objects/maintenance.lock` during `test_shell_refuses_unexpected_composition_before_any_write[True]`: 1 failed / 9674 passed. `tree(99aab507) == tree(d184afda) == 375c5b4e`, and that identical tree passed with 9675 passed on the pull request head minutes earlier, which is what proves the failure was never caused by content. Detection rule: a helper that enumerates a tree and then stats or reads each entry is a TOCTOU race wherever the tree is live, and inside a Git working tree it is live even when no test writes to it.
- Fix: `_git_init` sets `maintenance.auto=false` and `gc.auto=0` on the throwaway fixture repositories, removing the cause; `maintenance.auto` is the load-bearing half, because git takes the lock before evaluating per-task auto conditions. `_snapshot` additionally tolerates an absent entry, scoped to one condition rather than to an exception class: only `FileNotFoundError` from `os.lstat` counts as absent, and every other failure from either call propagates. **The transferable gotcha is the two ways that scoping was got wrong, in opposite directions.** Catching only `FileNotFoundError` from `stat` dropped a dangling symlink, an entry that is present but unresolvable because `stat` follows the link. Adding an `os.lstat` re-check but catching `OSError` from it dropped an entry whose `lstat` fails for a reason other than absence — unreadable parent directory, path over the Windows length limit, file pending delete — which made that revision **worse than the code it replaced**, since both predecessors surfaced those. Both shapes hide an installer write identically: such a path is absent from the before-snapshot because it did not yet exist and absent from the after-snapshot because it was skipped. So the rule is that tolerance must be scoped to the exact condition that is transient, never to the exception class that happens to signal it — and a post-hoc re-check is itself a trade, because it cannot distinguish "present but unresolvable" from a transient that flaps back, so removing the cause has to stay the primary layer.
- Fix commit: 07dd586d880f70636d8798d01c0a133f4c9fae39
- Test evidence: `python -m pytest tests/test_install_hooks_shell.py -q`: `28 passed in 34.30s` at the fix commit, in `artifacts/evidence/test-results/receipt-flaky-install-hooks-snapshot-race-20261130.json` (`exit_code=0`, `linked_commit=07dd586d`). Five tests, each attributable to exactly one layer or revision by execution against that revision: `test_fixture_repository_disables_background_maintenance` fails when the `_git_init` layer is absent; `test_snapshot_skips_a_path_that_vanishes_before_stat` fails when `_snapshot` has no tolerance; `test_snapshot_surfaces_an_entry_that_exists_but_cannot_be_stated` fails when the tolerance is `FileNotFoundError`-only with no `lstat`; `test_snapshot_surfaces_an_entry_whose_lstat_also_fails` fails when the inner handler is `except OSError`; `test_snapshot_still_detects_a_removed_file` fails on no revision and guards the property the fix could weaken. No earlier revision passes all five. This is not a claim that no other correct implementation exists. `runs=15 failures=0` from the committed probe `artifacts/experiments/flaky-install-hooks-snapshot-race-20261130/repeat_probe.py` is recorded in `artifacts/evidence/test-results/receipt-flaky-install-hooks-repeat-probe-20261130.json`, and is weak evidence by construction: the original failed rarely, and the probe exercises the fixed code, so it is weaker still than 15 pre-fix runs would be. The deterministic reproductions carry the claim.
- Daily record: memory/2026-11-30.md (memory_record, commit 07dd586d880f70636d8798d01c0a133f4c9fae39)

## CANDIDATE / UNREVIEWED: Small future mtimes on freshly written memory files (2026-11-30)
- Root cause: The previous guard treated every negative file age as a future timestamp. On Windows, a file written before the clock was sampled could have an mtime one microsecond ahead of that sample. Both normal and zero-day freshness checks could reject it. PLAN records 7/12 and 9/12 failing runs on two Windows hosts.
- Fix: For required memory files, an mtime up to and including two seconds ahead is accepted and sets `clock_skew_tolerated`. A larger lead blocks with `future_mtime`. The comparison uses the unrounded age for the future-time boundary. The reported age and the existing positive-age expiration check retain their two-decimal-day precision.
- Fix commit: 25c72636d56ef7eb6a04408b69bcff061b424022
- Test evidence: `artifacts/evidence/test-results/receipt-memory-freshness-guard-clock-skew-20261130.json` binds the original fix to a Windows repeat run. Its transcript records 30 passes in 30 runs, with ten tests per run. The observed negative-age count varies between samples. Independent fixed-clock comparison against `c2bf2554` reproduced the prior rejection at +1 microsecond and showed acceptance at exactly +2 seconds on the fix. Both revisions block +2 seconds and 1 microsecond. That last case protects the upper bound.
- Daily record: memory/2026-11-30.md (memory_record, commit 25c72636d56ef7eb6a04408b69bcff061b424022)

## CANDIDATE / UNREVIEWED: Generated adapter directories in the CAP0 inventory (2026-11-30)
- Root cause: Enumerating every child directory of `runtime_hooks/adapters` included Python's generated `__pycache__` after imports, changing the platform count.
- Fix: Discover adapter directories from Python implementation modules and exclude cache entries. A fixture compares clean and warmed trees, then adds a real adapter.
- Fix commit: 748f97a3b06ca266c5d28da05634882d30515fae
- Test evidence: `artifacts/evidence/test-results/receipt-cap0-inventory-regressions-20261130.json`, `test_cache_and_empty_dirs_do_not_count_as_adapters`.
- Daily record: memory/2026-11-30.md (memory_record, commit 748f97a3b06ca266c5d28da05634882d30515fae)

## CANDIDATE / UNREVIEWED: Unrecognized memory-delivery calls looked like empty wiring in CAP0 (2026-11-30)
- Root cause: An empty search for call sites produced a successful inventory with every adapter reported unwired.
- Fix: Inspect direct calls in adapter source and stop with a diagnostic when none can be recognized. A fixture removes all such calls and checks the exit status and absence of a final matrix.
- Fix commit: 748f97a3b06ca266c5d28da05634882d30515fae
- Test evidence: `artifacts/evidence/test-results/receipt-cap0-inventory-regressions-20261130.json`, `test_missing_delivery_calls_fail_instead_of_reporting_empty_wiring`.
- Daily record: memory/2026-11-30.md (memory_record, commit 748f97a3b06ca266c5d28da05634882d30515fae)

## CANDIDATE / UNREVIEWED: Freshness at a file or session boundary (2026-11-30)
- Root cause: Rounding age in days before testing a maximum changed the physical expiry boundary. Gemini could also select an exit that predated its matching start.
- Fix: Share the physical mtime comparison between the guard and delivery. Compare unrounded timestamps, with a two-second future tolerance and a symmetric two-second window for the zero-day case. Validate semantic event times separately and require the exit to follow or equal the bound session start.
- Fix commit: 96c4e23633cefeebaf3b7dc8f1a9d65939fbc00d
- Test evidence: `artifacts/evidence/test-results/batch-a-hook-memory.json` (584 passed, including fixed-clock boundaries and Gemini session recovery).
- Daily record: memory/2026-11-30.md (memory_record, commit 96c4e23633cefeebaf3b7dc8f1a9d65939fbc00d)

## CANDIDATE / UNREVIEWED: Tool callbacks can resemble an Antigravity workspace startup (2026-11-30)
- Root cause: An Antigravity payload can carry a session and workspace but omit the event label. Tool callbacks can share those fields with SessionStart.
- Fix: Reject tool-specific markers and stop-shaped payloads before binding the startup envelope. Accept the documented workspace-only startup shape.
- Fix commit: 250093a99e4932ef3fd78516535a0f526fee838d
- Test evidence: `artifacts/evidence/test-results/batch-a-antigravity-handoff.json` (173 passed). Rejected events create no startup binding.
- Daily record: memory/2026-11-30.md (memory_record, commit 250093a99e4932ef3fd78516535a0f526fee838d)

## CANDIDATE / UNREVIEWED: Moving PLAN line anchors invalidates existing evidence (2026-11-30)
- Root cause: Adding a table row above the sprint inventory moved every downstream line reference. The real-PLAN fidelity tests compared literal evidence ranges and detected the shift.
- Fix: Put the Batch A authorization in the existing Authority row. The previous authority text, new scope and existing downstream source ranges are preserved.
- Fix commit: 265f5872b614c64fd7e50279aedb1069005da225
- Test evidence: `artifacts/evidence/test-results/batch-a-hook-plan-fidelity.json` (93 passed). Five of these tests previously failed with a one-line offset.
- Daily record: memory/2026-11-30.md (memory_record, commit 265f5872b614c64fd7e50279aedb1069005da225)
- Additional binding from PR #409 (the same root cause and PLAN correction):
  - Fix commit: 5101fb8d5fbb1b199a5bd5422746f02a878ac9e3
  - Test evidence: `artifacts/evidence/test-results/batch-a-agent-plan-fidelity.json` (93 passed). Five of these tests previously failed with a one-line offset.
  - Daily record: memory/2026-11-30.md (memory_record, commit 5101fb8d5fbb1b199a5bd5422746f02a878ac9e3)

## CANDIDATE / UNREVIEWED: Packet order can revive an obsolete reviewer approval (2026-11-30)
- Root cause: Review dispatches can be serialized in any order. Reading the last array element allowed an old approval to mask a newer change request.
- Fix: Resolve scoped reviews by event chronology. An unreturned or ambiguous latest review leaves the candidate unapproved. Repeated-failure escalation also requires distinct evidence, and model placeholders leave identity unknown.
- Fix commit: f1c53483ce168f36ff2155e8ede3ccd74b9a9bbb
- Test evidence: `artifacts/evidence/test-results/batch-a-agent-review-fixes.json` (76 passed at the fix commit).
- Daily record: memory/2026-11-30.md (memory_record, commit f1c53483ce168f36ff2155e8ede3ccd74b9a9bbb)

## CANDIDATE / UNREVIEWED: Reviewer report vocabulary rejected by Orchestrator (2026-11-30)
- Root cause: The required Reviewer Report uses `pass`, `changes requested` and `blocked`. The status reader only recognized the internal Review Packet spellings, so even a bound and independently inspected verdict could become unverified.
- Fix: Map both documented vocabularies after checking input type. Preserve the exact target and inspected-evidence checks. A blocked result carries the transcribed reason when available.
- Fix commit: 1fc14c4e3d3d55d1a5c9c054633169e2f015f0c5
- Test evidence: `artifacts/evidence/test-results/batch-a-review-template.json` (87 focused tests). The public CLI tests exercise both forms, malformed values and a mismatch between the reviewer target and the packet.
- Daily record: memory/2026-11-30.md (memory_record, commit 1fc14c4e3d3d55d1a5c9c054633169e2f015f0c5)


## CANDIDATE / UNREVIEWED: Codex uninstall left groups emptied by its own hook removal (2026-12-01)
- Root cause: Removing only the owned hook span left its empty group/event behind, so repeated install/uninstall accumulated empty SessionStart groups.
- Fix: Remove a group/event only when this uninstall empties it, using descending spans without reserializing surviving values. Keep preexisting empty groups and user hooks. Index-based hook trust is separate: moving a surviving hook requires a new owner trust decision; never migrate user trust config to conceal that change.
- Fix commit: c792b84fa4b5253c33002b1e2f09e8715759f59f
- Test evidence: artifacts/evidence/test-results/cap5-empty-groups-red.json (3 failures before the fix); artifacts/evidence/test-results/cap5-affected-adapters-green.json (352 passed); three disposable S6 cycles retain exactly two preexisting empty groups without accumulation. Live trusted consumer bytes and user config remained unchanged.
- Daily record: memory/2026-12-01.md (memory_record, commit c792b84fa4b5253c33002b1e2f09e8715759f59f)


## CANDIDATE / UNREVIEWED: Copilot legacy hook used unsupported PowerShell 5.1 syntax (2026-12-01)
- Root cause: The generated powershell branch used || true, which PowerShell 5.1 rejects before invoking the Python entrypoint.
- Fix: Use ; exit 0 after the entrypoint command, preserving the existing legacy fail-open behavior. This repairs command syntax only and does not install a modern lifecycle bridge or prove native closeout success.
- Fix commit: c792b84fa4b5253c33002b1e2f09e8715759f59f
- Test evidence: artifacts/evidence/test-results/cap5-copilot-powershell-red.json (2 ParserError failures); artifacts/evidence/test-results/cap5-affected-adapters-green.json (352 passed), including actual PowerShell entry markers for entry exit 0 and 7. The post-repair native Copilot recheck still lacked the framework canonical chain.
- Daily record: memory/2026-12-01.md (memory_record, commit c792b84fa4b5253c33002b1e2f09e8715759f59f)

## CANDIDATE / UNREVIEWED: VS Code sessionEnd tests assumed an implicit legacy closeout (2026-12-02)
- Root cause: Six regressions treated an unprepared VS Code lifecycle event as the explicit closeout that validated memory input and accepted record integrity.
- Fix: Assert that the lifecycle event leaves artifacts and memory untouched. Exercise the same validation and replay guards through the explicit closeout entry and keep the standalone CLI lifecycle assertions.
- Fix commit: ba74f7d188486a86f07c21af27d25e94c3cd50b3
- Test evidence: artifacts/evidence/test-results/pr415-vscode-session-end-regressions.json (6 passed).
- Daily record: memory/2026-12-02.md (memory_record, commit ba74f7d188486a86f07c21af27d25e94c3cd50b3)

## CANDIDATE / UNREVIEWED: Shared Copilot sessionEnd can arrive before a usable VS Code envelope (2026-12-02)
- Root cause: The shared camelCase payload was classified as CLI when the framework SessionStart envelope was missing or invalid, even though the runtime record identified VS Code. This let legacy closeout write orphan evidence and block the next R2 preparation.
- Fix: For an unprepared shared event without a recognized framework provider, read the Copilot runtime client and skip legacy writes when it identifies VS Code. The existing prepared checks still authorize any protected closeout.
- Fix commit: b1ac2b7b9660106080965b81ae107c646f2211fb
- Test evidence: artifacts/evidence/test-results/pr415-shared-session-end-runtime-identity.json (4 passed, including the two cases that failed before the fix).
- Daily record: memory/2026-12-02.md (memory_record, commit b1ac2b7b9660106080965b81ae107c646f2211fb)

## CANDIDATE / UNREVIEWED: Budget retry after an unsettled request (2026-12-12)

- Root cause: callable failures skipped settlement, so a timeout could leave an estimated budget available for another request.
- Fix: persist the pending attempt before dispatch, hold ambiguous outcomes, and resume only after attempt-bound billing reconciliation or evidenced pre-send failure.
- Fix commit: 1fbad582e42fc244a03ea94339794aff7640a0f7
- Test evidence: artifacts/evidence/test-results/receipt-o300-budget-recovery.json. Local stubs and process restart passed.
- Daily record: memory/2026-12-12.md (memory_record, commit 1fbad582e42fc244a03ea94339794aff7640a0f7)

## CANDIDATE / UNREVIEWED: Mixed Run State could hide an eligible route (2026-12-12)
- Root cause: multi-packet status prioritized recorded attempts and only checked dependency completion for unattempted routes. Batch selection could hide an independent local route and suggest an ineligible model.
- Fix: apply the dispatcher's route decision and worker capacity in the read-only batch view. When no work can start, retain visible failures and holds and keep outstanding reservations out of the terminal list.
- Fix commit: 63b56c3b5200190305949500604e0dabba3d914f
- Test evidence: artifacts/evidence/test-results/receipt-o300-fallback-progress.json (38 passed).
- Daily record: memory/2026-12-12.md for the same commit.

## CANDIDATE / UNREVIEWED: Codex compaction can bypass the legacy token counter (2026-12-12)
- Root cause: a native compaction usage record advanced the provider thread total without a matching legacy token_count increment. G4 still certified the lower number.
- Fix: bind native cumulative snapshots to their session, reconcile overlapping files, and withhold complete totals when counters, roles, or the expected inventory conflict.
- Fix commit: 453555e31337341b1de02b5371cfbb84de697cfe
- Test evidence: artifacts/evidence/test-results/receipt-o300-g4-native-usage.json (67 passed, 1 external sample skipped); memory/evidence/o300-g4-native-usage/native-replay.json (44 provider responses, 250443 tokens recovered).
- Daily record: memory/2026-12-12.md (memory_record, same fix commit).

## CANDIDATE / UNREVIEWED: Codex subagents share the parent session ID (2026-12-12)
- Root cause: requiring both thread_id and session_id to equal the child rollout ID rejected the child provider totals.
- Fix: bind thread_token_usage to the rollout thread ID, keeping foreign and missing thread IDs ineligible.
- Fix commit: ab54ca10bddc54f34eaaf2d6bc865091fcb15cbe
- Test evidence: artifacts/evidence/test-results/receipt-o300-g4-subagent-usage.json (68 passed, 1 external sample skipped); memory/evidence/o300-g4-native-usage/subagent-replay.json (5 real review turns).
- Daily record: memory/2026-12-12.md (memory_record, same fix commit).

## CANDIDATE / UNREVIEWED: Codex effort mismatch can be accepted

- Root cause: The CLI verified the native model name while reporting requested effort as the route setting. A known effort mismatch followed by a transient process exit could be retried.
- Fix: Read effort from the bound native turn context, retain its evidence, and hold on incompatible or malformed effort before retry. Legacy rollouts without effort still verify model identity only.
- Fix commit: `5dd691ae771e0b16fb301ec4f9899547265fa8f6`
- Test evidence: PASS: artifacts/evidence/test-results/receipt-o300-f16-native-effort.json artifacts/evidence/test-results/receipt-o300-f16-native-effort.txt.gz -> exit_code=0
- Daily record: `memory/2026-12-12.md` (memory_record, commit `5dd691ae771e0b16fb301ec4f9899547265fa8f6`).

## CANDIDATE / UNREVIEWED: Copilot Fusion lost its tier in fixed-model dispatch

- Root cause: The CLI adapter treated the bare Fusion mode as a concrete model. The command omitted the tier and the verifier expected the mode name as the response model.
- Fix: Require the requested Fusion tier in the eligible inventory. Bind it to native session metadata, concrete responses and usage. Hold on missing evidence without another attempt.
- Fix commit: `bd14a90caa687be7c67ce096a1daddf545d84716`
- Test evidence: PASS: artifacts/evidence/test-results/receipt-o300-f16-routing-binding.json artifacts/evidence/test-results/receipt-o300-f16-routing-binding.txt -> exit_code=0
- Daily record: `memory/2026-12-13.md` (memory_record, commit `bd14a90caa687be7c67ce096a1daddf545d84716`).

## CANDIDATE / UNREVIEWED: Shared route hints recommended unavailable or duplicate delegation

- Root cause: The Claude delegation instruction reached agy 1.5.10 subagents without command execution and Copilot sessions with an existing assignment.
- Fix: Keep agy test execution on the authorized main session or T0. Suppress Copilot model recommendations for routed children and explicit assignments. Preserve qualified cross-provider choices.
- Fix commit: `bd14a90caa687be7c67ce096a1daddf545d84716`
- Test evidence: PASS: artifacts/evidence/test-results/receipt-o300-f16-routing-binding.json artifacts/evidence/test-results/receipt-o300-f16-routing-binding.txt -> exit_code=0
- Daily record: `memory/2026-12-13.md` (memory_record, commit `bd14a90caa687be7c67ce096a1daddf545d84716`).

## CANDIDATE / UNREVIEWED: Self-hosted checkout and shared Git hook can resolve to different revisions
- Root cause: Doctor looked inside .git/hooks even for linked checkouts. Validator replaced the requested comparison source with the installed dependency path.
- Fix: Use Git's shared directory, recognize the source checkout, keep named consumer pins distinct and compare instructions against the intended source while checking actual configured dependencies.
- Fix commit: `e082e4ace25a4a15ee3e4de4a5459c045872c71a`
- Test evidence: PASS: artifacts/evidence/test-results/receipt-o300-adoption-binding.json artifacts/evidence/test-results/receipt-o300-adoption-binding.txt -> exit_code=0
- Daily record: `memory/2026-12-13.md` (memory_record, commit `e082e4ace25a4a15ee3e4de4a5459c045872c71a`).

## CANDIDATE / UNREVIEWED: Operator preview accepted an empty T0 command
- Root cause: The CLI preview selected a route separately, bypassing the dispatcher's command argument validation.
- Fix: Use dispatch_task with dry_run enabled so preview and execution validate the same inputs before any attempt.
- Fix commit: 183d363152ef2bdb80a987261623a531e7e5f6e7
- Test evidence: PASS: artifacts/evidence/test-results/receipt-o300-unit-dispatch.json artifacts/evidence/test-results/receipt-o300-unit-dispatch.txt -> exit_code=0
- Daily record: memory/2026-12-13.md (memory_record, commit 183d363152ef2bdb80a987261623a531e7e5f6e7)

## CANDIDATE / UNREVIEWED: A negated closeout clause hid execution after a dash
- Root cause: The `CHECKS_RUN` clause splitter left dash-separated clauses together. `_without_negated_execution` discarded the text after the negated predicate, including an affirmative pytest claim with missing local evidence.
- Fix: In the existing quote-aware splitter, recognize em dashes, en dashes, and spaced hyphens that introduce an affirmative execution predicate after a negation.
- Fix commit: 7a7e6fb49b9868cdfb6b6d3887d28b69a519397a
- Test evidence: On `4a0f4089`, all 3 dash cases failed with `consistent` instead of `inconsistent`, and 21 controls passed. `artifacts/evidence/test-results/receipt-closeout-negation-20261123.json` records exit code 0 and the linked log reports 24 passing cases on the fix commit.
- Daily record: memory/2026-11-23.md (memory_record, commit 7a7e6fb49b9868cdfb6b6d3887d28b69a519397a)
- Round 2 root cause and fix: The first fix still required a short English predicate list after the dash. `84bc108c03e59309717df78493671e1d4ae96cfb` ends the negated clause at an unquoted em/en dash or spaced ASCII hyphen so the following text reaches the existing classifier regardless of its wording.
- Round 2 test evidence: On `962f39c4`, all 5 new affirmative cases returned `consistent` where `inconsistent` was expected, and 25 controls passed. The same selection passed all 30 cases after the fix. `artifacts/evidence/test-results/receipt-closeout-negation-round2-20261123.json` records 607 passing execution-claim tests at the follow-up fix commit.
- Round 2 daily record: memory/2026-11-23.md (memory_record, commit 84bc108c03e59309717df78493671e1d4ae96cfb)
- Round 3 root cause and fix: The splitter still left colon-, parenthesis-, and then-linked affirmative clauses under the preceding denial, while a dash could detach a tool name used as an apposition. `eefb17f1f783585e36a6cc7088eff18c82757394` adds the missing boundaries and keeps clear tool appositions attached to the denial. Standalone tool commands still reach the evidence check.
- Round 3 test evidence: The same 11 review cases produced 5 failures on both `43e02236` and `c0392a1c` and all matched expectations after the fix. `artifacts/evidence/test-results/receipt-closeout-negation-round3-20261123.json` and its raw log record 632 passes; the closeout suite passed 812 with one PowerShell-dependent skip.
- Round 3 daily record: memory/2026-11-23.md (memory_record, commit eefb17f1f783585e36a6cc7088eff18c82757394)

## CANDIDATE / UNREVIEWED: CI quotes and number ranges can obscure a later check
- Root cause: The negation splitter inferred ranges from adjacent digits and inferred CI scope from normalized quoted output, dropping delayed first-person execution claims.
- Fix: Distinguish numeric and version ranges from later actions. Keep quoted CI output external and recognize local subjects within the following clause.
- Fix commit: d7b4c77747a937779d8082a577d9cf93b0485366
- Test evidence: PASS: artifacts/evidence/test-results/receipt-closeout-negation-350-20261213.json -> exit_code=0
- Daily record: memory/2026-12-13.md (memory_record, commit d7b4c77747a937779d8082a577d9cf93b0485366)

## CANDIDATE / UNREVIEWED: Nested shell argument boundaries
- Root cause: Shell payload reconstruction lost quoted argument boundaries and did not recognize the combined -lc option.
- Fix: Inspect literal shell payloads with their argument boundaries and recognize -lc; do not infer subprocesses inside opaque programs.
- Fix commit: 5bea265a
- Test evidence: Scoped pytest run: 1788 passed, 1 skipped, including nested shell and quoted text cases.
- Daily record: memory/2026-12-14.md (memory_record, commit 5bea265a)
- Follow-up root cause: tokenization erased quote provenance and treated wrapper words as commands even when they were arguments; newlines and grouped punctuation were not reliable command boundaries.
- Follow-up fix commit: 795ead2369048b2378966ec2ac8b6cc45980a69d; preserve quoted punctuation and recognize visible separators and command-prefix position.
- Follow-up test evidence: scoped pytest 1798 passed, 1 skipped, including quoted text, newline and grouped command regression cases.
- Follow-up daily record: memory/2026-12-14.md (memory_record, commit 795ead23).
- Independent review found the follow-up still missed substitution inside double quotes and misinterpreted escaped quotes and separators; fix commit 036d782c recognizes these visible forms and preserves escaped literals.
- Review-fix test evidence: scoped pytest 1803 passed, 1 skipped; daily record: memory/2026-12-14.md (memory_record, commit 036d782c). Complete prior review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7693404795.
- Further review identified outer separators being folded into shell payload reconstruction; fix commit be7ee884 limits wrapper arguments to the current segment. Scoped pytest: 1806 passed, 1 skipped; daily record: memory/2026-12-14.md (memory_record, commit be7ee884). Review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7693507706.
- Further review found that env, assignments and command prefixes were not recognized before nested shells; fix commit 0c597418 shares the command-position check. Evidence: artifacts/evidence/test-results/receipt-f16-prefix-0c597418.json and artifacts/evidence/test-results/receipt-f16-prefix-0c597418.txt.gz, 1809 passed and 1 skipped; daily record: memory/2026-12-14.md (memory_record, commit 0c597418). Review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7693608099.
- Further review found exec and then prefixes missing; fix commit 7bb39d7a adds the specific visible forms. Evidence: artifacts/evidence/test-results/receipt-f16-shell-prefix-7bb39d7a.json and artifacts/evidence/test-results/receipt-f16-shell-prefix-7bb39d7a.txt.gz, 1812 passed and 1 skipped with a test-server exception message. Daily record: memory/2026-12-14.md (memory_record, commit 7bb39d7a). Review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7693959302.
- Further review found shell condition positions inside command substitution missing; fix commit 373aa95a handles the observed if and while cases. Evidence: artifacts/evidence/test-results/receipt-f16-conditions-373aa95a.json and artifacts/evidence/test-results/receipt-f16-conditions-373aa95a.txt.gz, 1815 passed and 1 skipped. Daily record: memory/2026-12-14.md (memory_record, commit 373aa95a). Review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7694050935.
- Further review found negated command positions and observed env -i and backtick cases; fixes 1e0f31b4 and 9a0d166a handle the listed forms. Evidence: artifacts/evidence/test-results/receipt-f16-visible-9a0d166a.json and artifacts/evidence/test-results/receipt-f16-visible-9a0d166a.txt.gz, 1822 passed and 1 skipped. Daily record: memory/2026-12-14.md (memory_record, commit 9a0d166a). Review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7694204305.
- Further review found the env option terminator was not recognized in a visible command; fix commit 20fd5870 handles the observed forms. Evidence: artifacts/evidence/test-results/receipt-f16-env-end-20fd5870.json and artifacts/evidence/test-results/receipt-f16-env-end-20fd5870.txt.gz, 1824 passed and 1 skipped. Daily record: memory/2026-12-14.md (memory_record, commit 20fd5870). Review: https://github.com/Gavin0099/ai-governance-framework/pull/520#issuecomment-7694336030.

## CANDIDATE / UNREVIEWED: Validator applicability in maturity summaries
- Root cause: An omitted or empty validators list could only be unknown, so a reasoned non-applicability declaration had no path to a full static candidate.
- Fix: Accept an explicit non-applicability declaration with a nonempty reason, while keeping missing, invalid and contradictory declarations fail-closed.
- Fix commit: fcd36be9
- Test evidence: memory/evidence/issue-404-final-pytest.json (68 scoped tests passed)
- Daily record: memory/2026-12-14.md (memory_record, commit fcd36be9)

## CANDIDATE / UNREVIEWED: PLAN date checks must use the project calendar
- Root cause: PLAN `最後更新` is written in the project's local date, but freshness and the future-date guard compared it with the UTC date, so a PLAN updated in Taipei 00:00-07:59 was rejected as a future date and the 7/14-day boundaries were off by 8 hours.
- Fix: A fixed `.governance/plan-utc-offset` (`±HH:MM`, beside PLAN.md) defines the project date; absent means UTC; invalid offsets or a naive `now` fail closed.
- Fix commit: 7fd8612f (merged 46908f45)
- Test evidence: reviewer reran 115 scoped tests and 289 tests on the merged tree; CI Governance Check passed on 2179877c.
- Daily record: memory/2026-12-18.md (memory_record, commit 2179877c)

## CANDIDATE / UNREVIEWED: Risk floors must not adjust the initial classification
- Root cause: RA-03A changed `detect_task_level` (stripping L2 keywords from documentation-led clauses, then quoted text) at the same time as adding a floor, so each rule fix opened a new downgrade path; separately, pairing every action with every object over the gap text was cubic.
- Fix: Keep `detect_task_level` identical to base and add the floor only in `apply_upgrade_triggers` with an explicit level order, so results cannot fall below base by construction; index break positions for pairing.
- Fix commit: 8ef3013e, 185db7c1 (merged e88734cd)
- Test evidence: 917 passed 2 skipped on 185db7c1; held-out and fuzz comparisons found 0 results below base.
- Daily record: memory/2026-12-18.md (memory_record, commit 779c7098)

## CANDIDATE / UNREVIEWED: A declared identity field must fail closed on look-alike lines, not fall back to inference
- Root cause: AUTO-01c part 1 parsed `target_repository` with one exact regex, so spacing, bullet or markdown variants were read as "not declared" and the packet fell back to inferred admission (skipping WIP admission). The first fix (b80e5f41) over-corrected with a broad pre-scan that missed `__key__` and matched ordinary HTML comments, and required every remote to agree, which changed the contract.
- Fix: Read only identity bullet lines (as for task_id), strip backtick/`*`/`_` from the first token, reject malformed or duplicate declarations, ignore non-bullet lines; a declared target matches on any readable remote naming it or both Framework markers. Accept `ssh://git@github.com` remotes; isolate per-remote `get-url` failures (an unreadable URL is no evidence either way).
- Fix commit: b80e5f41, 1fa603f3 (exact-HEAD ACCEPT 7c17b77a)
- Test evidence: tests/test_auto01c_dispatch_integration.py 102 passed (32 fail on b80e5f41 code).
- Daily record: memory/2026-12-20.md (memory_record, commits b80e5f41, 1fa603f3)

## CANDIDATE / UNREVIEWED: Shadow classifiers must be re-checked before they gate live decisions
- Root cause: The AUTO-01b Ready shadow included GitHub `mergeable` and the whole `statusCheckRollup`; harmless while shadow-only, but once AUTO-01c dual mode fed it into live admission, base-only drift and advisory jobs held eligible work (contrary to #551 §1.3(4–5), §1.4). Removing the rollup then exposed an OR between same-name CheckRun and commit status, letting a failing required check pass.
- Fix: Ready needs only the exact-HEAD required check set; mergeability is checked only in the next-merge refresh; an unbound required check needs at least one same-name source and all of them (each app's latest run and the latest status) to pass.
- Fix commit: 352a2190, f206caa7, eba6e4f7 (combined status completeness)
- Test evidence: 324 passed (auto01c dual queue, dispatch integration, auto01b ready shadow; 28 of 77 new cases fail before f206caa7).
- Daily record: memory/2026-12-20.md (memory_record, commits 352a2190, f206caa7, eba6e4f7)

## CANDIDATE / UNREVIEWED: Do not rebuild GitHub's required-check rules when GitHub can answer
- Root cause: AUTO-01c `_checks_pass` reconstructed required-check semantics from the check-runs and combined-status REST endpoints. Each rebuilt rule diverged: same-name runs from different workflows collapsed to one, app-bound checks ignored same-name commit statuses, and status contexts were matched case-sensitively, so a failing required check could pass.
- Fix: Ready reads the GraphQL `statusCheckRollup` with `isRequired(pullRequestNumber:)`, fully paginated with totalCount/cursor checks; all required contexts must succeed and every required name (case-insensitive) must be present. The tested merge commit keeps a conservative all-same-name-sources fallback.
- Fix commit: 412a913c, d17e8a15 (each requirement matched by name and app; app-bound requirements need that app's CheckRun, statuses cannot satisfy them)
- Test evidence: 425 passed (dispatch integration, dual queue, ready shadow); live read-only check on #553 showed isRequired marking exactly the 3 branch-protection checks, also on non-head merge commit 86fab1a6.
- Daily record: memory/2026-12-20.md (memory_record, commits 412a913c, d17e8a15)

## CANDIDATE / UNREVIEWED: A shadow-first check must not let its own failures reach live decisions
- Root cause: AUTO-02b wired the Mission grant result into advance() ahead of the existing route checks and read absent inputs as neutral: a PLAN read failure became UNKNOWN and blocked live dispatch while the feature was off, a missing retry count became zero, and budget was reserved for routes the caller later refused.
- Fix: A malformed or duplicate enablement declaration is UNKNOWN. A PLAN read failure stays shadow-only only while the advance has never observed enablement or UNKNOWN; after that observation it is UNKNOWN and holds Mission dispatch. Missing counts hold. Hold whole slices (§2.3, §2.5). Allocate budget only after authorization, route status and capacity.
- Fix commit: f42d5bee, f5bd62cb (observed enablement survives read failures; retries capped per slice)
- Test evidence: 631 passed; 33 of 45 new cases fail on 2113a85b.
- Daily record: memory/2026-12-21.md (memory_record, commits f42d5bee, f5bd62cb)

## CANDIDATE / UNREVIEWED: Classify structured files by parsing them, not by line text
- Root cause: AUTO-03a decided whether a Dependabot workflow diff only changed action pins by matching lines as text, so a uses-like line inside a run heredoc and a YAML-breaking indentation change both passed; it also trusted the commit author alone, so a human committer could add commits.
- Fix: Fetch each workflow at exact base and head SHAs, parse both with yaml.safe_load, require equality after removing step uses values, and require Dependabot author, committer and a valid signature on every commit; anything unverifiable counts as ordinary WIP.
- Fix commit: bc7f4fa6, d2d651de (strict loader rejects duplicate keys, aliases and multi-document; compare from merge-base)
- Test evidence: 598 passed; 39 of 42 new cases fail on c9e92d3d.
- Daily record: memory/2026-12-21.md (memory_record, commits bc7f4fa6, d2d651de)

## CANDIDATE / UNREVIEWED: Tests that read the live PLAN break on legitimate PLAN edits (2026-12-21)
- Root cause: Behaviour tests treated the live `PLAN.md` as frozen data. Some hard-coded its dates, lines or bytes. Others called `O300.observe/admit` without a plan, which reads the live PLAN by default.
- Fix: Behaviour tests use the frozen `tests/fixtures/plan_current_state_fd7e6d01.md` snapshot or pass a temporary PLAN explicitly. Live-PLAN tests derive values from the source, and one test pins the current Owner decision.
- Fix commit: 4e0dc2b125c0c0a5ce7c1e015705f037f77d01cc
- Test evidence: `memory/2026-12-21.md` (31 test files, 2183 passed under both dual and old PLAN).
- Daily record: memory/2026-12-22.md (memory_record, commit 4e0dc2b1)
- Additional binding for the same root cause:
  - Fix commit: 65205a0ddb8be2a8fad6f89bfabc0c684fdec12f
  - Daily record: memory/2026-12-22.md (memory_record, commit 65205a0d)

## CANDIDATE / UNREVIEWED: Codex Desktop hook cannot read native spawn task text (2026-12-22)
- Root cause: In Codex Desktop `0.179.0-alpha.5.1`, PreToolUse fires for `spawn_agent` but `tool_input.message` is encrypted. In the three observed calls (no explicit profile, no Task Packet binding), text classification had nothing readable to classify, so `--enable-codex-model-select` kept the native arguments without notice and each child ran the parent profile. Explicit profiles are kept as passed. The native Task Packet binding and other versions are unverified.
- Fix: Pass `model` and `reasoning_effort` explicitly on every native spawn (`.agent/model-routing.md`). A test pins that ciphertext-shaped text is not rewritten. The hook is unchanged.
- Fix commit: ed0de2c02f4a6ac812b1b96e63c2428f5372213e
- Test evidence: 1456 passed, 1 skipped at the fix commit; native test in https://github.com/Gavin0099/ai-governance-framework/issues/401#issuecomment-7934718897.
- Daily record: memory/2026-12-22.md (memory_record, commit ed0de2c0)

## CANDIDATE / UNREVIEWED: Pre-push blocked consumers over JSONC history and missing worktree config (2026-12-22)
- Root cause: (1) The inventory guard parsed only strict JSON, so 17 JSONC blobs in fwupd's history became UNREADABLE and blocked every new-ref push. (2) A linked worktree on a branch that predates governance has no identity config, and the hook read only that worktree.
- Fix: Parse JSONC only after strict parsing fails, then apply the same classification; the scan range is unchanged. Borrow the committed identity config from the installing worktree, then the main worktree. Existing or tracked-then-deleted target configs never borrow.
- Gotcha: Reading more formats can open bypasses. Duplicate JSONC keys and object IDs in comments (also as \uXXXX) stay UNREADABLE. Deep JSONC does too once the strict parser reports a syntax error; if the strict parser itself hits the recursion limit first, the scan still aborts with a traceback and blocks, as before this fix. Compare a borrowed file by raw bytes or CRLF-to-LF only: `git diff` and filtered `hash-object` trust custom clean filters.
- Fix commit: 286c85f6, 09fd501a
- Test evidence: 257 passed, 4 skipped (symlink privilege) in the three focused test files at 09fd501a; the independent review of 286c85f6 reproduced the gaps first.
- Daily record: memory/2026-12-22.md (memory_record, commits 286c85f6, 09fd501a)

## CANDIDATE / UNREVIEWED: Last-key-wins JSON parsing let a duplicate key hide an inventory (2026-12-22)
- Root cause: `json.loads` keeps only the last value of a repeated key, so the guard never saw an external `entries` list that was followed by `"entries": []`.
- Fix: Strict parsing rejects duplicate keys at any level with `json_unreadable:DuplicateKey`. No merging rule was needed: none of the strictly valid JSON blobs in six local repository histories has a duplicate key. Known limit: the check uses about one more call level, so a file nested exactly at the interpreter recursion limit (about 2,991 levels on Python 3.12.14) may now abort with RecursionError. The push stays blocked.
- Fix commit: bf05e34e
- Test evidence: 313 passed, 4 skipped (symlink privilege) in the three focused test files; 53 of the new cases failed before the fix.
- Daily record: memory/2026-12-22.md (memory_record, commit bf05e34e)

## CANDIDATE / UNREVIEWED: Grouping by exact identity set let a split inventory pass (2026-12-22)
- Root cause: The inventory guard applied its threshold per exact set of repository identities. Adding a second identity to one slice of an external inventory split 100 entries into 1 and 99, and both groups stayed below the threshold.
- Fix: Entries whose scope names the same external repository are counted together, whatever other identities the scope has. Different external sources without a shared identity are still counted separately.
- Method: State the property (adding data must not turn a rejection into a pass) and test it with generated variants. 12,000 cases in about five seconds found this gap; earlier example-based reviews did not report it.
- Fix commit: 1618aa31, de6560ce (partial cost fix), 0cbbe62c (stops at the first external source over the threshold), 8bc5ee09 (identities with the same groups share one union)
- Test evidence: 345 passed, 4 skipped (symlink privilege) in the three focused test files; 13 new cases failed before the fix.
- Daily record: memory/2026-12-22.md (memory_record, commits 1618aa31, de6560ce, 0cbbe62c, 8bc5ee09)


## CANDIDATE / UNREVIEWED: Separate usage parsers drifted and misreported cost (2026-12-22)
- Root cause: `codeburn_session_display.py` and `repeated_read_report.py` kept their own token arithmetic. CodeBurn added every streamed record of one Claude message, and neither tool read Codex native thread usage.
- Fix: CodeBurn adapts results from the existing `scripts/g4_work_item_observer.py`; repeated-read uses it for Codex rollouts only. The observer itself is unchanged; it still normalizes a missing legacy counter to zero, so both adapters check for missing input or output fields and report UNKNOWN.
- Gotcha: Measure before unifying. Repeated-read Claude totals already matched G4 on 12 local sessions, so they were left alone. An intermediate version rewrote over 400 lines of the trusted observer to satisfy review comments and was rejected.
- Not fixed: CodeBurn's database insert never matched its own schema and the error is swallowed, so its 5-hour and 7-day totals were never filled.
- Fix commit: 4784c652, b3896e4c, aa7edcc8
- Test evidence: 482 passed, 1 skipped in the usage and CodeBurn test files. On 14 local Claude sessions the reported output total fell from about 28.1M to 12.7M tokens.
- Daily record: memory/2026-12-22.md (memory_record, commits 4784c652, b3896e4c, aa7edcc8)

## CANDIDATE / UNREVIEWED: An unreadable switch was treated as switched off (2026-12-23)
- Root cause: `_mission_grant_mode` returned the old mode when the first PLAN read of an `advance()` call failed. The memory of an earlier enabled state lived only inside that call, so a fresh process that could not read PLAN dispatched a Mission packet without the grant check.
- Fix: A read, decode or consistency failure is UNKNOWN from the first read, so a Mission packet gets no new reservation. The per-call `grant_observed` tracking became redundant and was removed.
- Contract change: The earlier text kept default-old on a first read failure on purpose. Only packets with a Mission section are affected; a readable PLAN without a declaration still means old.
- Gotcha: Absence of a declaration and failure to read the source are different facts. Only the first one supports a default.
- Fix commit: 25e85b84
- Test evidence: 1444 passed, 3 skipped in the 15 related test files; 15 new cases failed before the fix.
- Daily record: memory/2026-12-23.md (memory_record, commit 25e85b84)

## CANDIDATE / UNREVIEWED: An empty session hid the last saved handoff (2026-12-23)
- Root cause: Read-back used only the most recently exited session. A later session that saved nothing, such as one opened for a single question, became the previous session, and the last verified summary was no longer delivered. Claude and Gemini shared the defect.
- Fix: New sessions walk back over sessions that verifiably saved nothing and disclose how many were skipped. A newer doubtful state still stops the search. All records are ordered by one UTC clock; an unreadable record uses its file time.
- Also fixed: Installing the Claude hooks on the framework's own checkout appended the consumer rule block to its tracked AGENTS.md and CLAUDE.md.
- Method: Only a real save, closeout, empty session and new session sequence showed this. The new session had no tools, so a correct answer could come only from the delivered context.
- Gotcha: A stale local checkout reported `FRAMEWORK_NOT_INSIDE_PROJECT` after main had already fixed it. Check the running version before diagnosing.
- Fix commit: d7fb89d6, 2e7dfe38 (one ordering, after review found mixed string and time ordering)
- Test evidence: 289 passed, 3 skipped in the four focused test files, plus the native Claude replay in a disposable clone.
- Daily record: memory/2026-12-23.md (memory_record, commits d7fb89d6, 2e7dfe38)

## CANDIDATE / UNREVIEWED: Console code page corrupted piped closeout summaries (2026-12-23)
- Root cause: `prepare_closeout_candidate` read text from `sys.stdin`, which uses the console code page. On cp950 most UTF-8 Chinese was rejected, but some byte sequences are also valid cp950 and were stored as different characters without an error.
- Fix: Piped bytes are decoded as strict UTF-8 with an optional BOM. Text streams injected by tests are still read as text.
- Impact check: 1,788 stored candidate files on this machine, 121 with non-ASCII text, showed no corrupted summary.
- Fix commit: 3b46732e
- Test evidence: 619 passed, 3 skipped in the closeout and lifecycle test files; 19 of 28 new cases failed before the fix.
- Daily record: memory/2026-12-23.md (memory_record, commit 3b46732e)

## CANDIDATE / UNREVIEWED: Formal dispatch stopped for avoidable controller reasons (2026-12-23)
- Root cause: A Packet compiled without a repair lane could not advance after review, and nothing reported it. T0 tests run with `python -I`, which hides packages in the user site directory, so PyYAML looked missing in the sandbox.
- Fix: The compiler reports `repair_lane` and prints a note. Start the dispatcher from a venv that provides the test dependencies.
- Method: The controller commits the failing acceptance test first and passes it with `--test-file`; the worker cannot edit it.
- Fix commit: aa1fa034
- Test evidence: 977 passed, 2 skipped in the dispatch, packet and Model Select test files.
- Daily record: memory/2026-12-23.md (memory_record, commit aa1fa034)

## CANDIDATE / UNREVIEWED: New Codex sessions got no PLAN state (2026-12-23)
- Root cause: The SessionStart adapter builds the PLAN snapshot with `python -I`, which hides user-site packages. `plan_current_state` imports `passive_maintenance`, which has imported PyYAML at module level since bc7f4fa6. Where PyYAML is a user-site install, every new session received `PLAN: UNKNOWN (snapshot unavailable)`.
- Fix: PyYAML loads only when a maintenance workflow is compared. A missing PyYAML makes that comparison UNKNOWN and never frees capacity.
- Gotcha: CI installs PyYAML globally, so the failing test was green there. The hook swallows the exception by design; check the delivered text, not the exit code.
- Fix commit: eeb0107b
- Test evidence: 3 session-start tests and 2 new tests failed before the fix. The real entry returned UNKNOWN on main and the current state on the fixed branch.
- Daily record: memory/2026-12-23.md (memory_record, commit eeb0107b)

## CANDIDATE / UNREVIEWED: Formal dispatch lost failure reasons and replaced sessions (2026-12-23)
- Root cause: pytest drops the reason of long test names at 80 columns, so a real product failure was not qualified and the repair lane never opened. A retried implementer or reviewer overwrote the first outcome, so its usage left the receipts.
- Fix: T0 runs with a wide terminal. Replaced outcomes stay under `superseded_native`, recorded only after the second request returns.
- Gotcha: Recounting hunk headers would rescue some malformed patches but also accept truncated ones; the strict check is deliberate and stays. A worker that cannot read the acceptance tests may return no patch: say in the task that a separate stage runs them. Approve every file a likely repair needs. Wide output also reaches the product under test, so a test that checks terminal width can fail only here, and a long-named test that asserts a dependency is present now qualifies as a product failure, as short names already did.
- Fix commit: ab42b6bf
- Test evidence: 9 of 14 new tests failed on main. A real missing-PyYAML run in the sandbox still HOLDs with wide output.
- Daily record: memory/2026-12-23.md (memory_record, commit ab42b6bf)

## CANDIDATE / UNREVIEWED: An unauthorized review effort was refused only after the paid stages (2026-12-23)
- Root cause: Route authorization runs per stage, just before that stage starts. A Packet with review effort `high` instead of the registered `xhigh` compiled, paid for implementation and tests, and then stopped at the review.
- Fix: `advance_delivery` checks selectable OpenAI routes (all primary routes since e84709af) once when the Run State has no attempt and no recorded dispatch, with the dispatcher's own `authorize`. Any other Run State is left to the scheduler.
- Gotcha: Checking resumed Packets blocks valid work, because the scheduler may already have skipped the bad route.
- Fix commit: a8d0968d (with a6255c06)
- Test evidence: 7 of 12 new tests failed on main; 528 passed in the related files.
- Daily record: memory/2026-12-23.md (memory_record, commit a8d0968d)

## CANDIDATE / UNREVIEWED: SARIF evidence misread failed runs and suppressed findings (2026-12-23)
- Root cause: `ingest_sarif` looked only at result levels. It ignored `executionSuccessful`, missing runs and `suppressions`.
- Fix: No run or a failed execution is a failure. An accepted suppression is not counted. With mixed statuses, any `rejected` or `underReview` entry keeps the finding counted; SARIF 2.1.0 section 3.27.23 leaves that case open.
- Gotcha: A clean Roslyn report has no `invocations`, so a missing key must stay valid. SARIF from Roslyn does not show how many files were scanned; check the build exit code too. External property files are not resolved.
- Fix commit: 15fc4965
- Test evidence: 10 of 18 new tests failed on main; 13 tool outputs went from 3 misreadings to 0.
- Daily record: memory/2026-12-23.md (memory_record, commit 15fc4965)

## CANDIDATE / UNREVIEWED: The dispatch preflight skipped routes it could not judge (2026-12-23)
- Root cause: The first preflight skipped other providers and used placeholder task text for every route. That leniency was meant for repair routes, which the scheduler may skip, but a bad primary route still paid for the earlier stages.
- Fix: Primary routes go to `authorize` unchanged. Repair routes keep the leniency. `ingest_sarif` treats only a missing or null `results` as empty.
- Gotcha: `value or []` also accepts `false`, `0` and `""`, so malformed evidence can pass. Tests that read UTF-8 output need an explicit encoding on Windows cp950.
- Fix commit: e84709af
- Test evidence: 6 of the new tests failed on main; 1489 passed in 25 related files.
- Daily record: memory/2026-12-23.md (memory_record, commit e84709af)

## CANDIDATE / UNREVIEWED: Sessions received the closeout path but never opened it (2026-12-24)
- Root cause: Delivery gives only a verified path, by design. Nothing said what the path was for, so a session told to continue read the active task and PLAN, found nothing and stopped.
- Fix: One fixed `path_use` line follows a cited canonical closeout. It is left out for scoped worker delivery and when the 600-character budget is short.
- Gotcha: The line leads the agent to recorded prose. That prose is still data; a `next_step` in it is not authorization. An acceptance test that expected no hint while a valid closeout outranked the active task sent the implementer the wrong way.
- Fix commit: f547e74a
- Test evidence: 0 of 3 sessions used the closeout before, 3 of 3 after. With an explicit instruction to clear `GIT_*`, 8 of 8 native generations passed on 853afeac; without it, 2 of 2 stopped before closeout.
- Daily record: memory/2026-12-24.md (memory_record, commit f547e74a)

## CANDIDATE / UNREVIEWED: Clearing injected Git settings only led to the next refusal (2026-12-24)
- Root cause: Codex on Windows runs commands as another account and injects `safe.directory` entries. Preparation rejects those overrides; once they are cleared, Git refuses the checkout for dubious ownership. The first error named only the variables.
- Fix: That error now names both steps: clear `GIT_*` and use a process-scoped `HOME` that trusts exactly the consumer root and its framework submodule. Every override is still refused.
- Gotcha: The advice helps a person. Two of two Codex sessions read it and stopped rather than change their environment. Test files run in that sandbox must clear `GIT_*` themselves.
- Fix commit: d546d45a
- Test evidence: 3 of 8 new tests failed before; wrong-repo trust, `GIT_DIR` and `core.hooksPath` are still refused in the real sandbox.
- Daily record: memory/2026-12-24.md (memory_record, commit d546d45a)

## CANDIDATE / UNREVIEWED: A mention of pytest decided the tier of a feature request (2026-12-24)
- Root cause: The first matching text pattern wins and no pattern covered creating something, so "add input validation then run pytest" matched only the test-run rule and got T0, meaning no model.
- Fix: After a T0 text result, a request to create (新增, 建立, 加入, add, create) raises it to T2. English verbs count only where an instruction starts; creating a commit or branch stays T0.
- Gotcha: The first version matched the verb anywhere and raised `run pytest -k create`. Say where a verb counts instead of listing exclusions. Unusual wording ("Now add X", 不可新增) can still go either way; do not grow this into a grammar parser.
- Fix commit: aeb2d2a2
- Test evidence: 60 acceptance cases; 18 fail with the rule disabled. 22 of 930021 repository lines changed tier, all upwards.
- Daily record: memory/2026-12-24.md (memory_record, commit aeb2d2a2)

## CANDIDATE / UNREVIEWED: Correct trust still failed closeout because Codex adds its own (2026-12-24)
- Root cause: Codex 0.179 on Windows adds `safe.directory` entries for its checkout to every sandboxed command after `shell_environment_policy` applies, so no launch setting removes them. Preparation refused every inherited override, even when the process `HOME` already held the right trust.
- Fix: `prepare_closeout_candidate.py` drops a complete `GIT_CONFIG_*` bundle that names only the consumer root, spelled the same way and confirmed by `samefile`. It is never used; Git children still run without any `GIT_*`. Everything else is still refused.
- Gotcha: Three attempts compared paths or names loosely and each review found another look-alike. Require the exact form the tool emits. A manual formal closeout in the same sandbox still refuses the bundle; the Stop hook is the supported route.
- Fix commit: fd9ad949
- Test evidence: 3 of 15 acceptance cases fail on main; eight of eight fresh native sessions (chains of three and five) whose prompts never mention `GIT_*` prepared, handed over and released; 0 of 2 did before.
- Daily record: memory/2026-12-24.md (memory_record, commit fd9ad949)

## CANDIDATE / UNREVIEWED: A Copilot session that used a subagent could not close out (2026-12-24)
- Root cause: Copilot writes a subagent's hook records into its parent's `events.jsonl` with the subagent's id as `data.input.sessionId`. `validate_transcript` took any other id for another session and refused, so the prepared closeout stayed OWNED.
- Fix: Accept such an id only when the record's own `agentId` matches and an earlier `subagent.configured` or `subagent.started` record in the same file introduced it. `data.sessionId` must still be the parent.
- Gotcha: The hook's error text is not stored by Copilot, only "Hook command failed with code 1". Run the read-only checks one by one to find the refusal.
- Fix commit: e61831ae
- Test evidence: 19 tests in `tests/test_copilot_subagent_transcript.py`; the real transcript is refused on main and released with the fix.
- Daily record: memory/2026-12-24.md (memory_record, commit e61831ae)

## CANDIDATE / UNREVIEWED: An Antigravity session kept the closeout lock forever (2026-12-24)
- Root cause: Preparation accepted any root-bound session, but Antigravity has no event that can release a prepared closeout. Every later session in the project got `OWNER_CONFLICT`.
- Fix: `_preflight_session` refuses provider `antigravity` before any write and prints the read-only handoff command.
- Gotcha: A command in an error message needs a test that runs it exactly as printed. The first version failed on spaces and outside the framework folder. Locks taken before this fix are not cleared; releasing one needed the old framework pin.
- Fix commit: 849d66f8 (first version 0a414f0f)
- Test evidence: 9 tests in `tests/test_antigravity_closeout_preparation.py`; replayed on main and on the fix.
- Daily record: memory/2026-12-24.md (memory_record, commit 849d66f8)

## CANDIDATE / UNREVIEWED: A compaction in another worktree lost the reminder to reload the rules (2026-12-24)
- Root cause: The Claude SessionStart hook refuses to bind an identity when the shell stands outside the governed root, and exited 1. Claude Code drops the output of a failing hook, so the reload reminder was lost with the identity. 9 of 14 compactions of one session hit this.
- Fix: `session_lifecycle.py` still refuses the identity, but a compact event now exits 0 with `identity=NOT_VERIFIED` and a recovery section. A successful compact or resume carries the same section.
- Gotcha: Do not say "nothing was recorded" there; an in-root failure can come after a write. Look for `hook_non_blocking_error` in the transcript to see lost hook output.
- Fix commit: d6be748c (first version e7e3e796)
- Test evidence: 18 cases in `tests/test_claude_compact_recovery.py`; 7 of the first 14 fail on main.
- Daily record: memory/2026-12-24.md (memory_record, commit d6be748c)

## CANDIDATE / UNREVIEWED: A read-only reviewer wrote into the product copy, and the count said zero (2026-12-24)
- Root cause: Only the prompt restricted the Claude reviewer, and a shared `node_modules` link led its test into the product copy. It reported the write, but the review template had no field for departures and nothing compared the published counts with the report.
- Fix: The `independent-reviewer` agent is configured with a hook that refuses commands outside `review_sandbox.py`, which reuses the existing Codex sandbox with one writable scratch folder. A review ends with a `## deviations` section that must be copied unchanged into the published result, and M5 counts come from someone other than the controller.
- Gotcha: The wrapper itself wrote `__pycache__` into the reviewed checkout at first. Codex from the Microsoft Store is not on PATH, and Windows looks for programs in the current folder first, so the wrapper removes the reviewed and the current folder from PATH first; judging a found path missed other names and links. Before Python 3.12 the current folder is still searched, and a launcher found there is refused. Folders above a Store installation cannot be read and must not count as the repository. Folders made owner-only by Python 3.13 (pytest temp) are unreadable inside the sandbox. An automatic check of the copy was tried and left out: it failed review eight times because Markdown can hide or drop text that a script still finds. The copy is a rule without a tool.
- Fix commit: d6be748c (first version e7e3e796)
- Test evidence: 62 tests in `tests/test_review_sandbox.py` including the real sandbox, and `tests/test_review_deviation_rule.py` for the wording. NOT CLAIMED: Claude Code applying the agent's hook in a native run.
- Daily record: memory/2026-12-24.md (memory_record, commit d6be748c)

## CANDIDATE / UNREVIEWED: A trusted review target could widen the Codex sandbox (2026-12-25)
- Root cause: Codex resolves project configuration from the sandbox command directory. A trusted checkout's configuration can merge additional permissions into the fixed scratch profile.
- Fix: At the shared sandbox command builder, disable ancestor project discovery and mark the canonical command directory untrusted for this invocation. Both the scratch profile and the read-only probe retain the reviewed command directory.
- Fix commit: 35152372 (baseline f684f788)
- Test evidence: Both sandbox argument regressions fail on the baseline and pass with the fix. Owner-reported external Windows validation used real Codex 0.179.0 on the same host for baseline and fix. At `f684f788`, 5 of 8 trust configurations widened write access: direct trust, lowercase path, linked worktree, both worktree and main project trusted, and subdirectory of a trusted project. With the fix, writes were blocked in all 8. The native results came from the external run. The earlier repository executor hit `CreateRestrictedToken failed: 87` before the sandboxed child ran.
- Daily record: memory/2026-12-25.md (memory_record, commit 35152372)

## CANDIDATE / UNREVIEWED: Claude lifecycle Git lookup depended on the caller (2026-12-25)
- Root cause: The hook and its shared helpers start Git by name. Windows can search the working directory when the caller has not disabled that search.
- Fix: Set `NoDefaultCurrentDirectoryInExePath=1` in the hook process before importing process helpers.
- Fix commit: 35152372 (baseline f684f788)
- Limits: Only the implicit search of the current folder is off. A current folder that is itself on PATH is still searched. The setting applies on import, so `memory_delivery.py`, which imports the hook, gets it too.
- Test evidence: The fresh-process import-order regression clears the inherited setting. It fails on the baseline and passes with the fix. For the companion Codex change, the owner-reported external run with real Codex 0.179.0 on the same Windows host found 5 of 8 trust configurations widened write access at `f684f788` and all 8 blocked writes with the fix. Those results were obtained outside this session and cover the Codex sandbox candidate above.
- Daily record: memory/2026-12-25.md (memory_record, commit 35152372)

## CANDIDATE / UNREVIEWED: A delivered reminder did not stop actions before the rules were read (2026-12-25)
- Root cause: After a compaction the reload reminder is only text. The controller sent other calls before the reads had returned, once in the same batch. Nothing refused them.
- Fix: SessionStart (`compact`) marks recovery pending. A PreToolUse hook checks calls while it is pending. PostToolBatch, which runs after the whole batch, records the returned reads. Exact behaviour and limits: docs/governance/codex-session-start-identity.md (Compact recovery).
- Fix commit: 83ee6562 (baseline 3ad4d035)
- Open limit, not in that document: a batch result that arrived after a later compaction would count for it; the hook reference does not rule that order out.
- Test evidence: 86 acceptance cases by the controller: 68 before the fix, 18 added after it, each before the rework that it checks; 85 pass on Windows and the symbolic-link case is skipped there. The 74 cases of commit 83ee6562 were run again on an export of the baseline: all 74 failed, because the guard did not exist. NOT CLAIMED: a native Claude Code compaction with the guard installed.
- Daily record: memory/2026-12-25.md (memory_record, commit 83ee6562)

## CANDIDATE / UNREVIEWED: Unrequested changes were committed before review saw them (2026-12-25)
- Root cause: The implementer did not have to list additions, and the controller committed before the review. The reviewer noted the attribute only under deviations.
- Fix: Implementer reports carry `additions`; the controller compares the diff with the request before a commit; the reviewer treats unrequested behaviour as blocking. These are rules without a tool.
- Fix commit: 83ee6562 (baseline 3ad4d035)
- Test evidence: Wording assertions only. On its first use the check found an unrequested refusal in this change that the implementer had reported as `none`; it was removed before the commit.
- Daily record: memory/2026-12-25.md (memory_record, commit 83ee6562)

## CANDIDATE / UNREVIEWED: Three roles could exceed the owner's order without anything stopping them (2026-12-25)
- Root cause: A product case counted 7 actions outside authorization. Nothing ran before `gh pr ready` or `gh pr merge`; a worker could return an unrequested deletion or shared-code change inside an allowed file and stay silent about it; a rework order could drop an exclusion; the Claude reviewer's hook covered Bash only, so it could read outside its folder.
- Fix: `pr_release_steps` plans Ready and merge from live state in the owner's order and has a guard for direct calls. `work_order` keeps exclusions across rework and applies a patch only with a decision bound to the exact order and patch. `review_sandbox` has a review scope that limits Read, Grep, Glob and Bash.
- Gotcha: Claude Code silently skips an agent's own hook when the folder is not trusted; one probe then read a file outside the scope. Start the reviewer from a trusted checkout and probe a refusal first. Bash and PowerShell need separate escape rules. Replaying commands that agents really used found the most common missed form (`env -u GH_TOKEN gh pr merge`), which hand-written tests and a review had missed.
- Limits: guards against mistakes, not a security boundary; a new work order with `previous: null` is not detected; the pull request guard is not installed anywhere.
- Fix commit: 3aed32d6 (first version 690e27e0, baseline e6779b3c)
- Test evidence: 361 affected cases pass on Windows, including the real sandbox; 104 of the first acceptance cases failed on the baseline. A live Claude run was refused Read, Grep, Glob and an unlisted command outside the scope. Replay of 20,928 past commands: 277 refused, all direct Ready or merge calls. NOT CLAIMED: the pull request guard running as an installed hook, or a product case under these guards.
- Daily record: memory/2026-12-25.md (memory_record, commit 3aed32d6)

## CANDIDATE / UNREVIEWED: Delivery applied patches whose headers did not account for every row (2026-12-26)
- Root cause: `_apply()` in `orchestrator_delivery` trusted `git apply --check`. Git accepts a second file section whose `diff --git` line is spaced or missing, and it drops rows beyond the hunk count without an error. A delivered patch could lose a line and still count as applied. The work-order route already had a strict check, but delivery did not use it.
- Fix: The strict section and hunk check moved to `orchestrator_delivery`; both routes use the one copy. Malformed patches are refused before any file changes, also in check-only mode. An empty new file has no hunk; it is accepted with its mode line alone or with one index line that names the empty blob; git shortens each id on its own, so their lengths may differ. A patch still needs at least one hunk somewhere, as before. Rows that follow a '\ No newline at end of file' marker of their own side are refused, because git would join them to the row before it. The 'dissimilarity index' line of a rewrite is accepted directly before the index line of an existing file. Earlier versions of the fix refused some of these forms.
- Gotcha: A reviewer sees the resulting change, not the rows that git ignored, so review alone does not notice a lost line.
- Limits: Unapproved files were refused before this fix too. Whether an earlier delivery lost a row was not investigated.
- Fix commit: d70a5eca (dc75c8c5, 0bdd1674, 08f41366, be87dc57, first version dba4e8ad, baseline e468785c)
- Test evidence: On Windows, 95 sealed cases by the controller pass (24 of the first 40 fail on the baseline), including patches that git itself wrote for random LF and CRLF text; 76 delivery (1 skipped), 195 role-guard and 124 retry, large-repo and dispatch-integration cases pass.
- Daily record: memory/2026-12-26.md (memory_record, commit d70a5eca)

## CANDIDATE / UNREVIEWED: Two header mistakes made a whole worker patch unusable (2026-12-26)
- Root cause: A worker returns its patch as text. Twice a correct change was refused because of its headers only: a space before a `diff --git` line, and a new file without its `new file mode` line. The only answer was to run the worker again.
- Fix: `request_patch` repairs exactly these two mistakes before the usual checks and reports each repair with the digests before and after. A spaced header is repaired only on evidence in the patch text: it is the first section, the section before it creates a new file, or a mode or index line follows it. When a repair would push the text over the 48,000 bytes that delivery accepts, the patch stays as it came. A section whose path has whitespace is never repaired, because git can read the part after the space as a date and write another file. A spaced header of an edit is repaired only when that file exists; without the repair git can apply such a section as a new file. A mode line is added only for a section with one hunk when disk, index and HEAD all lack the file. Anything unclear stays as it came and meets the same checks as before; both routes refuse it since #596 (e2274d5b).
- Gotcha: The first version trusted the hunk counts; a too small count could turn file content into a second file section. `stat.IO_REPARSE_TAG_MOUNT_POINT` exists only in Python on Windows; a draft of the fix used it and would have failed on Linux. A later version compared with the content of the earlier file; a worker can change that file during the run and restore it with the same timestamp, so the owner chose to drop that rule (option A).
- Limits: A plain spaced header after an edited file stays unrepaired; both routes refuse it since #596. One natural repair of the G4-W2 round would no longer happen. With a wrong hunk count, a spaced context line directly before a bare mode or index line, or directly after a new-file section, can be taken for a header; no change in applied content was found. File headers with carriage returns are not repaired.
- Separate finding, fixed by #596: delivery relied on `git apply` alone, which also accepts a spaced second header as a second file section.
- Fix commit: a7c87ab7 (96c87075, delivery size limit ed0e890e, size limit fc0071de, option A 785c5a7e, first version 63525404, baseline e468785c)
- Test evidence: On Windows, 60 sealed cases by the controller, 66 native-work (1 link case skipped), 190 role-guard and format-retry and 30 delivery cases (1 skipped) pass. NOT CLAIMED: fewer reruns or lower cost in general.
- Daily record: memory/2026-12-26.md (memory_record, commit a7c87ab7)

## CANDIDATE / UNREVIEWED: Codex continuation and closeout accepted evidence that did not prove the work (2026-12-28)
- Root cause: Closeout of a session that claims a pytest run did not check that the stored result came from the report the session names. Continuation could start another model or test run without asking for admission again, and could go on after a pytest process whose end was not confirmed.
- Fix: For such a claim the stored result is read again from the named report and must be equal; a text report also needs exactly one summary, at its end. A launcher can supply admission and budget checks that are asked again before later starts. An unconfirmed end of a pytest process stops retries and the next unit.
- Gotcha: Two review fixes broke valid work and needed a further fix: older ledgers with a wider allowlist could not resume, and a command that writes both XML and console output was refused. Test old records and normal commands whenever a check becomes stricter.
- Limits: This entry is a summary. The exact rules, with their exceptions for older and interrupted receipts, are in `shared_closeout_ownership.py`, `orchestrator_delivery.py` and `tests/test_codex_closeout_consistency.py`.
- Fix commit: b1835284 (c00d193a, 438e3262, d20f31a2, 3903673d, 7a0b2c6a, earlier 442b533e, 79665ebf, 6159421e; baseline e0d6d821), merged as f68bebbd
- Test evidence: Pull request CI on b1835284 and main CI run 52195010798 on f68bebbd passed. A local Windows run of 778 closeout cases on the final version was reported as passing, but no receipt was kept, so it cannot be checked from this repository.
- Daily record: memory/2026-12-28.md (memory_record, commit b1835284)

## CANDIDATE / UNREVIEWED: JUnit pass counts came from suite totals and could be too high or too low (2026-12-28)
- Root cause: Under a `<testsuites>` root the ingestor added up tests minus failures, errors and skips of every suite, although a parent suite can already include its children. With Node 22.16.0 one skipped leaf under one, two or three passing parents gave 0, 1 or 2 passes. In the other direction, Node counts a failed child suite, and a nested todo or skipped test that fails, as both a failure and a skip; subtracting both hid a real pass.
- Fix: Nested suites are counted once and Node's double entry is taken off once. A passing Node parent is not a test that ran: when every leaf is skipped the result is zero passes and quick closeout refuses it. The owner chose that meaning (#499 comment 8136174613).
- Gotcha: Do not require the totals of a report to agree with its rows. Real pytest reports, for example a test that passes and then skips in teardown, and Node reports disagree and are valid. Do not guess from message text whether a failure belongs to the product; each review found another wording.
- Limits: Node 22 leaves a failure that only the parent test has out of the report, before and after this fix. Fresh reports of Jest, Vitest, Surefire, Gradle, Go and .NET were not run; only fixtures of their format were read.
- Fix commit: 880d5c977af3d1ba501ea42e8cf6ead160bc8dc5, merged as a45e54b0
- Test evidence: Pull request CI passed on 880d5c97 (11 passed, 1 skipped). Local comparison runs kept no receipt.
- Daily record: memory/2026-12-28.md (memory_record, commit 880d5c97)

## CANDIDATE / UNREVIEWED: Codex workers could start sub-agents although the feature was switched off (2026-12-28)
- Root cause: The worker command disabled the old feature flag `multi_agent`. In codex-cli 0.180.0-alpha.5.1 that flag controls only a fallback; the model can choose the newer sub-agent tool. Its usage is not attributed, so the dispatch check held the run.
- Fix: The command also sets `agents.enabled=false`, which removes the tool.
- Gotcha: Codex prints a deprecation message for the old flag that names the new setting. The framework already filtered that message as harmless. Read a deprecation message before filtering it.
- Limits: Checked with one CLI version on Windows. A user configuration that enables `multi_agent_v2` was not tested; according to the message it would override the setting.
- Fix commit: 13202fb0
- Test evidence: Two of four real deliveries were held for this reason. A direct comparison on the real CLI started a sub-agent with the old command and answered that no such tool exists with the new one. 758 dispatch cases pass locally; no receipt was kept.
- Daily record: memory/2026-12-28.md (memory_record, commit 13202fb0)

## CANDIDATE / UNREVIEWED: A worker patch with a wrong hunk count stopped a delivery at once (2026-12-28)
- Root cause: Git accepts a diff whose hunk has more rows than its header declares and ignores the rest. The strict local check then refuses it with `patch hunk length mismatch`. Only errors that Git reports were asked for again, so this one went to HOLD after the first answer, twice on one day.
- Fix: This exact message now uses the existing single re-request, with the same budget, admission and guard checks and a fixed hint. The strict check and all other local refusals are unchanged; a second format failure holds and nothing is applied.
- Gotcha: On Windows a test that sends a patch to git in text mode changes the line endings, and git then refuses it for another reason. Send bytes.
- Limits: Checked with controlled replies, not yet with a natural miscounted patch. The same message can also mean a hunk without a change.
- Fix commit: 1f2b9c9705a25f5a0c167dd14ff81e7ae017805a
- Test evidence: Local Windows runs: 5 cases frozen by the controller before the fix (2 failed on 6af6cd51), 71 adjacent cases and 196 delivery cases (Python and Node) finished without a failure. No receipt was kept.
- Daily record: memory/2026-12-28.md (memory_record, commit 1f2b9c97)

## CANDIDATE / UNREVIEWED: A delivery test failed only on hosted CI because pytest printed more text (2026-12-28)
- Root cause: pytest prints multi-line assertion details when `CI` or `BUILD_NUMBER` is set. Delivery does not qualify that output, so the stale-candidate case passed locally and failed on hosted CI.
- Fix: The test no longer depends on these variables.
- Gotcha: Before a push, run a case that reads pytest output once with `CI=true`.
- Fix commit: 128f0e79, merged as 6af6cd51
- Test evidence: Main CI run 52246385905 on 6af6cd51 passed (7 passed, 5 skipped).
- Daily record: memory/2026-12-28.md (memory_record, commit 128f0e79)

## CANDIDATE / UNREVIEWED: A delivery stopped when core.autocrlf and the project's line-ending rules disagreed (2026-12-28)
- Root cause: The integration preview runs a plain `git apply` in a temporary directory. That command reads .gitattributes only from the work tree, not from the index, and the directory had none. The preview then wrote other line endings than the real worktree, and the equality check stopped with `integrated candidate differs from the approved proposals`. It happened with autocrlf=true in an LF project, which is the Git for Windows default, and also with autocrlf false or input in an eol=crlf project.
- Fix: The preview gets the .gitattributes files of the root and every folder above an approved path. The equality check is unchanged.
- Gotcha: Test fixtures that set core.autocrlf=false with an LF rule hide this. Test both settings, and compare with literal expected bytes.
- Limits: Checked with controlled replies on Windows, not yet with a real worker delivery.
- Fix commit: 15323daeb3457bac71f0036ec7de5b6c1fcd2f8a
- Test evidence: Local Windows runs: 8 of 19 new cases failed on f9dc73d7; all 19 pass at the fix, with 85 other delivery and 110 Node cases. No receipt was kept.
- Daily record: memory/2026-12-28.md (memory_record, commit 15323dae)

## CANDIDATE / UNREVIEWED: A Stop hook killed after its completion marker blocked every later session (2026-12-31)
- Root cause: Closeout published the completion marker first and the receipt later. A process killed between the two left R2 ownership on HOLD, and no command could finish it because the receipt proof never existed.
- Fix: A protected direct closeout seals the recovery evidence before the marker and stores its digest in the marker. `recover-interruption` then releases that exact reservation once. Sealing is best effort; a normal closeout is unchanged when it fails.
- Gotcha: Several partial reviews passed a version that did not repair the original incident. Reproduce the incident by killing a real process first, then review the whole change. Two existing tests injected a failure into `Path.replace`; after the code moved to `os.replace` the injection never fired. Rerun the older tests after the last edit and check that the fault really happens.
- Limits: Exits before the marker, handoff closeouts and markers without sealed evidence stay on HOLD, including the older incident. Recovery is a manual command. Not run: a native 30 second Stop timeout, macOS, Linux, power loss.
- Fix commit: 4580460c49dbf3ffc161f95ec1db165c3770b28b
- Test evidence: Local Windows runs at 8b86e73b: 2,252 closeout tests passed, including process exits at seven points. No receipt was kept.
- Daily record: memory/2026-12-31.md (memory_record, commit 4580460c)
