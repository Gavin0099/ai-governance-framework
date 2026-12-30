import argparse
import json
from pathlib import Path

import pytest

from governance_tools import f7_adoption, f7_adoption_report as reporting
from governance_tools.hook_infra_installer import CAPS


@pytest.fixture
def local_check(tmp_path, monkeypatch):
    repo, framework = tmp_path / "product", tmp_path / "framework"
    repo.mkdir()
    framework.mkdir()
    support = framework / "governance_tools/dispatch_support.py"
    support.parent.mkdir()
    support.write_text("# source fixture", encoding="utf-8")
    host_calls = []

    def probe(platform, *, native_events):
        assert native_events is False
        host_calls.append(platform)
        return {"version": "1.2.3" if platform == "codex" else None,
                "source": "codex.exe" if platform == "codex" else None, "events": None}

    def doctor(product, source, *, detected_versions, query_codex_trust):
        assert product == repo and source == framework
        assert detected_versions == {"codex": "1.2.3", "claude": None, "copilot": None,
                                     "antigravity": None, "vscode": None}
        assert query_codex_trust is False
        return {"platforms": {"codex": {"installed": "PASS", "trusted_or_loaded": "PASS",
                                       "triggered": "PASS", "executed": "PASS", "effective": "PASS"},
                              "claude_code": {"installed": "PASS", "trusted_or_loaded": "FAIL"}},
                "hook_observations": {"total_events": 9}}

    monkeypatch.setattr(reporting.hook_host_probe, "probe_host", probe)
    monkeypatch.setattr(reporting.adoption_doctor, "diagnose_hooks", doctor)
    return repo, framework, host_calls


def test_catalog_and_status_preserve_configuration_and_runtime_boundaries(local_check):
    repo, framework, host_calls = local_check
    inputs = {"complete": False, "platforms": {
        "codex": {"requested": ["tool_hooks", "failure_hooks"], "configured": ["tool_hooks"],
                  "status": "missing", "reason": "Missing failure hook", "location": ".codex/hooks.json"},
        "claude": {"requested": ["memory_delivery"], "status": "disabled", "disabled": ["memory_delivery"]},
    }, "changed_files": [".codex/hooks.json"]}
    report = reporting.build_report(repo, framework, inputs)
    serialized = json.loads(json.dumps(report))

    assert sorted(host_calls) == ["antigravity", "claude", "codex", "copilot", "vscode"]
    assert all(set(catalog) == set(CAPS) for catalog in serialized["capability_catalog"].values())
    assert set(serialized["platforms"]) == set(host_calls)
    assert serialized["inventory"]["configured"] == 1
    assert serialized["inventory"]["authorized"] == 3
    assert serialized["inventory"]["gaps"] == 2
    assert serialized["changed_files"] == [".codex/hooks.json"]
    codex = serialized["platforms"]["codex"]
    assert codex["authorized"] == ["failure_hooks", "tool_hooks"]
    assert codex["configured"] == ["tool_hooks"] and codex["gaps"] == ["failure_hooks"]
    assert codex["installed"] == "FAIL"
    assert codex["capabilities"]["failure_hooks"]["configured"] is False
    assert codex["capabilities"]["memory_delivery"]["configured"] is None
    assert all(codex[key] == "UNKNOWN" for key in ("trusted_or_loaded", "triggered", "executed", "delivered", "effective"))
    assert serialized["platforms"]["claude"]["disabled"] == ["memory_delivery"]
    assert serialized["platforms"]["copilot"]["host"]["status"] == "host_missing"
    assert serialized["common_resources"]["dispatch_support"]["file_present"] is True
    assert "實際生效 待查" in "\n".join(reporting.format_report(report))


def test_coinstalled_vscode_entrypoints_survive_json_and_human_report(local_check, monkeypatch):
    repo, framework, _ = local_check
    entrypoints = [
        {"id": "openai.chatgpt-26.1218.102019:1", "source": "codex.exe", "source_kind": "vscode_extension",
         "version": "1.2.3", "executed": True},
        {"id": "openai.chatgpt-26.1218.51550:2", "source": "codex.exe", "source_kind": "vscode_extension",
         "version": "26.1218.51550", "executed": False},
    ]
    monkeypatch.setattr(reporting.hook_host_probe, "probe_hosts", lambda **_: {
        "codex": {"source": "codex.exe", "version": "1.2.3", "entrypoints": entrypoints},
    })

    report = reporting.build_report(repo, framework, {})
    serialized = json.loads(json.dumps(report))
    assert serialized["platforms"]["codex"]["host"]["entrypoints"] == entrypoints
    human = "\n".join(reporting.format_report(report))
    assert "openai.chatgpt-26.1218.102019:1 / codex.exe / 1.2.3（已執行版本探測）" in human
    assert "openai.chatgpt-26.1218.51550:2 / codex.exe / 26.1218.51550（僅靜態發現）" in human


def test_zero_targets_and_unclassified_platform_are_visible(local_check):
    repo, framework, _ = local_check
    report = reporting.build_report(repo, framework, {"complete": True, "platforms": {"other_host": {}}})

    assert not report["platform_configuration_complete"]
    human = "\n".join(reporting.format_report(report))
    assert "不適用（本次無核准配置目標）" in human
    assert "需要分類的平台　other_host" in human


def test_untrusted_dispatch_audit_never_verifies_application(local_check):
    repo, framework, _ = local_check
    audit = {"status": "COMPLETED", "dispatch_support": {"task_packet_ref": "operator/packet.md", "decisions": [
        {"state": "RECOMMENDED", "responsible": "worker", "when": "before_executor",
         "reason": "planning_and_decomposition_qualified", "identity": {"model": "exact-model"}},
        {"state": "APPLIED", "acceptance": "ACCEPTED", "responsible": "controller",
         "reason": "planning_or_decomposition_unconfirmed", "when": "before_executor",
         "checkpoint_ref": "approved/checkpoint.md",
         "continuation": {
             "coordination": {"responsible": "native", "reason": "native_capability_and_authority_supplied",
                              "when": "during_current_invocation", "authority_ref": "accepted/authority", "tool": "coordination"},
             "waiting": {"responsible": "controller", "reason": "native_tool_unavailable",
                         "when": "during_current_invocation"},
             "recovery": {"responsible": "controller", "reason": "native_capability_unconfirmed", "when": "on_restart"},
             "unknown": {"responsible": "forged"},
         },
         "capabilities": {"planning": {"status": "qualified", "evidence_refs": ["source-a", "source-b"],
                                       "valid_until": "2025-01-01T00:00:00Z"}}},
    ]}}

    report = reporting.build_report(repo, framework, {}, audit=audit)
    readback = report["dispatch_support"]

    recommended, supplied = readback["decisions"]
    assert recommended["reported_state"] == "RECOMMENDED"
    assert supplied["reported_state"] == "APPLIED" and supplied["reported_acceptance"] == "ACCEPTED"
    assert supplied["verified_adoption"] == supplied["verified_success"] == "UNKNOWN"
    assert readback["configured_for_current_task"] == "UNKNOWN"
    assert supplied["checkpoint_ref"] == "approved/checkpoint.md"
    assert set(supplied["continuation"]) == {"coordination", "waiting", "recovery"}
    assert supplied["continuation"]["coordination"]["authority_ref"] == "accepted/authority"
    assert supplied["continuation"]["waiting"]["responsible"] == "controller"
    assert supplied["continuation"]["recovery"]["when"] == "on_restart"
    assert "approved/checkpoint.md" in "\n".join(reporting.format_report(report))
    assert supplied["capabilities"]["planning"]["status_at_dispatch"] == "qualified"
    assert supplied["capabilities"]["planning"]["valid_until"] == "2025-01-01T00:00:00Z"
    assert "規劃或拆分待確認" in "\n".join(reporting.format_report(report))


@pytest.fixture
def experiment():
    baseline = {
        "identity": {"product_revision": "product-1", "framework_revision": "framework-2", "host_id": "host-a",
                     "worktree_id": "tree-2", "entrypoint": "codex_cli", "model": "model-a", "effort": "medium",
                     "run_id": "run-2", "config_fingerprint": "config-2"},
        "implemented": ["memory_delivery"], "applicable": ["memory_delivery"], "configured": ["memory_delivery"],
        "loaded": [], "disabled": ["failure_hooks"], "control_overlap": ["native_session_start"],
        "authorization_ref": "owner/scope", "assignment_ref": "operator/packet",
    }
    event = {"identity": dict(baseline["identity"]), "opportunity": True, "source": "native",
             "event_ref": "event", "executor_ref": "execution", "receiver_ref": "receiver",
             "receipt_ref": "receipt", "effect_ref": "change"}
    return baseline, event


def test_old_worktree_ignores_all_apparent_runtime_success(experiment):
    baseline, event = experiment
    event["identity"]["worktree_id"] = "old-tree"

    report = reporting.project_experiment(baseline, event)

    assert report["before"]["loaded"] == []
    assert report["before"]["control_overlap"] == ["native_session_start"]
    assert report["during"]["observation"] == "identity_mismatch_or_incomplete"
    assert report["during"]["effective"] == "UNKNOWN"
    assert report["after"]["benefit"] == "INSUFFICIENT_EVIDENCE"


def test_execution_and_apparent_effect_do_not_prove_delivery_without_receiver(experiment):
    baseline, event = experiment
    del event["receiver_ref"]

    report = reporting.project_experiment(baseline, event)

    assert report["during"]["executed"] == "REPORTED"
    assert report["during"]["observation"] == "receiver_or_receipt_missing"
    assert report["during"]["delivered"] == report["during"]["effective"] == "UNKNOWN"


@pytest.mark.parametrize(("opportunity", "expected"), [(False, "no_trigger_opportunity"), (True, "event_not_observed")])
def test_missing_event_distinguishes_trigger_opportunity(experiment, opportunity, expected):
    baseline, event = experiment
    del event["event_ref"]
    event["opportunity"] = opportunity

    report = reporting.project_experiment(baseline, event)

    assert report["during"]["observation"] == expected
    assert report["during"]["triggered"] == "UNKNOWN"


def test_supplied_effect_does_not_establish_measured_benefit(experiment):
    baseline, event = experiment

    report = reporting.project_experiment(baseline, event, {"evidence_ref": "operator/comparison"})

    assert report["during"]["effective"] == "REPORTED"
    assert report["after"] == {"benefit": "INSUFFICIENT_EVIDENCE", "comparison_ref": "operator/comparison",
                                "comparison_status": "requires_independent_comparison"}


def test_before_and_after_show_configuration_delta_and_host_event_limits(local_check):
    repo, framework, _ = local_check
    report = reporting.build_report(repo, framework, {"before": {"platforms": {
        "claude": {"requested": ["tool_hooks", "failure_hooks"], "configured": ["tool_hooks"]},
    }}, "platforms": {"claude": {
        "requested": ["tool_hooks", "failure_hooks", "lifecycle_ext"], "configured": ["tool_hooks", "failure_hooks"],
        "status": "blocked", "event_gaps": {"WorktreeCreate": "UNSUPPORTED: official release floor 2.1.100",
                                            "SessionStart": "UNVERIFIED: no native schema observed",
                                            "SessionEnd": "Missing adapter scripts: adapter.py"},
    }}})
    claude = report["platforms"]["claude"]
    assert claude["capabilities"]["failure_hooks"]["previously_configured"] is False
    assert claude["capabilities"]["failure_hooks"]["configured"] is True
    assert claude["capabilities"]["lifecycle_ext"]["previously_configured"] is None
    assert list(claude["unsupported_events"]) == ["WorktreeCreate"]
    assert list(claude["unverified_events"]) == ["SessionStart"]
    assert set(claude["event_gaps"]) == {"WorktreeCreate", "SessionStart", "SessionEnd"}
    assert "WorktreeCreate" in "\n".join(reporting.format_report(report))


def test_report_preserves_unsupported_events_from_live_reconciliation(local_check, monkeypatch):
    repo, _, _ = local_check
    framework = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(reporting.f7_platforms.infra, "probe_host",
                        lambda *_args, **_kwargs: {"version": "2.1.55", "events": None})
    reconcile = reporting.f7_platforms.reconcile(repo, framework, {"claude": ["failure_hooks"]}, apply=True)
    row = reconcile["platforms"]["claude"]
    assert row["configured"] == ["failure_hooks"]
    assert row["event_gaps"] == {}
    assert set(row["unsupported_events"]) == {"StopFailure", "Interrupt"}
    monkeypatch.setattr(reporting.adoption_doctor, "diagnose_hooks", lambda *args, **kwargs: {})

    report = reporting.build_report(repo, framework, reconcile)

    assert report["platforms"]["claude"]["unsupported_events"] == row["unsupported_events"]
    assert report["platforms"]["claude"]["gaps"] == []
    assert "此宿主不支援" in "\n".join(reporting.format_report(report))


def test_common_inventory_is_predeclared_and_compares_selected_target(local_check, tmp_path):
    repo, framework, _ = local_check
    installed = framework / "governance_tools/dispatch_support.py"
    installed.unlink()
    target = tmp_path / "selected_framework"
    selected = target / "governance_tools/dispatch_support.py"
    selected.parent.mkdir(parents=True)
    selected.write_text("# selected framework includes dispatch support", encoding="utf-8")
    catalog = reporting.common_catalog()
    assert catalog["dispatch_support"]["target_path"] == "governance_tools/dispatch_support.py"
    assert "file_present" not in catalog["dispatch_support"]

    report = reporting.build_report(repo, framework, {"repo_role": "submodule_consumer",
                                                       "target_root": str(target), "target_revision": "target-sha"})

    assert report["target_revision"] == "target-sha"
    support = report["common_resources"]["dispatch_support"]
    assert support["file_present"] is False
    assert support["target_file_present"] is True
    assert support["installed_availability"] == "MISSING_FROM_INSTALLED"
    assert support["working_status"] == "UNKNOWN"
    assert support["owner"] == "主控" and support["next_action"]
    assert support["evidence"] == {"installed": str(installed), "target": str(selected)}
    assert report["common_resources"]["memory_write"]["installed_availability"] == "UNKNOWN"
    human = "\n".join(reporting.format_report(report))
    assert "target-sha" in human and "dispatch_support.py" in human


@pytest.mark.parametrize("with_validator", [True, False])
def test_product_contract_controls_domain_validator_applicability_without_execution(local_check, with_validator):
    repo, framework, _ = local_check
    contract = repo / "contract.yaml"
    if with_validator:
        plugin = repo / "validator.py"
        plugin.write_text("raise RuntimeError('must not import during reporting')\n", encoding="utf-8")
        contract.write_text("validators:\n  - validator.py\n", encoding="utf-8")
    else:
        contract.write_text("validators: []\nvalidator_applicability: not_applicable\n"
                            "validator_applicability_reason: Covered by product CI\n", encoding="utf-8")

    report = reporting.build_report(repo, framework, {"repo_role": "external_contract_repo"})

    validator = report["common_resources"]["domain_validator"]
    assert validator["applicable"] is with_validator
    assert validator["working_status"] == "UNKNOWN"
    assert validator["declaration_result"] == (True if with_validator else "not_applicable")


@pytest.mark.parametrize(("event_gaps", "expected_owner"), [
    ({"PostToolUse": "Missing adapter scripts: runtime_hooks/missing.py"}, "框架維護者"),
    ({"PostToolUse": "UNVERIFIED: The installed Codex hook schema could not be read."}, "平台維護者"),
    ({}, "設定擁有者"),
])
def test_human_report_names_blocking_cause_and_owner(local_check, event_gaps, expected_owner):
    repo, framework, _ = local_check
    reason = "Managed hooks are also defined in .claude/settings.local.json."
    report = reporting.build_report(repo, framework, {"platforms": {"codex": {
        "requested": ["tool_hooks"], "status": "blocked", "reason": reason, "event_gaps": event_gaps,
    }}})

    human = "\n".join(reporting.format_report(report))
    assert reason in human
    assert all(detail in human for detail in event_gaps.values())
    assert expected_owner in human


@pytest.mark.parametrize(("variation", "expected", "binding"), [
    ("schema_only", "UNKNOWN", "PASS"),
    ("missing_local", "FAIL", "FAIL"),
    ("missing_adapter", "FAIL", "PASS"),
    ("unproven_capability", "FAIL", "PASS"),
])
def test_only_schema_uncertainty_with_proven_local_binding_is_unknown(local_check, variation, expected, binding):
    repo, framework, _ = local_check
    codex = {"requested": ["tool_hooks"], "configured": [], "observed": ["tool_hooks"],
             "observed_events": ["PreToolUse", "PostToolUse"], "events": ["PreToolUse", "PostToolUse"],
             "missing_events": ["PreToolUse", "PostToolUse"], "status": "blocked", "unsupported_events": {},
             "reason": "One or more requested events cannot be safely configured.",
             "event_gaps": {event: "UNVERIFIED: The installed Codex hook schema could not be read."
                            for event in ("PreToolUse", "PostToolUse")}}
    if variation == "missing_local":
        codex["observed_events"].remove("PostToolUse")
    elif variation == "missing_adapter":
        codex["event_gaps"]["PostToolUse"] = "Missing adapter scripts: runtime_hooks/missing.py"
    elif variation == "unproven_capability":
        codex["observed"] = []

    report = reporting.build_report(repo, framework, {"platforms": {"codex": codex},
                                                       "before": {"platforms": {"codex": codex}}})
    row = report["platforms"]["codex"]

    assert row["installed"] == expected
    assert row["local_binding_status"] == binding
    assert row["reconciliation_status"] == "blocked"
    assert report["platform_configuration_complete"] is False
    if expected == "UNKNOWN":
        assert row["configuration_status"] == "unverified"
        assert row["capabilities"]["tool_hooks"]["configured"] is None
        assert row["capabilities"]["tool_hooks"]["previously_configured"] is None
        assert row["unverified_capabilities"] == ["tool_hooks"]
        assert report["inventory"]["gaps"] == 0 and report["inventory"]["unverified"] == 1
        assert "本機綁定已確認，宿主相容性待查" in "\n".join(reporting.format_report(report))
    else:
        assert row["configuration_status"] == "blocked"
        assert row["gaps"] == ["tool_hooks"] and row["unverified_capabilities"] == []


def test_readback_shows_untargeted_configuration_and_unclassified_capabilities(local_check):
    repo, framework, _ = local_check
    report = reporting.build_report(repo, framework, {"platforms": {"codex": {"capabilities": {
        "memory_delivery": {"classification": "supported", "configured": True, "opt_in": True,
                            "observed_events": ["SessionStart"], "status": "configured", "host_status": "unknown"},
        "tool_hooks": {"classification": "supported", "status": "partial", "configured": False,
                       "observed_events": ["PreToolUse"], "expected_events": ["PreToolUse", "PostToolUse"]},
        "future_event": {"classification": "unclassified", "status": "unclassified", "configured": None},
        "permission_hooks": {"classification": "unsupported", "status": "unsupported", "configured": None},
    }}}})
    row = report["platforms"]["codex"]
    assert row["authorized"] == row["goal_requested"] == []
    assert row["observed_configured"] == ["memory_delivery"]
    assert row["capabilities"]["memory_delivery"]["opt_in"] is True
    assert row["capabilities"]["memory_delivery"]["host_status"] == "unknown"
    assert row["capabilities"]["tool_hooks"]["status"] == "partial"
    assert row["unclassified_capabilities"] == ["future_event"]
    assert "permission_hooks" in row["unsupported_capabilities"]
    assert "permission_hooks" not in row["unclassified_capabilities"]
    assert "已配置 memory_delivery" in "\n".join(reporting.format_report(report))


def test_historical_caption_and_unconfirmed_handoff_are_preserved(local_check):
    repo, framework, _ = local_check
    audit = {"dispatch_support": {"decisions": [{"state": "UNCONFIRMED", "handoff_reason": "model_receipt_unverified"}]}}
    report = reporting.build_report(repo, framework, {"goal_source": "historical_checkpoint", "platforms": {
        "codex": {"requested": ["memory_delivery"], "configured": ["memory_delivery"], "write_goals": ["memory_delivery"]},
    }}, audit=audit)
    reading = report["platforms"]["codex"]
    assert reading["authorized"] == [] and reading["goal_requested"] == ["memory_delivery"]
    assert reading["capabilities"]["memory_delivery"]["write_goal"] is False
    item = report["dispatch_support"]["decisions"][0]
    assert item["reported_state"] == "UNCONFIRMED" and item["handoff_reason"] == "model_receipt_unverified"
    assert item["verified_adoption"] == "UNKNOWN"
    human = "\n".join(reporting.format_report(report))
    assert "前次核准目標重查（未授予寫入權）　1/1" in human
    assert "送達未確認" in human and "模型接收收據未驗證" in human


@pytest.mark.parametrize(("group", "required", "loaded", "overlap", "status", "reason", "affected"), [
    ("native", [], [], ["governance"], "not_comparable", "native_group_contaminated", ["governance"]),
    ("governance", ["memory_delivery"], [], [], "not_comparable", "required_capabilities_not_loaded", ["memory_delivery"]),
    ("governance", ["memory_delivery"], ["memory_delivery"], [], "eligible_for_further_assessment", "reported_group_checks_pass", []),
    ("native", [], [], [], "eligible_for_further_assessment", "reported_group_checks_pass", []),
    ("governance", [], [], [], "insufficient_evidence", "group_or_comparison_evidence_incomplete", []),
])
def test_experiment_group_comparability_is_separate_from_benefit(experiment, group, required, loaded, overlap, status, reason, affected):
    baseline, event = experiment
    baseline.update(group=group, required=required, loaded=loaded, control_overlap=overlap)

    result = reporting.project_experiment(baseline, event, {"evidence_ref": "fixture/pair"})

    assert result["group_assessment"] == {"group": group, "status": status, "reason": reason,
                                           "affected_capabilities": affected}
    assert result["after"]["comparison_status"] == status
    assert result["after"]["benefit"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.parametrize("overlap", [[None], [""], ["  invalid"], "governance"])
def test_malformed_native_overlap_is_insufficient(experiment, overlap):
    baseline, event = experiment
    baseline.update(group="native", control_overlap=overlap)
    result = reporting.project_experiment(baseline, event, {"evidence_ref": "fixture/pair"})
    assert result["before"]["control_overlap"] is None
    assert result["group_assessment"]["status"] == "insufficient_evidence"


def test_missing_loaded_evidence_and_inconsistent_governance_data_are_distinct(experiment):
    baseline, event = experiment
    baseline.update(group="governance", required=["memory_delivery"])
    del baseline["loaded"]
    comparison = {"evidence_ref": "fixture/pair"}
    missing = reporting.project_experiment(baseline, event, comparison)
    assert missing["before"]["group"] == "governance"
    assert missing["before"]["required"] == ["memory_delivery"]
    assert missing["before"]["loaded"] is None
    assert missing["group_assessment"]["status"] == "insufficient_evidence"
    baseline.update(loaded=["memory_delivery"], disabled=["memory_delivery"])
    inconsistent = reporting.project_experiment(baseline, event, comparison)
    assert inconsistent["group_assessment"]["status"] == "not_comparable"
    assert inconsistent["group_assessment"]["reason"] == "capabilities_both_loaded_and_disabled"


@pytest.mark.parametrize(("metadata", "expected_state", "summary"), [
    (None, "installed_not_loaded", "FAIL"),
    (("untrusted", True), "installed_untrusted", "FAIL"),
    (("modified", True), "installed_modified", "FAIL"),
    (("trusted", False), "disabled", "FAIL"),
    (("trusted", True), "installed_trusted", "PASS"),
    ("bad_response", "trust_unknown", "UNKNOWN"),
    ("foreign_tree", "trust_unknown", "UNKNOWN"),
])
def test_codex_trust_readback_distinguishes_native_evidence(local_check, monkeypatch, metadata, expected_state, summary):
    repo, framework, _ = local_check
    trust = reporting.codex_hook_trust_status
    config = repo / ".codex/hooks.json"
    config.parent.mkdir()
    names = {"SessionStart": ("session_start", "sessionStart"), "Stop": ("stop", "stop")}
    raw = json.dumps({"hooks": {event: [{"hooks": [{"type": "command", "command": "fixture only"}]}]
                                for event in names}}).encode()
    config.write_bytes(raw)
    queries = []
    monkeypatch.setattr(trust, "_resolve_codex", lambda binary: ["fixture-executable"])

    def query(cwd, command, timeout):
        assert cwd == repo and command == ["fixture-executable"] and timeout == 2.0
        queries.append(cwd)
        if metadata == "bad_response":
            return {}
        if metadata == "foreign_tree":
            return {"data": [{"cwd": str(repo.parent), "hooks": [], "errors": [], "warnings": []}]}
        rows = [] if metadata is None else [
            {"key": f"{config}:{key}:0:0", "eventName": event, "sourcePath": str(config), "source": "project",
             "currentHash": "sha256:fixture", "trustStatus": metadata[0], "enabled": metadata[1]}
            for key, event in names.values()
        ]
        return {"data": [{"cwd": str(repo), "hooks": rows, "errors": [], "warnings": []}]}

    monkeypatch.setattr(trust, "_query_hooks", query)
    skipped = reporting.build_report(repo, framework, {})
    assert "hook_trust" not in skipped["platforms"]["codex"] and not queries
    static = reporting.build_report(repo, framework, {}, include_codex_trust=True)["platforms"]["codex"]
    assert not queries and not static["hook_trust"]["live_query_requested"]
    assert static["trusted_or_loaded"] == "UNKNOWN"
    assert static["hook_trust"]["diagnostic_command"]
    report = reporting.build_report(repo, framework, {}, query_codex_trust=True)
    restored = json.loads(json.dumps(report))
    codex = restored["platforms"]["codex"]
    assert queries == [repo] and config.read_bytes() == raw
    assert codex["trusted_or_loaded"] == summary
    assert {row["state"] for row in codex["hook_trust"]["hooks"]} == {expected_state}
    assert codex["triggered"] == codex["executed"] == codex["effective"] == "UNKNOWN"
    text = "\n".join(reporting.format_report(restored))
    for row in codex["hook_trust"]["hooks"]:
        assert row["label"] in text and row["reason"] in text
        if expected_state != "installed_trusted":
            assert row["next_action"] and row["next_action"] in text


@pytest.mark.parametrize(("status", "is_status_query", "exit_code", "label"), [
    ("configured", False, 0, "核准項已配置，實際生效待查"),
    ("blocked", False, 1, "受阻"),
    ("incomplete", False, 1, "導入未完成，請核對共用資源及核准配置"),
    ("partial", False, 1, "僅部分完成，請核對框架狀態"),
    ("local_only", True, 0, "本機唯讀查詢，未確認遠端最新版"),
])
def test_cli_human_json_and_exit_code_agree(monkeypatch, capsys, status, is_status_query, exit_code, label):
    def execute(args, result):
        assert args.status is is_status_query
        result.update(status=status)
        if status == "blocked":
            result["error"] = "fixture refusal"
        if status == "partial":
            result["framework_status"] = "partially_updated"

    monkeypatch.setattr(f7_adoption, "_execute", execute)
    assert f7_adoption._run(argparse.Namespace(format="json", status=is_status_query)) == exit_code
    machine = json.loads(capsys.readouterr().out)
    assert machine["status"] == status
    assert f7_adoption._run(argparse.Namespace(format="human", status=is_status_query)) == exit_code
    human = capsys.readouterr().out
    assert f"AGF 本機導入結果 {label}" in human
    if status == "blocked":
        assert machine["error"] in human
    if status == "partial":
        assert machine["framework_status"] == "partially_updated"
        assert "框架尚有未完成項目" in human


@pytest.mark.parametrize("opt_in", [False, True])
def test_daily_status_exposes_static_trust_and_queries_only_with_opt_in(local_check, monkeypatch, capsys, opt_in):
    repo, framework, _ = local_check
    config = repo / ".codex/hooks.json"
    config.parent.mkdir()
    config.write_text('{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"fixture"}]}]}}', encoding="utf-8")
    queries = []
    impl = reporting.codex_hook_trust_status
    monkeypatch.setattr(impl, "_resolve_codex", lambda binary: ["fixture"])

    def query(repo_path, _cmd, _timeout):
        queries.append(repo_path)
        return {"data": [{"cwd": str(repo_path), "hooks": [], "errors": [], "warnings": []}]}

    def execute(args, result):
        result.update(status="local_only", identity={"root": str(repo), "framework": str(framework)},
                      configuration={}, goal_source="none", preview={}, repo_role="submodule_consumer",
                      target="target", tool_revision="source", write_targets={})

    monkeypatch.setattr(impl, "_query_hooks", query)
    monkeypatch.setattr(f7_adoption, "_execute", execute)
    assert f7_adoption._run(argparse.Namespace(format="json", status=True, codex_hook_trust=opt_in, dispatch_audit=None)) == 0
    machine = json.loads(capsys.readouterr().out)
    status = machine["report"]["platforms"]["codex"]["hook_trust"]
    assert machine["status"] == "local_only" and status["live_query_requested"] is opt_in
    assert status["repo_root"] == str(repo)
    assert queries == ([repo] if opt_in else [])
    event = next(row for row in status["hooks"] if row["event"] == "SessionStart")
    assert event["state"] == ("installed_not_loaded" if opt_in else "trust_unknown")
    assert f7_adoption._run(argparse.Namespace(format="human", status=True, codex_hook_trust=opt_in, dispatch_audit=None)) == 0
    human = capsys.readouterr().out
    assert event["label"] in human and event["next_action"] in human
    if not opt_in:
        assert status["diagnostic_command"] in human and not queries


@pytest.mark.parametrize("bound", [True, False])
def test_unverified_schema_memory_requires_exact_session_start_and_opt_in(bound):
    row = {"requested": ["memory_delivery", "tool_hooks"], "configured": [],
           "observed": ["memory_delivery", "tool_hooks"], "status": "blocked",
           "reason": "One or more requested events cannot be safely configured.",
           "observed_events": ["PreToolUse"], "missing_events": ["PreToolUse"],
           "event_gaps": {k: "UNVERIFIED: No schema" for k in ["PreToolUse", "memory_delivery"]},
           "capabilities": {"memory_delivery": {"configured": bound, "opt_in": True,
                                                 "observed_events": ["SessionStart"] if bound else []}}}
    assert reporting._compatibility_only_block(row) is bound
    row["capabilities"]["memory_delivery"]["opt_in"] = False
    assert not reporting._compatibility_only_block(row)
