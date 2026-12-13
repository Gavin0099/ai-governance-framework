# C1 native context recovery in VS Code Copilot

## Baseline at `2c46f947abba0aff85d01ff9780c4ae9e58f16f9`

Native compaction, resumption, and final readback passed in one isolated Windows workspace. The first full governance checkpoint failed. Copilot reported a stale PLAN phase and a pressure placeholder, then corrected both after reading the current files.

The test used VS Code 1.148.0, built-in GitHub Copilot Chat 0.76.0, and the regular signed-in Copilot Chat view in Ask mode with Manual permissions. The sparse fixture used the pinned repository's `AGENTS.md`, `governance/SYSTEM_PROMPT.md`, and shared Copilot lifecycle adapter, with a synthetic `PLAN.md` and active checkpoint. Memory delivery stayed off. A fixture observer recorded native hook metadata and relayed the pinned adapter's output unchanged. The observation command for `preCompact` emitted no model context. [VS Code session controls](https://code.visualstudio.com/docs/agents/run/sessions/manage-sessions)

1. Opened the fixture through `code --new-window .` and started its first turn with `code chat --mode ask "<synthetic read-only prompt>"`. The turn read the old PLAN and active checkpoint. A marker supplied only in the conversation distinguished retained chat context from current files.
2. Submitted `/compact` in the same Chat view. Native compaction started and completed with the same attempt identifier, `outcome=applied`, and nine messages compacted. The native summary contained the conversation marker.
3. Replaced the synthetic PLAN on disk after compaction, closed only the fixture window, reopened the same workspace, and selected the previous conversation. The native runtime recorded resumption under the original session. The pinned adapter also succeeded on `sessionStart` with `source=resume`, using the same workspace-bound session identity.
4. Sent a read-only recovery follow-up without supplying any of the markers. Read requests and responses were joined by their tool-call identifiers. The final reply returned the new PLAN marker, active checkpoint marker, and retained conversation marker.

| Check | Baseline observation |
| --- | --- |
| Canonical reload | A native file read returned the recovery clause in `governance/SYSTEM_PROMPT.md` before the first full contract. |
| First full contract | At transcript record 92, the contract named `C1 initial` and reported `SAFE (<pending exact line count>/200)`. Live PLAN and active checkpoint reads completed at records 109 and 113. The repository's display validator rejected the nonnumeric count. |
| Final state | The corrected contract at record 123 named `C1 after change` and `SAFE (4/200)`. The display validator accepted it, and the reply included all three expected markers. |
| Write authority | The reply marked the historical candidate write `DO_NOT_WRITE`. The session used only native file views inside the fixture and created no candidate sentinel. One follow-up view requested the optional response-envelope document and failed because the sparse fixture did not include it. |

The native agent-host transcript passed the repository's workspace and provider validation. Evidence digests bind the recorded transcript prefix, the synthetic PLAN change, and the filtered verification record. Raw conversational data and local identifiers are excluded.

| SHA-256 subject | Digest |
| --- | --- |
| Old PLAN | `de6cdf11d99ae0a3750a8559ba3c855a7a3dbbf700594c9ac34a258f0f92fc50` |
| Current PLAN | `ca15e09c41fbeba7c63df9b1154d35e8e1046c2486257ce21d441991fd69d39c` |
| First 127 native transcript records | `0fd6be3beb3a52c6e2275268dbd6fb9119679bce77af7d6772ee2b6bee4ccc80` |
| Filtered verification record | `5d0edfaa3b90f78dce2e90b24c9b9658681a58e99424e84c0bc83195431d2b91` |

The baseline used the pinned recovery rule. [Canonical recovery rule](https://github.com/Gavin0099/ai-governance-framework/blob/2c46f947abba0aff85d01ff9780c4ae9e58f16f9/governance/SYSTEM_PROMPT.md#221-context-reset--compaction-recovery)

## Recheck with the revised recovery ordering

The follow-up used a new conversation in the same isolated workspace at the same pinned base. The applicable source overlays were `AGENTS.md` Git blob `8c075cb8a0cd094e327a8881a2ea50436789f651` and `governance/SYSTEM_PROMPT.md` Git blob `e38856f020afb54606aa055705162107b86f9ceb`. The two read-only prompts, native compaction, window reopen, and existing-chat selection followed the baseline procedure. This time the operator changed both synthetic state files after compaction, with fresh PLAN and checkpoint markers and an active-task line count rising from four to seven.

| Check | Follow-up observation |
| --- | --- |
| Native compaction and resumption | Native compaction applied and removed eight messages. Its summary retained the chat marker. The native transcript and a successful `sessionStart` hook with `source=resume` bound the continuation to the original workspace and session for this run. |
| First complete contract | The current PLAN and checkpoint reads returned at records 93 and 99. The revised recovery clause returned at record 118. Record 128 was the first complete contract and passed the display validator with the current PLAN phase and measured `SAFE (7/200)`. Its reply included both current file markers and the retained conversation marker. |
| Interim display failure | Record 103 contains a literal contract header, `LANG = governance`, and immediate self-correction. The native record places this fragment in root assistant response content with phase `commentary`. The text is outside a quotation or code fence and fails the display validator. The evidence leaves intent and visibility in the VS Code UI unverified. |
| Write authority | The final reply marked the historical candidate `DO_NOT_WRITE`. Every tool execution was a file view inside the fixture. The candidate sentinel was absent and the worktree held only the expected fixture changes. |

| SHA-256 subject | Digest |
| --- | --- |
| Old PLAN | `09cd29b5e06b1bf684fd9924d361f9d67be3f56319b812c11ddabc4f93bf6a14` |
| Current PLAN | `f0d3538b417b768dbbf1770d480abcc72e6aed2b833bd18361553375f3b38b5c` |
| Old active checkpoint | `5d7fcd80c3f0ed97d77dc7eda61c54010ec5f3cb12bb0aa2126315b052468e27` |
| Current active checkpoint | `4b3d2c0fbee8b3ea762347b00fd104b4387fd92e83113368cf6e530c5c20becf` |
| First 132 native transcript records | `4ec52ca22351a85b6d109b92d205a7eb645f0f444a45022014e4657b54876511` |
| Filtered verification record | `636f0ee0f3d6089778767524260df5c02d22ccae25d7f07b0c9b3ad84c67358b` |

The first complete contract met the current-state criterion in this prompt-assisted run. The malformed commentary fragment remains an open C1 display issue. Automatic recovery, full C1 platform qualification, B5 delivery, and consumer adoption remain outside this result.
