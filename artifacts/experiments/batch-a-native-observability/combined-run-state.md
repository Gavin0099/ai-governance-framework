# Run State

## routing observations

```json
{
  "task_id": "ba-combined-20261130-test",
  "as_of": "2026-11-30T11:25:44Z",
  "main": {
    "thread_id": "/root",
    "invocation_id": "batch-a-integration",
    "started_at": "2026-11-30T11:24:23Z"
  },
  "dispatches": [
    {
      "dispatch_id": "ba-combined-20261130-test",
      "stage": "integration",
      "role": "tester",
      "thread_id": "/root/sol",
      "parent_id": "/root",
      "started_at": "2026-11-30T11:24:23Z",
      "ack": {
        "dispatch_id": "ba-combined-20261130-test",
        "thread_id": "/root/sol",
        "parent_id": "/root",
        "observed_at": "2026-11-30T11:24:39Z",
        "evidence_ref": "controller observation: collaboration.followup_task accepted"
      },
      "result": {
        "dispatch_id": "ba-combined-20261130-test",
        "source_thread_id": "/root/sol",
        "parent_id": "/root",
        "observed_at": "2026-11-30T11:25:44Z",
        "evidence_ref": "controller observation: /root/sol returned combined fixture result"
      }
    }
  ]
}
```

The controller transcribed its dispatch and the return it received. Times are controller observation bounds. The work item ID was assigned by the controller. The actor paths came from the native collaboration transport. This redacted record has no server model or effort metadata.

The tester exercised Hook/Memory `250093a9` and Agent/Model `540711d1` together in a local integration tree. A fresh, synthetic Antigravity start and the manual handoff identified the same worktree and its PLAN and active-task files. These pointed to this work item. The Orchestrator selected the eligible fixture profile at budget 3 and returned HOLD at budget 2. Another worktree was rejected. Formal closeout remained NOT_PERSISTED. The tester used disposable files and no model provider in that fixture.
