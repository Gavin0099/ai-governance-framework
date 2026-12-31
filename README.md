# AI Governance Framework

> **讓 AI coding agent 在授權範圍內工作、以證據驗收，並把可信工作狀態交給下一次 Session。**
> Contract-bound execution · Event-driven governance · Evidence-backed decisions

適用於需要可審核交付的 AI 輔助開發。目標不是增加流程，而是在安全、授權、品質與獨立審查不退化下，降低合格產品從開工到合併的完整成本與時間。

**版本**：1.3.0 candidate · Python 3.9+ · Git · [快速上手](#快速上手) · [完整架構與使用指南](docs/architecture-guide.zh-TW.md) · [English summary](#english-summary)

### 真實案例：英文單字計數

在 `english-vocab-trainer` [Issue #375 的 2026-11-23 實測](docs/status/g4-consumer-sample-001-english-vocab-trainer-issue375-2026-11-23.md)，Agent 修正了 `red-hat` 應算 1 個單字、而非 2 個的問題。

| 只看程式結果 | 治理紀錄額外揭露的事實 |
|---|---|
| 程式已修正、31 項測試通過 | 有本機 commit、測試結果及獨立審查證據；當時尚未正式合併 |
| Agent 已留下工作紀錄 | 原生 Hook 未執行、缺 Session 身分，Agent 拒絕補造結案；正式結案仍未完成 |

這次產品工作沒有通過完整交付驗收。後續在獨立 clone、人工確認 Hook 信任後，[另一筆原生生命週期測試](docs/status/codex-native-ab-lifecycle-verification-english-vocab-trainer-2026-11-23.md)才驗證結案與下一個 Session 交接。兩筆證據分開，不是有／無治理的對照效能實驗。

## 運作方式

![四步治理流程：Hook 觸發、任務與規則檢查、工程實作與留證、驗證與決策](docs/images/workflow-overview.svg)

1. **Hook 觸發**：從已接線的平台事件取得工作階段與專案身分。
2. **檢查與派工**：載入規則和經驗證的記憶，界定任務範圍，選擇模型或 T0 工具。
3. **實作與留證**：Agent 處理工程工作，程式保留差異、測試與工具結果。
4. **驗證與決策**：Validator 與獨立審查核對證據；已接線且具阻擋能力的 gate 可放行或暫停。正式交付仍須符合授權條件；工作階段可另行結案或交接。

進一步了解 [完整五層架構圖、16 個模組與 Session Closeout 流程](docs/architecture-guide.zh-TW.md#full-architecture)。

**最新能力狀態（2026-12-23 快照）**：[彩色架構圖 SVG](docs/images/architecture-status-2026-12-23.svg) · [互動版 HTML（下載後離線開啟）](docs/architecture-status-2026-12-23.html)。圖中 G3／G4 為工程收斂候選狀態，不代表正式 Gate 通過。

## 快速上手

準備 Python 3.9+、Git 和有初始 commit、已設定正確 origin 的可寫入測試 repo。以下以獨立 clone 為例，先不要使用 linked worktree。核心以標準函式庫為主；部分 Hook 檢查與外部 Contract 需要 PyYAML 或領域工具（[相依與 Python 設定](docs/architecture-guide.zh-TW.md#hook-python)）。請先閱讀 [導入模式](docs/ADOPTION_MODEL.md)，確認屬於可修改且有意接入 runtime 的自有 repo；copy-based consumer 屬 audit-only。

### 1. 導入 Framework

在目標 repo 根目錄執行。以下使用 repo-owned Git submodule；已有 framework checkout 時使用既有正確路徑。Windows 請先看 [長路徑設定](docs/INTEGRATION_GUIDE.md)。

```bash
git submodule add https://github.com/Gavin0099/ai-governance-framework.git additional/ai-governance-framework
git submodule update --init --recursive

python additional/ai-governance-framework/governance_tools/adopt_governance.py --target . --framework-root additional/ai-governance-framework --dry-run
```

確認預覽及授權後再執行正式導入：

```bash
python additional/ai-governance-framework/governance_tools/adopt_governance.py --target . --framework-root additional/ai-governance-framework
```

正式導入會建立治理骨架並更新部分 baseline、payload config 與 contract；不會自動安裝 Git hooks。請先看[覆寫保護與導入細節](docs/architecture-guide.zh-TW.md#consumer-adoption)，並檢查 diff。

### 2. 安裝 Hook

Git Hook 與 AI 平台的生命週期 Hook 是不同接線。先從目標 repo 根目錄預覽 Git Hook 安裝：

```bash
python additional/ai-governance-framework/governance_tools/hook_installer.py --repo . --framework-root additional/ai-governance-framework --hooks-only --dry-run
```

確認沒有衝突、已完成必要備份且同意修改後，執行：

```bash
python additional/ai-governance-framework/governance_tools/hook_installer.py --repo . --framework-root additional/ai-governance-framework --hooks-only
```

AI 平台以 Codex 為例：切換到 framework checkout 後，先 `verify` 檢查 SessionStart / Stop 設定。

```bash
cd additional/ai-governance-framework
python -m governance_tools.manage_agent_closeout --project-root ../.. --format json verify --agent codex
```

需要安裝時，核對設定與自訂 Hook 無衝突後才執行 `install`；再執行上方 `verify`。若工具回報 blocked，先人工處理衝突，不強制覆寫。

```bash
python -m governance_tools.manage_agent_closeout --project-root ../.. --format json install --agent codex
python -m governance_tools.manage_agent_closeout --project-root ../.. --format json verify --agent codex
```

平台信任由使用者在原生介面確認（例如支援 `/hooks` 的 Codex CLI），安裝器不代替信任決策。Claude Code、Copilot、Gemini CLI、Antigravity 等入口與限制請見 [Hook Coverage Model](docs/hook-coverage-model.md)。

### 3. 確認真的有跑

從上一步的 framework 目錄回到目標 repo，記下根目錄與 HEAD：

```bash
cd ../..
git rev-parse --show-toplevel
git rev-parse HEAD
```

在這個 repo 開啟 Codex，確認專案與 Hook 信任，再開一個全新 Session，輸入 **「只回覆 OK，不要修改專案檔案或呼叫工具。」**（Hook 本身仍可能自動寫入治理紀錄）。

回到同一個 repo 的終端機，將下方 `ACTUAL_SESSION_ID` 替換成本次 Codex 原生事件或 transcript 的 Session ID，不要只取舊 marker 的值：

```bash
python -m json.tool "artifacts/runtime/sessions/ACTUAL_SESSION_ID/session-envelope.json"
```

確認 `session_id` 對應本次原生 Session、`provider` 為 `codex`、`repo_binding.consumer_root` 對應上方 repo 根目錄、`repo_head_before` 與 `started_at` 對應本次啟動。缺檔、身分不符或缺少實際事件證據，都不能宣稱 Hook 已執行。這個 OK 測試只用於驗證 SessionStart，不是正式結案測試。

> **Linked worktree 注意：** 在 `codex-cli 0.171.0-alpha.13` 的[歷史實測（P4/P6）](docs/status/g4-consumer-sample-001-english-vocab-trainer-issue375-2026-11-23.md)中，Codex 從主 checkout 讀取 Hook 設定；不要把主 checkout 的紀錄當作目前 worktree 生效的證據。首次驗收建議使用獨立 clone。

參考 [Codex 原生 A→B 驗收紀錄](docs/status/codex-native-ab-lifecycle-verification-english-vocab-trainer-2026-11-23.md)（獨立 clone 的基礎建設實測，不代表目前所有版本均已驗收）。

只想先試 Framework、不導入產品 repo？走[獨立 clone 的 smoke test](docs/architecture-guide.zh-TW.md#framework-smoke)。已有導入？走[受治理的 F-7 更新與狀態查詢](docs/architecture-guide.zh-TW.md#f7-update)。

## 核心功能

- **Hooks / Adapters**：將治理程序接入 Agent 原生事件（依平台接線）。[Runtime Hooks](runtime_hooks/README.md)；CI 與本機共用同一個 runtime 檢查入口 [`scripts/run-runtime-governance.sh`](scripts/run-runtime-governance.sh)。
- **Authority / Domain Contract**：選擇規則、授權來源與領域驗證條件。[治理入口](GOVERNANCE_ENTRY.md)
- **Task Contract / Task Packet**：明確定義工作範圍、分工與完成條件。[Task Packet](.agent/templates/task_packet.md)
- **Memory Delivery / Memory Pipeline**：提供有界可信上下文，保存交接及審查後的知識。[Memory Pipeline](memory_pipeline/README.md)
- **Model Select / T0**：依工作能力需求路由模型或確定性工具。[Model Routing](.agent/model-routing.md)
- **Orchestrator / Agent Host（實驗中）**：協調任務、子代理與依賴；部分路徑已有工具，完整原生派工尚未驗收。[Orchestrator](.agent/roles/orchestrator.md) · [能力索引](PLAN.md#current-capability)
- **Evidence / Validator / Review**：核對實際產物與完成宣稱，區分提示與阻擋。[Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md)
- **Owner Gate / Closeout**：保留版本綁定授權、交付證據、結案或可信交接。[交付與結案](docs/architecture-guide.zh-TW.md#delivery-closeout)
- **CodeBurn / Metrics**：觀測用量、成本與實際執行證據。[CodeBurn](codeburn/)
- **Adoption / F-7 / Fleet**：依 repo 類別管理導入、版本核對與多庫證據。[導入模式](docs/ADOPTION_MODEL.md)

## Development Roadmap

以下為對外開發方向，不是正式 Gate 判定。實際驗證範圍見 [Current Capability](PLAN.md#current-capability)。

| Stage | Status | Focus |
|---|---|---|
| Foundation | Implemented · partially verified | 契約、原生事件接線、驗證器、證據、Owner 控制與記憶基礎；[能力索引](PLAN.md#current-capability) |
| Reliable execution | In development | 有界派工、多代理協作、正式返工、可信交接與持續執行；[能力索引](PLAN.md#current-capability) |
| Measured outcomes | Planned / evidence pending | 真實 Consumer 可重複採用、完整成本與時間對照；安全與品質不退化 |
| Continuous learning | Long-term vision | 經驗與技能的可信晉升及遷移；依原研究契約驗證 |

## 本框架不保證的事

這是有明確邊界的工程治理與稽核框架，**不是 security boundary**。

- 不保證 AI 語義正確、production safety，或能防止蓄意繞過工具鏈。
- 安裝、Hook 注入、路由提示、測試通過或收據存在，不等於已驗證 enforcement、實際採用模型或完整治理。
- Advisory、Observation 與阻擋能力分開；不同平台、版本和 Consumer 不能互相代替驗收。
- 不自動授予 Commit、Push、Merge、Release 或其他高風險操作權限；正式合併依適用 [Owner Gate](governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md)。
- 不將候選記憶視為已採納知識，也不宣稱已達成整體交付效率倍數。

完整限制、能力分類與未驗證項目：[架構與使用指南](docs/architecture-guide.zh-TW.md#能力與驗證邊界)、[PLAN — Current Capability](PLAN.md#current-capability)。

## 文件索引

| 我想了解 | 文件 |
|---|---|
| 完整架構圖、16 個模組、Session Closeout | [架構與使用指南](docs/architecture-guide.zh-TW.md) |
| 導入、安裝及常見問題 | [Integration Guide](docs/INTEGRATION_GUIDE.md) · [Hook Coverage](docs/hook-coverage-model.md) |
| 日常工具與 Framework 更新 | [Tools](governance_tools/README.md) · [F-7](governance/F7_FULL_UPDATE.md) |
| 自訂領域契約 | [Examples](examples/) |
| 權威來源、證據與審查規則 | [Governance Entry](GOVERNANCE_ENTRY.md) · [Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md) |
| 最新能力、限制與版本紀錄 | [PLAN](PLAN.md) · [CHANGELOG](CHANGELOG.md) · [v1.3.0 candidate](docs/releases/v1.3.0.md) |

## 貢獻與授權

歡迎 PR，請先閱讀 [CONTRIBUTING.md](CONTRIBUTING.md)。README 是導覽，不是新的治理權威或操作授權。授權條款見 [LICENSE](LICENSE)。

## English Summary

**AI Governance Framework** connects coding-agent lifecycle events to task contracts, bounded context, model/tool routing, artifact-backed checks, independent review, owner-controlled delivery and eligible closeout. Its goal is lower end-to-end delivery cost and time without weakening safety, authority, quality or independent review.

Start with the [Integration Guide](docs/INTEGRATION_GUIDE.md), then inspect [Hook Coverage](docs/hook-coverage-model.md) and actual session evidence. The [architecture guide](docs/architecture-guide.zh-TW.md) contains the full bilingual diagrams and module descriptions.

This is an audit framework, not a security boundary. Enforcement is limited to the actual wired and verified scope; setup, observations and test results alone do not prove it. See the [Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md) for precise claim boundaries.
