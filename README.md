# AI Governance Framework

> 讓 AI coding agent 的**邊界、證據、宣稱**可被審核——契約式執行、artifact 證據驗證、fail-closed 決策。

**Version 1.3.0 candidate** · Python 3.9+（核心 stdlib-only）· 3,200+ tests · Windows / Git Bash 驗證 · [English summary below](#english-summary)

目前版本的 release-facing 說明見
[`docs/releases/v1.3.0.md`](docs/releases/v1.3.0.md)。文件與 CI reader
就緒不等於 GitHub Release 或 tag 已發布；遠端發布狀態必須另外查證。

---

## 這個 repo 是做什麼的？

AI agent 會改你的程式、寫摘要、然後宣稱「任務完成」。這個 framework 的工作是回答三個問題：

1. **它做的事在授權範圍內嗎？**（Task Contract：allowed / forbidden scope）
2. **它說完成，證據撐得住嗎？**（Claim Ceiling：test pass ≠ system safe）
3. **這個 repo 的治理到底導入到什麼程度？**（導入狀態表：哪些防線有、哪些沒有）

它不是讓 AI 更聰明，而是讓 AI 的行為**可見、可審、可歸因**。

> **信任模型（必讀）**：這是 bounded prototype 與 audit framework，不是 security boundary。它在明確定義的 gate 上 fail-closed 並揭露 provenance，但不阻止蓄意繞過工具鏈的 agent。手工繞過會被標記為 `manual_update`（不完整更新），而不是被攔截。

## 為什麼需要它？

在真實 repo 裡，AI 輔助工程的常見失敗不是「寫錯 code」，而是：

- **範圍越界** — 改到需求以外的檔案
- **宣稱膨脹** — 「測試通過」被說成「系統安全」
- **證據不足摘要** — 文字漂亮但無 artifact 支撐
- **觀測 ≠ 治理** — 有 log 就被當成 gate pass
- **記憶污染** — 一次成功 session 被升級成永久知識
- **導入狀態不明** — repo 掛著治理檔案，但沒人知道哪些防線真的有效

## 核心功能

| 功能 | 說明 | Claim class |
|---|---|---|
| **Task Contract + Fail-Closed Gate** | 執行前定義 scope 與 required evidence；已接入 gate 的缺 scope / 缺證據情境會 fail-closed | Enforced for wired gates |
| **Claim Ceiling / Non-Claims** | 每份 closeout receipt 明列「這次結果**不代表**什麼」 | Enforced |
| **導入狀態表（中文）** | 每次更新後輸出「功能 / 狀態 / 這個功能是做什麼」表格：框架本體、hooks、validator、runtime、記憶工作流逐項標示 已可用 / 未導入 / 未驗證 | Report-only |
| **Lock 帳實一致性** | 比對 `framework.lock.json` 與實際 framework checkout，抓出「更新一半」的漂移 | Report-only |
| **F-7 受治理更新流** | submodule / external-contract repo 的受治理更新路徑；copy-based consumer 主要提供 audit / reporting boundary；自動從 `.gitmodules` 發現非標準路徑；手工 bump 標記為 `manual_update` | Advisory |
| **Domain Contract** | 每個領域一份契約：前置條件、禁止假設、證據分級、repo 專屬 validator（kernel-driver、PCIe Gen5、Verilog RTL、USB hub FW 等硬體域方向） | 依 contract |
| **Memory 治理** | canonical writer + authority guard；session 記憶不自動升級為長期知識 | Advisory + selective Enforced |
| **Fleet 治理** | 多 repo 掃描、7 訊號檢查、scope-normalized 成熟度分類 | Observation |
| **多 agent runtime hooks** | claude_code / codex / gemini adapter + dispatcher；session start/end、pre/post task 檢查 | 依 gate |

完整的能力成熟度與 claim class 對照表見 [`docs/REVIEWER_ENTRYPOINT.md`](docs/REVIEWER_ENTRYPOINT.md)。

Scope / allowed-forbidden 規則只有在 repo 實際接上對應 gate、validator 或 hook
時才可宣稱 enforced；沒有接線的規則仍是 reviewer-facing guidance，不是自動執行保證。

## 快速上手

### 前置需求

- Python 3.9+（框架核心零第三方依賴；`requirements.txt` 只為測試與 demo app）
- Git

### 路徑 A｜第一次接觸：驗證框架本身（2 分鐘）

```bash
git clone https://github.com/Gavin0099/ai-governance-framework.git
cd ai-governance-framework

# 治理 smoke test（不需安裝任何依賴）
python governance_tools/quickstart_smoke.py \
  --project-root . --plan PLAN.md \
  --contract examples/usb-hub-contract/contract.yaml \
  --format human

# 框架自我漂移檢查
python governance_tools/governance_drift_checker.py --repo . --framework-root .
```

看到 `[quickstart_smoke]` 輸出 `ok=True`、且漂移檢查輸出 `severity = ok`，就代表環境正常（兩個工具的成功欄位不同：smoke 看 `ok`，漂移檢查看 `severity`）。

框架共用的 runtime enforcement 入口是
[`scripts/run-runtime-governance.sh`](scripts/run-runtime-governance.sh)；CI 與本機應呼叫同一條路徑，避免各自維護不同的 runtime 檢查：

```bash
bash scripts/run-runtime-governance.sh --mode enforce
```

### 路徑 B｜導入到你的 repo

```bash
# 1. 先預覽不寫入（建議第一步）
python governance_tools/adopt_governance.py --target /path/to/your/repo --dry-run

# 2. 確認預覽結果後再執行 onboarding（建立 AGENTS.md、contract.yaml、baseline 與 memory 骨架；既有檔案例外詳見下方說明）
python governance_tools/adopt_governance.py --target /path/to/your/repo
```

> **衝突保護與 Hook 邊界**：`adopt_governance.py` 預設保留既有的 `AGENTS.md`、governance 規則／文件包、drift workflow 與 `memory/` 檔案不覆蓋，但正式執行會**刷新 `AGENTS.base.md`、重寫 `.governance/baseline.yaml` 與 `.governance-payload-config.yaml`，並在既有 `contract.yaml` 缺少必要引用時寫回修補**（`--dry-run` 不寫入任何檔案，並會明確預覽 `.governance-payload-config.yaml` 將建立或覆寫既有檔案）。此外，`adopt_governance.py` **不會自動安裝 Git hooks**；若需安裝本機 Git hooks，請另行使用 `governance_tools/hook_installer.py` 或 `scripts/install-hooks.sh`（兩入口共用覆寫保護：備份未納管 hook、升級可核對的標準／已宣告 composed hook，並**拒絕覆蓋**不符預期的含框架標記自訂 `pre-commit`／`pre-push`；拒絕前不寫入 identity config、hooks 或 Copilot 檔案；Shell `--dry-run` 不寫入檔案）。安裝檔案本身不等於在所有環境已驗證強制執行。

**導入前先分類**：consumer 角色決定 automation ceiling 與 evidence duty。見 [`docs/ADOPTION_MODEL.md`](docs/ADOPTION_MODEL.md)（submodule / F-7 / contract repo / copy-based audit-only）。最小起步包在 [`examples/starter-pack/`](examples/starter-pack/)。

在執行 Git 的環境中，將 `AI_GOVERNANCE_PYTHON` 指向已安裝 PyYAML 的虛擬環境。Bash 或 zsh 範例：

```bash
export AI_GOVERNANCE_PYTHON="/absolute/path/to/.venv/bin/python"
"$AI_GOVERNANCE_PYTHON" -c 'import yaml'
```

若由 IDE 提交，請讓 IDE 啟動的 Git 繼承這個變數。若 Python 缺少某項 advisory 所需的模組，
pre-commit 會列出該項檢查與缺少的模組。手動更新提示需要 PyYAML，記憶工作流可在缺少 PyYAML 時執行。

### 路徑 C｜更新與查看導入狀態（已導入的 repo）

```bash
# 查看目前導入狀態（dry-run，不改任何東西）
python -X utf8 governance_tools/f7_full_update.py \
  --repo /path/to/your/repo \
  --framework-root /path/to/ai-governance-framework \
  --format human
```

輸出會包含 `[human_readable_adoption_summary]` 中文表格：

```text
| 功能 | 狀態 | 這個功能是做什麼 |
| 框架本體（Framework checkout） | 已可用 | 提供 AI Governance 工具與規則來源… |
| 版本帳實一致性（Lock vs checkout consistency） | 不一致 | 比對 lock 的 adopted_commit 與本地 checkout… |
| 本機 commit/push 檢查（Git hooks） | 未導入 | 在本機 commit 或 push 前提示/檢查治理狀態… |
```

確認後加 `--apply` 執行實際更新。**規則**：final report 必須轉述這張表；只回報機器欄位或「F-7 completed」視為不完整更新回報。手工 `git checkout` submodule + 改 lock 的更新只能自我申報為 `manual_update`，不得宣稱 completed。

對 AI agent 說「幫我更新 AI Governance 到最新」時，agent 應走上述受治理路徑——詳見 [`governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md`](governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md)。

## 運作方式

每個 AI 任務經過一條治理生命週期：

```text
Pre Hook          →  載入授權來源 + 產生 task contract
Agent Execution   →  在 contract 邊界內執行
Post Hook         →  獨立 artifact 檢查 + claim ceiling
Decision Gate     →  PASS / FAIL / BLOCKED（預設 fail-closed）
Closeout Receipt  →  可審核收據，含明確 non-claims
Memory Check      →  依資格決定升級，不做自動學習
```

治理文件採分層權威模型：`governance/*.md` 的 frontmatter 由 runtime 機器讀取（authority filter），法典內文供人與 agent 閱讀；[`governance/AUTHORITY.md`](governance/AUTHORITY.md) 是 human-facing 註冊表。canonical > reference > derived，workspace 指引不得覆蓋 repo canonical。

## Hook 基礎建設與事件驅動治理

**Hook-first：完整建設、按需觸發。** Hook 是在 AI coding agent 的特定事件發生時，由平台自動呼叫的程式入口。它讓既有的 Memory、Model Select、Task Packet、T0 工具、Validator 與 Closeout 有機會在正確時機運作，不必完全依靠模型記得讀文件或執行固定步驟。

### 用工廠理解 AI Governance

如果把 AI 輔助開發想成一間工廠，各個元件的角色就容易理解：

| 元件 | 工廠中的比喻 | 實際責任 |
|---|---|---|
| **Hook** | 自動化產線 | 在適用的事件發生時，自動觸發既有治理功能。 |
| **Memory** | 工作紀錄與交接資料 | 保存可信的工作狀態、已完成事項與待處理問題。 |
| **Model Select** | 人力分配系統 | 依任務需求選擇適合的模型、推理深度或確定性工具。 |
| **Agent** | 工程師 | 理解需求、設計、實作、除錯與審查。 |
| **T0 Tools** | 自動化機器 | 由程式完成固定檢查、測試執行、結果解析與證據整理。 |
| **Markdown（MD）** | 工作手冊 | 定義工程慣例、架構原則、產品知識及必要治理規則。 |
| **Closeout** | 品管與交付 | 核對結果及證據、保存適用紀錄，並在條件滿足時完成結案或交接。 |

只有機器與工作手冊，不代表產線已經自動化。如果 Agent 仍需自己記得讀文件、找記憶、選模型與操作工具，即使框架已有相關能力，也可能產生重複 Context、工具呼叫及返工。Hook-first 的目標是把這些既有能力接到適當的事件，讓 AI 專注於真正需要語意判斷的工程問題。實際能節省多少 Token、時間與費用，仍須由可比較的驗收證據確認。

### 從 AI 自行處理到事件驅動治理

| 步驟 | 原本依賴 Agent 主動執行的方式 | 事件驅動的目標方式 |
|---|---|---|
| 1. 需求 | 使用者提出需求 | 使用者提出需求 |
| 2. 規則 | AI 自行閱讀治理 MD | SessionStart / Prompt 等適用事件提供必要規則與工作邊界。 |
| 3. 記憶 | AI 自行尋找 Memory | Memory Delivery 按需提供經驗證的工作狀態。 |
| 4. 選模 | AI 自行選擇模型 | 程式計算路由；由平台原生能力執行派工，提示與實際採用分開驗證。 |
| 5. 實作 | AI 自行組合、執行工具 | AI 專注工程實作；T0 工具處理確定性工作，適用 Hook 檢查操作。 |
| 6. 證據 | AI 自行整理測試與結果 | 工具與適用事件自動收集結果、錯誤與 Artifact Evidence。 |
| 7. 結案 | AI 自己記得結案 | 依平台生命週期及既有契約，執行正式 Closeout、Checkpoint 或可信交接。 |

此表對照的是設計方向，並非宣稱既有流程全部依賴手動操作，或目標流程已全面自動化。重點不是移除 Markdown 或強制所有 Hook 每次執行，而是減少依賴模型記憶與重複推論的固定程序。

### Hook 能力一覽

以下是四大 Agent 家族（Codex、Claude Code、GitHub Copilot、Antigravity）的**目標能力與責任分工**，不是目前的完成率或全平台支援宣告。Copilot CLI 與 VS Code Copilot 必須分別驗收；Codex 的原生 App 與 CLI 路徑亦須按實際環境區分。

| 功能 | 觸發時機 | 治理用途 |
|---|---|---|
| 安裝與信任（Install / Trust） | 導入、升級或診斷時 | 驗證設定、版本、路徑與平台載入／信任條件；保留人工信任決策，不自動授權。 |
| SessionStart | 新工作階段開始時 | 確認 Session、Repo、Worktree 身分與適用的工作狀態，建立可追溯的起點。 |
| Context Injection | 適用的啟動、Prompt、派工或恢復事件 | 按需交付經驗證、有界的 Memory、規則與任務資訊，減少重複讀取；不增加操作權限。 |
| Prompt 路由 | 使用者提出任務、模型開始處理前 | 依 Model Select 計算適用的 T0–T3 路由、模型與 effort，提供原生派工提示；提示不等於強制選模。 |
| PreToolUse | 工具執行前 | 在適用的原生權限與攔截範圍內檢查授權、Scope、順序及高風險操作；不取代 Sandbox、Owner Gate 或 Git/CI。 |
| PostToolUse | 工具執行後或失敗事件 | 收集可核對的 Exit Code、錯誤、測試結果及 Artifact Path；優先重用 T0 與 Receipt，不重跑已執行的測試。 |
| Subagent Start | 子 Agent 啟動或原生派工時 | 交付有界 Task Packet、允許範圍、必要規則及驗收條件；避免重複載入整套治理文件。 |
| Subagent Stop | 子 Agent 完成或停止時 | 關聯派工身分、成果、模型、可觀測用量與證據；不以事件存在取代獨立 Review 或驗收。 |
| Resume / Compact | 恢復 Session 或 Context 壓縮前後 | 恢復可信且最新的工作狀態與必要規則；檢查來源、版本及授權，缺失或矛盾時退回既有讀取流程。 |
| Stop / SessionEnd | 回合停止或工作階段結束時 | 依平台語意執行正常 no-op、Checkpoint、可信交接或已準備且身分綁定的正式 Closeout；Stop 不等於任務完成。 |
| 自我診斷（Diagnostic） | 導入後或發現異常時 | 區分已安裝、已載入／信任、已觸發、已執行、已送達、實際有效；缺證據保留 UNKNOWN。 |
| 效能監測（Performance） | 按需觀測及回歸驗收時 | 量測 Hook 次數、累積延遲、Context 大小、模型用量及重工，避免在高頻事件重複執行重型檢查。 |

Install / Trust、Context Injection、Diagnostic、Performance 是跨事件的共用能力，並非每個平台都提供同名原生事件。Pre/post-task 治理檢查也不等同於每次原生工具呼叫皆已接線。

### 跨平台責任分工

平台 Adapter 處理原生事件及傳輸協定，共用 Runtime Core 處理治理邏輯。Subagent Start / Stop 負責派工與成果交接，Resume / Compact 負責可信狀態恢復，Diagnostic / Metrics 則按需檢查生效與成本。平台版本或事件格式改變時，優先在相應 Adapter 與相容性驗收處理，不重複實作上層服務。

適合確定性判定與執行的工作優先交給程式；架構取捨、Domain 知識與語意判斷仍保留在 Markdown、Skill 與 Agent。Owner Authority 及適用的強制 Gate 不因自動化而放寬。

### 如何判斷 Hook 真的有效？

原生支援、程式存在、正確安裝、實際觸發、Context 送達及治理效果是不同層次。平台版本、執行入口、信任狀態及 Session 證據必須分別核對。尚未測試不等於不支援；確實不支援的事件應保留可驗證的替代路徑或明確限制。

Hook 可以提供提示、執行固定程序或在已驗證的範圍內攔截操作；不能因為注入成功、exit 0、測試通過或收據存在就宣稱全面 enforcement 或正式結案成功。既有 Memory Delivery 等 opt-in 能力仍依其設定與驗收條件啟用，不因目標表而預設開啟。

現有接線與技術細節：[`runtime_hooks/README.md`](runtime_hooks/README.md)、[`docs/hook-coverage-model.md`](docs/hook-coverage-model.md)、[`runtime_hooks/ADAPTER_CONTRACT.md`](runtime_hooks/ADAPTER_CONTRACT.md)。跨平台基礎建設、原生驗收與後續改善追蹤：[#376](https://github.com/Gavin0099/ai-governance-framework/issues/376)。

## 適用場景

本框架在**錯誤成本高、需要證據紀律**的領域價值最大。已用或已評估的
domain contract 方向包括：

| 領域 | Contract | 特色 |
|---|---|---|
| Windows kernel driver | Kernel-Driver-Contract | IRQL / DPC / pool type 等 7 個 validator |
| PCIe Gen5 協議 | pcie_g5_contract | LTSSM 等 7 個協議 validator + hard stops |
| Verilog RTL | verilog-domain-contract | 前置條件降級模型 + L0-L3 證據分級 |
| USB Hub 韌體 | USB-Hub-Firmware-Architecture-Contract | 追溯矩陣 + class request 參照 |
| 跨平台桌面工具 | firmware / avalonia consumers | csharp / avalonia rule packs |

此表是 README 導覽，不代表每個列出的 repo 都已完整接上 validator 或達到
full governance adoption。自己寫一份 domain contract：參考 [`examples/`](examples/)
與 domain contract 相關文件。

## 本框架不主張（Non-Claims）

以下是規範邊界，不是免責聲明：

- 不保證 AI 語義正確性；不把 test-pass 當 production-safety 證明
- 不把「matrix-visible」當「verified」；不把 AI explanation 升級為 evidence
- 不把 observation 自動升級為 enforcement；不把 closeout receipt 當「governance complete」
- 不阻止蓄意繞過工具鏈的 agent（手工路徑只能被標記，不能被攔截）
- 導入狀態表為 report-only 本地快照：不 fetch、不代表遠端最新、不證明 hook 在所有機器強制執行

## 專案結構

```text
governance/             # 治理法典（8 大核心文件）、AUTHORITY 註冊表、rule packs、fleet 配置
governance_tools/       # 257 個頂層 Python 檔案（含日常核心入口、共用模組與歷史研究腳本，先看 governance_tools/README.md 速查表）
runtime_hooks/          # claude_code / codex / gemini adapters + dispatcher + core hooks
memory_pipeline/        # 記憶升級邏輯（eligibility-controlled）
baselines/              # consumer repo 的 AGENTS 基準模板
examples/               # starter pack 與範例 contract
scripts/                # hooks 安裝、runtime governance 入口、fleet 掃描
tests/                  # 測試套件（3,200+）
docs/                   # explainer、reviewer 入口、release notes
```

## 文件索引

| 我想要… | 看這份 |
|---|---|
| 核心治理工具速查表 | [`governance_tools/README.md`](governance_tools/README.md) |
| 最短 reviewer 入口（英文） | [`docs/REVIEWER_ENTRYPOINT.md`](docs/REVIEWER_ENTRYPOINT.md) |
| 完整框架長文（14 節） | [`docs/ai-governance-framework-explainer.md`](docs/ai-governance-framework-explainer.md) |
| 導入模式分類 | [`docs/ADOPTION_MODEL.md`](docs/ADOPTION_MODEL.md) |
| 外部 repo 導入 SOP | [`governance/fleet/external_repo_onboarding_sop.md`](governance/fleet/external_repo_onboarding_sop.md) |
| 「更新到最新版」契約 | [`governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md`](governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md)、[`governance/F7_FULL_UPDATE.md`](governance/F7_FULL_UPDATE.md) |
| F-7 updater 使用說明 | [`docs/fleet/f7-governance-submodule-updater.md`](docs/fleet/f7-governance-submodule-updater.md) |
| Fleet 治理語意 | [`governance/fleet/operational_semantics_v1.md`](governance/fleet/operational_semantics_v1.md) |
| 專案路線圖 / 版本紀錄 | [`PLAN.md`](PLAN.md) / [`CHANGELOG.md`](CHANGELOG.md) |

## Fleet 治理（多 repo）

單次任務之上，框架可掃描整個 repo 群：scope 分類（required / recommended / exempt）→ 每 repo 7 訊號檢查 → 成熟度分類（matrix_only → partial → candidate → verified）。

**Freshness 語意**：`required_verified` ratio 是時間窗內的證據存在性，**不是** repo 健康分數；fleet refresh 是 event-driven（rollout / release 前重新產生 snapshot），閒置期 ratio 衰減是設計行為。最新 snapshot 在 `artifacts/session/`，趨勢在 `governance/fleet/scope_normalized_trend.jsonl`。

## 貢獻

歡迎 PR，請先讀 [`CONTRIBUTING.md`](CONTRIBUTING.md)。修改 governance contract 或 decision boundary 前，請先看 [framework explainer](docs/ai-governance-framework-explainer.md) 的 authority source 要求；治理面變更需通過 `authority_metadata_consistency` 檢查（AUTHORITY 表格必須鏡射 frontmatter）。

## License

見 repository license 檔案。

---

## English Summary

**AI Governance Framework** — contract-bound execution, artifact-backed verification, and fail-closed decisions for AI-assisted engineering.

Your AI agents modify code and claim tasks are complete. This framework makes their **boundaries, evidence, and claims auditable**: task contracts define allowed/forbidden scope; wired gates fail closed on missing scope or evidence; claim ceilings stop "tests passed" from becoming "system is safe"; every closeout receipt states explicit non-claims; a per-repo adoption status table shows exactly which governance surfaces are installed, missing, or unverified.

It is an **audit framework, not a security boundary** — it makes bypass visible and attributable; it does not prevent a deliberately bypassing agent.

The event-driven design connects existing governance services through native lifecycle hooks and platform adapters: deliver bounded context, route work to suitable models or deterministic tools, collect evidence, and handle eligible closeout or handoff. Like a factory automation line, hooks should trigger only when needed, leaving agents to focus on engineering judgment. This is a target architecture, not a claim of complete native support, enforcement, or measured cost savings on every platform.

Quick start:

```bash
python governance_tools/quickstart_smoke.py \
  --project-root . --plan PLAN.md \
  --contract examples/usb-hub-contract/contract.yaml --format human
```

For the full English reviewer path — claims, non-claims, evidence requirements, and how to read advisory vs enforcement — start at [`docs/REVIEWER_ENTRYPOINT.md`](docs/REVIEWER_ENTRYPOINT.md).
