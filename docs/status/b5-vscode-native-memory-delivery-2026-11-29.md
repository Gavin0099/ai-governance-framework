# B5 native memory delivery in VS Code Copilot

**PASS for the Windows fixture on 2026-11-29.** In VS Code 1.148.0 with built-in
GitHub Copilot Chat 0.76.0, the Copilot harness consumed the opt-in SessionStart
working-state context and returned the fixture's canonical source SHA-256. The
two controls returned `NO_CONTEXT`. All three fresh sessions completed a single
assistant turn with zero tool requests and zero tool execution events.

## Setup and execution

The framework and the three standalone Git fixture workspaces were pinned to
`2c46f947abba0aff85d01ff9780c4ae9e58f16f9`. Each case used the framework's
shared Copilot `sessionStart` registration and a byte-identical copy of
`runtime_hooks/adapters/copilot/lifecycle.py`. A fixture-only observer launched
by PowerShell passed the native stdin and the adapter's stdout and exit status through
unchanged. It invoked the installed adapter with
`python -B .github/hooks/ai-governance-lifecycle.py --event-type session_start --surface auto`.
The observer set `AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY=0` for OFF and `1` for
the two enabled cases. [Shared hook template](../../governance/copilot-hooks-session-end-template.json), [PR #387](https://github.com/Gavin0099/ai-governance-framework/pull/387)

The OFF and positive sources were made in their respective fixture roots by
calling `runtime_hooks.adapters.codex.session_start.run` with a synthetic
`SessionStart` event, `source="startup"`, a fixture UUID, and the fixture root
as `cwd` and `project_root`. The official `build_canonical_closeout` and
`write_canonical_closeout` functions produced a `valid` canonical source for
that UUID, with `LICENSE` as an existing artifact and no tool activity.
The missing-source workspace had no canonical, checkpoint, or active-task
source. [SessionStart producer](../../runtime_hooks/adapters/codex/session_start.py), [Canonical producer and writer](../../runtime_hooks/core/_canonical_closeout.py)

The local fixture helper's `python -B fixture.py replay` check used synthetic
events and verified only adapter behavior. Native acceptance used `code
--new-window <case-directory>` and `code chat --mode ask <prompt>` from that
directory in the normal signed-in VS Code window, with the Copilot session
target and manual permissions. The same prompt requested the supplied
`source_sha256` or `NO_CONTEXT` when absent, without attachments or tools. An
exploratory OFF turn exposed a PowerShell parsing error in the observer command.
After the command used the PowerShell call operator, three fresh sessions
provided the results below. [VS Code Copilot hooks](https://code.visualstudio.com/docs/agent-customization/hooks), [Copilot SessionStart reference](https://docs.github.com/en/copilot/reference/hooks-reference#sessionstart--sessionstart)

## Native results

| Case | Adapter result | Working-state block in native hook output | Chat reply |
| --- | --- | --- | --- |
| OFF, source present | Delivery branch disabled | Absent | `NO_CONTEXT` |
| Enabled, source missing | `missing_source` | Absent | `NO_CONTEXT` |
| Enabled, valid canonical source | `verified` | Present, source `canonical_closeout` | `d918de358d6b6e05325013fb31cd0e79a53398342a48ddbc2d453d3ee29f91d6` |

For each case, `governance_tools.copilot_session_state.validate_transcript`
confirmed the native `vscode-agent-host` session belonged to the fixture root.
The v1.1 envelope matched that root and the pinned Git HEAD. The native
`hook.start` and successful `hook.end` shared an invocation ID. The positive
hook output and assistant reply contained the SHA-256 independently calculated
from the canonical file. The evidence digests below refer to the three accepted
sessions. The original transcripts and identifiers stay local.

| Case | Native transcript SHA-256 | Adapter stdout SHA-256 |
| --- | --- | --- |
| OFF | `8546be020df247d4f20d6784ce18575b496e2a8be280cfc1f6d2a54f85adb0f1` | `b1d0749bdf3db477bc5f4009b28065f97a2a23102d0cd82831208c2002efb496` |
| Missing | `392bf227a8ec9d2be142c9cf3fc5938e35aea1681a2405815ad8675d40bc233e` | `7073333b5db3e1f714ac6eb715036fff9c0527dc5ed3ff73e501ae4342e7e519` |
| Positive | `911396a1091febce6b5249d2d6a97c3440981b3f04975bef80a463a7da7599de` | `e764bb575a5c7b391da93b0bd1cbeaed16067f710f05bd83d52ebd01cc291f8b` |

The scope is fresh-session native delivery on this VS Code build, with one
observation per case. The source provenance is a controlled canonical fixture.
Codex native R2 provenance, C1 reset or resume, consumer adoption, and cost or
governance benefit are outside this evidence.
