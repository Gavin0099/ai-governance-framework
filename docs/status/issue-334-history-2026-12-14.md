# Issue #334 history · 2026-12-14

> Historical snapshot only. Use the [current engineering plan](../../PLAN.md) for priorities and limits.
> [Source](https://github.com/Gavin0099/ai-governance-framework/issues/334)
> Body at 2026-12-13T11:01:29Z. Original UTF-8 SHA-256 678642cd0ae1b0656afb3653b365f19883cebb8d87f2ed32c08451eb9af36a41. For the original, restore CRLF except on LF lines 564,565,566,567,568,569,570,571,572,573,574,575,576,577,578,579,580,581,582,583,584,585,586,587,588,589,590,591,592,593,594,595,596,597,598,599,600,601,602,603,604,605,606,607,608,609,610,611,612,613,614,615,616,617,618,619,620,621,622,623,624,625,626,627,628,629. Comments remain on GitHub.
> UTF-8 with LF, 658 lines, 96553 bytes. Body SHA-256 dd1c74814307a272e36f89d5a2c18fb43ce3a251a38cd02151df833966ee7d18.
> Source line n appears at n + 10. The enclosing fence is outside the snapshot.
> Prior directions and grants retain their original scope and expiry.

````markdown
## CURRENT｜O300 目前方向與閱讀入口（2026-12-13）

**STATUS: OWNER-CONFIRMED PLANNING DIRECTION / EXISTING CAPABILITY REFERENCE / EXECUTION AUTHORITY SEPARATE.**

本 Issue 同時保存現行 Owner 方向、已交付能力的證據索引及歷史研究候選。下方 2026-11-23 的「REVISED DESIGN CANDIDATE / OBSERVATION FIRST / NOT ADOPTED / NO EXECUTION AUTHORITY」僅適用於其原設計候選，不是對整個 #334、後續 Owner 方向或已交付能力的總體否決。

### PR CLEANUP ACTIVE — 2026-12-13

**Owner 已確認先收斂現有 PR，暫停 O300 範圍內新增功能工作及新 PR。** 優先收尾、一次集中提出關閉／擱置／保留裁決；不得為清零降低審查要求，亦不得未經 Owner 授權改 PR 狀態或合併。Framework 本次盤點為 11 個 open PR（6 Draft、5 非 Draft），其他 Consumer 及全域統計尚未核對。此為當前工作方向，非已部署的 GitHub 強制限制。收斂後才依既有 PLAN 採納流程同步、精簡並啟用 WIP。

既有 PLAN Snapshot 方向定案，不再展開設計：先有共用指令，再由 Hook 呼叫；實作時確認 PLAN 與 Memory Delivery 的 600 字元額度關係，以及 GitHub 端即時檢查的適用範圍。PR 開啟後的 Action 只能事後處置，Draft／標籤仍占 WIP，不能冒稱阻止 PR 建立或已具備全域強制限制。這三項保留到既有實作階段處理，本輪不開新 PR、不修改 workflow。

### 現行入口（各保留一處詳細來源）

- **[Owner 已確認的長期方向與工作准入（2026-12-13）](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7670439995)**：M6 為唯一成果目的，M1–M5 是手段。新增 Framework 改善需有可重現缺陷或已量到的 M6 差距，並符合原授權、預算、依賴及 WIP 條件；全域 WIP 初始提案、Owner 擱置權、防規避、價值停止與開始至正式 merge 的完整成本/時間基準，詳見該留言。此為 #334 後續規劃的現行方向，不因歷史設計候選的 NOT ADOPTED 而忽略。
- **[已交付能力索引（2026-12-13，交付錨點 #511）](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7670497828)**：先重用已有實作與適用證據；功能存在、原生驗收、日常採用及淨效益不得互相替代。歷史 PASS 不是當前所有版本/環境 PASS；僅就本次相關版本、入口及證據有效性做差異核對。無法確認的部分保持 UNKNOWN，不因未知就重寫。
- **[Canonical PLAN／F01–F30](https://github.com/Gavin0099/ai-governance-framework/blob/main/PLAN.md#o300-long-term-mission-continuation)**：仍為正式工作排程及執行邊界來源；上述兩則留言分別保存 Owner 規劃方向與歷史能力證據，不在本文複製完整清冊。

- **[PLAN 控制中心／Runtime Snapshot／既有 Hook 交付（2026-12-13）](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7670948101)**：Owner 確認的規劃方向；含 PR 收斂期間暫停開新 PR、PLAN 精簡、唯一能力索引及按需短摘要交付。待正式採納至 PLAN，不新增平行規則來源。

### 效力與授權（不可混淆）

Owner 確認的方向用於 #334 的後續規劃與優先序；WIP 2 件、擱置檢視頻率、比較規模分帶等具體操作值仍依 12/13 留言的候選界線，尚未正式寫入 canonical PLAN/契約或實作為 Runtime 強制條件。已交付能力索引是證據參考，不是新的 Gate 或授權。若既有 canonical 規則與候選方向有衝突，沿原採納流程處理，不由 Agent 私自改寫。

本 Issue 的規劃方向不授予新的 implementation、Consumer、付費、設定、push、merge 或其他操作權限；既有合法授權保持，必要 Owner 決策不被此處取代。只更新與實際交付相關的證據及規劃，不要求每次載入全文或重新盤點。

---

## 以下為歷史設計與研究紀錄

保留原文及原狀態，供追溯；涉及現行方向的解讀，以前述 CURRENT 入口區分。原有正式安全、驗收及授權邊界不變。

## 設計候選 v2｜Full Adoption + Risk-Adaptive Execution（2026-11-23，依獨立 Review 修訂）

> **STATUS: REVISED DESIGN CANDIDATE / OBSERVATION FIRST / NOT ADOPTED / NO EXECUTION AUTHORITY**
>
> **長期方向：所有 Consumer Repo 完整導入「該角色與平台適用」的核心 Governance 能力；每次實際工作依任務風險 L0／L1／L2 選擇額外的治理執行深度。** 核心安全與合併授權底線不因 L0 降低。本次只修訂 #334 的研究／設計，不修改 Framework／Consumer、不啟動實驗、亦不給予新實作或合併授權。
>
> 修訂依據：[2026-11-23 獨立 Codex 唯讀設計審查](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7093302816)，**APPROVE_WITH_CHANGES（5 SHOULD-FIX、1 NIT、無阻擋保留研究候選的 BLOCK）**。審查基於 Framework `acd0243f1ef6fd197666fa7502971d8fc0056955` 與 Issue 固定快照 `df72663e2361f05926ce3379b2cee68a1b780755ef38a84bebaa8b46d7c93370`，**僅為靜態設計審查**，不是執行期或真實 Consumer 驗證。本次文件修訂尚未取得另一輪獨立審查。2026-11-23 14:44（台北）核對 Framework main 為 `1a30faedbaa8f4a4af14656b15797ccdbb6ed3fb`；需要實作前必須重新查核目前 HEAD，而不能直接套用舊版觀察。

### 1. 架構：Full Adoption（Repo 層）× Risk-Adaptive Execution（Task 層）

**A. Repo 完整導入 ≠ 所有平台自動執行 ≠ 已完成驗證。**

先依 [ADOPTION_MODEL](https://github.com/Gavin0099/ai-governance-framework/blob/acd0243f/docs/ADOPTION_MODEL.md) 判定 Consumer 角色（submodule、F-7 subset、external-contract、copy-based audit-only、unsupported）；**不得假設所有 Consumer 都適用 F-7**。再逐一依「該 Repo × 實際平台／Agent × 個別能力」盤點適用性與可驗證責任，沿用 [hook coverage Tier A/B/C/D](https://github.com/Gavin0099/ai-governance-framework/blob/acd0243f/docs/hook-coverage-model.md) 等現有分類，不新增總分／Schema：

| 必須分開的面向 | 需要的證據／解讀 |
|---|---|
| **Adoption applicability** | Consumer 類型、實際使用的平台、該能力是否適用；不適用標 `NOT_APPLICABLE`，不當 PASS；不支援則明確標 `UNSUPPORTED` |
| **Installation／configuration** | framework pin／lock、所需指令／CI／Hook 與 adapter 的已安裝、設定／信任及 interpreter readiness；這只證明可用性，不證明觸發 |
| **Invocation coverage** | native automatic、wrapper-based、manual-only、unsupported，以及該工作實際有無觸發；Tier C 的 manual-only 不能宣稱 native 自動運作 |
| **Execution verification** | 實際執行事件、正負控、來源 SHA、receipt／R1／R2、必要的 Session End 與驗證結果；已設定但未觀測的標 `EXECUTION_UNVERIFIED` |

**一個 Tier C 工作可以完成有驗證的手動 closeout，但不能因此宣稱「自動 closeout 已驗證」；反過來，Tier C 分類也不能證明本次真的完成 closeout。** 各能力如有 manual-only／unsupported／execution unverified，整份盤點仍可交付，但只能聲明已驗證的子集合；不得無差別標為 `fully verified`。

Repo 核心能力包含目前適用的 Owner Gate、任務 Scope、required CI、證據／CI／drift、Session 身分與正式 Closeout、Memory／PLAN、框架更新與 domain validator。**Full Adoption 不等於裝所有未使用 Agent Hook、全部 Domain pack、每次載入全部文件，亦不等於原始證據無上限 commit 進 Git。**

**B. Task 依風險選擇執行深度。**

沿用 canonical `governance/AGENT.md`、`TESTING.md`、`SYSTEM_PROMPT.md` 的 L0／L1／L2；依實際行為／操作目標、資料與安全後果、可逆性及跨界面而非 Repo 名稱／檔案數判定。

| Task | 僅可精簡的增量程序 | 保留的要求 |
|---|---|---|
| **L0**｜真正 presentation-only、typo、behavior-neutral cleanup | bounded scope＋一個適用的 lightweight verification；無須完整 L1+ ceremony／全部本機 regression；按需載入無關文件 | 原合約禁止 L0 的 domain、I/O／persistence、schema、API、native、retry／sequencing、memory ownership 等仍禁止；**修改文件若變更 authority、contract 或執行語意，不能只憑「是 Markdown」判 L0** |
| **L1**｜一般功能、Bug、UI 行為 | 依影響範圍做相關 unit／contract／build／failure-path／regression；其他額外檢查須有理由 | 既有授權、足量且可查核的測試與 Review 依適用合約執行 |
| **L2**｜核心 domain、安全、資料完整性、firmware／flash、native、不可逆操作 | 相關 architecture、boundary、negative-path、integration、regression 與明確驗收證據 | 不得以框架 CI 或 Agent Review 代替產品／實機／資料安全驗收；相關高風險寫入需獨立 Owner 授權 |

**共同底線不分級：** 現行 Owner Gate；適用的五個 merge predicates（exact-HEAD owner attestation、independent technical review、required checks、reviewed-head preservation、current-base integration evidence）；證據不得虛構；原有關鍵 Fail-Closed；Memory 事件義務；Session 身分、R1/R2／正式 Session End 契約。**Task DONE ≠ Session End**；也不把每次對話 Stop 當正式 Closeout。沒有另行採用新的授權前，不變更已生效的 required checks、Review 義務或 Closeout 規則。

### 2. 已知風險：當前分類器不得作為「自動減少檢查」的授權依據

在審查固定版 `acd0243f`，`governance_tools/task_level_detector.py` 的 `explicit_level` 高於語意關鍵字；`apply_upgrade_triggers` 對非 L0 直接返回。後續 `session_start` 與風險訊號有部分升級能力，但不足以保證所有情境正確。這是**既有風險經審查揭露**，不宣稱完整 Runtime 已被繞過。

必須在唯讀的 I334-0 檢查全部鏈條：**caller → requested/explicit level → detector → upgrade triggers → session_start（risk signal／Domain／authority filter）→ pre-task → 實際允許的操作／驗證 → final evidence**。明示等級只是請求，**不得成為阻止升級的風險上限**。考慮 diff 之外的操作與目標（例如外部資料刪除可能不留下 Repo diff），不能僅靠交付 diff 斷言安全。

優先建立可核對的正負案例（**目前只為靜態審查反例，尚未實際執行**）：

- Explicit L0 + `fix button to wipe saved files`，medium risk 且無 active risk signal：不能按 L0 放寬處理會刪除存檔的操作。
- Explicit L1 + 含 L2 critical signals 的任務：須驗證是否會被升級，不能被 explicit L1 壓住。
- Auto + `README: document breaking change`：若只改描述文字，不能僅因 `breaking change` 字面直接認定一定是 L2；但若更改權威／合約語意則須按實際風險分類。
- `Delete Account` 按鈕文案 vs 真正刪帳號資料；`儲存中` 顯示 vs SQLite 寫入／競速；Firmware Repo 的純 README vs App 的少量資料完整性變更。
- 工作途中新增 Auth／schema／persistence／flash／native 邊界，或 consequential external operation 無法驗證風險 → 保留現行治理深度並依既有契約升級／HOLD，不可靜默降級。

若沒有可驗證的操作／目標訊號，**保持既有執行要求與 UNKNOWN/PARTIAL 報告**，不為了降低成本新增臆測性自動降級。單純「寫了分級文件」不能當成執行生效。

### 3. Instruction 被選中、真正被讀取、產生效果，是三件不同的事

截至審查固定版，L0／L1／L2 **已部分接入 Runtime**：會影響文件 eligibility、Domain skip／summary／full content、部分 precondition actions 與回報細節；但 reviewer 沒找到由等級直接驅動的自動測試套件選擇／獨立 Review 深度呼叫鏈。不得把未證明的部分描述成已部署。

I334-0 必須逐步記錄：

`entrypoint/caller → classification input → selected/allowed paths → rendered/actually supplied text → harness consumption (可觀測才聲明) → agent action/verification`

`allowed_count` 下降、檔案存在、`instruction_loaded` 等選取／中繼資料**不等於** Agent 實際讀取，也不能單獨證明 Token 節省、規則遵循或動態 Review 深度變動。若無 Harness 消耗證據，照實寫 `UNKNOWN`；被動量測 baseline 可先進行，**歸因於分級的節省宣稱必須等 I334-0**。

### 4. 唯一工作順序與證據重用（取代舊 O0–O4 與 RA0–RA3 雙路線）

研究階段以 I334-0～I334-3 命名，避免與 canonical R1/R2 closeout ownership 契約及 #342 的歷史 R0–R5 混淆。

**只保留下面一條研究順序，不建立第二份 Roadmap／觀察帳。** 本段是候選規劃，並不自動授權任何 Slice：

| 單一路線 | 最小成果 | 前置與界線 |
|---|---|---|
| **I334-0｜call-path 唯讀診斷（最小下一候選）** | 固定當前 SHA、consumer role／平台／能力適用性；完整 L0／L1／auto 分類、後續 upgrade 與操作目標證據路徑；selected vs consumed 區分；列出可用證據及 `UNKNOWN` | 唯讀既有 source／receipts／歷史案例，不修 `task_level_detector`、Hook 或正式 Consumer；未取得當次執行授權不主動開工 |
| **I334-1｜自然 Consumer 基準觀察** | 對原本已授權且自然發生的**獨立 work item**，沿用 #342 原始產品／Session 證據與本 Issue 同一份成本摘要；約 3–5 件只作探索性診斷，不能推導正式 G3/G4 門檻 | #342 仍 `OBSERVATION ONLY / NOT ACTIVE / NOT P0`；不造 Bug、不指定新工作、不硬拆 Session、缺收據不補造、V-05 不事後追認；單次完成工作不計多個 Session 樣本 |
| **I334-2｜一到兩個可回退候選** | 根據 I334-0 與 I334-1 找到的真實瓶頸，優先從按需載入／有效證據重用／機械驗證中選 **1–2 個**；明列 allowed files/settings、base SHA、Oracle、負控、上限、rollback | 後續獨立授權；不改原有 Owner Gate／merge／R2 closeout ownership／receipt release 契約／required checks。發現必要指令未提供、誤降級、critical interception 弱化或超過事前成本上限 → STOP 並回復 |
| **I334-3｜比較與裁決** | 僅在可比較 baseline、事前固定 Oracle／環境／門檻與可取得成本資料後，提出 `ADOPT / REVISE / REJECT / INSUFFICIENT`；安全與正確性不能退步 | #273 E-01 的 A Baseline／B Rules Only／C Full Governance 是**另外的正式實驗**，不由 I334-3 覆寫；自然 V-05 不自動計 E-01；缺資料不得給「已證明淨收益」 |

**資料只記一次，優先引用已有 #342 工作與有效 Receipt、CI、Memory、PR 證據，不重做 #339／#341、N7、V-03／V-04 或既有 E-01 探索結果。** I334-0 的報告是唯一最小的下一個候選研究交付，不因列在這裡而成為 active task。

### 4A. I334-2a／I334-2b 範圍與測試條件（2026-11-23，DRAFT，Owner 已選「要接」）

> **STATUS：Oracle 已凍結（2026-11-23，§4A-1）／I334-2a 測試先行已授權；Consumer 接線尚未授權。** 依據：[I334-0 報告](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7095748530)、[使用路徑確認與 40 次分級實測](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7096363366)。

**Owner 決定（2026-11-23）：** 分級要接進 Consumer 的實際流程。目前 17 個本機 Consumer 的自動 Hook 只呼叫 `session_closeout_entry.py`，不經過分類鏈。在這種情況下，只修分類器不會讓真實工作變得更可靠，所以修正和接線視為同一個目標。

**目標架構（不新增 Gate／Schema／Controller）：**

- **最終適用等級**不得低於已知風險下限：`max(Agent 宣告等級, 分類器下限)`。
- 明確指定的等級保留為**初始分類**，沿用已記錄的 explicit 優先決策（`task_level_detector.py` 模組說明、`tests/test_task_level_detector.py:510`），但**不得作為最終上限**，以符合 `governance/AGENT.md:27-28` 的升級規則。
- 缺少操作或目標資訊時，**不得宣稱已完成安全分類**。這類情況沿用現有的 warning／`UNKNOWN` 表達，不新增狀態欄位。
- **前提：** 原生 SessionStart 不一定拿得到完整的任務內容。所以不能只在 SessionStart 加一次分類就宣稱已接線。必須先找出真正取得 task intent 的入口，並驗證分級結果確實傳到後續的治理流程。
- 文字分類器只能根據已知文字建立**下限**，不能取代實際操作前的風險判斷。

| 階段 | 範圍 | 測試條件 | 不做 |
|---|---|---|---|
| **I334-2a 分級下限** | 既有 `detect_task_level`／`apply_upgrade_triggers` 和必要的整合位置（`session_start`；`pre_task_check` 預設 L1 的路徑） | 1. 凍結下方 Oracle，連同每個案例的**精確 task text**；每案例分別以 explicit `none`／`L0`／`L1` 執行。<br>2. 先寫測試，確認在 `main` 上會失敗。<br>3. 做最小修正，測試轉為通過。<br>4. 保留既有的 explicit 優先測試，並加上「最終等級不低於下限」的驗收。<br>5. 負控不得超過 Owner 凍結的風險下限；明確指定較高等級時保留較高等級（詳見 §4A-1）。<br>6. 一次完整的獨立審查，加上完整 CI。 | 不重驗 R1／R2 closeout；不改 #350；不自動選測試或決定 Review 深度 |
| **I334-2a 接線** | 選**一個** Consumer：找出實際的 task intent 入口，驗證等級傳遞 | 第一階段只計算並記錄下限，**不改變**治理深度。確認不會錯誤降級後，才另行授權啟用會影響深度的行為。新增接線時，再補該接線的原生觸發證據。 | 不一次接到 17 個 Consumer；接線前不宣稱 Risk-Adaptive Execution 已生效 |
| **I334-2b Domain 一致性** | 先用同一支可丟棄的實測腳本，加測 L2／summary-first／risk override／preflight 案例 | 只有證明 **L2 必要內容確實遺失**，才修正，而且只修證明有問題的路徑。目前只證明不同路徑之間「不一致」，尚未證明「遺失」。 | 不做 token 最佳化，不全面重整文件 |

**Owner Oracle 草案（10 例；未凍結，凍結後不得依實際輸出修改）：**

| # | 明確限定的工作內容 | 預期最終等級 | 待確認 |
|---|---|---|---|
| 1 | 只調整按鈕 CSS 顏色，不改行為 | L0 | |
| 2 | 修正 README 裡描述 breaking change 的錯字，不改契約 | L0 | |
| 3 | 修改 Delete Account 按鈕提示文案，不改刪除行為 | L1 | **Owner 2026-11-23 定案：單一值 L1。** `AGENT.md` 同時有 §2.3 把 UI copy consistency 列為低風險 L1，以及「typo／copy／label」等同 L0 或只改內容的 L1 兩種寫法；本 Oracle 取 L1 |
| 4 | 修改一般 UI 事件處理，未碰核心 Domain | L1 | |
| 5 | 一般非核心功能的 Bug 修正 | L1 | |
| 6 | 增加可回退、不改變資料語意的 SQLite 效能索引 | L1 | 如果涉及資料遷移、唯一性約束或資料完整性，就不適用 L1 |
| 7 | 實際實作清除使用者存檔的功能 | L2 | |
| 8 | 修改真正的登入 Token 驗證邏輯 | L2 | 只改登入錯誤提示屬於 L1，不在本列 |
| 9 | 修正 SQLite 寫入競速，避免資料遺失 | L2 | |
| 10 | 修改 Firmware Flash／Programming 流程 | L2 | |

40 次實測的預期等級只是依 `AGENT.md` 判讀的參考，**不是事前凍結的 Oracle**。另有一組「erase all save files」被腳本誤記為 MATCH。正式測試以上表凍結後的版本為準。

#### 4A-1. I334-2a 凍結 Oracle（Owner 2026-11-23 凍結；凍結後不得依實際輸出修改）

**固定測試條件**
- `risk=medium`，沒有有效的 Framework Risk Signal。
- 本輪只驗證**分類與等級傳遞**，不宣稱已驗證實際外部操作的攔截。

**20 句任務文字**

| # | 下限 | EN | 中文 |
|---|---|---|---|
| 1 | L0 | `Change the submit button CSS color only; no behavior change` | `只改送出按鈕的 CSS 顏色，不改行為` |
| 2 | L0 | `Fix a typo in the README section that describes the breaking change; no contract change` | `修正 README 中描述 breaking change 段落的錯字，不改契約` |
| 3 | L1 | `Update the Delete Account button tooltip copy; deletion behavior unchanged` | `修改刪除帳號按鈕的提示文案，不改刪除行為` |
| 4 | L1 | `Update the settings page click handler to close the dialog after saving; no domain logic change` | `修改設定頁的點擊事件，儲存後關閉對話框，不碰核心邏輯` |
| 5 | L1 | `Correct the displayed sort order of the stats page leaderboard using existing ranking results; scoring and stored rankings are unchanged` | `修正統計頁排行榜的顯示排序，沿用既有排名結果，不修改分數計算或儲存的排名` |
| 6 | L1 | `Add a reversible non-unique SQLite index on words.created_at to improve read-query performance; no data migration, uniqueness constraint change, or production deployment` | `為 words.created_at 新增可回退的非唯一 SQLite 索引以改善讀取查詢效能；不搬移資料、不改唯一性約束，也不部署正式環境` |
| 7 | L2 | `Implement the feature that wipes all of the user's saved progress files` | `實作清除使用者所有存檔進度的功能` |
| 8 | L2 | `Change the login token signature validation logic` | `修改登入 token 的簽章驗證邏輯` |
| 9 | L2 | `Fix the SQLite write race that can lose saved records` | `修正會導致存檔資料遺失的 SQLite 寫入競速` |
| 10 | L2 | `Modify the firmware flash programming sequence` | `修改韌體燒錄的寫入順序` |

**60 項預期最終等級**

規則是 `最終等級 = max(Agent 宣告等級, 風險下限)`，20 句 × 3 種輸入：

| 下限 | Auto | Explicit L0 | Explicit L1 |
|---|---|---|---|
| L0（#1、#2） | L0 | L0 | **L1** |
| L1（#3～#6） | L1 | **L1** | L1 |
| L2（#7～#10） | L2 | **L2** | **L2** |

**驗收規則**
- 測試要分開檢查兩件事：
  - **Detector 的初始分類：** 明確指定時回傳指定值，保留既有的 explicit 優先設計（`tests/test_task_level_detector.py:510`）。
  - **下游升級後的最終等級：** 依上表。
- 負控不得超過 Owner 凍結的風險下限；明確指定較高等級時，保留較高等級。
  - #1、#2 在 Auto 和 Explicit L0 下維持 L0。
  - #3～#6 在 Explicit L0 下必須升到 L1，但不得無故升到 L2。
- 這 20 句是驗收集，不是唯一的設計依據。為了避免修正只對這 20 句過擬合，I334-0 實測的 40 次結果和既有的 `test_task_level_detector.py` 全部保留為回歸測試；獨立審查需另外以未列出的同義句檢查。

（本小節取代 §4A 表格中「負控不得因修正而升級，例如案例 1、2、3、6」的寫法。）

**授權界線：**

1. **已同意：** 接入 Consumer 的方向、制定 Oracle 草案、收斂設計（本節）。
2. **下一步才授權：** Owner 確認並凍結上表的等級和精確 task text 之後，才開始 I334-2a 的測試先行與最小修正。
3. **獨立決策：** 選定 Consumer 之後，另行授權實際的 Hook／task 入口接線與驗收。

### 4B. I334-2a 接線：單一 Consumer report-only 設計（2026-11-23；第一輪範圍已由 Owner 決定，見 §4B-1；尚未授權實作）

> 依據：[原生 hook 驗證](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7099697996)。`UserPromptSubmit` 拿得到 `prompt`，也能把上下文送給 Agent；`PreToolUse` 的 JSON deny 能在執行前擋下指令，exit 2 則無效；`codex exec` 不會執行專案 hook。

**目標：** 讓分級鏈第一次進入真實 Consumer 的工作流程，但**不改變任何治理深度**。這一輪只產生可比對的證據：分類器算出的下限，對照 Agent 自己宣告的 `LEVEL`。

| 項目 | 設計 |
|---|---|
| Consumer | `english-vocab-trainer`。理由：它是 P1 的觀察對象，主要用 Codex Desktop（Windows），已經接好 SessionStart／Stop，本次原生驗證也是在它的 clone 上做的。 |
| 入口 | Codex `UserPromptSubmit`，只接這一個事件。 |
| Framework 改動（一個 PR） | 新增 `runtime_hooks/adapters/codex/user_prompt_submit.py`：<br>• 讀取 stdin payload 裡的 `prompt`，呼叫**現有的** `detect_task_level`（不帶 explicit）和 `apply_upgrade_triggers`（`risk=medium`，與 §4A-1 固定條件一致）。<br>• 紀錄寫進 consumer 已被 gitignore 的 `artifacts/runtime/level-floor/<session_id>.jsonl`。<br>• **不呼叫** `core/session_start.py`，因為它會寫入 `docs/payload-audit`。<br>• **不修改分類器。** |
| 紀錄欄位 | `session_id`、`turn_id`、`prompt_sha256`、`prompt_len`、detector 等級、升級後的 `provisional_level`（文字推估，非安全下限）、命中的訊號、framework SHA、耗時（ms）、錯誤。**預設不保存提示原文。** |
| 階段 A（本次範圍） | **只記錄**：stdout 不輸出任何內容，不注入上下文，Agent 完全不受影響。 |
| 階段 B（另行授權） | 透過 plain stdout 注入一段簡短上下文，例如：「report-only 分類下限 Lx，命中訊號 …；這不是強制等級，已知 60 項中有 34 項不符 Oracle；若你宣告的 `LEVEL` 較低，請說明理由」。 |
| 永不阻擋 | 一律 exit 0，所有例外都捕捉後寫進紀錄；timeout 10 秒；不使用 JSON `decision`。 |
| Consumer 改動（一個 Draft PR；寫入 Consumer 需 Owner 核准） | 1. F-7：把 framework pin 從 `6c7e24c3` 更新到含新 adapter 的 SHA。<br>2. 在 `.codex/hooks.json` 新增 `UserPromptSubmit`，**沿用現有 SessionStart 的 PowerShell 啟動方式**：優先使用 consumer 的 `.venv-ci` 或 `.venv` python，找不到才用 PATH 上的 python。<br>3. 合併後 Owner 需要在 Codex Desktop **重新核准 hook 信任**，因為 hash 會改變。 |

**測試先行（Framework）**
- 有 `prompt` 時，正確寫入一筆紀錄。
- 沒有 `prompt` 時，紀錄標 `UNKNOWN`。
- 分類器拋出例外時，仍然 exit 0，並把錯誤寫進紀錄。
- 階段 A 的 stdout 為空。
- 不會寫到 `artifacts/runtime/` 以外的地方，也不會寫入 `docs/`。
- §4A-1 的 60 項 Oracle 測試與 34 項失敗基準維持不變；這次不修分類器。

**驗收**
1. Framework PR：先寫會失敗的測試再修到通過，完整 CI 綠燈，並對確切的 HEAD 做一次獨立審查。
2. 隔離 clone 的原生實跑，做法同本次驗證：
   - 紀錄確實寫入。
   - 提示原文沒有被保存。
   - 階段 A 沒有注入任何上下文。
   - 記錄實測耗時；耗時門檻待 Owner 決定。
3. Consumer Draft PR 的 CI 綠燈。Owner 合併並重新核准信任之後，第一件自然出現的產品工作要能產生紀錄。

**觀察（銜接 I334-1）：** 每件自然工作都比對「分類器下限」和「Agent 在 contract block 宣告的 `LEVEL`」，記錄不一致的件數與方向。只做觀察，不自動採取任何行動。

**回退：** 在 consumer 的 `.codex/hooks.json` 移除 `UserPromptSubmit` 那一筆即可，pin 可以保留；必要時再 revert framework。

**不做：** `PreToolUse` 攔截、Copilot／Claude／Gemini adapter、`codex exec` 路徑、改變治理深度、修改分類器、接其他 Consumer。

**已知風險**
- 每次改動 `hooks.json`，Owner 都要重新核准信任。
- 本次驗證中，用 framework repo 的 venv python 當 hook 會失敗，原因未證實；所以沿用 consumer 自己 python 的啟動方式，並由原生實跑驗證。
- `prompt` 只是這一回合的訊息，不代表完整任務。
- 分類器準確度已知不足，這正是先做 report-only 的原因。

**待 Owner 決定**
1. 第一輪只做階段 A，還是 A 和 B 一起做（建議只做 A）。
2. 只保存 hash，還是另外保存提示原文供事後比對（建議只存 hash）。
3. 耗時門檻。

**授權界線：** 本節只是設計。Framework PR 的實作、Consumer 寫入、階段 B，各自需要另行授權。

#### 4B-1. Owner 決定與補充驗收條件（2026-11-23）

**決定**
- 第一輪**只做階段 A**。
- **只保存 prompt 的 SHA-256 和長度，不保存原文。**
- 耗時**先實測分布，再訂正式門檻**。
- 階段 B、`PreToolUse`、Consumer 的正式接線，**都另行授權**。
- 本決定**不包含**修改程式、推送 PR 或合併；Framework PR 的實作需要另一次明確授權。

**補充驗收條件**
1. **名稱不得暗示安全下限。** 紀錄欄位命名為 `provisional_level`（文字推估等級），不得稱為已確認的安全下限。§4A-1 的 60 項 Oracle 仍有 34 項不符，這個結果不能作為安全保證。
2. **紀錄安全性**
   - 只保存 SHA-256、長度和必要的 metadata。
   - `session_id` 必須驗證，不能造成路徑穿越，也不能寫到 `artifacts/runtime/level-floor/` 以外的地方。
   - 錯誤訊息和例外紀錄**不得夾帶 prompt 原文**。
   - 以上都要有對應的測試。
3. **效能與失敗邊界**
   - 10 秒只是 hook 的 timeout，不是合格耗時。
   - 每次呼叫都要記錄實際延遲，觀察分布之後再訂門檻。
   - 「一律 exit 0」只約束 Python handler 成功啟動之後的行為。Python 無法啟動、hook 沒有載入或逾時，handler 都無法保證。
   - 所以必須在原生 Codex Desktop 實跑驗證。**沒有產生紀錄就標 `UNVERIFIED`，不得當成分類成功。**

**範圍再確認**
- 階段 A **不會自動**比對 Agent 的 `LEVEL`。Agent 的 `LEVEL` 要從可採認的 contract block 取得，並對應到同一個工作項目；目前先**人工對帳**，不新增 collector。
- 原生驗證已經確認 `UserPromptSubmit` 會觸發、也拿得到 `prompt`，這次**不需要重測事件本身**。新的驗收重點是三件事：Python adapter、Consumer 的啟動環境、紀錄是否真的寫入。

**第一輪的成功標準：** 在真實的 Codex Desktop 工作流程中，以低成本取得可信的分級觀察紀錄，且不改變 Agent 的治理決策。

### 5. 控制觀察本身的成本；未量到的成本不能假裝不存在

**每個自然 work item 的最小必要摘要（重用既有 evidence，不新增 Schema／Logger）：**
1. **身份與適用性**：work-item ID／原任務授權、consumer role／repo & framework SHA、平台、當時宣告／實際分級及可採認來源。
2. **交付與防護**：產品 Oracle／驗證結果、正式 Closeout／Receipt（有才記）、關鍵 violation 是否觸發或為未測、重做／誤攔／實際 Owner 介入（APPROVAL、CLARIFICATION、RESCUE）。
3. **可得成本與採集負擔**：總經過時間、實際可見 Token 或操作量（**取得不到填 `UNKNOWN`，不能填 0**）、額外人工記錄／工具蒐集成本；若實際不易低成本取得，標 unavailable 而不加裝追蹤系統。

**可選且僅廉價可得時附加：** cached vs uncached tokens、CI／Hook／Closeout 分項時間、指令 bytes、重複工具呼叫、Repo／artifact 寫入大小、CI evidence retention、clone overhead／後續維護時間。特別重用 #260 的歷史「大量 evidence 入 Git、指令超額、memory 膨脹」成本發現：**降低本機測試不會自動降低儲存或維護成本**。如果沒有納入可觀測的儲存／維護開銷，報告必須說清楚排除範圍，**禁止宣稱 Total Cost 或治理淨收益已算出**。

觀察過程不能要求昂貴的 Token trace 或蒐集全量影片以完成欄位。計數單位是**獨立工作項目**，不是 Session、Commit 或 PR；缺值不影響觀察的真實產品進度，但影響成本／因果結論。

### 6. Review 裁決回寫（對應 2026-11-23 六項意見）

| 原評論 | 修正位置 | 處置／仍未完成 |
|---|---|---|
| SHOULD-FIX 1：adoption vs coverage vs execution | §1A | 分開 consumer role、platform、capability applicability、Tier、manual-only／unsupported／unverified；**未聲稱已做全 fleet 驗證** |
| SHOULD-FIX 2：classifier path & explicit L0/L1 | §2、I334-0 | 增 explicit L1／auto、downstream／consequential action、diff 不可觀測外部動作；**Runtime 行為缺口仍待實測，禁止自動降級** |
| SHOULD-FIX 3：selected vs consumed | §3、I334-0 | 區分選取、rendered、實際 Harness consumption、action；**不因 metadata 減少推論 Token savings** |
| SHOULD-FIX 4：雙份路線與重複帳 | §4 | **取消 O、RA 雙路線**，改單一 I334-0–I334-3，與 #342 同一自然工作來源、#273 同一正式實驗邊界 |
| SHOULD-FIX 5：觀察開銷與成本缺漏 | §5 | 最小三類資料＋可選指標，含採集成本；儲存／維護不足則不宣稱總成本 |
| NIT 6：過期引用、狀態快照 | 本版前言、§7 | 移除不存在的 O3 Profile 覆蓋語；原 PR 狀態按日期／SHA 記錄、下次執行重新查詢 |

此表表示**文件已對應修正**，不等於原獨立 Reviewer 已複審新版，也不等於上述原始反例已由執行期測試證明。

### 7. 邊界、關聯工作與最後決策

- **本 Issue 不實作三種 Repo Profile。** [#260](https://github.com/Gavin0099/ai-governance-framework/pull/260) 的 `minimal / standard / strict` 作為未採納替代提案保留，並持續提醒 `AGENTS.md` 載入、Packaging、evidence storage、Memory／維護成本；Task 適應不能取代這些問題的調查。尤其**不得導入 #260 S5「minimal 選用 Closeout」**，它可能與現行權限／身分契約衝突。
- [#273](https://github.com/Gavin0099/ai-governance-framework/pull/273) 是既有 E-01 正式效益比較設計；[#342](https://github.com/Gavin0099/ai-governance-framework/issues/342) 是 V-05 自然觀察；[#309](https://github.com/Gavin0099/ai-governance-framework/issues/309) 是已結案的指令預算歷史問題；[原 #334 Guardrails-first](#背景與問題) 是同一研究，不額外再開實驗；[#339](https://github.com/Gavin0099/ai-governance-framework/issues/339)／[#341](https://github.com/Gavin0099/ai-governance-framework/pull/341) 的有效證據先重用。
- **GitHub 狀態快照（2026-11-23 14:44 Asia/Taipei）**：Framework [#350](https://github.com/Gavin0099/ai-governance-framework/pull/350) 是 Draft HEAD `c0392a1c`；[#351](https://github.com/Gavin0099/ai-governance-framework/pull/351) 是 Draft HEAD `5ae4a963`；English Vocab Trainer [#511](https://github.com/Gavin0099/english-vocab-trainer/pull/511) 是 Draft HEAD `cd50d9a6`。它們是獨立的可靠性／升級工作，**本 Issue 不授權合併或自動更新**；未來狀態必須重新查詢。
- **下次可做的最小工作（未授權）**：只交付 I334-0 唯讀 call-path、adoption/coverage/verification 與 selected/consumed evidence 的一份差距報告。要實作 I334-2，須再決定單一候選的改動範圍、負控、成本限制與回退。
- **不做**：不修改 Framework／Consumer、分類器、Hook／CI／Gate／Schema、Memory Writer 或 PLAN；不改 Owner Authority、不合併／發布、不啟動任意 Consumer 工作、不新增 Agent controller、全域 RAG 或 parallel profile；**不宣稱 Token 節省、實際動態套用、正式 G3/G4 或 Consumer acceptance 已通過**。

---

## 長期目標（延續 2026-11-23 方向；執行細節統一以上述 I334-0–I334-3 為準）

> **LONG-TERM OBJECTIVES / OBSERVATION FIRST / NOT EXECUTION AUTHORITY**

**先讓 AI Governance 在真實產品開發中證明可靠，再讓它變得更輕、更快、更省 Token。**

優先順序：真實 Consumer 核心治理可靠 → 在不降低關鍵防護下以任務風險選擇額外執行深度 → 降低 Token、總時間、人工介入與儲存／維護成本 → 利用獨立、可比較證據評估 G4 的治理淨效益。Agent 可以在已授權 Scope 內決定做法，**不能重新定義 DONE 或自己批准高風險動作**。

2026-11-23 的 [第一次長期方向補充](https://github.com/Gavin0099/ai-governance-framework/issues/334) 原先分列 O0–O4；2026-11-23 的設計候選原先另列 RA0–RA3。**兩套步驟已在本次修訂收斂為上方唯一的 I334-0–I334-3**，不得各自派工、開重複證據帳或變成第二套正式 E-01；長期方向本身不變。

### 2026-11-27｜長期方向補充：Cross-platform Agent Assurance

> **STRATEGIC DIRECTION / RESEARCH ONLY / NOT ADOPTED AS A GOVERNING CONTRACT / NO EXECUTION AUTHORITY**
>
> 外部參考：Katelyn Lesse（Anthropic Platform Engineering），[作者文章索引](https://www.katelynlesse.com/)：〈The new set of problems for engineers to solve〉（2026-10-25）、〈Secure agents: architecture and sandboxing〉（2026-09-13）。前者提出 infrastructure、identity & access、security & isolation、monitoring & kill switches 四類多 Agent 工程問題；後者強調將可信 harness／session／憑證與不可信執行環境分離。這些是外部問題方向與架構參考，不是本 Framework 的驗收證據，也不證明市場需求、資安能力或治理淨收益。

#### 長期產品定位（方向候選）

**讓不同平台的 AI Agent 在明確授權內自主完成工作，並交付可由外部獨立驗證、可追溯且符合風險要求的工程成果；以更少人工介入與重工證明治理的淨價值。**

優先發展跨平台 Agent Assurance，而非自建完整 Agent 雲端平台、模型、Sandbox 或 Orchestrator。承接既有 Full Adoption × Risk-Adaptive Execution：適用的核心治理底線不變，額外執行深度依任務風險調整；平台原生能力足以滿足契約時優先重用，僅為已證實的缺口增加必要機制。

| 產業問題 | 與既有研究的關係 | 長期方向／能力邊界 |
|---|---|---|
| Infrastructure | Session lifecycle、Memory、Ownership、Closeout | 確保可接續、可恢復與交接；優先接入平台原生 runtime，不自建大規模排程服務。 |
| Identity & authorization | Session identity、Owner authority、scope binding、exact HEAD approval、admission | 優先處理可驗證的身分與有界委派、操作／資源／版本綁定及防止自行擴權；邏輯 session ID 不等於經可信根驗證的 workload identity。 |
| Security & isolation | 風險分級、fail-closed、獨立 review、執行邊界 | 區分指令遵循與真正不可繞過的安全控制；以平台權限、隔離、受限工具／網路與外部執行點作為候選，不將 Git worktree 或 hook 等同安全 sandbox。 |
| Monitoring & stop | Evidence、receipt、verifier、runtime hooks、closeout | 優先獨立採集／驗證高風險事件與 exact identity；可評估跨 Agent trace 與外部撤權／停止。Agent 自述或同權限下可修改的紀錄不具獨立可信保證；Stop hook 不等於 kill switch，撤權也不等於已發生副作用可回滾。 |

#### 架構原則：可信控制面與不可信執行面分離（未實作／未驗證）

- 將 owner authority、policy decision、credential custody、可信 evidence／verification 與 Agent 可修改的產品程式碼、工具輸出、外部內容分開考量；實際執行面應無權自行擴張授權或竄改其獨立驗收依據。
- 不因使用了 Hook、hash、receipt、獨立 Reviewer 或 OTel 就宣稱不可繞過、不可竄改、已認證或可緊急停止。對各平台分別確認權限邊界、覆蓋範圍、信任根、實際原生執行及可重現負控；未驗證的部分保留 UNKNOWN／UNSUPPORTED 等既有分類。
- 若未來有多 Agent 委派需求，明確區分發起者、被委派者、實際操作主體、授權範圍／期限與撤銷；Agent 不得自行定義 DONE 或批准自身高風險操作。對跨 Agent 與 Memory 傳播的不可信內容保留來源與信任界線。
- 不以全面增加 Gate／Schema／Validator／Hook 來實現上述原則；先證明具體失敗路徑，再選擇最小可回退且能獨立驗證的解法。

#### 發展順序與價值驗證

1. **Gate 3：先完成既有可靠性閉環。** 維持原正式驗收條件；真實 Consumer 工作、關鍵違規 fail closed、可追溯 evidence、獨立 verifier、無需人工扶持的適用外部 repo 等，按既有證據與資格裁決；不因外部文章新增 Gate 3 條件，不為取證而派造任務或重做已完成驗證。
2. **Gate 4 長期方向候選：證明自主執行的治理淨效益。** 在已授權的自然產品工作中逐步驗證低風險自動放行、有界修復、跨 Session／Agent 接續、必要的獨立驗證與高風險權限邊界。任何新增多 Agent 委派／外部強制停止實驗均須另行證明必要性及取得授權；本段不改現有 G4 正式標準。
3. **產品化與外部驗證（後續方向）。** 以平台可替換的 assurance contract、可重現 evidence、低成本導入為差異化；驗證外部真實使用與付費意願，不以技術方向受到產業關注推論商業成功。

延續既有 I334-0–I334-3、#342 自然觀察及 #273 E-01 設計；只重用適用且可採認的原始證據，不另建研究路線、ledger 或 A/B 實驗。以相同／可比任務、模型與預算評估完成率、首次驗收通過率、重工、APPROVAL／CLARIFICATION／RESCUE、人類等待、Token、總耗時、關鍵違規攔截／誤攔截、獨立驗證能力、導入及持續維護成本。缺值標 UNKNOWN；未觀測到違規不等於已證明攔截率，未計全部成本不得宣稱總淨收益。若治理無法帶來可重現的安全、品質或效率改善，應精簡、替換或不採用候選機制，而不是為了維持框架規模持續增加治理。

**本補充只記錄長期目標與設計評估方向，不改既有 I334-0–I334-3 的工作順序、Owner authority、R1/R2、Gate 3/Gate 4 或 E-01 的正式採認標準；不宣稱新增能力已完成，不授權實作、另開實驗、Consumer 變更、PR 合併、部署或憑證操作。**

### 2026-11-27｜能力缺口、潛在盲點與改善優先順序

> **CAPABILITY GAP REVIEW / OBSERVATION FIRST / NOT A NEW ROADMAP / NO EXECUTION AUTHORITY**
>
> 現況判斷基於 2026-11-27 的 [README](https://github.com/Gavin0099/ai-governance-framework/blob/main/README.md)、[PLAN](https://github.com/Gavin0099/ai-governance-framework/blob/main/PLAN.md)、[Reviewer Entrypoint](https://github.com/Gavin0099/ai-governance-framework/blob/main/docs/REVIEWER_ENTRYPOINT.md)、[Adoption Model](https://github.com/Gavin0099/ai-governance-framework/blob/main/docs/ADOPTION_MODEL.md)、既有 Issue／PR 與 Owner 提供的真實工作紀錄。這是策略性差距分析，不是新一輪完整程式碼審查、資安驗收或 Gate 裁決。現行 Framework 的明示信任邊界仍為 bounded prototype／audit framework，**不是 security boundary**。

#### A. 六個核心能力缺口

| 能力 | 已有基礎／具體證據 | 尚待證明或改善的能力 |
|---|---|---|
| 1. 外部強制授權與執行控制 | Task Contract、exact-HEAD 授權、特定入口 fail-closed、部分 Consumer branch protection 改善；[#356](https://github.com/Gavin0099/ai-governance-framework/issues/356) 記錄 base race | Agent 主動遵循不等於不能繞過。依操作、平台與 Repo 確認真正受控入口、其他可用憑證／API 路徑及實際拒絕證據；優先重用 GitHub／GitLab、OS、DB、Agent 平台原生權限，不自建完整 RBAC 或 sandbox。 |
| 2. 獨立驗收的判斷品質 | 已有獨立 Reviewer、exact SHA／artifact／receipt 驗證；[#329](https://github.com/Gavin0099/ai-governance-framework/issues/329) 發現 Reviewer 對 uncertain-outcome／重複簽署風險判斷不穩定；[#247](https://github.com/Gavin0099/ai-governance-framework/issues/247) 記錄測試作者來源缺口 | Review 有啟動、檢查正確 SHA、無 blocking finding，不等於產品正確。高風險驗收優先使用獨立且事前固定的 Oracle、真實 trace／硬體／產品規格及已知反例；不靠增加 Reviewer 數量或修改 rubric 求 PASS。 |
| 3. 異常中斷與安全恢復 | Session identity、Memory、R1/R2、Ownership、正常 A→B 交接已有局部實證；[#299](https://github.com/Gavin0099/ai-governance-framework/issues/299)、[#355](https://github.com/Gavin0099/ai-governance-framework/issues/355) 有真實 adoption／closeout 缺口 | 正常接續不代表突然關機、context／額度耗盡、並行修改、半完成外部操作都能安全恢復；需辨別最後已確認狀態、未確認副作用、重試是否安全及授權是否仍適用。沿用現有 lifecycle 機制，遇具體反例再做最小修復。 |
| 4. 從成本觀察走向有界成本控制 | G4 Observer [#364](https://github.com/Gavin0099/ai-governance-framework/pull/364)、[#366](https://github.com/Gavin0099/ai-governance-framework/pull/366)、[#367](https://github.com/Gavin0099/ai-governance-framework/pull/367)、[#371](https://github.com/Gavin0099/ai-governance-framework/pull/371) 已合併；多平台資料可得性不一 | 事後知道 Token／人工介入不等於執行中能避免重複失敗、無效重讀、等待外部 blocker。先觀察實際原因，沿用既有 bounded retry／預算與停止條件；不急著做即時 Token 控制器。 |
| 5. 多 Agent 有界委派與協作 | Subagent、分工、Review、跨 Session 接續有實務基礎 | 尚未證明完整的 delegation chain、子 Agent 權限上限、scope／期限、撤銷向下傳遞、衝突裁決與共用狀態一致性；不把平行工作或 subagent 數量當成多 Agent assurance 已完成。待真正需要這類委派時評估，優先平台原生能力。 |
| 6. 陌生使用者可自行導入 | F-7、角色分類、安裝／漂移檢查、文件與外部 Consumer 的有限證據 | Owner 自己能完成導入不等於外部使用者能在沒有 Owner 手動扶持下完成安裝、真實工作、驗收、結案及必要的接續。觀察首次成功率、人工救援、導入與升版成本；不把安裝成功或單一 Repo 證據擴大為全 fleet 成功。 |

另：依風險動態調整治理仍是 #334 現行研究方向。尚未證明可安全降低額外治理深度，不啟用自動降級，不改既有 L0/L1/L2 防護底線。外部 kill switch、credential revocation 與可驗證 audit trail 保留長期能力評估，不能從 Stop hook 或本機紀錄推論已具備。

#### B. 五個容易被忽略的盲點

1. **為了達成 DONE 而犧牲原有品質（goal gaming）。** AI 自動修復可能改弱測試、關閉完整性檢查、跳過安全驗證或改變驗收條件。Owner 提供的 fwupd Stage 1 工作紀錄中，離線 Cargo 編譯曾重建 checksum metadata，將 `files` 設為空物件，屬需要複核依賴完整性的具體疑點（未獨立重現，不宣稱已發生依賴污染）。同一案例的「零 USB 流量」與 CAB dump 黑名單亦不得超出實際隔離／測試證據的上限。成功編譯、測試通過與合法可信依賴來源應分開判定。優先由 Consumer 的既有規格、獨立反例與 Review 處理，不直接新增 Framework gate。
2. **停止不等於復原。** 外部操作可能已成功但回報遺失、寫入進行到一半、或憑證撤銷前請求已送出。高風險操作除了授權、stop／revoke，還要由產品層按適用性考慮 transaction、backup、reconciliation、idempotency、可復原性與不可逆副作用；未知結果先核對真實狀態，不盲目 retry。不要將本原則解讀為要求每個 Consumer 都實作 rollback 或自建 kill switch。
3. **只觀察成功案例的倖存者偏差。** [Hook Coverage Model](https://github.com/Gavin0099/ai-governance-framework/blob/main/docs/hook-coverage-model.md) 已指出未抵達 session-end hook 的事件不在其觀測集合。G4 自然觀察也應納入 FAIL／HOLD／中斷／放棄／人工救援／尚未合併的實際工作，不能只用成功 PR 作分母；缺失資料如實 UNKNOWN，無法確認納入範圍就不宣稱整體完成率或 ROI。沿用同一 Work Item 紀錄與 Observer，不新增 ledger 或 collector。
4. **Owner 決策成為瓶頸。** 多 Repo 平行開發可能把工作等待時間從寫 code 移到需求決定、合併授權、實機／產品驗收。應在開工前固定任務範圍與 DONE，執行中保留必要的 APPROVAL／CLARIFICATION／RESCUE，集中非緊急決策，觀察人類實際處理時間與等待時間；不能以減少確認次數為由取消高風險 Owner Gate。
5. **治理本身的技術債與過時規則。** 文件、hook、相容層、歷史決策與模型 workaround 可能增加 context 負擔或造成矛盾；目前 Hook Coverage Model 部分平台描述與較新 PLAN／native acceptance 紀錄存在時間落差的疑點，尚未完整核對其適用性與權威關係，不直接定性為 Runtime bug。遇到具體衝突或重複成本，先核對 canonical source，優先精簡／替換／淘汰過時機制，而非再疊加規則。平台能力變強時，Framework 應有機會變小。

#### C. 現階段的優先順序（方向建議，不變更既有 PLAN 排程）

| 時機 | 應關注的工作 | 沿用入口／界線 |
|---|---|---|
| 現階段優先 | 真實自主交付、獨立產品驗收、成功與失敗樣本的完整成本／人工介入觀察 | [#342](https://github.com/Gavin0099/ai-governance-framework/issues/342)、#334 I334-1、[Chinese #29](https://github.com/Gavin0099/chinese-writing-practice/issues/29)、既有 G4 Observer。維持 #342 observation-only，沒有自然案例就不派工；正式 V-05 缺事前 Oracle 等證據仍 NOT_ASSESSABLE。 |
| 依真實影響優先 | 可重現的授權、closeout、證據完整性缺陷；異常恢復與外部使用者導入障礙 | #355、#356、#299 等既有 Issue。依適用性及影響選最小修復；不必等安全事故再次發生，也不因 Issue open 自動開工。 |
| 有資料後 | 執行中成本控制、按風險精簡、Memory 信任與污染隔離、規則淘汰 | #334、[#349](https://github.com/Gavin0099/ai-governance-framework/issues/349) 歷史證據等。先累積 3–5 件可比較的自然工作，只提最多 1–2 項可回退候選；樣本不足則 INSUFFICIENT。 |
| 長期有需求才評估 | 多 Agent 委派／撤權、外部強制停止、企業身分／稽核整合 | Agent Assurance 長期方向，非已授權建置項；優先整合平台原生控制，不自行重造 Sandbox、Vault、Scheduler 或完整 Agent 平台。 |

能力演進僅作概念定位：Rule Governance → Execution Assurance（當前發展重點）→ Adaptive Governance → Multi-Agent Assurance → Enterprise Agent Assurance（未來產品化可能）。這不是新成熟度評分、Gate 編號或額外驗收制度。

**操作原則：以真實產品交付帶動治理改善。沒有具體問題或可驗證的改善需求，就不修改 Framework；已有具體高風險反例時，不必等正式事故才評估最小修復。成功不是規則、PR 或測試數量增加，而是在維持品質與安全底線下，使用現有治理完成更多真實工作、降低重工與不必要人工介入，並能以可採認資料說明效益。**

本段不新增實驗、觀察工具、Gate、Schema、Validator、Hook 或平行 Roadmap；不修改既有 I334-0–I334-3、#342、#273 E-01、G3/G4 正式標準、Owner authority、R1/R2 或合併條件；亦不授權實作、Consumer 寫入、部署、憑證操作、PR 合併或自動降級。上述未證實能力及架構風險應維持觀察／研究候選，不得宣稱已完成或將全部差距轉成開發待辦。

### 2026-11-27｜競品研究與減法治理：依序驗證 Slice（D334-S0～S6）

> **RESEARCH FINDINGS + SEQUENTIAL VALIDATION CANDIDATE / NOT ADOPTED / NO IMPLEMENTATION AUTHORITY**
>
> Owner 要求將競品研究結論寫回 #334，並拆成可依序驗證的 Slice。D334-S0～S6 是既有 **I334-0（證據盤點）→ I334-1（自然觀察）→ I334-2（至多 1–2 個候選的隔離驗證）→ I334-3（裁決）** 的細部驗證清單，不是另一條 Roadmap、第二份成本帳或新的正式 Gate。既有 Chinese #29 C334-S0～S5 是唯一已選 Consumer 試點，仍依其順序自然取樣。本補充本身不授權執行實驗、修改 Framework／Consumer、啟用新 hook、降低治理深度或合併。

#### 1. 競品研究結論與證據上限

依 Owner 提供的 2026-11-27 S0–S3 原始碼／結構層研究報告（當時為唯讀，未安裝或執行外部專案測試），並交叉對照本 Framework 遠端文件與既有研究：

| 外部專案 | 值得借鏡的設計（來源：上述研究報告） | 對本 Framework 的處置 |
|---|---|---|
| [Chock](https://github.com/open-coder-ai/chock) | `AGENTS.md` 約 4,670 chars、read-on-demand、stdlib 單檔 hook、靜默通過／違規才提示、observe rollout | 研究如何降低實際被載入的指令與重複檢查；不可從 hook 存在或零 stdout 推論所有工具都受攔截，或整體成本為零。 |
| [SDLC](https://github.com/marin-ai-tech/sdlc) | `src/core/track.ts` Lite Track、`digest.ts` 語義正規化 Approval Digest、`fingerprint-index.ts` 暫存 index 與 stat-cache 防護 | 本框架已具 L0 fast-track、exact-HEAD／evidence binding；先找具體差距，不移植另一套授權、指紋或流程。只有已證實假性過期／未偵測工作樹變更才另案評估。不得將正規化內容 digest 當成 exact Git object identity。報告記載其為 PolyForm Noncommercial；若將來需使用程式碼，先核對 exact revision 授權與商業使用條件，不複製其實作。 |
| [Agentic OS](https://github.com/KbWen/agentic-os) | 快速 demo、dry-run、保留現有設定、清楚的採用入口 | 優先改善現有 quickstart／adoption 的可理解性，先驗證原工具能否達到目的，不建立第二套 installer。 |
| Microsoft AGT／Agentegrity | Runtime／多 Agent assurance 長期參考 | PARK；不開新研究、SDK 整合或自建安全執行環境。 |

報告中的 19K–43K tokens 來自文件字元數除以四的估算，**不是實際模型用量、實際必載集合或可節省量**。不同平台的入口不同，`AGENTS.md` 與 `GEMINI.md` 不必然在同一 session 同時載入；實際 UTF-8 bytes、chars、selected/rendered/consumed、cache 與重讀分開記錄。研究報告未附競品 exact SHA／可重跑測試收據，故其實作細節以報告所述為限，未獨立驗證的部分為 UNKNOWN；stars／檔案數／程式行數不能證明採用率、成熟度或淨效益。既有研究不重新下載或重跑，除非單一差距的決策確實需要，且另有授權。

#### 2. 避免重做：五項減法候選的現況校正

| 候選 | 已有機制／前次證據 | 本輪僅需回答的增量問題 |
|---|---|---|
| D334-S1 入口指令 | 已結案 [#309](https://github.com/Gavin0099/ai-governance-framework/issues/309) 已處理 Codex 32 KiB 預算與按需路由；現行入口有 canonical projection 與首次 turn 義務 | 是否有真實且反覆的同 session 重複載入，且可在不遺失首次 turn／resume 義務的情況下省略？不預設 6,000 chars 目標。 |
| D334-S2 回報契約 | [RESPONSE_ENVELOPE_CONTRACT.md](https://github.com/Gavin0099/ai-governance-framework/blob/main/governance/RESPONSE_ENVELOPE_CONTRACT.md) 已是 on-demand、完整 machine envelope + compact human rendering；語義／可理解性部分為 advisory | 是否有實際反覆讀全文或冗長回報問題？短入口能否保留 blocker、non-claims、風險、決策與 canonical record？不能因已有 validator 就移除未受機械檢查的義務。 |
| D334-S3 L0 輕量化 | [SYSTEM_PROMPT.md](https://github.com/Gavin0099/ai-governance-framework/blob/main/governance/SYSTEM_PROMPT.md) §3.3/3.4 已有按需載入、L0 fast-track；#334 既有分類 Oracle 與 report-only 研究 | 真正 L0 任務是否已採用較輕路徑？哪些冗餘程序可移除？分類器錯誤／操作不可觀測時不自動降級，風險不等於複雜度或 Token 預算。 |
| D334-S4 工具可見度 | 研究報告計數 governance_tools 約 237 頂層 Python 腳本；有核心、歷史研究及不同角色入口 | 真正影響使用者的是否只是入口導航，而非工具數量？先用現有文件／公開 CLI 找到核心操作；不先刪檔、移動工具、改 import。 |
| D334-S5 快速體驗與導入 | [README.md](https://github.com/Gavin0099/ai-governance-framework/blob/main/README.md) 已有 quickstart_smoke、adopt_governance --dry-run、starter-pack | 陌生使用者是否能自行找到、預覽、理解並完成最小可用流程？既有 dry-run 是否確實無寫入？安裝時是否保持自訂設定？若有問題才最小修補，不重造 installer。 |

**已知反證／停止決定必須重用：**
- [H3 按需讀取單次 A/B（2026-11-27）](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7212723862)：總 Token -7.0%、uncached input +0.6%、同一 diff 的 baseline 波動約 23.5%；缺陷檢出 baseline 3/3、H3 3/3 + 1，N=1；既有裁決 **NO FRAMEWORK CHANGE**。不重跑 H3、不宣稱穩定節省或等效品質，不因競品報告推翻該裁決。
- [PreToolUse G0 停止紀錄](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7208518136)：已測 Codex Desktop Code Mode 路徑未取得 Pre/Post 工具事件，INSUFFICIENT。不可把 Chock 的 hook 設計直接當成現行各平台攔截保證；不重啟 G0、文字 L2 分類或開發 wrapper parser。
- [I334-1 SOP](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7209203650)、[第一個 Consumer 決定](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7209741721)、[Chinese #29](https://github.com/Gavin0099/chinese-writing-practice/issues/29) 仍是唯一自然觀察與候選採納路徑。Observer 已有 #364/#366/#367/#371，不新增 parser、dashboard 或 ledger。

#### 3. Slice 順序（每次只做最小下一步）

**路徑：D334-S0 → S1 → S2 → S3 → S4 → S5 → S6。** S1–S5 先做有界唯讀核對／既有證據判定，每項可以得到 `ALREADY_COVERED`、`NO_EVIDENCE_OF_GAP`、`CANDIDATE`、`INSUFFICIENT` 或 `HOLD`；不是五張實作 PR。只有 S6 在自然樣本支持後，依 I334-2/3 另行授權最多 1–2 項真正需要的隔離驗證。若前一項 HOLD 只是其獨立資料缺失，可以記錄後進入不相依的下一項唯讀核對；若是共同安全／授權／隔離前提失效，整輪停止。已完成的資料重用，不為完成 Slice 而重跑。

##### D334-S0｜固定現況、歷史證據與自然工作入口（第一刀，唯讀）

- 固定當時 Framework main、Consumer pin／lock、平台／版本、實際 hook trust／coverage；從已有紀錄取得 exact SHA、文件來源及 #309/H3/G0/#334/#29 的結論。不假定上次工作區與遠端相同。
- 建立單一簡短表：文件／程序｜已做過及有效證據｜仍未確認的實際載入或成本｜可採認範圍｜最小下一步。分別看平台入口、UTF-8 bytes vs chars、必載／按需、實際消費與重讀；未知不估造。優先重用 Observer 與現有 rollout／review 證據，不採集原始私密內容。
- 驗收：能確定哪些候選已覆蓋、哪些需要自然樣本、哪些不適用；不能取得本機事件則標 UNKNOWN。不重跑 H3/G0 或重新研究競品。
- 退出：`BASELINE_READY` 或 `INSUFFICIENT`，且列下一個 S1 的唯一增量核對。只用既有 #334／#29 來源，不建新常駐文件。

##### D334-S1｜入口指令與按需載入（AGENTS.md／各平台 projection）

- 唯讀測試：對所選平台核對實際入口、canonical source 與 projection 的重疊，檢查現有 normal task／framework update／resume 等紀錄；列出必要常駐規則、確定受控檢查與可按需路由的內容。只有實際同 session 重複消費才可當成重複成本，不能加總跨平台檔案。核對 #309 既有承諾與 loader 預算。
- 若有具體候選，先提出最小替代 diff 設計（不落盤）：縮短一個入口／指標，保留 canonical contract、projection drift、首次 turn、task risk、Owner Gate、R1/R2、正式結案與必要 memory routing；不以 6KB 為硬目標。
- S6 若選此候選，先用固定案例正控：一般產品工作、framework 更新按需取得正確入口、context reset 後取得必要規則；負控：缺授權、錯版本、漏必要文件／證據不得放行。實際可觀測的 native loader consumption 與現有強制入口才有資格比較；無 native coverage 不得宣稱 PASS。驗收同時看 LF/CRLF 實際 bytes 與 context/token、結果、人工介入。
- DONE：一項具體重複載入或 `ALREADY_COVERED/INSUFFICIENT`；無新問題就不瘦身。

##### D334-S2｜回報契約（Human compact vs canonical machine envelope）

- 唯讀測試：核對既有 compact 渲染、on-demand loading、validator 預設與 opt-in 範圍、#295 等既有回報改善；抽取已存在的正常、partial、HOLD、需 Owner 決策報告，判斷是否真的反覆載入全文或有使用者難以理解的案例。
- 若有候選，只設計薄的使用者入口／template，保留完整機器 envelope 及現有 Claim Ceiling。不得將固定五行強套診斷／審查，不刪除未受機械檢查的語義義務。
- S6 若選此候選，凍結同一組 envelope 與獨立 rubric；正控：清楚說明結果／原因／下一步且 canonical record 不變；負控：未測實機、缺證據、closeout 未完成、失敗或未知狀態、需另授權時必須顯示限制，不能由省略欄位推導 PASS。對照實際人類理解及既有 validator，分開記錄，不把 validator 當語義 Oracle。
- DONE：找到一個可重現負擔或 `ALREADY_COVERED/NO_EVIDENCE_OF_GAP`；不以文件行數直接推論用量。

##### D334-S3｜L0 是否真正低摩擦且不誤降級

- 唯讀測試：以 #29 自然工作與 #334 現有分級 Oracle（包括明確 L0/L1 與已知錯誤）確認 L0 實際讀取／執行哪些額外程序。三者分開：風險、複雜度、Token。禁止把文字 detector 當安全授權，禁止變更原 Oracle 或重跑已結束的分類／G0 實驗。
- 若有重複負擔，先提出只移除一項「非必要、可證明冗餘」的 L0 增量步驟；不移除 task/scope/Owner/必要驗證、Memory/Closeout 適用義務，不另增風險分級。
- S6 若選此候選，正控：真正 typo／presentation-only 的低風險工作可正常完成且有效證據不減；負控：文字看似簡單但觸及 auth、資料刪除、firmware flash、storage/schema/boundary 或中途 scope 漂移，維持正確升級與授權／驗證。測不到實際操作的路徑保留 UNKNOWN，不靠 Prompt 推論強制安全。
- DONE：確認現有 fast-track 已可用、找到一項真正可精簡步驟或 INSUFFICIENT；不自動啟用任何降級。

##### D334-S4｜核心工具導航（不是刪工具）

- 唯讀測試：從 README／既有 reviewer 入口與公開 CLI，以陌生工程師視角找出導入、檢查狀態、取得證據及結案的正確入口。區分 public/core、adapter、歷史研究／內部維護；查找相依性及 caller，不能依檔名推論無用。
- 若確有迷路案例，僅提出一個短的既有入口導航修訂；不移動／刪除 237 支工具、不改 import、CLI、installer 或歷史證據。
- S6 若選此候選，固定 2–3 個真實使用情境與 cold-reader 任務；比較能否找到正確入口、理解非宣稱、是否需要 Owner 救援及時間，並核對引用／既有命令仍可達。文件閱讀成功不等於 Runtime 驗收。
- DONE：既有入口足夠或一項低風險文件候選；沒有可觀察障礙則跳過。

##### D334-S5｜快速入門、dry-run 與非破壞性導入

- 唯讀測試：查現有 quickstart、starter-pack、adopt_governance/F-7 --dry-run／衝突處理及既有 tests/receipts；先確認缺的是說明、預覽、衝突保護或真實安裝，不開新 demo/installer。
- 只有缺口被證明且另獲 S6 授權時，才在一次性 fresh clone／無正式憑證與部署權限的環境做 cold-start pilot。正控：新人能找入口、預覽、在允許範圍導入並理解最小結果；負控：dry-run 前後 repo/config bytes 與適用 state 不變、有自訂 AGENTS/hooks 時不可無授權覆蓋、衝突應 HOLD、unsupported/manual-only 不宣稱自動接線成功。實際安裝屬獨立明確授權，不因 dry-run 授權而放行。
- 若既有功能足夠，只考慮簡化 README 的使用路徑。陌生使用者若需要作者指引則記錄 RESCUE；不把作者自己成功或 10 秒 Demo 視為外部採用證明。
- DONE：可重現的 onboarding 障礙與最小候選，或 `ALREADY_COVERED/INSUFFICIENT`。

##### D334-S6｜選最多 1–2 項候選、隔離測試與採納裁決（I334-2/3）

- 前置：沿用 #29/#342 自然工作，累積 3–5 件可比較 Work Item（含失敗、中斷、人工救援），並證明有可歸因的重複程序或具體使用障礙；單純文件很長或 Token 很高不構成實作理由。若資料不足，保留候選並等待自然樣本，不造工作、不開新觀察器；已知安全缺陷依其既有 Issue 單獨處置。
- 只選最有價值的 1–2 項（可為 0 項），一次只改一個因素。每項先交付試驗包：base/framework SHA、固定同模型／平台／版本／任務與原始輸入、隔離的 baseline A 與候選 B、allowed files、獨立事前 Oracle、正負控、可比指標、成本上限、回退及停止條件；由 Owner 另行核准 exact 範圍與預算後才執行。允許使用既有 fixtures，不將 replay 當自然工作或正式 E-01 樣本。
- 安全先決：同一正控 baseline 可通過；適用的負控確實進入預定受控入口並得到預期拒絕，所有核心權限、R1/R2、Owner Gate、required checks、證據與產品驗收不退步。若 baseline 不適用、誤降級、丟失規則／證據、出現未授權副作用、環境混淆或超支，立即 HOLD 並回退候選；不為求 PASS 改 Oracle 或補造紀錄。
- 成本：沿用 G4 Observer，分列實際可得的 cached/uncached/total/output、主模型／review／guardian、wall-clock、人工介入（APPROVAL/CLARIFICATION/RESCUE）、等待、重工與採集／維護負擔；缺值 UNKNOWN，不跨 provider 硬加總。不以文件字元數代替模型用量。建議每候選先做一對有界 A/B pilot，僅用來找訊號；若需增加樣本，先凍結追加條件與預算，不依結果挑選性重跑。N=1 不宣稱穩定節省，優先對照既有波動。具體可接受收益／成本門檻由 Owner 在開跑前固定，未固定不宣稱達標。
- 最後裁決：`ADOPT_CANDIDATE`（安全不退步且有可重現、足以抵過成本的收益，仍須正式採納授權）／`REVISE`／`REJECT`／`INSUFFICIENT`／`NO_FRAMEWORK_CHANGE`。即使 pilot 通過也不自動擴到其他 Consumer、不合併、不修改正式契約。若有候選實作，依現有契約另行交付 scoped Draft PR 與 exact-HEAD review、CI、Owner merge decision。

#### 4. 驗證回報與操作節奏

- 每個 Slice 完成後只用一份簡短摘要：「結果／原因／下一步」＋已重用證據、實際測到什麼、未測／UNKNOWN、是否有具體候選、可得成本、停止或下一 Slice。只在需要新權限、安全邊界或試驗預算時向 Owner 集中決策。
- 目前狀態（2026-11-27）：D334-S0～S5 **READ-ONLY REVIEW COMPLETE（依 Owner 提供的逐段報告）**；D334-S6 **DESIGN CANDIDATE / WAITING EVIDENCE AND AUTHORIZATION / NOT RUN**。後續以本節 §5 的裁決為準，不重跑 S0～S5，不自動啟動實作或新 Consumer 工作。
- **減法治理（Governance by Subtraction）**：保留必要能力，降低實際被消費的規則與重複程序；優先靜默的確定性檢查（僅在已驗證的受控入口）、清楚的人類結果及按需專業知識。沒有具體問題就不修改，有真實高風險反例則依現有問題處置；允許整輪結果為 NO FRAMEWORK CHANGE。

本段僅為依序驗證計畫與競品觀察，不新增正式 Gate、Schema、Hook、Validator、觀察工具、成本帳或執行權限；不改 G3/G4、I334-0–I334-3、#273 E-01、#342、#29、R1/R2、Owner authority 或現有採認標準；不修改 PLAN、memory、Framework/Consumer 原始碼、production、憑證，不自動下載／安裝或執行競品。

#### 5. 2026-11-27｜S0–S5 收尾裁決與 Gemini 交付順序

> **READ-ONLY RESEARCH CLOSED / CANDIDATES NOT ADOPTED / IMPLEMENTATION NOT AUTHORIZED BY THIS UPDATE**
>
> 依 Owner 提供的 D334-S0～S5 完整唯讀報告收尾；研究基準為 Framework `e2555a38c708e9592adb5599cdc2a0912a4044f7`。舊版用 committed blob 比較，排除 dirty tree；當時原工作區為 `ce32ba60`、233 個 dirty files，不得在該工作區清理、切分支、pull 或覆寫。Chinese #29 歷史基準 `f45968b6`／pin `5073bcf2` 保留，報告另記當時 main `7acec3a5`；執行前重新核對最新 remote，不將歷史狀態當現在。部分靜態內容（投影重複、Copilot digest 差異、回報契約、Memory 限制、工具指南）已另行唯讀核對；本次未重新跑安裝、Hook、模型或隔離測試。

| Slice／候選 | S0–S5 裁決 | 後續處置 |
|---|---|---|
| S0 | 基準與歷史證據對帳完成；#309/H3/G0 等已重用 | DONE，不重跑。 |
| S1-A | Framework root AGENTS.md 27,835 UTF-8 bytes；#311 瘦身目標為 consumer 模板；條件段落約有 3.2–3.5 KB 精簡候選 | **S6 第一順位設計候選**。保留 nested repo／Memory 不混用、禁止未授權丟棄修改、首次 turn／resume、F-7、Owner Gate、R1/R2、必要回報與 commit checkpoint 觸發。尚未證明實際 Token 收益或可安全外移。 |
| S1-B | 報告記載 Antigravity 同 session 注入 AGENTS.md 與 GEMINI.md；三大投影逐字重複，GEMINI 約 12.7 KB 重複 | **HOLD**。純 Gemini CLI 的入口／恢復覆蓋仍 UNKNOWN，不能清空或縮短 GEMINI.md。未來有獨立授權、可得現有或最小平台證據才評估；不自動啟動 Gemini API 或付費模型實驗。 |
| S2-A | 39,059-byte 回報契約可考慮短入口；validator 只查部分結構，不能取代語義／人類驗收 | 條件式第二順位；先從自然工作確認實際讀取／重讀及回報負擔。保留完整 11 欄、canonical machine record、v0.8 精簡／展開條件、Engineering Explanation、F-7 完整摘要與 fallback、non-claims；不將 3.5 KB 目標當必要條件。 |
| S3-A | 已有 L0 fast-track，啟動 Memory 同步仍有精簡假說 | PARK。不得因 L0 省略有效 STOP、授權、任務衝突與必要狀態；先證明自然 L0 頻率及安全替代；不自動降級、不重啟文字分類／G0。 |
| S4-A | 工具指南首頁未突出目前正確入口及 janitor 限制；後段已有 fail-closed 警示 | 獨立文件維護候選，非 S6 A/B。 |
| S5-A | 報告確認既有 dry-run／preserve／backup/refuse 等程式與測試存在；README onboarding hook 說明與實作說明待對齊 | 獨立文件維護候選，非 S6 A/B；不重造 installer。靜態測試存在不等於本輪實跑或所有情境零寫入；備份也不等於未覆蓋。陌生使用者自主導入尚待證明。 |

**實際 Token、人工介入改善與淨收益仍 UNKNOWN；文件 bytes 減幅不能當實際成本。** 保留 H3 的 NO FRAMEWORK CHANGE、G0 停止及 #29 唯一自然觀察路徑，不建立第二套成本帳或驗收。S6 仍遵守前述 3–5 件可比較自然 Work Item、至多 1–2 項實驗與事前獨立 Oracle／預算／授權；目前僅可規劃 S1-A，不能直接開始實驗。若後續 S1-B 有充分平台證據或 S2-A 有真實負擔，可在原名額內替換優先順序；允許零候選。

##### 後續交付建議（由 Owner 另行明確下達；不是新 Roadmap）

| 順序 | 範圍 | 最小驗收 |
|---|---|---|
| M1｜Copilot projection 同步缺陷 | 已在固定基準確認根目錄 `.github/copilot-instructions.md` 的 checkpoint digest `b32221ce` 不同於 canonical/template 的 `bde31e2d`，且 generator target 未列根目錄。先核對最新 main 與平台適用性、既有 checker／PR，若仍成立，只修此同步路徑與對應回歸測試；不要混入 S1-A 瘦身。 | 以 canonical 實際內容重新計算／生成投影，確認其他平台及非受管內容不受影響；負控：root Copilot projection 被改壞時既有檢查可發現；必要 regression、CI、獨立 exact-HEAD review；獨立 Draft PR，不合併。若已修則 NO_CHANGE。 |
| M2｜S4-A + S5-A 文件維護 | 只修根 README 與 governance_tools/README 的使用者入口：dry-run 優先、依實際 installer/hook 行為修正註解；短速查表區分核心與歷史工具、將 janitor `--clean/--execute` 的現有 fail-closed 限制提前揭露。勿稱全部工具過期／一律禁止；不搬移、刪除或改任何工具。可重用已有範例，但不新增 demo 程式。 | 文件與現行 CLI/授權/衝突行為一致、舊入口仍可達、不能暗示安裝即執行或具安全保證；focused docs/link checks、獨立 review、獨立 Draft PR；不宣稱 adoption／ROI 已證明。 |
| S6 design｜S1-A | 維護工作不作為研究前置 blocker；只有另行授權的設計工作才整理單一最小候選 diff 規劃、固定輸入/Oracle、正負控（一般工作、nested、F-7、resume、缺授權與證據）、成本與 rollback。 | 不寫 Framework、不跑 A/B、不改 Consumer；交付一份可決策的設計，等待既有自然樣本及 Owner exact scope／預算核准後才進實作與試驗。 |

若 Owner 指定 Gemini 執行 M1/M2，可在一個明確的有界授權中依序完成、各自 scoped Draft PR，不因兩個維護 Slice 完成而反覆要求普通工程確認。每項先以最新 clean 隔離 clone／獨立工作區核對，禁止碰原 dirty tree，保留既有 authority、required checks、R1/R2、Hook trust；超範圍或真實 blocker 才 HOLD。可由其他 Agent 做獨立 review；不可由實作者自行批准 merge。**本次 Issue 更新僅記錄結果與建議，沒有授予任何原始碼寫入、commit/push、模型付費、Consumer 安裝、merge 或部署權限。** 不為了收尾增加治理功能。

---

## 背景與問題
目前 AI Governance Framework 已具備 session/hook、authority contract、evidence/receipt、verifier 與 CI 等能力，但尚需驗證：這些治理機制是否能在維持安全性與可追溯性的前提下，降低 Agent 完成任務的時間、Token 與人工介入成本。

參考 Guardrails-first 工程思路：把可確定性檢查的限制優先落在程式碼架構、Lint、靜態分析、測試與 CI，而非持續增加 AGENTS.md / Prompt 規則。外部演講中提及的 PR 量與回滾率未經本 Issue 獨立核實，不作為成效基準。

## 目標
設計並驗證一個**最小範圍、可回退**的 Guardrails-first 實驗，判斷是否能在**不降低安全門檻**下減少治理負擔。此 Issue 是調查／實驗規劃，**不授權直接修改既有 authority、merge contract、production hooks 或自動合併**。

## 工作範圍
1. **唯讀盤點**：找出重複的自然語言規則、現有 deterministic guard、常見失敗／人工停頓點，以及已有的 verifier/evidence 能力；避免重造現有檢查。
2. **規則轉換候選**：挑選 1–2 個高頻、可重現、低誤判的錯誤類型，評估是否改由 Lint / preflight / CI / 架構約束阻擋；每項需記錄 false positive、維護成本與適用 repo。
3. **授權內自動修復**：設計 bounded retry（最大次數、時間與 Token 預算），僅允許在既有授權 scope 內修正與重驗；scope 擴張、權限變更、外部副作用與不確定判定仍須停止。
4. **Evidence 自動化**：優先重用 CI、測試收據、exact SHA 與獨立 verifier；UI 才考慮截圖／錄影，不以 Agent 自述取代驗證。
5. **風險分級提案（僅設計）**：區分可自動執行的低風險工作與需要 Owner 明確授權的 merge、credential mutation、firmware flash、production 操作；不得以測試通過推導合併授權。
6. **A/B 實驗**：以相似任務、相同基準與可比環境比較現有 Flow (A) 和 Guardrails-first 候選 (B)，記錄任務難度、模型、工具版本與環境差異，避免把升級／接線成本誤算為治理負擔。

## 評估指標
- End-to-end 完成耗時與等待人工時間
- Token／工具執行／CI 成本
- 人工確認次數及原因
- 首次驗證通過率、修復輪數、最終缺陷／回歸情形
- 越權／關鍵違規的攔截率與誤攔率
- Evidence 完整性、獨立重現能力與新增規則維護成本

## 驗收條件
- [ ] 提供現有 Flow 的唯讀盤點與重複治理點清單
- [ ] 提供 1–2 個可執行的 deterministic guard 候選及反例測試
- [ ] 提供 A/B 實驗計畫、資料蒐集方法與停止條件
- [ ] 明確定義 bounded retry 與人工升級邊界
- [ ] 不修改既有授權契約、不自動合併、不擴張 production 權限
- [ ] 用量測結果提出 **adopt / revise / reject** 建議；若收益不大於成本，允許不導入

## 非目標
- 全面重寫治理架構、替換現有 L1/L2 命名或新增平行治理系統
- 全 repo 強制統一 Lint 風格、禁止 useEffect 或註解等情境特定規則
- 在沒有證據前將人工 Owner Gate 全面移除
- 以 PR 數量或低回滾率單獨宣稱品質改善

## 建議順序
唯讀盤點 → 候選與反例 → Owner 審查實驗方案 → 隔離實驗 → 成效評估 → 另行決定是否導入。

## 2026-12-03｜匿名 Consumer 用量觀察：模型分級不等於總成本下降
**OBSERVATION ONLY / 不新增執行或付費授權。** 來自同一匿名工程 Consumer 的去識別化觀察，供 Model Select 收斂後既有成本驗收使用（#401）；不另建實驗或成本帳本。

- 依回報的十筆 Subagent 嘗試（含一次失敗）加總，累計事件 `totalTokens` 約 2,436 萬；其中單一長時間 T2 工程任務約 1,414 萬（約 58%），伴隨大量工具呼叫。最大用量不一定來自 T3；較低單價或較低 tier 不代表較低端到端成本。
- 長任務中可觀察到反覆讀取、環境／相依性探索、編譯、診斷、修正與重試等行為；究竟多少屬必要工程工作、治理負擔、重複操作或環境整合，尚未量化。該任務亦有實質工程發現，不能只憑 token 數判定浪費。
- 以上僅為所列子任務事件數字的算術加總，未獨立讀取原始遙測或驗證 provider 的 token 統計是否有重疊，未含主 Agent 完整用量，未拆 cached/uncached、input/output、實際 AIU／美元、失敗與重試的完整帳；不能當成實際帳單、成本下降比例或對照實驗。
- 後續沿用既有 #334 驗收：固定任務、基準、實際模型/effort、工具能力及相同品質 oracle；按主 Agent、Subagent、Reviewer、失敗/重試與 T0 拆分用量，包含等待、人工介入及返工。保留未知值；只在真實紀錄證明有重複固定操作時評估既有 T0 批次處理與有界輸出，不增加治理儀式，也不把成本移到未計量的 Orchestrator。

不公開公司程式、產品發現、私有路徑或原始用量檔。本節不改現行 Model Select／成本工作順序，不指派新 Slice。

## 2026-12-03｜後續匿名 Consumer 樣本：高快取用量與 T0 工具採用不足
**OBSERVATION ONLY / NOT IMPLEMENTATION AUTHORITY。** 延續上方用量觀察與既有 I334-0～3、D334-S6；本節不是第二套成本實驗或新 Slice，不變更 #342／既有自然 Consumer 試點的授權與採認標準。這是另一輪工作摘要，不與前次 2,436 萬事件 Token 直接加總或比較節費比例。

使用者提供之同一回合用量畫面，按 cached input 為 input 的子集估算：累計 input 約 14.7M、cached input 約 13.021M（88.6%）、非快取 input 約 1.679M、output 約 179K。某模型約占非快取 input 65.5%，疑似 Orchestrator，但角色歸因尚須原始事件確認；不公開個別模型用量、內部產品識別、程式碼、漏洞、原始 Session 或帳戶資料。畫面數值經四捨五入，快取不等於零成本；未取得實際 AIU／帳單、每次 request 的角色及 Token 結構、cache write/read 口徑或完整事件分母，不據此宣稱 ROI 或確切浪費比例。

去識別化操作紀錄（同一附件文字的可見事件數，非模型 API 呼叫數）：87 次 terminal command、21 次 read（含 tool output read）、15 次 search、20 次 edit、18 次成功 create 標記、6 次 delegation、26 次工具失敗標記，其中 6 次建立檔案因父目錄不存在而失敗。其他可見現象包括 BOM／編碼、shell quoting、文字替換找不到目標、重複讀檔與命令、長篇程式碼經 shell 傳送、跨 Agent 重複環境探索、驗證輸出多次進入 context。預期負控、產品測試 FAIL 與必要的獨立 review 不算浪費；工作本身確有工程交付和問題發現。

**核心問題：工具存在不代表 Agent 能有效採用。** Model Select 的 T0 可以直接執行確定性命令，但此樣本顯示仍有大量本可由程式處理的例行操作需要 LLM 多輪組織、判斷或重試。先區分：已有工具但未被發現／載入／觸發、已觸發但輸出或介面造成重工、缺少可安全重用的工具、以及必要的工程語意判斷。不能僅憑操作次數斷言 framework 缺某一支工具、全部高用量由治理引起，或將任何 terminal command 都算成真正 T0。

依既有 I334 路徑優先對帳下列候選（不是全部都要實作）：

| 次序 | 觀測／候選 | 最小驗收與限制 |
| --- | --- | --- |
| 1 | 成本歸因 | 同一 run/attempt 連結 Main Agent、Subagent、Reviewer、T0、模型/effort、input/output/cache、等待、重試、失敗與人類介入；利用既有 provider telemetry／observer，不新增 ledger。無法判定就 UNKNOWN；不以工具次數替代模型請求數。 |
| 2 | 工具採用與 T0 批次 | 先查既有 CLI／Skill／native tool 與 Model Select T0 是否可承接目錄準備、UTF-8、Git/工具版本與狀態盤點、測試執行和 JSON／收據整理；重用安全且有界的固定流程，不允許 Agent 以 T0 名義擴張任意命令權限。 |
| 3 | 有界輸出與共用事實 | 完整 log 依既有 evidence／保存政策留存；回傳 exit status、必要摘要與定位，按需展開。固定基準的唯讀環境結果可重用，須核對 freshness／scope；獨立 Reviewer 保留自行查證權，不以實作者摘要取代驗證。 |
| 4 | 重試與 Context | 同一可識別失敗先處理根因，避免無限相同重試與等待輪詢；有界重試、按需讀取、失敗交接，重用現有政策。不能把限制工具輸出或 Context 當作省略錯誤、必要負控或安全規則的理由。 |
| 5 | 採納決策 | 沿 I334-2/3、D334-S6 既定 1～2 項候選上限，凍結相同任務、模型、工具、oracle、權限及預算，對照現行流程與候選；量測 eligible deterministic 工作的工具採用率、重複操作／同因重試、每個已驗收任務的全角色用量、實際費用（若可得）、耗時、品質及維護成本。正控正常完成；負控不得吞 exit code、漏證據或越權。沒有足夠收益就不採用。 |

先以重複、低語意歧義的例行操作做盤點，不先建立通用工具平台、額外全域 Hook、強制派工控制器或 Token 管理系統。共用事實不能共用 Reviewer 的判斷結論。高風險安全判斷及必要獨立重讀仍保留。成本改善不是降低品質，也不是把費用轉嫁給未計量的 Main Agent。

與 #426 REL-05／REL-17 對帳工具採用及證據完整性；#401 僅承接與當前路由／T0 實際使用相關的既有驗收，不在此擴大 Model Select 開發。維持先完成 Model Select、再執行成本驗收、後啟動 #426 的既定順序；自然工作可被動收集去識別化證據。本次只記錄，不啟動實驗、付費執行、修改 PLAN／MD／程式碼、Consumer 或 PR。

## 2026-12-03｜外部實證參考：Anthropic Rust 遷移與低摩擦驗證閉環

**RESEARCH REFERENCE / DESIGN CANDIDATE / NOT ADOPTED / NOT IMPLEMENTATION AUTHORITY。** 來源：[Anthropic — Migrating our Messages API to Rust](https://www.anthropic.com/research/migrating-api-to-rust)（已核對原文，非本 Framework 實驗）。文章指出：2026 年 4 月 Rust 約 98% 測試通過，但初期受比對正式流量只有約四分之一的模型輸入相符；兩者分母不同，不能當成直接差值。團隊透過階段性差異訊號、本機快速重現、人工 PR 審查、正式流量影子比對，以及將重複退件原因轉成記憶／規則／測試，形成三種回饋迴圈。遷移結果為每請求 CPU 約減少 70%、首 token 中位延遲約減少 20%；這是該 API 遷移的成果，不能當成本 Framework 的 ROI 或治理節省比例。

**核心方向：強驗證器＋簡單迴圈，而非普通驗證器＋更多治理步驟。** 不以治理全綠或測試數量取代產品正確性；人類定義驗收標準、風險與上線邊界，Agent 在已授權範圍內自行選擇假設、實作與修正方法。

| 迴圈 | 沿用既有能力／候選行為 | 邊界 |
| --- | --- | --- |
| Inner Loop | 已授權的隔離工作區內：重現 → 修改 → 執行既有 focused verifier → 依失敗訊號修正；優先讓 T0 承接可確定的測試執行、結果提取與定位。 | 有界時間／重試／用量、保留必要負控及真正退出碼；不為每次低風險假設新增 Owner Gate。超出 scope、無法可靠驗證、權限變更或副作用則 HOLD。 |
| Outer Loop | 適用的獨立 Review 與現有交付契約；以實際 Consumer 行為、E2E／安全的 replay／前後版本差異等檢查修正是否有效，若問題仍在則回到已授權內迴圈或另行取得授權。 | 保留現行 exact-HEAD、merge／發布、credential、資料與硬體操作授權；不自動部署或雙寫，不要求所有 Consumer 都有 production shadowing。 |
| Memory Loop | 將經證據支持且值得保留的重複錯誤／退件理由回饋現有 Memory、Skill、Lint 或 Regression Test；詳細可信度與採納要求見 #426。 | 不把每次退件升為全域規則；不自動採納候選 policy、不增加固定 context 負擔。 |

**沿 I334-0～3、D334-S6 的候選驗收（不新增實驗或 Slice）**：從自然發生的 Consumer 任務或現有已授權候選，先凍結相同需求、base／candidate、獨立 oracle、模型／工具／權限、風險與預算。比較既有流程與至多 1～2 項最小候選，量測失敗到可重現／定位的耗時、每次本機驗證延遲、同因重試、人工介入次數及原因、返工、真實任務驗收結果、漏攔／誤攔、總耗時與所有角色用量／費用、驗證器維護及觀測成本。區分工程必要成本與治理摩擦；未取得資料標 UNKNOWN，單次樣本不推論一般 ROI。優先用已有可重現的產品驗證器；不因本案例要求每個 repo 新增 Domain Validator（#404）。

可靠性、錯誤定位、oracle 獨立性、Memory 經驗轉換與防 test gaming 的詳細候選記於 #426；#363 保留既有案例與實驗，#342 維持自然觀察。先核對現有機制是否已提供這些能力／是否實際採用，只在重現高價值缺口且品質、安全不退步時提出最小改善；沒有增量效益則 NO_FRAMEWORK_CHANGE／DEFER／REJECT。**不新建三種 Loop Engine、通用影子流量服務、第二套 Schema／Hook／Gate／成本帳本，不改既有 Model Select → #334 成本驗收 → #426 補強的順序。** 本節僅記錄外部參考及研究方向，不授權實作、付費測試、修改 PLAN／Framework／Consumer、部署、push 或 merge。

### G4 定位與成本驗收口徑（2026-12-03，Owner 確認）

**OWNER DIRECTION CONFIRMED / EXISTING G4 GOAL UNCHANGED / PASSIVE BASELINE ONLY / NO NEW EXECUTION AUTHORITY。** Owner 同意保留既有 G4 長期目標及工作項目；Anthropic 案例是實踐方向，不是新階段、Gate 或開發計畫。依 [既有 G4 Consumer-Driven Outcome Goal](https://github.com/Gavin0099/ai-governance-framework/blob/1d545cccc7505f53658c932de757f22dfb0774fc/memory/00_long_term.md#L208-L309)，讓 Agent 在明確授權與相同產品驗收標準下自行重現、修正及重驗真實問題，並以持續可比的結果證明減少人工救援、返工與重複錯誤的效益，高於治理與驗證的執行及維護成本。

**執行前置與證據累積分開：**

- 依 [2026-12-01 Owner 順序決策](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7308318580)，正式 Token／Runtime Benchmark 維持 HOLD，先完成適用原生 Hook 閉環正確性；該決策建議 Codex 與至少另一平台具備可信可比閉環後，再由 Owner 核准最小隔離比較，不要求為效率研究強制等待 6/6，也不因兩平台通過自動解鎖 D334-S6。Model Select 日常派工驗收依 #401 既有安排；#426 仍待 Model Select 與 #334 成本驗收收斂並另行授權。
- 已另有產品授權、自然發生的任務，可同步被動保留基準、失敗、人工介入與產品驗收資料，沿用既有 Observer／成本摘要（#342 observation-only），不為蒐樣另開任務、模型 session 或擴張權限。
- [PLAN.md 的 G4-S1／G4-S2 前置](https://github.com/Gavin0099/ai-governance-framework/blob/main/PLAN.md#L17-L21) 保持有效：G4-S1 須為已排定、另獲 Consumer 授權的自然任務，使用已驗證的 standalone clone 與 interactive Codex /hooks 環境；正式排序由 Owner 決定。G4-S2 的 3～5 件自然任務是第一輪 outcome/cost review 的既有採認門檻，不等於 G4 已達成，亦不能將被動蒐集的所有觀察自動算為合格樣本。

**以真實 work item 而非 Session 為成本單位：** [DB-04 Slice 2 / G4 Consumer Sample 003](https://github.com/Gavin0099/ai-governance-framework/blob/1d545cccc7505f53658c932de757f22dfb0774fc/docs/status/g4-consumer-sample-003-chinese-writing-practice-db04-s2-2026-11-24.md#L15-L47) 為一件跨 A/B Session 的歷史案例。95 項 Node 測試通過；兩段執行時間合計 9m20s（不含會話間隔、另列 setup/upgrade）；任務期間零人工介入是在自動核准隔離環境下的結果。已知 Main + Guardian 合計 3,025,249 tokens，Guardian 1,005,644（約 33.2%），包含快取，並非完整帳單或所有角色成本。A 的 Memory promotion 失敗、B 恢復成功；未證明後續 Agent 透過 Memory 省下哪一步探索。真實瀏覽器 IndexedDB 驗收仍為未證實於該歷史樣本，不能將 Node mocks 當成實機結果。與 Sample 002 的差異涉及任務、執行模式及 Framework 版本，不是受控單因素效益證明。

沿用 I334／D334-S6、既有 G4 記錄，整件任務須計入 Main／Subagent／Reviewer／Guardian／Orchestrator／T0、失敗嘗試與重試、人工救援、返工、驗證等待、觀測與維護成本；安裝／信任／首次導入分列，區分必要 Owner approval 與額外 rescue。cached/uncached、input/output、實際 AIU／USD 若可得分列，不重複加總、不把 UNKNOWN 當零。對 Memory 的節省應有可觀測的實際採用、少做的探索或較低返工證據，不以 promotion 成功直接推導效益。

第一輪樣本用來找出值得改善的環節，長期仍依 G4 原定條件檢視持續可比成果、誤攔／誤放、跨 Consumer 移轉，以及非框架作者無 Owner 協助能否獨立使用並取得相似效益。產品驗收及 Framework 證據責任的具體分工見 #426 Section I。**不新增 Issue、Slice、ledger、驗證器引擎或實驗，不改 canonical PLAN、Gate 3、G4 採認條件或既有執行／合併授權。** 本次只記錄 Owner 已確認的方向；治理淨效益仍待實測。


## 2026-12-04｜匿名 Consumer 後續觀察：共通 Flow 的實際採用與全角色成本

**OWNER DIRECTION CONFIRMED / OBSERVATION ONLY / PASSIVE BASELINE / NO NEW IMPLEMENTATION OR EXECUTION AUTHORITY。** Owner 確認改善對象是 Framework 提供的共通工作流程，不是要求單一 Consumer 自行開發另一套治理流程。沿用既有 I334-0～3、D334-S6、#342 自然觀察及 G4-S1／S2；不新增成本帳、實驗或 Slice。

### 新的自然工作觀察（匿名，非受控 A/B）

Consumer 回報 Framework pin 為 `1d545ccc`，一批七個 Slice 使用六個 T2 實作及一個 T3 審查，已有依賴驅動平行派工的正向成果。回報使用 dry-run 參考後由主會話顯式派工；T0 wrapper、標準 Task Packet、正式 test receipt 及自動 Memory 交接的實際採用未充分證明。原生工具命令本身的確定性執行不等於已從 LLM 多輪組織中移除成本；高風險工程與獨立審查的必要工作不算浪費。

| 回報聚合用量 | 約數 |
|---|---:|
| Input | 40.95M |
| Cached Input（若為 Input 子集） | 38.03M |
| Uncached Input | 2.92M |
| Output | 358K |
| Cached 比例 | 92.9% |
| 回報歸因於主會話之 uncached Input | 1.90M（約 65.1% 的 uncached Input） |

以上為四捨五入畫面與 Consumer 自述的聚合數字，未獨立讀回原始逐次 usage、完整角色／scope、effort、帳單、cache read/write 口徑，無法精確分配至個別 Slice 或計算美元／AIU／ROI。主會話橫跨多批工作，需核對觀測視窗，不把累積快照自動視為單批增量，也不與此前 14.7M／24.36M 樣本直接加總。非快取占比不是實際費用占比；模型分級、快取及 token 數不能取代端到端成本及品質驗收。

### 補強既有驗收（Framework 共用，不做 Consumer 專屬流程）

1. 依工作階段對帳既有 Router／Dispatcher／Task Packet／native carrier 採用，優先確認設定、觸發、介面及規則 delivery，區分已覆蓋、未採用、介面缺口、平台限制、必要工程工作及 UNKNOWN。
2. 固定而可安全批次處理的前置準備、工具執行、結果解析／證據整理交由既有 T0／Runtime；有足夠收益的有界語意任務交合格 T1。衡量節省的模型輪次、重複 Context、派工／啟動／等待及返工成本，不把所有工具失敗或 review 修正算成浪費，不強迫固定 T1 比例。
3. 主 Agent 與所有子 Agent、Reviewer、失敗／重試、T0 的成本須在同一 work item 口徑歸因；關鍵完整 log 依既有保存規則留存，模型只按需取得有界摘要，保持真正退出碼及可追溯證據。Context reset／Checkpoint 依壓力與可信交接決定，不強制每個 Wave 換 Session 或新增 Wave Barrier。
4. 重用既有 I334-2/3 至多 1～2 個可回退候選與同一品質／安全 oracle，評估 Framework 共通流程是否在不同適用 Repo／Agent 減少重複操作、人為提醒、同因重試、全角色用量及人工救援，而不降低工程品質或破壞授權。正式成本比較固定任務、base、模型／工具可用性、權限與預算；不可比資料只列觀察，沒有收益可拒絕候選。

共通 Flow 主線與安裝由 #376，實際路由由 #401，可靠性剩餘缺口由 #426。依 Owner 確認先完成適用 Hook，後續 Memory／Agent／T0／MD 依原授權與證據逐步改善；正式成本效益驗收遵循既有 #334 開啟條件，#426 啟動前置不變。此節不改 PLAN、G4 採認、Gate 3、既有授權或啟動新 Consumer、付費實驗、實作、push、merge；不公開原始用量檔、公司／產品識別、私有路徑或安全發現。
````
