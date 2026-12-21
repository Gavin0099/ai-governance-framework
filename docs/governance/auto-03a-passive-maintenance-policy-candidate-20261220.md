# AUTO-03a — Passive maintenance policy (CANDIDATE)

**Status:** CANDIDATE / NOT ADOPTED. This file proposes a bounded exception to
the [AUTO-01a/02a policy](auto-01a-02a-wip-queue-and-batch-authorization-candidate-20261218.md)
adopted by the Owner through #551. It changes no policy in force, grants no
authorization and enables nothing. Until separate Owner adoption and activation,
§1.8 still counts Dependabot and every other bot PR like an ordinary PR.

**Basis:** Owner's 2026-12-20 implementation brief for #499 AUTO-03a, following
AUTO-01a §§1.1–1.4, 1.7–1.8 and AUTO-02a §§2.3, 2.7. The current repository's
`.github/dependabot.yml` updates only `github-actions`, as one weekly group.
The Owner identified open PR #547 as the reference shape: Dependabot changes
workflow action SHA pins and version comments together. #369 (CLOSED) and #223
(MERGED) are historical examples, not open capacity. This implementation uses
synthetic fixtures; it does not claim to have fetched those PRs.

**Problem and minimal decision effect:** routine grouped pin updates otherwise
hold development capacity while waiting for an Owner decision. An author, title,
label or branch alone cannot establish that the work is passive. This candidate
adds one narrowly verified class to the existing inventory and admission report,
not another scheduler, ledger or merge mechanism. It does not weaken Ready,
parking, evidence admissibility or merge requirements. Re-evaluate on any
classification error, ecosystem/configuration change or Controller change.

## 1. Classification candidate

### 1.1 All conditions are required

The Controller must obtain fresh, complete T0 evidence for the same open PR,
exact HEAD and base throughout the observation. A PR is **passive maintenance**
only if all of these conditions hold:

1. The PR author is GitHub's Dependabot App. Verify both T0 `author.login` and
   the boolean `author.is_bot`; the gh representation is `app/dependabot` with
   `is_bot=true`. The equivalent GitHub REST identity is `dependabot[bot]` with
   `type=Bot`. Also require a nonempty head suffix after the literal prefix
   `dependabot/github_actions/`. Neither identity nor branch alone suffices.
2. The base branch is `main` in the inventoried repository. Reconcile PR number,
   author, head branch and full head SHA across the list and detail sources;
   bind the observation to the full base SHA too.
3. Every changed file is an existing `.github/workflows/*.yml` file directly in
   that directory. No added, deleted, renamed or non-workflow files qualify.
4. Fetch each workflow's **complete base and head content** through the T0
   contents API at the exact observed commit SHAs (head repository when present).
   Both must parse with `yaml.safe_load`. After removing only actual
   `jobs.*.steps[*].uses` values, the structures must be equal, including scalar
   types, triggers (`on` may become the same `True` key on both sides), `run`,
   `with`, permissions, and step count/order. Each changed `uses` must retain
   the same owner/repo(/path), with different full 40-hex-character SHAs.
   Reusable workflows (`jobs.<id>.uses`) are explicitly counted normally.
   Also require every changed line in the complete patch to be a paired
   action SHA and `# vX.Y.Z` version-comment replacement: YAML discards comments,
   so the patch independently enforces this conservative comment constraint.
   The action path, indentation, step position and exact whitespace after the
   step dash stay the same. Both SHA and version change. Semantic-version
   prerelease/build suffixes are accepted. A grouped PR may update several
   actions, jobs or workflow files.
   No step addition/deletion/reordering, different action, floating/short ref,
   or change to `with`, `run`, permissions, triggers or other YAML is allowed.
5. Every commit's GitHub-linked **author and committer** must both be Dependabot
   (`type=Bot` and the exact App account), and GitHub REST
   `commit.verification.verified` must be the boolean `true`. A raw name/email,
   bot author alone, unsigned commit or missing/unreadable verification cannot
   establish App provenance. Enumerate every commit and reconcile the final
   commit with HEAD. No human-authored or human-appended commit qualifies, even
   if the final aggregate diff looks passive.
6. Complete exact-HEAD CI observations show no failure. Pending or absent CI
   may remain in this small maintenance lane; that observation is never a
   claim of green checks or merge eligibility. Any observed CI failure, including
   an optional check failure, moves the PR to ordinary counted work.

Classification must avoid errors in both directions. Insignificant spacing
around the colon/comment, trailing horizontal whitespace, CRLF, quoted `uses`
keys, unchanged missing-final-newline annotations and equivalent
single/double/unquoted action references do not turn a true pin replacement
into development. Indentation and step boundaries are significant. A formatting
normalization must never erase a substantive change. In particular, dash
spacing must preserve the mapping field column; whitespace after `-` cannot be
normalized independently of sibling `with`/`run` fields. YAML structure and the
patch constraint must both pass; a `uses:` line inside a `run: |` heredoc is
script content and cannot qualify. This is not a security review of action code.

### 1.2 Evidence failures and changes

Query errors, unavailable identities, list truncation, missing patches, malformed
or incomplete hunks, mismatched counts, pagination errors, an API enumeration
ceiling or a moving HEAD/base give **UNKNOWN**, which releases no capacity.
Missing/unreadable contents, files larger than 1,000,000 bytes, non-base64 or
truncated responses, decoded size mismatches, invalid UTF-8 and YAML parse
failures likewise release no capacity. No raw/download URL or local-file
fallback substitutes for full contents at both immutable refs.
Keep the PR in the ordinary inventory and count it under existing rules; do
not infer passive status from the local fixture, label or cached branch name.
Known violations give **ordinary** with a reason, also counted normally.

The implementation reconciles file and commit list lengths against PR totals,
per-file patch hunk lengths and additions/deletions against aggregate totals,
and complete paginated CI context totals. A final detail read checks that PR
identity, head, base and totals did not change. The next observation repeats
classification; a previous exemption is not an authorization or reservation.
CI failure or any need for code repair returns the work to ordinary WIP.

The presentation-only Current State view omits maintenance details by default
when disabled, even if a qualifying PR exists, preserving the human 700 / JSON
850 character budgets. Use `--format json --maintenance-details` for the full
observation dictionary. The Controller's admission evidence retains the full
shadow independently; the short view never infers global capacity.

## 2. Capacity candidate

- Qualifying passive PRs do not occupy AUTO-01a §1.2 Active or Ready slots.
  Keep them visible in the same global inventory, with their own classification
  and reason. `global` remains the original reconciliation count; `active` and
  `ready` are the admission counts after an enabled maintenance exception.
- **Proposed default: at most 1 simultaneous passive-maintenance PR**, across
  the Owner-declared governed repositories. The Owner decides the actual
  positive integer before activation. This is a PR cap, not one slot per group
  of unrelated PRs. Extra qualifying PRs remain ordinary counted WIP.
- Select eligible publications deterministically by repository and numeric PR
  number, never by CI color, title or label. When one packetless candidate has
  several publications, all must qualify and fit within the remaining PR cap
  before that candidate can release its single WIP slot. Mixed publications
  remain counted; existing Owner parking rules remain unchanged.
- Unpublished development stays counted. In particular, linking a qualifying
  bot PR to a development Packet does not exempt that Packet or free its slot.
  AUTO-01a §1.7 still forbids relabelling implementation, independent delivery
  or a new development PR as maintenance or Controller housekeeping.
- A failed classification or an exceeded cap cannot relax admission. An invalid
  activation declaration makes admission UNKNOWN and holds new starts. A
  separately identified admitted Packet retains only its existing finish
  exception; no maintenance result grants execution authority.

## 3. Controller disposition and merge boundary

After Owner adoption and authorization, the Controller may only inventory the
PR, inspect CI, leave a status comment on the PR, or ask Dependabot to rebase or
recreate it. Those writes still require the applicable current authorization;
the classifier implements read-only observations, not these mutations.

The Controller must not edit code, approve the PR, or merge it. A required code
repair is ordinary development, counted before it starts, under its own scope
and authorization. Merely asking Dependabot for a rebase/recreate does not
authorize hand edits; any new HEAD needs fresh classification and review.

**Changing an action SHA is a supply-chain security change.** Independent
technical review must inspect the upstream release source and the relationship
between the selected SHA and release. The classifier proves neither provenance
nor safety. Merge remains per-PR exact-HEAD Owner authorization under all five
predicates of the [Solo Owner Merge Authority Contract](../../governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md):
Owner attestation, independent accepting review, green required checks,
preservation of reviewed HEAD, and current-base integration evidence. Passive
classification, CI green, policy adoption and batch authorization substitute
for none of them. The Controller never merges under this policy.

## 4. Activation and rollback

**Default-old.** Implementation, candidate publication and adoption are separate
from activation. The Owner must first adopt exact policy bytes, choose the cap,
then separately authorize activation and synchronize the PLAN WIP wording so
that its stated rule agrees with the enabled behavior. This slice changes
neither PLAN nor memory and does not activate anything.

Only this single, unfenced line in PLAN's `WIP 條件（Owner 核准，已啟用）` section
enables the class (example date and candidate cap; not an Owner decision):

```text
- 被動維護：啟用；上限 1；依據 2026-12-20 Owner 裁決。
```

Use the actual decision date and Owner-chosen positive integer. The declaration
is independent of `雙佇列`; no missing dual-queue declaration enables that queue.
Absence or explicit `停用` disables the maintenance exception. Missing source,
malformed or duplicate declarations give UNKNOWN, not a fallback exemption.
Fenced examples do not activate it. PLAN changes during admission hold starts.
The Controller must verify Owner provenance; parsing the line is not proof that
a human actually authorized it.

Rollback removes the declaration or changes `啟用` to `停用`, and synchronizes
the PLAN rule text under Owner authority. Every previously exempt PR immediately
counts under the remaining live queue mode. Returning work may exceed capacity:
freeze new starts and finish already admitted work under existing authority.
Do not close, discard, park or redispatch anything to manufacture capacity.
Disabling the dual queue alone does not disable this separately activated class;
remove/disable both declarations to restore the whole original rule.

## 5. Acceptance against fixed offline fixtures

| Case | Required result |
|---|---|
| #547 shape: grouped existing workflow pins, same action, full SHA/version replacements, only Dependabot commits | Maintenance shadow classification with reason |
| Equivalent whitespace/quotes/CRLF in qualifying lines | Still maintenance; no false ordinary classification |
| Declaration absent, explicitly off or only inside a code fence | Old live count and admission unchanged, even with a positive shadow result |
| Owner-enabled cap 1 with two qualifying PRs | One exempt PR; overflow counts ordinarily |
| Enabled with both maintenance and Ready evidence for one PR | No double subtraction or Ready-slot consumption |
| Human/non-Dependabot author, or a forged Dependabot head branch with human author | Ordinary, counted |
| Human-appended commit, even with a qualifying final diff | Ordinary, counted |
| Bot author with human/other-bot committer, unsigned or unverifiable signature | Counted; no exemption |
| `uses:` text inside a run heredoc or dash spacing that breaks YAML alignment | Counted; no exemption |
| Missing/oversized/truncated contents or either workflow failing YAML parsing | Counted; no exemption |
| Reusable job workflow | Counted; outside this bounded class |
| One qualifying PR with the exception disabled | Default human <700 / JSON <850; details opt-in |
| Changed `with`, `run`, permissions or trigger | Ordinary, counted |
| Added/deleted step, changed indentation, replaced action or short/floating SHA | Ordinary, counted |
| Non-workflow file, new/removed/renamed workflow or base other than main | Ordinary, counted |
| Failed CI or repair requiring code | Ordinary, counted; no automatic repair authority |
| Failed query, missing identity/patch, truncated diff/file/commit/CI list | UNKNOWN; no exemption |
| HEAD/base moves during observation | UNKNOWN; no exemption |
| Malformed/duplicate activation or invalid cap/date | UNKNOWN; hold new starts, no exemption |
| Development Packet linked to an otherwise passive bot PR | Development stays counted |
| Rollback while over capacity | All formerly exempt work counted; freeze starts, preserve finish exception |

Run the Owner-specified five-file pytest command using local fixtures only.
Acceptance here is local behavior/regression evidence, not a claim of live
GitHub interoperability, upstream release review, policy adoption or production
capacity savings. The operational procedure is in
[agent-run-and-quiet-watch](../agent-run-and-quiet-watch.md#auto-03a-passive-maintenance-shadow).

## 6. Out of scope and Owner decisions

AUTO-03b (memory-record PRs) is explicitly outside this policy. Other bot authors,
ecosystems, general dependency updates, governance work and memory-only labels
receive no exemption. No auto-approval, auto-merge, automatic code modification,
new scheduler, paid probe or network-based acceptance is introduced here.

Before activation the Owner must decide (1) whether to adopt this exact bounded
class and disposition policy, (2) the simultaneous PR cap (candidate: 1), and
(3) the activation date and corresponding PLAN wording. Widening any classification
condition is a new Owner policy decision. A misclassification or changed
repository update pattern triggers review or rollback, not silent widening.
