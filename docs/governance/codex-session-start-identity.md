# Codex SessionStart identity

This bounded adapter establishes identity for Codex native SessionStart events.
It uses the existing envelope writer. It does not itself run session closeout or
create closeout candidates. The PR also rejects ambiguous Codex closeout fallback
identity, following the separately authorized P1 repair; canonical schema,
envelope writer and Stop event routing remain unchanged.

## Install

From the framework checkout, explicitly name the consumer Git root:

```powershell
python runtime_hooks/adapters/codex/session_start.py --install --project-root E:/path/to/consumer
```

Installation adds one SessionStart group to `.codex/hooks.json`, preserving
existing Stop and consumer hook values. The framework script location and
consumer root are bound at installation. On Windows, the command uses the
installer's Python executable and encoded PowerShell transport. Repeated
installation with the same binding is a no-op; differing owned bindings and
malformed configuration are refused rather than silently replaced.
Inspect the generated config and accept Codex's native hook trust prompt if
required. Do not install from a temporary checkout that will be removed.

## Identity contract

New Codex sessions use envelope version `1.1`. Its `repo_binding.consumer_root`
is the resolved consumer Git worktree root checked against the native cwd and
installed root at SessionStart; `repo_binding.source=codex_session_start` is a
provenance label, not authentication. The shared reader validates the complete
binding, provider and contained session path. Same HEAD does not make two
worktrees the same consumer. This is correctness binding, not a security boundary.

### VS Code

VS Code uses the same contract with its own identity (#225, #227):
`provider=github-copilot-vscode`, `repo_binding.source=vscode_session_start`,
created through `establish_bound_session` in
`runtime_hooks/core/_bound_session_start.py` with `.vscode-start.lock`. A
session id one provider created is never adopted by the other.

- **Installed root.** Codex checks the payload cwd against the `--project-root`
  written at install time. For VS Code the equivalent anchor is the installed
  bridge's own location, `<root>/.github/hooks/ai-governance-lifecycle.py`: a
  payload whose cwd resolves to a different worktree is rejected and nothing is
  written. When the bridge runs from anywhere else (the framework source, in
  development or tests) there is no install anchor and the root comes from the
  payload.
- **Payload rules (as for Codex).** Only `hook_event_name=SessionStart` may
  establish or preserve an identity; any other or missing event is rejected
  before any write. VS Code's Local harness currently always sends
  `source=new`; Codex's `resume`/`compact` sources are not claimed as VS Code
  features. The bridge only guards against them: if a payload ever says
  `resume` or `compact`, an existing identity is required and no start time is
  invented.
- **Bridge newer than framework.** If the framework the bridge resolves has no
  `_bound_session_start`, it can neither write nor read a VS Code `1.1`
  envelope; the bridge keeps that framework's legacy `1.0` envelope and reports
  `session_envelope_binding=legacy` with
  `session_envelope_binding_reason=framework_without_root_bound_support`. This
  is the only downgrade, and it keeps the identity rules: the event and
  installed-root checks run in the bridge before the framework import; an
  existing identity is preserved, never rewritten; one owned by another
  provider is refused; and `resume`/`compact` without an identity is refused.
  Only an absent `runtime_hooks.core._bound_session_start` counts as "too old" —
  a broken dependency inside it, or a module without `establish_bound_session`,
  is reported as an error with nothing written.
- **One SessionStart registration for both Copilot clients (owner ruling
  2026-11-11).** VS Code agent mode runs on the same Copilot runtime as the
  standalone Copilot CLI and loads every `.github/hooks/*.json`, so the
  Copilot-format `sessionStart` in `.github/hooks/ai-governance-copilot.json`
  (`--surface auto`) is the only governed SessionStart; the VS Code-format file
  carries no SessionStart. A snake_case payload (`session_id`) is routed to
  `vscode` and bound as before. A camelCase payload (`sessionId`) is bound
  through the same `establish_bound_session`, with the provider taken from the
  client the runtime itself recorded for the session before any hook ran,
  `$COPILOT_HOME/session-state/<id>/workspace.yaml` `client_name`
  (`governance_tools/copilot_session_state.py`): `vscode-agent-host` →
  `github-copilot-vscode` (`vscode_session_start`), `github/cli` →
  `github-copilot` (`copilot_cli_session_start`). A missing or mismatched record
  or an unknown client establishes nothing. The result does not depend on which
  hook ran first; an existing envelope (`1.0` or `1.1`) is preserved and never
  upgraded, and one owned by another provider is refused.
- **SessionStart hands off a root-bound Copilot id.** The shared hook names the
  id in top-level `additionalContext`. VS Code can receive the id again when it
  resumes a root-bound session. For CLI, this start's runtime record must confirm
  the identity's provider, and the effective `sessionEnd` command for the current
  platform must invoke the governed entry from the repository root. Preserving
  an envelope on resume does not verify the CLI provider. Without the id, report
  the closeout as not persisted. Use the id only at an owner-authorized closeout;
  never take it from `.current-session-id`. After `PREPARED`, report `PREPARED` /
  `PENDING_HOOK`: VS Code Stop runs the formal closeout after the turn, while
  CLI `sessionEnd` runs it when the session ends (not after the turn). A resumed
  CLI session loads repository hooks only with persistent folder trust;
  `--trust-folder` cannot be combined with `--resume`. Do not run
  `manual_fallback` after preparation. The note proves nothing; only R2's
  valid canonical closeout and `RELEASED` ownership confirm success.
- **Owner ruling (2026-11-18).** `prepare_closeout_candidate` trusts the session
  ID supplied by the agent. It checks that the ID has a qualified envelope and
  is unconsumed. Caller identity is outside the prepare check, so in one
  consumer a session can prepare for another live session, including one from
  another provider. This is part of the cooperative threat model. R2 still
  verifies the named session's own transcript and identity at closeout.
- **VS Code Stop is an execution point only.** The VS Code-format file wires
  `Stop` to `--event-type agent_stop --surface vscode`. Stop fires every turn:
  without a `1.1` `github-copilot-vscode` identity, or when this session is not
  the R2 owner of a prepared candidate, it returns without any write (not even
  the R2 lock file). Otherwise it runs `session_closeout_entry.py --agent-id
  copilot --trigger-mode native_hook`, which first requires that identity and
  that the transcript is the runtime's `events.jsonl` for this session in this
  consumer (session ids, working directories and git roots; the consumer or its
  registered framework submodule), and only then enters R2. Stop never prepares
  a candidate, never releases on its own and is never treated as session end.
  VS Code never fired `SessionEnd` in the 2026-11-11 probe.
- **Copilot CLI sessionEnd of a prepared session releases R2.** A root-bound
  CLI session can now prepare a candidate, so its `sessionEnd` must not take the
  direct session_end path, which produces no release proof and would leave the
  owner `OWNED` (review on #297). When the session is the R2 owner of a
  prepared candidate, `sessionEnd` runs the same protected entry, with the
  runtime's `events.jsonl` for the session as transcript and the identity's own
  provider as the expected client; anything wrong refuses and the owner stays
  `OWNED`, never `valid`. Without a prepared candidate the existing session_end
  path handles the refusal. For missing closeout input it writes the
  `FAIL_CLOSED_CLOSEOUT_MISSING` audit with `NOT CLAIMED` for a non-stateless
  session and leaves the completion marker absent. The bridge deliberately
  exits `1` when the closeout result has `ok: false`. Copilot CLI displays that
  status as “Hook command failed” even when the audit was written successfully.
- **Replay digest verification.** The binding-enforced session-end hook checks
  the digest on replay when the completion marker carries
  `canonical_closeout_sha256`. Without that field, the binding-enforced entries
  keep their legacy replay behavior. These entries include unprepared Copilot
  CLI and shared VS Code `SessionEnd`, the direct hook CLI and its PowerShell
  wrapper, and `session_closeout_entry.run()`. The standalone core CLI also
  checks the digest when present. With a digest-less marker, it re-runs closeout
  and, on success, writes the canonical closeout and records its digest in the
  completion marker. Per-turn VS Code and Codex Stop events skip released
  sessions by design.

Both payload shapes are tested through the real installer and the installed
`sessionStart` command. The provider record and transcript shape come from a
local probe (VS Code 1.145.3, Copilot runtime 1.0.103); the formal consumer run
is still pending.

The shared reader supports both `1.0` and `1.1` before the adapter emits `1.1`.
Existing `1.0` envelopes remain byte-preserved and usable by existing closeout;
they have no qualified root binding and must not be treated as root-bound by a
future preparation entry. Resume/compact never backfill old identities. New `1.1`
envelopes are published atomically; malformed, copied-to-wrong-root or unknown
versions reject without rebinding. Existing consumed sessions are never reset.

Deploy reader support before enabling the new writer on any formal path. A
SessionStart hook using this version paired with an older closeout reader is
not qualified: inspect the actual framework locations bound by both commands
before activation. Do not downgrade written envelopes to make an old reader pass.
This change neither activates consumers nor implements candidate preparation.

The native payload must contain SessionStart, a supported source, a safe
explicit session_id, and cwd within the installed Git root. No ID is generated
and no root is taken from a prior session's pointer.

| Event condition | Behavior |
|---|---|
| startup / clear, new ID | Write envelope through the existing writer |
| Existing valid envelope, any supported source | Preserve every envelope byte; refresh runtime current-session pointer |
| resume / compact, no envelope | Report failure; do not invent the original start time |
| Invalid envelope / wrong root / unsafe ID | Report failure without replacing identity |
| Existing completion marker | Preserve consumption; never delete or reset completion |
| Concurrent same-ID startup | One writer; conflicting invocation reports failure without resetting identity |

The adapter's exclusive lock is removed on ordinary success/failure. If the
process is killed while holding it, the next event reports that startup is
already running. Diagnose process/lock ownership before removing a stale lock;
there is no automatic recovery that can rewrite identity.

The adapter only produces the envelope, not candidate task_intent/work_summary.
Binding can still reject closeout when no current-session candidate exists.
It does not retroactively repair sessions that started without the hook.
Existing candidates remain eligible across resume/compact because started_at
is preserved. Completed sessions remain consumed.

### Claude Code

Claude Code uses the same identity contract with `provider=claude`,
`repo_binding.source=claude_session_start`, through
`runtime_hooks/adapters/claude_code/session_lifecycle.py` (design: #231,
`docs/proposals/2026-10-claude-code-session-lifecycle.md`). After baseline
adoption, run this from the registered framework checkout:

```text
python -m governance_tools.manage_agent_closeout --project-root <repo> install --agent claude
```

It installs SessionStart, SessionEnd, PreToolUse and PostToolBatch, projects the formal closeout guidance
into `CLAUDE.md` and `AGENTS.md`, and removes any legacy governance Stop
closeout. Claude Code's `Stop` fires after every response.

- **SessionStart**: `startup`/`clear`/`fork` create an identity; `resume`/`compact`
  preserve an existing one. A `resume` without an identity (older Claude Code may
  report a fork that way) never invents one: the session stays unbound and the
  context says saving is unavailable. The cwd is matched by Git worktree root, so
  Claude may start in a subdirectory. Another provider's identity is never
  adopted.
- **Compact recovery**: Claude Code SessionStart with source `compact` marks
  recovery pending even if identity verification fails. The guard requires Read
  results containing the SYSTEM_PROMPT section 2.2.1 heading and at least part of
  PLAN and the active task when present and nonempty. For SYSTEM_PROMPT it uses
  the framework copy if only it has the heading and skips the requirement if
  none has it. It checks returned text only, without verifying complete reads
  or understanding.
  During recovery it allows Read, Grep, Glob, ToolSearch, and a fixed set of Git
  status queries. `git status` may refresh Git's index and run a file-system
  monitor configured by the user. Background work already running and subagents
  continue. Without a working SessionStart or PreToolUse hook, tools are not
  refused. If only PostToolBatch is missing or fails, refusal continues after
  successful reads until the owner deletes the session's state file under
  `artifacts/runtime/compact-recovery/`. An existing install is reported as stale
  until `install --agent claude` is run again. The owner must first remove any
  hand-made binding from their home settings, which the installer leaves alone.
- **Read-back**: SessionStart injects at most 800 characters of the latest
  checkpointed summary, used only when the candidate's SHA-256 matches the
  checkpoint, marked as data, from this worktree's Claude sessions only.
  Ambiguous states are reported (`exit_unconfirmed`, `checkpoint_mismatch`,
  `UNKNOWN`), never presented as success.
- **SessionEnd**: writes a resumable checkpoint to
  `artifacts/runtime/session-checkpoints/<session_id>.json` (timeout 5 s); no
  completion marker and no consumption, so `claude --resume` can continue and
  save again. Receipts-style fields use `trigger_mode=native_hook` with the
  payload's `hook_event_name`/`reason` as evidence. SessionEnd may not run at
  all; the next SessionStart derives the state from what is on disk.
- **Formal closeout stays explicit.** The shared closeout allows one owning
  session per worktree: after a session prepares a summary, a *new* session can
  read it back but cannot save its own until the previous session's formal
  closeout releases ownership. SessionStart says so when it applies. On an
  explicit owner request, prepare first, then run
  `python -B -m governance_tools.claude_formal_closeout --owner-request "<what the owner asked>" --project-root <repo> --session-id <session-id> --transcript-path <session.jsonl>`
  from the registered framework checkout. Pass the absolute transcript path.
- **Install reports what it cannot promise.** `install` and `verify` carry a
  `closeout_readiness` field. The save-progress command SessionStart declares
  needs the framework to be a registered submodule of the project root and the
  root's governance markers (`AGENTS.md`, `governance/`) to be present; neither
  was checked at install time, so a configuration-only `installed` was reported
  for layouts where that command had no success path (#257). Preconditions that
  are unmet and preconditions that could not be read are reported separately, and
  transient state — a dirty framework checkout, a moved gitlink — stays with the
  pipeline's own fail-closed validation rather than being predicted here.
- **Inherited `GIT_*` overrides.** The preparation entry rejects inherited Git
  environment overrides, because its readers must not be handed a different
  repository or index. Interactive helper selectors (`GIT_EDITOR`,
  `GIT_SEQUENCE_EDITOR`, `GIT_PAGER`) are tolerated and dropped from every child
  Git environment: they name a program Git may launch, cannot redirect what Git
  reads, and an agent harness sets `GIT_EDITOR` unconditionally, which made the
  declared command impossible to run as declared (#257). Codex on Windows also
  injects `safe.directory` entries for its own checkout into every sandboxed
  command. `prepare_closeout_candidate.py` drops a bundle that names only the
  consumer root (optionally followed by `/*`) and never uses it: trust still has
  to come from the process `HOME` (#327). Every other `GIT_*` name, apart from the
  shared host hardening allowlist, is still rejected before any runtime write.

## Event boundary and evidence

### Concurrent-session closeout identity

The repository-wide current-session marker remains a convenience pointer, not
authority to consume a Codex candidate. Codex native integrations must pass
`--agent-id codex` and a valid `session_id` in stdin. Missing, malformed, unsafe,
or conflicting identity fails before the pipeline. Exit 1 reports a failed hook;
it does not request a new Codex turn via exit 2.

Manual Codex closeout must name the intended session explicitly:

```powershell
python governance_tools/session_closeout_entry.py --project-root E:/path/to/consumer --agent-id codex --session-id actual-session-id --trigger-mode manual_fallback --format json
```

CLI and stdin identities must agree when both are supplied. The core closeout
hook also rejects an untagged/manual fallback pointing at a Codex envelope,
so the previously reproduced missing-ID path cannot consume another Codex
session. Other providers' existing fallback behavior is retained; callers must
not intentionally disguise a Codex invocation as another provider. Existing
receipt schema and historical records are unchanged.

Codex synthetic smoke creates a unique `codex-smoke-*` envelope and passes that
identity explicitly. It cannot consume an existing session's candidate. Like
the existing envelope writer, it advances the repository's convenience marker;
run smoke in an isolated test repo. Its receipt proves synthetic pipeline
execution, not a real session's valid content or native lifecycle activation.

Official hook documentation distinguishes SessionStart from turn Stop and
session SessionEnd: <https://learn.chatgpt.com/docs/hooks>.
Changing closeout from Stop to SessionEnd is a separate decision. This slice
does not assert end-to-end closeout correctness or qualify Codex lifecycle
behavior solely from isolated tests.

Validation:

```powershell
python -m pytest tests/test_codex_session_start.py tests/test_codex_windows_hook_command.py -q
```

P1 regression and receipt compatibility:

```powershell
python -m pytest tests/test_codex_closeout_identity.py tests/test_codex_session_start.py tests/test_codex_windows_hook_command.py tests/test_agent_closeout_receipt.py tests/test_session_closeout_entry_no_ledger_write.py -q
```

Tests exercise JSON stdin, Windows native PowerShell command transport,
space/quote paths, stable envelope bytes, candidate binding, consumption,
missing/invalid identity, wrong root, and preserving unrelated hooks.
