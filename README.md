# AI Governance Framework

> **讓 AI Agent 的工程工作可控、可驗證、可交付。**
>
> Contract-bound execution · Event-driven governance · Evidence-backed decisions

AI Governance Framework 是一套面向 AI coding agent 的工程治理框架。它透過契約、生命週期 Hook、模型路由、確定性工具、可信記憶與獨立驗證，讓 Agent 不必只靠 Prompt 記住所有工作規則，也讓工程結果不必只靠 Agent 自己的完成宣稱。

**北極星（M6）**：在安全、授權、品質與獨立審查不退化的前提下，降低每件合格產品從開工到正式合併的完整成本與時間。

**版本**：1.3.0 candidate · Python 3.9+（核心以標準函式庫為主；各入口與測試的相依需求見文件） · [English summary](#english-summary)

- [完整系統架構](#完整系統架構)
- [各模組與生命週期](#各模組與生命週期)
- [能力與驗證邊界](#能力與驗證邊界)
- [快速上手](#快速上手)
- [專案結構](#專案結構)
- [文件索引](#文件索引)

> **信任模型**：本框架是 bounded prototype 與 audit framework，不是 security boundary。已接線且有阻擋能力的 gate 才能宣稱 enforcement；不保證阻止蓄意繞過工具鏈的 Agent，不保證 AI 的語義正確性。

Release-facing 說明：[v1.3.0](docs/releases/v1.3.0.md)。候選文件與 CI 就緒，不代表 GitHub Release 或 tag 已發布。

## 為什麼需要 AI Governance？

AI Agent 可以快速修改程式，但長時間、多階段或跨 Agent 的任務容易遇到以下問題：

| 工程問題 | 框架的處理方式 |
|---|---|
| 修改範圍逐漸偏離原需求 | Task Contract、Task Packet、Owner Authority、適用的 scope gate |
| Agent 忘記規則、反覆閱讀文件 | 原生 Hook、權威文件選擇、有界 Context Injection |
| 新 Session 不知道上一輪做到哪裡 | Session identity、Memory Delivery、Checkpoint、可信交接 |
| 大量固定查詢消耗高階模型 Token | Model Select、T0 確定性工具、批次狀態查詢 |
| Agent 實作後自行宣稱成功 | Artifact Evidence、Validator、獨立 Review、Claim Ceiling |
| 多人／多 Agent 同時修改造成衝突 | 有界 Task Packet、Run State、候選身分與工作樹對帳 |
| 通過測試就宣稱可發布 | 獨立技術審查、必要 CI、exact-HEAD Owner Gate |
| 框架導入了，但不知道哪些功能生效 | Hook Diagnostic、Adoption Status、F-7、Fleet evidence |
| 治理本身耗費過多時間與費用 | 按需執行、量測完整交付成本、重用有效證據，不追求治理步驟數量 |

## 完整系統架構

下圖呈現框架的**邏輯責任與資料流**，不是每個平台的逐事件 call graph，也不是所有路徑已全面自動化的宣告。實際接線以平台 Adapter、Consumer 配置與驗收證據為準。

```mermaid
flowchart TD
    U["User / Owner<br/>需求、授權、預算與完成條件"] --> H["Agent Platform / Native Adapters<br/>Codex · Claude Code · Copilot · Antigravity · Gemini CLI"]
    subgraph PRE["01 · PRE HOOK / 工作前治理"]
        direction TB
        S["SessionStart / Prompt<br/>身分、Repo、Worktree、事件正規化"]
        A["Authority & Rule Loading<br/>Canonical 文件、Domain Contract、Rule Packs"]
        M["Memory Delivery<br/>驗證來源、鮮度與 Context 預算"]
        C["Pre-task Check / Task Contract<br/>Allowed Scope、Evidence、Done Definition"]
        R["Model Select<br/>T0–T3 路由、Profile、Effort、Fallback"]
        S --> A
        S --> M
        A --> C
        M --> C
        C --> R
    end
    H --> S
    subgraph EXEC["02 · AGENT EXECUTION / 工程實作"]
        direction TB
        O["Orchestrator / Agent Host<br/>Task Packet、Run State、角色與依賴"]
        T["T0 Deterministic Tools<br/>Git、CI、測試、證據解析"]
        W["AI Agent / Subagents<br/>分析、設計、實作、除錯"]
        P["Tool / Subagent Hooks<br/>適用的操作檢查與事件觀測"]
        O --> T
        O --> W
        W -.-> P
    end
    R --> O
    subgraph POST["03 · POST TASK / 證據與決策"]
        direction TB
        E["Artifact Evidence<br/>Diff、測試結果、Tool Receipt、Native Telemetry"]
        V["Post-task Check & Validators<br/>Contract、Scope、Evidence、Domain Rules"]
        Q["Independent Review<br/>Exact candidate、獨立技術判斷"]
        D{"Applicable Decision / Claim Ceiling"}
        E --> V
        E --> Q
        V --> D
        Q --> D
    end
    T --> E
    W --> E
    P -.-> E
    D -->|"可修正且已授權"| O
    D -->|"缺證據、權限或有衝突"| X["HOLD / BLOCKED<br/>保留原因與必要決策"]
    subgraph DELIVERY["04A · TASK DELIVERY / 任務交付"]
        direction TB
        G["Commit / PR Candidate<br/>遵守既有 Git 授權"] --> I{"Owner Merge Gate<br/>五項條件均成立"}
        I -->|"Eligible + 授權"| F["Merge / Delivery Evidence"]
    end
    D -->|"符合工作交付條件"| G
    I -->|"不符合"| X
    subgraph CLOSE["04B · SESSION CLOSEOUT / 工作階段收尾"]
        direction TB
        N{"Native Stop / SessionEnd<br/>依平台與 Session 狀態"}
        N -->|"普通回合停止"| J["No-op / 保留工作狀態"]
        N -->|"可信交接"| K["Checkpoint / Handoff"]
        N -->|"已準備且符合正式結案條件"| L["Canonical Receipt / Completion<br/>適用的 ownership release"]
    end
    O -.-> N
    F -.->|"如工作階段同時結束"| N
    subgraph MEM["05 · DURABLE MEMORY / 記憶閉環"]
        direction TB
        B["Canonical Memory Record<br/>Daily、Active Task、Review、Knowledge Candidate"]
        Y{"Eligibility / Promotion Review"}
        Z["Reviewed Durable Knowledge"]
        B --> Y
        Y -->|"符合資格且已審查"| Z
    end
    K --> B
    L --> B
    F -.->|"適用的正式交付紀錄"| B
    B -.->|"驗證後按需讀取"| M
    Z -.->|"依任務需要載入"| A
    E -.-> MET["Cross-cutting: Metrics / Diagnostics<br/>CodeBurn、Hook coverage、成本與鮮度"]
    F -.-> MET
    MET -.->|"提供改善依據，不自動改規則"| U
    classDef pre fill:#dbeafe,stroke:#2563eb,color:#172554;
    classDef exec fill:#ccfbf1,stroke:#0f766e,color:#134e4a;
    classDef post fill:#fef3c7,stroke:#b45309,color:#78350f;
    classDef delivery fill:#ede9fe,stroke:#7c3aed,color:#3b0764;
    classDef memory fill:#e2e8f0,stroke:#64748b,color:#1e293b;
    class S,A,M,C,R pre;
    class O,T,W,P exec;
    class E,V,Q,D,X post;
    class G,I,F,N,J,K,L delivery;
    class B,Y,Z,MET memory;
```

實線表示邏輯上的主要流程或條件分支；虛線表示適用的事件、觀測或回饋關係，不代表所有平台均有自動接線。Validator 結果可作為獨立 Review 的證據，但不取代 Review。正式任務交付與 Session Closeout 可以發生在不同時點；普通 Stop 不等於 Task DONE，也不等於 Session End。

## 各模組與生命週期

### 01 · Agent Platform、Pre Hook 與工作前治理

**目標：在 Agent 開始修改程式前，提供正確的任務、規則、工作狀態與權限。**

#### 1. Native Hooks & Adapters — 事件入口

Hook 是由 Agent 平台於特定生命週期事件呼叫的程式入口。Adapter 負責理解平台原生 payload、正規化事件與處理平台限制；共用 Runtime Core 負責治理邏輯。

| 事件／能力 | 功能 | 邊界 |
|---|---|---|
| Install / Trust | 驗證 Hook 設定、版本、路徑與信任條件 | 安裝不等於已載入或已執行；不得代替人類信任決策 |
| SessionStart | 建立或核對 Session、Repo、Worktree、Provider 身分與工作起點 | 恢復時不得任意補造遺失身分 |
| Prompt / Context Injection | 提供必要規則、記憶與路由提示 | 注入不等於模型服從，也不授予新權限 |
| PreToolUse | 在已接線的攔截範圍內檢查操作、Scope、順序及高風險條件 | 不取代原生 Sandbox、Owner Gate 或 CI |
| PostToolUse / Error | 關聯工具結果、Exit Code、錯誤、Artifact 與適用的執行證據 | 優先重用證據，不因 Hook 觸發而重跑所有測試 |
| Subagent Start / Stop | 有界派工與成果／用量交接 | 事件存在不等於成功採用、獨立審查或成果合格 |
| Resume / Compact | 恢復可信工作狀態、重新錨定上下文 | 缺失或矛盾時依既有流程恢復或 HOLD |
| Stop / SessionEnd | 依平台與狀態執行 no-op、Checkpoint、Handoff 或正式 Closeout | 普通回合停止不是結案授權 |
| Diagnostic / Performance | 區分安裝、信任、觸發、執行、送達與生效；觀測成本 | 設定或測試存在不是實際 session 的生效證據 |

Install / Trust、Context Injection、Diagnostic 與 Performance 是共用能力，不一定有同名原生事件。Pre/post-task 也不等於所有原生工具呼叫均已接線。

**程式入口**：[runtime_hooks/](runtime_hooks/)、[dispatcher.py](runtime_hooks/dispatcher.py)、[ADAPTER_CONTRACT.md](runtime_hooks/ADAPTER_CONTRACT.md)。

#### 2. Authority & Domain Contract — 規則與權威來源

框架把「誰有權決定」與「Agent 應該怎麼工作」分開。Owner 決定授權；canonical governance 文件定義適用規則；Consumer 的 `contract.yaml` 提供領域資料、規則根目錄、Validator 與適用政策。

- **Authority Loader**：依 metadata 選擇應載入的文件，排除 human-only 文件的自動載入。文件權威順序與 runtime verdict precedence 是不同概念。
- **Governance Level（L0–L2）**：依工作風險與性質決定治理深度，避免每件小事都載入完整法典。
- **Rule Packs / Domain Contract**：按語言、平台、框架及領域加入適用約束；外部 Contract 可註冊文件、規則與 Validator。
- **PLAN / Work Admission**：檢查工作是否屬於授權方向、是否有具體缺陷或量測差距、前置、預算及 WIP 條件。未知不得推定工作可開始。

重要限制：文件權威階層目前不是全面機械式 precedence enforcement；runtime 文件過濾不能證明所有衝突已被自動解決。

**參考**：[GOVERNANCE_ENTRY.md](GOVERNANCE_ENTRY.md)、[SYSTEM_PROMPT.md](governance/SYSTEM_PROMPT.md)、[AUTHORITY.md](governance/AUTHORITY.md)、[AGENT.md](governance/AGENT.md)、[PLAN.md](PLAN.md)、[authority_loader.py](governance_tools/authority_loader.py)。

#### 3. Memory Delivery — 工作前可信記憶注入

Agent 不必每次從頭搜尋全部歷史。Memory Delivery 提供經驗證且有界的工作狀態，在適用平台的 SessionStart 等事件使用。

目前共用程式採 opt-in、read-only 模式；來源優先順序為 R2 checkpoint、canonical closeout、呼叫者明確提供的 R0/R1 lineage 與 authority observation。已存在但不合法的優先來源不得被較舊資料悄悄取代。

| 工作 | 說明 |
|---|---|
| Source resolution | 選擇適用來源，核對 Session、Provider、Repo、Worktree 及必要的 Git 身分 |
| Freshness / integrity | 檢查時間、內容、綁定與來源一致性；拒絕矛盾、過期或無法驗證的資料 |
| Bounded context | 僅提供適用工作狀態，遵守來源與 Context 預算；避免重複載入長篇歷史 |
| Fallback / recovery | 依既有可信讀取流程處理缺失，不能以舊摘要假裝目前狀態 |

它不授予操作權限、不證明記憶語義一定正確，也不是通用 RAG 或任意知識庫搜尋服務。

**程式入口**：[memory_delivery.py](runtime_hooks/core/memory_delivery.py)、[memory_pipeline/](memory_pipeline/)、[MEMORY_AUTHORITY_CONTRACT.md](governance/MEMORY_AUTHORITY_CONTRACT.md)。實測案例：[Codex A→B lifecycle](docs/status/codex-native-ab-lifecycle-verification-english-vocab-trainer-2026-11-23.md)。

#### 4. Pre-task Check、Task Contract & Task Packet — 界定工作邊界

Task Contract 定義任務的 allowed / forbidden scope、所需 evidence 及 done definition。Pre-task Check 依適用 Contract、規則、風險及工作狀態提供檢查結果。Task Packet 將 Controller 的工作要求與分工界線具體化，讓 Worker 不需要自行猜測權限。

Task Packet 包含 task/repo/worktree/base commit 身分、允許及禁止行為、可寫檔案、必要命令、輸出、驗收、路由、依賴與獨立審查目標。Digest 可綁定 Packet bytes，但不能自行授權。

**程式與模板**：[pre_task_check.py](runtime_hooks/core/pre_task_check.py)、[session_start.py](runtime_hooks/core/session_start.py)、[Task Packet](.agent/templates/task_packet.md)、[RUNTIME_CONTRACT.md](governance/RUNTIME_CONTRACT.md)。

#### 5. Model Select — 任務能力路由

Model Select 根據**每個工作階段**需要的能力選擇確定性工具或模型 Profile，而非讓最昂貴的模型包辦所有工作。

| Tier | 任務類型 | 例子 |
|---|---|---|
| **T0** | 不需要語意推論的確定性工作 | Git SHA、Diff、CI 狀態、執行測試、數值計算 |
| **T1** | 有界、低複雜度的語意工作 | 摘要、盤點、格式整理、簡單文字修改 |
| **T2** | 一般工程工作 | 局部實作、除錯、單元測試、一般獨立審查 |
| **T3** | 高複雜度或高風險判斷 | 跨模組架構、複雜根因、安全與資料完整性審查 |

L0–L2 是**工作治理風險**；T0–T3 是**執行能力需求**。L2 工作中的 SHA 查詢仍然可以是 T0。高階風險判斷不能只為節省費用而降級。

路由器選擇已授權 Profile 與可用的 effort，必要時評估明確允許的替代方案或 HOLD。路由提示、原生派工、實際採用的 model/effort、成果驗收與用量是不同證據層；模型啟動成功不代表已取得工程資格。候選 Profile 也不等於已採納的預設設定。

**程式入口**：[model_select_router.py](governance_tools/model_select_router.py)、[model_select_dispatch.py](governance_tools/model_select_dispatch.py)、[model_select_agent.py](governance_tools/model_select_agent.py)、[model_select_hooks.py](governance_tools/model_select_hooks.py)。完整設定與限制：[Model Routing](.agent/model-routing.md)、[Executor Safety](docs/model-select-dispatch.md)。

### 02 · Agent Execution — 工程實作與派工

**目標：讓 Agent 做真正需要理解與判斷的工作，將固定程序交給程式。**

#### 6. Orchestrator / Agent Host — 工作控制與派工

Controller 按工作風險選擇 `lite_loop` 或 `full_loop`，依 Task Packet、原授權、依賴與 Run State 協調 planner、implementer、tester、reviewer 等角色。

- `lite_loop`：低風險、有界工作可由主 Agent 實作，再依適用規則審查。
- `full_loop`：涉及多模組、高風險或治理面時，分配適當角色、測試與獨立審查。
- 已具備前置且獲授權的獨立工作可平行處理；同一候選不應重複派工，失敗或無法確認的 attempt 應先對帳。
- 保留派工確認、工作身分、候選 SHA、證據、狀態與 HOLD 原因。Controller 不能因 Worker 自稱成功就跳過審查。

原生 Agent Host 的實際身分、模型、tool capability 與成果仍須核對；本框架不承諾跨程序、跨平台的全面自動恢復或任意操作派工。

**入口**：[Orchestrator](.agent/roles/orchestrator.md)、[Task Packet](.agent/templates/task_packet.md)、[PLAN — Current Capability](PLAN.md#current-capability)、[Agent Run & Quiet Watch](docs/agent-run-and-quiet-watch.md)。

#### 7. T0 Tools — 確定性工具與固定程序

T0 將已有可靠程式解法的工作從 LLM 推論中移出。例如取得 PR HEAD、CI 狀態、Diff、執行固定測試、解析結果、計算統計與核對 receipt。

工具應保留精確目標、命令、結果與可重現證據。只在具備適用授權、輸入、環境與前置時使用。T0 的結果是可核對的機械事實，不會自己產生架構判斷，也不授權任意命令。

**工具入口**：[governance_tools/README.md](governance_tools/README.md)、[t0_batch_integration.py](governance_tools/t0_batch_integration.py)、[t0_delivery_status.py](governance_tools/t0_delivery_status.py)、[test_result_ingestor.py](governance_tools/test_result_ingestor.py)。

#### 8. Agent & Subagents — 語意與工程判斷

Agent 是實際處理需求、架構取捨、程式修改、除錯及審查的工程角色。Skill、Markdown 與 Domain 知識提供做事方式；Task Packet 與已接線 gate 提供範圍和驗收邊界。

子 Agent 只接收本次工作必要的 brief，不應為了派工而重讀整個治理與 Memory 系統。獨立 Reviewer 應對同一個候選版本審查，不以實作者摘要當作唯一證據。可平行的角色仍需避免寫入範圍衝突。

### 03 · Post-task Check — 證據、驗證與決策

**目標：將「Agent 說完成」轉成「可以核對的結果」，並保留不能宣稱的事項。**

#### 9. Artifact Evidence — 可重現的工程證據

證據可以是 Git diff、Commit SHA、測試輸出、Exit Code、Validator 報告、工具 Receipt、Snapshot 或原生 Session Telemetry。應保留來源、目標版本與驗證範圍。

測試結果可由 `test_result_ingestor.py` 正規化；文件列出的來源包括 pytest text、JUnit XML、SDV、MSBuild warning、SARIF 與 WDK analysis。適用的 refactor 或 driver 工作可再附介面差異、錯誤路徑或領域分析。

三種證據不可互換：implementation evidence（程式行為）、governance evidence（治理路徑與決策）、authority evidence（權威來源與授權）。歷史 commit 存在只證明特定歷史關係，不代表它當時修正的效果現在仍存在。

#### 10. Validator & Post-task Check — 規則與結果驗證

Validator 依工作領域執行確定性的檢查；Post-task Check 聚合適用規則、證據、Validator 結果及決策政策。

| 類型 | 可檢查的內容 |
|---|---|
| Contract / Scope | 任務所需欄位、授權範圍、適用規則或 evidence duty |
| Evidence Integrity | 證據來源、結構、宣稱與已知證據的矛盾 |
| Test / API evidence | 正規化測試輸出、公開介面變化、適用的 refactor 證據 |
| Domain Validators | 例如 USB Hub、Kernel Driver、PCIe、RTL 的特定領域條件 |
| Drift / Readiness | 配置、Contract、Validator 路徑與 Framework 採用狀態的檢查 |

Domain Validator 預設 advisory-first；依 `contract.yaml` 宣告的 `hard_stop_rules` 與適用政策，特定發現才可成為阻擋輸入。Preflight 檢查 Validator 就緒，不代表其正確性、完整性或每個 Consumer 的生效。

**入口**：[post_task_check.py](runtime_hooks/core/post_task_check.py)、[evidence_integrity_gate.py](runtime_hooks/core/evidence_integrity_gate.py)、[domain_validator_loader.py](governance_tools/domain_validator_loader.py)、[validator_interface.py](governance_tools/validator_interface.py)、[validators/](validators/)。

#### 11. Independent Review、Decision Gate & Claim Ceiling

獨立審查對準確切 commit 或 patch 身分，驗證 Scope、根因、測試、缺口與宣稱；必要時要求在相同範圍內修正並對新候選重新審查。機械前置檢查可以降低 Reviewer 工作量，但不取代其獨立工程判斷。

Decision Gate 依實際接線的政策決定是否允許下一步；不明授權、缺證據或必要檢查不成立時，不得推定成功。下列是邏輯分類，並非所有工具共用同一組輸出 token：

| 決策 | 工程意義 |
|---|---|
| 通過 / eligible | 僅表示本次明確定義的檢查或下一步條件成立 |
| 需修正 | 在現有授權下修正具體缺陷；新的候選需重核 |
| HOLD / BLOCKED | 停在缺乏前置、權限、證據或衝突的邊界 |
| UNKNOWN | 無足夠觀測；保留未知，不填零、不推定通過 |

Claim Ceiling 限制「證據可以支持多強的結論」：單元測試通過不代表 production safety；Receipt 存在不代表 framework correctness；歷史成功不代表目前狀態仍正確。

**參考**：[Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md)、[REVIEW_CRITERIA.md](governance/REVIEW_CRITERIA.md)、[RESPONSE_ENVELOPE_CONTRACT.md](governance/RESPONSE_ENVELOPE_CONTRACT.md)。

### 04 · Task Delivery & Session Closeout — 正式交付與收尾

**Task DONE 與 Session End 是不同概念。** 一個 Session 可以完成多個工作，也可以在未完成工作時可信交接。PR merge 與 Session Closeout 不應被寫成必然相鄰的固定步驟。

#### 12. Task Delivery / Owner Gate — 版本綁定的交付控制

Commit、Push、Merge、Publish 與 Release 依既有授權，不由 Agent 的 review 結論自行擴權。對採 solo-owner authority 模型的 repo，合併須同時符合以下五項條件：

1. Owner attestation 綁定 exact HEAD。
2. 獨立技術審查通過相同 HEAD。
3. 必要 CI checks 通過相同 HEAD。
4. HEAD 沒有偏離受審候選。
5. 具備當前 target base 的整合證據：HEAD 包含當前 base，或當前 merge candidate 的必要檢查通過。

缺一項、過期或未知，即不符合合併資格。Green CI 或 GitHub APPROVED 不能替代其他條件。

**權威文件**：[SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md](governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md)。

#### 13. Session Closeout — 可驗證的工作階段結案

Closeout 的目的不是多產生一份漂亮摘要，而是確認本 Session 的工作狀態、證據與未完成事項，依適用契約完成正式紀錄、Checkpoint 或交接。

```mermaid
flowchart TD
    P["Prepare session-bound candidate in advance"] -.-> V
    E["Native Stop / SessionEnd or explicit entry"] --> S{"Platform and session state"}
    S -->|"ordinary turn"| N["No-op"]
    S -->|"checkpoint / handoff"| H["Verified working-state handoff"]
    S -->|"formal closeout path"| V{"Prepared identity, authority, evidence and lifecycle valid?"}
    V -->|"No / unknown"| B["HOLD / preserve ownership and state as applicable"]
    V -->|"Yes; applicable event or authorized entry"| C["Canonical closeout, eligible memory writes and required artifacts"]
    C --> R["Verify completion marker and applicable ownership release"]
```

- Candidate 只是待驗證輸入，不能自己變成 canonical verdict。
- 正式流程依 Session/Provider/Repo/Worktree 與適用版本、授權、證據核對；已準備不等於已完成。
- `PREPARED` / `PENDING_HOOK` 表示已準備或等待原生事件，不等於正式結案成功。
- 普通 Stop 可為 no-op；部分平台的 SessionEnd 僅產生 Checkpoint，正式 Closeout 需另走適用授權入口。
- 以適用 canonical artifact、完成標記與 ownership 證據確認收尾，而非共用文字檔或 exit 0。

**入口**：[manage_agent_closeout.py](governance_tools/manage_agent_closeout.py)、[session_closeout_entry.py](governance_tools/session_closeout_entry.py)、[native_closeout_publisher.py](governance_tools/native_closeout_publisher.py)、[session_end.py](runtime_hooks/core/session_end.py)、[Lifecycle Coverage](docs/hook-coverage-model.md)。

### 05 · Durable Memory — 記憶與交接閉環

**目標：讓下一次工作能恢復可信狀態，而不是累積無限長、無法證明正確的摘要。**

#### 14. Canonical Memory & Promotion Pipeline

| Memory surface | 責任 |
|---|---|
| `memory/00_long_term.md` | 依需要讀取的長期工作背景 |
| `memory/01_active_task.md` | 目前工作、待辦與交接資訊 |
| `memory/02_workflow.md` | 工作方式與工程決策紀錄 |
| `memory/03_knowledge_base.md` | 知識與根因經驗；區分候選與已審查內容 |
| `memory/04_review_log.md` | 審查與驗證紀錄 |
| `memory/YYYY-MM-DD.md` | 每日正式工作紀錄與適用證據連結 |

Session-derived memory 經 canonical writer `memory_record` 寫入，並由適用的 `memory_workflow` / authority guard 檢查。Candidate memory 不是 durable truth；promotion 需符合資格與明確 Reviewer identity。已審查知識也不取代當前狀態驗證。

Memory Pipeline 的 R0 提供一個有界 active-task identity 的 exact round trip；R1 提供有限兩版本 lineage 的 supersession 與 current selection。這些不是通用 RAG、任意版本圖、完整並行控制或 crash atomicity 保證。

Memory pressure 由 `memory_janitor` 量測。歷史破壞性 cleanup 入口已受阻；實際壓縮與 cutover 需另行授權、保留可驗證封存與 replacement-state 檢查。

**入口**：[MEMORY_PROTOCOL.md](governance/MEMORY_PROTOCOL.md)、[Memory Pipeline](memory_pipeline/README.md)、[memory_record.py](governance_tools/memory_record.py)、[memory_workflow.py](governance_tools/memory_workflow.py)、[memory_authority_guard.py](governance_tools/memory_authority_guard.py)、[memory_janitor.py](governance_tools/memory_janitor.py)。

### Cross-cutting · Diagnostics、Metrics 與 Consumer / Fleet

#### 15. Observability、CodeBurn & 成本治理

跨生命週期保留適用 Hook、工具、路由、Session 與交付證據，以分析真正的成本與失敗來源。不能因為新增 Hook 或減少單次工具呼叫，就宣稱整體效率提升。

| 觀測面向 | 正確衡量方式 |
|---|---|
| Model Select | Requested model/effort、observed model/effort、成果接受度分開 |
| Hook | 安裝、信任、觸發、執行、送達、實際效果分開 |
| Context | 主控與子代理的實際用量、重讀及傳輸負擔 |
| Usage / Budget | 估算、實扣、失敗、重試及未歸因用量分列；未知不填零 |
| M6 delivery | 首次實際開工至正式 Merge 的時間、全部成本、等待與返工；同類工作才比較 |

CodeBurn 提供可用來源的 usage evidence ingestion；不同供應商、計價單位與證據品質不能無條件加總。它不是全面即時成本稽核、硬性停損或自動學習的證明。已知局部改善也不能直接外推為整體交付倍數提升。

**參考**：[codeburn/](codeburn/)、[METRIC_INTERPRETABILITY_CONTRACT.md](governance/METRIC_INTERPRETABILITY_CONTRACT.md)、[PLAN — M6](PLAN.md#m6-驗收與成本)。

#### 16. Adoption、F-7、Lock & Fleet — 跨 Repo 導入及維護

框架可供多個 Consumer repo 採用，但每個 repo 必須按自身角色、版本、配置與實測證據判斷治理成熟度。

| 模組 | 功能 |
|---|---|
| Adoption | 產生或更新適用的治理入口、baseline、Contract 與 Memory 骨架 |
| Hook Installer / Lifecycle Manager | 安裝、驗證或修復適用 Hook；保留不明自訂接線、避免誤覆寫 |
| F-7 | 受治理的 submodule / external-contract 更新流程與導入狀態報告 |
| Framework Lock / Drift | 核對版本宣告與實際 checkout、配置及規則漂移 |
| Fleet | 按 scope 與七項訊號彙整多 repo 的 evidence visibility 與成熟度 |

Copy-based consumer 以 audit / reporting 為主，不宣稱自動完整更新。手工 bump 為 `manual_update`，不等於 F-7 completed。Fleet 的 `required_verified` ratio 是指定時間窗內的證據存在性，不是 repo 健康分數；refresh 採事件驅動，並非持續監控或 daemon。

**入口**：[adopt_governance.py](governance_tools/adopt_governance.py)、[hook_installer.py](governance_tools/hook_installer.py)、[f7_full_update.py](governance_tools/f7_full_update.py)、[governance_drift_checker.py](governance_tools/governance_drift_checker.py)、[ADOPTION_MODEL.md](docs/ADOPTION_MODEL.md)、[Fleet semantics](governance/fleet/operational_semantics_v1.md)。

## 能力與驗證邊界

### Claim class：框架有能力，不等於每個環境都已生效

| 能力 | Claim class / 邊界 |
|---|---|
| Task Contract / Fail-Closed Gate | 已接線的明確 gate 範圍內 Enforced；其他規則為 guidance |
| Claim Ceiling / Non-Claims | 已接線的驗證與 receipt 契約範圍內 Enforced；不保證語義正確 |
| Authority metadata / precedence | 載入過濾具程式路徑；文件權威衝突處理仍依 reviewer/agent discipline |
| Hook / Model Select / Agent Host | 依平台、接線及個別驗收結果；路由與實際採用分開 |
| Memory | Advisory + selective Enforced；memory CI blocker 的特定範圍見 Reviewer Entrypoint |
| Lock 帳實一致性、中文 Adoption Status | Report-only，本機快照不證明遠端最新或 Hook 強制執行 |
| F-7 / Domain Contract | 依實際 consumer mode、適用 policy 和 Validator；不外推全面 enforcement |
| Fleet / Metrics | Observation，不直接作為授權或工程品質證明 |
| 全平台零提示自動化、整體成本倍數改善 | 尚不能宣稱全面驗收；保留實際使用、比較與證據缺口 |

最新能力與待驗證項目以 [PLAN — Current Capability](PLAN.md#current-capability) 為準。README 不另建一份必須同步維護的全平台成熟度登錄表。

### 平台 Adapter 與 Closeout 生命週期

| 執行入口 | 現有路徑與限制 |
|---|---|
| Codex | SessionStart identity；已準備且綁定的 Stop 可完成適用正式 Closeout。Desktop / CLI 與不同版本須分開驗收。 |
| Claude Code | SessionStart、SessionEnd checkpoint；正式 Closeout 依明確入口與 Owner attestation。 |
| GitHub Copilot CLI | CLI lifecycle bridge；已準備且綁定的 sessionEnd callback 路徑。 |
| VS Code Copilot | 與 CLI 獨立驗收；啟用時可走原生 Memory Delivery；準備且綁定的 Stop 才可釋放 closeout。 |
| Gemini CLI | Trusted SessionStart 與 SessionEnd checkpoint；正式 Closeout 有明確入口。 |
| Antigravity CLI | Fresh SessionStart 身分與 worktree 綁定；具唯讀 Handoff 路徑；依現有 coverage 文件，formal persistence 不可用。 |

其他 Adapter 或 replay fixture 的存在不代表 native lifecycle 已驗證。Hermes 的 native example 是 accepted-input contract，不能當成原生 payload 實測。詳見 [Hook Coverage Model](docs/hook-coverage-model.md) 與 [Runtime Hooks](runtime_hooks/README.md)。

### M6：不要為了治理而治理

框架的能力發展分為：M1 選模、M2 成本與 Context、M3 執行可靠性、M4 記憶、M5 自主交付。這些都是手段；M6 才是成果。

新增規則、Hook、Validator 或流程之前，應有可重現缺陷或量到的 M6 差距，並且確認授權、預算、前置與驗證入口。若現有機制足夠，就應重用；若改動沒有實質收益，應考慮簡化或停止，而不是增加更多治理程序。

目前 3× 合格成果效率、30× 同類治理流程、300× 局部確定性操作是不同的待驗證目標，不能相乘，不能當成已證實的整體效益。依 [PLAN](PLAN.md) 對照同類自然工作與完整成本。

## 用工廠理解 AI Governance

| 模組 | 工廠中的角色 |
|---|---|
| Hook | 讓適當程序在正確事件觸發的自動化產線 |
| Authority / Markdown / Skill | 工作手冊、授權與工程標準 |
| Memory | 可信工作紀錄、交接與經審查的知識 |
| Model Select | 按能力需求分配適合的工程資源 |
| Orchestrator / Agent Host | 協調工單、依賴、工序與分工 |
| AI Agent | 負責分析、設計、實作與專業判斷的工程師 |
| T0 Tools | 完成固定程序與量測的自動化機器 |
| Validator / Independent Review | 機械檢測與獨立品管，不互相取代 |
| Owner Gate | 高風險操作與正式交付的授權控制 |
| Closeout / Evidence | 正式工單收據、交接與未完成事項 |

真正的目標不是每一步都增加檢查，而是將可信、必要的程序接到合適時機，讓 Agent 專注於無法由固定程式取代的工程判斷。

## 快速上手

### 前置需求

- Python 3.9+（框架核心以 stdlib 為主；測試與 demo 另見 `requirements.txt`）
- Git
- 部分 Hook advisory 或外部 Contract 可能需要 PyYAML 或領域工具；依適用環境安裝

### 路徑 A｜驗證 Framework 本身

```bash
git clone https://github.com/Gavin0099/ai-governance-framework.git
cd ai-governance-framework

python governance_tools/quickstart_smoke.py \
  --project-root . --plan PLAN.md \
  --contract examples/usb-hub-contract/contract.yaml \
  --format human

python governance_tools/governance_drift_checker.py --repo . --framework-root .
```

Smoke 成功欄位為 `ok=True`；drift checker 成功欄位為 `severity = ok`。注意：quickstart smoke **不是純唯讀**，會啟動 Session 並寫入 runtime identity artifacts；建議在新 clone 或適合的隔離環境操作。通過 smoke 不代表 Consumer 全部功能已生效。

本機與 CI 的共用 runtime 入口：

```bash
bash scripts/run-runtime-governance.sh --mode enforce
```

### 路徑 B｜導入到既有 Repo

先依 [ADOPTION_MODEL.md](docs/ADOPTION_MODEL.md) 分類 Consumer，決定 automation ceiling 與 evidence duty。最小起步包：[examples/starter-pack/](examples/starter-pack/)。

```bash
python governance_tools/adopt_governance.py --target /path/to/your/repo --dry-run

# 確認預覽與授權後才正式導入
python governance_tools/adopt_governance.py --target /path/to/your/repo
```

`--dry-run` 不寫入檔案，並預覽 `.governance-payload-config.yaml` 的建立或覆寫。正式執行預設保留既有 `AGENTS.md`、governance 規則／文件包、drift workflow 與 `memory/` 檔案，但會刷新 `AGENTS.base.md`、重寫 `.governance/baseline.yaml` 和 `.governance-payload-config.yaml`，並在既有 `contract.yaml` 缺必要引用時寫回修補。

導入**不會自動安裝 Git hooks**。如需安裝，使用 [hook_installer.py](governance_tools/hook_installer.py) 或 [install-hooks.sh](scripts/install-hooks.sh)。兩入口共用覆寫保護：備份未納管 Hook、升級可核對的標準／已宣告 composed Hook，拒絕不符預期的含框架標記自訂 pre-commit / pre-push。拒絕前不寫入 identity config、Hooks 或 Copilot 檔案；Shell `--dry-run` 不寫入檔案。

在執行 Git 的環境中，將 `AI_GOVERNANCE_PYTHON` 指向已安裝 PyYAML 的虛擬環境。例如 Bash / zsh：

```bash
export AI_GOVERNANCE_PYTHON="/absolute/path/to/.venv/bin/python"
"$AI_GOVERNANCE_PYTHON" -c 'import yaml'
```

若由 IDE 提交，需讓 IDE 啟動的 Git 繼承此變數。手動更新提示需要 PyYAML；記憶工作流可在缺少 PyYAML 時執行。若 advisory 缺少模組，pre-commit 會列出相關檢查與缺失。

### 路徑 C｜檢查平台生命週期接線

從 Framework checkout 執行，明確指定 Consumer root。下列以 Codex 為例：

```bash
python -m governance_tools.manage_agent_closeout \
  --project-root /path/to/your/repo --format json verify --agent codex
```

Verify 僅核對適用設定，不證明原生 Session 已觸發或結案。先參考 [Hook Coverage Model](docs/hook-coverage-model.md)，再依實際平台及授權安裝或修復。各平台的 hook trust、載入及實際 session artifact 必須另外確認。

### 路徑 D｜更新與查看已導入 Repo 的狀態

```bash
# 預設 dry-run：查看狀態，不修改
python -X utf8 governance_tools/f7_full_update.py \
  --repo /path/to/your/repo \
  --framework-root /path/to/ai-governance-framework \
  --format human
```

輸出包括 `[human_readable_adoption_summary]` 中文導入狀態表，例如：

| 功能 | 狀態（示例） | 這個功能是做什麼 |
|---|---|---|
| Framework checkout | 已可用 | 提供框架工具與規則來源 |
| Lock vs checkout consistency | 不一致 | 核對 lock 與本機 checkout |
| Git hooks | 未導入 | 提交或推送前的適用檢查 |

確認模式、範圍與授權後，再加 `--apply` 走正式更新流程。Final report 必須轉述實際產出的中文表格；手工更新不得宣稱 F-7 completed。

對 Agent 說「幫我更新 AI Governance 到最新」時，請依 [AI_GOVERNANCE_UPDATE_PROTOCOL.md](governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md) 與 [F7_FULL_UPDATE.md](governance/F7_FULL_UPDATE.md)。

## 適用場景

框架特別適合錯誤成本較高、需要清楚驗收紀律的 AI-assisted engineering。以下為已有或已評估的 Domain Contract 方向，不代表每個 repo 已完整接線或達到 full adoption。

| 領域 | Contract / 規則方向 |
|---|---|
| Windows Kernel Driver | IRQL、DPC、pool type、WDK/SDV evidence |
| PCIe Gen5 | LTSSM、協定狀態與 hard stop 方向 |
| Verilog RTL | 前置條件與 L0–L3 證據分級 |
| USB Hub Firmware | Firmware 追溯矩陣與 class request |
| 跨平台桌面工具 | C# / Avalonia 規則包與架構約束 |
| 一般軟體產品 | Task Contract、Scope、CI、Memory 與交付證據 |

自訂 Contract 入口：[examples/](examples/)。

## 本框架不主張（Non-Claims）

- 不保證 AI 語義正確性、production safety 或阻止蓄意繞過工具鏈。
- 不把已安裝、matrix-visible、原生事件存在或注入成功當作已驗證 enforcement。
- 不把 Advisory / Observation 自動升級為阻擋權威，也不把 Receipt 當作 framework correctness 或 governance complete。
- 不宣稱全面 mutation protection、多點 enforcement、持續監控 daemon 或自動 reviewer polling。
- 不把 Model Select 的路由提示當作實際採用模型的證明；不把局部 Token / 操作改善當作端到端淨效益。
- 不自動授予 Commit、Push、Merge、Release、Credential mutation 或其他高風險操作權限。
- 不宣稱所有 Consumer、所有平台、所有入口與所有版本已達到同等生命週期能力。
- 不把 Memory Candidate 當作已採納知識，不把歷史效果當作目前狀態證明。

## 專案結構

```text
ai-governance-framework/
├── GOVERNANCE_ENTRY.md    # canonical governance 入口
├── AGENTS.md             # Workspace / Agent 行為規則
├── PLAN.md               # 唯一工程計畫與能力索引
├── contract.yaml         # 本 repo 的 Contract
├── governance/           # 權威法典、Rule Packs、Fleet 與政策
├── runtime_hooks/        # 平台 Adapters、Dispatcher、Runtime Core
├── .agent/               # 角色、Task Packet、Model Routing 與共用模板
├── governance_tools/     # T0、Model Select、驗證、Closeout、Memory、導入工具
├── memory_pipeline/      # 候選記憶、round trip、supersession、promotion
├── memory/               # 本 repo 的 canonical 工作與知識紀錄
├── validators/           # 領域及規則驗證程式
├── schemas/              # 結構化資料 schema
├── scripts/              # Hook 安裝、Runtime、驗收入口
├── codeburn/             # 用量證據與研究／量測工具
├── artifacts/            # 適用的 runtime、審查與研究證據
├── baselines/            # Consumer 基準模板
├── examples/             # Starter Pack、Contract 與範例
├── tests/                # Framework 測試套件
└── docs/                 # Reviewer、技術說明、Release 與歷史紀錄
```

## 文件索引

| 我想了解 | 文件 |
|---|---|
| Canonical authority 與信任邊界 | [GOVERNANCE_ENTRY.md](GOVERNANCE_ENTRY.md)、[AUTHORITY.md](governance/AUTHORITY.md) |
| 完整技術說明 | [Framework Explainer](docs/ai-governance-framework-explainer.md) |
| 外部 Reviewer 的最短路徑 | [Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md) |
| 日常工具速查 | [governance_tools/README.md](governance_tools/README.md) |
| Hook 與 Runtime | [runtime_hooks/README.md](runtime_hooks/README.md)、[Adapter Contract](runtime_hooks/ADAPTER_CONTRACT.md)、[Hook Coverage Model](docs/hook-coverage-model.md) |
| Model Select | [Model Routing](.agent/model-routing.md)、[Dispatch Safety](docs/model-select-dispatch.md) |
| 角色與任務分工 | [Orchestrator](.agent/roles/orchestrator.md)、[Task Packet](.agent/templates/task_packet.md) |
| 記憶治理 | [Memory Protocol](governance/MEMORY_PROTOCOL.md)、[Memory Pipeline](memory_pipeline/README.md) |
| 合併授權 | [Solo-owner Merge Contract](governance/SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md) |
| 外部 Repo 導入 | [Adoption Model](docs/ADOPTION_MODEL.md)、[External Onboarding SOP](governance/fleet/external_repo_onboarding_sop.md) |
| 更新及 F-7 | [Update Protocol](governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md)、[F-7 Full Update](governance/F7_FULL_UPDATE.md)、[F-7 Updater](docs/fleet/f7-governance-submodule-updater.md) |
| Fleet | [Operational Semantics](governance/fleet/operational_semantics_v1.md) |
| 目前工程目標與能力 | [PLAN.md](PLAN.md)、[CHANGELOG.md](CHANGELOG.md) |

## 貢獻

歡迎 PR。請先讀 [CONTRIBUTING.md](CONTRIBUTING.md) 與 canonical governance 入口。治理 Contract、decision boundary、authority metadata 變更需依適用契約與檢查，包含 `authority_metadata_consistency`（AUTHORITY 表須鏡射 frontmatter）。README 是 reviewer-facing 導覽，不是新的 canonical authority 或修改執行權限的來源。

## License

見 [LICENSE](LICENSE)。

---

## English Summary

**AI Governance Framework** is an event-driven, contract-bound engineering governance framework for AI coding agents. Its goal is to reduce the full cost and time of accepted product delivery without weakening safety, authority, quality or independent review.

The architecture connects native platform adapters and lifecycle hooks with authority loading, bounded memory delivery, task contracts and task packets, model selection (T0–T3), agent orchestration, deterministic tools, artifact-backed validation, independent review, owner-controlled delivery and eligible session closeout. Canonical memory records and reviewed knowledge support future sessions. Diagnostics, usage evidence and consumer adoption tooling provide visibility into actual operation and cost.

**This is an audit framework, not a security boundary.** Installation is not execution, a route recommendation is not proof of actual model use, a test pass is not production safety, and a receipt is not proof of governance completeness. Enforcement is claimed only for explicitly wired and verified scopes. Native lifecycle and dispatch capabilities differ by platform and version. Ordinary Stop, task completion, merge and formal session closeout are separate events.

For a short verification path, see [Reviewer Entrypoint](docs/REVIEWER_ENTRYPOINT.md). For the current capability index and acceptance limits, see [PLAN.md](PLAN.md). For setup, start with [Runtime Hooks](runtime_hooks/README.md), [Tools](governance_tools/README.md) and [Adoption Model](docs/ADOPTION_MODEL.md).
