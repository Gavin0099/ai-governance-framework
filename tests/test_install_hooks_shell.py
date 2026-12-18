"""Issue #374: exercise overwrite refusal through the real shell entrypoint."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

from governance_tools import composed_hook
from governance_tools.external_tree_inventory_guard import IDENTITY_CONFIG_REL, IDENTITY_CONFIG_SCHEMA
from governance_tools.hook_installer import install_governance_hooks


REPO_ROOT = Path(__file__).resolve().parents[1]
WINDOWS_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(WINDOWS_BASH) if os.name == "nt" and WINDOWS_BASH.is_file() else shutil.which("bash")
REPOSITORY_ID = "example.invalid/issue-374"
HOOK_NAMES = ("pre-commit", "pre-push")
OLD_HOOK = b"#!/usr/bin/env bash\n# AI Governance Framework\n# version 1\n# Fail-closed structured memory freshness gate.\nexit 0\n"
NEW_HOOK = OLD_HOOK.replace(b"# version 1", b"# version 2")
COMPOSITION_FIXTURES = REPO_ROOT / "tests/fixtures/lenovo_composed_hook"


def _write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        check=True, capture_output=True,
    )


def _commit(repo: Path) -> None:
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-m", "hook fixture")


def _git_init(repo: Path) -> None:
    """Fixture repositories must not run background maintenance.

    `git maintenance run --auto` creates and removes `.git/objects/maintenance.lock`
    underneath the fixture, which makes `_snapshot` race against git itself. These
    throwaway repositories hold a handful of objects and never need maintenance, so
    the cause is removed here rather than tolerated at every call site.
    """
    _git(repo, "init")
    _git(repo, "config", "maintenance.auto", "false")
    _git(repo, "config", "gc.auto", "0")


@pytest.fixture(scope="module")
def framework():
    # Keep Git Bash paths on the checkout drive, and always clean up on failure.
    with tempfile.TemporaryDirectory(prefix="_tmp_issue374_", dir=REPO_ROOT / "tests") as directory:
        root = Path(directory) / "framework"
        shutil.copytree(REPO_ROOT / "governance_tools", root / "governance_tools",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for relative in ("scripts/install-hooks.sh", "scripts/lib/python.sh"):
            _write(root / relative, (REPO_ROOT / relative).read_bytes())
        _write(root / ".governance/version_manifest.yaml",
               b"default_self_smoke_contract_dependency: not_applicable\n")
        for relative in (
            "governance/copilot-instructions-template.md",
            "governance/copilot-hooks-vscode-template.json",
            "governance/copilot-hooks-session-end-template.json",
            "runtime_hooks/adapters/copilot/lifecycle.py",
        ):
            _write(root / relative, (REPO_ROOT / relative).read_bytes())
        for name in HOOK_NAMES:
            _write(root / "scripts/hooks" / name, OLD_HOOK)
        _git_init(root)
        _commit(root)
        for name in HOOK_NAMES:
            _write(root / "scripts/hooks" / name, NEW_HOOK)
        _commit(root)
        yield root


@pytest.fixture
def consumer(framework: Path):
    with tempfile.TemporaryDirectory(prefix="consumer ", dir=framework.parent) as directory:
        repo = Path(directory)
        _git_init(repo)
        yield repo


def _snapshot(root: Path) -> dict:
    """Reads may change access times; content, modes and write times must not change.

    An entry is skipped only when `os.lstat` reports it absent, which is narrower
    than "`stat` raised". The two differ for an entry that is there but cannot be
    resolved or read: `stat` follows a symlink, so a dangling one raises although
    the entry exists, and an inaccessible file raises `PermissionError`. Dropping
    those would let a write the installer made go unseen, since such a path is
    absent from the before-snapshot because it did not yet exist and absent from
    the after-snapshot because it was skipped. So only `FileNotFoundError` from
    `os.lstat` is treated as absent; every other failure, from either call,
    propagates.

    Scoping the tolerance to that one condition — rather than to an exception class
    that merely signals it — is what makes the property hold: nothing skippable can
    hide an installer write, because a path the installer deletes stays absent, so
    its key is missing here while still present in the snapshot this one is
    compared against, and the comparison still fails.

    The tolerance is the secondary layer and it is a trade, not free: re-checking
    after the fact cannot distinguish "exists but unresolvable" from a transient
    that flaps back into existence, so a tight create/remove loop would still fail
    here. `_git_init` turning off background maintenance is what removes that at
    source.
    """
    snapshot: dict = {}
    for path in (root, *root.rglob("*")):
        try:
            stat = path.stat()
            content = path.read_bytes() if path.is_file() else None
        except OSError:
            try:
                os.lstat(path)
            except FileNotFoundError:
                continue
            raise
        snapshot[path.relative_to(root).as_posix()] = (
            stat.st_mode, stat.st_mtime_ns, content,
        )
    return snapshot


def _shell(repo: Path, framework: Path, *, dry_run: bool = False):
    assert BASH is not None, "Git Bash/bash is required for shell installer regression tests"
    return subprocess.run(
        [BASH, (framework / "scripts/install-hooks.sh").relative_to(REPO_ROOT).as_posix(),
         "--target", repo.relative_to(REPO_ROOT).as_posix(),
         "--repository-id", REPOSITORY_ID, "--no-verify", *(["--dry-run"] if dry_run else [])],
        cwd=REPO_ROOT, text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False, timeout=60,
        env={**os.environ, "AI_GOVERNANCE_PYTHON": Path(sys.executable).as_posix(),
             "PYTHONIOENCODING": "utf-8"},
    )


def _seed_consumer_files(repo: Path, *, identity_present: bool) -> None:
    _write(repo / ".github/copilot-instructions.md", b"# Consumer rules\n")
    _write(repo / ".github/hooks/ai-governance-lifecycle.py", b"# consumer lifecycle\n")
    if identity_present:
        _write(repo / IDENTITY_CONFIG_REL, json.dumps({
            "schema": IDENTITY_CONFIG_SCHEMA,
            "repository_identities": ["example.invalid/existing"],
        }).encode())
        _write(repo / ".git/hooks/ai-governance-framework-root", b"/existing/framework\n")


@pytest.mark.parametrize("hook_name", HOOK_NAMES)
@pytest.mark.parametrize("identity_present", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_shell_refuses_marked_custom_hook_before_any_write(
    consumer: Path, framework: Path, hook_name: str, identity_present: bool, dry_run: bool,
) -> None:
    _seed_consumer_files(consumer, identity_present=identity_present)
    for name in HOOK_NAMES:
        # The other unmanaged hook must not even be backed up before refusal.
        payload = NEW_HOOK + b"echo consumer customization\n" if name == hook_name else b"# unmanaged\n"
        _write(consumer / ".git/hooks" / name, payload)
    before = _snapshot(consumer)

    result = _shell(consumer, framework, dry_run=dry_run)

    assert result.returncode != 0, result.stdout
    assert "refusing overwrite" in result.stdout
    assert "安裝完成" not in result.stdout
    assert _snapshot(consumer) == before


@pytest.mark.parametrize("hook_name", HOOK_NAMES)
def test_python_refuses_marked_custom_hook_before_identity_write(
    consumer: Path, framework: Path, hook_name: str,
) -> None:
    _write(consumer / ".git/hooks" / hook_name, NEW_HOOK + b"echo consumer customization\n")
    before = _snapshot(consumer)

    result = install_governance_hooks(
        consumer, framework, repository_identities=[REPOSITORY_ID],
    )

    assert not result.ok
    assert any("refusing overwrite" in error for error in result.errors)
    assert result.changed_files == result.backups == []
    assert _snapshot(consumer) == before


def _declare_composition(repo: Path) -> None:
    for relative in composed_hook.FINGERPRINTS:
        _write(repo / relative, (COMPOSITION_FIXTURES / Path(relative).name).read_bytes())
    _write(repo / composed_hook.GATE, b"# test-only consumer gate\nexit 0\n")
    _commit(repo)


def _composed_hook(version: int) -> bytes:
    # Literal expected insertion from the declared consumer wiring.
    return (
        f"#!/usr/bin/env bash\n# AI Governance Framework\n# version {version}\n".encode()
        + (COMPOSITION_FIXTURES / "pre-push.memory-quality.fragment.sh").read_bytes()
        + b"# Fail-closed structured memory freshness gate.\nexit 0\n"
    )


def test_snapshot_skips_a_path_that_vanishes_before_stat(tmp_path, monkeypatch) -> None:
    """The witnessed CI failure: rglob enumerated a git lock file that stat could not find."""
    (tmp_path / "kept").write_bytes(b"payload")
    real_rglob = Path.rglob

    def rglob_with_ghost(self, *args, **kwargs):
        yield from real_rglob(self, *args, **kwargs)
        yield self / ".git/objects/maintenance.lock"

    monkeypatch.setattr(Path, "rglob", rglob_with_ghost)

    snapshot = _snapshot(tmp_path)

    assert "kept" in snapshot
    assert ".git/objects/maintenance.lock" not in snapshot


def test_snapshot_surfaces_an_entry_that_exists_but_cannot_be_stated(
    tmp_path, monkeypatch,
) -> None:
    """A dangling symlink or locked file is still an entry, so it must not be skipped.

    Skipping it would hide an installer write: absent from the before-snapshot because
    it did not exist, absent from the after-snapshot because it was skipped. Stubbed
    rather than built from a real symlink, which needs a privilege CI may not have.
    """
    (tmp_path / "kept").write_bytes(b"payload")
    unresolvable = tmp_path / "dangling"
    unresolvable.write_bytes(b"stands in for a dangling symlink")
    real_stat = Path.stat

    def stat_failing_for_the_unresolvable_entry(self, **kwargs):
        if self == unresolvable:
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real_stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_failing_for_the_unresolvable_entry)

    with pytest.raises(FileNotFoundError) as excinfo:
        _snapshot(tmp_path)

    assert excinfo.value.filename == str(unresolvable)


def test_snapshot_surfaces_an_entry_whose_lstat_also_fails(tmp_path, monkeypatch) -> None:
    """`lstat` failing is not the same as the entry being absent.

    An unreadable parent directory, a path over the Windows length limit, or a file
    pending delete can fail both `stat` and `lstat` while the entry is still there.
    Treating any `lstat` failure as absent would drop it, which is the same way an
    installer write goes unseen. Only `FileNotFoundError` may be skipped, and this
    pins the width of that handler, which no other test here reaches.
    """
    (tmp_path / "kept").write_bytes(b"payload")
    inaccessible = tmp_path / "inaccessible"
    inaccessible.write_bytes(b"stands in for an unreadable entry")
    real_stat = Path.stat
    real_lstat = os.lstat

    def stat_denied_for_the_inaccessible_entry(self, **kwargs):
        if self == inaccessible:
            raise PermissionError(13, "Permission denied", str(self))
        return real_stat(self, **kwargs)

    def lstat_denied_for_the_inaccessible_entry(path, **kwargs):
        if str(path) == str(inaccessible):
            raise PermissionError(13, "Permission denied", str(path))
        return real_lstat(path, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_denied_for_the_inaccessible_entry)
    monkeypatch.setattr(os, "lstat", lstat_denied_for_the_inaccessible_entry)

    with pytest.raises(PermissionError) as excinfo:
        _snapshot(tmp_path)

    assert excinfo.value.filename == str(inaccessible)


def test_snapshot_still_detects_a_removed_file(tmp_path) -> None:
    """Skipping a vanished path must not blind the snapshot to a real deletion."""
    victim = tmp_path / "victim"
    victim.write_bytes(b"payload")
    before = _snapshot(tmp_path)

    victim.unlink()

    assert _snapshot(tmp_path) != before


def test_fixture_repository_disables_background_maintenance(consumer: Path) -> None:
    """Without this the fixture races against git's own maintenance lock."""
    for key, expected in (("maintenance.auto", "false"), ("gc.auto", "0")):
        result = subprocess.run(
            ["git", "-C", str(consumer), "config", "--get", key],
            check=True, capture_output=True, text=True,
        )
        assert result.stdout.strip() == expected


@pytest.mark.parametrize("declared", [False, True])
def test_shell_refuses_unexpected_composition_before_any_write(
    consumer: Path, framework: Path, declared: bool,
) -> None:
    if declared:
        _declare_composition(consumer)
    _seed_consumer_files(consumer, identity_present=True)
    _write(consumer / ".git/hooks/pre-commit", b"# unmanaged\n")
    _write(consumer / ".git/hooks/pre-push", _composed_hook(2) + b"echo unknown\n")
    before = _snapshot(consumer)

    result = _shell(consumer, framework)

    assert result.returncode != 0, result.stdout
    assert "refusing overwrite" in result.stdout
    assert _snapshot(consumer) == before


def test_shell_backs_up_both_unmanaged_hooks(consumer: Path, framework: Path) -> None:
    for name in HOOK_NAMES:
        _write(consumer / ".git/hooks" / name, f"# custom {name}\n".encode())

    result = _shell(consumer, framework)

    assert result.returncode == 0, result.stdout
    for name in HOOK_NAMES:
        assert (consumer / ".git/hooks" / name).read_bytes() == NEW_HOOK
        backups = list((consumer / ".git/hooks").glob(f"{name}.bak.*"))
        assert len(backups) == 1
        assert backups[0].read_bytes() == f"# custom {name}\n".encode()
    assert REPOSITORY_ID in json.loads((consumer / IDENTITY_CONFIG_REL).read_bytes())["repository_identities"]


def test_shell_reports_minimum_git_version(consumer, framework, tmp_path, monkeypatch):
    bash_env = tmp_path / "old-git.sh"
    _write(bash_env, b'''git() {
    if [[ "$*" == "rev-parse --local-env-vars" ]]; then
        printf 'GIT_DIR\\n'
    else
        printf '%s\\n' --path-format=absolute .git/hooks
    fi
}
''')
    monkeypatch.setenv("BASH_ENV", bash_env.as_posix())
    result = _shell(consumer, framework, dry_run=True)
    assert result.returncode == 1, result.stdout
    assert "需要 Git ≥ 2.31" in result.stdout


@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.parametrize("crlf", [False, True])
def test_shell_upgrades_only_exact_standard_hooks(
    consumer: Path, framework: Path, prior: bool, crlf: bool,
) -> None:
    payload = OLD_HOOK if prior else NEW_HOOK
    if crlf:
        payload = payload.replace(b"\n", b"\r\n")
    for name in HOOK_NAMES:
        _write(consumer / ".git/hooks" / name, payload)

    result = _shell(consumer, framework)

    assert result.returncode == 0, result.stdout
    for name in HOOK_NAMES:
        hook = consumer / ".git/hooks" / name
        assert hook.read_bytes() == NEW_HOOK
        if os.name != "nt":
            assert hook.stat().st_mode & 0o111 == 0o111
    assert not list((consumer / ".git/hooks").glob("*.bak.*"))
    assert (consumer / ".git/hooks/ai-governance-framework-root").read_text().strip() == framework.as_posix()


def test_shell_upgrades_declared_composition(consumer: Path, framework: Path) -> None:
    _declare_composition(consumer)
    _write(consumer / ".git/hooks/pre-push", _composed_hook(1))

    result = _shell(consumer, framework)

    assert result.returncode == 0, result.stdout
    assert (consumer / ".git/hooks/pre-push").read_bytes() == _composed_hook(2)
    assert not list((consumer / ".git/hooks").glob("*.bak.*"))


@pytest.mark.parametrize("state", ["empty", "unmanaged", "standard", "prior", "declared"])
def test_shell_dry_run_never_mutates_files(
    consumer: Path, framework: Path, state: str,
) -> None:
    if state == "declared":
        _declare_composition(consumer)
        _write(consumer / ".git/hooks/pre-push", _composed_hook(1))
    elif state != "empty":
        payload = {"unmanaged": b"# custom\n", "standard": NEW_HOOK, "prior": OLD_HOOK}[state]
        for name in HOOK_NAMES:
            _write(consumer / ".git/hooks" / name, payload)
    _seed_consumer_files(consumer, identity_present=state != "empty")
    before = _snapshot(consumer)
    framework_before = _snapshot(framework)

    result = _shell(consumer, framework, dry_run=True)

    assert result.returncode == 0, result.stdout
    assert "[dry-run]" in result.stdout
    assert _snapshot(consumer) == before
    assert _snapshot(framework) == framework_before
