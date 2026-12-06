# Task Packet

## identity

- task_id:
- repo:
- worktree:
- branch:
- base_commit:

## done_definition

DONE =

## allowed_actions

- read approved task context
- write files listed in `allowed_files`
- run commands listed in `required_commands`
- produce packets listed in `required_output`

## forbidden_actions

- write files outside `allowed_files`
- modify `forbidden_files`
- commit
- push
- run destructive commands
- claim selected tests passed means production ready

## write_scope

- write_scope:
- allowed_files:
- forbidden_files:
- loop_mode: lite_loop | full_loop

## routing

- governance_level: L0 | L1 | L2
- stage and role:
- capability_tier: T0 | T1 | T2 | T3
- selected tool or profile (platform, model, effort):
- reason and supporting reference:
- authorized fallback, if any:
- dispatch outcome and evidence reference, including any replacement or hold:

Use one routing entry per stage that needs a decision. See the
[routing guide](../model-routing.md).

For the Orchestrator status command, record the linked Run State and route
inputs here. Each candidate represents an existing profile for this task,
with permission and availability confirmed separately. `estimated_cost`
and `budget_remaining` are nonnegative integer quantities in the same
declared unit. Enter remaining budget after prior work. Use the native
route only within the existing authorization.

```json
{
  "run_state": "run-state.md",
  "review": {"target": "", "evidence_refs": []},
  "routes": [
    {
      "stage": "implementation",
      "role": "implementer",
      "tier": "T2",
      "provider": "openai",
      "budget_remaining": 10,
      "preferred": "primary",
      "authorized_fallback": null,
      "attempts": [],
      "candidates": [
        {"id": "primary", "provider": "openai", "model": "example-model",
         "effort": "medium", "tier": "T2", "allowed": true, "available": true,
         "estimated_cost": 3}
      ]
    }
  ]
}
```

For a failed invocation, add an attempt with `profile` (candidate ID),
`invocation_id`, `failure_class`, `failure_id` (stable fingerprint of the
confirmed failure), and `evidence_ref`. Each failure needs a distinct evidence
reference specific to its invocation. One evidenced capability mismatch can
recommend a retry, two matching failures can recommend the named, authorized
higher-tier fallback on the same provider, and later failures yield HOLD.
Other failure classes go to HOLD for separate diagnosis. This is a candidate
recommendation for the recorded route, with no automatic retry.

Use null for a candidate whose effort is fixed by the carrier or unavailable
to specify. When a stage requires a specific setting, give it a
`required_effort` on the route. Route declaration requires a distinct stage
and role for each entry, including an independent `reviewer` stage. Once
implementation is reviewable, the controller freezes the exact commit or
patch SHA-256 in `review.target`, and names what the reviewer must inspect
in `review.evidence_refs` before dispatch.

For a controller-generated Packet, record the work `operation`, exact
`write_paths`, and `depends_on` stage/role pairs in each routing entry. The
optional `task` is the controller's instruction for that stage. The
`orchestrator_packet` compiler accepts the controller's decomposed plan and
checks it against separately supplied file and profile allowlists. A
`review_candidate` directly depends on one `test_candidate` that will freeze
the patch and test evidence. Independent primary `implement_patch` routes
declare disjoint exact write paths, and their shared `test_candidate` directly
depends on each of them. A single bounded correction may reference the primary
reviewer through `repair_for` in its implement, test, and review stages. To let
the same correction handle an evidenced product assertion failure, set
`repair_on_test_failure: true` on all three correction routes and link them
in order with one direct dependency per stage, beginning at the primary
reviewer. The primary candidate test must directly depend on every primary
implementation. The generated digest binds candidate bytes. Actual dispatch
authority still comes from the controller's independent approval of those bytes.

## non_goals

-

## required_commands

| Command | Required | Purpose |
| --- | --- | --- |
|  | yes |  |

## required_output

- implementation_packet:
- test_receipt:
- review_packet:
- decision_packet:

## hard_rules

- Do not edit files outside `allowed_files`.
- Do not modify `forbidden_files`.
- Do not commit.
- Do not push.
- Do not run destructive commands.
- Do not claim selected tests passed means production ready.
- Stop when DONE is reached.

## claim_ceiling

- may_claim:
  - approved task packet scope
  - observed results from required commands
- must_not_claim:
  - production readiness from selected tests
  - semantic correctness without review
  - commit allowed
  - push allowed

## human_approval_gate

Approval is required before scope expansion, enforcement/schema/runtime behavior changes, destructive actions, commit, push, or external publication.

## token_discipline

- loop_mode: lite_loop | full_loop
- default_loop_mode: lite_loop
- lite_loop_use_when:
  - low-risk documentation or template changes
  - no governance tool, hook, validator, schema, or cross-repo rollout change
- full_loop_use_when:
  - governance tools, hooks, validators, schemas, cross-repo rollout, or authority-changing work
  - likely modification of more than 3 existing files
  - tests or runtime behavior are in scope
  - cross-repo, submodule, or worktree rollout is in scope
  - long-running validation or many commands are required
  - A/B implementation comparison is needed
  - failure rollback cost is high
  - dirty worktree isolation is needed
- max_task_packet_words: 300
- prefer_artifact_paths: true
- full_diff_inline_allowed: false
- full_diff_inline_exception: explicit_user_request_only
