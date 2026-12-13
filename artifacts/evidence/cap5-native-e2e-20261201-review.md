# CAP5 precommit independent technical review record

Reviewer: `/root/cap5_review`, 2026-12-01. The reviewer and implementer were different agent sessions sharing a workspace. The review was read-only: no edits, commits, native sessions, test reruns or spawned agents. This record transcribes the reviewer-authored report and its staging delta approval. It is not a GitHub review object, merge authorization or final exact-HEAD approval.

## Review inputs checked

- `governance/SYSTEM_PROMPT.md`, `REVIEW_CRITERIA.md`, `AGENT.md`, `TESTING.md`, `ARCHITECTURE.md`.
- Owner packet: hook trust, defect 1, first action, DONE, claim ceiling and stage requirements.
- Targeted searches in `memory/03_knowledge_base.md` and `memory/04_review_log.md`; the prior Copilot envelope byte-preservation lesson was read.
- Three code/test diffs, red/green receipts and raw logs.
- Evidence summary, manifest, root preflight, S6, native metadata, selected logs and consumer snapshots.
- Two evidence `.gitattributes`, cached attributes, staged scope and index payloads.
- Initial PLAN date and added CAP5 row. The subsequent companion integration into the existing Now row was not part of this review.

## Decision summary

**Verdict: APPROVED, with two WARNING findings. Risk: Medium. No unresolved P0/P1 or other blocking code finding.**

This approved the fixed scope for its implementation commit. The parent subsequently reported implementation commit `c792b84fa4b5253c33002b1e2f09e8715759f59f`. This record preserves the precommit review and staging delta approval; it is not a new exact-HEAD review of that commit or the unfinished companion.

## Frozen decision boundary

- Current owner decision: submit minimal fixes for two reproduced defects and native attempt evidence in one integrated PR.
- DONE: real A-to-B attempts on three CLIs with native evidence or evidenced failure; regression coverage for confirmed defects; subsequent exact-HEAD review, PR and CI.
- Claim ceiling: **0/6 complete native loops PASS**. Three external platform blocks remain. PREPARED, checkpoint and CLI exit 0 cannot replace a complete loop.
- Review boundary: Codex uninstall, Copilot legacy PowerShell command, directly affected tests, evidence integrity and staged scope. No subsystem-wide qualification.

## Governance audit

### Architecture

Changes stay within existing adapter/infrastructure boundaries. No new authority, schema, validator or lifecycle route. Codex removal uses descending positions across multiple hooks in a group, multiple groups and multiple events. The new helper removes the selected group/event without reserializing surviving values. Preexisting empty groups remain.

### Native safety

Native interop: N/A. Platform shell differences apply. The original PowerShell 5.1 `|| true` produced ParserError in both regression cases. After the fix, the entry marker proves actual Python execution. Entry exit 0 and 7 both preserve the existing legacy fail-open behavior.

### Test integrity

The reviewer inspected and reused implementer evidence without rerunning tests:

- Codex regression red: 3 failed, 93 deselected.
- PowerShell regression red: 2 failed, 22 deselected.
- Initial Codex green: 96 passed.
- Final affected adapters green: **352 passed**, receipt exit 0 consistent with the raw log.

Coverage includes persisted configuration, repeated install/uninstall, multiple hooks in the same group, user handlers, CRLF, escaped strings, original number spellings, preexisting empty groups, unchanged trust config bytes, and PowerShell successful/failing entries. No fully-tested or full-native-loop qualification is claimed.

### Evidence integrity

Independent read-only checks:

- **89 captured copies** match manifest source bytes, SHA-256 and lengths.
- **9 selected logs** match decompressed hashes, lengths, event counts and original raw hashes.
- Both A candidate hashes match owner identity.
- A/B envelopes, B readbacks, owner state and summary limitations agree.
- After staging correction, **89 index payloads** match the manifest. Staged manifest and summary are byte-identical to the reviewed versions.
- **123 staged files** are all authorized code/test or designated evidence. Dispatcher raw files, PLAN and memory were excluded from the implementation commit.
- `git diff --check` and `git diff --cached --check` passed.

Selection is explicitly not a complete transcript and excludes opaque/private reasoning. Retries do not replace original failures. Claude deleted two rejected payloads; their original bytes cannot be supplied and that limitation is disclosed.

### Baseline and thread safety

The review uses the owner-accepted `f2ad4a1c73698c781e54fde078001f2e56ff7645` full-suite result: 9800 passed, 50 skipped, 33 deselected. The reviewer did not rerun baseline. Thread/async safety: N/A.

## Technical findings

### W1 — WARNING: group removal can change a surviving hook's trust index

- Label source: repository WARNING convention.
- Location: `governance_tools/manage_agent_closeout.py:1993`.
- Evidence: deleting a preceding group shifts a later hook's index. A regression explicitly checks a surviving Stop handler moving from group 1 to 0 while persisted trust config is not migrated. S6 confirms live consumer hook bytes and user config SHA are unchanged; live SessionStart remains at group 1.
- Rule: owner packet, defect 1 interaction with trust.
- Attribution: **exposed**; index-based trust is an existing mechanism.
- Current-decision impact: **no, for this engineering delivery**. The live binding retains its index. The evidence distinguishes one actual owner `/hooks` action from one additional action needed only if the live orphan is removed.
- Status/disposition: **carried-forward**. Real index migration requires owner `/hooks` approval again. Unchanged config bytes do not prove that a moved hook remains trusted.

### W2 — WARNING: missing native chain and evidence-retention violation remain

- Label source: repository WARNING convention.
- Location: evidence `summary.json`, `root-preflight.json` and selected native logs.
- Evidence: Codex/Claude owners remain OWNED without complete native receipt, release, completion or canonical memory. Actual Codex Stop invocation/outcome is UNKNOWN; missing root prerequisites are a separate inspection only. Claude checkpoint is not a formal closeout; deleting rejected payloads is not canceled by a later PREPARED result. Copilot lacks identity/lifecycle bridge; B's unrelated parent-memory read is disclosed.
- Rule: owner packet DONE and claim ceiling.
- Attribution: **exposed**.
- Current-decision impact: **no, for this engineering delivery**; owner DONE allows evidenced failures. Native capability qualification remains incomplete.
- Status: **carried-forward**. Disposition: **separate work**. No complete native PASS until real Stop/result and the canonical chain are evidenced.

## Evidence attributes delta approval

The two added `.gitattributes` apply only to this evidence directory and `test-results/cap5-*`:

- `-text` prevents autocrlf from changing captured candidate, owner and receipt bytes.
- The `.txt` whitespace exception preserves original diagnostic trailing spaces.
- Cached `git check-attr` confirms other receipts and runtime source are unaffected.
- No global Git config or trust setting changed.

**Delta verdict: APPROVED. No new P0/P1. W1/W2 remain.**

## Reviewed identities

Precommit base HEAD: `f2ad4a1c73698c781e54fde078001f2e56ff7645`.

| Surface | SHA-256 |
|---|---|
| `governance_tools/manage_agent_closeout.py` | `adc96ab38337fb42f9021b9be1e7e20046769e095c55528b6f01645ff2fcabb0` |
| `tests/test_codex_closeout_configuration.py` | `26905207fc4cf111b591fd1de29bd4fe68d879276342ee807df6fa6ba657c158` |
| `tests/test_copilot_hook_binding.py` | `eb3675421b21a8edd3061111c7da80cf4bd0f5ce3bc09f33b824eb97ffd61f85` |
| `manifest.json` | `81ec50ec2bf37793525bfe4349ff2f59f6e7c92edcc748f0ade904f36de37179` |
| `summary.json` | `1162fd68e8fe024e3072e942fcb867ed68f9f6fd9c99e2656359fb7e251a55e0` |

## Knowledge-base alignment and remaining review

One relevant byte-preservation lesson and three related review records were checked. No reintroduced anti-pattern was found. Companion canonical memory, final PLAN integration and final exact HEAD require the subsequent delta-bounded review; this record does not preapprove them.
