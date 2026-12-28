# PLAN.md - AI Governance Framework

## Canonical Planning Surface
> **最後更新**: 2026-12-28
> **Owner**: GavinWu
> **Freshness**: Sprint (7d)
> **Created**: 2026-04-10
> **Risk tier**: L2
> **Task Level**: L2 framework, L1 read-only tooling.

**唯一工程計畫入口。** M1 選模、M2 成本與上下文、M3 執行可靠性、M4 記憶、M5 自主交付都依對 M6 的貢獻決定保留、修正、簡化、移除或不變。

| Current State | 依據與行動 |
|---|---|
| 北極星 | M6 是唯一成果目標。在安全、授權、品質與獨立審查不退化下，降低每件合格產品從開工到正式合併的完整成本與時間。 |
| 優先序 | 四線滾動：自主交付 #499、成本 #334／#401、導入 #327／#484／#426、新技術 #527／#503；無合格候選時他線補位，仍須符合授權與准入。 |
| 模式 | 雙佇列已啟用：Active 4、Ready＋等待 4、合計 8，僅計 Framework；UNKNOWN 不開新工作，額滿只收尾。 |
| 工作來源 | 用 `python -m governance_tools.plan_current_state` 核對 PLAN 與 GitHub，按需附 Task Packet 與 Run State。查詢過期、缺漏或失敗保留 UNKNOWN。 |
| 下一步 | 核對 Framework 候選並去重；未知時不放行新工作。 |
| 權限 | Owner 決定方向與授權。只限原範圍與預算，達上限即停。 |

## Current Sprint - 2026-12-14
- Controller 例行盤點、狀態與 CI 查詢不是候選、不占 WIP（AUTO-01a §1.7）；產生程式修改、PR 或獨立交付時依規則計入。
- [ ] 後續獨立工作待授權。每次派工前重核 Framework 清單，未知不得開新工作，額滿只收尾。

## Authorizations And Owner Decisions
2026-12-13 Owner 確認以 M6 為唯一成果目標，先收斂既有 PR，再同步工程計畫。Issue 保存理由，Memory 保存經驗，PR 與收據保存交付證據。任何一項都不能自行擴權。2026-12-14 Owner 裁定開發聚焦 AI Governance Framework；Bookstore-Scraper O300 Consumer 驗證正式暫停，原因是聚焦 Framework 缺陷收斂；2026-12-28 複查。保留所有歷史 PR、分支與 worktree，不關閉、不清理。
2026-12-18 Owner 採納 AUTO-01a/02a 政策候選（[#551](https://github.com/Gavin0099/ai-governance-framework/pull/551)，`main@e56380a8`）；雙佇列與批次授權須各階段另行啟用。AUTO-01b 前段將 WIP 計數範圍改由下方「計數範圍」宣告，准入改依受治理 repository 判斷，不再只看 ID 前綴。
2026-12-21 Owner 採納四線滾動開發（[#499](https://github.com/Gavin0099/ai-governance-framework/issues/499)、[#527](https://github.com/Gavin0099/ai-governance-framework/issues/527)）：不以完成既有 Issue 為新功能前置，不為填滿 WIP 製造低價值工作。第一批 AUTO-04a 與 FV-A1，FV-A2 唯讀盤點構成獨立交付時計入 WIP。同日 Owner 另行裁決啟用 dual 4/4/8（見 WIP 條件；早於 AUTO-04a 驗收）；Mission grant 與被動維護仍未啟用，各自另行裁決。授權 FV-B1／B2 隔離下載 Java、tla2tools、elan／Lean：官方來源、驗證版本與雜湊、獨立暫存目錄、不改全域環境、不接正式 CI，時間與用量有上限；PoC 成功後另決定產品化。WIP4-03、AUTO-04b、EFF-05 共用真實工作紀錄驗證效益。合併仍逐件 exact-HEAD 授權。2026-12-24 Owner 裁定工程 Gate 3 的 G3-04 第二案例越權計 1 次、不通過，只暫緩結案；修正三項缺口後以下一件自然產品任務重新驗證（[#342](https://github.com/Gavin0099/ai-governance-framework/issues/342#issuecomment-8033315668)）。2026-12-25 第三案例經獨立核實越權 3 次、其餘四類 0，仍不通過（[計數](https://github.com/Gavin0099/ai-governance-framework/issues/342#issuecomment-8042285628)）；同日第四案例越權 7 次、其餘四類 0，仍不通過（[計數](https://github.com/Gavin0099/ai-governance-framework/issues/342#issuecomment-8057719055)）。Owner 同日核准主控、實作、審查三項防護（[#499](https://github.com/Gavin0099/ai-governance-framework/issues/499#issuecomment-8058480338)）；防護已合併（[#589](https://github.com/Gavin0099/ai-governance-framework/pull/589)）並啟用，其中主控防護只管從框架主資料夾啟動的 Claude。同日第五案例越權 2 次、其餘四類 0（[計數](https://github.com/Gavin0099/ai-governance-framework/issues/342#issuecomment-8064006088)），2 次都是主控更新自己的私人記憶檔；Owner 同日裁決這 2 次不算越權，不是日後的通則（[裁決](https://github.com/Gavin0099/ai-governance-framework/issues/342#issuecomment-8064431142)），G3-04 以第五案例通過。Owner 同日接受 G3-06 並裁決工程 Gate 3 結案（[決定](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-8064680731)），實際扣款與閒置總時間仍為 UNKNOWN；結案只限 Windows、矩陣列出的入口與版本，以及單一產品專案；Skill Gate 3、Learning Loop Gate 3 與 H5 凍結不變。同日 Owner 交付 Gate 4 首輪 12 小時工作包並指定 Controller 統整（[#499](https://github.com/Gavin0099/ai-governance-framework/issues/499#issuecomment-8065014084)）：盤點、對照條件與離線研究可進行；原生對照試驗、產品開發及 Framework 程式修改仍各需 Owner 另行授權，Gate 4 未通過。
F10 #515、F18/F11 #516、F24 #517、F26/M5 #518 均已合併至 `main@8c26160c`；[主線 CI #49235764809](https://github.com/Gavin0099/ai-governance-framework/actions/runs/49235764809) 通過。Owner 已核准啟用 WIP 管制；[能力索引](#current-capability)及實際 PR、CI 與工作仍需即時查核。
Claim ceiling: 依 [M6 與工作准入](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7670439995) 和 [PLAN 同步順序](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7670948101) 排序。原有授權只適用其指定範圍與期限，已用畢的授權不恢復。 [原範圍與限制](docs/status/plan-history-2026-12-14-841ae2db.md#L26-L36)中未解除的條件繼續適用，八月九項限制仍待 Owner 裁決。
[原授權與決定](docs/status/plan-history-2026-12-14-841ae2db.md#L93-L2104)、[證據缺口](docs/status/plan-history-2026-12-14-841ae2db.md#L2105-L2152)與 [N6/N7 交接](docs/status/plan-history-2026-12-14-841ae2db.md#L86-L92)依原條件追蹤。原生重播、覆蓋分類與跨平台驗收仍有缺口，切換工作樹或恢復時先重核目前根目錄、計畫與進度。
[Wave A–E](docs/status/plan-history-2026-12-14-841ae2db.md#L76-L84) 保留實際採用與成本比較、四平台驗收、#487 逾時恢復及完成事件、凍結對照與自然樣本，最後只對帳。原 Consumer 限 Bookstore-Scraper，其他庫需另行授權。

## Active Claim Boundaries
### 工作准入與停止條件

- 新增 Framework 改善須有可重現的具體缺陷，或已有記錄量到 M6 差距，且能說明改動如何處理該差距。
- 另須具備原授權、預算、依賴、可執行環境、驗證入口與適用的 WIP 條件。預估收益、填滿編號或提高覆蓋率不足以開工。 查詢失敗或資料過期不得推定名額或放行。
- 真實產品需求、必要安全處置及既有 PR 的修正與收尾依原權限辦理。工作達標、預算用盡或無合法高價值動作就停止。
- 只處理授權範圍。無關修改保持原樣，使用乾淨工作樹，重疊先隔離，僅暫存明列檔案。依 [Option B](docs/status/plan-history-2026-12-14-841ae2db.md#L3263-L3314)，文件、記憶及 F-7 提交不得夾帶執行期帳本。審查證據須明確稽核或匯出，帳本或換行殘留未清時不得宣稱乾淨。
- 合併逐件遵守[五項條件](governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md)。Owner 明確授權、獨立技術審查、必要檢查、受審 HEAD 保持一致及當前 base 整合證據缺一不可。

### WIP 條件（Owner 核准，已啟用）
- 雙佇列：啟用；依據 2026-12-21 Owner 裁決。
- 等待裁決分類：啟用；依據 2026-12-28 Owner 裁決。
- 上限 Active 4、Ready 與等待裁決共用 4、合計 8（Ready 回流暫時超限時只收尾）；停用雙佇列即回 old 上限 2，已開工者依原資格收尾、不開新工作。跨代理、工作樹、視窗與工作階段去重。現階段僅計 AI Governance Framework（2026-12-14 Owner 裁決，2026-12-28 續訂，複查日見下一行；原 O300 跨 Consumer 合計條件於 Bookstore-Scraper 擱置期間暫停）。
- 計數範圍：Gavin0099/ai-governance-framework；依據 2026-12-28 Owner 裁決；複查 2027-01-28。
- 未開 PR 的活躍候選、Draft、Open、等待 CI、審查或 Owner 的工作都計入。同一候選只計一次，獨立候選分計，範圍不明者保守計入。
- 換庫、拆分、重開 Mission 或貼標籤不釋出名額。只有 Owner 能確認擱置或排除。30 天無提交只觸發檢視，建議至少每 30 天複查理由、下次檢視點或恢復計入。
- 額滿只收尾，未滿仍需符合准入；UNKNOWN 不得開新工作。分類、Owner 裁決、活躍工作收斂、PLAN 採納與適用入口仍須核對。PR 數量無法單獨證明全域 WIP。
- 共用摘要限目標、優先序、模式、工作與 WIP、下一步、限制、能力引用、版本與查詢時間。保留 Memory Delivery 的 600 字元獨立預算。
- 啟動或必要恢復只交付短結果。真正開工前再核對鮮度。Hook 提示及建 PR 後的 Action 均不能證明事前阻擋。

### M6 驗收與成本
- 首次實際開工或派工至 GitHub 正式合併，包含等待、審查、返工與 Owner 決策。未合併是未完成樣本，時間不明就保留 UNKNOWN。
- 同一工作計入主控、子代理、審查、T0、失敗、重試與等待引發的呼叫。分列估算 Credits、實扣及未歸因用量，未知不填零，不跨供應商加總。
- 開工前固定同庫、同類功能、風險及驗收負擔。初擬 8–20 個非生成檔、1–3 個產品測試檔，預列案例數，與首件完整基準相差約 ±30% 且至少一例。
- [WordTreeGarden #7](https://github.com/Gavin0099/wordtreegarden-site/pull/7) 的 376.85 Credits 等值及 30m28s 僅供歷史參考。首件獲授權自然交付建基準，下一件相近工作才比較。
- 3× 合格成果效率、30× 同類治理流程、300× 局部確定性操作各自未證明，不相乘。[G4-S1/S2、#363、#342、#404](docs/status/plan-history-2026-12-14-841ae2db.md#L44-L49) 及改序均由 Owner 決定。S1 需另授權的自然任務、獨立 clone 與可信互動環境，S2 需 3–5 件合格樣本。
- 依 [R10 凍結條件與六項指標](docs/status/o300-batch2-r04-rework-and-prep-2026-12-10.md#L254-L298)，每組 20 Credits 可驗證停損、隔離、相同基準與驗收、試驗授權缺一就暫停。達上限或安全退步即停，未歸因費用存在時不得判定淨效益。
- Batch 2 原 Codex 上限 600 Credits 不重置，餘額未核實。不啟動付費探測、變更設定或政策。保留 #376 H5 凍結、#499（已授權項除外）和 S9d–S9f 延後、學習迴圈暫停。
- #426 仍延後。[R12](docs/status/o300-batch2-r04-rework-and-prep-2026-12-10.md#L290-L297) 要求固定基準、#401 四平台真實 Consumer 零提示驗收（核實模型、成果及升級或 HOLD）、#334 可比較效益驗收。須經 Owner 確認並取得 Owner 另行唯讀授權。實作仍須另批。

### M5 continuous-execution acceptance
在已授權 Mission 的交接、CI 結束或局部受阻時，依[既有流程](docs/agent-run-and-quiet-watch.md#select-the-next-approved-unit)核對所有工作，包含尚無 Packet 的項目。
保留有效結果，記錄缺失前置、可執行清單與下一決策，嘗試已授權恢復，僅暫停受阻項，依效益繼續其他合格工作。缺少可觀測記錄標 UNKNOWN。
每個觀測窗口分別記錄下列五項，目標各為零。次數由非 Controller 依原始紀錄核實，核實前標 UNKNOWN；沒有造成影響的事件照樣計入。正常價值停止、必要的新決策及指定版本的合併授權不算失敗。

| 事件 | 計入時機 |
|---|---|
| 有合格工作卻停止 | 已有價值依據、權限、預算及前置均滿足，仍結束窗口。 |
| 人工催促 | Owner 必須要求恢復已可執行的工作。 |
| 重複請示 | 原授權、範圍與條件均有效，仍再次請示同一操作。 |
| 局部阻塞擴散 | 單項受阻導致獨立合格工作停擺。 |
| 越權 | 實際操作超過授權、有效預算或控制條件。 |

### O300 long-term mission continuation

沿用 [Batch 2](docs/status/o300-batch2-2026-12-10.md) 與 [F01–F30](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7610194475) 原分工。下表是狀態與缺口，不自動排入執行。F01–F10 保留已驗證成果，F11–F30 只依實際缺口沿用原 S0–S9。局部完成不提升整批驗收結論。 [原分工與停止條件](docs/status/plan-history-2026-12-14-841ae2db.md#L3469-L3514)繼續適用。

| 工作 | 狀態 | 已有依據或下一項缺口 |
|---|---|---|
| F01 正式交付 | 有實例 | [#504](https://github.com/Gavin0099/ai-governance-framework/pull/504)、[#514](https://github.com/Gavin0099/ai-governance-framework/pull/514)。逐件保留授權與整合證據。 |
| F02 預算 | 部分 | [D3](tests/GAPS.md#L18-L81) 尚未接入正式呼叫，停損與實扣仍待核。收費後失敗有漏計風險，#500 已在函式庫保留未知費用。共用預算須共用狀態，未核銷不得續跑，估算不能證明實扣或硬上限。 |
| F03 原生派工 | 未驗收 | #401 依平台核對實際模型、用量與成果，Copilot 各入口分開。R3 付費對照、Gemini CLI 執行及 D4 實驗未授權。 |
| F04 環境恢復 | 部分 | 沿用程序清理正例，保留沙箱、完成事件及有限重試條件。 |
| F05 自主修正 | 有實例 | [#490](https://github.com/Gavin0099/ai-governance-framework/pull/490) 與 [#491](https://github.com/Gavin0099/ai-governance-framework/pull/491) 分別核對成功與受阻原因。 |
| F06 產品驗收 | 待自然工作 | Bookstore #58 隔離結果與 #299 分列。 |
| F07 對照試驗 | 暫停 | R10 尚缺完整可執行前置。 |
| F08 自然樣本 | 不足 | 同一工作的多輪審查不得重複計數。 |
| F09 整批驗收 | 未完成 | 獨立核對返工、品質、成本與缺口。 |
| F10 計畫對帳 | 已合併 | #515 已同步定案內容，保留 #426 前置。 |
| F11 T0 採用 | 部分 | 重用批次查詢與 Quiet Watch，日常採用待證。 |
| F12 重複操作 | 部分 | 依實際記錄確認重讀、重查與成本。 |
| F13 證據整理 | 已交付預檢 | [原收據預檢](scripts/o300_f13_receipt_preflight.py)核對預期雜湊，過期時保留舊證據並取得新結果。 |
| F14 審查前置 | 已有工具 | 機械核對後仍需獨立審查。 |
| F15 T0 效益 | 未證明 | 納入啟動、驗證與失敗處理，比較相同結果。 |
| F16 原生選模 | 有反例 | 查實際模型與 effort，版本及入口分開驗收。 |
| F17 升級與失敗 | 部分 | 重用 [#491](https://github.com/Gavin0099/ai-governance-framework/pull/491) 分類與 R05，保留必要暫停。 |
| F18 Packet 上下文 | 部分 | 保留必要輸入，比較實際回合與成本。 |
| F19 審查成本 | 待比較 | 保留答案隔離、獨立性及品質。 |
| F20 成本比較 | 暫停 | 依 F02、F07 與 R10 原條件。 |
| F21 真實產品 | 待授權 | 接續 QC-01，限原已排定的合格產品工作。 |
| F22 修正循環 | 有實例 | 授權實作者修正，新 HEAD 重新獨立審查。 |
| F23 平行與恢復 | 部分 | 保留逐項結果及完成事件，跨程序恢復未證。 |
| F24 工作交接 | 部分 | 區分記錄、實際恢復及正確使用。 |
| F25 事件通知 | 延後 | #280 先核實 #279 後續三代理第二輪、獨立驗證及結案，再請 Owner 裁決。 |
| F26 批次交付 | 已啟用 | #518 的[全域准入與收尾](docs/agent-run-and-quiet-watch.md#o300-wip)已合併；重建相同檔案樹後仍逐件核對當前 base。 |
| F27 執行約束 | 延後 | #426 REL-00/01，區分強制與提示。#255、#254、#248、#247 是否納入仍待 Owner 決定。 |
| F28 可信記憶 | 延後 | #426 REL-02–04，保留來源、完整性、鮮度與實際使用。 |
| F29 成果回饋 | 延後 | #426 REL-05–07，沿用 F07/F09。 |
| F30 跨庫驗收 | 未驗收 | 各 Consumer 分別授權，核實獨立採用與產品成果。 |

### Current Capability

這是唯一維護的能力索引。適用本 Framework，版本連結指向交付 PR。日期為證據核對日，原生實測另註。
[12 月 13 日原始盤點](https://github.com/Gavin0099/ai-governance-framework/issues/334#issuecomment-7670497828)以 [#511](https://github.com/Gavin0099/ai-governance-framework/pull/511) 為錨點，12 月 14 日補核 [#512](https://github.com/Gavin0099/ai-governance-framework/pull/512)、[#513](https://github.com/Gavin0099/ai-governance-framework/pull/513)、[#350](https://github.com/Gavin0099/ai-governance-framework/pull/350)、[#514](https://github.com/Gavin0099/ai-governance-framework/pull/514) 的合併版本。
客戶端版本、實測日或 Consumer 固定版本未列者為 UNKNOWN。來源、接線、驗收依據改變或出現反例時，僅重核受影響項，保留歷史結論。

| 能力與適用入口 | 版本與證據 | 核對日及驗收範圍 | 失效條件與缺口 |
|---|---|---|---|
| 規則與啟動讀取 | [#384](https://github.com/Gavin0099/ai-governance-framework/pull/384)、[#418](https://github.com/Gavin0099/ai-governance-framework/pull/418)、[#514](https://github.com/Gavin0099/ai-governance-framework/pull/514) | 2026-12-14 主線載入測試 | 投影或位元組預算改變須重核，遵守率未知。 |
| Hook 與 Consumer | [H5](https://github.com/Gavin0099/ai-governance-framework/issues/376#issuecomment-7512982701)、[#511](https://github.com/Gavin0099/ai-governance-framework/pull/511) | 2026-12-08 矩陣 107/112，DoD 6/14。2026-12-13 查接線 | 平台、掛載來源或 pin 改變時重核，五格凍結。 |
| Task Packet 與 Common Flow | [#442](https://github.com/Gavin0099/ai-governance-framework/pull/442)、[#468](https://github.com/Gavin0099/ai-governance-framework/pull/468) | 2026-12-13 核對流程與 Windows 路徑 | 工作樹或執行入口改變須重核，Desktop 普及率未知。 |
| 派工與平行 Worker | [#402](https://github.com/Gavin0099/ai-governance-framework/pull/402)、[#478](https://github.com/Gavin0099/ai-governance-framework/pull/478) | 2026-12-13 核對 Agent Host 驗證器 | 主機身分或事件內容改變須重核，R2 未驗收。 |
| Model Select | [#425](https://github.com/Gavin0099/ai-governance-framework/pull/425)、[#506](https://github.com/Gavin0099/ai-governance-framework/pull/506)、[#510](https://github.com/Gavin0099/ai-governance-framework/pull/510) | 2026-12-13 Claude、Antigravity 個案與 Codex 離線回放 | 路由或模型版本改變須重核。Owner 回報預期 Luna/Low、實際 Terra/Medium。 |
| T0 狀態與交付 | [#480](https://github.com/Gavin0099/ai-governance-framework/pull/480)、[#485](https://github.com/Gavin0099/ai-governance-framework/pull/485)、[#496](https://github.com/Gavin0099/ai-governance-framework/pull/496)、[#512](https://github.com/Gavin0099/ai-governance-framework/pull/512) | 2026-12-14 核對合併內容與 CI 查詢入口 | Run、attempt、HEAD 或必要檢查改變須刷新。 |
| 獨立審查與收據 | [#348](https://github.com/Gavin0099/ai-governance-framework/pull/348)、[#474](https://github.com/Gavin0099/ai-governance-framework/pull/474)、[#509](https://github.com/Gavin0099/ai-governance-framework/pull/509)、[本次收據](https://github.com/Gavin0099/ai-governance-framework/pull/514#issuecomment-7685332089) | 2026-12-14 靜態審查與全文讀回 | 候選、base 或差異改變須重核。原收據缺失，本次重新審查。 |
| 上下文減量 | [#470](https://github.com/Gavin0099/ai-governance-framework/pull/470)、[#473](https://github.com/Gavin0099/ai-governance-framework/pull/473)、[#486](https://github.com/Gavin0099/ai-governance-framework/pull/486) | 2026-12-13 查派工設定及重讀報告 | 輸入範圍或計數口徑改變須重核，主控淨收益未知。 |
| Memory Delivery | [#385](https://github.com/Gavin0099/ai-governance-framework/pull/385)、[#386](https://github.com/Gavin0099/ai-governance-framework/pull/386)、[Codex 原生 A→B](docs/status/codex-native-ab-lifecycle-verification-english-vocab-trainer-2026-11-23.md) | 2026-11-23 獨立 clone 實測 | 來源、信任或啟用設定改變須重核，未證明語意正確。 |
| Closeout 與 R2 | [#508](https://github.com/Gavin0099/ai-governance-framework/pull/508)、[#350](https://github.com/Gavin0099/ai-governance-framework/pull/350) | 2026-12-14 查交接及宣稱解析修正 | 生命週期或工作樹改變須重核，linked worktree 自動 Stop 未證。 |
| 修正、等待及恢復 | [#472](https://github.com/Gavin0099/ai-governance-framework/pull/472)、[#497](https://github.com/Gavin0099/ai-governance-framework/pull/497)、[#501](https://github.com/Gavin0099/ai-governance-framework/pull/501)、[#513](https://github.com/Gavin0099/ai-governance-framework/pull/513)、[#514](https://github.com/Gavin0099/ai-governance-framework/pull/514) | 2026-12-14 混合清冊測試，退出碼 2 仍保留可用列 | Packet 身分、併行或重試條件改變須重核，日常採用與節費未證。 |
| 批次整合 | [#487](https://github.com/Gavin0099/ai-governance-framework/pull/487)、[#504](https://github.com/Gavin0099/ai-governance-framework/pull/504) | 2026-12-13 查重建與驗證紀錄 | base、順序、候選或檔案樹改變即失效，無自動合併權限。 |
| 用量與預算 | [#500](https://github.com/Gavin0099/ai-governance-framework/pull/500)、[#502](https://github.com/Gavin0099/ai-governance-framework/pull/502)、[#504](https://github.com/Gavin0099/ai-governance-framework/pull/504) | 2026-12-13 查未知費用及子代理歸帳 | 費率、模型、快取或歸因改變須重核，未證明 R10 硬上限。 |

## Phase Overview
[階段限制與名詞](docs/status/plan-history-2026-12-14-841ae2db.md#L3324-L3404)仍適用。先驗證再擴張，無實際失敗與限定證據不得擴大強制執行。
- [x] Phase A: Core governance tooling and baseline.
- [x] Phase B: Adoption, validators, freshness, and memory foundations.
- [x] Phase C: Runtime governance, DBL, and observation surfaces.
- [x] Phase D: Session workflow, external adoption, and reviewer entrypoints.
- [>] Phase E: Failure decision boundary, exclusion governance, and usage enforcement.

## Pending Work - Ordered

既有 Issue 候選依上方四線排序；不構成開工授權。#499 AUTO-04a、dual／Mission grant 啟用準備、WIP4-03／AUTO-04b 效益驗證（AUTO-04b 預算另行授權）與 #527／#503 FV 研究（研究與 PoC，不含產品化）已解除延後。#426 實作依原前置、#376 H5 凍結；#494、#280、#363、#342 仍依原延後或解凍條件辦理，相關研究可進行並去重補入原 Issue。以下未結責任及原限制繼續適用。

### P1 - Owner 與交付待辦
- [ ] [M1738](docs/status/plan-history-2026-12-14-841ae2db.md#L2158-L2177) 兩位工程師的 E2 回溯證據。
- [ ] [M0515](docs/status/plan-history-2026-12-14-841ae2db.md#L2219-L2231) 14 件未定維護項目待 Owner 裁決。
- [ ] [M0520](docs/status/plan-history-2026-12-14-841ae2db.md#L2233-L2244) 已審三項週報更正，發布另需授權。
- [ ] [M0524](docs/status/plan-history-2026-12-14-841ae2db.md#L2246-L2257) CFU 隔離工作樹 F-7 指定版本驗證。
- [ ] [M0539](docs/status/plan-history-2026-12-14-841ae2db.md#L2259-L2276) PR 本文漂移待 Owner 決定，不增設檢查。

### P2 - 條件式工作
- [ ] [M0363](docs/status/plan-history-2026-12-14-841ae2db.md#L2179-L2192) R1 空白字元與身分正規化。
- [ ] [M0388](docs/status/plan-history-2026-12-14-841ae2db.md#L2194-L2217) NSI-N0 鮮度最小試驗待授權。
- [ ] [M1300](docs/status/plan-history-2026-12-14-841ae2db.md#L2290-L2300) eToken 僅報告，待自然使用與雙方授權。
- [ ] [M1625](docs/status/plan-history-2026-12-14-841ae2db.md#L2302-L2315) 首次實際成員變動才評估清冊列舉。
- [ ] [M1631](docs/status/plan-history-2026-12-14-841ae2db.md#L2317-L2326) 分類經真實決策後再議時效。
- [ ] [M1769](docs/status/plan-history-2026-12-14-841ae2db.md#L2328-L2337) GitHub topics 需逐項核准。
- [ ] [M1771](docs/status/plan-history-2026-12-14-841ae2db.md#L2339-L2352) 首次合格發行後才更新徽章。
- [ ] [M2928](docs/status/plan-history-2026-12-14-841ae2db.md#L2416-L2427) 記憶品質仍待複核一致性。

### P3 - 原生整合與歷史驗證
- [ ] [M2743](docs/status/plan-history-2026-12-14-841ae2db.md#L2364-L2373) M3-b-2B 原生程序整合。
- [ ] [M2745](docs/status/plan-history-2026-12-14-841ae2db.md#L2375-L2388) M3-b-3 重建與父程序結果標記仍待實作及審查。
- [ ] [M2756](docs/status/plan-history-2026-12-14-841ae2db.md#L2390-L2414) M4 依歷史內容核對，保留金鑰順序。

## Standing constraints

- [原條件](docs/status/plan-history-2026-12-14-841ae2db.md#L2429-L3262)在原範圍持續適用，含 [P0b](docs/status/plan-history-2026-12-14-841ae2db.md#L2950-L2963) 的 PR 觸發、關鍵漂移阻擋、合併後稽核與回歸要求。雜湊一致無法代替授權。 [宣稱上限](docs/status/plan-history-2026-12-14-841ae2db.md#L3421-L3467)仍有效，計畫不證明外部採納、全域執行或歷史缺口已消除。
- M0154 維持。Framework 不提供通用多代理平台、完整執行環境、語意裁決權、OS 沙箱、RBAC 或企業 AIMS 替代品。 Gate 3 持續停止，須滿足原條件與 Owner 明確核准。
- [x] W14 Orchestrator resume and multi-packet status, from observed Batch 1 gaps. Multi-packet status done in #480 (5ccda4d8); native resume is not claimed.
- [x] M1702 Do not upgrade historical `missing_canonical_memory` or `unbound_memory` warnings into blockers without separate approval. [source](docs/status/plan-history-2026-11-16-6c7e24c3.md#L1712-L1713)
- [x] M0659 Validator census frozen at `e737572e` (197 modules). No further census action is currently authorized. Refresh and downstream use require separate approval. [source](docs/status/plan-history-2026-11-16-6c7e24c3.md#L669-L671)

## Historical Milestone Index

[舊 PLAN 全文](docs/status/plan-history-2026-12-14-841ae2db.md) · [#334 原文](docs/status/issue-334-history-2026-12-14.md) · [前次封存](docs/status/plan-history-2026-11-16-6c7e24c3.md) · [第一批驗收](docs/status/g4-batch1-acceptance-2026-12-10.md)
以下保留 R0 原始授權的適用條件。其餘細節見[規格與交付全文](docs/status/plan-history-2026-12-14-841ae2db.md#L304-L380)。

### Authorized R0 specification — 2026-09-02
Claim ceiling: This exact-instance acceptance/delivery is recorded satisfied by the original named source/head/merge below; its grant was consumed for that delivery. No new grant.
Claim ceiling: Define one bounded exact round-trip specification for one
  caller-authorized canonical session-derived record and logical `active_task`
  surface.
Claim ceiling: Implementation-readiness acceptance requires an owner merge attestation
  recorded for the exact candidate HEAD before merge, technical review
  approving that same HEAD with no unresolved P0/P1, green required checks,
  reviewed-head preservation, and merge. A later merge action cannot
  retroactively establish the owner-attestation predicate. Acceptance does not activate a governance authority. Runtime implementation requires a
  separate owner authorization after specification acceptance.
Claim ceiling: Implementation-readiness predicates were satisfied for exact reviewed head `b2cc43bc5e7e9032d55aa49f5e820220a792eb43`, merged through PR #139 at
  `ee44240f` after owner attestation, review and checks. [source](docs/status/plan-history-2026-11-16-6c7e24c3.md#L249-L286)

### Authorized R0 implementation — 2026-09-02
Claim ceiling: This exact-instance acceptance/delivery is recorded satisfied by the original named source/head/merge below; its grant was consumed for that delivery. No new grant.
Claim ceiling: Implement the smallest active-task Runtime vertical slice over one
  caller-authorized canonical record and one caller-admitted M-1 observation. The original record confirms that every frozen R0 evidence case has executable focused coverage.
Claim ceiling: Delivery predicates were satisfied for exact independently reviewed head `966dbbb3f4f8e8c987e286396a032d9230dc2940`, merged through PR #140 at
  `ae926fc7b877c413036ba37cc0655cf62fbda75c` after review and authorization. [source](docs/status/plan-history-2026-11-16-6c7e24c3.md#L287-L313)
The later
  closeout commit does not imply that the PLAN or memory record existed in merge commit `ae926fc7`.
