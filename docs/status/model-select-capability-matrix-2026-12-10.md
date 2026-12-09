# Model Select capability matrix

Date: 2026-12-10. Baseline: `origin/main` f8e920c2.

This is an evidence map, not an acceptance claim. It records, per platform, what the code at the baseline commit does and where the evidence lives. It does not claim four-platform completion: #401 R2 (native qualification on real consumers with zero model hints) is open, and #401 carries no paid-execution authority. Cells were checked by reading code and tests, not by running any model CLI.

Legend: YES = implemented and covered by a test; PARTIAL = implemented for part of the platform or advisory only; NO = absent in code; UNKNOWN = not verifiable from the repo.

## Matrix

| Platform | (a) Tier classification | (b) PROFILE_REGISTRY | (c) Framework can dispatch | (d) Effective-model evidence | (e) Usage/cost accounting | (f) Sub-agent attribution | (g) Route hint hook | (h) Zero-hint real-consumer acceptance (R2) |
|---|---|---|---|---|---|---|---|---|
| Codex CLI | YES (platform-neutral `classify_task_tier`, dispatch.py:84) | YES (router.py:51-55; luna/terra/sol) | YES (`codex exec`, dispatch.py:1680) | YES, rollout `turn_context` (`_codex_model_evidence` :205, check :1761-1768) | YES (`_observations` :1133) | PARTIAL: collab sub-agent usage is only flagged `codex_subagent_usage_unattributed` (:1777-1786) | NO (none in `runtime_hooks/adapters/codex`; entry-file rule only) | UNKNOWN, open. `.agent/model-routing.md:109-116`: nested `codex exec` never started inside a workspace-write sandbox without network |
| Claude Code | YES | YES (router.py:56-61; haiku/sonnet/opus) | PARTIAL: headless `claude -p --model` exists (dispatch.py:1675) but day-to-day use is native sub-agent delegation, not framework dispatch | PARTIAL: `claude -p` JSON `modelUsage` keys (:1146-1150, `_model_matches` :1215); native sub-agent path only via `orchestrator_client_observations._claude` :42 | PARTIAL: `claude -p` path only; native sub-agent usage not captured by Model Select | NO for Model Select (W05); `.agent/model-routing.md:100-102`: effort unknown in sub-agent transcripts | YES (`runtime_hooks/adapters/claude_code/model_route_hint.py:22`; installer `model_select_hooks.install` :72; `tests/test_model_select_hooks.py`) | UNKNOWN, open. Delegates only with the hint (`.agent/model-routing.md:109-111`) |
| Copilot CLI | YES | YES (router.py:62-67; haiku-5.5/hydrogen/neon; Auto-only table :84-91) | YES (native exe, `--model`, `--reasoning-effort`, dispatch.py:1687-1711) | YES, `usage_record` telemetry (`_copilot_telemetry` :715) | YES (`_copilot_usage` :284, per-call reconcile :377) | PARTIAL: per-agent reconcile (:347) is built around the VS Code event stream; CLI sub-agent coverage UNVERIFIED | PARTIAL: `runtime_hooks/adapters/copilot/model_route_hint.py` plus `install_copilot` (hooks.py:141, `tests/test_model_select_copilot_hook.py:79`). The `.agent/model-routing.md:112-113` note ("no prompt-context hook") predates it | UNKNOWN, open |
| VS Code Copilot / Agent Host | YES | PARTIAL: `vscode` holds only `deterministic` (router.py:68); real models come from `--vscode-profile TIER=MODEL` (:95-112, :115) | YES, Agent Host via AHP 1.1 (`_vscode_executor` :1331); native chat has no executor | YES, SDK evidence (`verify_vscode_session_telemetry` :979, `read_vscode_chat_session` :1012; PR #477) | YES (multi-call SDK usage, `_match_vscode_dispatch_usage` :578; PR #435) | YES (`_copilot_is_subagent` :271, `_copilot_bound_subagents` :491; PR #478; `tests/test_model_select_vscode_subagents.py`) | NO (no VS Code hook; the Copilot hook file is for the CLI) | UNKNOWN, open. #401 S4 is n=1 with explicit sub-agent models |
| Antigravity (agy) | YES | YES (router.py:69-77) + `_ADDITIONAL_PROFILES` T3 `gemini-4-neon-high` (router.py:80-82) | YES (`agy -p --model`, dispatch.py:1712-1722). Native sub-agents cannot execute commands (router.py:70-72) | YES, conversation `gen_metadata` (`_antigravity_evidence` :1232) | PARTIAL: tokens from conversation; per-task cost "plan quota; unknown" (`.agent/model-routing.md:73-77`) | NO: sub-agent aliases cannot carry T2/T3 (`.agent/model-routing.md:82-87`) | PARTIAL: `antigravity/pre_invocation.py:62-65` calls `route_hint` at invocation 0; installation wiring UNVERIFIED | UNKNOWN, open. Dispatched on its own in the 12-02/03 isolated runs (`.agent/model-routing.md:111-112`) |
| Gemini CLI | NO (classification is platform-neutral, but nothing routes to this platform) | NO (not in `PROFILE_REGISTRY`; `--platform` choices come from it, dispatch.py:2025) | NO (`_live_executor` raises "No built-in executor", :1718-1719) | NO | NO | NO | NO (`runtime_hooks/adapters/gemini` has lifecycle, pre/post task, no route hint) | NO |

Notes on the cells:

- Gemini-family models are reached today through Copilot (`gemini-4-hydrogen`, `gemini-4-neon`) and Antigravity (`gemini-4-*`). That is not a Gemini CLI route.
- Cell (a) is the same function for every platform. Its accuracy is a separate question (W04).
- Cell (d) in the Model Select sense means a dispatched attempt records requested and effective model (`_attempt` :1795, `_audit` :1855). Unknown usage stays `None`.

## Gaps and Batch 1 mapping

| # | Gap | Batch 1 unit |
|---|---|---|
| 1 | Route-to-record traceability. Neon High is an authorized alternative in `_ADDITIONAL_PROFILES` (router.py:80-82, PR #466) with a `qualified` record (router.py:239); that is consistent. The Codex T3 default `gpt-6.2-sol/xhigh` is an owner adoption whose record stays `candidate` (independent review failed in the 2026-12-02 qualification). W03 adds `tests/test_model_select_registry_consistency.py`, which lists that adoption explicitly and fails on any new untraced or unqualified route. | W03 (owner decision on the Codex T3 record) |
| 2 | Gemini CLI has no registry entry, no executor, no hint. Adding one is a new platform route without failure evidence, so it is out of Batch 1. | not in Batch 1 |
| 3 | Classification accuracy: T2 fallback for unknown text (dispatch.py:108), unrecognized `task_kind` visible only in the reason string (:110, PR #476), regex coverage. | W04 |
| 4 | Claude native sub-agent effective model and usage are not captured by Model Select (only via orchestrator observations). Effort is not recorded in transcripts. | W05 |
| 5 | A patch-format HOLD (model emits a malformed patch) has no bounded re-dispatch policy. Existing bounds: `max_escalations=2` (dispatch.py:1892), T0 retry (PR #472). | W06 |
| 6 | #401 R2: zero-hint real-consumer acceptance on all four platforms. Gates #426. | not in Batch 1 |
| 7 | #401 R3/R4: GPT/Claude/Gemini comparison and adoption decision (needs paid-execution authority). | not in Batch 1 |
| 8 | Codex sub-agent usage is only flagged unattributed. Codex CLI cannot nest `codex exec` under a no-network sandbox. | not in Batch 1 |
| 9 | Copilot CLI sub-agent attribution is unverified. VS Code has no route hint hook. | not in Batch 1 |
| 10 | Antigravity per-task cost is unknown (plan quota). Sub-agents cannot run commands in agy 1.5.10. | not in Batch 1 |
| 11 | `.agent/model-routing.md` said Copilot CLI has no prompt-context hook, but `install_copilot` exists. W03 corrects the text and keeps R2 open. | W03 |

## How to keep this current

Re-check this page when any of these change:

- `governance_tools/model_select_router.py`: `PROFILE_REGISTRY`, `_ADDITIONAL_PROFILES`, `PROFILE_CANDIDATES`. Tests: `tests/test_model_select_router.py`.
- `governance_tools/model_select_dispatch.py`: `_live_executor`, the evidence extractors, `classify_task_tier`. Tests: `tests/test_model_select_dispatch.py`, `test_model_select_vscode_accounting.py`, `test_model_select_vscode_subagents.py`, `test_model_select_verify_vscode.py`.
- Hooks: `runtime_hooks/adapters/{claude_code,copilot,antigravity}/` and `governance_tools/model_select_hooks.py`. Tests: `tests/test_model_select_hooks.py`, `tests/test_model_select_copilot_hook.py`.
- Policy: `.agent/model-routing.md` (qualification table and dispatch notes).
- #401 comments (R2 evidence) and any platform version change (agy, Copilot CLI, VS Code), because these cells depend on platform telemetry.

Quick consistency check: every `PROFILE_REGISTRY` platform should have a `_live_executor` branch (or an explicit decision) and a row in this matrix.
