"""Exercise the released legacy CLI and the current CLI with real Git history."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
LEGACY = "e0d6d821"
CWP_TARGET = "c4dd2058"
# Parent of the commit that introduced the shared PreToolUse/PostToolUse adapter.
BEFORE_TOOL_ADAPTER = "1d545cccc7505f53658c932de757f22dfb0774fc"
MODULE = "ai-governance-framework"
UPSTREAM = "git@github.com:Gavin0099/ai-governance-framework.git"
LOCK = "governance/framework.lock.json"
PLATFORM = ".claude/settings.json"
GRANT = ("--authorize", "claude:tool_hooks")


def git(repo, *args, env=None):
    command = subprocess.run(
        ["git", "-C", str(repo), *args], env=env, check=False,
        capture_output=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert command.returncode == 0, (args, command.stderr, command.stdout)
    return command.stdout.strip()


@dataclass
class Consumer:
    repo: Path
    framework: Path
    legacy: str
    target: str
    env: dict

    def cli(self, *args, tool=ROOT, repo=None, controller=None):
        entry = ["-m", "governance_tools.f7_full_update"]
        if controller is not None:
            entry = ["-c", "from governance_tools.f7_full_update import main\n"
                     + controller + "\nraise SystemExit(main(runtime_authority=grant))"]
        return subprocess.run(
            [sys.executable, *entry, "--repo", str(repo or self.repo), "--format", "json", *args],
            cwd=tool, env=self.env, capture_output=True, encoding="utf-8", timeout=120,
        )

    def head(self):
        return git(self.framework, "rev-parse", "HEAD", env=self.env)

    def approval(self, preview, name="approved.json"):
        assert preview.returncode == 0, body(preview)
        path = self.repo.parent / name
        path.write_bytes(preview.stdout.encode("utf-8"))
        return ("--approved-preview", str(path), "--approved-preview-sha256",
                sha256(path.read_bytes()).hexdigest())


def body(process):
    assert process.stdout, process.stderr
    return json.loads(process.stdout)


@pytest.fixture(scope="module")
def history(tmp_path_factory):
    for ref in (LEGACY, CWP_TARGET, BEFORE_TOOL_ADAPTER):
        found = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-t", ref], capture_output=True)
        if found.returncode:
            pytest.skip(f"real legacy replay requires local framework object {ref}")
        assert found.stdout.strip() == b"commit"
    remote = tmp_path_factory.mktemp("upstream") / "framework.git"
    git(remote.parent, "init", "--bare", "--initial-branch=main", str(remote))
    git(remote, "fetch", "--no-tags", str(ROOT), "HEAD:refs/heads/main")
    git(remote, "update-ref", "refs/heads/cwp-43", CWP_TARGET)
    return remote


@pytest.fixture
def consumer(tmp_path, history, request):
    repo = tmp_path / "consumer"
    repo.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               PYTHONUTF8="1", GIT_OPTIONAL_LOCKS="0", TMPDIR=str(tmp_path),
               GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="core.longpaths", GIT_CONFIG_VALUE_0="true",
               GIT_CONFIG_KEY_1="core.autocrlf", GIT_CONFIG_VALUE_1="false")
    env.pop("PYTHONPATH", None)
    # Route the recognized SSH source through real Git upload-pack on disk.
    # Neither the legacy code nor the current code contacts a network.
    transport = "exec git upload-pack " + shlex.quote(history.as_posix())
    env.update(GIT_SSH_COMMAND="sh -c " + shlex.quote(transport) + " --",
               GIT_SSH_VARIANT="simple")
    for platform in ("CLAUDE", "CODEX", "COPILOT", "VSCODE", "ANTIGRAVITY"):
        env[platform + "_BINARY"] = str(tmp_path / "absent-host")
    if os.name == "nt":
        host = tmp_path / "claude.cmd"
        host.write_text("@echo 2.1.335\n", encoding="ascii")
    else:
        host = tmp_path / "claude"
        host.write_text("#!/bin/sh\necho 2.1.335\n", encoding="ascii")
        host.chmod(0o755)
    env["CLAUDE_BINARY"] = str(host)
    git(repo, "init", "--initial-branch=main", env=env)
    git(repo, "config", "user.name", "F-7 test", env=env)
    git(repo, "config", "user.email", "test@example.invalid", env=env)
    git(repo, "remote", "add", "origin", "https://example.invalid/fixture/consumer.git", env=env)
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add",
        str(history), MODULE, env=env)
    framework = repo / MODULE
    legacy = git(framework, "rev-parse", getattr(request, "param", LEGACY), env=env)
    target = git(framework, "rev-parse", "HEAD", env=env)
    git(framework, "checkout", "--detach", legacy, env=env)
    git(framework, "remote", "set-url", "origin", UPSTREAM, env=env)
    git(repo, "config", "-f", ".gitmodules", f"submodule.{MODULE}.url", UPSTREAM, env=env)
    lock = repo / LOCK
    lock.parent.mkdir()
    lock.write_text(json.dumps({"adopted_commit": legacy}) + "\n", encoding="utf-8")
    git(repo, "add", ".", env=env)
    git(repo, "commit", "--no-verify", "-m", "Pin released legacy framework", env=env)
    return Consumer(repo, framework, legacy, target, env)


def test_released_legacy_cli_updates_only_base(consumer):
    for flags in (("--adopt-all", "--apply"), ("--status",), ("--request", "full update")):
        rejected = consumer.cli(*flags, tool=consumer.framework)
        assert rejected.returncode == 2 and "unrecognized arguments" in rejected.stderr
    assert consumer.head() == consumer.legacy

    target = git(consumer.framework, "rev-parse", CWP_TARGET, env=consumer.env)
    legacy = consumer.cli("--apply", "--fetch-ref", "cwp-43", tool=consumer.framework)
    result = body(legacy)
    assert legacy.returncode == 0, result
    assert consumer.head() == target
    assert json.loads((consumer.repo / LOCK).read_text(encoding="utf-8"))["adopted_commit"] == target
    assert not (consumer.repo / PLATFORM).exists()
    assert not (consumer.repo / ".git/agf-adoption.json").exists()


@pytest.mark.parametrize("consumer", [LEGACY, BEFORE_TOOL_ADAPTER], indirect=True,
                         ids=["cwp-43", "target-introduces-adapter"])
def test_trusted_cli_chains_legacy_update_and_authorized_adoption(consumer):
    preview = consumer.cli("--adopt-all", *GRANT)
    plan = body(preview)
    assert plan["identity"]["revision"] == consumer.legacy
    assert plan["target"] == consumer.target
    assert plan["preview"]["platforms"]["claude"]["missing"] == ["tool_hooks"]
    assert PLATFORM in plan["preview"]["planned_files"]
    assert consumer.head() == consumer.legacy
    approval = consumer.approval(preview)

    applied = consumer.cli("--adopt-all", "--apply", *approval)
    result = body(applied)
    assert not result.get("error") and not result.get("report_error"), result
    assert consumer.head() == consumer.target
    assert json.loads((consumer.repo / LOCK).read_text(encoding="utf-8"))["adopted_commit"] == consumer.target
    assert result["configuration"]["platforms"]["claude"]["configured"] == ["tool_hooks"]
    assert result["report"]["platforms"]["claude"]["effective"] == "UNKNOWN"
    hooks = json.loads((consumer.repo / PLATFORM).read_text(encoding="utf-8"))["hooks"]
    assert {"PreToolUse", "PostToolUse"} <= hooks.keys()
    command = hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert f"{MODULE}/runtime_hooks/adapters/shared_tool_hook.py" in command.replace("\\", "/")
    assert git(consumer.repo, "diff", "--cached", "--name-only", env=consumer.env) == ""


def test_already_latest_backfills_without_pointer_or_extra_managed_diffs(consumer):
    legacy_mode = consumer.cli("--apply")
    assert legacy_mode.returncode == 0, body(legacy_mode)["errors"]
    assert not (consumer.repo / PLATFORM).exists()
    git(consumer.repo, "add", ".", env=consumer.env)
    git(consumer.repo, "-c", "core.hooksPath=.git/no-test-hooks", "commit", "-m",
        "Record completed base migration", env=consumer.env)
    pin = git(consumer.repo, "ls-files", "--stage", MODULE, env=consumer.env)
    lock = (consumer.repo / LOCK).read_bytes()
    assert consumer.head() == json.loads(lock)["adopted_commit"] == consumer.target

    preview = consumer.cli("--adopt-all", *GRANT)
    assert body(preview)["preview"]["planned_files"] == [PLATFORM]
    approval = consumer.approval(preview)
    applied = body(consumer.cli("--request", "幫我更新最新版 AGF，導入所有適用功能", *approval))
    assert applied["configuration"]["platforms"]["claude"]["configured"] == ["tool_hooks"]
    assert MODULE not in applied["changed"]
    assert applied["f7"]["stages"]["framework_pointer"] == "already_current"
    assert consumer.head() == consumer.target
    assert git(consumer.repo, "ls-files", "--stage", MODULE, env=consumer.env) == pin
    assert (consumer.repo / LOCK).read_bytes() == lock
    config = (consumer.repo / PLATFORM).read_bytes()
    diff = git(consumer.repo, "status", "--porcelain", "--untracked-files=all", env=consumer.env)
    repeat = body(consumer.cli("--adopt-all", "--apply", *GRANT))
    assert repeat["base_reused"] and repeat["changed"] == []
    assert repeat["configuration"]["platforms"]["claude"]["configured"] == ["tool_hooks"]
    assert config == (consumer.repo / PLATFORM).read_bytes()
    assert git(consumer.repo, "status", "--porcelain", "--untracked-files=all", env=consumer.env) == diff


def test_revocation_after_real_base_update_resumes_with_fresh_authority(consumer):
    checkpoint = consumer.repo / ".git/agf-adoption.json"
    authority = (
        "from pathlib import Path\n"
        "def grant(identity, target, platform, capability):\n"
        "    checkpoint = Path(identity['root']) / '.git/agf-adoption.json'\n"
        "    return not checkpoint.exists() and (platform, capability) == ('claude', 'tool_hooks')"
    )
    interrupted = body(consumer.cli("--adopt-all", "--apply", controller=authority))
    assert "authorization changed" in interrupted["error"]
    assert consumer.head() == consumer.target
    assert checkpoint.exists()
    assert not (consumer.repo / PLATFORM).exists()
    assert json.loads((consumer.repo / LOCK).read_text(encoding="utf-8"))["adopted_commit"] == consumer.target

    no_grant = body(consumer.cli("--adopt-all", "--apply"))
    assert no_grant["base_reused"] and no_grant["write_targets"] == {}
    assert not (consumer.repo / PLATFORM).exists()
    preview = consumer.cli("--adopt-all", *GRANT)
    approval = consumer.approval(preview)
    resumed = body(consumer.cli("--adopt-all", "--apply", *approval))
    assert resumed["base_reused"] and resumed["changed"] == [PLATFORM]
    assert resumed["configuration"]["platforms"]["claude"]["configured"] == ["tool_hooks"]


def test_approved_preview_rejects_drift_wrong_checkout_and_revoked_bytes(consumer):
    preview = consumer.cli("--adopt-all", *GRANT)
    approval = consumer.approval(preview)
    config = consumer.repo / PLATFORM
    config.parent.mkdir()
    config.write_text('{"env":{"FIXTURE_CUSTOM":"preserve me"}}', encoding="utf-8")
    drift = body(consumer.cli("--adopt-all", "--apply", *approval))
    assert "inputs changed since approval" in drift["error"]
    assert json.loads(config.read_text(encoding="utf-8"))["env"]["FIXTURE_CUSTOM"] == "preserve me"
    assert consumer.head() == consumer.legacy

    other = consumer.repo.parent / "other"
    git(consumer.repo.parent, "clone", "--recurse-submodules", str(consumer.repo), str(other), env=consumer.env)
    wrong = body(consumer.cli("--adopt-all", "--apply", *approval, repo=other))
    assert "scope or target changed" in wrong["error"]
    assert not (other / PLATFORM).exists()

    # A clean but manually advanced checkout is not the pin recorded by Git.
    git(consumer.framework, "checkout", "--detach", consumer.target, env=consumer.env)
    wrong_pin = body(consumer.cli("--adopt-all", "--apply", *GRANT))
    assert "match the committed gitlink" in wrong_pin["error"]
    assert json.loads((consumer.repo / LOCK).read_text(encoding="utf-8"))["adopted_commit"] == consumer.legacy
    Path(approval[1]).write_text("{}", encoding="utf-8")
    revoked = body(consumer.cli("--adopt-all", "--apply", *approval))
    assert "changed or was revoked" in revoked["error"]


def test_base_update_protects_dirty_staged_custom_and_linked_worktree(consumer):
    lock = consumer.repo / LOCK
    original = lock.read_bytes()
    lock.write_bytes(original + b"\n")
    dirty = body(consumer.cli("--adopt-all", "--apply", *GRANT))
    assert "Preserve existing managed changes" in dirty["error"]
    assert lock.read_bytes() == original + b"\n"
    lock.write_bytes(original)
    unrelated = consumer.repo / "user-work.txt"
    unrelated.write_text("keep staged", encoding="utf-8")
    git(consumer.repo, "add", unrelated.name, env=consumer.env)
    staged = body(consumer.cli("--adopt-all", "--apply", *GRANT))
    assert "staged" in staged["error"].casefold()
    assert git(consumer.repo, "diff", "--cached", "--name-only", env=consumer.env) == unrelated.name
    git(consumer.repo, "restore", "--staged", unrelated.name, env=consumer.env)

    custom = consumer.repo / ".git/hooks/pre-push"
    custom.write_bytes(b"#!/bin/sh\necho custom\n")
    blocked = body(consumer.cli("--adopt-all", "--apply", *GRANT))
    assert "unknown Git hook" in blocked["error"]
    assert custom.read_bytes() == b"#!/bin/sh\necho custom\n"
    linked = consumer.repo.parent / "linked"
    git(consumer.repo, "worktree", "add", "--detach", str(linked), env=consumer.env)
    shared = body(consumer.cli("--adopt-all", "--apply", *GRANT, repo=linked))
    assert shared["status"] == "blocked" and shared["linked"]
    assert custom.read_bytes() == b"#!/bin/sh\necho custom\n"
    assert consumer.head() == consumer.legacy
    assert not (consumer.repo / PLATFORM).exists() and not (linked / PLATFORM).exists()
