# AUTO-01a / AUTO-02a — WIP dual queue and Mission batch pre-authorization (CANDIDATE)

**Historical status at drafting:** CANDIDATE / NOT ADOPTED. This file proposes policy text. It changes
no rule in force, grants no authorization and enables nothing. The PLAN WIP rule
(at most 2 Framework candidates, every waiting PR counted) stays in force until
the Owner adopts this text **and** separately enables it (§3).

**Capacity amendment (Owner 2026-12-21, WIP4-01/02):** The original policy
was adopted on 2026-12-18; adoption did not enable the dual queue. The Owner
selected dual **4/4/8** on 2026-12-21. Sections 1.2, 1.4 and 1.10 below reflect
that capacity amendment. Historical AUTO-00/01c dual baseline was **2/4/6**;
default-old admission and rollback remain **2**. This amendment neither enables
dual nor changes worker capacity, grants, maintenance classification or merge
authority. The original candidate status and baseline remain historical evidence.

**Basis:**
- AUTO-00 T0 reconcile, [#499 comment 7834576441](https://github.com/Gavin0099/ai-governance-framework/issues/499#issuecomment-7834576441),
  on `main@b7d14084`. Frozen fixture baseline sha256 `72df240b…6b3f0cda`.
- Slice plan, [#499 comment 7827244503](https://github.com/Gavin0099/ai-governance-framework/issues/499#issuecomment-7827244503).
- Owner design direction of 2026-12-18 on the eight AUTO-00 decisions. That
  direction authorizes this candidate and its read-only or isolated
  verification. Adoption, implementation, enablement and merge remain separate.

**AUTO-00 facts this candidate must resolve:**
- **T1.** The coded admission check (`O300.admit`, `plan_current_state.py:215-244`)
  runs only for `o300`-prefixed IDs or when the Controller explicitly passes the
  O300 action (`orchestrator_status.py:802-808`; `docs/agent-run-and-quiet-watch.md`
  §O300 WIP: "Unmarked generic packets retain their existing behavior").
  Framework slices are therefore admitted by hand.
- **T2.** The check requires Bookstore-Scraper coverage (`plan_current_state.py:179-182`)
  and counts its 10 open Drafts. Live result `global=11` with zero Framework PRs.
  The PLAN has counted only the Framework since the 2026-12-14 Owner ruling.
- **L0/L1.** Two CI-green PRs that only wait for the Owner hold both slots, and
  CI state is not an input (green, red and absent all count 2).

## 1. AUTO-01a — WIP policy candidate

### 1.1 States

Every candidate in the governed scope is in exactly one state in the single
global inventory. It leaves the inventory only by merge, or by a current,
recorded Owner decision to exclude it. Closing, re-opening, renaming, splitting
or moving a PR is a PR event, not a state transition: the work stays in the
inventory in its current state.

The existing inventory invariants are kept unchanged:
- One identity per candidate across agents, sessions, worktrees and windows.
  Independent candidates are counted separately; a candidate of unclear scope is
  counted conservatively.
- A published candidate is bound to its PR by exact PR number and full HEAD.
  Independent PRs are never grouped by title, branch or shared HEAD. Every open
  PR in the governed scope that is not bound to a candidate counts separately,
  as Active.
- Missing sources, stale links, truncated queries or unverifiable identity give
  UNKNOWN.

| State | Meaning | Counts against |
|---|---|---|
| **Active** | Being implemented, tested, reviewed, repaired, or waiting for a required check or acceptance that is not yet complete. Includes unpublished work, Draft PRs and local HOLD. | Active limit |
| **Ready** | Engineering acceptance complete (§1.3). The only remaining step is the Owner's exact-HEAD merge decision. | Ready limit |
| **Parked** | Paused by a current, explicit Owner decision with a reason and a review time no more than 30 days ahead. | Neither limit; stays listed |
| **Merged** | Merged into the base branch. Leaves the inventory. | — |

Waiting for an Owner merge decision is **Ready**, never Parked. Parked is never
inferred from a label, inactivity, Draft status or a bot author. A park that has
expired, was revoked, or whose Owner decision cannot be verified releases no
capacity: admission is UNKNOWN for new starts until the Owner reviews it, as
the current gate already does. Finishing other admitted work is not affected.

### 1.2 Limits

- Active ≤ 4. Ready ≤ 4. Active + Ready ≤ 8 (enabled dual only).
- A new start requires Active < 4, Ready < 4, Active + Ready + 1 ≤ 8
  and a complete, fresh inventory. Counts are effective candidate counts after
  deduplication and any separately enabled maintenance exemptions.
  **When Ready is full, no new work starts**, even if Active has room.
- One trusted Controller serializes admission and state transitions. No
  distributed scheduler, lock or second ledger. The global WIP limit is not the
  per-Run-State worker limit, and neither is derived from the other.
- UNKNOWN never starts new work. The existing finish exception is unchanged:
  the exact admitted packet may still repair, test, review and deliver at
  capacity or during an outage. The finish exception is a WIP-admission
  exception only. It grants no route, push or merge authority, and every
  operation under it still needs current authorization.

### 1.3 Ready admission

The Controller moves a candidate from Active to Ready only when it has verified
**all** of the following from T0 sources (GitHub, Run State, receipts). A
worker's report, a label or a title is not evidence.

1. The candidate's authorization and scope are current and verified, and the
   change stays inside that scope.
2. Implementation and required tests are complete for the authorized scope.
3. A completed independent review is recorded for the exact HEAD, by a reviewer
   distinct from the implementer, under the applicable review criteria, with an
   accepting verdict and no unresolved blocking finding. A review that is still
   running, partial or not bound to the HEAD does not qualify.
4. The required check set on the base branch has all succeeded on that HEAD.
5. Current-base integration evidence is checked at merge time for the next
   candidate under the Merge Authority Contract, not as a Ready condition.
6. No side effect is unconfirmed. `--reconcile` reports `liveness: UNKNOWN` by
   design, so `reserved_count = 0` alone is not enough: the Controller must also
   confirm that no invocation for the candidate is still running and that the
   effect of every attempt is known. An attempt whose effect is unknown keeps
   the candidate Active, even if its HOLD reason is recorded.
7. Receipts for 1–6 are traceable from the candidate.
8. The only remaining step is the Owner's merge authorization.

Moving to Ready frees an Active slot. Nobody may mark unfinished work Ready to
free capacity. The same checks are repeated whenever §1.4 applies. Every move
to Ready, including a return after §1.4, needs a free Ready slot. A candidate
that qualifies while Ready is full stays Active, and counts as Active, until a
slot frees; new starts are already frozen while Ready is full (§1.2).

### 1.4 Invalidation and return

Amended 2026-12-18 by Owner instruction (relayed); amendment adopted only when the Owner accepts this PR.

- A change of HEAD, required check set or result, authorization, dependency or
  integration evidence (other than the base-only advance below) revokes Ready at once. The record is kept and the
  candidate returns to Active for finishing.
- If a return makes Active exceed 4, new starts freeze. Finishing continues under
  the finish exception. Nothing is dropped, re-dispatched or parked by the
  Controller.
- **Base-only advance (HEAD unchanged).** Base drift keeps the candidate Ready.
  Before merging the next candidate, refresh its integration evidence for the
  current target tip under the unchanged Merge Authority Contract. If refresh
  requires a branch update, HEAD changes and Ready is revoked under the first
  bullet. A failed refresh returns that candidate to Active.
- *Consequence, stated for adoption:* refresh only the next merge candidate;
  do not rerun integration CI for every remaining Ready PR as main advances.
  Existing exact-HEAD review, checks and Owner attestation conditions remain.
- A Ready candidate does not satisfy a dependency on its merged result. A slice
  that needs it waits for the merge.

### 1.5 Governed scope (resolves T2)

- Admission counts the repositories named by the **current Owner scope
  decision**, read from one declared source in PLAN. Today that is the
  Framework only (2026-12-14 ruling, review 2026-12-28).
- Neither Framework-only nor Bookstore coverage is hard-coded. Restoring
  cross-Consumer counting is a new Owner scope decision, not a code change.
- The 10 Bookstore Drafts are not parked, closed or modified to work around the
  mismatch. Consumer PRs are untouched.
- A missing or unreadable scope declaration gives UNKNOWN. A passed review date
  raises a review item and keeps the last Owner-decided scope. It never widens
  or narrows scope by itself.

### 1.6 Applicability (resolves T1)

Every Controller start of a new candidate in the current Owner-declared
governed scope (§1.5; the Framework today) goes through the same admission
check, whatever its task ID. The ID prefix only names the work. It does not
decide whether admission applies. A dispatch that would start new governed work
without an admission decision is held before reservation.

### 1.7 Controller operations are not candidates

Inventory, status queries, PLAN reconciliation, CI queries and Controller
scheduling are not development candidates and take no slot. The PLAN sprint row
that records the inventory itself is one of these. If such work produces a code
change, an independent delivery or a PR, that output is a candidate and counts
under §1.1. Labelling development work as Controller housekeeping is forbidden.

### 1.8 Maintenance classes

Until the Owner adopts a passive-maintenance policy (AUTO-03a), a Dependabot or
other bot PR is counted like any other PR. The bot author or a label never
exempts it.

### 1.9 Rollback

Disabling the dual queue restores the whole current rule, not only its limit:
every Ready candidate counts as Active again; Owner parking keeps its current
conditions (verified decision, reason, review within 30 days); conservative
counting and UNKNOWN on incomplete reconciliation apply. If the restored count
exceeds 2, new starts freeze and existing work finishes. No candidate is lost,
re-dispatched or parked by the Controller.

### 1.10 Acceptance for AUTO-01b (frozen AUTO-00 baseline; WIP4 capacity amendment)

| Baseline case | Required after AUTO-01b |
|---|---|
| L0: two waiting PRs block an independent start | Two **Ready** PRs plus Active < 4 and total + 1 ≤ 8 allow the start |
| L1: CI state is not an input | A failed or missing required check keeps the PR Active |
| P1, P2 (finish at capacity), P3 (Owner parking) | Unchanged |
| N1–N6 (offline, stale inventory, coverage, park review, stale HEAD link, relabel) | Unchanged; N3 now uses the declared scope (§1.5) |

WIP4 acceptance adds 2→3 and 3→4 starts, Active=4 blocking the fifth,
Ready=4 blocking starts even at Active=0, and returned/over-limit work finishing
under its original eligibility and current operation authority. Four independent
candidates require serialized Controller inventory/budget refresh before each
start; this is no cross-Packet global reservation guarantee. With 4/4/8, normal
starts can reach total 7; total 8 is a ceiling, not a fill target.

New negatives: fake Ready (missing review or CI evidence), wrong HEAD, failed or
missing merge-time refresh for the next merge candidate (base-only drift keeps Ready, §1.4),
Ready full, Active over limit after return, incomplete inventory,
restart, duplicate ID, and a dependency on an unmerged Ready candidate.

## 2. AUTO-02a — Mission batch pre-authorization contract

### 2.1 The grant

A Mission grant is one document the Owner authorizes by a durable, explicit
statement that identifies its exact bytes (a sha256, or a path at a commit). It
contains:

1. Mission ID, the Owner's statement (source link), issue time and expiry.
2. Approved slices with priority and dependencies.
3. Per slice: repository, allowed paths, forbidden operations.
4. Allowed tools and model capabilities, and the fallback.
5. Implementation, test, independent review and acceptance conditions.
6. Repairs and retries allowed within the original scope.
7. Whether commit, push of the slice's own branch, and PR creation are allowed.
8. Token, Credits or cost limits per slice and the shared Mission budget, and how
   unknown usage is treated.
9. Stop, revocation, resume and local-HOLD conditions.

**A field that is missing grants nothing.** Missing information never widens
authority.

### 2.2 Representation (reuse; no new engine)

Each Task Packet created under the grant carries a `## mission authorization`
section with the Mission ID, the grant digest and the slice ID. Isolated check
on `main@b7d14084`, reproducible with
`python -I artifacts/experiments/auto-01a-02a-candidate-20261218/verify_grant_section.py`
(temporary directory only; exit 0 when V1–V3 hold):

- **V1.** A packet with that extra section still evaluates `READY`. The parser
  reads only `## identity` and `## routing`.
- **V2.** The approved digest binds the whole packet. Changing one byte of the
  grant section makes `advance` refuse ("Task Packet differs from the
  independently approved bytes") with zero dispatches.
- **V3.** The grant section is not interpreted. A packet whose text said
  `merge: allowed` still advanced. Enforcing expiry, paths, budget and
  operations is therefore the Controller's check before dispatch, which is
  AUTO-02b.

Task Packet, approved digest, Run State, `plan_current_state` and the existing
authorization records are reused. A minimal compatible extension is proposed
only if AUTO-02b shows a required field cannot be expressed.

### 2.3 Decision matrix

| Situation | Covered by a valid grant? | Otherwise |
|---|---|---|
| Start the next approved slice within dependencies, budget and §1.2 capacity | Yes | — |
| Repair or retry expressly allowed by the grant, inside the slice's scope and limits | Yes | — |
| Commit, push the slice's own branch, open its PR | Only if the grant says so | Not done |
| Model or tool fallback listed in the grant | Yes | Not done |
| Move a candidate to Ready (§1.3) | Yes, by the Controller from T0 evidence | — |
| Path, model, operation or slice budget outside the grant; unknown slice usage | No | Local HOLD for that slice |
| Shared Mission budget unknown or exhausted | No | No new start for any slice of the Mission |
| Exact-HEAD merge | No (§2.6) | Separate Owner statement |
| New architecture direction; relaxing safety or acceptance | No (§2.6) | Separate Owner decision |
| Classify a bot or memory PR outside WIP | Only under an adopted AUTO-03 policy | Counted as usual |
| Grant missing, expired, revoked or unverifiable | No | No new start; §2.5 |

The grant's budget is checked against the existing budget records. No second
budget ledger is created.

### 2.4 Rolling replacement

Within a valid grant, budget, dependency set and §1.2 capacity, the Controller
starts the next eligible slice without asking again. Asking again for an
operation the grant already covers is a repeated request under M5.

### 2.5 Expiry and revocation

After expiry or revocation no new slice starts and no new operation runs under
the grant. An invocation already running is allowed to end and is reconciled;
the Controller then stops at the last safe, authorized checkpoint and records
it. Continuing needs current authority from another source; the finish
exception does not supply it (§1.2). A local HOLD stops only that slice.

### 2.6 Never covered by a general Mission grant

- Merging an unknown, future or unreviewed HEAD.
- A major architecture direction outside the approved scope.
- Relaxing security rules, governance contracts or required acceptance.
- Credential changes, production deployment, hardware operations and other
  high-risk actions.
- Paid execution or budget increases that were not approved.
- Unauthorized Consumer or production-environment changes.

Merging keeps the five conditions and exact-HEAD authorization of the Merge
Authority Contract. The Owner may authorize several identified candidates in
one statement, but never an arbitrary future HEAD.

### 2.7 Maintenance work

Dependabot and memory-record work need not be asked about item by item forever.
The Owner may adopt, in advance, an explicit and bounded classification and
disposition policy (AUTO-03a, AUTO-03b). The Controller applies an adopted
policy. It does not decide on its own that a PR is outside WIP, and it never
merges.

### 2.8 Acceptance for AUTO-02b

Negatives: expired grant, revoked grant, path, model or operation outside the
grant, unknown slice budget (local HOLD), unknown shared Mission budget (no new
start), global HOLD, unapproved dependency, tampered grant section, and no
eligible slice (stop). Positive: a held slice does not stop an
independent eligible slice (reuse the B1 result, do not redo it).

## 3. Adoption, enablement and order

- **Adoption:** the Owner adopts this exact text by an explicit statement that
  names the file at a commit (or the PR HEAD). Adoption is not enablement.
- **Enablement:** each stage below is implemented default-old (shadow
  reporting only) and changes live admission only after its own explicit
  enablement decision, which may be given together with that stage's merge
  authorization. PLAN WIP text changes in the same step as the enablement it
  describes. Until a stage is enabled, the current PLAN rule applies to it.
  AUTO-01b front changes live behaviour (scope source, applicability, meta row),
  so it has its own enablement decision and does not enable the dual queue.
- **Order:** AUTO-01b front (§1.5 scope, §1.6 applicability, §1.7 meta row) →
  AUTO-01b back and AUTO-01c (§1.1–§1.4, shadow first) → AUTO-02b → AUTO-03a and
  AUTO-03b → AUTO-04a and AUTO-04b. Each step needs its own applicable
  authorization. Other authorized work continues under the current rule.
