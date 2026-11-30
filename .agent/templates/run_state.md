# Run State

## identity

- task_id:
- run_id:
- repo:
- worktree:
- branch:
- base_commit:
- loop_mode: lite_loop | full_loop

## current_stage

- stage: task_created | implementation_in_progress | implementation_received | review_in_progress | review_received | decision_ready | closed | blocked
- stage_owner: main_thread | implementer | reviewer | human
- last_updated_at:

## routing observations

Replace the example values with controller-observed data. Keep actual carrier
identifiers and evidence references. `as_of` is the status observation cutoff.

```json
{
  "task_id": "example",
  "as_of": "2026-11-30T10:10:00Z",
  "main": {
    "thread_id": "main-thread",
    "invocation_id": "main-turn-request",
    "started_at": "2026-11-30T10:00:00Z"
  },
  "dispatches": []
}
```

Each dispatch records `dispatch_id`, `stage`, `role`, `thread_id`,
`parent_id`, `started_at`, and optional `requested_model` and
`requested_effort`. Its nested `ack` records the same dispatch ID,
thread ID and parent ID, plus `observed_at` and `evidence_ref`. The nested
`result` uses `source_thread_id` for the actual thread that returned it,
with the dispatch and parent IDs, `observed_at` and `evidence_ref`.
For reviews, add controller-observed `fresh_context` and the exact `target`
from the Task Packet to the dispatch. The result supplies the same `target`,
`inspected_evidence_refs` from the Task Packet's review inputs, and `verdict`.
Use the Review Report's `pass`, `changes requested`, or `blocked` verdict.
The Review Packet spellings `ACCEPT`, `CHANGES_REQUESTED`, and `BLOCKED`
also work. For a blocked review, transcribe the report's reason in
`result.reason` and keep the original report as the result evidence.
Use distinguishable references for dispatch acknowledgement and result.

A separately collected native event file is a JSON array. Each entry includes
`task_id`, `platform`,
`invocation_id` (dispatch ID for a subagent), `parent_id` (null for Main),
`role`, `observed_at`, `evidence_ref`, and the native `event` envelope.
Set the same `platform` on the matching invocation in this Run State and the
following identifiers from the native transport:

- `codex_app_server`: `turn_id`, paired with the invocation's `thread_id`.
- `claude_code`: assistant `native_session_id`, `native_event_id` (assistant
  event UUID), and `native_message_id`. For a subagent, also set
  `native_parent_tool_use_id`. Keep the native assistant event envelope.
- `copilot_cli` / `vscode_copilot`: SDK JSON-RPC `session.event`
  `native_session_id` and `native_event_id` for its `assistant.usage` event.
  For a subagent, also bind `native_agent_id` and
  `native_parent_tool_use_id` through the native dispatch.

Review the native source independently before using the controller attestation
flags. A capture without controller approval, packet field, or subagent statement supplies
no verified observation.

## allowed_actions

- record pending implementer or reviewer state
- record artifact paths and packet paths
- record polling target thread ids
- record current stage and next required action
- record commit and push authorization flags

## forbidden_actions

- modify implementation files
- perform automatic polling
- start a daemon
- commit
- push
- claim runtime enforcement exists
- claim reviewer acceptance means DONE

## participants

- main_thread_id:
- implementer_thread_id:
- reviewer_thread_id:
- human_owner:

## packet_paths

- task_packet:
- implementation_packet:
- review_packet:
- decision_packet:
- patch_path:
- artifact_path:

## pending_state

- implementer_status: not_started | pending | done | partial | blocked | not_applicable
- reviewer_status: not_started | pending | accept | changes_requested | blocked | not_applicable
- next_required_action: implement | send_to_reviewer | poll_reviewer | produce_decision | request_human_commit_approval | request_human_push_approval | close | blocked_by_tool_access | none
- blocker:

## auto_advance_policy

- read_only_gates_allowed: true
- mutation_gates_allowed_without_human_approval: false
- implementation_received_requires: send_to_reviewer
- review_in_progress_requires: poll_reviewer
- reviewer_accept_requires: produce_decision
- blocked_tool_access_status: BLOCKED_BY_TOOL_ACCESS

## poll_policy

- strategy: exponential_backoff
- first_poll_after_seconds: 30
- backoff_seconds:
  - 30
  - 60
  - 120
- max_polls_per_read_only_gate: 3
- max_polls_per_orchestrator_turn: 1
- busy_polling_allowed: false
- stop_after_max_polls: true

## poll_state

- poll_count: 0
- last_poll_at:
- next_poll_after:
- next_poll_reason:

## authorization

- commit_allowed: false
- push_allowed: false
- destructive_action_allowed: false
- external_publication_allowed: false

## required_output

- task_id
- run_id
- loop_mode
- current_stage
- participants
- packet_paths
- pending_state
- poll_policy
- poll_state
- authorization
- claim_ceiling
- not_claimed

## claim_ceiling

- may_claim:
  - recorded orchestration state
  - pending implementer or reviewer status
  - artifact paths known to the main thread
  - commit and push authorization flags as recorded
- must_not_claim:
  - automatic polling is implemented
  - daemon behavior exists
  - checker enforcement exists
  - reviewer acceptance means DONE
  - commit or push is allowed when authorization flags are false

## human_approval_gate

- required_before:
  - changing loop mode after implementation starts
  - expanding scope
  - committing
  - pushing
  - starting background automation
  - treating `candidate_for_commit` as DONE

## token_discipline

- max_run_state_words: 400
- prefer_packet_paths: true
- prefer_artifact_paths: true
- do_not_paste_full_diff: true
- do_not_restate_full_task_history: true

## not_claimed

- runtime enforcement
- daemon
- automatic polling
- checker enforcement
- commit allowed
- push allowed
