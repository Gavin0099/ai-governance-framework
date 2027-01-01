# Running an agent slice and watching it quietly

How to hand a coding agent one approved slice and get told only when something
needs you. The tools already exist: `codex exec` (or any agent CLI), the agent's
own exit, `git`, `gh`, and the harness's background-task notification. The O300 section describes the scoped dispatch check. The general watch
practice remains report-only.

## 1. Run one slice

Give the agent the goal, the approved scope and DONE in the prompt. Do not
restate governance rules; the repo's instruction files carry them.

```text
<goal>.
Approved slice: you may edit, build, test and commit on the current branch `<branch>`; do not push.
DONE = <observable check, e.g. `dotnet test <project>` passes> and the change is committed. Report the result when done.
```

```bash
codex exec --json -C <repo> -s workspace-write --add-dir <git-dir> -o <out>/last.txt "<prompt>" > <out>/run.jsonl 2> <out>/run.err
```

- The `workspace-write` sandbox keeps `.git` read-only. For a slice that may
  commit, keep the git directory outside the workspace
  (`git init --separate-git-dir=<git-dir>`) and pass it with `--add-dir`.
- Start it as a background task and let the harness notify you when it exits.
  Do not poll it with `sleep`.

### Select the next approved unit

Take the expected units from the approved Mission and its acceptance items.
Include local diagnostics inside a slice. Keep an item visible even if it has
no Task Packet yet. Building this list by globbing existing packets would
silently drop exactly the work you need to find.

From the Framework root, give the read-only batch evaluator each approved
task ID and its packet. Use the ID alone for work without a packet.

```bash
python -m governance_tools.orchestrator_status --unit build=build/packet.md --unit local-check --unit review=review/packet.md
```

Each row contains the expected ID, status and diagnostic, in input order.
Exit 2 with rows means at least one ID has no packet, an unreadable packet or
an identity mismatch. Keep those rows as `UNKNOWN` and use the other results.
Invalid arguments exit 2 without rows. Exit 0 means all IDs were evaluated.
For full routing details, use `--task-packet` on the relevant packet.

Read each unresolved item alongside the independent results. A `READY` packet
has a free worker slot and at least one eligible route. A sibling can still
have an unresolved attempt in Run State. On resume, let the dispatcher advance
the eligible route and preserve any outstanding reservation for reconciliation.
Check current authority, budget and runtime before dispatch. For a diagnostic
without a packet, check its existing authorization and normal entry point. An empty `summary.next`
only describes the supplied packets. Account for the remaining acceptance
items before reporting that the Mission has no work it can run.

### Run Node product tests in foreground delivery

On Windows, use `orchestrator_dispatch --delivery-worktree ... --node 'C:\Program Files\nodejs\node.exe'`
with exactly one approved tracked `--test-file` ending in `.js`, `.mjs`, or `.cjs`.
The test path is refused before dispatch if it contains any of `* ? [ ] { } ( ) ! + @ |`.
Omitting `--node` selects the existing pytest path. The writable allowlist
cannot include `package.json` or paths under `node_modules` in a Node delivery.
The controller binds the executable path, SHA-256, version, platform and
architecture and retains the exact test arguments and up to 1 MiB per report
for both JUnit and TAP in each test audit.

Node v22.16.0 runs without test process isolation. A case named like the
approved file itself is disqualified, including a real test with that name,
because Node can emit the same case for a file that registers no tests.
Node's test, suite, pass, fail, skip and todo totals must exactly match the
JUnit rows, with zero cancellations. Flat tests and nested `describe` suites
can qualify with skips and todos. `t.test()` subtests, empty `describe` and
`describe.skip` are unsupported and refused when their totals differ. Mixed
structures can offset each other's counts. A pass requires exit code 0 and
at least one passing row with zero failures. Todos count as skipped in the
delivery summary.
Any JUnit comment beyond the eight footer entries disqualifies the run,
including late exceptions, unhandled rejections and `t.diagnostic()`.

TAP must have the version 13 header, matching totals, a numeric final
`# duration_ms` line ending in a newline, and one result line per test or
suite outside YAML diagnostics. Diagnostics open with `---` and must close
with `...` at the same indentation. TAP hook failures disqualify any run.
At exit code 0, every TAP failure row must carry a TODO directive.

Correction requires exit code 1 and a JUnit test-code `ERR_ASSERTION` for
every non-todo failure. Its first frame outside `node:` must point to the
approved test file. Environment diagnostics also disqualify correction.
Stack-frame lines in the message and sync or async suite-build frames
disqualify correction. Failure labels include enclosing names and must be unique.
Product code shares the runner process and can deliberately forge a report.
This option applies only to foreground delivery. The Codex Stop controller,
quick closeout, and session closeout do not run Node delivery tests.

### Reconcile a held reservation

An advance attempt is recorded as `RESERVED` before its adapter starts. If
the controller stops before it records the outcome, the attempt stays
`RESERVED`. The route then reports HOLD with "existing reservation requires
reconciliation", its dependents are blocked, and it is never replayed. Two
such attempts fill the Run State's two worker slots, so no other route can
start. Only the trusted controller that owns the Run State reconciles it.

1. Confirm that no advance invocation for this Run State is still running.
   Adapters run outside the Run State lock, so a live run can still record
   the outcome.
2. Read the attempt's `attempt_id`, `profile` and `reserved_at` from the
   ledger. Look for `dispatch-<attempt_id>.json` next to the Task Packet.
   Both dispatch adapters write it before they return an outcome. An adapter
   stopped before that point leaves none, so its absence does not mean
   nothing ran. One stopped while writing can leave a partial file. Its
   presence is adapter evidence, not a recorded outcome.
   `python -m governance_tools.orchestrator_status --task-packet <packet.md> --reconcile`
   lists held reservations with receipt state, the routes they block directly
   or transitively, and the next step.
   It also lists attempts recorded as `HOLD` with their recorded reason and
   receipt state. A held attempt is terminal for that Run State; it is not
   reconciled by changing it.
   It writes nothing and cannot tell whether an invocation is still running.
3. For a `--delivery-worktree` `test_candidate`, inspect the candidate
   worktree. Integration may have changed it before the stop. Delivery
   refuses to continue while that attempt is reserved.
4. Leave the reservation and the receipt in place. Do not change the status,
   add an evidence reference or delete the attempt. Advance cannot tell a
   hand edit from a recorded outcome. It accepts a hand-written `COMPLETED`
   with any evidence reference and releases the dependents. Delivery also
   checks the receipt of a completed attempt. In both modes a deleted
   reservation can replay the route without any warning.
5. To run the route again, create a new Run State from the template with a
   new main invocation, and prepare a Task Packet whose `run_state` names it.
   The changed bytes need a new approved digest under the applicable Owner
   decision. The new ledger binds that digest, the main invocation and the
   dispatch authority. No earlier outcome carries over, so routes that had
   completed are evaluated again under the usual authorization and dependency
   checks. With a new Run State, delivery refuses a worktree that still holds
   candidate changes. Keep the old Run State and receipts as the record of the
   interrupted attempt. The O300 rules below still apply.

### O300 WIP

Use `--ready OWNER/REPO#N HEAD REVIEW_REF` to request a T0-verified
Ready classification. The shadow output always reports the counts and hypothetical
start decision. AUTO-01c part 2 (Refs #499) applies the dual queue only while PLAN
enables it, as described below.

Required checks use the exact commit's GraphQL `statusCheckRollup.contexts`,
following every `pageInfo` cursor and verifying the total count. Ready requires
every context marked `isRequired(pullRequestNumber: N)` to pass, plus a match
within those contexts for each required `(name, app)` pair from branch protection
and rulesets. Names are case-insensitive; same-name requirements bound to
different apps must each be satisfied. Check runs must be `COMPLETED` with
`SUCCESS`, `SKIPPED` or `NEUTRAL`;
commit statuses must be `SUCCESS`. Empty/unreadable requirements, query errors
and incomplete rollups cannot qualify a candidate. Separate workflow contexts
are never collapsed by name or run ID.

The only switch source is the `WIP 條件（Owner 核准，已啟用）` section of
the Framework's PLAN, alongside the existing scope declaration. A later,
separately authorized enablement must update PLAN's WIP prose and add exactly:

```text
- 雙佇列：啟用；依據 YYYY-MM-DD Owner 裁決。
```

Use a valid calendar date in place of `YYYY-MM-DD`. The terminal punctuation,
spacing and wording are literal. `停用` in place of `啟用` explicitly disables
the queue; removing the declaration also restores the old rule. Code-fenced
examples are not declarations. Duplicate or malformed declarations, an unreadable
PLAN or a missing/ambiguous WIP section produce `mode=UNKNOWN` and hold new starts.
`mode_basis` identifies the PLAN line/decision, default-old absence, or error.

* `mode=old`: with AUTO-03a off, live `active=global`, `ready=0`. Every unparked candidate, including
  every would-be Ready candidate, counts against the existing limit of two.
  Shadow failures cannot change the old admission verdict, count, reason or decision.
* `mode=dual`: live counts reuse the verified shadow classification. A new start
  requires Active < 4, Ready + waiting < 4, total + 1 ≤ 8 and the same complete,
  fresh inventory (waiting is 0 unless enabled). A Ready
  candidate beyond the four available slots stays Active. Unverifiable shadow
  classification gives UNKNOWN; rejected Ready evidence leaves the candidate
  Active. Neither case can free capacity. `global` retains the original total
  count in both modes, for reconciliation rather than a second inventory.
* Rollback reclassifies all Ready and waiting candidates as Active on the next observation.
  Owner parking requirements and incomplete-inventory UNKNOWN are unchanged.
  A restored Active count above two freezes new starts. The exact admitted
  packet can still finish under the existing finish exception. Observation and
  rollback never discard, re-dispatch or park candidates, or write Run State.

Before merging the **next** Ready candidate, pass `--next-merge OWNER/REPO#N`.
Only that declared Ready PR receives a current-base integration refresh. GitHub
must show either that the exact, checked HEAD contains the current base, or that
the current merge-ref commit has exactly that base and HEAD as parents and passes
the same required checks (including app bindings). The PR's base and HEAD are
read again after refresh. Missing, failed or changed evidence returns that
candidate to Active; other Ready candidates keep their status after base-only
advance. This is a read-only snapshot, not merge authority: the Controller still
applies all five predicates of the existing Merge Authority Contract immediately
before merge. Not selecting a next merge candidate does not claim integration
freshness or merge eligibility.

For each required `(name, app)` pair, at least one matching source must exist
and all matching sources must pass. A binding (`app` other than `None` or `-1`)
accepts only same-name CheckRuns whose `checkSuite.app.databaseId` matches.
Other apps' CheckRuns and StatusContexts neither satisfy nor veto that pair.
GraphQL StatusContext has no reliable app identity, so it cannot satisfy an
app-bound requirement; this is a conservative limitation. An unbound requirement
includes all same-name CheckRuns (any app) and StatusContexts. Ready applies
these per-pair checks only within `isRequired=true` contexts and still requires
every such context to pass, even outside the independently collected pairs.
The tested merge commit retains the conservative rollup fallback: it applies
the same per-pair checks across the complete rollup without using `isRequired`.

Read-only verification against PR #553 confirmed `isRequired` on both head
`240a7f62` and non-head merge commit `86fab1a6`. On the head it marked exactly
the three branch-protection checks: Reviewer Handoff Policy Gate, Runtime
Governance Enforcement and Phase Gate Verification (app_id `15368`). On the
merge commit it identified the same three checks, each `SKIPPED`. This evidence
corrects the earlier network-blocked/unverified report; this remediation keeps
the merge fallback and does not switch it to `isRequired`.

The output labels checks performed by the tool separately from Controller
attestations: authorization and change scope, implementation completion, known
side effects, receipts, and only the Owner merge decision remaining. Reviewer
identity and independence are attested by the trusted Controller; review records
use the same account. For a linked local packet, persisted RESERVED or HOLD
attempts, or a changed packet digest, prevent Ready classification. A receipt
file by itself does not settle a reservation or prove no invocation is running.
These checks supplement, rather than replace, the Controller's T0 reconciliation
of all effects and receipts. Packetless units still require those attestations.

For a dependency on another candidate's **merged result**, add one optional
bullet in the Task Packet's `## identity` section:

```text
- depends_on_merged: OWNER/REPO#N
```

There is at most one such declaration per packet; a positive decimal PR number
is required. Parsing follows `target_repository`: only bullets, with the same
indentation, Markdown delimiters, whitespace and case-insensitive key handling.
A malformed or repeated recognized field rejects the packet with zero dispatches.
Paragraphs, comments, headings and routing JSON cannot declare this field.
The existing route `depends_on` graph only connects stages in the same packet;
it does not express a cross-candidate merge dependency. In **both modes**, the
new dependency is checked through GitHub's exact PR endpoint before any reservation.
Only a matching PR/repository with `merged=true`, closed state and a recorded
merge time satisfies it. Ready, open, merely closed, missing or unreadable results
hold dispatch without changing Run State. The finish exception supplies no
dependency or route authority.

Restart uses only the reconciled GitHub inventory, approved packets, Run State
and receipts; no process-local queue or second scheduler is introduced. The
Controller must restore the same complete inputs from those T0 sources. Existing
Run State locking and reservations prevent duplicate dispatch. In dual mode,
trying `--o300-start` again on a packet with existing attempts is held under that
lock: include it in inventory and use the exact-packet `--o300-finish` path.
An unresolved reservation remains Active after restart, including when a receipt
exists or a HOLD reason was recorded; it is never automatically retried.

Apply after explicit Owner activation and merge. Use the approved Mission
inventory above across **all** sessions, worktrees and repositories. One
controller must serialize starts, record each start in that inventory before
the next decision, and reconcile it on resume. If that cannot be confirmed,
omit `--complete-at`. The result is UNKNOWN and new work stays on hold.
This check takes a snapshot. It has no distributed lock or private work ledger.

For example, from the Framework root, inspect one active local candidate.
Replace the timestamp with the actual time of the complete reconciliation.

```bash
python -m governance_tools.plan_current_state --unit O300-F26 --complete-at 2026-12-14T03:00:00Z
```

* Supply each active global candidate as `--unit ID[=PACKET]`, including
  unpublished work, waiting, blocked and worker-complete work pending delivery.
  Use the same ID across sessions, one authoritative packet per ID, and separate
  IDs for independent candidates. Reconcile every in-progress sprint row by
  its leading ID. Missing or stale PLAN information cannot release a slot.
* Every repository named on the PLAN line `計數範圍：` in `WIP 條件` is
  queried automatically: the Framework only since the 2026-12-14 Owner ruling.
  `--consumer OWNER/REPO` is optional; if given, it must list exactly the
  declared repositories other than the Framework. Widening or narrowing the
  scope is an Owner decision recorded on that PLAN line, never a command-line
  choice. A missing or malformed line gives UNKNOWN. After its review date the
  result reports `scope_review_due` and keeps the declared scope.
  Bind a local unit to its published candidate with
  `--unit-pr ID OWNER/REPO#N FULL_HEAD`. For the same confirmed candidate
  spanning repositories, repeat the binding once per repository. Never
  group independent PRs by title, branch or shared HEAD. Each unmatched open PR, including
  Draft, counts separately. Resolve ambiguous matches before attesting
  completeness. Missing sources, stale links and truncated queries give UNKNOWN.
* `--complete-at` is the trusted controller's attestation that all sources,
  including local work without a packet, are reconciled. Use a zoned timestamp
  no more than five minutes old and refresh immediately on any change.
  Neither a new session nor an empty PR list establishes completeness.
* Only after verifying an explicit Owner decision for that candidate, supply
  `--owner-park ID DECISION_REF REASON REVIEW_AT` with a future zoned review
  time within 30 days. Keep the unit and exact PR link in the inventory.
  An expired decision needs review. Labels, inactivity and Draft never park
  work. The controller verifies Owner provenance and eligibility externally.
  Workers may not supply these inputs.

For both `orchestrator_dispatch` and its `--delivery-worktree` mode, pass the
same inventory plus **one** of the following and `--qualified-by REF` citing
the controller's verified scope, value basis, budget, dependencies, environment
and acceptance path. Keep the existing approved digest and route controls.

* `--o300-start ID` for a qualified new packet outside the active list.
  Requires a known Active count under two in old mode, or Active < 4,
  Ready + waiting < 4 and Active + Ready + waiting + 1 ≤ 8 with a complete fresh
  inventory in enabled dual mode. Waiting is 0 unless enabled.
* `--o300-finish ID` only for the exact active `--unit ID=PACKET` and existing
  authorized scope (repair, test, review or delivery). This remains possible
  at capacity and when other sources fail. It cannot restart parked work.

Admission applies, whatever the task ID, to every dispatch from a worktree
that belongs to the declared scope; without the inventory it is held before
reservation. A worktree belongs to the scope when any raw or effective
(`insteadOf`/`pushInsteadOf`-rewritten) fetch or push URL of any remote names
a declared GitHub repository, or, while the Framework is declared, when the
worktree contains the Framework itself. An unparseable URL, a Git failure, or
an unreadable scope declaration while a remote exists is held too. `O300-` IDs
without inputs are still held. Only a worktree with no remote and no Framework
content (a local scratch repository), or one whose every URL names an
undeclared GitHub repository, keeps its existing behavior. Both dispatch
adapters pass the worktree; a direct `advance` caller must pass it as well.
The Task Packet `## identity` section requires `- task_id: ID` and may include
`- target_repository: OWNER/REPO`. Declare the target for governed work: an
in-scope target requires admission even when the caller omits the worktree, and
any supplied worktree must match its declared target by Git remote identity or,
for the Framework, by both Framework marker files.
The target field accepts indentation, `-`, `*` or `+` bullets, extra horizontal
whitespace and case-insensitive field names. Only bullet lines are inspected:
the first token ends at a colon or whitespace, and surrounding Markdown backticks,
asterisks or underscores are stripped before comparing it to `target_repository`.
A recognized key requires `key: OWNER/REPO`; a malformed or repeated declaration
is rejected before reservation and never falls back to inferred identity.
Non-bullet comments, paragraphs and headings are ignored.
Declared-target remote identity accepts HTTPS, scp-style SSH and
`ssh://git@github.com[:PORT]/OWNER/REPO[.git][/]` URLs. Only `github.com` is
accepted. Each failed `remote get-url` lookup contributes no identity evidence
and does not erase the Framework markers or other readable URLs. A readable URL
is taken only from a configured fetch or push URL; Git echoing a remote name
when no corresponding URL is configured is not identity evidence. A declared
target matches when any readable remote identity names it, or when it is the
Framework and both marker files exist. Additional remotes naming other repositories
or using non-GitHub URLs cannot veto an established match. Without either matching
identity evidence or the Framework markers, dispatch is held. Missing or unreadable
remotes alone cannot prove a target match. These rules do not change the existing
admission inference for packets without a declared target.

Known limit: for packets without `target_repository`, identity is inferred, not
bound. A checkout with missing Framework markers and no matching remote can be
mistaken for outside the scope. The trusted controller must not dispatch governed
work from such a checkout. A WIP hold returns
exit 2 before reservation. A positive WIP decision grants no route, push or
merge authority. Recheck these assumptions when the portfolio or controller
changes, or when concurrent admission becomes possible.

GitHub's existing Full Test Suite runs the admission tests on pull requests.
A required check can constrain merge, but runs after PR creation and cannot
observe local candidates. A count-only blocker would also stall the existing
work needed to drain a full portfolio. Keep live admission at dispatch.

### WIP4 dual capacity and rollback

The Owner-selected dual capacities are Active **4**, Ready **4** (shared with
waiting units when enabled), total **8**.
The historical dual baseline was 2/4/6; default-old and rollback admission stay
at **2**. The fixed capacities live only in `plan_current_state.py`; PLAN chooses
the mode, not arbitrary capacity values. Capacity is neither worker count nor
authorization. The per-Run-State worker limit stays two.

Enablement still requires a separate Owner decision and matching PLAN wording.
In the existing `WIP 條件（Owner 核准，已啟用）` section, the declaration is:

```text
- 雙佇列：啟用；依據 YYYY-MM-DD Owner 裁決。
```

Use the actual decision date. Disabling it (`停用`) or removing the declaration
restores the old threshold on the next observation. Ready and waiting count as Active
again; existing work is preserved, never automatically parked or re-dispatched.
Above two, freeze starts and finish only exact original Packets with their
original eligibility and current operation authority. Finishing worker routes
alone does not remove a candidate from WIP; the Controller reconciles confirmed
delivery/merge or Owner exclusions before freeing capacity. Grant and maintenance
switches remain independent, including during rollback.

Use effective Active/Ready/waiting counts after deduplication and any separately enabled
maintenance exemptions, not raw `global`. A Ready HEAD/check/review failure returns
that candidate to Active. Base-only drift preserves Ready; refresh only the next
merge candidate. Ready + waiting = 4 freezes starts. Normal serialized starts may reach total
7; 8 is the ceiling. There is no new cross-Packet lock or shared budget ledger:
the trusted Controller must refresh inventory and its existing budget evidence
before each admission.

Default-old output retains its exact existing representation, including shadow
2/4/6. The frozen `plan_current_state_fd7e6d01.json` fixture records historical
summary overruns (human with 2–4 PRs, JSON with 4); WIP4 does not repair those by
changing old bytes. Existing within-budget summaries must stay within budget;
new dual summaries use Python character counts including the trailing newline:
human ≤700, JSON ≤850. This is separate from UTF-8 byte compatibility.
In dual mode, the ordinary inventory CLI projects the existing count, limit,
mode and blocking-reason fields. Reuse `--maintenance-details` for the full WIP
and maintenance observation; `observe`, `admit` and `advance` always retain full
evidence. No summary is used as a substitute for admission.

### Waiting for an Owner decision

Waiting classification is off unless PLAN enables it. Enable it only
after a separate Owner decision by adding this line to PLAN's existing
`WIP 條件（Owner 核准，已啟用）` section in dual mode:

```text
- 等待裁決分類：啟用；依據 YYYY-MM-DD Owner 裁決。
```

Use the actual decision date. Removing the line or setting it to `停用`
disables waiting. An invalid declaration blocks new starts. Write the line
exactly as shown.

The Controller supplies `--waiting OWNER/REPO#N HEAD REQUEST_REF` for each
publication of a linked, unparked unit. Each PR must be open and non-draft, have
matching HEADs in the inventory and live view, and pass the same required
checks as Ready. Any linked Run State must match its packet and have no
reserved or held attempts. The Controller attests that no engineering work
remains, the decision is new and necessary, the request states the options and
their impact, and the original authorization and budget are still valid. The
tool checks the marker line, not the meaning of the request. Work unpublished
from another computer is covered only by the Controller's complete inventory.

In a PR issue comment, state the options and their impact and include the
first line below with the full SHA. Supply that comment's URL as `REQUEST_REF`.
When the decision is made, add a PR issue comment containing the second line
with the same URL. The ordinary summary lists the waiting PRs;
`--maintenance-details` adds each request URL and the attested conditions.
The summary keeps every PR and every reason. With several different reasons, or
more than one repository in scope, it can exceed the summary size above.

```text
DECISION NEEDED for HEAD <sha>
DECISION ANSWERED for <request url>
```

An answer or a change that invalidates the evidence returns the unit to
Active on the next observation. A failed or possibly truncated query for one
entry also leaves its unit Active; a stale inventory, a failed PR list or an
unreadable Run State is UNKNOWN and blocks new starts. So is an entry for a PR
that is closed or outside the scope, as with Ready: remove the entry and any `--unit-pr` link to that PR. Leaving
waiting grants neither review acceptance nor merge authority. A waiting PR is refused as `--next-merge`. The merge step tool does
not read this class: it still needs an explicit Owner order for the exact HEAD.
Active has four slots, Ready and waiting share four slots with Ready first, and
the total ceiling is eight. A full pool blocks starts. When a slot frees up, the Controller recomputes
capacity and follows [Select the next approved unit](#select-the-next-approved-unit).
The Controller does this during its existing invocation.

### AUTO-03a passive maintenance shadow

AUTO-03a (#499) is **implemented, not adopted or enabled**. The
[policy candidate](governance/auto-03a-passive-maintenance-policy-candidate-20261220.md)
defines the proposed Dependabot-only GitHub Actions class. Both ordinary
`plan_current_state` output and the complete Controller inventory report a
`maintenance` observation for every open PR, including classification, reason
and HEAD. It requires App identity plus the `dependabot/github_actions/` branch,
base `main`, complete existing-workflow pin/version-only diffs and only Dependabot
commits. Exact-head CI failures return the PR to general WIP; pending/absent CI
is never reported as green or merge eligibility. Failed/truncated/unverifiable
evidence is `UNKNOWN` (no verified maintenance exemption) and counts normally.

With no declaration, the exception is off: existing live counts and admission
stay unchanged. `shadow_exempt_prs` uses the candidate cap of 1 for comparison;
`exempt_prs` is empty. `overflow_prs` lists qualifying PRs outside the cap; they
remain counted. A development Packet stays counted even when linked to a bot PR.
Neither author nor label alone exempts work, and inventory that produces code
or an independent delivery is development under AUTO-01a §1.7.

Only after separate Owner policy adoption, cap choice and activation, synchronize
the PLAN WIP wording and add one unfenced declaration to its
`WIP 條件（Owner 核准，已啟用）` section:

```text
- 被動維護：啟用；上限 1；依據 YYYY-MM-DD Owner 裁決。
```

Use the actual date and Owner-chosen positive integer. This switch is independent
of the dual queue. Enabled observations subtract only qualified PRs within the
cap from Active/Ready capacity; `global` keeps the original reconciliation count.
Overflow remains general WIP. A PR cannot also consume a Ready slot after being
exempted. The presentation-only view cannot infer capacity from PRs alone; only
the complete admission inventory applies exemptions. Malformed/duplicate
declarations or an unreadable/ambiguous PLAN source give UNKNOWN and hold new
starts; parsing is not proof of Owner provenance. Reconcile again after a HEAD,
CI, base or inventory change.

Rollback removes the declaration or uses `停用`, with matching PLAN wording.
Previously exempt PRs count again under the remaining queue mode; if over
capacity, freeze starts while preserving the existing exact-Packet finish
exception. Removing both switches restores the entire old rule. Observation
and rollback do not mutate PRs or Run State.

Under a separately authorized adopted policy the Controller may inventory,
inspect CI, post status or ask Dependabot to rebase/recreate only. It never edits
code, approves or merges. Code repair is ordinary counted work. Action SHA
updates require independent supply-chain review of upstream release sources;
merge still needs the Owner's per-PR exact-HEAD authorization and all five
merge-contract predicates. AUTO-03b memory-record PRs are outside this class.
### Mission grant (AUTO-02b, default-old)

AUTO-02a adoption does not enable grant enforcement. `advance` reports
`mission_grant.shadow` for packets carrying a Mission section. Its pure checker
is `governance_tools.mission_grant.evaluate_grant`; it reads no files, calls no
services and keeps no budget ledger. Existing WIP admission, route dependency,
reservation, caller authorization and review checks still apply. A grant cannot
make a WIP HOLD pass or supply the WIP finish exception with operation authority.

Use one UTF-8 document with one `## mission grant` section and one fenced JSON
object. The Owner's durable statement must approve the SHA-256 of the **entire
file's exact bytes**, including whitespace and newlines. The Controller verifies
the original statement and passes its digest and source separately; the packet's
digest alone is not Owner approval. Minimal complete example:

````markdown
## mission grant

```json
{
  "mission_id": "M-example",
  "owner_statement": "OWNER_DECISION_SOURCE",
  "issued_at": "2026-12-20T00:00:00Z",
  "expires_at": "2026-12-21T00:00:00Z",
  "tools": ["git", "python"],
  "models": [{"model": "primary", "capabilities": ["code"]}],
  "fallback": {"models": [], "tools": []},
  "mission_budget": {"unit": "tokens", "limit": 10000, "unknown": "hold"},
  "lifecycle": {
    "stop": ["Stop at a safe checkpoint on global HOLD or exhausted budget"],
    "revocation": ["Controller checks the current Owner revocation source"],
    "resume": ["Requires current authority and reconciled prior effects"],
    "local_hold": ["Hold only the affected slice"]
  },
  "slices": [{
    "slice_id": "build", "priority": 1,
    "dependencies": [],
    "repository": "OWNER/REPO",
    "allowed_paths": ["src/", "tests/test_example.py"],
    "allowed_operations": ["implement_patch", "test_candidate", "review_candidate"],
    "forbidden_operations": ["commit", "push_own_branch", "create_pr"],
    "conditions": {
      "implementation": ["Only the approved scope"],
      "test": ["The approved focused tests pass"],
      "independent_review": ["Independent accepting review of the exact candidate"],
      "acceptance": ["Original DONE criteria met"]
    },
    "repairs": {"allowed": true, "max_retries": 2},
    "permissions": {"commit": false, "push_own_branch": false, "create_pr": false},
    "budget": {"unit": "tokens", "limit": 5000, "unknown": "hold"}
  }]
}
```
````

This expresses all nine AUTO-02a §2.1 fields. Missing required fields, duplicate
JSON keys, invalid types or unverifiable Owner approval grant no authority.
Priority is ascending (ties use slice ID). Cross-candidate dependencies name
approved slice IDs or exact `OWNER/REPO#N` merged results, matching the existing
`depends_on_merged` identity format for a known PR. Slice references allow an
approved dependency to precede PR creation; the Controller verifies its merged
result from the existing packet/PR records. Unknown slice references and cycles
are invalid. Ready or merely closed never satisfies a dependency. Paths ending in
`/` grant that directory tree; other paths grant that exact file. Paths are
literal, case-sensitive repository paths, without globs, absolute paths or `..`.
The existing relative-path safety checks apply to both grant and requested paths.

Each Task Packet under the grant adds:

```text
## mission authorization

- mission_id: M-example
- grant_sha256: SHA256_OF_THE_EXACT_GRANT_FILE_BYTES
- slice_id: build
```

Replace the digest placeholder with 64 lowercase hex characters. Only bullet
fields declare these values, using the same indentation, bullet, key case and
Markdown-key normalization as `target_repository`. A malformed or duplicate
recognized field, missing field, duplicate section or variant section heading
gives a failed shadow decision and blocks when enabled. Paragraphs and comments
cannot supply fields. Additional prose such as `merge: allowed` adds no authority.
The independently approved **packet** digest continues to bind the whole packet,
including this section; a changed packet is refused in both modes.

The trusted Controller calls `advance(..., mission_context=read_current_facts)`.
The callback is refreshed before each reservation cycle, including after earlier
work settles. It returns these facts from existing records:

* `grant_bytes`, `approved_grant_sha256`, `approved_owner_source`: exact document
  bytes and independently verified Owner approval. The source must match
  `owner_statement`. Do not take approval from a worker or from grant text itself.
* `revoked` and `global_hold`: explicit current booleans; unknown blocks the
  Mission. Current UTC time is supplied by `advance`, never taken from a packet.
* `mission_usage` and `slice_usage` (keyed by slice ID): each snapshot has `unit`,
  `used`, `complete: true` and a nonempty `evidence_ref` to the existing record.
  Units are `tokens`, `credits` or `usd`; only finite nonnegative values qualify.
  Completeness includes all relevant agents, operations and outstanding effects.
* `dependencies_merged`: Controller-verified current booleans keyed by the
  grant's slice ID or exact merged PR identity. A packet's `depends_on_merged`
  must also be explicitly listed among its slice's approved dependencies and
  continues to pass the existing T0 merged-result check. No new network query
  is introduced by the grant checker.
* `conditions_satisfied` (keyed by slice ID): Controller verification that the
  requested operation meets the grant's applicable implementation, test, review,
  acceptance and stop/resume/local-HOLD conditions. These condition descriptions
  are carried as text, not executed as a new policy language. The existing
  `authorize` callback must also approve every route/profile.
* `estimated_usage`: keyed by `stage/role`, then unit, e.g.
  `{"build/worker": {"tokens": 400, "usd": 0.01}}`. Include the request's bounded
  repairs/retries. Slice and Mission may use different units; both estimates are
  required. Estimates never substitute for measured prior usage.
* `own_branch: true` only after verifying an own-branch push request.
* `slice_retry_usage`: keyed by the packet's `slice_id`. A retry/repair needs a
  complete Controller inventory of **all other packets** belonging to the same
  Mission and slice, for example
  `{"a": {"other_packet_attempts": 0, "complete": true, "evidence_ref": "CONTROLLER_INVENTORY_SOURCE"}}`.
  The integer counts retry/repair attempts and outstanding reservations in those
  other packets, excluding this packet. Include completed, failed and held
  attempts. Even a single-packet slice requires an evidenced, complete zero for
  other packets; absence, incomplete attribution or an invalid count is unknown
  and locally holds the slice's selected cohort when it includes a retry/repair.
  Never take this fact from packet prose or a worker. The Controller must
  serialize reservation decisions across packets, refresh the inventory before
  every start, and include outstanding commitments. A per-packet lock does not
  serialize other packets; `advance` cannot discover or verify that inventory.

The request's repository comes from packet identity, paths from route
`write_paths`, model from the selected profile, operation from route `operation`,
and tools/capabilities from explicit route `tools` and `required_capabilities`
lists. Fallback must name an allowed model/tool combination. Repair lanes also
need the grant's repair permission. The checker does not infer these values from
prompts. One Task Packet belongs to exactly one slice, identified by its Mission
authorization `slice_id`. A repair/retry requires a known nonnegative cumulative
**slice** count strictly below `repairs.max_retries`; zero as the limit allows
none. `advance` counts entries for **all routes** whose operation is `retry` or
`repair`, or which carry `repair_for`, in the existing trusted Run State
`advance.attempts`, then adds the Controller's other-packet count. Ordinary
implementation/test/review attempts consume no retry quota. Completed, failed
and HOLD attempts all consume it. A RESERVED entry occupies one slot while in
flight: it is counted once, and settlement updates that same entry rather than
charging it again. Eligible new requests have no ledger entry yet, so reserving
them does not double-count existing reservations. Unknown/incomplete history
grants no retry/repair authority and locally holds the selected slice cohort.

Within a reservation cycle, caller authorization and worker capacity first
select candidates. Retry/repair candidates then consume the remaining slice
quota in packet order. If one slot remains for two retry candidates, only the
first enters the cohort; the second is deferred with a local HOLD. The pure
checker still validates the selected cohort atomically: any invalid selected
request holds that cohort. If quota is already exhausted before selection, its
retry request fails that check and locally holds the cohort. The count is
reconstructed from existing records on each cycle; no second persistent ledger
or packet-supplied retry claim is trusted. General-grant operation names are limited to `implement_patch`,
`test_candidate`, `review_candidate`, `read_git_head`, `repair`, `retry`, `commit`,
`push_own_branch`, `create_pr` and `move_to_ready`. Delivery permissions must also
be true; all other operations, including merge, safety relaxation, credentials,
production deployment, hardware and budget increases, require separate authority.

Budget source boundary: routing `budget_remaining` and profile `estimated_cost`
are selection inputs, not a measured Mission/slice ledger. Native model telemetry
and `ExperimentBudgetGuard.snapshot()` can be existing sources only when the
Controller can verify their complete attribution to the requested scope. Neither
has a universal Mission/slice binding here. With no qualifying existing source,
pass unknown; do not create a Mission ledger, initialize an empty experiment
store, assume zero usage, or sum overlapping telemetry. This implementation
creates no accounting records and performs no paid execution. The existing CLI
adapters do not supply Mission facts; when enabled they hold Mission packets
until a trusted Controller supplies facts through the `advance` entry point.

| Decision | Meaning |
|---|---|
| `START` | At least one bound slice has requests and all of its supplied requests qualify; other gates still apply. |
| `LOCAL_HOLD` | A request lacks authority, a merged dependency or known slice budget, so all supplied requests in that slice are held; independent eligible slices remain available. |
| `MISSION_HOLD` | No new work under this Mission: missing/invalid/expired/revoked grant, unknown global HOLD state, global HOLD, or unknown/exhausted shared budget. |
| `STOP` | None of the supplied bound slices has an eligible request; stop selecting work. |

The report lists slice and request decisions with reasons and always reports
`merge_authorized: false`. Simultaneous requests are checked together against
both limits. Enabled dispatch applies caller authorization, route readiness and
available reservation capacity before allocating estimates. A denied route or a
route that cannot reserve takes no estimated budget. If any request fails, its
whole slice is held and its provisional estimates are released before evaluating
the next independent slice. The Controller serializes admission and refreshes the existing
usage source after reservations/settlement; this check is neither a distributed
scheduler nor an in-flight spending cap. Already-running work may settle and is
reconciled; expiry/revocation prevents the next operation, without replaying an
earlier reservation. A report covers the supplied packets, not an unlisted
Mission inventory.

The independent enablement switch belongs only in the Framework PLAN's
`WIP 條件（Owner 核准，已啟用）` section, after explicit Owner authorization:

```text
- Mission grant：啟用；依據 YYYY-MM-DD Owner 裁決。
```

Use a valid calendar date and literal wording/punctuation. Absence, or `停用`
instead of `啟用`, gives `mode=old`: all live dispatch results stay unchanged and
only `mission_grant` shadow fields are added. Code-fenced examples do not enable
anything. An observed malformed/duplicate declaration (including a declaration
outside a single unambiguous WIP section) gives `mode=UNKNOWN` and prevents new
Mission dispatches before reservation. Any source read/decode failure or
inconsistent query gives UNKNOWN from the first read and blocks new Mission
reservations, even if the grant was revoked meanwhile; `mode_basis` reports the
source error. A readable explicit disable or removal returns to old for that
observation.
Absence of a Mission declaration stays default-old even without a WIP section.
Enabling the dual queue does not enable grants.

Rollback: change the single declaration to `停用`, or remove it, under Owner
authority. The next observation returns to default-old dispatch; shadow checks
remain. Rollback never edits Run State, discards attempts, retries work, changes
WIP counts or supplies merge authority. Packets without a Mission section retain
their separately authorized existing path in either mode. This implementation
does not modify PLAN or activate enforcement.

## 2. Judge from the repository, not from the report

When the run ends, check git and rerun the DONE check yourself. The agent's
final text is a claim, not evidence.

- `git log --oneline <base>..HEAD` and `git status --short`: is the work
  committed on the slice branch, is the tree clean, did anything get pushed?
- Reuse a verified DONE result bound to the same candidate and check conditions.
  Rerun the applicable check when either changes or the result is missing.
  For a bug fix, use a targeted pre-fix failure to establish that the new test
  catches the defect.
- Check that the work did not grow beyond the slice: no unrequested renames,
  no new files outside it, no second task started.

For short deterministic reads, batch independent T0 commands in one foreground
tool call. Collect their exit codes and complete outputs inside that call, with
a shared deadline, and return a compact decision summary once. Keep the
relevant error detail available for failures. Use the supervised path below
when the work outlasts the foreground deadline.

## 3. Watch a PR, CI or review quietly

Prefer the harness's completion notification for a running agent. For review,
follow the reviewer role's poll limit and read comments for the exact head.
For CI, bind to one workflow run and its full head SHA. A passing run covers
that workflow only. Each independent required check still needs its own result.

Before waiting for a push run, decide per workflow whether this push can start
it. Take each active workflow (`gh workflow list --all` shows disabled ones)
and compare the pushed branch and files (`git diff --name-only <before>..<after>`)
with its `on.push` `branches`, `paths` and `paths-ignore` filters. Record
`NOT_TRIGGERED` and start no watch only when no active workflow can match.
For example, `governance.yml` lists push paths without `docs/**`, so a
docs-only merge to main starts no Governance Check push run; the PR run on the
exact head is the evidence for that workflow only. Record `UNKNOWN` when a
filter cannot be evaluated: a workflow without path filters, reusable or chained
workflows, a missing workflow file, or a push GitHub may run regardless of
paths (more than 1,000 commits, or a diff GitHub cannot generate). Look for a
run bound to the full SHA a bounded number of times instead of waiting
open-ended. Never report `NOT_TRIGGERED` or `UNKNOWN` as CI passed.

Run the existing T0 command once as a supervised task from the Framework root
and let the harness deliver its exit.

```bash
python -m governance_tools.t0_delivery_status watch OWNER/REPO RUN_ID FULL_SHA watch.log
```

The command logs each observation, prints changed states and sends one stall
notice per stretch of three unchanged polls. Only the terminal attempt fetches
job details. The final line counts jobs by conclusion, excluding the workflow
itself. Consult the log for individual job names and conclusions. A workflow
result does not establish merge eligibility.

Exit 0 requires the bound run to report both `completed` and `success`. Exit 1
means the run completed with another conclusion. Exit 2 means the observation
failed or the time limit expired. In those cases keep the log for diagnosis.

## 4. Read a controller handover

From the Framework root, supply the approved task inventory, including IDs
that lack a Packet. JSON is the default. Add `--text` for one line per task
with its recorded state, current Git state, next action and what to avoid.
Exit 2 means at least one task has missing or conflicting records. Other rows
remain usable, and incomplete rows retain any attempts the view could read.

```bash
python -B -m governance_tools.orchestrator_status --handoff --unit build=memory/build/packet.md --unit local-check --text
```

Use `-B` to prevent Python from caching Framework modules on disk. The view
reads Git without lazy fetching or optional locks.

The view grants no authority. The Packet, Run State and receipts establish
the recorded outcome. The Git fields show whether the execution worktree
exists, its branch and HEAD, and whether HEAD descends from the recorded
base. A Delivery can name a linked execution worktree whose branch differs
from the Packet's controller branch. A moved HEAD, a changed controller
branch or a missing worktree leaves the recorded outcome and reasons visible.
When Git has drifted, compare the present commit with the accepted patch
candidate if both are available. Do not start a route from that Packet.

A receipt beside a reservation means an adapter result is available and its
settlement is still unrecorded. Keep the reservation and use
[reconciliation](#reconcile-a-held-reservation) before recovery, including
when Git has drifted. Liveness and any absent finish timestamp are `UNKNOWN`.

Review acceptance requires a passing, executed test from the attempt the
review froze. The accepted Git checkpoint stays `UNKNOWN` without independent
Git acceptance evidence. Confirm any named PR merge prerequisite and check
current WIP and the applicable grant before a new start.
