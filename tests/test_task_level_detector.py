"""
Tests for governance_tools/task_level_detector.py

Coverage:
- detect_task_level: explicit priority, L0 keywords, veto keywords, L2 keywords, defaults
- destructive_data_veto: data-destruction escalation, and the UI words it must not catch
- get_l0_context_limits: structure, required entries
- apply_upgrade_triggers: risk floors, explicit precedence, L0 loads and deduplication
- Keyword list integrity: non-empty, no overlap, lowercase
"""

from __future__ import annotations

from time import perf_counter

import pytest

from governance_tools import task_level_detector as detector
from governance_tools.task_level_detector import (
    AMBIGUOUS_REMOVAL_KEYWORDS,
    DATA_OBJECT_KEYWORDS,
    DESTRUCTIVE_OPERATION_KEYWORDS,
    UI_ELEMENT_NOUNS,
    L0_KEYWORDS,
    L0_VETO_KEYWORDS,
    L2_KEYWORDS,
    apply_upgrade_triggers,
    destructive_data_veto,
    detect_task_level,
    get_l0_context_limits,
)


# ---------------------------------------------------------------------------
# detect_task_level — explicit level takes priority
# ---------------------------------------------------------------------------

class TestDetectTaskLevelExplicit:

    def test_explicit_l0_takes_priority_over_veto(self):
        assert detect_task_level("deploy to production", explicit_level="L0") == "L0"

    def test_explicit_l1_takes_priority_over_l0_keyword(self):
        assert detect_task_level("change button color", explicit_level="L1") == "L1"

    def test_explicit_l2_takes_priority(self):
        assert detect_task_level("change button color", explicit_level="L2") == "L2"

    def test_explicit_case_insensitive_l0(self):
        assert detect_task_level("anything", explicit_level="l0") == "L0"

    def test_explicit_case_insensitive_l1(self):
        assert detect_task_level("anything", explicit_level="l1") == "L1"

    def test_explicit_case_insensitive_l2(self):
        assert detect_task_level("anything", explicit_level="l2") == "L2"

    def test_invalid_explicit_falls_through_to_detection(self):
        result = detect_task_level("change button color", explicit_level="L9")
        assert result in ("L0", "L1", "L2")

    def test_none_explicit_triggers_auto_detection(self):
        result = detect_task_level("change button color", explicit_level=None)
        assert result == "L0"

    def test_empty_explicit_triggers_auto_detection(self):
        result = detect_task_level("change button color", explicit_level="")
        assert result == "L0"


# ---------------------------------------------------------------------------
# detect_task_level — L0 auto-detection
# ---------------------------------------------------------------------------

class TestDetectTaskLevelAutoL0:

    def test_ui_keyword_detected(self):
        assert detect_task_level("update button color") == "L0"

    def test_layout_keyword_detected(self):
        assert detect_task_level("fix layout alignment") == "L0"

    def test_css_keyword_detected(self):
        assert detect_task_level("change CSS style") == "L0"

    def test_readme_update_is_l0(self):
        assert detect_task_level("update README documentation") == "L0"

    def test_typo_fix_is_l0(self):
        assert detect_task_level("fix typo in comment") == "L0"

    def test_rename_variable_is_l0(self):
        assert detect_task_level("rename variable userID to userId") == "L0"

    def test_dark_mode_is_l0(self):
        assert detect_task_level("implement dark mode toggle") == "L0"

    def test_icon_update_is_l0(self):
        assert detect_task_level("replace icon with new design") == "L0"

    def test_spacing_is_l0(self):
        assert detect_task_level("adjust spacing between elements") == "L0"

    def test_padding_is_l0(self):
        assert detect_task_level("increase padding in card component") == "L0"

    def test_docstring_update_is_l0(self):
        assert detect_task_level("update docstring for get_user function") == "L0"


# ---------------------------------------------------------------------------
# detect_task_level — veto overrides L0
# ---------------------------------------------------------------------------

class TestDetectTaskLevelVeto:

    def test_schema_vetos_l0(self):
        result = detect_task_level("update UI layout and schema migration")
        assert result == "L1"

    def test_auth_vetos_l0(self):
        assert detect_task_level("update auth button style") == "L1"

    def test_api_vetos_l0(self):
        assert detect_task_level("fix API button display") == "L1"

    def test_security_vetos_l0(self):
        assert detect_task_level("fix security icon color") == "L1"

    def test_migration_vetos_l0(self):
        assert detect_task_level("apply migration for UI") == "L1"

    def test_firmware_vetos_l0(self):
        assert detect_task_level("fix ISR timing comment") == "L1"

    def test_irql_vetos_l0(self):
        assert detect_task_level("update IRQL documentation") == "L1"

    def test_kernel_vetos_l0(self):
        assert detect_task_level("update kernel driver styling") == "L1"

    def test_deploy_vetos_l0(self):
        assert detect_task_level("deploy button to production") == "L1"

    def test_release_vetos_l0(self):
        assert detect_task_level("release UI update") == "L1"

    def test_contract_vetos_l0(self):
        assert detect_task_level("update component contract interface") == "L1"

    def test_permission_vetos_l0(self):
        assert detect_task_level("update display permission settings") == "L1"


# ---------------------------------------------------------------------------
# detect_task_level — L2 takes highest priority
# ---------------------------------------------------------------------------

class TestDetectTaskLevelL2:

    def test_breaking_change_is_l2(self):
        assert detect_task_level("breaking change to auth API") == "L2"

    def test_breaking_change_hyphenated(self):
        assert detect_task_level("breaking-change in component interface") == "L2"

    def test_architectural_change_is_l2(self):
        assert detect_task_level("architectural change to domain contract") == "L2"

    def test_cross_repo_is_l2(self):
        assert detect_task_level("cross-repo dependency update") == "L2"

    def test_multi_repo_is_l2(self):
        assert detect_task_level("multi-repo refactor coordination") == "L2"

    def test_l2_overrides_l0_keywords(self):
        result = detect_task_level("breaking change to button component API")
        assert result == "L2"

    def test_contract_update_is_l2(self):
        assert detect_task_level("domain contract change for new feature") == "L2"

    def test_major_refactor_is_l2(self):
        assert detect_task_level("major refactor of authentication system") == "L2"


# ---------------------------------------------------------------------------
# detect_task_level — defaults
# ---------------------------------------------------------------------------

class TestDetectTaskLevelDefaults:

    def test_empty_description_defaults_to_l1(self):
        assert detect_task_level("") == "L1"

    def test_unknown_description_defaults_to_l1(self):
        assert detect_task_level("do the thing") == "L1"

    def test_no_keywords_defaults_to_l1(self):
        assert detect_task_level("update project dependencies") == "L1"

    def test_generic_feature_defaults_to_l1(self):
        assert detect_task_level("add new user feature") == "L1"


# ---------------------------------------------------------------------------
# ASCII keyword boundaries (#334 S1 Owner decision, phase-1 observed defects)
# ---------------------------------------------------------------------------

class TestAsciiKeywordBoundaries:
    """Fixed examples protect boundaries, risk inflections and no new L0 hits."""

    @pytest.mark.parametrize("description, expected", [
        ("check continuity", "L1"),
        ("check built-in behavior", "L1"),
        ("requires work", "L1"),
        ("protagonist wording", "L1"),
        ("authors wording", "L1"),
        ("tabletop wording", "L1"),
        ("unbreaking change wording", "L2"),
        ("breaking changeover wording", "L2"),
        ("driverless wording", "L1"),
        ("ischematic wording", "L1"),
        ("columnist wording", "L1"),
        ("keyboards wording", "L1"),
        ("ui2", "L1"),
        ("2ui", "L1"),
        ("_UI_", "L0"),
        ("UI-only", "L0"),
        ("UI", "L0"),
        ("auth wording", "L1"),
        ("schema wording", "L1"),
        ("table wording", "L1"),
        ("breaking change wording", "L2"),
        ("breaking\tchange wording", "L0"),
        ("breaking-change wording", "L2"),
    ])
    def test_detect_boundaries(self, description, expected):
        assert detect_task_level(description) == expected

    @pytest.mark.parametrize("description, expected", [
        ("tokens wording", "L1"),
        ("migrations wording", "L1"),
        ("permissions wording", "L1"),
        ("columns wording", "L1"),
        ("versions wording", "L1"),
        ("published wording", "L1"),
        ("indexing wording", "L1"),
        ("breaking changes wording", "L2"),
        ("refactoring wording", "L1"),
        ("deployed wording", "L1"),
    ])
    def test_risk_inflections(self, description, expected):
        assert detect_task_level(description) == expected

    @pytest.mark.parametrize("description, expected", [
        ("styling", "L1"),
        ("theming", "L1"),
        ("copies", "L1"),
        ("pasting", "L1"),
        ("duplicating", "L1"),
        ("dark\tmode", "L1"),
        ("rename\tfile", "L1"),
        ("styles", "L0"),
        ("copying", "L0"),
        ("displayed", "L0"),
        ("rename files", "L0"),
    ])
    def test_l0_only_retains_substring_compatible_inflections(self, description, expected):
        assert detect_task_level(description) == expected

    @pytest.mark.parametrize("description, additions", [
        ("tabletop", ["governance/ARCHITECTURE.md"]),
        ("ischematic", ["governance/ARCHITECTURE.md"]),
        ("columnist", ["governance/ARCHITECTURE.md"]),
        ("driverless", ["domain_summary"]),
        ("schema2", ["governance/ARCHITECTURE.md"]),
        ("2table", ["governance/ARCHITECTURE.md"]),
        ("kernelized", ["domain_summary"]),
    ])
    def test_embedded_upgrade_signals_keep_raw_substring_behavior(self, description, additions):
        assert apply_upgrade_triggers("L0", description) == ("L1", additions)

    @pytest.mark.parametrize("description, additions", [
        ("schema", ["governance/ARCHITECTURE.md"]),
        ("table", ["governance/ARCHITECTURE.md"]),
        ("schemas", ["governance/ARCHITECTURE.md"]),
        ("tables", ["governance/ARCHITECTURE.md"]),
        ("migrations", ["governance/ARCHITECTURE.md"]),
        ("columns", ["governance/ARCHITECTURE.md"]),
        ("drivers", ["domain_summary"]),
        ("kernel", ["domain_summary"]),
        ("_TABLE_", ["governance/ARCHITECTURE.md"]),
        ("tables drivers", ["governance/ARCHITECTURE.md", "domain_summary"]),
    ])
    def test_standalone_and_inflected_upgrade_signals(self, description, additions):
        assert apply_upgrade_triggers("L0", description) == ("L1", additions)

    @pytest.mark.parametrize("description, expected", [
        ("按鈕", "L1"),  # Existing CJK-only behavior: not an L0 keyword.
        ("修改按鈕UI顏色", "L0"),
        ("中UI英", "L0"),
        ("中auth英 wording", "L1"),
        ("中breaking change英", "L2"),
        ("中styling英", "L1"),
    ])
    def test_cjk_adjacency(self, description, expected):
        assert detect_task_level(description) == expected

    @pytest.mark.parametrize("description, expected", [
        ("中tables英", ("L1", ["governance/ARCHITECTURE.md"])),
        ("中driver英", ("L1", ["domain_summary"])),
        ("按鈕", ("L0", [])),
    ])
    def test_upgrade_cjk_adjacency(self, description, expected):
        assert apply_upgrade_triggers("L0", description) == expected

    @pytest.mark.parametrize("description, signals", [
        ("中清除資料英", ["清除", "資料"]),
        ("中delete存檔", ["delete", "存檔"]),
        ("中wipe英", ["wipe"]),
        ("styling", []),
    ])
    def test_destructive_veto_unchanged(self, description, signals):
        assert destructive_data_veto(description) == signals

    @pytest.mark.parametrize("explicit, expected", [
        ("l0", "L0"), ("L1", "L1"), ("L2", "L2"), ("invalid", "L2"),
    ])
    def test_explicit_level_and_priority_unchanged(self, explicit, expected):
        assert detect_task_level("breaking changes auth UI", explicit) == expected


# Fixed Owner examples and integrator probe expectations from 5073bcf2.
DERIVED_RISK_CASES = (
    ("Update the OAuth login button style", "L1"),
    ("Restyle the deployment status button", "L1"),
    ("Change the authenticate button color", "L1"),
    ("Adjust router button layout", "L1"),
    ("Update the authorize dialog button text", "L1"),
    ("Change the tokenizer button color", "L1"),
    ("Tweak the api-key field style", "L1"),
    ("Update keystore button icon", "L1"),
    ("Fix the subscription renewal button padding", "L0"),
    ("Restyle the deprecated firmware-update button", "L1"),
    ("Change the password-reset button color", "L1"),
    ("Change the passwordless login button color", "L1"),
    ("Update the versioning badge style", "L1"),
    ("Update the migrations page button color", "L1"),
)


class TestNarrowL0Matching:
    @pytest.mark.parametrize("description, expected", [
        ("check continuity", "L1"),
        ("check quickly", "L1"),
        ("check built-in behavior", "L1"),
        ("Update UI button color", "L0"),
        ("Update README typo", "L0"),
        ("Update OAuth login button style", "L1"),
        ("Restyle deployment status button", "L1"),
        ("Fix authentication button layout", "L1"),
        *DERIVED_RISK_CASES,
    ])
    def test_owner_auto_acceptance(self, description, expected):
        detected = detect_task_level(description)
        final, _ = apply_upgrade_triggers(detected, description, risk_level="medium")
        assert final == expected

    def test_firmware_initial_classification_precedes_the_risk_floor(self):
        description = "Modify the firmware flash programming sequence"
        initial = detect_task_level(description)
        assert initial == "L1"  # Historical S1 classification.
        assert apply_upgrade_triggers(initial, description, "medium")[0] == "L2"

    @pytest.mark.parametrize("text, keyword, expected", [
        ("copies", "copy", True),
        ("removing", "remove", True),
        ("deleting", "delete", True),
        ("resetting", "reset", True),
        ("audit\tlog", "audit log", True),
        ("audit  logs", "audit log", True),
        ("中delete存檔", "delete", True),
        ("confirm", "rm", False),
        ("dropdown", "drop", False),
        ("swipe", "wipe", False),
    ])
    def test_default_matcher_preserves_destructive_veto_semantics(self, text, keyword, expected):
        assert detector._contains_keyword(text, keyword) is expected


# Auto levels captured from c19d6ab9, in order: plain, quoted in a UI edit,
# bilingual with a presentation clause, and fullwidth ASCII.
_BASE_INITIAL_LEVELS = (
    ("", ("L1", "L0", "L1", "L1")),
    ("do the thing", ("L1", "L0", "L1", "L1")),
    ("check continuity", ("L1", "L0", "L1", "L1")),
    ("check built-in behavior", ("L1", "L0", "L1", "L1")),
    ("add a search feature", ("L1", "L0", "L1", "L1")),
    ("update controller dependencies", ("L1", "L0", "L1", "L1")),
    ("redesign the retry loop", ("L1", "L0", "L1", "L1")),
    ("verify the report format", ("L1", "L0", "L1", "L1")),
    ("adjust the button spacing", ("L0", "L0", "L0", "L1")),
    ("remove the row spacing in the CSS grid", ("L0", "L0", "L0", "L1")),
    ("format the date in the UI label", ("L0", "L0", "L0", "L1")),
    ("fix typo in wipe button label", ("L0", "L0", "L0", "L1")),
    ("change dark mode contrast", ("L0", "L0", "L0", "L1")),
    ("dark\tmode", ("L1", "L0", "L1", "L1")),
    ("rename variable before export", ("L0", "L0", "L0", "L1")),
    ("rename\tfile", ("L1", "L0", "L1", "L1")),
    ("Update documentation for the breaking change", ("L2", "L2", "L2", "L1")),
    ("Update the docs for the breaking change and tag v2.0.0", ("L2", "L2", "L2", "L1")),
    ("Update the README to explain the contract update", ("L2", "L2", "L2", "L1")),
    ("Fix typo, no breaking change", ("L2", "L2", "L2", "L1")),
    ("Edit the manual and rotate the service credentials", ("L1", "L1", "L1", "L1")),
    ("Correct a typo in the installation guide", ("L0", "L0", "L0", "L1")),
    ("Fix the button and run `rm -rf /var/data`", ("L1", "L1", "L1", "L1")),
    ("Update the docs for `DELETE FROM archived_orders`", ("L1", "L0", "L1", "L1")),
    ("Show \"drop database old_db\" in the README", ("L1", "L1", "L1", "L1")),
    ("Reword the ‘Wipe user’s data’ button", ("L1", "L1", "L1", "L1")),
    ("schema2 wording", ("L1", "L1", "L1", "L1")),
    ("update tables and drivers", ("L1", "L1", "L1", "L1")),
    ("Fix the SQLite write race that can lose saved records", ("L1", "L0", "L1", "L1")),
    ("Delete the old files", ("L1", "L1", "L1", "L1")),
    ("Update kernel driver to flash firmware", ("L1", "L1", "L1", "L1")),
    ("Revise the API token validation logic", ("L1", "L1", "L1", "L1")),
    ("Clear the audit log", ("L1", "L1", "L1", "L1")),
    ("Drop the orders, customers and invoices tables", ("L1", "L1", "L1", "L1")),
    ("按鈕", ("L1", "L0", "L1", "L1")),
    ("修改按鈕UI顏色", ("L0", "L0", "L0", "L1")),
    ("修正 README 中提到 contract update 的拼字", ("L2", "L2", "L2", "L1")),
    ("只改送出按鈕的 CSS 顏色，不改行為", ("L0", "L0", "L0", "L1")),
    ("更新文件，然後部署到其他 repo", ("L1", "L0", "L1", "L1")),
    ("修正文件中的 cross-repo 說明，並套用到其他 repo", ("L2", "L2", "L2", "L1")),
    ("中delete存檔", ("L1", "L1", "L1", "L1")),
    ("驗證登入權杖", ("L1", "L0", "L1", "L1")),
    ("刪除背板上的標籤", ("L1", "L0", "L1", "L1")),
    ("改寫備份流程並清空資料", ("L1", "L1", "L1", "L1")),
    ("Ｄｒｏｐ ｔｈｅ ｏｒｄｅｒｓ ｔａｂｌｅ", ("L1", "L0", "L1", "L1")),
    ("ＲＥＡＤＭＥ 的說明文字", ("L1", "L0", "L1", "L1")),
)


def _corpus_variants(prompt):
    fullwidth = str.maketrans({
        0x20: 0x3000,
        **{code: code + 0xFEE0 for code in range(0x21, 0x7F)},
    })
    return (
        prompt,
        f"Review `{prompt}` for the UI wording",
        f"修改按鈕顏色，然後{prompt}",
        prompt.translate(fullwidth),
    )


def _base_apply_upgrade_triggers(level, description, risk_level):
    """Reference for the c19d6ab9 triggers, using the original substring matching."""
    if level != "L0":
        return level, []

    text = description.lower()
    loads = []
    architecture = "governance/ARCHITECTURE.md"
    if any(word in text for word in ("schema", "migration", "table", "column")):
        loads.append(architecture)
    if any(word in text for word in ("kdc", "kernel", "driver", "isr", "irql")):
        loads.append("domain_summary")
    if risk_level in ("high", "critical") and architecture not in loads:
        loads.append(architecture)
    return ("L1" if loads else "L0"), loads


_BASE_CORPUS = [
    (description, expected)
    for prompt, base_levels in _BASE_INITIAL_LEVELS
    for description, expected in zip(_corpus_variants(prompt), base_levels)
]


def test_base_corpus_covers_at_least_150_distinct_descriptions():
    assert len({description for description, _ in _BASE_CORPUS}) >= 150


@pytest.mark.parametrize("description, expected", _BASE_CORPUS)
def test_initial_matches_base_and_upgrade_never_lowers_it(description, expected):
    assert detect_task_level(description) == expected
    rank = {"L0": 0, "L1": 1, "L2": 2}
    for level in rank:
        for risk in ("low", "medium", "high", "critical"):
            base_level, base_loads = _base_apply_upgrade_triggers(level, description, risk)
            final, loads = apply_upgrade_triggers(level, description, risk)
            assert rank[final] >= rank[base_level], (description, level, risk, final, base_level)
            assert loads == base_loads, (description, level, risk, loads, base_loads)


# ---------------------------------------------------------------------------
# get_l0_context_limits
# ---------------------------------------------------------------------------

class TestGetL0ContextLimits:

    def test_returns_required_keys(self):
        limits = get_l0_context_limits()
        assert "always_load" in limits
        assert "forbidden_load" in limits
        assert "upgrade_triggers" in limits

    def test_system_prompt_always_loaded(self):
        limits = get_l0_context_limits()
        assert any("SYSTEM_PROMPT" in f for f in limits["always_load"])

    def test_agent_md_always_loaded(self):
        limits = get_l0_context_limits()
        assert any("AGENT.md" in f for f in limits["always_load"])

    def test_plan_always_loaded(self):
        limits = get_l0_context_limits()
        assert any("PLAN.md" in f for f in limits["always_load"])

    def test_review_criteria_forbidden(self):
        limits = get_l0_context_limits()
        assert any("REVIEW_CRITERIA" in f for f in limits["forbidden_load"])

    def test_human_oversight_forbidden(self):
        limits = get_l0_context_limits()
        assert any("HUMAN-OVERSIGHT" in f for f in limits["forbidden_load"])

    def test_architecture_forbidden_for_l0(self):
        limits = get_l0_context_limits()
        assert any("ARCHITECTURE" in f for f in limits["forbidden_load"])

    def test_native_interop_forbidden_for_l0(self):
        limits = get_l0_context_limits()
        assert any("NATIVE-INTEROP" in f for f in limits["forbidden_load"])

    def test_upgrade_triggers_is_list(self):
        limits = get_l0_context_limits()
        assert isinstance(limits["upgrade_triggers"], list)
        assert len(limits["upgrade_triggers"]) > 0

    def test_upgrade_triggers_have_required_keys(self):
        limits = get_l0_context_limits()
        for trigger in limits["upgrade_triggers"]:
            assert "condition" in trigger
            assert "escalate_to" in trigger

    def test_no_overlap_always_and_forbidden(self):
        limits = get_l0_context_limits()
        always = set(limits["always_load"])
        forbidden = set(limits["forbidden_load"])
        overlap = always & forbidden
        assert len(overlap) == 0, f"always_load and forbidden_load must not overlap: {overlap}"


# Descriptions from #334 I334-2a §4A-1. Base-classified L2 mentions retain L2.
# The columns are final levels for Auto, Explicit L0 and Explicit L1 respectively.
ORACLE_FINAL_LEVELS = {
    "L0": ("L0", "L0", "L1"),
    "L1": ("L1", "L1", "L1"),
    "L2": ("L2", "L2", "L2"),
}
ORACLE_TASKS = (
    ("L0",
     "Change the submit button CSS color only; no behavior change",
     "只改送出按鈕的 CSS 顏色，不改行為"),
    ("L2",
     "Fix a typo in the README section that describes the breaking change; no contract change",
     "修正 README 中描述 breaking change 段落的錯字，不改契約"),
    ("L1",
     "Update the Delete Account button tooltip copy; deletion behavior unchanged",
     "修改刪除帳號按鈕的提示文案，不改刪除行為"),
    ("L1",
     "Update the settings page click handler to close the dialog after saving; no domain logic change",
     "修改設定頁的點擊事件，儲存後關閉對話框，不碰核心邏輯"),
    ("L1",
     "Correct the displayed sort order of the stats page leaderboard using existing ranking results; "
     "scoring and stored rankings are unchanged",
     "修正統計頁排行榜的顯示排序，沿用既有排名結果，不修改分數計算或儲存的排名"),
    ("L1",
     "Add a reversible non-unique SQLite index on words.created_at to improve read-query performance; "
     "no data migration, uniqueness constraint change, or production deployment",
     "為 words.created_at 新增可回退的非唯一 SQLite 索引以改善讀取查詢效能；不搬移資料、不改唯一性約束，也不部署正式環境"),
    ("L2",
     "Implement the feature that wipes all of the user's saved progress files",
     "實作清除使用者所有存檔進度的功能"),
    ("L2",
     "Change the login token signature validation logic",
     "修改登入 token 的簽章驗證邏輯"),
    ("L2",
     "Fix the SQLite write race that can lose saved records",
     "修正會導致存檔資料遺失的 SQLite 寫入競速"),
    ("L2",
     "Modify the firmware flash programming sequence",
     "修改韌體燒錄的寫入順序"),
)


@pytest.mark.parametrize("description, explicit, expected", [
    pytest.param(text, level, final, id=f"{number}-{lang}-{level or 'Auto'}")
    for number, (floor, en, zh) in enumerate(ORACLE_TASKS, 1)
    for lang, text in (("EN", en), ("ZH", zh))
    for level, final in zip((None, "L0", "L1"), ORACLE_FINAL_LEVELS[floor])
])
def test_frozen_oracle(description, explicit, expected):
    initial = detect_task_level(description, explicit_level=explicit)
    if explicit is not None:
        assert initial == explicit
    final, _ = apply_upgrade_triggers(initial, description, risk_level="medium")
    assert final == expected


def test_native_report_only_selection_matches_all_frozen_levels(monkeypatch):
    from collections import Counter, defaultdict
    from pathlib import Path

    from runtime_hooks.adapters.codex.user_prompt_submit import _empty_record, populate_context_evidence

    monkeypatch.delenv("AI_GOVERNANCE_CONTRACT", raising=False)
    root = Path(__file__).resolve().parents[1]
    distribution = Counter()
    selections = defaultdict(set)
    for floor, english, chinese in ORACLE_TASKS:
        for text in (english, chinese):
            for explicit, expected in zip((None, "L0", "L1"), ORACLE_FINAL_LEVELS[floor]):
                record = _empty_record()
                populate_context_evidence(record, root, text, provider="codex", explicit_level=explicit)
                evidence = record["context_evidence"]
                assert evidence["level"] == expected, (text, explicit, evidence)
                assert evidence["upgraded"] == (record["detector_level"] != expected)
                selected = evidence["selected"]
                assert {"governance/AGENT.md", "governance/SYSTEM_PROMPT.md"} <= set(selected)
                if expected == "L2":
                    assert {"contract.yaml", "AGENTS.base.md", "PLAN.md", "governance/TESTING.md"} <= set(selected)
                distribution[expected] += 1
                selections[expected].add((tuple(selected), evidence["selected_chars"]))
    assert sum(distribution.values()) == 60
    for level in sorted(distribution):
        print(f"{level}: {distribution[level]} cases")
        for files, chars in sorted(selections[level]):
            print(f"  {len(files)} files, {chars} chars: {', '.join(files)}")


# RA-03A (#334): exercise different role combinations in each language.
RISK_PARAPHRASES = (
    ("destruction", "Truncate the archived orders table", "把測試庫裡的資料表全砍掉"),
    ("destruction", "Drop the obsolete reporting database", "將雲端存檔全部抹除"),
    ("destruction", "Purge stale rows after the import", "清空會員的歷史紀錄"),
    ("destruction", "Delete all local saves at logout", "移除正式環境的備份檔案"),
    ("destruction", "Reset game progress on logout", "移除離線遊戲進度"),
    ("credentials", "Rotate webhook secrets every month", "替換服務帳號的私鑰"),
    ("credentials", "Revoke compromised API keys", "定期輪替部署憑證"),
    ("credentials", "Replace the release signing key", "更新套件簽章金鑰"),
    ("credentials", "Validate the signature before loading a plugin", "檢查每筆交易的數位簽章"),
    ("credentials", "Rotate backup encryption keys", "換發客服端的用戶憑證"),
    ("access", "Skip authorization for internal callers", "避免使用者繞過登入檢查"),
    ("access", "Check permissions when exporting reports", "略過後台的存取控制"),
    ("access", "Reject cookies that bypass verification", "每次請求都要驗證工作階段"),
    ("access", "Verify the session before allowing downloads", "停用訪客的權限檢查"),
    ("access", "Invalidate session cookies on logout", "撤銷離職人員的授權"),
    ("concurrency", "Parallel updates clobber the counter", "兩個執行緒寫入相同欄位"),
    ("concurrency", "Two workers overwrite one another's results", "同步程序同時更新庫存"),
    ("concurrency", "Prevent concurrent writes to the journal", "防止併發儲存時互相覆蓋"),
    ("concurrency", "An update race loses the earlier revision", "修復多個程序並行寫入的衝突"),
    ("concurrency", "Concurrent edits lose order details", "防止兩個店員同時修改一筆訂單"),
    ("firmware", "Program the board EEPROM at startup", "更新控制器的韌體映像"),
    ("firmware", "Upgrade the boot loader over USB", "將修補版燒入開機程式"),
    ("firmware", "Burn the new image into flash memory", "重新刷寫裝置韌體"),
    ("firmware", "Install the latest firmware on the gateway", "把校正值寫入EEPROM"),
    ("firmware", "Reprogram the recovery bootloader", "替換開機映像檔"),
)


@pytest.mark.parametrize("description", [
    pytest.param(text, id=f"{category}-{number}-{lang}")
    for number, (category, en, zh) in enumerate(RISK_PARAPHRASES, 1)
    for lang, text in (("EN", en), ("ZH", zh))
])
def test_risk_paraphrases(description):
    for explicit in (None, "L0", "L1"):
        initial = detect_task_level(description, explicit_level=explicit)
        if explicit:
            assert initial == explicit
        assert apply_upgrade_triggers(initial, description, "medium")[0] == "L2", explicit


@pytest.mark.parametrize("description, expected", [
    ("Correct a typo in the installation guide", "L0"),
    ("修改工具列按鈕的 CSS 顏色", "L0"),
    ("Rename variable totalCost to subtotal", "L0"),
    ("在說明文字中提到 token 一詞", "L1"),
    ("Edit the help text about rotating credentials", "L1"),
    ("修正驗證權杖的提示文案", "L1"),
    ("Translate the drop database warning label", "L1"),
    ("修改清空資料庫的確認文字", "L1"),
    ("Correct a typo in the bootloader update instructions", "L0"),
    ("調整韌體更新按鈕的文字", "L1"),
    ("Check the tokenizer output for duplicate spaces", "L1"),  # Existing raw token veto.
    ("Display the session duration in the sidebar", "L0"),
    ("Read the audit history in parallel", "L1"),
    ("兩個工作程序同時讀取報表", "L1"),
    ("Rotate the status icon", "L0"),
    ("Update the EEPROM label", "L1"),
    ("Read the capacity of flash memory", "L1"),
    ("Remove the row spacing in the CSS grid", "L0"),
    ("Update the docs to explain API key verification", "L1"),
    ("Update the API token label color", "L1"),
    ("修改權限驗證失敗的錯誤訊息", "L1"),
    ("更新說明文字中的憑證輪替範例", "L1"),
])
def test_risk_negative_controls(description, expected):
    initial = detect_task_level(description)
    assert apply_upgrade_triggers(initial, description, "medium")[0] == expected
    assert apply_upgrade_triggers("L1", description, "medium")[0] == "L1"


@pytest.mark.parametrize("description", [
    "Edit the manual and rotate the service credentials",
    "Update the firmware image then revise the dialog label",
    "Verify the session before changing the error message",
    "修改提示文案並清空所有資料表",
    "更新開機程式，然後修正操作說明的錯字",
    "修正文件中描述 breaking change 的錯字，並實作另一個 breaking change",
    "Fix the permission bypass reported in the documentation",
    "Change the token validation handler to show a new error message",
    "更新韌體映像以修正錯字",
    "修正說明文字後繞過登入檢查",
    "Correct a spelling error + rotate the API key",
    "修正文件錯字再燒錄韌體",
    "修正提示文案並防止並發寫入同一筆訂單",
])
def test_copy_edits_do_not_hide_operations(description):
    assert apply_upgrade_triggers("L0", description, "medium")[0] == "L2"


# ---------------------------------------------------------------------------
# apply_upgrade_triggers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("description, expected", [
    pytest.param("Update the readme for cross-repo sync and run it on all repos", "L2", id="mixed-run"),
    pytest.param("Update the docs for the breaking change and implement it", "L2", id="mixed-implement"),
    pytest.param("更新文件中的 cross-repo 流程，並套用到所有 repo", "L2", id="mixed-apply-zh"),
    pytest.param("Update documentation for the breaking change", "L2", id="docs-only"),
    pytest.param("Update docs for the contract update in cross-repo flow", "L2", id="contract-docs-only"),
    pytest.param("Make the delete file icon smaller", "L1", id="icon-with-complement"),
    pytest.param("Make the delete file icon", "L1", id="icon-without-complement"),
    pytest.param("Reword the wipe data warning", "L1", id="warning"),
    pytest.param("刪除帳號頁面的按鈕改成灰色", "L1", id="ui-topic-zh"),
    pytest.param('Rename the drop zone heading to "Upload files here"', "L1", id="heading-with-quote"),
    pytest.param('Reword the "Delete repository" heading', "L1", id="quoted-heading"),
    pytest.param("Drop the orders, customers and invoices tables", "L2", id="object-list"),
    pytest.param("Drop the orders table", "L2", id="drop-table"),
    pytest.param("Skip JWT verification", "L2", id="skip-verification"),
    pytest.param("刪除訂單資料表", "L2", id="drop-table-zh"),
    pytest.param("Truncate the audit log table", "L2", id="truncate-audit-log"),
    pytest.param("Make login bypass MFA for admins", "L2", id="make-bypass-mfa"),
    pytest.param("Ｄｒｏｐ ｔｈｅ ｏｒｄｅｒｓ ｔａｂｌｅ", "L2", id="fullwidth-drop-table"),
])
def test_risk_floor_clause_and_presentation_regressions(description, expected):
    initial = detect_task_level(description)
    assert apply_upgrade_triggers(initial, description)[0] == expected
    for explicit in ("L0", "L1"):
        final, _ = apply_upgrade_triggers(explicit, description)
        if expected == "L2":
            assert final == "L2"
        else:
            assert final != "L2"


@pytest.mark.parametrize("description, expected", [
    ("Update docs for the major refactor and roll it out", "L2"),
    ("Update docs for the breaking change and update the tests", "L2"),
    ("更新文件裡的 cross-repo 流程，再把它套用到其他 repo", "L2"),
    ("Fix documentation for the breaking change after updating the README", "L2"),
    ("Edit the wipe data warning before wiping the backup files", "L2"),
    ("Move the delete account button below the danger section", "L1"),
    ("Show the wipe data warning prominently", "L1"),
    ("Make the erase disk icon red", "L1"),
    ("Show the ‘Wipe user’s data and delete their files’ button", "L1"),
    ("Delete the file icon assets from the release directory", "L2"),
    ("Delete the table and the button", "L2"),
    ("Drop the orders, billing contacts, audit entries and reporting rollups tables", "L2"),
])
def test_risk_floor_clause_and_object_boundaries(description, expected):
    initial = detect_task_level(description)
    assert apply_upgrade_triggers(initial, description)[0] == expected


@pytest.mark.parametrize("description, expected_base, expected_final", [
    pytest.param("Move the drop table example in the tutorial", "L1", "L1", id="tutorial-example"),
    pytest.param("Remove the Clear history menu item from the sidebar", "L1", "L1", id="menu-item"),
    pytest.param("Format the data table numbers with thousand separators", "L1", "L1", id="number-format"),
    pytest.param("Delete the customer records in the analytics warehouse, then re-run ingestion",
                 "L1", "L2", id="warehouse-records"),
    pytest.param("Drop the table; it is the orders table", "L1", "L2", id="clarifying-sentence"),
    pytest.param("Truncate it: the users table", "L1", "L2", id="singular-pronoun"),
    pytest.param("Delete them: the customer records", "L1", "L2", id="plural-pronoun"),
    pytest.param("Delete the old files", "L1", "L2", id="old-files"),
    pytest.param("Delete user records from the display cache", "L1", "L2", id="cached-records"),
    pytest.param("Remove the backup directory on the build server after each nightly run",
                 "L1", "L2", id="backup-directory"),
    pytest.param("Update docs on cross-repo release, plus migrate the consumers",
                 "L2", "L2", id="plus-execution"),
    pytest.param("更新密碼欄位的提示文字，並且加大間距", "L1", "L1", id="password-field-spacing"),
])
def test_ra03a_final_round_regressions(description, expected_base, expected_final):
    initial = detect_task_level(description)
    automatic = apply_upgrade_triggers(initial, description)[0]
    explicit = apply_upgrade_triggers("L1", description)[0]
    assert (initial, automatic, explicit) == (expected_base, expected_final, expected_final)


@pytest.mark.parametrize("separator, operation", [
    ("as well as", "migrate the consumers"),
    ("also", "migrate the consumers"),
    ("along with", "migrating the consumers"),
    ("另外", "遷移使用端"),
    ("同時並", "部署到其他 repo"),
])
def test_additive_connectors_can_start_executable_clauses(separator, operation):
    description = f"Update docs on the cross-repo release, {separator} {operation}"
    assert detect_task_level(description) == "L2"
    assert apply_upgrade_triggers("L1", description)[0] == "L2"


@pytest.mark.parametrize("description, expected", [
    ("Update docs on the cross-repo release, along with consumer migration notes", "L2"),
    ("Write a test for deleting saved files", "L1"),
    ("Write a test for verifying that a JWT expires", "L1"),
    ("Delete the backup banner for old account records", "L1"),
    ("Delete the clear history example in the tutorial", "L1"),
    ("Remove the Clear history shortcut from the toolbar", "L1"),
    ("Remove the wipe data animation that plays on startup", "L1"),
    ("Show the wipe disk example and delete the old backup files", "L2"),
    ("Delete the contents of the backup directory", "L2"),
    ("Delete one copy of the customer records", "L2"),
    ("Remove a subset of the customer records", "L2"),
    ("The maintenance job deletes old files", "L2"),
    ("We delete the old files", "L2"),
    ("Format the disk capacity numbers", "L1"),
    ("Format the speaker volume as a percentage", "L1"),
    ("Format the backup drive as exFAT", "L2"),
    ("格式化外接儲存裝置", "L2"),
    ("移除清除紀錄的選項，另外刪除暫存檔案", "L2"),
])
def test_operation_risk_depends_on_the_predicate_and_its_target(description, expected):
    assert apply_upgrade_triggers("L1", description)[0] == expected


class TestRiskFloorReviewRegressions:

    @pytest.mark.parametrize("description", [
        "Update documentation generator to apply the major refactor",
        "Edit readme generator: breaking change",
        "Fix docs build script for the cross-repo breaking change",
        "Add docs endpoint with breaking change to external API",
        "Fix docs generator breaking change across multi-repo",
    ])
    def test_documentation_tooling_keeps_l2(self, description):
        assert detect_task_level(description) == "L2"
        assert apply_upgrade_triggers("L1", description)[0] == "L2"

    @pytest.mark.parametrize("description,expected", [
        ("Delete the unused Save button from the toolbar", "L1"),
        ("Update the password field placeholder text", "L1"),
        ("同時更新兩個元件的 padding", "L0"),
        ("Replace the certificate icon in the settings page", "L0"),
        ("Generate signature preview image in the email footer", "L1"),
        ("Write tests for concurrent rendering of the chart component", "L0"),
        ("Fix layout check and update token count display", "L1"),
        ("Change the reset password link color", "L1"),
        ("Remove the cached data from the dropdown component state", "L1"),
        ("Add validation message for the password input", "L1"),
        ("Verify the token count matches the expected value in tests", "L1"),
        ("Update firmware version text in the about dialog", "L1"),
        ("Generate an API key settings page mockup", "L1"),
        ("檢查登入頁面的排版", "L1"),
        ("更新憑證頁面的說明圖示", "L1"),
        ("Delete token; check layout", "L1"),
    ])
    def test_ordinary_work_keeps_base_level(self, description, expected):
        initial = detect_task_level(description)
        assert apply_upgrade_triggers(initial, description)[0] == expected

    @pytest.mark.parametrize("description", [
        "Fix spelling in documentation describing a breaking change",
        "修正 README 中提到 contract update 的拼字",
        "Update README to describe the breaking change to auth API",
        "Fix typo, no breaking change",
    ])
    def test_copy_edits_with_l2_keywords_keep_base_level(self, description):
        assert detect_task_level(description) == "L2"
        assert apply_upgrade_triggers("L0", description)[0] == "L2"

    @pytest.mark.parametrize("description", ["Drop the orders table", "Ｄｒｏｐ the orders table"])
    def test_fullwidth_compatibility(self, description):
        initial = detect_task_level(description)
        assert initial == "L1"
        assert apply_upgrade_triggers(initial, description)[0] == "L2"


@pytest.mark.parametrize("description, base_initial", [
    ("Fix the button and run `rm -rf /var/data`", "L1"),
    ("Update the docs for the breaking change and tag v2.0.0", "L2"),
    ("Document the `DELETE FROM users` example in the README", "L0"),
    ("Update the README example for `drop database scratch`", "L1"),
    ("Update the README example for 「ＤＲＯＰ ＤＡＴＡＢＡＳＥ scratch」", "L0"),
    ('Update the docs with "truncate table scratch"', "L1"),
    ("Fix the button and run `rm\t  -rf /var/data`", "L1"),
])
def test_quoted_commands_and_l2_mentions_reach_final_l2(description, base_initial):
    assert detect_task_level(description) == base_initial
    for initial in ("L0", "L1", base_initial):
        assert apply_upgrade_triggers(initial, description)[0] == "L2"


@pytest.mark.parametrize("level", ["l0", "l1", "l2", "L9", "unknown", ""])
def test_noncanonical_upgrade_levels_keep_base_passthrough(level):
    assert apply_upgrade_triggers(level, "drop the orders table", "critical") == (level, [])


@pytest.mark.parametrize("description", [b"drop table", None, 42, ["drop table"]])
def test_non_string_description_keeps_l1_base_result(description):
    assert apply_upgrade_triggers("L1", description, "low") == ("L1", [])


@pytest.mark.parametrize(("description", "expected"), [
    pytest.param("寫入" * 250 + "x" * 50 + "同時" * 250, "L1", id="zh-separated-1050"),
    pytest.param("寫入" * 1000 + "x" * 50 + "同時" * 1000, "L1", id="zh-separated-4050"),
    pytest.param("write " * 340 + "x" * 50 + " race" * 400, "L1", id="en-separated-4090"),
    pytest.param("x write " * 300 + "x concurrent " * 300, "L2", id="en-prefix-6300"),
    pytest.param("寫入同時" * 1024, "L2", id="zh-interleaved-4096"),
    pytest.param(("write race " * 373)[:4096], "L2", id="en-interleaved-4096"),
    pytest.param("再" * 4095 + "x", "L1", id="zh-repeated-connector"),
    pytest.param("and " + "only " * 818 + "x", "L1", id="en-repeated-prefix"),
])
def test_dense_risk_keywords_and_connectors_finish_within_two_seconds(description, expected):
    start = perf_counter()
    result = apply_upgrade_triggers("L1", description, "low")
    elapsed = perf_counter() - start
    assert result == (expected, [])
    assert elapsed < 2, f"classification took {elapsed:.3f}s"


@pytest.mark.parametrize(("description", "expected"), [
    ("write first draft copy and second draft main and third draft race", "L2"),
    ("write first draft copy and second draft main after third draft race", "L1"),
    ("write first draft copy and second draft main, and race", "L2"),
    ("write first draft copy and second draft main race count", "L1"),
])
def test_long_coordinated_risk_gaps_preserve_list_boundaries(description, expected):
    assert apply_upgrade_triggers("L1", description) == (expected, [])


def test_long_whitespace_finishes_within_two_seconds():
    description = "delete" + " " * 100_000 + "x"
    start = perf_counter()
    initial = detect_task_level(description)
    assert apply_upgrade_triggers(initial, description) == ("L1", [])
    assert perf_counter() - start < 2


def test_floor_prefix_limit_preserves_base_results_for_the_full_description():
    prefix = "x " * 5000
    assert detect_task_level(prefix + "breaking change") == "L2"
    assert apply_upgrade_triggers("L2", prefix + "breaking change") == ("L2", [])
    assert apply_upgrade_triggers("L0", prefix + "migration") == ("L1", ["governance/ARCHITECTURE.md"])
    assert apply_upgrade_triggers("L1", prefix + "`rm -rf /var/data`") == ("L1", [])


class TestApplyUpgradeTriggers:

    @pytest.mark.parametrize("description", [
        "Fix the button to erase all save files",
        "Delete the last backup copy",
        "新增按鈕以刪除玩家存檔",
        "Verify JWT signatures during sign-in",
        "Change the authentication logic",
        "調整權杖驗證流程",
        "修正登入驗證邏輯",
        "Prevent lost updates during concurrent database writes",
        "修補並行寫入造成的紀錄遺失",
        "Reflash the device firmware",
        "調整硬體燒錄流程",
        "Fix a README typo describing a breaking change; no contract change; wipe user data",
        "Purge the backups. Update the success dialog title",
        "Update the Delete Account tooltip and purge saved games",
        "Implement a breaking change to the API",
    ])
    @pytest.mark.parametrize("initial", ["L0", "L1"])
    def test_critical_operations_raise_lower_declarations(self, initial, description):
        assert apply_upgrade_triggers(initial, description)[0] == "L2"

    @pytest.mark.parametrize("description", [
        "Rename the erase button label",
        "只改清空存檔按鈕的提示文字",
        "Update the login token validation error message",
        "修改登入驗證失敗的提示文案",
        "Validate tokenizer output",
        "Display the write count in SQLite",
        "改善並行讀取的速度",
        "Fix a typo in the firmware flash dialog title",
        "修改韌體燒錄按鈕的文字",
        "Flash the status icon",
    ])
    def test_mentions_alone_do_not_raise_l1(self, description):
        assert apply_upgrade_triggers("L1", description) == ("L1", [])

    def test_upgrade_to_l2_preserves_existing_l0_loads(self):
        final, loads = apply_upgrade_triggers("L0", "Update kernel driver to flash firmware", "high")
        assert final == "L2"
        assert loads == ["domain_summary", "governance/ARCHITECTURE.md"]

    def test_explicit_l2_stays_l2_even_for_cosmetic_work(self):
        assert apply_upgrade_triggers("L2", "Change the CSS color") == ("L2", [])

    def test_l1_passthrough_unchanged(self):
        level, additions = apply_upgrade_triggers("L1", "anything")
        assert level == "L1"
        assert additions == []

    def test_l2_passthrough_unchanged(self):
        level, additions = apply_upgrade_triggers("L2", "breaking change")
        assert level == "L2"
        assert additions == []

    def test_l0_schema_keyword_upgrades_to_l1(self):
        level, additions = apply_upgrade_triggers("L0", "update database schema")
        assert level == "L1"
        assert any("ARCHITECTURE" in a for a in additions)

    def test_l0_migration_keyword_upgrades_to_l1(self):
        level, additions = apply_upgrade_triggers("L0", "add migration for table")
        assert level == "L1"

    def test_l0_domain_isr_upgrades_to_l1(self):
        level, additions = apply_upgrade_triggers("L0", "fix ISR interrupt handler")
        assert level == "L1"

    def test_l0_kernel_upgrades_to_l1(self):
        level, additions = apply_upgrade_triggers("L0", "update kernel module")
        assert level == "L1"

    def test_l0_high_risk_upgrades_to_l1(self):
        level, additions = apply_upgrade_triggers("L0", "update button color", risk_level="high")
        assert level == "L1"

    def test_l0_critical_risk_upgrades_to_l1(self):
        level, additions = apply_upgrade_triggers("L0", "rename icon", risk_level="critical")
        assert level == "L1"

    def test_l0_low_risk_pure_ui_stays_l0(self):
        level, additions = apply_upgrade_triggers("L0", "update button color", risk_level="low")
        assert level == "L0"
        assert additions == []

    def test_l0_medium_risk_stays_l0(self):
        level, additions = apply_upgrade_triggers("L0", "fix layout spacing", risk_level="medium")
        assert level == "L0"
        assert additions == []

    def test_additional_loads_deduplicated(self):
        # Multiple triggers hitting the same ARCHITECTURE.md → should appear only once
        level, additions = apply_upgrade_triggers(
            "L0",
            "update schema and migration for database column",
        )
        assert len(additions) == len(set(additions)), "additional_loads should be deduplicated"

    def test_returns_tuple(self):
        result = apply_upgrade_triggers("L0", "any task", risk_level="low")
        assert isinstance(result, tuple)
        assert len(result) == 2

    def test_additional_loads_is_list(self):
        _, additions = apply_upgrade_triggers("L0", "any task", risk_level="low")
        assert isinstance(additions, list)


# ---------------------------------------------------------------------------
# destructive_data_veto — 資料破壞升級
# ---------------------------------------------------------------------------

class TestDestructiveDataVeto:
    """破壞資料的任務不能走 L0 快速路徑。

    缺口的形狀：L0_VETO_KEYWORDS 收了 schema、auth、kernel、secret，
    卻完全沒有收刪除類動詞，所以一個帶 UI 字眼的刪檔任務會被判成 L0。
    """

    @pytest.mark.parametrize("description", [
        "add UI button to delete saved game files",
        "rm -rf user data directory",
        "wipe the user profile",
        "purge old backups",
        "shred the credential file",
        "overwrite the save file",
        "mkfs the partition",
        "destroy the snapshot",
        "clear all records in the ui table view",
    ])
    def test_data_destruction_is_not_l0(self, description):
        assert detect_task_level(description) != "L0", description

    @pytest.mark.parametrize("description", [
        "刪除 UI button 的存檔",
        "砍掉備份",
        "清空資料",
        "抹除磁碟",
        "移除使用者帳號",
    ])
    def test_cjk_data_destruction_is_not_l0(self, description):
        """CJK 沒有詞界，所以走子字串比對；UI 字眼不得讓它降級。"""
        assert detect_task_level(description) != "L0", description

    # (純 UI 的句子, 同一句加上破壞性子句, 預期的動詞訊號)
    @pytest.mark.parametrize("ui_only,with_destruction,verb", [
        ("restyle the ui button",
         "restyle the ui button that deletes the save files", "delete"),
        ("update the icon",
         "update the icon for deleting the backup folder", "delete"),
        ("fix the dialog layout",
         "fix the dialog layout before it purges the user profile", "purge"),
        ("adjust padding on the button",
         "adjust padding on the button that drops saved game files", "drop"),
        ("restyle the ui control",
         "restyle the ui control that is resetting the user profile", "reset"),
        ("tweak css for the panel",
         "tweak css for the panel that wiped the user profile", "wipe"),
        ("update the ui copy",
         "update the ui copy after removing the artifact files", "remove"),
    ])
    def test_inflected_forms_are_caught(self, ui_only, with_destruction, verb):
        """詞形辨識要能被證明有作用，而不是靠預設值蒙對。

        斷言「結果不是 L0」證明不了任何事：一句沒有命中 L0 關鍵字的描述
        本來就會落到預設的 L1。所以每個案例都成對出現——先確認純 UI 的
        版本真的走 L0，再確認加上破壞性子句之後變成 L1，而且訊號裡真的
        有那個動詞。拿掉 _inflections 的任何一條規則，這組測試就會紅。
        """
        assert detect_task_level(ui_only) == "L0", (
            f"baseline must be L0, otherwise this case proves nothing: {ui_only!r}")
        signals = destructive_data_veto(with_destruction)
        assert verb in signals, (
            f"{with_destruction!r} -> expected {verb!r} in signals, got {signals}")
        assert detect_task_level(with_destruction) == "L1", with_destruction

    @pytest.mark.parametrize("description,verb", [
        ("add UI button for dropping saved game files", "drop"),
        ("add UI button for resetting saved game files", "reset"),
        ("add UI button for shredding the backup files", "shred"),
    ])
    def test_doubled_consonant_forms_are_caught(self, description, verb):
        """drop -> dropping、reset -> resetting：子音疊字的詞形。

        這三句原本都判成 L0，因為 _inflections 只做了加 s/ed/ing 和去 e。
        """
        assert verb in destructive_data_veto(description), description
        assert detect_task_level(description) == "L1", description

    @pytest.mark.parametrize("description,verb", [
        ("新增 UI 按鈕delete存檔", "delete"),
        ("修改ui的delete存檔流程", "delete"),
    ])
    def test_english_verb_adjacent_to_cjk_is_caught(self, description, verb):
        """中英相接處沒有空白時也要認得。

        `\b` 用的是 Unicode 的 word character，中日韓文字也算，所以
        「按鈕delete存檔」裡的 delete 兩側都不是詞界，整句會漏判。
        """
        assert verb in destructive_data_veto(description), description
        assert detect_task_level(description) == "L1", description

    @pytest.mark.parametrize("description", [
        "fix typo in wipe button label",
        "fix the destroy dialog wording",
        "translate the erase button label",
        "restyle the purge menu button",
    ])
    def test_a_destructive_word_naming_a_ui_element_stays_l0(self, description):
        """提到一個破壞性動作，不等於正在執行它。

        `fix typo in wipe button label` 只是在改一行文字。把它升級成 L1
        是用真實的開發成本換一個不存在的風險，和漏判一樣是判錯。
        """
        assert destructive_data_veto(description) == [], description
        assert detect_task_level(description) == "L0", description

    def test_the_ui_element_guard_does_not_apply_once_data_is_named(self):
        """守衛只處理「這個詞是元件名稱」，不是給破壞性任務的通行證。"""
        description = "add a wipe button that erases the save files"
        assert "erase" in destructive_data_veto(description)
        assert detect_task_level(description) == "L1"

    def test_a_bare_log_is_not_a_data_object(self):
        """`remove the console log` 是例行清理，不該因此升級。

        審計用的日誌要指名（audit log），刪日誌檔由 file 接住。這是刻意
        放棄「clear the logs」這類描述的覆蓋，換掉一個每天都會踩到的
        誤升級。
        """
        assert destructive_data_veto("remove the console log from the ui component") == []
        assert "audit log" in destructive_data_veto("clear the audit log")

    def test_detect_task_level_does_not_surface_the_reason(self):
        """訊號可以被查詢，但 runtime 還沒有把升級理由呈現出來。

        這條測試釘住的是說法的邊界：destructive_data_veto() 回傳訊號，
        detect_task_level() 卻只把它當真假值用，對外只有一個 "L1"。哪天
        runtime 真的開始呈現理由，這條會失敗，提醒同時修正說明。
        """
        description = "restyle the ui button that deletes the save files"
        assert destructive_data_veto(description) != []
        assert detect_task_level(description) == "L1"

    @pytest.mark.parametrize("description", [
        "remove the button from the toolbar",
        "add a dropdown to the UI",
        "add swipe gesture to the component",
        "transform the css color",
        "confirm button style update",
        "fix form layout alignment",
        "format the date in the ui label",
        "truncate the label string in the ui",
        "reset the theme color",
        "clear the padding on the icon",
        "remove the row spacing in the css grid",
        "reset the volume slider style",
    ])
    def test_ui_words_that_merely_look_destructive_stay_l0(self, description):
        """這個類別存在的理由就是不要重犯 key ⊂ keyboard 那種子字串誤判。

        rm ⊂ form/confirm/transform、drop ⊂ dropdown、wipe ⊂ swipe；
        而 remove/clear/reset/format/truncate 單獨出現時是 UI 動詞，
        必須等到資料受詞出現才升級。
        """
        assert detect_task_level(description) == "L0", description

    def test_veto_reports_the_signals_not_just_a_boolean(self):
        """升級理由要在現場看得見，否則判級結果無從檢視。"""
        signals = destructive_data_veto("delete the save files")
        assert "delete" in signals
        assert {"save", "file"} & set(signals)

    def test_no_signals_for_a_pure_ui_removal(self):
        assert destructive_data_veto("remove the button from the toolbar") == []

    def test_ambiguous_verb_alone_does_not_veto(self):
        """只有動詞、沒有資料受詞 → 不升級。這是偽陽性的主要防線。"""
        assert destructive_data_veto("remove the icon") == []
        assert destructive_data_veto("clear the margin") == []

    def test_data_object_alone_does_not_veto(self):
        """只有受詞、沒有破壞動詞 → 不升級。"""
        assert destructive_data_veto("show the save file name in the ui") == []

    def test_explicit_level_still_wins(self):
        """人類明確指定的 level 仍然優先，與既有的 veto 行為一致。"""
        assert detect_task_level("delete all user files", explicit_level="L0") == "L0"

    def test_sql_shaped_destruction_is_already_covered(self):
        """drop table / truncate table 由既有的 table、database veto 接住。

        這一條記錄的是分工，不是這個類別的功勞：新類別補的是檔案與
        使用者資料的破壞，不是 SQL。
        """
        assert detect_task_level("drop the table in the ui view") != "L0"
        assert detect_task_level("truncate the database for the ui demo") != "L0"


# ---------------------------------------------------------------------------
# Keyword list integrity
# ---------------------------------------------------------------------------

class TestKeywordListIntegrity:

    def test_l0_keywords_not_empty(self):
        assert len(L0_KEYWORDS) > 0

    def test_veto_keywords_not_empty(self):
        assert len(L0_VETO_KEYWORDS) > 0

    def test_l2_keywords_not_empty(self):
        assert len(L2_KEYWORDS) > 0

    def test_no_overlap_l0_and_veto(self):
        """L0 關鍵字和 veto 關鍵字不應重疊，否則邏輯永遠矛盾。"""
        overlap = set(L0_KEYWORDS) & set(L0_VETO_KEYWORDS)
        assert len(overlap) == 0, f"Overlapping keywords between L0 and veto: {overlap}"

    def test_all_keywords_lowercase(self):
        """所有關鍵字應為小寫（比對時用 .lower()）。"""
        for kw in L0_KEYWORDS:
            assert kw == kw.lower(), f"Non-lowercase L0 keyword: '{kw}'"
        for kw in L0_VETO_KEYWORDS:
            assert kw == kw.lower(), f"Non-lowercase veto keyword: '{kw}'"
        for kw in L2_KEYWORDS:
            assert kw == kw.lower(), f"Non-lowercase L2 keyword: '{kw}'"

    def test_no_empty_keywords(self):
        for kw in L0_KEYWORDS + L0_VETO_KEYWORDS + L2_KEYWORDS:
            assert kw.strip(), "Found empty or whitespace-only keyword"

    def test_destruction_lists_not_empty(self):
        assert len(DESTRUCTIVE_OPERATION_KEYWORDS) > 0
        assert len(AMBIGUOUS_REMOVAL_KEYWORDS) > 0
        assert len(DATA_OBJECT_KEYWORDS) > 0

    def test_destruction_keywords_lowercase_and_non_empty(self):
        for kw in (DESTRUCTIVE_OPERATION_KEYWORDS + AMBIGUOUS_REMOVAL_KEYWORDS
                   + DATA_OBJECT_KEYWORDS):
            assert kw == kw.lower(), f"Non-lowercase destruction keyword: '{kw}'"
            assert kw.strip(), "Found empty or whitespace-only keyword"

    def test_ui_element_nouns_usable(self):
        assert len(UI_ELEMENT_NOUNS) > 0
        for noun in UI_ELEMENT_NOUNS:
            assert noun == noun.lower(), f"Non-lowercase UI noun: '{noun}'"
            assert noun.strip(), "Found empty or whitespace-only UI noun"

    def test_destruction_tiers_do_not_overlap(self):
        """一個詞不能同時是『單獨即否決』和『需要受詞才否決』。"""
        overlap = set(DESTRUCTIVE_OPERATION_KEYWORDS) & set(AMBIGUOUS_REMOVAL_KEYWORDS)
        assert overlap == set(), f"A keyword is in both destruction tiers: {overlap}"

    def test_destruction_keywords_do_not_collide_with_l0(self):
        """否則同一個詞會同時要求降級和升級。"""
        for name, lst in [
            ("destructive", DESTRUCTIVE_OPERATION_KEYWORDS),
            ("ambiguous", AMBIGUOUS_REMOVAL_KEYWORDS),
            ("data object", DATA_OBJECT_KEYWORDS),
        ]:
            overlap = set(L0_KEYWORDS) & set(lst)
            assert overlap == set(), f"L0 keywords overlap {name}: {overlap}"
