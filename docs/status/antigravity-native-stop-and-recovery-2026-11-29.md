# Antigravity Stop and conversation recovery on Windows

Antigravity CLI 1.5.20 fires `Stop` after ordinary turns and after `/compact`.
Its own compaction summary survives a same-worktree resume. Framework checkpoint
writing at `Stop` has no compatible producer and reader on this surface. Governed
recovery remains unverified because native resume retained a stale next step
and accepted a conversation from another Git worktree.

The framework now refuses identity binding and opt-in memory delivery at a fresh
`SessionStart` if the advertised workspaces span different Git worktrees. The
Antigravity CLI can still open and resume its own multi-workspace conversations.

## Native observations

The probe ran the installed Windows `agy` executable in headless mode with two
disposable Git repositories and a temporary Antigravity profile. A loopback
Gemini-compatible endpoint returned deterministic responses and a distinct
compaction summary. The probe checked native events, the presence of synthetic
markers in outgoing model requests and the framework files written during each
run. All model requests in the probe went to loopback. The adapter baseline
was `2c46f947abba0aff85d01ff9780c4ae9e58f16f9`. The patched adapter Git blob tested
was `a6ec9cc12834ea58dc8e1f8493f89dbad392b39e`. [Antigravity CLI custom endpoint](https://antigravity.google/docs/install#point-the-cli-to-a-custom-endpoint)

| Case | Observed result |
| --- | --- |
| Fresh unprepared turn and a second turn in the same conversation | Each turn fired `Stop` with `fullyIdle=true`, `executionNum=0` and `terminationReason=NO_TOOL_CALL`. Only the fresh turn fired `SessionStart`. With no prior memory source, the adapter bound identity and sent no memory. |
| Same conversation with bare `/compact` | The CLI made a compaction request, then emitted a native `checkpoint` stream step and `Stop` with reason `TERMINAL_CUSTOM_HOOK`. The next same-worktree model request contained the distinct compaction summary. |
| Same-worktree resume after changing the synthetic PLAN | Both explicit `--conversation` and cached `--continue` retained the old next step from before the PLAN edit. The new next step was absent from the model request. |
| Resume from a different Git worktree | Before explicit cross-worktree resume, `--continue` in repo B opened its own conversation. An explicit `--conversation` for repo A's ID from repo B resumed the A conversation with both worktrees and the A summary. A subsequent `--continue` from B selected that same mixed conversation. No `SessionStart` fired on these resumes. |
| Fresh single-worktree start with an eligible source | The patched adapter created the identity and the request contained the expected working-state data. |
| Fresh start with another Git worktree added via `--add-dir` | The baseline adapter in repo A wrote an identity and supplied working-state data to the mixed request. The patched adapter instances for both repositories refused before writing an identity or delivering data. The native CLI still ran the turn. |

Commands used for each case were `agy --settings <temporary-settings> --output-format stream-json -p <prompt>`,
with `--conversation <id>`, `--continue`, or `--add-dir <other-repo>` as listed above.
The workspace hooks logged `SessionStart`, `PreInvocation`, `PostInvocation` and
`Stop`. Registering handlers for `SessionEnd`, `PreCompact` and `PostCompact`
produced no callbacks in these headless runs. The published hook inventory also
omits these events. `fullyIdle` describes execution and background-task
idleness. It supplies no confirmation that the conversation closed.
[Antigravity hook events](https://antigravity.google/docs/hooks#supported-events),
[Stop payload](https://antigravity.google/docs/hooks#stop),
[Antigravity compaction](https://antigravity.google/docs/commands/compact/),
[CLI conversation resume](https://antigravity.google/docs/cli-conversations)

## Antigravity Stop checkpoint applicability (A3)

An ordinary native Stop can run a callback. The observed Stops, including the
unprepared turn and compaction, changed no files in the inspected framework
closeout, receipt, completion, checkpoint or shared closeout directories.
The native compaction checkpoint stayed within Antigravity's own history.

The existing framework checkpoint producer and reader cover a different
boundary. The reader accepts Claude records of session exit and verifies the
candidate through Claude's readback. It rejects an Antigravity record in the
shared checkpoint directory and would suppress delivery. The current candidate
prepare path also acquires shared closeout ownership, while the handoff core has
no Antigravity provider to finish that ownership. Those paths provide no safe
Antigravity Stop-to-framework-checkpoint route. Existing readback by a fresh
Antigravity `SessionStart` can still consume eligible prior evidence, including
a verified Claude checkpoint. [Checkpoint reader](../../runtime_hooks/core/memory_delivery.py#L121),
[candidate prepare](../../governance_tools/prepare_closeout_candidate.py#L219),
[handoff provider mapping](../../governance_tools/closeout_handoff.py#L69)

## Governed context reset and resume (C1)

The native test verifies transport of a deterministic compaction summary. It
also demonstrates failures to reject stale and wrong-worktree conversation
history. The workspace guard protects framework delivery on a fresh
`SessionStart`. A continuing conversation can bypass that event, so the guard
cannot establish authorization, freshness or worktree isolation for native
resume. The existing context-reset procedure calls for checking the actual
repository and current PLAN, reloading the system prompt and using verified
active-task state to determine the current checkpoint and first unfinished step.
If a saved conversation belongs to another repository or conflicts with current
sources, restart in the confirmed worktree using the authorized current task.
[Framework context-reset procedure](../../governance/SYSTEM_PROMPT.md#221-context-reset--compaction-recovery)

## Manual continuation in the same worktree

For a fresh Antigravity CLI conversation, register the existing Python adapter
as a `SessionStart` command in the consumer's `.agents/hooks.json`. Supply
the absolute script path to `runtime_hooks/adapters/antigravity/session_start.py`
and `--project-root` followed by the absolute consumer worktree path. Add
`--enable-memory-delivery` only when opting into verified memory delivery.
The hook receives the native JSON on stdin. A successful start emits the
conversation's root-bound envelope under `artifacts/runtime/sessions/`.

When the owner requests a handoff, use that conversation ID to print the
worktree and sources the successor should read. Run the framework entrypoint
with the consumer worktree as its explicit target:

```sh
python -m governance_tools.manage_agent_closeout --project-root "<consumer-worktree>" --format json handoff --agent antigravity --session-id "<conversation-id>"
```

Pass the output to the successor with the existing task packet. The command
checks the session envelope and the two project files. It writes no closeout,
receipt, ownership record or memory. A successful manual handoff leaves formal
closeout at `NOT_PERSISTED`. A missing or mismatched binding blocks the handoff.

## Evidence limits

- `python -X utf8 -m pytest tests/test_antigravity_session_start.py tests/test_memory_delivery.py -q --basetemp <fresh-temp-path>` passed 148 tests. It covers verified single-worktree delivery, refusal before mutation for mixed Git worktrees, legacy payloads, and existing fresh versus stale and wrong-repository source checks.
- The loopback probe establishes CLI event dispatch, checkpoint transport and the framework adapter's observed behavior. Live model interpretation, App and IDE lifecycle parity, automatic governed recovery and formal Antigravity closeout remain unverified.
- Prior evidence on `agy` 1.5.19 covered isolated native SessionStart delivery and consumption of a Codex-origin closeout. [Prior delivery scenarios](https://github.com/Gavin0099/ai-governance-framework/issues/376#issuecomment-7253263547), [prior cross-provider handoff](https://github.com/Gavin0099/ai-governance-framework/issues/376#issuecomment-7253572462)
