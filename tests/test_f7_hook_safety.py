from pathlib import Path
import subprocess

import pytest

from governance_tools.f7_hook_safety import hook_conflicts


OFFICIAL = b"#!/bin/sh\n# AI Governance Framework\nexit 0\n"
HISTORICAL = b"#!/bin/sh\n# Previous framework hook\nexit 0\n"
CUSTOM = b"#!/bin/sh\necho product-policy\nexit 7\n"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def init_repo(repo: Path) -> Path:
    repo.mkdir()
    git(repo, "init", "--template=", "-q")
    git(repo, "config", "--local", "core.hooksPath", ".git/hooks")
    hooks = repo / ".git/hooks"
    hooks.mkdir(exist_ok=True)
    return hooks


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "product"
    hooks = init_repo(repo)
    framework = tmp_path / "framework"
    templates = framework / "scripts/hooks"
    templates.mkdir(parents=True)
    for name in ("pre-commit", "pre-push"):
        (templates / name).write_bytes(OFFICIAL)
    return repo, hooks, framework


def test_missing_hooks_and_unrelated_hooks_do_not_conflict(layout):
    repo, hooks, framework = layout
    (hooks / "post-commit").write_bytes(CUSTOM)

    assert hook_conflicts(repo, framework) == []
    assert sorted(path.name for path in hooks.iterdir()) == ["post-commit"]


@pytest.mark.parametrize("name", ["pre-commit", "pre-push"])
@pytest.mark.parametrize("payload", [CUSTOM, OFFICIAL + CUSTOM, b""])
def test_existing_unknown_hook_is_preserved_and_reported(layout, name, payload):
    repo, hooks, framework = layout
    target = hooks / name
    target.write_bytes(payload)
    before = target.stat().st_mtime_ns

    conflicts = hook_conflicts(repo, framework)

    assert len(conflicts) == 1 and str(target) in conflicts[0]
    assert target.read_bytes() == payload
    assert target.stat().st_mtime_ns == before
    assert list(hooks.iterdir()) == [target]


def test_standard_export_hooks_allow_crlf(layout):
    repo, hooks, framework = layout
    for name in ("pre-commit", "pre-push"):
        (hooks / name).write_bytes(OFFICIAL.replace(b"\n", b"\r\n"))
    (hooks / "ai-governance-framework-root").write_text(framework.as_posix() + "\n", encoding="utf-8")

    assert hook_conflicts(repo, framework) == []


def test_checks_effective_hooks_dir_and_ignores_unused_default(layout):
    repo, default_hooks, framework = layout
    (default_hooks / "pre-commit").write_bytes(CUSTOM)
    effective = repo / "hook override"
    effective.mkdir()
    git(repo, "config", "--local", "core.hooksPath", "hook override")
    (effective / "pre-commit").write_bytes(OFFICIAL)

    assert hook_conflicts(repo, framework) == []

    custom = effective / "pre-push"
    custom.write_bytes(CUSTOM)
    conflicts = hook_conflicts(repo, framework)
    assert len(conflicts) == 1 and str(custom) in conflicts[0]
    assert custom.read_bytes() == CUSTOM


def test_reachable_release_allowed_but_dirty_source_not_authority(layout):
    repo, hooks, framework = layout
    git(framework, "init", "--template=", "-q")
    git(framework, "config", "--local", "core.hooksPath", ".git/hooks")
    git(framework, "config", "--local", "core.autocrlf", "false")
    git(framework, "config", "--local", "user.email", "fixture@example.invalid")
    git(framework, "config", "--local", "user.name", "Fixture")
    source = framework / "scripts/hooks/pre-commit"
    source.write_bytes(HISTORICAL)
    git(framework, "add", "scripts/hooks")
    git(framework, "commit", "-qm", "previous framework pin")
    source.write_bytes(OFFICIAL)
    git(framework, "add", "scripts/hooks")
    git(framework, "commit", "-qm", "current framework pin")
    target = hooks / "pre-commit"
    target.write_bytes(HISTORICAL)

    assert hook_conflicts(repo, framework) == []

    target.write_bytes(OFFICIAL)
    assert hook_conflicts(repo, framework) == []

    source.write_bytes(CUSTOM)
    target.write_bytes(CUSTOM)
    conflicts = hook_conflicts(repo, framework)
    assert len(conflicts) == 1 and str(target) in conflicts[0]
    assert target.read_bytes() == CUSTOM


def test_non_regular_hook_and_unknown_companion_config_are_conflicts(layout):
    repo, hooks, framework = layout
    hook = hooks / "pre-commit"
    hook.mkdir()
    config = hooks / "ai-governance-framework-root"
    raw = b"this is user-owned content\n"
    config.write_bytes(raw)

    conflicts = hook_conflicts(repo, framework)

    assert len(conflicts) == 2
    assert str(hook) in conflicts[0]
    assert str(config) in conflicts[1]
    assert config.read_bytes() == raw


def test_missing_source_cannot_prove_existing_hook_safe(layout):
    repo, hooks, framework = layout
    (framework / "scripts/hooks/pre-commit").unlink()
    target = hooks / "pre-commit"
    target.write_bytes(OFFICIAL)

    conflicts = hook_conflicts(repo, framework)

    assert len(conflicts) == 1 and str(target) in conflicts[0]
    assert target.read_bytes() == OFFICIAL
