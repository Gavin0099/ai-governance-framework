#!/usr/bin/env bash
# install-hooks.sh — 安裝 AI Governance Git Hooks
#
# 用法：
#   bash scripts/install-hooks.sh           # 安裝到 Git 使用的 hooks 目錄
#   bash scripts/install-hooks.sh --target /path/to/other/repo
#   bash scripts/install-hooks.sh --dry-run # 只顯示將執行的操作
#
# 安裝的 hooks：
#   pre-commit  — PLAN.md freshness 檢查（CRITICAL 擋 commit）
#   pre-push    — push 前檢查（含每日 memory fail-closed gate）
#
# 解除安裝：
#   路徑請見安裝結束時顯示的解除安裝指令。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOKS_SRC="$SCRIPT_DIR/hooks"
TARGET_REPO="$SCRIPT_DIR/.."
DRY_RUN=false
CODEX_LIFECYCLE=false
PRESERVE_AGENT_DOCS=false
VERIFY_AFTER_INSTALL=true
# Any managed surface that could not be installed sets this. A partial install
# must not report success — the caller has to be able to tell from the exit code.
INSTALL_FAILED=false
REPOSITORY_IDS=()
REPOSITORY_ID_COUNT=0

# ── 參數解析 ──────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        --target)
            TARGET_REPO="$2"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=true
            shift
            ;;
        --codex-lifecycle)
            CODEX_LIFECYCLE=true
            shift
            ;;
        --preserve-agent-docs)
            PRESERVE_AGENT_DOCS=true
            shift
            ;;
        --no-verify)
            VERIFY_AFTER_INSTALL=false
            shift
            ;;
        --repository-id)
            REPOSITORY_IDS+=("$2")
            REPOSITORY_ID_COUNT=$((REPOSITORY_ID_COUNT + 1))
            shift 2
            ;;
        *)
            echo "用法: bash scripts/install-hooks.sh [--target /path/to/repo] [--repository-id owner/repo] [--dry-run] [--no-verify] [--codex-lifecycle] [--preserve-agent-docs]"
            exit 1
            ;;
    esac
done

FRAMEWORK_ROOT="$(realpath "$SCRIPT_DIR/..")"
FRAMEWORK_ROOT_CONFIG_VALUE="$FRAMEWORK_ROOT"
PYTHON_LIB="$FRAMEWORK_ROOT/scripts/lib/python.sh"
HOOK_VALIDATOR="$FRAMEWORK_ROOT/governance_tools/hook_install_validator.py"

# ── 驗證目標 repo ─────────────────────────────────────────────────────────
if [ ! -d "$TARGET_REPO/.git" ] && [ ! -f "$TARGET_REPO/.git" ]; then
    echo "❌ 找不到 .git 目錄或 gitfile: $TARGET_REPO"
    echo "   請確認 --target 路徑是 git repo 根目錄"
    exit 1
fi
if ! TARGET_HOOKS_DIR="$(
    local_git_vars="$(git rev-parse --local-env-vars)" || exit 1
    while IFS= read -r name; do
        unset "$name"
    done <<< "$local_git_vars"
    safe_repo="$(realpath "$TARGET_REPO")"
    if command -v cygpath >/dev/null 2>&1; then
        safe_repo="$(cygpath -am "$safe_repo")"
    fi
    git -c "safe.directory=$safe_repo" -C "$TARGET_REPO" rev-parse --path-format=absolute --git-path hooks
)" ||
    [[ "$TARGET_HOOKS_DIR" == *$'\n'* ]] ||
    [[ "$TARGET_HOOKS_DIR" != /* && "$TARGET_HOOKS_DIR" != [a-zA-Z]:/* ]]; then
    echo "❌ 無法解析 Git hooks 目錄: $TARGET_REPO（需要 Git ≥ 2.31）" >&2
    exit 1
fi
HOOK_CONFIG="$TARGET_HOOKS_DIR/ai-governance-framework-root"

echo "📂 目標 repo: $(realpath "$TARGET_REPO")"
echo "📁 hooks 來源: $HOOKS_SRC"
echo "🏠 framework root: $FRAMEWORK_ROOT"
if [ "$VERIFY_AFTER_INSTALL" = true ]; then
    echo "🔎 安裝後驗證: 啟用"
else
    echo "🔎 安裝後驗證: 停用 (--no-verify)"
fi
echo ""

# ── 共用 Python hook 安裝與覆寫檢查 ───────────────────────────────────────
# Python checks BOTH hooks before writing identity/config files or backups.
# Keep composition, standard-hook upgrade and backup rules in that one path.
if [ ! -f "$PYTHON_LIB" ]; then
    echo "  ❌ 找不到 Python helper，無法安全安裝 hooks: $PYTHON_LIB"
    exit 1
fi
. "$PYTHON_LIB"
if ! set_python_cmd; then
    echo "  ❌ 找不到 Python，無法安全安裝 hooks"
    print_python_resolution_help "install-hooks"
    exit 1
fi
HOOK_ARGS=(
    --repo "$(realpath "$TARGET_REPO")"
    --framework-root "$FRAMEWORK_ROOT"
    --hooks-only
)
if [ "$DRY_RUN" = true ]; then
    HOOK_ARGS+=(--dry-run)
fi
if [ "$CODEX_LIFECYCLE" = true ]; then
    HOOK_ARGS+=(--codex-lifecycle)
fi
if [ "$REPOSITORY_ID_COUNT" -gt 0 ]; then
    for repository_id in "${REPOSITORY_IDS[@]}"; do
        HOOK_ARGS+=(--repository-id "$repository_id")
    done
fi
# A refused install or dry-run must not even create Python bytecode caches.
if ! PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$FRAMEWORK_ROOT" "${PYTHON_CMD[@]}" -m governance_tools.hook_installer "${HOOK_ARGS[@]}"; then
    echo "  ❌ Git hooks 安裝失敗；停止部署 Copilot surface"
    exit 1
fi

INSTALLED=0
SKIPPED=0
for hook_name in pre-commit pre-push; do
    if [ -f "$HOOKS_SRC/$hook_name" ]; then
        INSTALLED=$((INSTALLED + 1))
        if [ "$DRY_RUN" = true ]; then
            echo "  [dry-run] 安裝 $hook_name → $TARGET_HOOKS_DIR/$hook_name"
        fi
    else
        SKIPPED=$((SKIPPED + 1))
    fi
done

if [ "$DRY_RUN" = true ]; then
    echo "  [dry-run] 建立/合併 external-tree repository identity config"
    echo "  [dry-run] 寫入 framework root 設定 → $HOOK_CONFIG"
    echo "            內容: $FRAMEWORK_ROOT_CONFIG_VALUE"
else
    echo "  ✅ 安裝 Git hooks、framework root 與 repository identity config"
    echo "  ℹ️  請檢視並提交 governance/external-tree-inventory-guard.json"
fi

# ── 部署 Copilot instructions ──────────────────────────────────────────────
COPILOT_TEMPLATE="$FRAMEWORK_ROOT/governance/copilot-instructions-template.md"
COPILOT_DST="$TARGET_REPO/.github/copilot-instructions.md"

deploy_copilot_instructions() {
    if [ ! -f "$COPILOT_TEMPLATE" ]; then
        echo "⚠️  跳過 copilot-instructions（template 不存在: $COPILOT_TEMPLATE）"
        return
    fi

    # 建立 .github/ 目錄（若不存在）
    local github_dir
    github_dir="$(dirname "$COPILOT_DST")"
    if [ "$DRY_RUN" = true ]; then
        echo "  [dry-run] 部署 .github/copilot-instructions.md → $COPILOT_DST"
    else
        mkdir -p "$github_dir"
        # 合併由 Python installer 執行：只覆寫 managed block，保留 consumer 自訂內容。
        # 兩個 installer 共用同一份合併邏輯，避免 shell 與 Python 版本行為分歧。
        . "$PYTHON_LIB"
        if ! set_python_cmd; then
            echo "  ❌ 找不到 Python，無法合併 copilot-instructions（managed block 需要 Python）"
            print_python_resolution_help "install-hooks"
            INSTALL_FAILED=true
            return
        fi
        local copilot_args=(--copilot-only)
        if [ "$PRESERVE_AGENT_DOCS" = true ]; then
            copilot_args+=(--preserve-agent-docs)
        fi
        if PYTHONPATH="$FRAMEWORK_ROOT" "${PYTHON_CMD[@]}" -m governance_tools.hook_installer \
            --repo "$(realpath "$TARGET_REPO")" \
            --framework-root "$FRAMEWORK_ROOT" \
            "${copilot_args[@]}"; then
            echo "  ✅ 部署 .github/copilot-instructions.md 與 lifecycle hooks（managed）"
            echo "  ℹ️  請執行: git add .github && git commit -m 'chore: add AI Governance Copilot surface'"
        else
            # 只有 instructions 的 managed block 保證未被修改：Python installer
            # 在合併被拒時不寫入該檔。lifecycle 檔在同一次呼叫中可能已經更新或
            # 已建立備份，因此不能一併宣稱「未修改」。
            echo "  ❌ Copilot surface 合併失敗"
            echo "     instructions 未修改；其他 surface 可能已部分更新或已建立備份"
            echo "     請檢查 .github/ 下的 *.bak.* 與 .github/hooks/ 內容後再重跑"
            INSTALL_FAILED=true
            return
        fi
    fi
    INSTALLED=$((INSTALLED + 1))
}

deploy_copilot_instructions

# Copilot lifecycle hooks are deployed by the same Python call above
# (--copilot-only). Reimplementing the backup rules here is what let an
# edited lifecycle file be overwritten with no backup.

echo ""
if [ "$DRY_RUN" = true ]; then
    echo "[dry-run] 完成（未實際修改）"
    echo "  將安裝: $INSTALLED 個 hooks，跳過: $SKIPPED 個"
elif [ "$INSTALL_FAILED" = true ]; then
    echo "❌ 安裝未完成（partial install）"
    echo "   已安裝: $INSTALLED 個 hooks，跳過: $SKIPPED 個"
    echo "   上方標記 ❌ 的項目未套用；請修正後重跑，不要當作已安裝。"
    exit 1
else
    echo "✅ 安裝完成"
    echo "   已安裝: $INSTALLED 個 hooks，跳過: $SKIPPED 個"
    echo ""
    if [ "$VERIFY_AFTER_INSTALL" = true ] && [ -f "$PYTHON_LIB" ] && [ -f "$HOOK_VALIDATOR" ]; then
        . "$PYTHON_LIB"
        if set_python_cmd; then
            echo "🔎 驗證 hook 安裝狀態："
            # Verification stays advisory (pre-existing behaviour): it reports
            # warnings for surfaces this script does not install.
            "${PYTHON_CMD[@]}" "$HOOK_VALIDATOR" --repo "$(realpath "$TARGET_REPO")" || true
            echo ""
        else
            echo "⚠️  找不到 Python，略過 hook_install_validator"
            echo ""
        fi
    fi
    
    echo "📋 驗證："
    echo "   cat $TARGET_HOOKS_DIR/pre-commit"
    echo "   $FRAMEWORK_ROOT/governance_tools/hook_install_validator.py --repo $(realpath "$TARGET_REPO")"
    echo ""
    echo "🧪 測試："
    echo "   git commit --allow-empty -m 'test hook'"
    echo ""
    echo "🗑️  解除安裝："
    echo "   rm $TARGET_HOOKS_DIR/pre-commit $TARGET_HOOKS_DIR/pre-push $HOOK_CONFIG"
fi
