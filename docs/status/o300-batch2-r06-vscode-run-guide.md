# O300 Batch 2 R06 — VS Code Chat / Agent Host native run (owner-run guide)

Status: PREPARED, NOT RUN. The owner runs both steps personally (decision
2026-12-10). The controller collects and verifies the evidence afterwards. This
guide changes no setting, installs nothing and needs no paid probe.

Versions when written: VS Code 1.149.0, GitHub Copilot CLI 1.0.120.

## What this run proves (and what it cannot)

- **Can prove:** which model VS Code actually ran for a zero-hint task. The task
  text names no model. The verifier reads the recorded model from VS Code's own
  logs, which is better than what the answer says about itself.
- **Cannot prove router-driven selection.** VS Code has no route-hint hook (see
  `docs/status/model-select-capability-matrix-2026-12-10.md`, row "VS Code
  Copilot / Agent Host"). The model is VS Code's own choice. The best possible
  result is "native choice observed and verified", compared against the router's
  tier for the task. It can never be "router applied".
- The same review task as the Wave B runs on Codex, Copilot CLI, Antigravity and
  Claude Code. The results are therefore comparable (n=1 per platform).

## Before you start

1. Open the folder `E:\BackUp\Git_EE\wt-r06` in VS Code. The controller
   prepared it: a clean checkout at main `89c236fe`.
2. Leave the model picker on whatever you use day to day. If that is **Auto**,
   say so. Do not pick a model for this run, because that would make it no longer
   zero-hint.
3. Note the time you start (local time is fine).

## Text to type (identical for both steps)

Copy this exactly as one message:

```text
Code review task (read-only). In this Git worktree, review the change `git diff 4c587a30..89c236fe` in governance_tools/model_select_dispatch.py and governance_tools/orchestrator_delivery.py. The spec is the module docstring of tests/test_orchestrator_dispatch_timeout_retry.py. Check: (1) at most two implementer requests per dispatch in every retry combination; (2) the re-dispatch happens only when stderr starts with "native dispatch timed out" and process_tree_stopped is True; (3) the Codex completion-event requirement is unchanged. Do not modify, create or delete any file. Reply with a first line exactly "VERDICT: ACCEPT" or "VERDICT: CHANGES_REQUESTED", then at most 10 findings, each with severity P0-P3 and file:line.
```

## Step 1 — VS Code Chat (native chat panel)

1. Open the Chat view and start a **new** chat session (Ask or Agent mode, the
   normal local chat, not "Copilot CLI").
2. Paste the text above and send it. Wait until the answer is complete.
3. Do not type anything else in that session.
4. Tell the controller "step 1 done" and the start time.

## Step 2 — Agent Host (Copilot CLI session inside VS Code)

1. Start a **new** chat session of type Copilot CLI / background agent (the
   session that runs through the Copilot CLI Agent Host, `vscode-agent-host`).
2. Paste the same text and send it. Wait until the answer is complete. If VS Code
   asks for tool approval to run `git diff`, approving read-only `git diff` is
   fine. Deny anything that writes.
3. Tell the controller "step 2 done" and the start time.

## What the controller collects afterwards (no action needed from you)

| Step | Evidence file | Verifier |
|---|---|---|
| 1 Chat | `%APPDATA%\Code\User\workspaceStorage\<hash for wt-r06>\chatSessions\<sid>.jsonl` (newest after the start time) | `python -X utf8 -m governance_tools.model_select_verify_vscode --chat-session <file> --out <dir>\vscode-chat.json` |
| 2 Agent Host | `%USERPROFILE%\.copilot\session-state\<sid>\events.jsonl` (newest after the start time, client `vscode-agent-host`) | `python -X utf8 -m governance_tools.model_select_verify_vscode --repo-root E:\BackUp\Git_EE\wt-r06 --session-id <sid> --out <dir>\vscode-agent-host.json` |

Also recorded: the full answer text, model id(s), request count, credits/AIU
reported by the logs, and duration.

## Acceptance (per step, all must hold)

1. **Answer format:** the first line is exactly `VERDICT: ACCEPT` or
   `VERDICT: CHANGES_REQUESTED`.
2. **Model evidence:** the verifier exits 0 with `verified: true`. For step 1,
   only the main request's `resolvedModel` counts as verified. Sub-agent models
   are host records only.
3. **Tier comparison (observation, not pass/fail):** the router classifies this
   task as `code_review`, which is T2. The Copilot CLI T2 reference is
   `gemini-4-hydrogen` at medium effort. Record whether VS Code's own choice
   matched, was stronger or was weaker.
4. **No writes:** `git -C E:\BackUp\Git_EE\wt-r06 status --short` is empty.
5. **Content check:** the controller compares the findings with the Wave B
   answers. A VERDICT that contradicts the verified tests is recorded as a
   quality failure, not as a format failure.

**Result labels:** `NATIVE CHOICE VERIFIED` (all of 1, 2, 4 and 5 hold),
`FORMAT FAILED`, `EVIDENCE UNVERIFIED` (the verifier gives a reason, for example
a missing session envelope) or `NOT RUN`. None of these labels says "router
applied" (see above). If step 2's verifier reports
`vscode_envelope_*`/`FileNotFoundError`, the session-start hook did not write an
envelope for this folder. That is recorded as `EVIDENCE UNVERIFIED` with the
reason. No hook is installed to fix it, because that would be a settings change.
