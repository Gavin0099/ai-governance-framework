---
name: pr-review-merge-gate
description: Open or review a tightly scoped pull request, disposition findings against a frozen owner decision, and merge only when the exact current HEAD has no unresolved finding that blocks that decision and the appropriate engineering or qualification gate passes. Use for explicitly authorized PR review and conditional merge, or for a check-only merge-readiness assessment when the Owner intends to merge manually or asks whether a PR is merge-eligible. The skill never supplies missing authority. Without explicit merge authorization, only check-only mode applies. Review-only requests without a merge-eligibility question remain out of scope.
---

# PR Review Merge Gate

Use this workflow only within the user's explicit authority for branch creation,
commit, push, PR creation, Ready transition, and merge. The skill does not supply
any missing authorization.

When the repository provides `governance/REVIEW_CRITERIA.md`, read it and treat
it as the canonical review semantics. This skill is the operational procedure,
not an independent policy source.

## Check-Only Mode

Use this mode for manual-merge readiness or merge-eligibility questions.
It makes no state change: no Ready transition, merge, push, PR/issue comment,
or label unless the Owner separately authorizes that action.

0. Establish whether the target repository's governance explicitly adopts the
   solo-owner authority model in `governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md`;
   a local copy or an explicit reference both count. File presence alone is
   insufficient. If applicability cannot be determined, report it as unknown and
   do not return `eligible`. Assess only under applicable repository governance;
   skip inapplicable contract predicates or label them as non-governing
   observations. If no applicable governance defines merge eligibility, report
   it as undefined for that repository, list Engineering Merge Gate items 1–6
   as observations, and do not return `eligible`.
1. When the contract is in force, report each of its five predicates using only
   that predicate's state vocabulary from the contract's JSON block. Bind states
   to available evidence. If evidence may exist in unseen sessions, including a
   private Owner session, report attestation as `missing` (not found in the
   examined evidence), explicitly say those sessions were not examined, and
   never infer an attestation.
   For `integration_checks`, report its state and evidence tuple (target tip SHA,
   head SHA, required-check set). Derive the set from all applicable repository
   configuration (classic branch protection and rulesets); the agent must not
   choose the set. Re-running an earlier workflow run or attempt is not fresh
   integration evidence; see the contract.
2. Identify the reviewed commit and candidate HEAD. If their SHAs differ, never
   report `independent_approved_for_exact_head` or `matches_reviewed_head`.
   Classify the delta by content to determine `head_state` and scope re-review:
   use `substantive_change_after_review` if it changes reviewed behaviour or
   introduces a review assertion or test receipt the conclusion relies on,
   even when implementation bytes are unchanged; otherwise use `unknown`.
   Prior independent approval is `stale`, not `not_independent` merely because
   the SHA differs. Author-written assertions or receipts of that kind are not
   independent review evidence (see step 3).
3. A review record written by the implementation-authoring process, including a
   memory checkpoint claiming independent review passed, is not independent
   review evidence. A PR-body review claim without reviewer identity is not
   attributable. Require reviewer identity, exact target, evidence, and verdict.
4. Return a decision summary (`eligible` | `ineligible`) only under repository
   governance that defines merge eligibility, respecting step 0's limits;
   otherwise report undefined eligibility and the observations from step 0.
   Where the contract is in force, apply its conjunctive, fail-closed decision
   exactly. This summary is neither an attestation nor an authorization. A later
   Owner merge cannot retroactively satisfy the pre-merge attestation predicate;
   see `post_merge_action_is_not_pre_merge_attestation` in the contract.
5. For a proposed direct GitHub merge, report the [preflight](#direct-github-merge-preflight)
   result separately from the repository's eligibility decision. A blocked
   preflight blocks direct merge even if the eligibility predicates pass.

## Freeze the Decision

Before review, record:

- the current owner decision;
- the exact DONE condition;
- the claim ceiling;
- the review boundary: changed surface plus necessary semantic blast radius;
- whether this is an Engineering Merge Gate or Qualification Gate.

Do not turn an ordinary merge decision into subsystem qualification.

## Prepare the Pull Request

1. Inspect base, remote, status, requested files, and repository instructions.
   Preserve unrelated modified and untracked files and stage explicit paths only.
2. Keep one independently reviewable capability per PR. Separate unrelated
   outcomes instead of expanding the current decision.
3. Run risk-proportional, scope-matched checks. Expected results must come from
   an independent specification, invariant, fixture, or source of truth.
4. Bind the PR body to its exact scope, evidence, claim ceiling, and current HEAD.
   Do not add artifacts or gates solely to support this workflow.

## Review and Triage Findings

Bind every review to the exact current PR HEAD. Inspect the live body, combined
diff, checks, mergeability, and unresolved threads. A clean diff or passing test
alone is not a review.

For every real finding, report these dimensions separately:

- finding label / severity: preserve the original value and source convention;
- `attribution`: introduced | worsened | exposed | pre-existing;
- current-decision impact: yes | no, with an evidence-backed reason;
- disposition: fix now | workaround | carried-forward | separate work.

Do not migrate severity vocabulary. Existing `BLOCKING`, `WARNING`, and
`SUGGESTION` finding labels remain valid, as do external `P0`-`P3` labels when
already in use. Neither a source label nor attribution determines impact.
A pre-existing problem still blocks when the PR relies on the unsafe path,
increases exposure, interacts with it materially, or relies on evidence it
invalidates. Never downgrade the original label to justify proceeding.

Impact `yes` means the frozen decision cannot proceed while the finding remains
unresolved. Impact `no` requires evidence and a disclosed disposition; it does
not mean the finding is fixed or harmless at another boundary. Escalate unknown
impact instead of treating it as `no`.

Set current-decision impact to `yes` when the finding:

1. is a concrete defect introduced or materially worsened by the PR affecting
   correctness, safety, governance, or the stated claim boundary;
2. invalidates the frozen DONE or claim ceiling;
3. affects an unsafe path the PR enters, relies on, or materially exposes;
4. invalidates merge safety, relied-upon evidence or identity, or an irreversible
   state transition's safety.

A workaround removes blocking applicability only when the applicable owner or
governing authority accepts it and it is deterministic, bounded, replayable,
fail-closed, claim-preserving, and already available as reviewable evidence. An
operator's future intention is not a workaround. Record the accepted evidence
and why impact is now `no`; preserve the finding label and workaround
disposition. `carried-forward` or `separate work` alone cannot clear `yes`.

## Remediate and Re-Review

Fix findings with current-decision impact `yes` within scope, normally batching one
review round before pushing. Require proportionate replayable regression
evidence. Stop for owner direction when remediation changes architecture,
expands the capability, crosses repositories, changes authority, or creates an
irreversible risk.

After a fix, prior approval is stale. Review the new exact HEAD, prioritizing:

1. whether prior blockers are resolved;
2. whether the correction delta introduces or worsens a blocker;
3. necessary adjacent paths affected by the correction's semantic blast radius.

Do not reopen unrelated subsystem qualification unless the claim ceiling
expanded, a shared semantic choke point changed, or new evidence proves that the
prior boundary was incomplete.

For specification PRs, defer concerns about nonexistent future paths unless they
contradict the current DONE, make the next authorized implementation unsafe or
unimplementable, or freeze an incorrect public contract.

## Select the Gate

Use the Engineering Merge Gate for ordinary capability PRs. The exact current
HEAD is merge-ready only when:

1. no unresolved finding has current-decision impact `yes`, and no impact
   assessment remains unknown for the frozen merge decision;
2. required scope-matched checks pass and mergeability is acceptable;
3. the PR body matches current evidence, scope, and claims;
4. no unrelated files are included;
5. remaining real findings have evidence-supported owner-visible dispositions;
6. merge authorization still applies to the exact head and base;
7. every predicate of the applicable repository merge-authority contract is
   satisfied. Load that contract before assessing merge readiness; this list
   cannot replace or weaken its requirements.

When the repository operates under its
`governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md`, verify all five predicates
for the same exact candidate HEAD:

- `owner_merge_attestation=recorded_for_exact_head`;
- `independent_technical_review=independent_approved_for_exact_head`;
- `required_checks=green_for_exact_head`;
- `head_state=matches_reviewed_head`;
- `integration_checks=head_contains_current_base` or
  `integration_checks=merge_candidate_green_for_current_base`.

Any missing, unknown, stale, failing, or non-independent required predicate
makes the candidate ineligible. A review performed by the implementation
authoring process cannot satisfy the independent-review predicate, even when
it finds no current-decision blocker and CI is green. Record the independent
reviewer's identity, exact target, evidence, and verdict. A GitHub `APPROVED`
review is optional additional evidence under this contract, not a substitute
for any missing predicate.

Use the Qualification Gate only for a formal POC pass, qualification, GO, or
equivalent admission claim. Add the applicable golden set, threshold,
independent review, environment identities, durable receipt, and replay evidence.
Never promote an Engineering Merge Gate result into qualification.

## Gate 3 Boundaries

For Gate 3, freeze and review four decisions independently:

1. Engineering Merge;
2. Bootstrap Readiness;
3. Execution Authorization;
4. Evidence / Result Acceptance.

Assess current-decision impact separately at each boundary. Impact `no` at
Engineering Merge does not grant execution authority or result acceptance.
Gate 3 workarounds must also be precommitted, arm-symmetric,
secret-independent, outcome-independent, Attempt-accounting preserving, and
replayable. Never weaken an existing preregistered or frozen requirement through
this workflow.

Unrelated ancestry movement alone need not invalidate qualification when bound
implementation bytes, relevant transitive dependencies, shared semantic helpers,
qualification assumptions, and explicit head/ancestry bindings remain satisfied.
Revalidate affected evidence when any of those changes. Never discard a frozen
binding to preserve a prior qualification result.

## Direct GitHub Merge Preflight

Complete the read-only checks immediately before submitting an authorized direct
GitHub merge.
If the target requires a merge queue, follow the repository's queue procedure.

1. Read effective protection for the exact target branch. Use
   `gh api --method GET "repos/OWNER/REPO/branches/BASE/protection"` to confirm
   `required_status_checks.strict == true` with a non-empty required-check set
   under that protection.
   Confirm the protection applies to the merging actor without bypass. For a
   classic rule, `enforce_admins.enabled == true` applies the rule to admins.
   Recheck the effective required-check set, including applicable rulesets,
   against the integration evidence. If strict enforcement is false, absent,
   unreadable, or unconfirmed for the actor, stop. An API error (including 403
   or 404) leaves strict protection unconfirmed. Require explicit Owner
   acknowledgment of the residual race before any manual exception permitted
   by repository policy. Acknowledgment does not pass this preflight or waive
   any eligibility predicate.
2. In a separate read from the merge request, run
   `gh pr view PR --repo OWNER/REPO --json baseRefName,baseRefOid,headRefOid,mergeStateStatus`
   and check the live target tip with
   `gh api --method GET "repos/OWNER/REPO/branches/BASE" --jq '.commit.sha'`.
   URL-encode `BASE` in API paths when needed. Require the expected target
   branch, the approved head SHA, and `mergeStateStatus == CLEAN`. Both
   `baseRefOid` and the live target tip must match the base SHA bound by the
   integration evidence. Stop on any mismatch, missing value, or failed read.
   If the base or required-check set changed, obtain fresh integration evidence
   for the current tuple before repeating preflight. A changed head needs its
   own exact-head review and authorization.
3. Only after preflight passes, submit a separate merge request with the
   approved head pinned by `--match-head-commit`, using the repository's normal
   merge method. For a merge commit, use
   `gh pr merge PR --repo OWNER/REPO --merge --match-head-commit APPROVED_HEAD`.
   Never use `--admin` or bypass protections. If GitHub rejects the merge, stop
   and revalidate before any retry.

Mark a draft Ready, and submit a merge commit request, through
`python -m governance_tools.pr_release_steps run --order F --step ready|merge`.
It supports merge commits only; any other merge method keeps the steps above.
The order file holds the owner's words, their order of steps, and the exact
head. The tool reads live state and refuses a step that is out of order or on
another head. It does not replace this preflight or any eligibility predicate.

`--match-head-commit` guards the PR head only. Client-side SHA comparisons and
`mergeStateStatus == CLEAN` are point-in-time observations and cannot lock the
base atomically. Enforced strict branch protection provides GitHub's server-side
up-to-date check at merge time. Without it, the base can advance between the
last read and the merge request (TOCTOU). Strict protection enforces freshness
against the live base and does not pin the exact base SHA recorded by preflight.

## Complete the Gate

Merge only through the repository's normal method and only under current owner
authorization. For direct GitHub merges, pass the preflight above before
submitting the merge request. Then verify the resulting main state or required
post-merge checks. Keep commit, push, PR, review, merge, qualification,
deployment, and cross-machine skill installation as separate evidence claims.

Report the PR URL, reviewed head, checks, gate type, merge result, post-merge
verification, and every carried-forward finding. One passing PR never authorizes
another repository's PR.
