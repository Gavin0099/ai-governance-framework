# Shared closeout ownership: R2 v1

## Coverage and deployment boundary

Only `governance_tools.session_closeout_entry.main()` is the protected formal
receipt-producing entry. It requires an existing qualified R1 v1.1 session
and prepared R2 owner. Missing ownership rejects before the pipeline; no legacy
fallback is provided. Merging this code does not authorize consumer activation.
Existing installers and smoke producers do not implicitly create R2 ownership.

`run()`, direct `session_end_hook` / runtime-core calls, `scripts/run_closeout.ps1`,
`closeout.ps1`, and `processed_closeout_check` remain legacy/unprotected.
Arbitrary filesystem writers are outside this cooperative correctness contract.
Candidate preparation, summary generation, SessionStart installation, gate policy,
promotion and consumer activation are not implemented by R2.

## API and persistent state

`execution_exclusion(consumer_root)` verifies the Git worktree root and yields a
process/thread-scoped lease. Windows uses a nonblocking OS byte-range lock;
POSIX uses a nonblocking advisory flock. Failure rejects; no local-mutex fallback.
The lock file is neither truncated nor deleted. Process exit releases execution
exclusion, never persistent ownership.

Under the same lease:

1. `acquire_owner(lease, session_id, candidate_identity, text_digest)` reserves
   an append-only candidate path/hash and matching text hash, increments generation
   and atomically publishes `HOLD / preparation_pending` before payload writes.
2. The caller writes candidate and text from its inputs. R2 authors neither.
3. `confirm_prepared(lease, session_id, generation)` verifies latest candidate,
   exact payload bytes and R1 session binding, then publishes `OWNED`.
4. Protected main calls `begin_closeout` before its first shared-text read.
   This reserves a timestamp-sortable exact receipt identity and publishes
   `HOLD / closeout_pending`. The same OS lease spans the entire pipeline.
5. Before a protected direct closeout publishes its completion marker, it
   attempts to seal a recovery checkpoint for the reserved receipt. Receipt publication
   is atomic, schema-validated and read back. Finalization
   verifies completion, exact reserved receipt, payload hashes and full receipt
   SHA256; publishes an immutable release record, then `RELEASED` owner with
   read-back. Only then may another session acquire ownership.

Storage is under `artifacts/runtime/shared-closeout/`: `execution.lock`,
`owner.json`, `receipt-checkpoints/<reserved-id>.json`, and
`releases/<generation>.json`. Candidate paths are session-scoped
under `artifacts/runtime/closeout_candidates/`; text remains the shared
`artifacts/session-closeout.txt`. Path redirection and escaping are rejected.

A same-session unconsumed preparation retry must reserve a new candidate;
previous candidates are never changed or deleted. Another session cannot take
an OWNED/HOLD generation. Consumed sessions cannot prepare again.

**Owner ruling (2026-11-18).** `prepare_closeout_candidate` trusts the session
ID supplied by the agent. It checks for a qualified envelope and an unconsumed
session. Caller identity is outside the prepare check, so in one consumer a
session can prepare for another live session, including one from another
provider. This is part of the cooperative threat model. R2 still verifies the
named session's own transcript and identity at closeout.

Initial adoption requires no shared text, unexplained ownership/release artifacts,
or active/orphan/incomplete lifecycle evidence. The bounded inventory covers
sessions, candidates, closeout candidates, completions, closeouts, curated,
summaries, verdicts, traces and receipts. Unknown states are not implicitly FREE.
There is no automatic cleanup or migration.

## Receipt compatibility

Outer receipt schema stays v1.5. Optional strict `r2_binding` records extension
schema v1.0, consumer root, session ID, positive integer generation, candidate
path/SHA256, expected text digest and reserved receipt identity. It is forbidden
on earlier outer versions. Legacy receipts omit it and remain schema-valid.
Text digest is not the SHA256 of the complete published receipt.

The reserved name uses `closeout_receipt_<UTC timestamp>_r2_<UUID>.json`, preserving
existing timestamp-based latest-receipt ordering without changing those readers.

## Crash recovery

Completion is not release. Gate blocked is not ownership failure: a completed
pipeline with a fully published valid receipt can release ownership, without
changing whether its evidence is admissible.

Before reserving a receipt, the handoff records its chosen identity in
`begin-intent/<attempt_id>.json` for the exact request and generation.
If it stops in `HOLD/closeout_pending` before binding the claim, retry the
same request for the same session. Under the execution lock, the handoff
reuses the last claim and reservation only when all claims are unbound,
the last intent exactly matches the request, claim, generation and reserved
identity, and there is no matching ingestion row, ingestion proof, receipt
material, receipt, release, completion marker or finalization. Other entries
mint their own identities, so a different reservation or a missing or altered
intent (including a pre-upgrade crash without one) prevents this recovery.

If receipt publication succeeds but release is interrupted, the owner stays HOLD.
Use only the explicitly reserved identity:

```text
python -m governance_tools.shared_closeout_ownership reconcile-release --consumer-root <root> --session-id <id> --generation <generation> --receipt-identity <reserved-id>
```

Reconciliation holds the same OS exclusion, checks current owner/session/generation,
completion, reserved receipt schema/binding/checksum and retained payloads. It
never scans for a latest receipt, reruns closeout, regenerates summaries, or resets
completion. An already-published exact release record is reused unchanged; a
conflicting record rejects. Exact already-RELEASED reconciliation is idempotent.
Missing/partial/malformed receipt or mismatched ownership remains fail-closed.

### Interrupted direct closeout

For a protected direct closeout with a published completion marker, use the
exact reservation from the current owner:

```text
python -m governance_tools.shared_closeout_ownership recover-interruption --consumer-root <root> --session-id <id> --generation <generation> --receipt-identity <reserved-id>
```

The immutable checkpoint is written before the completion marker. On success,
the marker includes `receipt_checkpoint_sha256` in the same atomic write as the
canonical closeout digest. The checkpoint binds the worktree, session,
generation, candidate, shared text, reserved receipt, session envelope,
session-specific completion artifacts and any verified daily record. Other
sessions may overwrite `artifacts/governance/runtime_phase_summary.json`.
The file must still exist, and its bytes are outside the seal.
A process exit before marker publication leaves an unconsumed HOLD.

The pre-marker gate evaluation serves the checkpoint only. If evaluating or
sealing it raises an ordinary exception, closeout logs one diagnostic line to
stderr and publishes the marker without the checkpoint digest. Normal closeout
evaluates policy and gate after the core returns, including when sealing succeeds.

Under the execution lock, `recover-interruption` checks the sealed checkpoint
against the reservation. For an existing normal receipt, it uses the original
receipt proof rules and checks identity against the checkpoint. For a missing
receipt, it requires a sealed gate pass, verifies the sealed evidence, and
rechecks any required Codex test proof. The recovered receipt uses the existing
schema and identifies the recovery command as its entrypoint. Its
`hook_outcome` records `ok: false`, `gate_blocked: false`, and
`hook_outcome_unproven_after_interruption`: no receipt recorded whether the hook
returned. Exit code `0` reflects the sealed gate pass. A release is proven by an
owner in state `RELEASED` together with its matching release record. The outer hook remains unproven in evaluation and
native-hook evidence reports.
The memory eligibility reason is
`unknown_after_interruption`. Recovery reuses an exact release record and leaves
closeout and memory untouched. Repeating it on the same released generation
rechecks the applicable evidence and returns `ALREADY_RELEASED`.

An interrupted reservation with no sealed checkpoint remains on HOLD under this command.
`reconcile-release` still accepts a valid already-published receipt under the
original release rules, including an eligible receipt with a blocked gate.

### Handoff after binding

After binding, recovery requires a valid reserved receipt or a
consistent receipt-material checkpoint on disk. When the completion marker
records `canonical_closeout_sha256`, replay and R2 release verification refuse
a missing or mismatched canonical closeout. A valid reserved receipt can be
reconciled once the exact accepted bytes are restored. If only a consistent
checkpoint exists, rerun the same authorized handoff: it publishes the receipt
and completes release directly.

### Known limitations

- A writer outside R2's lock can replace canonical bytes A with B after the
  marker binds A but before the handoff checkpoints receipt material. If the
  process then crashes before publishing the receipt, the owner stays in
  `HOLD`: A matches the marker but not the checkpoint, while B matches the
  checkpoint but not the marker. No existing command recovers this state.
- If the process stops after the handoff binds the claim but before either the reserved
  receipt or its checkpoint is written, no existing command can resume the
  handoff or release ownership, even if no completion marker was published.

Publication guarantees atomic visibility, not power-loss durability or
protection against hostile filesystem writers. Windows and POSIX
backends require separate platform evidence; local Windows tests do not qualify
POSIX or native host lifecycle activation.

## Observed manual-fallback compatibility limit

The existing receipt writer does not emit the seven output-mode/enforcement fields
already required by v1.5 for `trigger_mode=manual_fallback`. Protected main rejects this trigger before acquiring the OS lock, changing
ownership or entering the pipeline. The prepared session stays unconsumed and
its artifact bytes remain unchanged. Direct legacy receipt writer behavior is unchanged. R2 does not fabricate those fields or relax
the schema. Manual-fallback success is not qualified by this slice; this is a
separate delivery decision before activating that path. Synthetic/native-mode
fixture success does not qualify manual fallback.
