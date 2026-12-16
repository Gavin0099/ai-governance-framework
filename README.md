# AI Governance Framework

> **讓 AI coding agent 在授權範圍內工作、以證據驗收，並把可信工作狀態交給下一次 Session。**
> Contract-bound execution · Event-driven governance · Evidence-backed decisions

適用於需要可審核交付的 AI 輔助開發。目標不是增加流程，而是在安全、授權、品質與獨立審查不退化下，降低合格產品從開工到合併的完整成本與時間。

**版本**：1.3.0 candidate · Python 3.9+ · Git · [快速上手](#快速上手) · [完整架構與使用指南](docs/architecture-guide.zh-TW.md) · [English summary](#english-summary)

### 有沒有 Governance 的差別？

以「修正一個 bug，並準備提交 PR」為例（示意情境，不是效能測試）：

| 未接入治理流程 | 接入適用治理流程後 |
|---|---|
| Agent 自行判斷可修改範圍 | 依 Task Contract 界定範圍與驗收條件 |
| Agent 回報「測試通過、已完成」 | 保留 diff、測試與收據，由適用 Validator 和獨立審查核對 |
| 下一次 Session 重新找進度 | 依適用 Memory Delivery 提供經驗證的工作狀態 |

## 運作方式

![四步治理流程：Hook 觸發、任務與規則檢查、工程實作與留證、驗證與決策](docs/images/workflow-overview.svg)

1. **Hook 觸發**：從已接線的平台事件取得工作階段與專案身分。
2. **檢查與派工**：載入適用規則和可信記憶，界定任務範圍，選擇模型或 T0 工具。
3. **實作與留證**：Agent 處理工程工作，程式保留差異、測試與工具結果。
4. **驗證與決策**：適用 Validator 與獨立審查核對證據；有阻擋能力的 gate 決定放行或暫停。正式交付仍須符合授權條件；適用事件可另行結案或交接。

進一步了解 [完整五層架構圖、16 個模組與 Session Closeout 流程](docs/architecture-guide.zh-TW.md)。

## 快速上手

準備 Python 3.9+、Git 和可寫入的測試 repo。核心以標準函式庫為主；部分 Hook 檢查與外部 Contract 需要 PyYAML 或領域工具（[相依與 Python 設定](docs/architecture-guide.zh-TW.md)）。請先閱讀 [導入模式](docs/ADOPTION_MODEL.md)，確認屬於可修改且有意接入 runtime 的自有 repo；copy-based consumer 屬 audit-only。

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

正式導入會建立治理骨架並更新部分 baseline、payload config 與 contract；不會自動安裝 Git hooks。請先看[覆寫保護與導入細節](docs/architecture-guide.zh-TW.md)，並檢查 diff。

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
```

平台信任由使用者在原生介面確認（例如適用 Codex CLI 的 `/hooks`），安裝器不代替信任決策。Claude Code、Copilot、Gemini CLI、Antigravity 等入口與限制請見 [Hook Coverage Model](docs/hook-coverage-model.md)。

### 3. 確認真的有跑

回到目標 repo，啟動新的可信原生 Session，執行一個有界、非破壞性的測試任務，再核對該 Session 的實際產物：

- **配置**：上述 `verify` 確認正確接線；有設定不代表已載入或觸發。
- **事件**：以 Codex 為例，確認 `artifacts/runtime/sessions/<session_id>/session-envelope.json` 是本次原生 Session 建立，且 Session ID、repo/worktree 與實際事件一致。
- **結果**：若有適用驗證或正式結案，核對實際測試、同 Session 收據與完成標記；普通 Stop 不等於正式結案。

可參考 [Codex 原生 A→B 驗收紀錄](docs/status/codex-native-ab-lifecycle-verification-english-vocab-trainer-2026-11-23.md)（僅該環境的基礎建設實測）。沒有原生證據，就保留未驗證狀態。

只想先試 Framework、不導入產品 repo？走[獨立 clone 的 smoke test](docs/architecture-guide.zh-TW.md)。已有導入？走[受治理的 F-7 更新與狀態查詢](docs/architecture-guide.zh-TW.md)。

## 核心功能

- **Hooks / Adapters**：將適用治理程序接入 Agent 原生事件。[Runtime Hooks](runtime_hooks/README.md)
- **Authority / Domain Contract**：選擇規則、授權來源與領域驗證條件。[治理入口](GOVERNANCE_ENTRY.md)
- **Task Contract / Task Packet**：明確定義工作範圍、分工與完成條件。[Task Packet](.agent/templates/task_packet.md)
- **Memory Delivery / Memory Pipeline**：提供有界可信上下文，保存交接及審查後的知識。[Memory Pipeline](memory_pipeline/README.md)
- **Model Select / T0**：依工作能力需求路由模型或確定性工具。[Model Routing](.agent/model-routing.md)
- **Orchestrator / Agent Host**：協調任務、子代理、依賴與工作狀態。[Orchestrator](.agent/roles/orchestrator.md)
- **Evidence / Validator / Review**：核對實際產物與完成宣稱，區分提示與阻擋。[Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md)
- **Owner Gate / Closeout**：保留版本綁定授權、交付證據、結案或可信交接。[完整架構指南](docs/architecture-guide.zh-TW.md)
- **CodeBurn / Metrics**：觀測用量、成本與實際執行證據。[CodeBurn](codeburn/)
- **Adoption / F-7 / Fleet**：依 repo 類別管理導入、版本核對與多庫證據。[導入模式](docs/ADOPTION_MODEL.md)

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
