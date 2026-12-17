from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import adoption_doctor
from governance_tools.adoption_doctor import format_human, inspect_adoption, main


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run_git(args: list[str], cwd: Path) -> str:
    cwd.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return completed.stdout.strip()


def _make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _run_git(["init"], repo)
    _run_git(["config", "user.email", "test@example.com"], repo)
    _run_git(["config", "user.name", "Test User"], repo)
    _write(repo / ".governance" / "baseline.yaml", "schema_version: '1'\n")
    _write(repo / "contract.yaml", "name: test\n")
    return repo


def _make_framework_root(path: Path) -> Path:
    _write(path / "governance_tools" / "__init__.py", "")
    _write(path / "runtime_hooks" / "__init__.py", "")
    _write(path / "governance" / "runtime_injection_snapshot.v0.yaml", "version: 0\n")
    return path


def _make_git_framework(path: Path) -> Path:
    _make_framework_root(path)
    _run_git(["init"], path)
    _run_git(["config", "user.email", "test@example.com"], path)
    _run_git(["config", "user.name", "Test User"], path)
    _run_git(["checkout", "-b", "main"], path)
    _run_git(["add", "."], path)
    _run_git(["commit", "-m", "framework A"], path)
    return path


def _make_git_framework_with_remote(path: Path, remote: Path, *, behind: bool) -> tuple[Path, str]:
    _make_git_framework(path)
    first_commit = _run_git(["rev-parse", "HEAD"], path)
    _run_git(["init", "--bare"], remote)
    _run_git(["remote", "add", "origin", str(remote.resolve())], path)
    _run_git(["push", "-u", "origin", "main"], path)
    if behind:
        _write(path / "SECOND.txt", "second\n")
        _run_git(["add", "SECOND.txt"], path)
        _run_git(["commit", "-m", "framework B"], path)
        _run_git(["push", "origin", "main"], path)
        _run_git(["fetch", "origin", "main"], path)
        _run_git(["checkout", first_commit], path)
    return path, first_commit


def _write_gitmodules(repo: Path, relpath: str) -> None:
    _write(
        repo / ".gitmodules",
        "[submodule \"ai-governance-framework\"]\n"
        f"\tpath = {relpath}\n"
        "\turl = https://example.invalid/ai-governance-framework.git\n",
    )


def test_copy_based_repo_with_external_framework_root_reports_audit_only(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "copy")
    external_framework = _make_framework_root(tmp_path / "external-framework")

    report = inspect_adoption(repo, framework_root=external_framework)

    assert report.adoption_class.value == "copy_based"
    assert report.self_contained.value == "no"
    assert report.runtime_capable.value == "not_checked"
    assert report.external_framework_dependency.value == "observed"
    assert report.submodule_pin.value == "not_applicable"
    assert any(f.code == "copy_based_audit_surface" for f in report.findings)
    assert any(f.code == "external_framework_dependency" for f in report.findings)


def test_repo_owned_framework_path_without_submodule_proof_is_not_submodule(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo_owned")
    framework = _make_framework_root(repo / "additional" / "ai-governance-framework")

    report = inspect_adoption(repo, framework_root=framework)

    assert report.adoption_class.value == "repo_owned_framework_path"
    assert report.framework_submodule.value == "not_applicable"
    assert report.self_contained.value == "yes"
    assert report.runtime_capable.value == "not_checked"
    assert "runtime smoke passed" in " ".join(report.self_contained.reasons)


def test_submodule_consumer_with_initialized_framework_checkout(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "submodule")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    _make_git_framework(repo / relpath)

    report = inspect_adoption(repo)

    assert report.adoption_class.value == "submodule_consumer"
    assert report.framework_submodule.value == "initialized"
    assert report.self_contained.value == "yes"
    assert report.runtime_capable.value == "not_checked"


def test_submodule_gitlink_checkout_comparison(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "consumer")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    framework, head = _make_git_framework_with_remote(repo / relpath, tmp_path / "framework.git", behind=True)
    other = _run_git(["rev-parse", "origin/main"], framework)

    def mismatches(report):
        return [finding for finding in report.findings if finding.code == "checkout_differs_from_gitlink"]

    assert not mismatches(inspect_adoption(repo))
    _run_git(["update-index", "--add", "--cacheinfo", f"160000,{head},{relpath}"], repo)
    equal = inspect_adoption(repo)
    assert not mismatches(equal)
    _run_git(["update-index", "--add", "--cacheinfo", f"160000,{other},{relpath}"], repo)
    different = inspect_adoption(repo)
    assert len(mismatches(different)) == 1
    assert mismatches(different)[0].severity == "warning"
    assert different.submodule_pin.value == equal.submodule_pin.value == "behind_local_tracking"
    assert different.adoption_class.value == equal.adoption_class.value
    assert "checkout_differs_from_gitlink" in format_human(different)
    assert "checkout_differs_from_gitlink" in adoption_doctor.format_json(different)


def test_dot_slash_gitmodules_path_still_compares_normalized_gitlink(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "consumer")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, "./" + relpath)
    framework, _head = _make_git_framework_with_remote(repo / relpath, tmp_path / "framework.git", behind=True)
    other = _run_git(["rev-parse", "origin/main"], framework)
    _run_git(["update-index", "--add", "--cacheinfo", f"160000,{other},{relpath}"], repo)

    report = inspect_adoption(repo)

    assert [f.code for f in report.findings].count("checkout_differs_from_gitlink") == 1


def test_repo_owned_framework_has_no_gitlink_mismatch_finding(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "consumer")
    framework, _ = _make_git_framework_with_remote(
        repo / "additional" / "ai-governance-framework", tmp_path / "framework.git", behind=False
    )
    report = inspect_adoption(repo, framework_root=framework)
    assert report.adoption_class.value == "repo_owned_framework_path"
    assert not any(f.code == "checkout_differs_from_gitlink" for f in report.findings)


def test_external_hook_config_is_reported_with_repo_owned_submodule(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "external_hook")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    _make_git_framework(repo / relpath)
    external_framework = _make_framework_root(tmp_path / "external-framework")
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", str(external_framework.resolve()))

    report = inspect_adoption(repo)
    rendered = format_human(report)
    payload = json.loads(adoption_doctor.format_json(report))

    assert report.adoption_class.value == "submodule_consumer"
    assert report.self_contained.value == "yes"
    assert report.hook_config_framework_root.value == "external"
    assert payload["hook_config_framework_root"]["value"] == "external"
    assert "[hook_config_framework_root]" in rendered
    assert any(f.code == "external_hook_framework_root" for f in report.findings)


def test_partial_or_uninitialized_submodule_is_reported_without_self_contained_claim(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "partial")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    _write(repo / relpath / "README.md", "partial checkout\n")

    report = inspect_adoption(repo)

    assert report.adoption_class.value == "unknown"
    assert report.framework_submodule.value == "partial_or_uninitialized"
    assert report.self_contained.value == "no"
    assert report.submodule_pin.value == "unknown"
    assert any(f.code == "submodule_not_initialized" for f in report.findings)
    assert any(f.code == "pin_status_unknown" for f in report.findings)


def test_root_level_leftover_runtime_hooks_is_warning_for_consumer_repo(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "leftover")
    framework = _make_framework_root(repo / "additional" / "ai-governance-framework")
    _write(repo / "runtime_hooks" / "core.py", "# leftover\n")

    report = inspect_adoption(repo, framework_root=framework)

    assert report.root_level_leftover_runtime_hooks.value == "present"
    assert any(f.code == "root_level_runtime_hooks" for f in report.findings)


def test_stale_pin_uses_local_tracking_and_remains_report_only(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "stale")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    _make_git_framework_with_remote(repo / relpath, tmp_path / "framework.git", behind=True)

    report = inspect_adoption(repo)

    assert report.submodule_pin.value == "behind_local_tracking"
    assert report.submodule_pin.remote_tracking_ref == "origin/main"
    assert report.submodule_pin.remote_tracking_freshness in {"observed", "unknown"}
    assert any(f.code == "pin_behind_local_tracking" for f in report.findings)
    assert all(f.severity != "blocking" for f in report.findings)


def test_repo_owned_git_framework_root_reports_stale_local_tracking(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo_owned_stale")
    framework = _make_git_framework_with_remote(
        repo / "additional" / "ai-governance-framework",
        tmp_path / "repo-owned-framework.git",
        behind=True,
    )[0]

    report = inspect_adoption(repo, framework_root=framework)
    rendered = format_human(report)

    assert report.adoption_class.value == "repo_owned_framework_path"
    assert report.framework_submodule.value == "not_applicable"
    assert report.submodule_pin.value == "behind_local_tracking"
    assert report.submodule_pin.remote_tracking_ref == "origin/main"
    assert "framework root additional/ai-governance-framework HEAD is behind" in rendered
    assert any(f.code == "pin_behind_local_tracking" for f in report.findings)


def test_repo_owned_git_framework_root_survives_dubious_ownership(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path / "repo_owned_dubious")
    framework = _make_git_framework_with_remote(
        repo / "additional" / "ai-governance-framework",
        tmp_path / "repo-owned-dubious-framework.git",
        behind=False,
    )[0]
    real_run = adoption_doctor.subprocess.run
    observed_commands: list[list[str]] = []

    def ownership_guard(command, *args, **kwargs):
        command_list = [str(part) for part in command]
        cwd = Path(kwargs["cwd"]).resolve()
        if command_list[0] == "git" and cwd == framework.resolve():
            observed_commands.append(command_list)
            expected = f"safe.directory={framework.resolve().as_posix()}"
            if command_list[1:3] != ["-c", expected]:
                return subprocess.CompletedProcess(
                    command,
                    128,
                    "",
                    "fatal: detected dubious ownership in repository",
                )
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(adoption_doctor.subprocess, "run", ownership_guard)

    report = inspect_adoption(repo, framework_root=framework)

    assert report.adoption_class.value == "repo_owned_framework_path"
    assert report.submodule_pin.value == "current_vs_local_tracking"
    assert observed_commands
    assert all(
        command[1:3] == ["-c", f"safe.directory={framework.resolve().as_posix()}"]
        for command in observed_commands
    )


def test_external_hook_git_framework_root_reports_stale_local_tracking(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "external_hook_stale")
    external_framework = _make_git_framework_with_remote(
        tmp_path / "external-framework",
        tmp_path / "external-framework.git",
        behind=True,
    )[0]
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", str(external_framework.resolve()))

    report = inspect_adoption(repo)
    rendered = format_human(report)

    assert report.adoption_class.value == "copy_based"
    assert report.hook_config_framework_root.value == "external"
    assert report.submodule_pin.value == "behind_local_tracking"
    assert report.submodule_pin.remote_tracking_ref == "origin/main"
    assert str(external_framework.resolve()) in rendered
    assert any(f.code == "pin_behind_local_tracking" for f in report.findings)


def test_current_pin_is_not_rendered_as_unqualified_current(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "current")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    _make_git_framework_with_remote(repo / relpath, tmp_path / "current-framework.git", behind=False)

    report = inspect_adoption(repo)
    rendered = format_human(report)
    payload = json.loads(adoption_doctor.format_json(report))

    assert report.submodule_pin.value == "current_vs_local_tracking"
    assert payload["submodule_pin"]["value"] == "current_vs_local_tracking"
    assert "state             = current_vs_local_tracking" in rendered
    assert "state             = current\n" not in rendered
    assert "true current remote head" in rendered


def test_doctor_does_not_fetch_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "no_fetch")
    relpath = "additional/ai-governance-framework"
    _write_gitmodules(repo, relpath)
    _make_git_framework_with_remote(repo / relpath, tmp_path / "no-fetch-framework.git", behind=True)
    real_run = adoption_doctor.subprocess.run
    commands: list[list[str]] = []

    def spy_run(command: list[str], *args: object, **kwargs: object):
        commands.append(command)
        assert "fetch" not in command
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(adoption_doctor.subprocess, "run", spy_run)

    report = inspect_adoption(repo)

    assert report.submodule_pin.value == "behind_local_tracking"
    assert not any("fetch" in command for command in commands)


def test_doctor_does_not_fetch_for_repo_owned_framework_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "no_fetch_repo_owned")
    framework = _make_git_framework_with_remote(
        repo / "additional" / "ai-governance-framework",
        tmp_path / "no-fetch-repo-owned-framework.git",
        behind=True,
    )[0]
    real_run = adoption_doctor.subprocess.run
    commands: list[list[str]] = []

    def spy_run(command: list[str], *args: object, **kwargs: object):
        commands.append(command)
        assert "fetch" not in command
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(adoption_doctor.subprocess, "run", spy_run)

    report = inspect_adoption(repo, framework_root=framework)

    assert report.submodule_pin.value == "behind_local_tracking"
    assert not any("fetch" in command for command in commands)


def test_cli_returns_zero_when_findings_exist(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "cli")
    external_framework = _make_framework_root(tmp_path / "cli-framework")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "adoption_doctor.py",
            "--repo",
            str(repo),
            "--framework-root",
            str(external_framework),
            "--format",
            "json",
        ],
    )

    rc = main()
    output = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert output["report_only"] is True
    assert output["findings"]
    assert output["adoption_class"]["value"] == "copy_based"


def test_human_output_contains_report_only_claim_boundary(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "human")
    external_framework = _make_framework_root(tmp_path / "human-framework")

    rendered = format_human(inspect_adoption(repo, framework_root=external_framework))

    assert "report_only       = true" in rendered
    assert "does not install, update, delete, fetch, stage, rewrite, or enforce anything" in rendered


def _write_multi_gitmodules(repo: Path, entries: list[tuple[str, str]]) -> None:
    """entries = [(name, path), ...] written in the given order."""
    _write(
        repo / ".gitmodules",
        "".join(
            f'[submodule "{name}"]\n\tpath = {path}\n'
            f"\turl = https://example.invalid/{name}.git\n"
            for name, path in entries
        ),
    )


def test_framework_submodule_is_found_when_declared_after_an_unrelated_one(tmp_path: Path) -> None:
    """Declaration order carries no meaning, and three call sites relied on it.

    A consumer declaring `Host/DMF` before `ai-governance-framework` had its
    topology classified from the unrelated directory and its pin computed from it
    too, so the repo reported `framework_topology=unknown` while F-7 was
    concurrently updating it through the `submodule_consumer` path.
    """
    repo = _make_repo(tmp_path / "consumer")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated submodule\n")
    _make_git_framework(repo / "ai-governance-framework")
    _write_multi_gitmodules(repo, [("Host/DMF", "Host/DMF"), ("agf", "ai-governance-framework")])

    report = inspect_adoption(repo)

    assert report.adoption_class.value == "submodule_consumer"
    assert report.framework_submodule.value == "initialized"
    assert "ai-governance-framework" in " ".join(report.adoption_class.reasons)
    assert "Host/DMF" not in " ".join(report.submodule_pin.reasons)


def test_declaration_order_does_not_change_the_verdict(tmp_path: Path) -> None:
    verdicts = []
    for index, order in enumerate(
        [
            [("Host/DMF", "Host/DMF"), ("agf", "ai-governance-framework")],
            [("agf", "ai-governance-framework"), ("Host/DMF", "Host/DMF")],
        ]
    ):
        repo = _make_repo(tmp_path / f"order{index}")
        _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
        _make_git_framework(repo / "ai-governance-framework")
        _write_multi_gitmodules(repo, order)
        report = inspect_adoption(repo)
        verdicts.append((report.adoption_class.value, report.framework_submodule.value))

    assert verdicts[0] == verdicts[1] == ("submodule_consumer", "initialized")


def test_topology_and_pin_share_one_resolution(tmp_path: Path) -> None:
    """The pin used to be computed from a separately re-selected submodule."""
    repo = _make_repo(tmp_path / "shared")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
    framework = _make_git_framework(repo / "ai-governance-framework")
    _write_multi_gitmodules(repo, [("Host/DMF", "Host/DMF"), ("agf", "ai-governance-framework")])

    resolution = adoption_doctor._resolve_framework_submodule(repo)
    report = inspect_adoption(repo)

    assert resolution.path == "ai-governance-framework"
    assert report.submodule_pin.checked is True
    # `Host/DMF` is a plain directory, not a git repository, so a pin computed
    # from it could not reach a remote-tracking verdict at all. Reaching one is
    # evidence the pin inspected the framework git root.
    assert not (repo / "Host" / "DMF" / ".git").exists()
    assert "remote-tracking" in " ".join(report.submodule_pin.reasons)
    assert (framework / ".git").is_dir()


def test_unrelated_submodules_only_is_not_mistaken_for_a_framework(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "unrelated")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
    _write(repo / "vendor" / "lib" / "readme.md", "also unrelated\n")
    _write_multi_gitmodules(repo, [("Host/DMF", "Host/DMF"), ("vendorlib", "vendor/lib")])

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "not_applicable"
    assert report.adoption_class.value != "submodule_consumer"


def test_declared_but_missing_framework_is_reported_against_the_framework_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "missing")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
    _write_multi_gitmodules(repo, [("Host/DMF", "Host/DMF"), ("agf", "ai-governance-framework")])

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "declared_missing"
    reasons = " ".join(report.framework_submodule.reasons)
    assert "ai-governance-framework" in reasons
    assert "Host/DMF" not in reasons


def test_uninitialized_framework_is_reported_against_the_framework_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "uninit")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
    (repo / "ai-governance-framework").mkdir()
    _write_multi_gitmodules(repo, [("Host/DMF", "Host/DMF"), ("agf", "ai-governance-framework")])

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "partial_or_uninitialized"
    assert "ai-governance-framework" in " ".join(report.framework_submodule.reasons)


def test_two_framework_candidates_fail_closed(tmp_path: Path) -> None:
    """Picking one would reinstate exactly the defect this replaced."""
    repo = _make_repo(tmp_path / "ambiguous")
    _make_git_framework(repo / "ai-governance-framework")
    _make_git_framework(repo / "vendor" / "ai-governance-framework")
    _write_multi_gitmodules(
        repo,
        [("a", "ai-governance-framework"), ("b", "vendor/ai-governance-framework")],
    )

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "ambiguous"
    assert report.adoption_class.value == "unknown"
    assert report.submodule_pin.value == "unknown"
    assert "more than one" in " ".join(report.framework_submodule.reasons)


def test_single_submodule_behaviour_is_unchanged(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "single")
    _make_git_framework(repo / "ai-governance-framework")
    _write_gitmodules(repo, "ai-governance-framework")

    report = inspect_adoption(repo)

    assert report.adoption_class.value == "submodule_consumer"
    assert report.framework_submodule.value == "initialized"


def test_ambiguity_is_not_resolved_by_a_hook_root(tmp_path: Path) -> None:
    """A hook root must not let the pin choose what the topology refused to.

    `_classify_pin` consulted the hook root first, so with two framework
    candidates and a hook root naming one of them the report could carry
    `framework_submodule=ambiguous` beside a confident
    `submodule_pin=current_vs_local_tracking` — the topology declining to choose
    while the pin chose anyway, which is the cross-surface disagreement the
    single resolution exists to remove.
    """
    repo = _make_repo(tmp_path / "ambiguous-hooked")
    # The hooked candidate is given a remote deliberately. Without one,
    # _classify_git_root_pin returns "unknown" of its own accord and the
    # assertion below would hold whether or not the hook root was consulted —
    # the test would pass for the wrong reason.
    first, _ = _make_git_framework_with_remote(
        repo / "ai-governance-framework", tmp_path / "framework.git", behind=False
    )
    _make_git_framework(repo / "vendor" / "ai-governance-framework")
    _write_multi_gitmodules(
        repo,
        [("a", "ai-governance-framework"), ("b", "vendor/ai-governance-framework")],
    )
    _write(repo / ".git" / "hooks" / "ai-governance-framework-root", f"{first}\n")
    hook_root = adoption_doctor._read_hook_framework_root(repo)
    assert hook_root is not None
    assert adoption_doctor._looks_like_framework_root(hook_root)
    assert adoption_doctor._is_git_worktree_root(hook_root)

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "ambiguous"
    assert report.adoption_class.value == "unknown"
    # Consulting the hook root here would yield a confident pin instead.
    assert report.submodule_pin.value == "unknown"
    assert "more than one" in " ".join(report.submodule_pin.reasons)


def _write_gitmodules_entries(repo: Path, entries: list[tuple[str, str, str]]) -> None:
    """entries = [(name, path, url), ...]"""
    _write(
        repo / ".gitmodules",
        "".join(f'[submodule "{name}"]\n\tpath = {path}\n\turl = {url}\n' for name, path, url in entries),
    )


_FRAMEWORK_URL = "https://example.invalid/ai-governance-framework.git"
_UNRELATED_URL = "https://example.invalid/host-dmf.git"


def test_custom_path_framework_missing_is_still_reported_as_declared_missing(tmp_path: Path) -> None:
    """A consumer may mount the framework anywhere.

    Identification by canonical path name alone lost these repos entirely: with
    no checkout there is no content to inspect and the path is not canonical, so
    the framework fell through to "no framework declared" and the
    declared_missing warning disappeared. The url is the surviving evidence.
    """
    repo = _make_repo(tmp_path / "custom-missing")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
    _write_gitmodules_entries(
        repo,
        [
            ("Host/DMF", "Host/DMF", _UNRELATED_URL),
            ("governance", "vendor/governance", _FRAMEWORK_URL),
        ],
    )

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "declared_missing"
    reasons = " ".join(report.framework_submodule.reasons)
    assert "vendor/governance" in reasons
    assert "Host/DMF" not in reasons


def test_custom_path_framework_incomplete_is_reported_as_uninitialized(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "custom-partial")
    _write(repo / "Host" / "DMF" / "readme.md", "unrelated\n")
    _write(repo / "vendor" / "governance" / "README.md", "partial checkout\n")
    _write_gitmodules_entries(
        repo,
        [
            ("Host/DMF", "Host/DMF", _UNRELATED_URL),
            ("governance", "vendor/governance", _FRAMEWORK_URL),
        ],
    )

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "partial_or_uninitialized"
    assert "vendor/governance" in " ".join(report.framework_submodule.reasons)


def test_unrelated_submodule_with_runtime_hooks_does_not_force_ambiguous(tmp_path: Path) -> None:
    """`_looks_like_framework_root` accepts a bare `runtime_hooks/` directory.

    Consulting content before identity turned that weak match into a spurious
    `ambiguous`, so a correctly adopted consumer lost its topology because an
    unrelated submodule happened to carry a directory of that name.
    """
    repo = _make_repo(tmp_path / "weak-collision")
    _write(repo / "Host" / "DMF" / "runtime_hooks" / "core.py", "# unrelated\n")
    assert adoption_doctor._looks_like_framework_root(repo / "Host" / "DMF")
    _make_git_framework(repo / "ai-governance-framework")
    _write_gitmodules_entries(
        repo,
        [
            ("Host/DMF", "Host/DMF", _UNRELATED_URL),
            ("agf", "ai-governance-framework", _FRAMEWORK_URL),
        ],
    )

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "initialized"
    assert report.adoption_class.value == "submodule_consumer"
    assert "ai-governance-framework" in " ".join(report.adoption_class.reasons)


def test_two_declared_frameworks_both_checked_out_still_fail_closed(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "two-real")
    _make_git_framework(repo / "ai-governance-framework")
    _make_git_framework(repo / "vendor" / "ai-governance-framework")
    _write_gitmodules_entries(
        repo,
        [
            ("a", "ai-governance-framework", _FRAMEWORK_URL),
            ("b", "vendor/ai-governance-framework", _FRAMEWORK_URL),
        ],
    )

    report = inspect_adoption(repo)

    assert report.framework_submodule.value == "ambiguous"
    assert report.adoption_class.value == "unknown"
    assert report.submodule_pin.value == "unknown"


def test_self_hosted_worktrees_keep_their_own_pin_and_report_shared_hooks(tmp_path: Path) -> None:
    primary = _make_git_framework(tmp_path / "primary")
    _write(primary / "governance/framework.lock.json", '{"_self_reference_note": "self assessment"}')
    _write(primary / "governance_tools/adoption_doctor.py")
    _write(primary / "governance_tools/hook_install_validator.py")
    _run_git(["add", "."], primary)
    _run_git(["commit", "-m", "framework tooling"], primary)
    linked = tmp_path / "linked"
    _run_git(["worktree", "add", "--detach", str(linked), "HEAD"], primary)
    _run_git(["commit", "--allow-empty", "-m", "advance primary"], primary)
    _run_git(["update-ref", "refs/remotes/origin/main", "HEAD"], primary)

    # A clean standalone developer checkout needs no installed hook to be detected.
    assert inspect_adoption(primary).submodule_pin.value == "current_vs_local_tracking"
    config = primary / ".git/hooks/ai-governance-framework-root"
    _write(config, str(primary))
    for arg in (None, linked):
        report = inspect_adoption(linked, framework_root=arg)
        assert report.adoption_class.value == "repo_owned_framework_path"
        assert report.root_level_leftover_runtime_hooks.value == "present_expected_framework_repo"
        assert report.submodule_pin.value == "behind_local_tracking"
        assert report.hook_config_framework_root.value == "external"
        assert _run_git(["rev-parse", "HEAD"], linked) in format_human(report)
        assert _run_git(["rev-parse", "HEAD"], primary) in format_human(report)
        assert any(f.code == "external_hook_framework_root" for f in report.findings)
        assert str(primary) in format_human(report)
    assert config.read_text(encoding="utf-8") == str(primary)


@pytest.mark.parametrize("lock", ['{}', '[]', '{', '{"_self_reference_note": false}'])
def test_copied_surfaces_do_not_identify_a_framework_checkout(tmp_path: Path, lock: str) -> None:
    consumer = _make_repo(tmp_path)
    _make_framework_root(consumer)
    _write(consumer / "governance_tools/adoption_doctor.py")
    _write(consumer / "governance_tools/hook_install_validator.py")
    _write(consumer / "governance/framework.lock.json", lock)
    report = inspect_adoption(consumer)
    assert report.adoption_class.value == "copy_based"
    assert report.submodule_pin.value == "not_applicable"


def test_consumer_pin_is_not_replaced_by_external_git_hook(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_multi_gitmodules(repo, [("agf", "ai-governance-framework")])
    consumer_pin = _make_git_framework(repo / "ai-governance-framework")
    _run_git(["update-ref", "refs/remotes/origin/main", "HEAD"], consumer_pin)
    hook = _make_git_framework(tmp_path / "installed")
    _write(repo / ".git/hooks/ai-governance-framework-root", str(hook))
    report = inspect_adoption(repo)
    assert report.submodule_pin.value == "current_vs_local_tracking"
    assert report.hook_config_framework_root.value == "external"
    assert report.adoption_class.value == "submodule_consumer"


def test_missing_requested_framework_is_reported_without_hook_substitution(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    hook = _make_git_framework(tmp_path / "installed")
    _write(repo / ".git/hooks/ai-governance-framework-root", str(hook))
    report = inspect_adoption(repo, framework_root=repo / "missing")
    assert any(f.code == "framework_root_unresolved" for f in report.findings)
    assert report.hook_config_framework_root.value == "external"
    assert report.submodule_pin.value == "not_applicable"


@pytest.mark.parametrize("also_submodule", [True, False])
def test_explicit_checkout_conflicting_with_declared_consumer_pin_is_ambiguous(
    tmp_path: Path, also_submodule: bool,
) -> None:
    repo = _make_repo(tmp_path)
    modules = [("agf", "ai-governance-framework")]
    if also_submodule:
        modules.append(("other", "alternate"))
    _write_multi_gitmodules(repo, modules)
    pinned = _make_git_framework(repo / "ai-governance-framework")
    _run_git(["update-ref", "refs/remotes/origin/main", "HEAD"], pinned)
    other = _make_git_framework(repo / "alternate")
    report = inspect_adoption(repo, framework_root=other)
    assert report.framework_submodule.value == "ambiguous"
    assert report.adoption_class.value == "unknown"
    assert report.submodule_pin.value == "unknown"
    assert report.self_contained.value != "yes"
    assert str(other) in format_human(report)
    assert str(pinned) in format_human(report)
    assert inspect_adoption(repo, framework_root=pinned).submodule_pin.value == "current_vs_local_tracking"
