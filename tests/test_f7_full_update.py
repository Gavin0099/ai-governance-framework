from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import asdict
from datetime import date as _date
from pathlib import Path
from unittest import mock

import pytest

from governance_tools import external_governance_submodule_updater as updater_module
from governance_tools import f7_full_update
from governance_tools.external_governance_submodule_updater import UpdateResult
from governance_tools.f7_full_update import (
    _agents_memory_workflow_router_present,
    _ensure_agents_keyed_sections,
    classify_repo,
    format_human,
    run_f7_full_update,
)
from governance_tools.update_receipt import RECEIPT_RELATIVE_PATH


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=updater_module._git_env(),
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stderr or completed.stdout)
    return completed.stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "remote", "add", "origin", "https://example.invalid/test/fixture.git")


# F-7 runs the target checkout's hook validator in a subprocess after install.
# The fixture framework delegates to this repository's validator.
_DELEGATING_HOOK_VALIDATOR = (
    "import runpy, sys\n"
    f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
    "for name in [m for m in sys.modules if m.split('.')[0] == 'governance_tools']:\n"
    "    del sys.modules[name]\n"
    "runpy.run_module('governance_tools.hook_install_validator', run_name='__main__', alter_sys=True)\n"
)


def _make_framework(root: Path) -> None:
    _init_repo(root)
    _write(root / ".governance/version_manifest.yaml", "default_self_smoke_contract_dependency: not_applicable\n")
    _write(root / "README.md", "[![Version](https://img.shields.io/badge/version-1.3.0-blue.svg)]\n")
    _write(
        root / "scripts" / "hooks" / "pre-commit",
        "#!/usr/bin/env bash\n"
        "# AI Governance Framework\n"
        'MEMORY_WORKFLOW_TOOL="$FRAMEWORK_ROOT/governance_tools/memory_workflow.py"\n'
        '"$MEMORY_WORKFLOW_TOOL" --repo "$TARGET_REPO_ROOT" --check --format json || true\n',
    )
    _write(root / "scripts" / "hooks" / "pre-push", "#!/usr/bin/env bash\n# AI Governance Framework\n")
    _write(root / "scripts/lib/python.sh", "")
    _write(root / "scripts/run-runtime-governance.sh", "")
    _write(root / "governance_tools/plan_freshness.py", "")
    _write(root / "governance_tools/contract_validator.py", "")
    _write(root / "governance_tools/memory_workflow.py", "")
    _write(root / "governance_tools/hook_install_validator.py", _DELEGATING_HOOK_VALIDATOR)
    _write(
        root / "governance/copilot-instructions-template.md",
        "# Copilot Workspace Instructions\n<!-- AI Governance Framework: copilot-instructions v1.0 -->\n",
    )
    _write(root / "governance/framework.lock.json", "{}\n")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "seed framework")
    head = _git(root, "rev-parse", "HEAD")
    _write(
        root / "governance/framework.lock.json",
        json.dumps(
            {
                "framework_repo": "https://github.com/Gavin0099/ai-governance-framework.git",
                "adopted_release": "1.3.0",
                "adopted_commit": "stale-template-commit",
                "framework_interface_version": "1",
                "framework_compatible": ">=1.0.0,<2.0.0",
            },
            indent=2,
        ),
    )


def _make_external_contract_repo(repo: Path) -> None:
    _init_repo(repo)
    _write(
        repo / "PLAN.md",
        f"> **最後更新**: {_date.today().isoformat()}\n> **Owner**: test\n> **Freshness**: Sprint (7d)\n",
    )
    _write(repo / "AGENTS.md", "# Contract Agent Rules\n\n- Read contract.yaml first.\n- Preserve this domain rule.\n")
    _write(repo / "CHECKLIST.md", "# Checklist\n")
    _write(repo / "memory" / "02_project_facts.md", "# Project Facts\n\n- target_os: windows\n- language: markdown\n- runtime: none\n- test_command: python -m pytest\n")
    _write(repo / "rules/domain/safety.md", "# Rule\n")
    _write(repo / "validators/checker.py", "print('ok')\n")
    _write(
        repo / "contract.yaml",
        "name: sample-contract\n"
        "domain: rtl\n"
        "plugin_version: \"1.0.0\"\n"
        "framework_interface_version: \"1\"\n"
        "framework_compatible: \">=1.0.0,<2.0.0\"\n"
        "documents:\n  - CHECKLIST.md\n"
        "ai_behavior_override:\n  - AGENTS.md\n"
        "rule_roots:\n  - rules\n"
        "validators:\n  - validators/checker.py\n",
    )


def _make_f7_target_fixture(tmp_path: Path, monkeypatch) -> tuple[Path, Path, str, str, str]:
    """Real local Git transport; only unrelated post-update reporting is stubbed."""
    remote = tmp_path / "framework-remote"
    _make_framework(remote)
    _write(remote / "baselines/repo-min/AGENTS.base.md", "# Framework baseline\n")
    _write(
        remote / "baselines/repo-min/AGENTS.md",
        "# Agent rules\n\n## AI Governance Update Intent Rule\n\n"
        "Use F-7.\n\n## Repo-Specific Risk Levels\n\nN/A\n",
    )
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "complete local fixture")
    before_head = _git(remote, "rev-parse", "HEAD")
    _write(remote / "README.md", "explicit target X\n")
    _git(remote, "commit", "-am", "target X")
    target_x = _git(remote, "rev-parse", "HEAD")
    _write(remote / "README.md", "remote main Y\n")
    _git(remote, "commit", "-am", "main Y")
    target_y = _git(remote, "rev-parse", "HEAD")

    repo = tmp_path / "consumer"
    _init_repo(repo)
    _git(
        repo, "-c", "protocol.file.allow=always", "submodule", "add",
        str(remote), "ai-governance-framework",
    )
    checkout = repo / "ai-governance-framework"
    _git(checkout, "checkout", before_head)
    _write(
        repo / "governance/framework.lock.json",
        json.dumps({"adopted_commit": before_head}) + "\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pin original framework")

    # Target resolution, clean-state guards, Git mutation, lock and receipt
    # persistence remain real. Hook deployment and maturity are separate scopes.
    monkeypatch.setattr(
        f7_full_update, "install_governance_hooks",
        mock.Mock(return_value=mock.Mock(ok=True, changed_files=[], backups=[], errors=[], warnings=[])),
    )
    for module in (f7_full_update, updater_module):
        monkeypatch.setattr(module, "_governance_maturity_stage", lambda *_args: {})
    return repo, checkout, before_head, target_x, target_y


@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
@pytest.mark.parametrize("explicit_target", [True, False], ids=["explicit_X", "implicit_main_Y"])
def test_f7_real_submodule_target_identity(tmp_path: Path, monkeypatch, apply, explicit_target) -> None:
    repo, checkout, before_head, target_x, target_y = _make_f7_target_fixture(tmp_path, monkeypatch)
    assert _git(checkout, "ls-remote", "origin", "main").split()[0] == target_y
    expected_head = target_x if explicit_target else target_y
    before_lock = (repo / "governance/framework.lock.json").read_bytes()

    # Deliberately retain F-7's default fetch_ref="main" in both modes.
    result = run_f7_full_update(
        repo_root=repo, framework_root=checkout, apply=apply,
        target_ref=target_x if explicit_target else None,
    )

    backend = result.details["submodule_backend"]
    assert result.ok, result.errors
    assert result.repo_role == "submodule_consumer"
    assert backend["target_head"] == expected_head
    assert backend["before_head"] == before_head
    assert backend["after_head"] == (expected_head if apply else before_head)
    assert _git(checkout, "rev-parse", "HEAD") == (expected_head if apply else before_head)
    assert backend["target_source"] == (
        "explicit_target_ref" if explicit_target
        else "fresh_remote_fetch_head" if apply else "fresh_remote_ls_remote"
    )
    resolution = backend["full_update_stage_report"]["details"]["target_resolution"]
    assert resolution["target_fresh_upstream_verified"] is (not explicit_target)
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    if apply:
        lock = json.loads((repo / "governance/framework.lock.json").read_text(encoding="utf-8"))
        receipt = json.loads((repo / RECEIPT_RELATIVE_PATH).read_text(encoding="utf-8"))
        assert lock["adopted_commit"] == expected_head
        assert receipt["framework_after"] == expected_head
        assert receipt["lock_adopted_commit"] == expected_head
        assert receipt["remote_evidence"]["target_head"] == expected_head
        assert receipt["remote_evidence"]["target_fresh_upstream_verified"] is (not explicit_target)
    else:
        assert (repo / "governance/framework.lock.json").read_bytes() == before_lock
        assert not (repo / RECEIPT_RELATIVE_PATH).exists()
        assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
def test_f7_real_submodule_invalid_explicit_target_fails_without_fallback(
    tmp_path: Path, monkeypatch, apply,
) -> None:
    repo, checkout, before_head, _target_x, target_y = _make_f7_target_fixture(tmp_path, monkeypatch)
    assert _git(checkout, "ls-remote", "origin", "main").split()[0] == target_y
    before_lock = (repo / "governance/framework.lock.json").read_bytes()

    result = run_f7_full_update(
        repo_root=repo, framework_root=checkout, apply=apply,
        target_ref="refs/heads/missing-explicit-target",
    )

    assert result.ok is False
    assert result.errors
    assert result.details["submodule_backend"]["target_head"] == ""
    assert _git(checkout, "rev-parse", "HEAD") == before_head
    assert (repo / "governance/framework.lock.json").read_bytes() == before_lock
    assert not (repo / RECEIPT_RELATIVE_PATH).exists()
    assert _git(repo, "status", "--porcelain") == ""
    f7_full_update.install_governance_hooks.assert_not_called()


@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
def test_f7_precheck_matches_real_submodule_instruction_refresh(tmp_path: Path, monkeypatch, apply) -> None:
    repo, checkout, _before, target, _latest = _make_f7_target_fixture(tmp_path, monkeypatch)
    # This target fixture has no agent-contract template, so the real backend
    # instruction refresh is the complete AGENTS rewrite for this target.
    result = run_f7_full_update(
        repo_root=repo, framework_root=checkout, apply=apply, target_ref=target,
    )
    prediction = result.stages["instruction_budget_precheck"]
    assert prediction["errors"] == []
    assert prediction["source_revision"] == target
    if apply:
        assert prediction["predicted"]["on_disk_bytes"] == (repo / "AGENTS.md").stat().st_size
    else:
        assert not (repo / "AGENTS.md").exists()
        assert prediction["predicted"]["on_disk_bytes"] > 0


# A consumer-owned, keyed rule placed between the update-intent heading and the
# risk-levels heading: the shape lecroy-vse-toolkit had when F-7 deleted its rule.
_CONSUMER_RULE_IN_UPDATE_RANGE = (
    "## Product State Authority Rule\n"
    "<!-- governance:key=product_state_authority -->\n\n"
    "- Resolve product state from PLAN.md before handoff memory.\n"
)
_CONSUMER_AGENTS_WITH_RULE_IN_UPDATE_RANGE = (
    "# Consumer\n\n"
    "## AI Governance Update Intent Rule\n\n"
    "STALE_UPDATE_INTENT_TEXT\n\n"
    "## AI Governance Memory Workflow Router\n"
    "<!-- governance:key=memory_workflow -->\n"
    "- Canonical writer signal: `governance_tools.memory_record` / `memory_record.py`.\n\n"
    + _CONSUMER_RULE_IN_UPDATE_RANGE
    + "\n## Repo-Specific Risk Levels\n\n- L1: docs only\n"
)


def _commit_consumer_agents(repo: Path) -> bytes:
    agents = repo / "AGENTS.md"
    _write(agents, _CONSUMER_AGENTS_WITH_RULE_IN_UPDATE_RANGE)
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-m", "consumer instructions")
    return agents.read_bytes()


def test_f7_apply_keeps_consumer_rule_in_update_range_and_backs_up_first(
    tmp_path: Path, monkeypatch
) -> None:
    """Regression: F-7 apply deleted a consumer rule and still reported success.

    Observed 2026-11-16 on lecroy-vse-toolkit: the instruction refresh replaced
    everything from the update-intent heading to the risk-levels heading, so
    `## Product State Authority Rule` vanished under `full_update_completed`.
    The only AGENTS.md backup came from the hook installer, after the refresh,
    so it did not hold the deleted text either.
    """
    repo, checkout, _before, target, _latest = _make_f7_target_fixture(tmp_path, monkeypatch)
    agents = repo / "AGENTS.md"
    original = _commit_consumer_agents(repo)

    entry: dict[str, object] = {}
    real_update = f7_full_update.update_governance_submodule

    def observe_first_mutation(**kwargs):
        # The updater makes the run's first write; record what exists before it.
        entry["agents"] = agents.read_bytes()
        entry["backups"] = {path.name: path.read_bytes() for path in repo.glob("AGENTS.md.bak.*")}
        return real_update(**kwargs)

    monkeypatch.setattr(f7_full_update, "update_governance_submodule", observe_first_mutation)

    result = run_f7_full_update(
        repo_root=repo, framework_root=checkout, apply=True, target_ref=target,
    )

    assert result.ok, result.errors
    text = agents.read_text(encoding="utf-8")
    # Silent deletion fails here.
    assert text.count(_CONSUMER_RULE_IN_UPDATE_RANGE) == 1
    # The refresh did run: the framework section is the target's text.
    assert "Use F-7." in text
    assert "STALE_UPDATE_INTENT_TEXT" not in text
    assert any(
        "agents-consumer-section:" in warning and "## Product State Authority Rule" in warning
        for warning in result.warnings
    ), result.warnings

    # The backup existed, holding the untouched file, before the first mutation.
    assert entry["agents"] == original
    assert list(entry["backups"].values()) == [original]
    (backup_name,) = entry["backups"]
    assert [path.name for path in repo.glob("AGENTS.md.bak.*")] == [backup_name]
    assert (repo / backup_name).read_bytes() == original
    assert any(
        backup_name in warning and "kept a backup at" in warning for warning in result.warnings
    ), result.warnings
    assert result.details["agents_pre_apply_backup"].endswith(backup_name)
    # The installer is told, so it does not take a second, later copy.
    install_kwargs = f7_full_update.install_governance_hooks.call_args.kwargs
    assert "AGENTS.md" in install_kwargs["backed_up_by_caller"]


def test_f7_apply_that_leaves_agents_unchanged_leaves_no_backup(
    tmp_path: Path, monkeypatch
) -> None:
    repo, checkout, _before, target, _latest = _make_f7_target_fixture(tmp_path, monkeypatch)
    _commit_consumer_agents(repo)
    first = run_f7_full_update(repo_root=repo, framework_root=checkout, apply=True, target_ref=target)
    assert first.ok, first.errors
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "commit first apply")
    settled = (repo / "AGENTS.md").read_bytes()
    backups_before = {path.name: path.read_bytes() for path in repo.glob("AGENTS.md.bak.*")}

    second = run_f7_full_update(repo_root=repo, framework_root=checkout, apply=True, target_ref=target)

    assert second.ok, second.errors
    assert (repo / "AGENTS.md").read_bytes() == settled
    assert {path.name: path.read_bytes() for path in repo.glob("AGENTS.md.bak.*")} == backups_before
    assert "agents_pre_apply_backup" not in second.details
    assert not any("kept a backup at" in warning for warning in second.warnings), second.warnings


@pytest.mark.parametrize("target_report", ["valid", "import_error", "missing_reasons", "invalid_reasons"])
def test_f7_assesses_codex_with_post_checkout_modules(tmp_path, monkeypatch, target_report):
    import governance_tools
    from governance_tools import hook_infra_installer

    repo, checkout, _, _, _ = _make_f7_target_fixture(tmp_path, monkeypatch)
    original_agents = _commit_consumer_agents(repo)
    _write(repo / ".codex/hooks.json", '{"hooks": {}}\n')
    _git(repo, "add", ".codex/hooks.json")
    _git(repo, "commit", "-m", "declare Codex hooks")

    remote = tmp_path / "framework-remote"
    _write(remote / "governance_tools/hook_infra_installer.py", "added_at_target = 'target wiring'\n")
    manager = "from governance_tools.hook_infra_installer import added_at_target\n"
    if target_report == "import_error":
        manager += "raise ImportError('target assessment failed')\n"
    _write(remote / "governance_tools/manage_agent_closeout.py", manager)
    reports = {
        "valid": "'status': 'installed_correctly', 'stop_wiring': 'consistent', 'reasons': [added_at_target]",
        "missing_reasons": "'status': 'not_verified', 'stop_wiring': 'not_verified'",
        "invalid_reasons": "'status': 'not_verified', 'reasons': None",
    }
    _write(
        remote / "governance_tools/codex_session_start_wiring.py",
        "from governance_tools.manage_agent_closeout import added_at_target\n"
        "def assess_codex_session_start(repo_root, framework_root):\n"
        f"    return {{'report_only': True, {reports.get(target_report, reports['valid'])}}}\n",
    )
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "add target-only hook installer symbol")
    target = _git(remote, "rev-parse", "HEAD")
    _git(checkout, "-c", "protocol.file.allow=always", "fetch", "origin", "main")
    # F-7 already imported the old installer. A lazy import after checkout
    # resolves the new manager on disk against that old installer in memory.
    assert not hasattr(hook_infra_installer, "added_at_target")
    monkeypatch.setattr(governance_tools, "__path__", [str(checkout / "governance_tools"), *governance_tools.__path__])
    monkeypatch.delitem(sys.modules, "governance_tools.manage_agent_closeout", raising=False)
    monkeypatch.setattr(f7_full_update, "_copilot_hook_post_install_errors", lambda *_: [])

    result = run_f7_full_update(repo_root=repo, framework_root=checkout, apply=True, target_ref=target)

    assert result.ok, result.errors
    assert _git(checkout, "rev-parse", "HEAD") == target
    stage = result.stages["codex_session_start"]
    if target_report == "valid":
        assert stage["stop_wiring"] == "consistent"
        assert stage["reasons"] == ["target wiring"]
    else:
        assert stage["status"] == "not_verified"
        if target_report == "missing_reasons":
            assert "reasons" not in stage
        else:
            warning = {
                "import_error": "target assessment failed",
                "invalid_reasons": "invalid Codex wiring assessment reasons",
            }[target_report]
            assert any(warning in message for message in result.warnings), result.warnings
    backup = Path(result.details["agents_pre_apply_backup"])
    assert backup.read_bytes() == original_agents
    assert list(repo.glob("AGENTS.md.bak.*")) == [backup]


def test_f7_apply_refuses_before_any_write_when_agents_backup_fails(
    tmp_path: Path, monkeypatch
) -> None:
    repo, checkout, before_head, target, _latest = _make_f7_target_fixture(tmp_path, monkeypatch)
    original = _commit_consumer_agents(repo)

    def no_space(_repo_root):
        raise OSError("disk full")

    monkeypatch.setattr(f7_full_update, "_backup_agents_before_apply", no_space)
    updater = mock.Mock(side_effect=AssertionError("updater must not run without a backup"))
    monkeypatch.setattr(f7_full_update, "update_governance_submodule", updater)

    result = run_f7_full_update(repo_root=repo, framework_root=checkout, apply=True, target_ref=target)

    assert result.ok is False
    assert result.f7_final_status == "blocked"
    assert any("could not back up AGENTS.md before apply" in error for error in result.errors)
    updater.assert_not_called()
    f7_full_update.install_governance_hooks.assert_not_called()
    assert (repo / "AGENTS.md").read_bytes() == original
    assert _git(checkout, "rev-parse", "HEAD") == before_head
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_f7_precheck_predicts_complete_external_apply(tmp_path: Path, newline: bytes) -> None:
    framework, repo = tmp_path / "framework", tmp_path / "consumer"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(
        framework / "governance/agent-contract-template.md",
        "<!-- AI Governance Framework: agent-contract BEGIN -->\n"
        "- Follow the canonical contract.\n"
        "<!-- AI Governance Framework: agent-contract END -->\n",
    )
    agents = repo / "AGENTS.md"
    agents.write_bytes(b"\xef\xbb\xbf" + agents.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline))
    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)
    prediction = result.stages["instruction_budget_precheck"]
    assert prediction["errors"] == []
    assert prediction["predicted"]["on_disk_bytes"] == len(agents.read_bytes())
    assert b"Follow the canonical contract." in agents.read_bytes()
    assert b"Preserve this domain rule." in agents.read_bytes()


def test_f7_precheck_uses_target_checkout_when_consumer_has_not_fetched_it(tmp_path: Path, monkeypatch) -> None:
    repo, checkout, before, _target, _latest = _make_f7_target_fixture(tmp_path, monkeypatch)
    source = tmp_path / "framework-remote"
    _write(source / "README.md", "new target not fetched by consumer\n")
    _git(source, "commit", "-am", "new target")
    target = _git(source, "rev-parse", "HEAD")

    def observe(report):
        assert report["errors"] == []
        assert report["source_revision"] == target
        assert report["source_root"] == str(source.resolve())
        assert _git(checkout, "rev-parse", "HEAD") == before
        # The read-only precheck must not fetch even the object into the consumer.
        completed = subprocess.run(["git", "-C", str(checkout), "cat-file", "-e", target], capture_output=True)
        assert completed.returncode != 0

    result = run_f7_full_update(repo_root=repo, framework_root=source, apply=True, precheck_observer=observe)
    assert result.stages["instruction_budget_precheck"]["source_revision"] == target
    assert _git(checkout, "rev-parse", "HEAD") == target
    assert result.stages["instruction_budget_precheck"]["predicted"]["on_disk_bytes"] == (repo / "AGENTS.md").stat().st_size


def test_f7_precheck_matches_partial_instruction_refresh_and_install(tmp_path: Path, monkeypatch) -> None:
    repo, checkout, _before, _target, _latest = _make_f7_target_fixture(tmp_path, monkeypatch)
    source = tmp_path / "framework-remote"
    _write(source / "governance/agent-contract-template.md",
           "<!-- AI Governance Framework: agent-contract BEGIN -->\n"
           "- Canonical template instruction.\n"
           "<!-- AI Governance Framework: agent-contract END -->\n")
    _git(source, "add", ".")
    _git(source, "commit", "-m", "target with contract template")
    target = _git(source, "rev-parse", "HEAD")
    _git(checkout, "fetch", "origin")
    _write(repo / "AGENTS.md", "# Consumer\n\n## AI Governance Update Intent Rule\n- Consumer text without a Risk Levels boundary.\n")
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-m", "consumer instructions")

    def install_surfaces(consumer: Path, framework: Path, *, backed_up_by_caller=()):
        from governance_tools.hook_installer import _apply_agent_contract_surfaces

        changed, errors = [], []
        _apply_agent_contract_surfaces(
            consumer, framework, installed=[], changed=changed, backups=[], errors=errors,
            backed_up_by_caller=backed_up_by_caller,
        )
        return mock.Mock(ok=not errors, changed_files=changed, backups=[], errors=errors, warnings=[])

    # Local instruction errors live in the backend stage report, while its
    # operation still succeeds. F-7 therefore reaches the real surface writer.
    monkeypatch.setattr(f7_full_update, "install_governance_hooks", install_surfaces)
    monkeypatch.setattr(f7_full_update, "_copilot_hook_post_install_errors", lambda *_args: [])
    result = run_f7_full_update(repo_root=repo, framework_root=source, target_ref=target, apply=True)
    prediction = result.stages["instruction_budget_precheck"]
    assert prediction["status"] == "not_verified"
    assert "missing a Risk Levels heading" in " ".join(prediction["errors"])
    assert prediction["predicted"]["on_disk_bytes"] == (repo / "AGENTS.md").stat().st_size
    assert b"Canonical template instruction." in (repo / "AGENTS.md").read_bytes()
    assert result.stages["repo_local_instruction"] == "blocked"
    assert result.f7_final_status not in {"completed", "full_update_completed"}


def test_classify_repo_detects_external_contract_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _make_external_contract_repo(repo)

    assert classify_repo(repo) == "external_contract_repo"


def test_classify_repo_prefers_gitmodules_submodule_when_status_helper_fails(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    _make_external_contract_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    (repo / "ai-governance-framework").mkdir()

    import governance_tools.f7_full_update as f7

    original_git = f7._git

    def fake_git(repo_root: Path, args):
        if list(args)[:2] == ["submodule", "status"]:
            return 1, "", "git-submodule helper failed"
        return original_git(repo_root, args)

    monkeypatch.setattr(f7, "_git", fake_git)

    assert classify_repo(repo) == "submodule_consumer"


def test_ready_true_but_f7_partially_updated_when_hooks_and_lock_missing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)

    assert result.repo_role == "external_contract_repo"
    assert result.details["readiness_ready"] is True
    assert result.f7_final_status == "partially_updated"
    assert result.details["strict_external_f7_completed"] is False
    assert result.stages["memory_workflow_router"] == "not_verified"
    assert result.stages["memory_workflow_hook_advisory"] == "not_verified"
    assert result.stages["framework_lock_commit"] == "not_verified"


def test_external_contract_cannot_complete_without_memory_workflow_rollout(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(
        repo / "governance" / "RESPONSE_ENVELOPE_CONTRACT.md",
        "# Response Envelope Contract v0.8\n"
        "> v0.6 historical release note\n",
    )
    _write(
        repo / "AGENTS.md",
        "<!-- governance-baseline: overridable -->\n"
        "<!-- baseline_version: 1.0.0 -->\n"
        + (repo / "AGENTS.md").read_text(encoding="utf-8"),
    )
    _write(repo / "governance" / "framework.lock.json", (framework / "governance" / "framework.lock.json").read_text(encoding="utf-8"))
    _write(repo / ".git" / "hooks" / "pre-commit", "#!/usr/bin/env bash\n# AI Governance Framework\n")
    _write(repo / ".git" / "hooks" / "pre-push", "#!/usr/bin/env bash\n# AI Governance Framework\n")
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", str(framework))
    _write(
        repo / ".github" / "copilot-instructions.md",
        "# Copilot Workspace Instructions\n<!-- AI Governance Framework: copilot-instructions v1.0 -->\n",
    )

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)

    assert result.details["readiness_ready"] is True
    assert result.details["memory_workflow_router_present"] is False
    assert result.details["memory_workflow_hook_advisory_present"] is False
    assert result.f7_final_status == "partially_updated"
    assert result.details["strict_external_f7_completed"] is False
    assert result.details["framework_version_diagnostics"]["adopted_release_current"] is True
    assert result.details["framework_version_diagnostics"]["adopted_commit_current"] is False
    assert "F-7 completion also requires adopted_commit_current" in result.details["framework_version_diagnostics"]["note"]
    assert result.details["agents_baseline_diagnostics"]["baseline_version"] == "1.0.0"
    assert result.details["agents_baseline_diagnostics"]["baseline_version_is_framework_release"] is False
    assert any("release-current is not F-7 completion" in warning for warning in result.warnings)
    assert "governance_maturity_summary" in result.stages
    summary = result.stages["governance_maturity_summary"]
    assert summary["report_only"] is True
    assert summary["runtime_capable"]["value"] == "not_checked"
    rendered = format_human(result)
    assert "[human_readable_update_summary]" in rendered
    assert "F-7 full update workflow means the complete AI Governance update flow" in rendered
    assert "[governance_maturity_summary]" in rendered
    assert "[human_readable_adoption_summary]" in rendered
    assert "runtime_capable=not_checked" in rendered


def test_f7_submodule_backend_carries_router_diagnostics_into_warnings(monkeypatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _init_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    _write(repo / "ai-governance-framework" / "README.md", "partial framework checkout\n")

    import governance_tools.f7_full_update as f7

    router_warning = (
        "memory-workflow-router: AGENTS.md line 7 is an edited memory-writer router line; "
        "left untouched (consumer-owned or unclear ownership). Compare it with the framework "
        "router text by hand."
    )

    def fake_update(warnings):
        def _fake(**_kwargs):
            return UpdateResult(
                ok=True,
                mode="dry_run",
                update_mode="dry_run",
                fast_forward=True,
                repo=str(repo),
                submodule_path="ai-governance-framework",
                before_head="a" * 40,
                target_head="a" * 40,
                after_head="a" * 40,
                staged_files=[],
                committed=False,
                commit_hash=None,
                message="dry run complete",
                errors=[],
                full_update_stage_report={
                    "final_status": "already_current",
                    "framework_pointer": "already_current",
                    "details": {"repo_local_instruction": {"status": "verified", "warnings": warnings}},
                },
            )

        return _fake

    monkeypatch.setattr(f7, "update_governance_submodule", fake_update([]))
    plain = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)
    monkeypatch.setattr(
        f7, "update_governance_submodule", fake_update([router_warning, "unrelated: not a router line"])
    )
    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)

    assert f"f7-diagnostic: {router_warning}" in result.warnings
    assert not any("unrelated: not a router line" in warning for warning in result.warnings)
    rendered = format_human(result)
    assert rendered.index("[warnings]") < rendered.index(f"f7-diagnostic: {router_warning}")
    # Report-only: the diagnostic changes neither ok nor the final status.
    assert (result.ok, result.f7_final_status) == (plain.ok, plain.f7_final_status)


def test_f7_submodule_backend_surfaces_governance_maturity_summary(monkeypatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _init_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    _write(repo / "ai-governance-framework" / "README.md", "partial framework checkout\n")

    import governance_tools.f7_full_update as f7

    def fake_update(**_kwargs):
        return UpdateResult(
            ok=True,
            mode="dry_run",
            update_mode="dry_run",
            fast_forward=True,
            repo=str(repo),
            submodule_path="ai-governance-framework",
            before_head="a" * 40,
            target_head="a" * 40,
            after_head="a" * 40,
            staged_files=[],
            committed=False,
            commit_hash=None,
            message="dry run complete",
            errors=[],
            full_update_stage_report={"final_status": "already_current", "framework_pointer": "already_current"},
        )

    monkeypatch.setattr(f7, "update_governance_submodule", fake_update)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)

    assert result.repo_role == "submodule_consumer"
    assert result.f7_final_status == "already_current"
    assert "governance_maturity_summary" in result.stages
    assert result.stages["governance_maturity_summary"]["report_only"] is True
    assert result.stages["governance_maturity_summary"]["runtime_capable"]["value"] == "not_checked"
    assert result.final_report_requirement["status"] == "required"
    assert "table rows as a table" in result.final_report_requirement["instruction"]
    assert "[human_readable_adoption_summary]" in (
        result.final_report_requirement["human_readable_adoption_summary"]
    )
    payload = asdict(result)
    assert "final_report_requirement" in payload
    assert payload["final_report_table_required"]["status"] == "required"
    assert payload["final_report_table_required"]["update_report_complete"] is True
    assert payload["final_report_table_required"]["completion_claim_allowed"] is True
    assert payload["final_report_table_required"]["must_relay_as"] == "table_rows_verbatim"
    assert "[human_readable_adoption_summary]" in (
        payload["final_report_table_required"]["table_rows"]
    )
    envelope = payload["ai_governance_update_result"]
    assert envelope["report_only"] is True
    assert envelope["framework_update_status"] == {
        "value": "already_current",
        "source": "f7_full_update",
    }
    assert envelope["governance_maturity_summary"]["value"] == "present"
    assert envelope["human_readable_adoption_summary"]["value"] == "reported"
    assert envelope["final_report_requirement"]["value"] == "present"
    assert envelope["update_report_complete"] is True
    assert envelope["completion_claim_allowed"] is True
    rendered = format_human(result)
    assert "[governance_maturity_summary]" in rendered
    assert "[ai_governance_update_result]" in rendered
    assert "framework_update_status=already_current" in rendered
    assert "[human_readable_adoption_summary]" in rendered
    assert "[final_report_requirement]" in rendered
    assert "table rows as a table" in rendered
    assert "整體導入狀態：" in rendered
    assert "AI Governance 功能導入狀態：" in rendered


def test_f7_submodule_staged_blocker_still_relays_adoption_table(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _init_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    _write(repo / "ai-governance-framework" / "README.md", "partial framework checkout\n")
    _git(repo, "add", ".gitmodules")

    import governance_tools.f7_full_update as f7

    called: dict[str, object] = {}

    def fake_update(**kwargs):
        called.update(kwargs)
        return UpdateResult(
            ok=False,
            mode="dry_run",
            update_mode="failed",
            fast_forward=None,
            repo=str(repo),
            submodule_path="ai-governance-framework",
            before_head="a" * 40,
            target_head="",
            after_head="a" * 40,
            staged_files=[],
            committed=False,
            commit_hash=None,
            message="submodule pointer update failed",
            errors=["consuming repo has pre-existing staged files; refusing to mix scopes"],
            full_update_stage_report={
                "final_status": "blocked",
                "framework_pointer": "blocked",
            },
        )

    monkeypatch.setattr(f7, "update_governance_submodule", fake_update)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)

    assert called["dry_run"] is True
    assert result.repo_role == "submodule_consumer"
    assert result.f7_final_status == "blocked"
    assert result.errors == [
        "consuming repo has pre-existing staged files; refusing to mix scopes"
    ]
    assert result.stages["governance_maturity_summary"]["report_only"] is True
    assert result.final_report_requirement["status"] == "required"
    assert result.final_report_table_required["status"] == "required"
    assert result.final_report_table_required["table_rows"]
    assert result.final_report_table_required["update_report_complete"] is True
    assert result.final_report_table_required["completion_claim_allowed"] is True
    assert result.ai_governance_update_result["human_readable_adoption_summary"][
        "value"
    ] == "reported"
    assert result.ai_governance_update_result["update_report_complete"] is True
    assert result.ai_governance_update_result["completion_claim_allowed"] is True
    rendered = format_human(result)
    assert "[human_readable_adoption_summary]" in rendered


def test_f7_orchestrator_staged_blocker_still_relays_adoption_table(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _git(repo, "add", "contract.yaml")

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)

    assert result.repo_role == "external_contract_repo"
    assert result.f7_final_status == "blocked"
    assert result.final_report_table_required["status"] == "required"
    assert result.final_report_table_required["table_rows"]
    assert result.ai_governance_update_result["update_report_complete"] is True
    assert result.ai_governance_update_result["completion_claim_allowed"] is True
    rendered = format_human(result)
    assert "[human_readable_adoption_summary]" in rendered
    assert "framework_update_status=blocked" in rendered


def test_f7_submodule_backend_surfaces_target_freshness_downgrade(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _init_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    _write(repo / "ai-governance-framework" / "README.md", "partial framework checkout\n")

    import governance_tools.f7_full_update as f7

    def fake_update(**_kwargs):
        return UpdateResult(
            ok=True,
            mode="dry_run",
            update_mode="dry_run",
            fast_forward=True,
            repo=str(repo),
            submodule_path="ai-governance-framework",
            before_head="a" * 40,
            target_head="a" * 40,
            after_head="a" * 40,
            staged_files=[],
            committed=False,
            commit_hash=None,
            message="dry run complete",
            errors=[],
            full_update_stage_report={
                "framework_pointer": "not_verified",
                "target_source": "local_tracking_ref_fallback",
                "target_fresh_upstream_verified": False,
                "target_claim_boundary": (
                    "target resolved from local tracking fallback; upstream freshness "
                    "was not verified, so already_current/updated must not be claimed"
                ),
                "final_status": "not_verified",
            },
        )

    monkeypatch.setattr(f7, "update_governance_submodule", fake_update)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)
    rendered = format_human(result)

    assert result.repo_role == "submodule_consumer"
    assert result.f7_final_status == "not_verified"
    assert result.stages["framework_pointer"] == "not_verified"
    assert result.stages["target_source"] == "local_tracking_ref_fallback"
    assert result.stages["target_fresh_upstream_verified"] is False
    assert "target_source=local_tracking_ref_fallback" in rendered
    assert "target_fresh_upstream_verified=False" in rendered
    assert "already_current/updated must not be claimed" in rendered


def test_f7_submodule_backend_preserves_fresh_update_available_status(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _init_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    _write(repo / "ai-governance-framework" / "README.md", "partial framework checkout\n")
    _git(repo, "add", ".gitmodules")

    import governance_tools.f7_full_update as f7

    def fake_update(**_kwargs):
        return UpdateResult(
            ok=True,
            mode="dry_run",
            update_mode="dry_run",
            fast_forward=True,
            repo=str(repo),
            submodule_path="ai-governance-framework",
            before_head="a" * 40,
            target_head="b" * 40,
            after_head="a" * 40,
            staged_files=[],
            committed=False,
            commit_hash=None,
            message="dry run complete",
            errors=[],
            full_update_stage_report={
                "framework_pointer": "not_verified",
                "target_source": "fresh_remote_ls_remote",
                "target_fresh_upstream_verified": True,
                "target_claim_boundary": (
                    "fresh upstream target verified; already_current/updated claims "
                    "are allowed"
                ),
                "final_status": "not_verified",
            },
            target_source="fresh_remote_ls_remote",
        )

    monkeypatch.setattr(f7, "update_governance_submodule", fake_update)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)
    rendered = format_human(result)

    assert result.repo_role == "submodule_consumer"
    assert result.f7_final_status == "not_verified"
    assert result.stages["framework_pointer"] == "not_verified"
    assert result.ai_governance_update_result["framework_update_status"] == {
        "value": "update_available",
        "source": "f7_full_update",
    }
    assert "framework_update_status=update_available" in rendered


def test_f7_submodule_backend_downgrades_completed_when_lock_consistency_is_inconsistent(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _init_repo(repo)
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://github.com/Gavin0099/ai-governance-framework.git\n",
    )
    _make_framework(repo / "ai-governance-framework")

    import governance_tools.f7_full_update as f7

    def fake_update(**_kwargs):
        return UpdateResult(
            ok=True,
            mode="apply",
            update_mode="fast_forward",
            fast_forward=True,
            repo=str(repo),
            submodule_path="ai-governance-framework",
            before_head="a" * 40,
            target_head="b" * 40,
            after_head="b" * 40,
            staged_files=["ai-governance-framework"],
            committed=False,
            commit_hash=None,
            message="submodule pointer update complete",
            errors=[],
            update_receipt={
                "status": "written",
                "path": RECEIPT_RELATIVE_PATH,
                "staged": False,
            },
            full_update_stage_report={
                "framework_pointer": "updated",
                "repo_local_instruction": "updated",
                "memory_writer_coverage": "verified",
                "hook_validator_enforcement": "verified",
                "existing_memory_normalization": "completed",
                "final_status": "full_update_completed",
            },
        )

    monkeypatch.setattr(f7, "update_governance_submodule", fake_update)
    monkeypatch.setattr(
        f7,
        "_governance_maturity_stage",
        lambda *_args, **_kwargs: {
            "report_only": True,
            "lock_consistency": {"value": "inconsistent"},
            "human_readable_adoption_summary": ["[human_readable_adoption_summary]"],
        },
    )

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)
    rendered = format_human(result)

    assert result.repo_role == "submodule_consumer"
    assert result.stages["governance_maturity_summary"]["lock_consistency"]["value"] == "inconsistent"
    assert result.f7_final_status == "partially_updated"
    assert result.update_receipt["status"] == "written"
    assert RECEIPT_RELATIVE_PATH in result.changed_files
    assert "Current result: partially_updated." in rendered


def test_f7_maturity_summary_failure_is_report_only(monkeypatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)

    import governance_tools.f7_full_update as f7

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(f7, "build_governance_maturity_summary", boom)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)
    rendered = format_human(result)

    assert result.ok is True
    assert result.f7_final_status == "partially_updated"
    assert result.stages["governance_maturity_summary"]["status"] == "not_available"
    assert "RuntimeError: boom" in result.stages["governance_maturity_summary"]["reason"]
    envelope = result.ai_governance_update_result
    assert envelope["governance_maturity_summary"]["value"] == "not_available"
    assert "RuntimeError: boom" in envelope["governance_maturity_summary"]["reason"]
    assert envelope["human_readable_adoption_summary"]["value"] == "not_reported"
    assert envelope["update_report_complete"] is False
    assert envelope["completion_claim_allowed"] is False
    assert "complete AI Governance update report" in envelope["cannot_claim"]
    assert "status=not_available" in rendered
    assert "[ai_governance_update_result]" in rendered
    assert "governance_maturity_summary=not_available" in rendered
    assert "RuntimeError: boom" in rendered
    assert "update_report_complete=false" in rendered
    assert "completion_claim_allowed=false" in rendered


def test_external_contract_remediation_plan_excludes_product_and_generated_dirty(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(repo / "Source" / "product.cpp", "dirty product\n")
    _write(repo / "artifacts" / "runtime" / "receipt.json", "{}\n")
    _write(repo / "governance" / "framework.lock.json", "{}\n")

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=False)
    plan = result.details["remediation_plan"]

    assert plan["mode"] == "read_only_plan"
    assert plan["strategy"] == "clean_worktree_recommended"
    assert any(item.startswith("?? Source/") for item in plan["excluded_dirty_scopes"]["product_build_or_submodule"])
    assert any(item.startswith("?? artifacts/") for item in plan["excluded_dirty_scopes"]["generated_or_local_runtime"])
    assert any(item.startswith("?? governance/") for item in plan["allowlisted_dirty"])
    assert any("clean worktree" in warning for warning in result.warnings)


def test_external_contract_apply_generates_required_f7_surfaces(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    assert result.ok is True
    assert result.f7_final_status == "completed"
    assert (repo / "governance" / "framework.lock.json").exists()
    assert (repo / RECEIPT_RELATIVE_PATH).exists()
    lock = json.loads((repo / "governance" / "framework.lock.json").read_text(encoding="utf-8"))
    assert lock["adopted_commit"] == _git(framework, "rev-parse", "HEAD")
    assert lock["adopted_commit"] != "stale-template-commit"
    assert (repo / ".git" / "hooks" / "pre-commit").exists()
    assert (repo / ".git" / "hooks" / "pre-push").exists()
    assert (repo / ".github" / "copilot-instructions.md").exists()
    assert not (repo / ".git" / "hooks" / "ai-governance-framework-root").read_bytes().startswith(b"\xef\xbb\xbf")
    agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "Preserve this domain rule." in agents_text
    assert "governance:key=f7_update_boundary" in agents_text
    assert "governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md" in agents_text
    assert "governance/F7_FULL_UPDATE.md" in agents_text
    assert "governance/RESPONSE_ENVELOPE_CONTRACT.md" in agents_text
    assert "Response envelope contract version: v0.8" in agents_text
    assert f7_full_update.F7_UPDATE_BOUNDARY_BLOCK in agents_text
    assert len(f7_full_update.F7_UPDATE_BOUNDARY_BLOCK.splitlines()) == 3
    assert "--format json` from the framework environment" not in agents_text
    assert "governance:key=memory_workflow" in agents_text
    assert "memory/**" in agents_text
    assert result.final_report_requirement["status"] == "required"
    assert result.final_report_table_required["update_report_complete"] is True
    assert result.final_report_table_required["completion_claim_allowed"] is True
    assert result.ai_governance_update_result["update_report_complete"] is True
    assert result.ai_governance_update_result["completion_claim_allowed"] is True
    assert "table rows as a table" in result.final_report_requirement["instruction"]
    assert "[human_readable_adoption_summary]" in (
        result.final_report_requirement["human_readable_adoption_summary"]
    )
    payload = asdict(result)
    receipt = json.loads((repo / RECEIPT_RELATIVE_PATH).read_text(encoding="utf-8"))
    assert result.update_receipt["status"] == "written"
    assert result.update_receipt["staged"] is False
    assert RECEIPT_RELATIVE_PATH in result.changed_files
    assert receipt["receipt_type"] == "ai_governance_update"
    assert receipt["tool"] == "f7_full_update"
    assert receipt["framework_before"] is None
    assert receipt["framework_after"] == _git(framework, "rev-parse", "HEAD")
    assert receipt["lock_adopted_commit"] == _git(framework, "rev-parse", "HEAD")
    assert receipt["lock_matches_checkout"] is True
    assert receipt["update_status"] == "updated"
    assert "hook/CI enforcement" in receipt["not_claimed"]
    assert "final_report_requirement" in payload
    assert payload["update_receipt"]["status"] == "written"
    assert payload["final_report_table_required"]["status"] == "required"
    assert payload["final_report_table_required"]["must_relay_as"] == "table_rows_verbatim"
    assert "[human_readable_adoption_summary]" in (
        payload["final_report_table_required"]["table_rows"]
    )
    assert payload["ai_governance_update_result"]["framework_update_status"] == {
        "value": "updated",
        "source": "f7_full_update",
    }
    assert (
        payload["ai_governance_update_result"]["lock_consistency"]["value"]
        == payload["stages"]["governance_maturity_summary"]["lock_consistency"]["value"]
    )
    hook_text = (repo / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8")
    assert "MEMORY_WORKFLOW_TOOL" in hook_text
    assert result.stages["framework_lock_commit"] == "verified"
    assert result.stages["memory_workflow_router"] == "verified"
    assert result.stages["memory_workflow_hook_advisory"] == "verified"
    rendered = format_human(result)
    assert "Update receipt status: written." in rendered
    assert "Update receipt path: governance/.update-receipt.json." in rendered
    assert "[ai_governance_update_result]" in rendered
    assert "framework_update_status=updated" in rendered


def test_external_f7_applies_opted_in_lifecycle_with_its_selected_framework(tmp_path, monkeypatch):
    from governance_tools import hook_installer

    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    observed = []

    def record_preflight(target, bound_framework):
        observed.append(("verify", target, bound_framework))

    def record_install(target, bound_framework):
        observed.append(("install", target, bound_framework))
        marker = target / ".codex" / "hooks.json"
        return marker, False

    monkeypatch.setattr(hook_installer, "_preflight_codex_lifecycle", record_preflight)
    monkeypatch.setattr(hook_installer, "_install_codex_lifecycle", record_install)
    run_f7_full_update(repo_root=repo, framework_root=framework, apply=False, codex_lifecycle=True)
    assert observed == []

    updated = run_f7_full_update(
        repo_root=repo, framework_root=framework, apply=True, codex_lifecycle=True,
    )
    assert updated.f7_final_status == "completed", updated.errors
    assert observed == [
        ("verify", repo.resolve(), framework.resolve()),
        ("install", repo.resolve(), framework.resolve()),
    ]


def test_external_contract_apply_refreshes_existing_f7_update_boundary_block(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(
        repo / "AGENTS.md",
        "# Contract Agent Rules\n\n"
        "- Preserve this domain rule.\n\n"
        "<!-- governance:key=f7_update_boundary -->\n"
        "- F-7 updates must preserve existing repo-specific AGENTS.md rules.\n"
        "- Validate F-7 state with `python -X utf8 -m governance_tools.f7_full_update --repo . --format json` from the framework environment.\n"
        "- Required external contract surfaces: contract.yaml, governance/framework.lock.json, .git/hooks/pre-commit, .git/hooks/pre-push, .github/copilot-instructions.md.\n"
        "\n"
        "- Validate F-7 state with `python -X utf8 E:\\BackUp\\Git_EE\\ai-governance-framework\\governance_tools\\f7_full_update.py --repo E:\\BackUp\\Git_EE\\Enumd-private-vault --format json`.\n"
        "\n"
        "## Repo-Specific Notes\n"
        "- Keep this section.\n",
    )

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert result.ok is True
    assert result.f7_final_status == "completed"
    assert result.stages["agents_calibration"] == "updated_preserved_repo_rules"
    assert "Preserve this domain rule." in agents_text
    assert "## Repo-Specific Notes" in agents_text
    assert "Keep this section." in agents_text
    assert "governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md" in agents_text
    assert "governance/F7_FULL_UPDATE.md" in agents_text
    assert "governance/RESPONSE_ENVELOPE_CONTRACT.md" in agents_text
    assert "Response envelope contract version: v0.8" in agents_text
    assert f7_full_update.F7_UPDATE_BOUNDARY_BLOCK in agents_text
    assert len(f7_full_update.F7_UPDATE_BOUNDARY_BLOCK.splitlines()) == 3
    assert "f7_full_update.py --repo E:\\BackUp\\Git_EE\\Enumd-private-vault --format json" in agents_text
    assert "--format json` from the framework environment" not in agents_text


def test_external_contract_apply_marks_legacy_response_envelope_conflict(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(
        repo / "AGENTS.md",
        "# Contract Agent Rules\n\n"
        "<!-- Response envelope contract: v0.1 -->\n"
        "- Keep the existing domain rules.\n",
    )

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert result.ok is True
    assert result.f7_final_status == "partially_updated"
    assert result.stages["response_envelope_surface"] == "conflict"
    assert result.details["response_envelope_conflicts"] == ["AGENTS.md: v0.1"]
    assert "Response envelope contract: v0.1" in agents_text
    assert "Response envelope contract version: v0.8" in agents_text
    assert "governance/RESPONSE_ENVELOPE_CONTRACT.md" in agents_text
    assert any("response envelope contract versions conflict" in warning for warning in result.warnings)


def test_external_contract_apply_detects_previous_v07_reporting_rules(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(
        repo / "AGENTS.md",
        "# Contract Agent Rules\n\n"
        "<!-- Response envelope contract: v0.7 -->\n"
        "- Failed or partial reports must always expand.\n",
    )

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    assert result.f7_final_status == "partially_updated"
    assert result.stages["response_envelope_surface"] == "conflict"
    assert result.details["response_envelope_conflicts"] == ["AGENTS.md: v0.7"]
    agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "Response envelope contract version: v0.8" in agents_text
    response = (Path(__file__).resolve().parents[1] / "governance/RESPONSE_ENVELOPE_CONTRACT.md").read_text(encoding="utf-8")
    assert "governance/RESPONSE_ENVELOPE_CONTRACT.md" in agents_text
    assert "Failure or an owner decision alone does not force expanded human rendering" in response
    assert (
        "blocker, ability to proceed, risks, non-claims, and\n"
        "required owner decision or authorization"
    ) in response
    assert "canonical record cannot be preserved" in response


def test_response_surface_accepts_v08_but_rejects_v07(tmp_path: Path) -> None:
    for path, prefix in (
        ("AGENTS.md", "<!-- Response envelope contract: "),
        (".github/copilot-instructions.md", "<!-- Response envelope contract: "),
        ("governance/RESPONSE_ENVELOPE_CONTRACT.md", "# Response Envelope Contract "),
    ):
        _write(tmp_path / path, prefix + "v0.8\n")
    assert f7_full_update._response_envelope_surface_conflicts(tmp_path) == []
    for path, prefix in (
        ("AGENTS.md", "<!-- Response envelope contract: "),
        (".github/copilot-instructions.md", "<!-- Response envelope contract: "),
        ("governance/RESPONSE_ENVELOPE_CONTRACT.md", "# Response Envelope Contract "),
    ):
        _write(tmp_path / path, prefix + "v0.7\n")
    assert f7_full_update._response_envelope_surface_conflicts(tmp_path) == [
        "AGENTS.md: v0.7",
        ".github/copilot-instructions.md: v0.7",
        "governance/RESPONSE_ENVELOPE_CONTRACT.md: v0.7",
    ]


def test_external_contract_apply_preserves_repo_specific_f7_json_guidance_outside_boundary(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(
        repo / "AGENTS.md",
        "# Contract Agent Rules\n\n"
        "- Preserve this domain rule.\n\n"
        "## Memory Workflow Router\n"
        "- Validate F-7 state with `python -X utf8 -m governance_tools.f7_full_update --repo . --format json` before reporting update status.\n"
        "- Validate F-7 state with `python -X utf8 -m governance_tools.f7_full_update --repo . --format json` from the framework environment.\n"
        "- Keep memory workflow json checks for `memory/**` with `python -m governance_tools.memory_workflow --check --repo . --format json`.\n"
        "\n"
        "## Repo-Specific Notes\n"
        "- Keep this section.\n",
    )

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert result.ok is True
    assert result.f7_final_status == "completed"
    assert "governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md" in agents_text
    assert "governance/F7_FULL_UPDATE.md" in agents_text
    assert "governance/RESPONSE_ENVELOPE_CONTRACT.md" in agents_text
    assert "Response envelope contract version: v0.8" in agents_text
    assert f7_full_update.F7_UPDATE_BOUNDARY_BLOCK in agents_text
    assert len(f7_full_update.F7_UPDATE_BOUNDARY_BLOCK.splitlines()) == 3
    assert "f7_full_update --repo . --format json` before reporting update status" in agents_text
    assert "--format json` from the framework environment" not in agents_text
    assert "memory_workflow --check --repo . --format json" in agents_text
    assert "## Memory Workflow Router" in agents_text
    assert "## Repo-Specific Notes" in agents_text
    assert "Keep this section." in agents_text


def test_external_contract_linked_worktree_uses_common_hooks_for_memory_workflow_advisory(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    linked = tmp_path / "linked"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    _write(repo / "governance" / "framework.lock.json", (framework / "governance" / "framework.lock.json").read_text(encoding="utf-8"))
    _write(
        repo / "AGENTS.md",
        (repo / "AGENTS.md").read_text(encoding="utf-8")
        + "\n<!-- governance:key=memory_workflow -->\n"
        + "- Before claiming completion for any change touching `memory/**`, run `python -m governance_tools.memory_workflow --check --repo .`.\n",
    )
    _write(
        repo / ".github" / "copilot-instructions.md",
        "# Copilot Workspace Instructions\n<!-- AI Governance Framework: copilot-instructions v1.0 -->\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "seed external contract")
    _git(repo, "worktree", "add", "--detach", str(linked), "HEAD")
    _write(
        repo / ".git" / "hooks" / "pre-commit",
        "#!/usr/bin/env bash\n"
        "# AI Governance Framework\n"
        'MEMORY_WORKFLOW_TOOL="$FRAMEWORK_ROOT/governance_tools/memory_workflow.py"\n'
        '"$MEMORY_WORKFLOW_TOOL" --repo "$TARGET_REPO_ROOT" --check --format json || true\n',
    )
    _write(repo / ".git" / "hooks" / "pre-push", "#!/usr/bin/env bash\n# AI Governance Framework\n")
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", str(framework))

    result = run_f7_full_update(repo_root=linked, framework_root=framework, apply=False)

    assert result.repo_role == "external_contract_repo"
    assert result.stages["memory_workflow_hook_advisory"] == "verified"
    assert result.details["memory_workflow_hook_advisory_present"] is True


def _make_linked_update_fixture(tmp_path: Path, role: str) -> tuple[Path, Path, str]:
    remote = tmp_path / "framework"
    _make_framework(remote)
    _write(remote / "baselines/repo-min/AGENTS.base.md", "# Framework baseline\n")
    _write(
        remote / "baselines/repo-min/AGENTS.md",
        "# Agent rules\n\n## AI Governance Update Intent Rule\n\n"
        "Use F-7.\n\n## Repo-Specific Risk Levels\n\nN/A\n",
    )
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "complete framework fixture")

    primary = tmp_path / "primary"
    linked = tmp_path / "linked"
    _make_external_contract_repo(primary)
    submodule_path = (
        "additional/ai-governance-framework"
        if role == "external_contract_repo"
        else "ai-governance-framework"
    )
    _git(
        primary, "-c", "protocol.file.allow=always", "submodule", "add",
        str(remote), submodule_path,
    )
    _git(primary, "add", ".")
    _git(primary, "commit", "-m", "seed consumer")
    _git(primary, "worktree", "add", "--detach", str(linked), "HEAD")
    _git(
        linked, "-c", "protocol.file.allow=always", "submodule", "update",
        "--init", "--", submodule_path,
    )

    # Faithful managed hooks with the root belonging to the primary checkout.
    hooks = primary / ".git/hooks"
    for name in ("pre-commit", "pre-push"):
        (hooks / name).write_bytes((primary / submodule_path / "scripts/hooks" / name).read_bytes())
    _write(hooks / "ai-governance-framework-root", (primary / submodule_path).as_posix() + "\n")
    _write(hooks / "unrelated-hook", "preserve this shared file\n")
    assert classify_repo(linked) == role
    return primary, linked, submodule_path


def _tree_hashes(root: Path, *, exclude: Path | None = None) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and (exclude is None or exclude not in path.parents)
    }


def _run_linked_update_cli(linked: Path, submodule_path: str, tool: str, apply: bool):
    module = (
        "governance_tools.f7_full_update"
        if tool == "f7"
        else "governance_tools.external_governance_submodule_updater"
    )
    args = [sys.executable, "-X", "utf8", "-m", module, "--repo", str(linked), "--format", "json"]
    if tool == "f7":
        # The nested path intentionally exercises the external-contract backend.
        args.extend(["--framework-root", str(linked / submodule_path)])
    else:
        args.extend(["--submodule-path", submodule_path])
    if apply:
        args.append("--apply")
    completed = subprocess.run(
        args, cwd=Path(__file__).resolve().parents[1], env=updater_module._git_env(),
        text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    return completed, json.loads(completed.stdout)


@pytest.mark.parametrize("role", ["external_contract_repo", "submodule_consumer"])
@pytest.mark.parametrize("tool", ["f7", "updater"])
def test_linked_worktree_apply_refuses_without_any_writes(tmp_path: Path, role: str, tool: str) -> None:
    primary, linked, submodule_path = _make_linked_update_fixture(tmp_path, role)
    common_dir = primary / ".git"
    hooks_before = _tree_hashes(common_dir / "hooks")
    common_before = _tree_hashes(common_dir)
    outside_before = _tree_hashes(tmp_path, exclude=linked)
    linked_before = _tree_hashes(linked)

    completed, payload = _run_linked_update_cli(linked, submodule_path, tool, apply=True)

    assert _tree_hashes(common_dir / "hooks") == hooks_before
    assert _tree_hashes(common_dir) == common_before
    assert _tree_hashes(tmp_path, exclude=linked) == outside_before
    assert _tree_hashes(linked) == linked_before
    assert completed.returncode == 1, (completed.stdout, completed.stderr)
    assert payload["ok"] is False
    assert payload["errors"]
    assert payload["update_receipt"]["status"] == "not_written"
    if tool == "f7":
        assert payload["repo_role"] == role
        assert payload["f7_final_status"] == "blocked"
        assert payload["changed_files"] == []
        diagnostic = " ".join(payload["errors"])
        assert "linked worktree is blocked" in diagnostic
        assert "common Git directory" in diagnostic
        assert "run apply from the primary worktree" in diagnostic
    else:
        assert payload["update_mode"] == "failed"
        assert payload["full_update_stage_report"]["final_status"] == "blocked"


@pytest.mark.parametrize("role", ["external_contract_repo", "submodule_consumer"])
@pytest.mark.parametrize("tool", ["f7", "updater"])
def test_linked_worktree_dry_run_inspects_without_writes_and_warns_apply_blocked(
    tmp_path: Path, role: str, tool: str,
) -> None:
    _primary, linked, submodule_path = _make_linked_update_fixture(tmp_path, role)
    before = _tree_hashes(tmp_path)

    completed, payload = _run_linked_update_cli(linked, submodule_path, tool, apply=False)

    assert _tree_hashes(tmp_path) == before
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    assert payload["ok"] is True
    assert payload["mode"] == "dry_run"
    assert payload["errors"] == []
    assert "run apply from the primary worktree" in completed.stdout
    if tool == "f7":
        assert payload["repo_role"] == role
        human_output = format_human(f7_full_update.F7Result(**payload))
    else:
        human_output = updater_module.format_human(UpdateResult(**payload))
    assert "run apply from the primary worktree" in human_output


def test_f7_partial_hook_install_failure_is_blocked_not_updated(tmp_path: Path) -> None:
    """A partial install must not report `updated` next to an overall blocked status."""
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    # Framework-marked instructions that match no shipped template: the installer
    # cannot prove they are unedited, so it refuses to migrate them.
    edited_legacy = (
        "# Copilot Workspace Instructions\n"
        "<!-- AI Governance Framework: copilot-instructions v1.0 -->\n"
        "old framework rules\n"
        "\n## House rule\n\nNever touch vendor/.\n"
    )
    instructions = repo / ".github" / "copilot-instructions.md"
    _write(instructions, edited_legacy)
    before = instructions.read_bytes()

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    # Git hooks really were written, so this is a partial install, not a no-op.
    assert (repo / ".git" / "hooks" / "pre-commit").is_file()
    assert any("pre-commit" in path for path in result.changed_files)

    assert result.stages["hook_validator_enforcement"] == "blocked"
    assert result.f7_final_status == "blocked"
    assert result.ok is False
    assert any("edited after install" in error for error in result.errors)

    # The consumer's instructions are untouched — their rule is still where Copilot reads it.
    assert instructions.read_bytes() == before
    assert "Never touch vendor/." in instructions.read_text(encoding="utf-8")

    human = format_human(result)
    assert "hook_validator_enforcement" in human
    assert "updated" not in human.split("hook_validator_enforcement")[1].split("\n")[0]


def test_f7_surfaces_backup_inventory_when_install_replaces_content(tmp_path: Path) -> None:
    """Backups are the only record of replaced content, so they must reach the report."""
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    instructions = repo / ".github" / "copilot-instructions.md"
    _write(instructions, "# House rules\n\nNever touch vendor/.\n")

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    backup_warnings = [w for w in result.warnings if "kept a backup at" in w]
    assert backup_warnings, result.warnings
    assert any("copilot-instructions.md.bak." in w for w in backup_warnings)

    human = format_human(result)
    assert "kept a backup at" in human
    payload = json.dumps(asdict(result), ensure_ascii=False)
    assert "copilot-instructions.md.bak." in payload

    # The consumer content survived the install that produced the backup.
    assert "Never touch vendor/." in instructions.read_text(encoding="utf-8")


def test_f7_surfaces_codex_budget_warning_and_partial_status(tmp_path: Path) -> None:
    """An over-budget final instruction set cannot be a complete F-7 update."""
    # The real framework root is needed: the minimal fixture framework has no
    # agent-contract template, so it never installs into AGENTS.md.
    framework = Path(__file__).resolve().parents[1]
    results = {}
    for name, rules in (("small", 1), ("large", 2000)):
        repo = tmp_path / name
        _make_external_contract_repo(repo)
        _write(repo / "AGENTS.md", "# AGENTS\n\n" + ("House rule line.\n" * rules))
        results[name] = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)

    budget_warnings = [w for w in results["large"].warnings
                       if w.startswith("f7-diagnostic: codex-project-doc-budget:")]
    assert budget_warnings, results["large"].warnings
    assert not [w for w in results["small"].warnings if "codex-project-doc-budget" in w]
    assert results["large"].f7_final_status == "partially_updated"
    assert results["large"].stages["instruction_context_budget"]["over_budget"] is True
    assert results["small"].stages["instruction_context_budget"]["over_budget"] is False
    assert results["large"].ok == results["small"].ok
    assert results["large"].stages["hook_validator_enforcement"] == results["small"].stages["hook_validator_enforcement"]


def test_f7_budget_warning_measures_the_final_agents_md(tmp_path: Path) -> None:
    """F-7 appends keyed sections after the installer measured; the report must use the final file."""
    from governance_tools.hook_installer import CODEX_PROJECT_DOC_DEFAULT_MAX_BYTES, install_governance_hooks

    framework = Path(__file__).resolve().parents[1]
    # Long lines keep the CRLF worst case close to the on-disk size, so the
    # installed file is under the budget by both measures.
    line = ("House rule line. " * 16) + "\n"

    def consumer(name: str, lines: int) -> Path:
        repo = tmp_path / name
        _make_external_contract_repo(repo)
        _write(repo / "AGENTS.md", "# AGENTS\n\n" + line * lines)
        return repo

    def crlf_worst_case(path: Path) -> int:
        data = path.read_bytes().replace(b"\r\n", b"\n")
        return len(data) + data.count(b"\n")

    # Calibrate how much the installer itself adds, then size the content so the
    # installed file sits just under the budget.
    probe = consumer("probe", 1)
    install_governance_hooks(probe, framework)
    installed_overhead = crlf_worst_case(probe / "AGENTS.md") - (len("# AGENTS\n\n" + line) + 3)
    lines = (CODEX_PROJECT_DOC_DEFAULT_MAX_BYTES - 100 - installed_overhead) // (len(line) + 1)

    installer_only = consumer("installer-only", lines)
    hook_result = install_governance_hooks(installer_only, framework)
    assert crlf_worst_case(installer_only / "AGENTS.md") < CODEX_PROJECT_DOC_DEFAULT_MAX_BYTES
    assert not [w for w in hook_result.warnings if w.startswith("codex-project-doc-budget:")]

    repo = consumer("f7", lines)
    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)
    final_size = len((repo / "AGENTS.md").read_bytes())
    assert final_size > CODEX_PROJECT_DOC_DEFAULT_MAX_BYTES, final_size
    budget_warnings = [w for w in result.warnings if w.startswith("f7-diagnostic: codex-project-doc-budget:")]
    assert len(budget_warnings) == 1, result.warnings
    assert f"is {final_size} bytes on disk" in budget_warnings[0]


def _update_result(repo: Path, *, ok: bool, errors: list[str] | None = None) -> UpdateResult:
    return UpdateResult(
        ok=ok,
        mode="apply",
        update_mode="already_current" if ok else "blocked",
        fast_forward=None,
        repo=str(repo),
        submodule_path="ai-governance-framework",
        before_head="0" * 40,
        target_head="0" * 40 if ok else "1" * 40,
        after_head="0" * 40,
        staged_files=[],
        committed=False,
        commit_hash=None,
        message="ok" if ok else "pre-existing governance overlap",
        errors=list(errors or []),
        full_update_stage_report={"final_status": "updated" if ok else "blocked"},
    )


@pytest.mark.parametrize("role", ["external_contract_repo", "submodule_consumer"])
@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
@pytest.mark.parametrize(
    "payload,stage_status,final_status",
    [
        (b"x" * 32769, "over_budget", "partially_updated"),
        (b"x" * 32768, "verified", "completed"),
        (b"x\n" * 16000, "warning", "completed"),
        (b"x\r\n" * 11000, "over_budget", "partially_updated"),
    ],
    ids=["overflow", "exact_limit", "crlf_warning_only", "actual_crlf_overflow"],
)
def test_instruction_budget_in_both_backends(
    tmp_path: Path, monkeypatch, role, apply, payload, stage_status, final_status
) -> None:
    """Issue #309 raw-byte contract; unrelated hook/readiness work is isolated.

    The real byte measurement, orchestrator status, human report and persisted
    receipt must agree. Dry-run must measure without changing the input file.
    """
    repo, framework = tmp_path / "repo", tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    agents = repo / "AGENTS.md"
    agents.write_bytes(payload)
    monkeypatch.setattr(f7_full_update, "classify_repo", lambda *_args, **_kwargs: role)
    monkeypatch.setattr(f7_full_update, "_has_staged_changes", lambda *_args: False)
    monkeypatch.setattr(f7_full_update, "_governance_maturity_stage", lambda *_args: {})
    monkeypatch.setattr(f7_full_update, "_status_from_external_readiness", lambda *_args: "completed")
    monkeypatch.setattr(f7_full_update, "_ensure_agents_keyed_sections", lambda *_args: ("verified", [], []))
    monkeypatch.setattr(f7_full_update, "_copilot_hook_post_install_errors", lambda *_args: [])
    monkeypatch.setattr(
        f7_full_update, "install_governance_hooks",
        lambda *_args, **_kwargs: mock.Mock(ok=True, changed_files=[], backups=[], errors=[], warnings=[]),
    )
    backend = _update_result(repo, ok=True)
    backend.mode = "apply" if apply else "dry_run"
    backend.full_update_stage_report["final_status"] = "completed"
    if role == "submodule_consumer" and apply:
        backend.update_receipt = f7_full_update.write_update_receipt(
            tool="external_governance_submodule_updater", repo_root=repo,
            framework_root=framework, framework_before=None, framework_after=None,
            update_status="updated", warnings=[],
        )
    monkeypatch.setattr(f7_full_update, "update_governance_submodule", lambda **_kwargs: backend)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=apply)

    budget = result.stages["instruction_context_budget"]
    assert budget["status"] == stage_status
    assert budget["on_disk_bytes"] == len(payload)
    assert budget["budget_bytes"] == 32768
    assert result.f7_final_status == final_status
    assert agents.read_bytes() == payload
    assert result.ok is True  # A partial update is reported, not a new gate.
    warnings = [w for w in result.warnings if "codex-project-doc-budget:" in w]
    assert len(warnings) == (0 if stage_status == "verified" else 1)
    human = format_human(result)
    if stage_status == "over_budget":
        assert "trailing instructions will be truncated" in human
    elif stage_status == "warning":
        assert "warning only" in human
    if apply:
        receipt = json.loads((repo / RECEIPT_RELATIVE_PATH).read_text(encoding="utf-8"))
        assert receipt["update_status"] == ("partially_updated" if final_status == "partially_updated" else "updated")
        assert result.update_receipt["receipt"]["update_status"] == receipt["update_status"]
    else:
        assert result.update_receipt["status"] == "not_written"
        assert not (repo / RECEIPT_RELATIVE_PATH).exists()


@pytest.mark.parametrize("status", ["completed", "full_update_completed", "updated", "already_current", "blocked", "not_verified"])
def test_budget_downgrades_only_successful_statuses(tmp_path: Path, status) -> None:
    (tmp_path / "AGENTS.md").write_bytes(b"x" * 32769)
    budget, _warnings = f7_full_update._instruction_context_budget(tmp_path, [])
    expected = status if status in {"blocked", "not_verified"} else "partially_updated"
    assert f7_full_update._status_with_instruction_context_budget(
        status, {"instruction_context_budget": budget}
    ) == expected


def test_instruction_budget_missing_file_is_not_verified(tmp_path: Path) -> None:
    budget, warnings = f7_full_update._instruction_context_budget(tmp_path, [])
    assert budget == {"status": "not_verified", "reason": "AGENTS.md missing or unreadable"}
    assert warnings == []


def test_submodule_consumer_receives_instruction_surfaces(tmp_path: Path) -> None:
    """F-7 claims to refresh repo-local governance instructions.

    For a submodule consumer it did not: install_governance_hooks was only
    reachable from the external-contract backend, so the files every agent reads
    at session start were never deployed for this repo role.

    The updater is stubbed to succeed because surface deployment is now gated on
    it. An earlier version of this test used a fixture whose submodule was never
    registered, so the updater failed on every run and the surfaces appeared only
    because the installer ran regardless — it asserted deployment while standing
    on the fail-closed hole that `test_blocked_updater_does_not_write_instruction_surfaces`
    now covers.
    """
    repo = tmp_path / "consumer"
    framework = repo / "ai-governance-framework"
    _init_repo(repo)
    _write(repo / "AGENTS.md", "# AGENTS\n\nHouse rules.\n")
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://example.invalid/ai-governance-framework.git\n",
    )
    _make_framework(framework)
    _write(
        framework / "governance" / "agent-contract-template.md",
        "<!-- AI Governance Framework: agent-contract BEGIN -->\n"
        "contract rules\n"
        "<!-- AI Governance Framework: agent-contract END -->\n",
    )

    with mock.patch.object(
        f7_full_update,
        "update_governance_submodule",
        side_effect=lambda **kwargs: _update_result(repo, ok=True),
    ):
        result = run_f7_full_update(
            repo_root=repo,
            framework_root=framework,
            apply=True,
            submodule_path="ai-governance-framework",
        )

    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        text = (repo / name).read_text(encoding="utf-8")
        assert "agent-contract BEGIN" in text, name
    assert "House rules." in (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert result.stages.get("hook_validator_enforcement") in {"updated", "verified"}


@pytest.mark.parametrize("role", ["external", "submodule"])
def test_f7_retires_legacy_stop_and_keeps_custom_hooks_on_repeated_apply(tmp_path: Path, role: str) -> None:
    """Exercise both actual F-7 installer call sites; only network update is stubbed."""
    import shutil

    repo = tmp_path / "consumer"
    framework = repo / "ai-governance-framework" if role == "submodule" else tmp_path / "framework"
    if role == "external":
        _make_external_contract_repo(repo)
    else:
        _init_repo(repo)
        _write(repo / "AGENTS.md", "# AGENTS\n")
        _write(repo / ".gitmodules", '[submodule "framework"]\n\tpath = ai-governance-framework\n\turl = https://example.invalid/framework.git\n')
    _make_framework(framework)
    root = Path(__file__).resolve().parents[1]
    for rel in ("runtime_hooks/adapters/copilot/lifecycle.py", "governance/copilot-hooks-vscode-template.json",
                "governance/copilot-hooks-session-end-template.json"):
        (framework / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, framework / rel)
    config = repo / ".github/hooks/ai-governance-vscode.json"
    custom = {"type": "command", "command": "echo consumer-stop"}
    _write(config, json.dumps({"version": 1, "hooks": {"Stop": [
        {"type": "command", "command": "python .github/hooks/ai-governance-lifecycle.py --event-type session_end --surface auto"}, custom,
    ]}}))
    with mock.patch.object(f7_full_update, "update_governance_submodule", side_effect=lambda **kwargs: _update_result(repo, ok=True)):
        first = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True,
                                   submodule_path="ai-governance-framework")
        assert first.stages["hook_validator_enforcement"] == "updated", first.errors
        # The legacy Stop -> session_end is retired, the consumer entry stays in place and
        # the managed Stop execution point (agent_stop, ruling 2026-11-11) is added once.
        from governance_tools.hook_install_validator import VSCODE_MANAGED_STOP_ENTRY
        assert json.loads(config.read_text())["hooks"] == {"Stop": [custom, VSCODE_MANAGED_STOP_ENTRY]}
        copilot = repo / ".github/hooks/ai-governance-copilot.json"
        assert set(json.loads(copilot.read_text())["hooks"]) == {"sessionStart", "sessionEnd"}
        paths = [config, copilot, repo / ".github/hooks/ai-governance-lifecycle.py", repo / ".github/hooks/.ai-governance-managed.json"]
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
        second = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True,
                                    submodule_path="ai-governance-framework")
        assert second.stages["hook_validator_enforcement"] == "verified", second.errors
        assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths} == before


LEGACY_STOP_BRIDGE_COMMAND = (
    "python .github/hooks/ai-governance-lifecycle.py --event-type session_end --surface auto"
)


def _submodule_consumer_with_legacy_stop(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "consumer"
    framework = repo / "ai-governance-framework"
    _init_repo(repo)
    _write(repo / "AGENTS.md", "# AGENTS\n")
    _write(repo / ".gitmodules", '[submodule "framework"]\n\tpath = ai-governance-framework\n\turl = https://example.invalid/framework.git\n')
    _make_framework(framework)
    config = repo / ".github/hooks/ai-governance-vscode.json"
    _write(config, json.dumps({"version": 1, "hooks": {"Stop": [{"type": "command", "command": LEGACY_STOP_BRIDGE_COMMAND}]}}))
    return repo, framework, config


def test_f7_blocks_when_install_leaves_the_legacy_stop_bridge(tmp_path: Path) -> None:
    """An installer older than the target reports success without retiring the
    legacy Stop wiring; install success must not stand in for hook safety."""
    from governance_tools.hook_installer import HookInstallApplyResult

    repo, framework, config = _submodule_consumer_with_legacy_stop(tmp_path)
    old_installer = HookInstallApplyResult(ok=True, repo_root=str(repo), framework_root=str(framework))
    with mock.patch.object(
        f7_full_update, "update_governance_submodule", side_effect=lambda **kwargs: _update_result(repo, ok=True)
    ), mock.patch.object(f7_full_update, "install_governance_hooks", return_value=old_installer):
        result = run_f7_full_update(
            repo_root=repo, framework_root=framework, apply=True, submodule_path="ai-governance-framework"
        )

    assert LEGACY_STOP_BRIDGE_COMMAND in config.read_text(encoding="utf-8")
    assert result.stages["hook_validator_enforcement"] == "blocked"
    assert result.f7_final_status == "blocked"
    assert any(item.startswith("migration_required:") for item in result.errors), result.errors


def test_post_install_check_uses_the_target_framework_validator(tmp_path: Path) -> None:
    """The target checkout's validator decides, even when this process's own
    validator would pass the installed hooks."""
    repo = tmp_path / "consumer"
    _write(repo / ".github/hooks/ai-governance-vscode.json", json.dumps({"version": 1, "hooks": {}}))
    target = tmp_path / "target-framework"
    _write(target / "governance_tools" / "__init__.py", "")
    _write(
        target / "governance_tools" / "hook_install_validator.py",
        "import json\nprint(json.dumps({'checks': {'copilot_vscode_hooks_governed': False}}))\n",
    )

    errors = f7_full_update._copilot_hook_post_install_errors(repo, target)

    assert errors and errors[0].startswith("migration_required:")


def test_post_install_check_falls_back_when_the_target_cannot_report(tmp_path: Path) -> None:
    """A target validator that predates the Copilot checks still reports JSON."""
    repo, framework, _config = _submodule_consumer_with_legacy_stop(tmp_path)
    _write(framework / "governance_tools" / "__init__.py", "")
    _write(
        framework / "governance_tools" / "hook_install_validator.py",
        "import json\nprint(json.dumps({'checks': {'git_hooks_dir_present': True}}))\n",
    )

    errors = f7_full_update._copilot_hook_post_install_errors(repo, framework)

    assert errors and errors[0].startswith("migration_required:")
    (repo / ".github/hooks/ai-governance-vscode.json").write_text(
        json.dumps({"version": 1, "hooks": {}}), encoding="utf-8"
    )
    assert f7_full_update._copilot_hook_post_install_errors(repo, framework) == []


def test_post_install_check_blocks_when_the_target_validator_crashes(tmp_path: Path) -> None:
    """No JSON from the target is unverified, even with a clean VS Code config."""
    repo = tmp_path / "consumer"
    _init_repo(repo)
    _write(repo / ".github/hooks/ai-governance-vscode.json", json.dumps({"version": 1, "hooks": {}}))
    target = tmp_path / "target-framework"
    _write(target / "governance_tools" / "__init__.py", "")
    _write(target / "governance_tools" / "hook_install_validator.py", "raise RuntimeError('broken target')\n")

    errors = f7_full_update._copilot_hook_post_install_errors(repo, target)

    assert len(errors) == 1
    assert errors[0].startswith("copilot hooks could not be verified after install")
    assert "broken target" in errors[0]


def test_post_install_check_reads_the_config_when_the_validator_stops_early(tmp_path: Path) -> None:
    """Without a Git hooks directory the validator returns before reading the
    Copilot config; the check must then follow the config itself."""
    repo = tmp_path / "consumer"
    config = repo / ".github/hooks/ai-governance-vscode.json"
    _write(config, json.dumps({"version": 1, "hooks": {"Stop": [{"type": "command", "command": LEGACY_STOP_BRIDGE_COMMAND}]}}))
    target = tmp_path / "target-framework"
    _write(target / "governance_tools" / "__init__.py", "")
    _write(
        target / "governance_tools" / "hook_install_validator.py",
        "import json\nprint(json.dumps({'checks': {'git_hooks_dir_present': False}}))\n",
    )

    errors = f7_full_update._copilot_hook_post_install_errors(repo, target)

    assert errors and errors[0].startswith("migration_required:")
    config.write_text(json.dumps({"version": 1, "hooks": {}}), encoding="utf-8")
    assert f7_full_update._copilot_hook_post_install_errors(repo, target) == []


def test_dry_run_hook_stage_is_not_verified_while_legacy_stop_remains(tmp_path: Path) -> None:
    repo, _framework, config = _submodule_consumer_with_legacy_stop(tmp_path)
    with mock.patch.object(updater_module, "_check_hook_validator_enforcement", return_value="verified"):
        assert updater_module._report_hook_validator_enforcement(repo) == "missing"
        config.write_text(json.dumps({"version": 1, "hooks": {}}), encoding="utf-8")
        assert updater_module._report_hook_validator_enforcement(repo) == "verified"


def test_memory_workflow_block_installs_even_when_the_word_appears(tmp_path: Path) -> None:
    """The guard also required the bare word to be absent.

    Any repo that merely mentioned `memory_workflow` — in a router, a command
    example, a note — never received the block at all, permanently.
    """
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _write(repo / "AGENTS.md", "# AGENTS\n\nSee memory_workflow docs.\n")

    first, _, _ = _ensure_agents_keyed_sections(repo)
    text = (repo / "AGENTS.md").read_text(encoding="utf-8")

    assert text.count("governance:key=memory_workflow") == 1
    assert first != "verified"


def test_agents_refresh_stays_idempotent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _write(repo / "AGENTS.md", "# AGENTS\n\nHouse rules.\n")

    for _ in range(3):
        _ensure_agents_keyed_sections(repo)

    text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count("governance:key=memory_workflow") == 1
    assert text.count("governance:key=f7_update_boundary") == 1


def test_existing_router_without_the_marker_is_not_duplicated(tmp_path: Path) -> None:
    """Writer and report had drifted apart on what "present" means.

    The report called the router present on content; the writer keyed only on the
    managed marker. A router installed by hand, or by a version predating the
    marker, satisfies one and not the other — so every apply appended a second
    copy while reporting the stage `verified`.
    """
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _write(
        repo / "AGENTS.md",
        "# AGENTS\n\n"
        "## AI Governance Memory Workflow Router\n\n"
        "- Before claiming completion for any change touching `memory/**`, run "
        "`python -m governance_tools.memory_workflow --check --repo .`.\n",
    )

    for _ in range(3):
        _ensure_agents_keyed_sections(repo)

    text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count("AI Governance Memory Workflow Router") == 1
    assert text.count("governance:key=memory_workflow") == 0
    # The report must not claim more than the writer did.
    assert _agents_memory_workflow_router_present(repo) is True


def test_blocked_updater_does_not_write_instruction_surfaces(tmp_path: Path) -> None:
    """Fail-closed has to mean closed.

    The updater refuses to touch a repo whose governance surfaces carry
    uncommitted changes it did not make. Installing anyway writes precisely those
    surfaces, so the run reported `blocked` after changing files on disk.
    """
    repo = tmp_path / "consumer"
    framework = repo / "ai-governance-framework"
    _init_repo(repo)
    _write(repo / "AGENTS.md", "# AGENTS\n\nHouse rules.\n")
    _write(
        repo / ".gitmodules",
        '[submodule "ai-governance-framework"]\n'
        "\tpath = ai-governance-framework\n"
        "\turl = https://example.invalid/ai-governance-framework.git\n",
    )
    _make_framework(framework)

    before = {
        name: (repo / name).read_text(encoding="utf-8") if (repo / name).is_file() else None
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".github/copilot-instructions.md")
    }

    def _blocked_updater(**kwargs) -> UpdateResult:
        return _update_result(
            repo,
            ok=False,
            errors=["pre-existing uncommitted governance changes: AGENTS.md"],
        )

    def _must_not_run(*args, **kwargs):
        raise AssertionError("install_governance_hooks ran after the updater was blocked")

    with mock.patch.object(
        f7_full_update, "update_governance_submodule", side_effect=_blocked_updater
    ), mock.patch.object(f7_full_update, "install_governance_hooks", side_effect=_must_not_run):
        result = run_f7_full_update(
            repo_root=repo,
            framework_root=framework,
            apply=True,
            submodule_path="ai-governance-framework",
        )

    assert result.ok is False
    assert result.stages.get("hook_validator_enforcement") == "blocked"
    for name, original in before.items():
        current = (repo / name).read_text(encoding="utf-8") if (repo / name).is_file() else None
        assert current == original, name


def test_framework_root_config_guard_accepts_either_separator(tmp_path: Path) -> None:
    """Two writers, two formats, and a guard that compared them as strings.

    The hook installer writes `as_posix()` on Windows; the updater wrote
    `str(Path)`. On Windows those never compare equal, so once the installer had
    touched the file the overlap guard read it as consumer-edited and refused to
    proceed — permanently, since the next run wrote the other form back.
    """
    from governance_tools.external_governance_submodule_updater import (
        _framework_root_config_matches,
    )

    submodule_repo = tmp_path / "consumer" / "ai-governance-framework"
    submodule_repo.mkdir(parents=True)

    assert _framework_root_config_matches(f"{submodule_repo}\n", submodule_repo)
    assert _framework_root_config_matches(f"{submodule_repo.as_posix()}\n", submodule_repo)
    assert not _framework_root_config_matches("", submodule_repo)
    assert not _framework_root_config_matches(f"{tmp_path / 'elsewhere'}\n", submodule_repo)


def test_f7_accepts_a_non_origin_framework_remote() -> None:
    """A consumer whose authoritative remote is not `origin` had no way to say so.

    The target always resolved to origin/main, so a repo with a stale mirror on
    origin failed ff-only against a months-old commit with no flag to correct it.
    """
    import inspect
    from governance_tools.f7_full_update import run_f7_full_update as run

    params = inspect.signature(run).parameters
    assert {"target_ref", "fetch_remote", "fetch_ref"} <= set(params)
    assert params["fetch_remote"].default == "origin"
    assert params["fetch_ref"].default == "main"


def test_every_result_discloses_the_revision_that_produced_it(tmp_path: Path) -> None:
    """Every head in this report describes the repo being updated, not the updater.

    On 2026-08-13 a run from a checkout four commits behind reported a target of
    `20c97b94` throughout, and nothing in the output revealed that the code
    producing the report predated the fix under test. The conclusion drawn from
    that run was wrong.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    result = run_f7_full_update(repo_root=repo, framework_root=repo, apply=False)

    provenance = result.tool_provenance
    assert provenance["executing_root"] == str(Path(f7_full_update.__file__).resolve().parent.parent)
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", provenance["executing_revision"])
    assert "not compared against any required revision" in provenance["claim_boundary"]
    # The human report carries it too — a JSON-only field would not have been
    # read in the situation this exists for.
    assert "produced_by_revision=" in format_human(result)


def test_provenance_is_set_on_every_result_path() -> None:
    """Set in __post_init__, so a future result path cannot omit it."""
    f7_full_update._TOOL_PROVENANCE = None
    try:
        result = f7_full_update.F7Result(
            ok=False, mode="dry_run", repo_root="x", repo_role="not_governed", f7_final_status="x"
        )
        assert result.tool_provenance["executing_revision"]
    finally:
        f7_full_update._TOOL_PROVENANCE = None


def test_provenance_survives_the_tool_updating_its_own_checkout(tmp_path: Path, monkeypatch) -> None:
    """The documented invocation runs the tool from the checkout it updates.

    `cd <consumer>/ai-governance-framework && python -m governance_tools.f7_full_update
    --repo ../` makes the tool root and the fast-forwarded framework root the same
    directory. Sampling after the merge reads the new HEAD while the code that
    actually ran came from the old one — the field would then name a revision that
    did not produce the report, which is the exact misstatement it exists to prevent.
    """
    before_sha = "a" * 40
    after_sha = "b" * 40
    head = {"sha": before_sha}
    real_git = f7_full_update._git

    # `_git` reports whatever HEAD currently is, with no side effect of its own.
    # An earlier version advanced HEAD on the first read instead, which made the
    # test insensitive to the thing it is for: with only the entry-point sampling
    # call removed, `__post_init__` became the *first* read and still saw the old
    # sha, so the test passed against the defect.
    def reading_git(root: Path, args):
        if list(args) == ["rev-parse", "HEAD"] and Path(root) == Path(
            f7_full_update.__file__
        ).resolve().parent.parent:
            return 0, f"{head['sha']}\n", ""
        return real_git(root, args)

    real_classify = f7_full_update.classify_repo

    def classify_and_move_head(*args, **kwargs):
        # Stands in for the updater's `merge --ff-only`: it runs after the entry
        # point samples and before the result is constructed, which is exactly
        # the window the cached value has to survive.
        head["sha"] = after_sha
        return real_classify(*args, **kwargs)

    monkeypatch.setattr(f7_full_update, "_git", reading_git)
    monkeypatch.setattr(f7_full_update, "classify_repo", classify_and_move_head)
    f7_full_update._TOOL_PROVENANCE = None
    try:
        repo = tmp_path / "repo"
        repo.mkdir()
        result = run_f7_full_update(repo_root=repo, framework_root=repo, apply=False)

        assert result.tool_provenance["executing_revision"] == before_sha
        assert result.tool_provenance["sampled"] == "before_any_mutation"
        # A result built later in the same process reports the same thing.
        later = f7_full_update.F7Result(
            ok=True, mode="apply", repo_root="x", repo_role="submodule_consumer", f7_final_status="x"
        )
        assert later.tool_provenance["executing_revision"] == before_sha
    finally:
        f7_full_update._TOOL_PROVENANCE = None


def test_human_report_carries_the_provenance_claim_boundary(tmp_path: Path) -> None:
    """The field is printed because a human will not open the JSON.

    That reasoning applies to the limit on what it means as much as to the value.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    text = format_human(run_f7_full_update(repo_root=repo, framework_root=repo, apply=False))

    assert "produced_by_claim_boundary=" in text
    assert "not compared against any required revision" in text
    assert "produced_by_sampled=before_any_mutation" in text


# ── F1: legacy memory-writer router line in installed consumers ────────────────

_LEGACY_WRITER = updater_module.LEGACY_MEMORY_WRITER_ROUTER_LINE
_CURRENT_WRITER = updater_module.MEMORY_WRITER_ROUTER_LINE
_CONSUMER_TAIL = "\n## Consumer Notes\n\n- 消費端自有：保留這一行。\n"


def _consumer_with_router(tmp_path: Path, writer_line: str) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    _make_framework(framework)
    _make_external_contract_repo(repo)
    agents = repo / "AGENTS.md"
    _write(
        agents,
        agents.read_text(encoding="utf-8")
        + "\n<!-- governance:key=memory_workflow -->\n"
        "- Before claiming completion for any change touching `memory/**`, run "
        "`python -m governance_tools.memory_workflow --check --repo .`.\n"
        + writer_line
        + "\n"
        + _CONSUMER_TAIL,
    )
    return repo, framework


def test_f7_replaces_exact_legacy_writer_line_once_and_keeps_consumer_text(tmp_path: Path) -> None:
    repo, framework = _consumer_with_router(tmp_path, _LEGACY_WRITER)
    agents = repo / "AGENTS.md"

    run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)
    after = agents.read_text(encoding="utf-8")
    assert after.count(_CURRENT_WRITER) == 1 and _LEGACY_WRITER not in after

    # Every other byte equals a run on the same consumer already carrying the new line.
    control, control_framework = _consumer_with_router(tmp_path / "control", _CURRENT_WRITER)
    run_f7_full_update(repo_root=control, framework_root=control_framework, apply=True)
    assert after == (control / "AGENTS.md").read_text(encoding="utf-8")
    assert "- Preserve this domain rule.\n" in after and _CONSUMER_TAIL in after

    run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)
    assert agents.read_text(encoding="utf-8") == after


def test_f7_leaves_an_edited_writer_line_and_reports_it(tmp_path: Path) -> None:
    edited = _LEGACY_WRITER.replace("as ordinary markdown", "by hand (team rule)")
    repo, framework = _consumer_with_router(tmp_path, edited)

    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=True)
    after = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert after.count(edited) == 1 and _CURRENT_WRITER not in after
    diagnostics = [w for w in result.warnings if w.startswith("f7-diagnostic: memory-workflow-router:")]
    assert len(diagnostics) == 1, result.warnings
    assert "left untouched" in diagnostics[0]


_LOCK_REPAIR_SECTION = "docs/ai-governance-first-import-sop.md#submodule-framework-lock"
_LOCK_HINT_PREFIX = "f7-diagnostic: formal-closeout prerequisite missing: "


def test_f7_lock_hint_target_section_exists() -> None:
    """The hint's repair link must resolve to the SOP section it names."""
    doc, anchor = _LOCK_REPAIR_SECTION.split("#")
    text = (Path(__file__).resolve().parents[1] / doc).read_text(encoding="utf-8")
    assert text.count(f'<a id="{anchor}"></a>') == 1
    assert "### 4.1 Repair the submodule consumer framework lock" in text


def _make_lock_hint_consumer(tmp_path: Path, submodule_path: str) -> tuple[Path, Path, str]:
    """All transport and writes stay in disposable, synthetic repositories."""
    remote = tmp_path / "source"
    _make_framework(remote)
    _write(remote / "baselines/repo-min/AGENTS.base.md", "# Framework baseline\n")
    _write(remote / "baselines/repo-min/AGENTS.md",
           "# Agents\n\n## AI Governance Update Intent Rule\n\nUse F-7.\n\n"
           "## Repo-Specific Risk Levels\n\nN/A\n")
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "synthetic framework baseline")
    before = _git(remote, "rev-parse", "HEAD")
    _write(remote / "CHANGELOG.md", "## 1.3.0\n\nSynthetic update.\n")
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "synthetic framework target")

    repo = tmp_path / "consumer"
    _init_repo(repo)
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(remote), submodule_path)
    checkout = repo / submodule_path
    _git(checkout, "checkout", before)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pin synthetic framework without a consumer lock")
    return repo, checkout, before


def _capture_before_lock_hint(monkeypatch):
    """Freeze the existing backend result before report-only additions."""
    original = f7_full_update._run_f7_full_update
    baseline = []

    def capture(**kwargs):
        result = original(**kwargs)
        baseline.append(copy.deepcopy(result))
        return result

    monkeypatch.setattr(f7_full_update, "_run_f7_full_update", capture)
    return baseline


@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
@pytest.mark.parametrize("submodule_path", ["ai-governance-framework", "vendor/framework with spaces"])
@pytest.mark.parametrize("output_format", ["json", "human"])
def test_f7_missing_lock_hint_is_report_only(
    tmp_path: Path, monkeypatch, capsys, apply, submodule_path, output_format,
) -> None:
    repo, checkout, _before = _make_lock_hint_consumer(tmp_path, submodule_path)
    baseline = _capture_before_lock_hint(monkeypatch)
    results = []
    original = f7_full_update.run_f7_full_update

    def capture_report(**kwargs):
        result = original(**kwargs)
        results.append(result)
        return result

    monkeypatch.setattr(f7_full_update, "run_f7_full_update", capture_report)
    args = ["--repo", str(repo), "--framework-root", str(checkout), "--format", output_format]
    if submodule_path != "ai-governance-framework":
        args.extend(["--submodule-path", submodule_path])
    if apply:
        args.append("--apply")
    exit_code = f7_full_update.main(args)
    stdout = capsys.readouterr().out
    result, plain = results[0], baseline[0]
    hints = [w for w in result.warnings if w.startswith(_LOCK_HINT_PREFIX)]
    assert len(hints) == 1, result.warnings
    hint = hints[0]
    assert (repo / "governance/framework.lock.json").as_posix() in hint
    assert "tracked, clean regular file" in hint
    assert "adopted_commit matching the consumer index gitlink" in hint
    assert f"{submodule_path}/{_LOCK_REPAIR_SECTION}" in hint
    assert "update-stage completion does not establish formal-closeout eligibility" in hint
    if output_format == "json":
        assert hint in json.loads(stdout)["warnings"]
    else:
        assert "[warnings]\n" in stdout and hint in stdout

    assert result.repo_role == "submodule_consumer"
    assert result.ok is plain.ok is True
    assert result.errors == plain.errors == []
    assert exit_code == (0 if plain.ok else 1) == 0
    assert result.f7_final_status == plain.f7_final_status
    if apply:
        assert result.f7_final_status == "full_update_completed"
        assert result.update_receipt["receipt"]["update_status"] == "updated"
    else:
        assert result.update_receipt["status"] == "not_written"
    assert result.update_receipt == plain.update_receipt
    assert result.stages["governance_maturity_summary"]["lock_consistency"]["value"] == "not_applicable"
    assert not (repo / "governance/framework.lock.json").exists()
    assert not any("framework.lock.json" in p for p in result.changed_files)
    # Only the new warning and the pre-existing wrapper's prediction may differ.
    expected = asdict(plain)
    expected["warnings"].append(hint)
    expected["stages"]["instruction_budget_precheck"] = result.stages["instruction_budget_precheck"]
    assert asdict(result) == expected
    if not apply:
        assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("role", ["copy_based_consumer", "external_contract_repo", "not_governed", "framework"])
@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
def test_f7_lock_hint_excludes_other_adoption_modes(tmp_path: Path, role, apply) -> None:
    framework, repo = tmp_path / "framework", tmp_path / "repo"
    _make_framework(framework)
    if role == "framework":
        repo = framework
        (repo / "governance/framework.lock.json").unlink()
        _write(repo / "AGENTS.base.md", "# Framework baseline\n")
    elif role == "external_contract_repo":
        _make_external_contract_repo(repo)
    else:
        _init_repo(repo)
        if role == "copy_based_consumer":
            _write(repo / "AGENTS.base.md", "# Copied baseline\n")
    assert classify_repo(repo) == ("copy_based_consumer" if role == "framework" else role)
    result = run_f7_full_update(repo_root=repo, framework_root=framework, apply=apply)
    assert not any(w.startswith(_LOCK_HINT_PREFIX) for w in result.warnings)
    assert _LOCK_HINT_PREFIX not in format_human(result)


@pytest.mark.parametrize("wrong_lock", [False, True], ids=["valid_lock", "wrong_lock"])
@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
def test_f7_existing_lock_reporting_is_unchanged(tmp_path: Path, monkeypatch, wrong_lock, apply) -> None:
    repo, checkout, before = _make_lock_hint_consumer(tmp_path, "ai-governance-framework")
    lock = repo / "governance/framework.lock.json"
    _write(lock, json.dumps({"adopted_commit": "0" * 40 if wrong_lock else before,
                             "adopted_release": "1.3.0"}) + "\n")
    _git(repo, "add", "governance/framework.lock.json")
    _git(repo, "commit", "-m", "record synthetic consumer lock")
    before_bytes = lock.read_bytes()
    baseline = _capture_before_lock_hint(monkeypatch)
    result = run_f7_full_update(repo_root=repo, framework_root=checkout, apply=apply, target_ref=before)
    expected = asdict(baseline[0])
    expected["stages"]["instruction_budget_precheck"] = result.stages["instruction_budget_precheck"]
    assert asdict(result) == expected
    assert not any(w.startswith(_LOCK_HINT_PREFIX) for w in result.warnings)
    assert "closeout ready" not in json.dumps(asdict(result)).lower()
    assert "closeout ready" not in format_human(result).lower()
    consistency = result.stages["governance_maturity_summary"]["lock_consistency"]["value"]
    expected_consistency = "consistent"
    if wrong_lock:
        expected_consistency = "inconsistent" if apply else "lock_commit_not_found_locally"
    assert consistency == expected_consistency
    if wrong_lock:
        # Explicit local targets retain the existing freshness non-claim.
        assert result.f7_final_status == "not_verified"
    if not apply or not wrong_lock:
        assert lock.read_bytes() == before_bytes


@pytest.mark.parametrize("apply", [False, True], ids=["dry_run", "apply"])
def test_f7_missing_lock_hint_preserves_a_blocked_exit(tmp_path: Path, monkeypatch, capsys, apply) -> None:
    repo, checkout, _before = _make_lock_hint_consumer(tmp_path, "ai-governance-framework")
    _write(repo / "staged.txt", "pre-existing staged work\n")
    _git(repo, "add", "staged.txt")
    baseline = _capture_before_lock_hint(monkeypatch)
    args = ["--repo", str(repo), "--framework-root", str(checkout), "--format", "json"]
    if apply:
        args.append("--apply")
    exit_code = f7_full_update.main(args)
    payload = json.loads(capsys.readouterr().out)
    plain = baseline[0]
    assert plain.ok is False
    assert exit_code == 1
    assert payload["f7_final_status"] == plain.f7_final_status == "blocked"
    assert payload["errors"] == plain.errors and plain.errors
    assert payload["update_receipt"] == plain.update_receipt
    assert len([w for w in payload["warnings"] if w.startswith(_LOCK_HINT_PREFIX)]) == 1
    assert not (repo / "governance/framework.lock.json").exists()
    assert _git(repo, "diff", "--cached", "--name-only") == "staged.txt"
