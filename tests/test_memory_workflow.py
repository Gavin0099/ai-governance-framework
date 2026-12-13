from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from governance_tools.memory_policy_attestation import (
    DISABLE_RECEIPT_INVALID,
    DISABLE_RECEIPT_STALE,
    POLICY_DELETED_WITHOUT_ATTESTATION,
    POLICY_DISABLED_WITHOUT_ATTESTATION,
)
from governance_tools.memory_workflow import (
    MemoryWorkflowDispatchResult,
    assess_memory_workflow,
    format_human,
)


@pytest.mark.parametrize(
    ("guard_ran", "blockers", "allowed", "explanation"),
    [
        (False, [], True, "Memory authority has not been checked."),
        (True, [], True, "Memory authority check ran and found no blocking item."),
        (True, ["first_blocker", "second_blocker"], False,
         "Memory authority check ran; blocking items are listed under [blockers]."),
        (False, ["authority_guard_not_run"], False,
         "Memory authority has not been checked."),
    ],
)
def test_human_completion_explanation_preserves_authority_boundary(
    guard_ran: bool, blockers: list[str], allowed: bool, explanation: str,
) -> None:
    result = MemoryWorkflowDispatchResult(
        status="test", repo_root="test-repo", repo_root_resolved=True,
        guard_ran=guard_ran, blockers=blockers, completion_claim_allowed=allowed,
    )
    before = asdict(result)

    human = format_human(result)

    assert explanation in human
    assert "This does not prove that all completed work has canonical memory." in human
    assert f"completion_claim_allowed={allowed}" in human
    if allowed:
        assert "currently does not block a completion claim" in human
    else:
        assert "does not allow a completion claim." in human
    if blockers:
        assert human.split("[blockers]\n", 1)[1].splitlines() == blockers
        assert "found no blocking item" not in human
    if not guard_ran:
        assert "Memory authority check ran" not in human
    assert asdict(result) == before


def test_unchecked_memory_diff_does_not_point_to_absent_blockers(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    result = assess_memory_workflow(tmp_path, changed_files=["memory/2026-09-14.md"])

    assert result.guard_ran is False
    assert result.completion_claim_allowed is False
    assert result.blockers == []
    human = format_human(result)
    assert "Memory authority has not been checked." in human
    assert "does not allow a completion claim." in human
    assert "[blockers]" not in human
    assert "This does not prove that all completed work has canonical memory." in human


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_framework_surface(repo: Path, prefix: str = "") -> None:
    root = repo / prefix if prefix else repo
    _write(root / "governance" / "MEMORY_PROTOCOL.md", "# Memory Protocol\n")
    _write(root / "governance_tools" / "memory_record.py", "# writer\n")
    _write(root / "governance_tools" / "memory_authority_guard.py", "# guard\n")


def _write_canonical_memory(repo: Path) -> None:
    session_id = "test-session"
    _write(
        repo / "artifacts" / "runtime" / "closeouts" / f"{session_id}.json",
        f'{{"session_id": "{session_id}"}}\n',
    )
    _write(
        repo / "memory" / "2026-06-09.md",
        "- memory_type: session-derived\n"
        "  record_format_version: 1.0\n"
        "  writer: governance_tools.memory_record\n"
        "  what_changed: test\n"
        f"  session_id: {session_id}\n"
        "  memory_binding: bound\n"
        "  test_evidence: test\n"
        "  next_step: none\n",
    )


def _write_policy(repo: Path, enabled: bool = True) -> None:
    _write(
        repo / "governance" / "memory_blocking_policy.json",
        json.dumps(
            {
                "policy_schema": "memory_blocking_policy.v0.1",
                "enabled": enabled,
                "blocking_codes": ["session_like_non_session_memory_type"],
            },
            indent=2,
        )
        + "\n",
    )


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "--allow-empty", "-m", "seed"],
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_memory_workflow_guard_accepts_git_hook_index(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _make_framework_surface(tmp_path)
    _write_canonical_memory(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "add", "memory/2026-06-09.md"], check=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_INDEX_FILE"] = str(tmp_path / ".git" / "index")
    result = subprocess.run(
        [sys.executable, "-m", "governance_tools.memory_workflow", "--check",
         "--repo", str(tmp_path), "--run-guard", "--format", "json"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["guard_ran"] is True
    assert "memory/2026-06-09.md" in payload["memory_files_in_diff"]


def _canonical_bound_entry(commit: str, *, plan_reconciliation: str = "not_applicable") -> str:
    return (
        "- memory_type: session-derived\n"
        "  record_format_version: 1.0\n"
        "  writer: governance_tools.memory_record\n"
        "  what_changed: closeout companion\n"
        f"  commit: {commit}\n"
        f"  commit_hash: {commit}\n"
        "  session_id: test-session\n"
        "  memory_binding: bound\n"
        "  test_evidence: NOT RUN: scope classification fixture\n"
        "  next_step: review\n"
        f"  plan_reconciliation: {plan_reconciliation}\n"
    )


def test_memory_diff_requires_workflow(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["memory/2026-06-09.md"],
    )

    assert result.status == "memory_workflow_required"
    assert result.task_classification == "governed_memory_task"
    assert result.memory_files_in_diff == ["memory/2026-06-09.md"]
    assert result.canonical_writer_required is True
    assert result.completion_claim_allowed is False


def test_non_memory_diff_does_not_require_workflow(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(tmp_path, changed_files=["README.md"])

    assert result.status == "no_memory_workflow_required"
    assert result.task_classification == "not_memory_task"
    assert result.memory_files_in_diff == []
    assert result.canonical_writer_required is False
    assert result.completion_claim_allowed is True


def test_policy_only_blocker_disallows_completion_claim(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    (tmp_path / "memory").mkdir()
    _write(tmp_path / "governance" / "memory_blocking_policy.json", "{not json")

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["governance/memory_blocking_policy.json"],
        run_guard_check=True,
    )

    assert result.status == "no_memory_workflow_required"
    assert "blocking_policy_error" in result.blockers
    assert result.completion_claim_allowed is False


def test_policy_disable_without_attestation_surfaces_without_guard(
    tmp_path: Path,
) -> None:
    _make_framework_surface(tmp_path)
    _write_policy(tmp_path, enabled=False)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["governance/memory_blocking_policy.json"],
    )

    assert result.status == "no_memory_workflow_required"
    assert POLICY_DISABLED_WITHOUT_ATTESTATION in result.warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_policy_deletion_warning_surfaces_without_guard(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["governance/memory_blocking_policy.json"],
    )

    assert result.status == "no_memory_workflow_required"
    assert POLICY_DELETED_WITHOUT_ATTESTATION in result.warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_invalid_disable_receipt_surfaces_without_blocking(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write_policy(tmp_path, enabled=False)
    _write(
        tmp_path / "governance" / "memory_blocking_policy_disable_receipt.json",
        "{not json",
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=[
            "governance/memory_blocking_policy.json",
            "governance/memory_blocking_policy_disable_receipt.json",
        ],
    )

    assert DISABLE_RECEIPT_INVALID in result.warnings
    assert POLICY_DISABLED_WITHOUT_ATTESTATION in result.warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_stale_disable_receipt_surfaces_without_blocking(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write_policy(tmp_path, enabled=True)
    _write(
        tmp_path / "governance" / "memory_blocking_policy_disable_receipt.json",
        json.dumps(
            {
                "receipt_schema": "memory_blocking_policy_disable_receipt.v1",
                "reason": "temporary recovery from a broken gate",
                "attested_by": "reviewer@example",
                "linked_commit": "abc123",
                "cannot_claim": [
                    "receipt does not prove approval authority",
                    "receipt does not prove the reason is true",
                ],
            },
            indent=2,
        )
        + "\n",
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["README.md"],
    )

    assert result.status == "no_memory_workflow_required"
    assert DISABLE_RECEIPT_STALE in result.warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_writer_and_guard_paths_reported(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(tmp_path, changed_files=["memory/2026-06-09.md"])

    assert result.memory_protocol_path == "governance/MEMORY_PROTOCOL.md"
    assert result.canonical_writer_path == "governance_tools/memory_record.py"
    assert result.authority_guard_path == "governance_tools/memory_authority_guard.py"


def test_submodule_consumer_path_supported(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path, "ai-governance-framework")

    result = assess_memory_workflow(tmp_path, changed_files=["memory/2026-06-09.md"])

    assert result.memory_protocol_path == "ai-governance-framework/governance/MEMORY_PROTOCOL.md"
    assert result.canonical_writer_path == "ai-governance-framework/governance_tools/memory_record.py"
    assert result.authority_guard_path == "ai-governance-framework/governance_tools/memory_authority_guard.py"


def test_external_hook_framework_root_path_supported(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, stdout=subprocess.PIPE)
    _make_framework_surface(framework)
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", str(framework))

    result = assess_memory_workflow(repo, changed_files=["memory/2026-06-09.md"])

    assert result.memory_protocol_path is not None
    assert result.memory_protocol_path.endswith("framework/governance/MEMORY_PROTOCOL.md")
    assert result.canonical_writer_path is not None
    assert result.canonical_writer_path.endswith("framework/governance_tools/memory_record.py")
    assert result.authority_guard_path is not None
    assert result.authority_guard_path.endswith("framework/governance_tools/memory_authority_guard.py")
    assert "canonical writer not found" not in result.warnings


def test_windows_style_hook_framework_root_path_supported(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    framework = tmp_path / "framework"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, stdout=subprocess.PIPE)
    _make_framework_surface(framework)
    windows_style = str(framework).replace("\\", "/")
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", windows_style)

    result = assess_memory_workflow(repo, changed_files=["memory/2026-06-09.md"])

    assert result.canonical_writer_path is not None
    assert result.authority_guard_path is not None


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _main_with_submodule_framework(
    tmp_path: Path, path_value: str = "additional/ai-governance-framework"
) -> tuple[Path, Path]:
    """A main checkout whose framework copy lives at a declared submodule path, with the
    hook root file (in the shared git dir) pointing at the main checkout's copy."""
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-b", "main")
    _write(main / ".gitmodules", f'[submodule "fw"]\n\tpath = {path_value}\n')
    _make_framework_surface(main, "additional/ai-governance-framework")
    _git(main, "add", "-A")
    _git(main, "commit", "-m", "init")
    main_framework = main / "additional" / "ai-governance-framework"
    _write(main / ".git" / "hooks" / "ai-governance-framework-root", str(main_framework))
    return main, main_framework


@pytest.mark.parametrize(
    "path_value",
    [
        "additional/ai-governance-framework",
        '"additional/ai-governance-framework"',
        "additional/ai-governance-framework ; inline comment",
    ],
    ids=["plain", "quoted", "inline-comment"],
)
def test_linked_worktree_prefers_its_own_framework_over_shared_hook_root(
    tmp_path: Path, path_value: str
) -> None:
    main, main_framework = _main_with_submodule_framework(tmp_path, path_value)
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-b", "feature", str(worktree))

    result = assess_memory_workflow(worktree, changed_files=["memory/2026-06-09.md"])

    assert result.canonical_writer_path == "additional/ai-governance-framework/governance_tools/memory_record.py"
    assert result.authority_guard_path == "additional/ai-governance-framework/governance_tools/memory_authority_guard.py"
    assert result.memory_protocol_path == "additional/ai-governance-framework/governance/MEMORY_PROTOCOL.md"
    assert str(main_framework.as_posix()) not in (result.canonical_writer_path or "")


def test_main_checkout_keeps_hook_root_when_local_copy_exists(tmp_path: Path) -> None:
    main, _main_framework = _main_with_submodule_framework(tmp_path)
    external = tmp_path / "external-framework"
    _make_framework_surface(external)
    _write(main / ".git" / "hooks" / "ai-governance-framework-root", str(external))

    result = assess_memory_workflow(main, changed_files=["memory/2026-06-09.md"])

    assert result.canonical_writer_path is not None
    assert result.canonical_writer_path.endswith("external-framework/governance_tools/memory_record.py")


def test_linked_worktree_without_local_framework_uses_hook_root(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-b", "main")
    _write(main / "README.md", "consumer\n")
    _git(main, "add", "-A")
    _git(main, "commit", "-m", "init")
    external = tmp_path / "external-framework"
    _make_framework_surface(external)
    _write(main / ".git" / "hooks" / "ai-governance-framework-root", str(external))
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-b", "feature", str(worktree))

    result = assess_memory_workflow(worktree, changed_files=["memory/2026-06-09.md"])

    assert result.canonical_writer_path is not None
    assert result.canonical_writer_path.endswith("external-framework/governance_tools/memory_record.py")


def test_possible_memory_task_is_advisory_without_memory_diff(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=[],
        task_text="please remember this in repo memory",
    )

    assert result.status == "possible_memory_task"
    assert result.task_classification == "possible_memory_task"
    assert result.completion_claim_allowed is True
    assert result.canonical_writer_required is False


def test_personal_preference_memory_phrase_is_currently_keyword_advisory(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=[],
        task_text="remember my editor theme preference is blue",
    )

    assert result.status == "possible_memory_task"
    assert result.task_classification == "possible_memory_task"
    assert result.completion_claim_allowed is True
    assert result.canonical_writer_required is False


def test_reminder_phrase_without_memory_keyword_is_currently_not_memory(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=[],
        task_text="remind me to buy milk next week",
    )

    assert result.status == "no_memory_workflow_required"
    assert result.task_classification == "not_memory_task"
    assert result.completion_claim_allowed is True
    assert result.canonical_writer_required is False


def test_cross_repo_habit_memory_phrase_is_currently_keyword_advisory(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=[],
        task_text="remember across repos that I prefer npm.cmd on Windows",
    )

    assert result.status == "possible_memory_task"
    assert result.task_classification == "possible_memory_task"
    assert result.completion_claim_allowed is True
    assert result.canonical_writer_required is False


def test_run_guard_reports_summary_and_allows_clean_memory_completion(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write_canonical_memory(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["memory/2026-06-09.md"],
        run_guard_check=True,
    )

    assert result.guard_ran is True
    assert result.guard_summary["non_canonical_writer"] == 0
    assert result.guard_summary["active_non_canonical_writer"] == 0
    assert result.guard_summary["unbound_memory"] == 0
    assert result.guard_summary["test_evidence_provenance_not_found"] == 0
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_run_guard_reports_test_evidence_provenance_warning_without_blocking(
    tmp_path: Path,
) -> None:
    _make_framework_surface(tmp_path)
    session_id = "test-session"
    _write(
        tmp_path / "artifacts" / "runtime" / "closeouts" / f"{session_id}.json",
        f'{{"session_id": "{session_id}"}}\n',
    )
    _write(
        tmp_path / "memory" / "2026-06-09.md",
        "- memory_type: session-derived\n"
        "  record_format_version: 1.0\n"
        "  writer: governance_tools.memory_record\n"
        "  what_changed: test\n"
        f"  session_id: {session_id}\n"
        "  memory_binding: bound\n"
        "  test_evidence: PASS: 67 passed\n"
        "  next_step: none\n",
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["memory/2026-06-09.md"],
        run_guard_check=True,
    )

    assert result.guard_summary["test_evidence_provenance_not_found"] == 1
    assert "test_evidence_provenance_not_found" in result.warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_run_guard_downgrades_historical_test_evidence_provenance_noise(
    tmp_path: Path,
) -> None:
    _make_framework_surface(tmp_path)
    session_id = "test-session"
    _write(
        tmp_path / "artifacts" / "runtime" / "closeouts" / f"{session_id}.json",
        f'{{"session_id": "{session_id}"}}\n',
    )
    _write(
        tmp_path / "memory" / "2026-06-09.md",
        "- memory_type: session-derived\n"
        "  record_format_version: 1.0\n"
        "  writer: governance_tools.memory_record\n"
        "  what_changed: historical test\n"
        f"  session_id: {session_id}\n"
        "  memory_binding: bound\n"
        "  test_evidence: PASS: 67 passed\n"
        "  next_step: none\n",
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["README.md"],
        run_guard_check=True,
    )

    assert result.guard_summary["test_evidence_provenance_not_found"] == 1
    assert "test_evidence_provenance_not_found" not in result.warnings
    assert "test_evidence_provenance_not_found" in result.background_warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True
    human = format_human(result)
    assert "missing_canonical_memory" not in result.warnings
    assert "missing_canonical_memory" not in result.background_warnings
    assert "[background_warnings]" in human
    assert "test_evidence_provenance_not_found" in human


def test_run_guard_reports_session_like_non_session_warning_without_blocking(
    tmp_path: Path,
) -> None:
    _make_framework_surface(tmp_path)
    _write(
        tmp_path / "memory" / "2026-06-09.md",
        "- memory_type: note\n"
        "  record_format_version: 1.0\n"
        "  writer: manual.editor\n"
        "  what_changed: mislabeled session memory\n"
        "  commit: abc1234\n"
        "  memory_binding: bound\n"
        "  test_evidence: not relevant\n"
        "  next_step: none\n",
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["memory/2026-06-09.md"],
        run_guard_check=True,
    )

    assert result.guard_summary["session_like_non_session_memory_type"] == 1
    assert "session_like_non_session_memory_type" in result.warnings
    assert result.blockers == []
    assert result.completion_claim_allowed is True


def test_run_guard_reports_active_non_canonical_writer_as_blocker_candidate(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write(
        tmp_path / "memory" / "2026-06-09.md",
        "- memory_type: session-derived\n"
        "  what_changed: direct manual write\n"
        "  commit: abc1234\n",
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["memory/2026-06-09.md"],
        run_guard_check=True,
    )

    assert result.guard_ran is True
    assert result.guard_summary["non_canonical_writer"] == 1
    assert result.guard_summary["active_non_canonical_writer"] == 1
    assert result.blockers == ["active_non_canonical_writer"]
    assert result.completion_claim_allowed is False


def test_strict_completion_check_blocks_memory_diff_without_guard(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)

    result = assess_memory_workflow(
        tmp_path,
        changed_files=["memory/2026-06-09.md"],
        strict_completion_check=True,
    )

    assert "memory_authority_guard_not_run" in result.blockers
    assert result.completion_claim_allowed is False


def test_cli_json_outputs_required_schema(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write_canonical_memory(tmp_path)

    completed = subprocess.run(
        [
            sys.executable,
            "governance_tools/memory_workflow.py",
            "--repo",
            str(tmp_path),
            "--check",
            "--changed-file",
            "memory/2026-06-09.md",
            "--run-guard",
            "--format",
            "json",
        ],
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == "memory_workflow_required"
    assert payload["task_classification"] == "governed_memory_task"
    assert payload["canonical_writer_required"] is True
    assert payload["guard_ran"] is True
    assert payload["guard_summary"]["active_non_canonical_writer"] == 0
    assert payload["completion_claim_allowed"] is True
    assert payload["background_warnings"] == []


def test_cli_fail_on_blocker_exits_2_for_active_non_canonical_writer(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write(
        tmp_path / "memory" / "2026-06-09.md",
        "- memory_type: session-derived\n"
        "  what_changed: direct manual write\n"
        "  commit: abc1234\n",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "governance_tools/memory_workflow.py",
            "--repo",
            str(tmp_path),
            "--check",
            "--changed-file",
            "memory/2026-06-09.md",
            "--run-guard",
            "--fail-on-blocker",
            "--format",
            "json",
        ],
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert completed.returncode == 2
    payload = json.loads(completed.stdout)
    assert payload["blockers"] == ["active_non_canonical_writer"]


def test_cli_fail_on_blocker_allows_clean_canonical_memory(tmp_path: Path) -> None:
    _make_framework_surface(tmp_path)
    _write_canonical_memory(tmp_path)

    completed = subprocess.run(
        [
            sys.executable,
            "governance_tools/memory_workflow.py",
            "--repo",
            str(tmp_path),
            "--check",
            "--changed-file",
            "memory/2026-06-09.md",
            "--run-guard",
            "--fail-on-blocker",
            "--format",
            "json",
        ],
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert completed.returncode == 0
    payload = json.loads(completed.stdout)
    assert payload["blockers"] == []
    assert payload["completion_claim_allowed"] is True


def test_staged_mixed_scope_binding_is_report_only(tmp_path: Path) -> None:
    head = _init_git_repo(tmp_path)
    _make_framework_surface(tmp_path)
    _write(tmp_path / "memory" / "2026-07-27.md", _canonical_bound_entry(head))
    _write(tmp_path / "governance_tools" / "product_change.py", "VALUE = 1\n")
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "add",
            "memory/2026-07-27.md",
            "governance_tools/product_change.py",
        ],
        check=True,
    )

    result = assess_memory_workflow(
        tmp_path,
        changed_files=[
            "memory/2026-07-27.md",
            "governance_tools/product_change.py",
        ],
        run_guard_check=True,
    )

    assert result.completion_claim_allowed is True
    assert "mixed_scope_memory_binding" in result.warnings
    assert result.mixed_scope_findings[0]["enforcement"] == "report_only"
    assert result.mixed_scope_findings[0]["disallowed_paths"] == [
        "governance_tools/product_change.py"
    ]
    assert "mixed_scope_memory_binding" not in result.blockers
