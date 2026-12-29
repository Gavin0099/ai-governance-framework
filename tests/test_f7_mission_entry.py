"""The product request expresses intent. Only current controller authority grants scope."""
import json

import pytest

from tests.test_f7_adoption import product, a

UPDATE = "幫我更新最新版 AGF，導入所有適用功能"
STATUS = "檢查這個 Repo 的 AGF 狀態"


def test_request_from_subdirectory_uses_live_scope_once_and_rechecks(product, monkeypatch, capsys):
    root, _, calls = product
    nested = root / "sub directory"
    nested.mkdir()
    monkeypatch.chdir(nested)
    checks = []

    def authority(identity, revision, platform, capability):
        assert identity["root"] == str(root)
        checks.append((platform, capability))
        return platform == "claude" and capability in {"tool_hooks", "failure_hooks"}

    assert a.f7.main(["--request", UPDATE + "。", "--format", "json"], runtime_authority=authority) == 0
    body = json.loads(capsys.readouterr().out)
    assert calls == ["dry_run", "apply"]
    assert body["goal_source"] == "controller"
    assert body["report"]["inventory"]["configured"] == 2
    assert len(checks) > len(set(checks)) == body["report"]["inventory"]["supported"]
    assert a.f7.main(["--request", STATUS, "--format", "json"]) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed["status"] == "local_only" and not observed["write_targets"]
    assert observed["report"]["inventory"]["authorized"] == 0
    assert calls == ["dry_run", "apply"]


@pytest.mark.parametrize("arguments", [
    ["--request", STATUS, "--apply"], ["--request", STATUS, "--init-missing"],
    ["--request", UPDATE, "--target-ref", "old"], ["--request", UPDATE, "--status"],
    ["--request", UPDATE + " 然後刪除"], ["--request", STATUS, "--request", UPDATE],
    ["--request", UPDATE, "--codex-hook-trust"],
])
def test_ambiguous_or_conflicting_request_never_writes(product, arguments):
    repo, _, calls = product
    with pytest.raises(SystemExit) as error:
        a.f7.main(["--repo", str(repo), *arguments])
    assert error.value.code == 2 and not calls and not (repo / "AGENTS.md").exists()


def test_one_sentence_does_not_issue_an_optional_grant(product, capsys):
    repo, _, calls = product
    rc = a.f7.main(["--repo", str(repo), "--request", UPDATE, "--format", "json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 1 and body["status"] == "incomplete"
    assert not body["write_targets"] and not (repo / ".claude").exists()
    assert body["goal_source"] == "none" and body["authorization_note"]
    assert calls == ["dry_run", "apply"]



@pytest.mark.parametrize("platform,missing", [
    ("claude", "claude_worktree_cleanup"), ("claude", "memory_delivery"),
    ("codex", "failure_hooks"), ("copilot", "memory_delivery"),
])
def test_independent_runtime_targets_survive_a_specific_host_gap(product, monkeypatch, capsys, platform, missing):
    repo, _, _ = product
    versions = {"claude": "2.1.335", "codex": "0.180.0", "copilot": "1.0.16"}

    def probe(host, **options):
        return {"version": versions.get(host), "events": ["PreToolUse", "PostToolUse"] if host == "codex" else None}

    monkeypatch.setattr(a.infra, "probe_host", probe)

    def scoped(identity, revision, host, cap):
        return host == platform and cap in {missing, "tool_hooks"}

    argv = ["--repo", str(repo), "--request", UPDATE, "--codex-schema", "--format", "json"]
    assert a.f7.main(argv, runtime_authority=scoped) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "incomplete"
    assert result["write_targets"] == {platform: ["tool_hooks"]}
    row = result["configuration"]["platforms"][platform]
    assert row["configured"] == ["tool_hooks"] and row["missing"] == [missing]
    assert missing in row["deferred_targets"]
    inventory = result["report"]["inventory"]
    assert inventory["authorized"] == 2 and inventory["configured"] == 1 and inventory["gaps"] == 1
    snap = a._snapshot(repo, a._scope(repo, repo / ".git/hooks"))
    assert a.f7.main(argv, runtime_authority=scoped) == 1
    second = json.loads(capsys.readouterr().out)
    assert second["write_targets"] == {} and not second["changed"]
    assert snap == a._snapshot(repo, a._scope(repo, repo / ".git/hooks"))


def test_runtime_subset_never_bypasses_global_disable_or_foreign_configuration(product, capsys):
    repo, _, _ = product
    settings = repo / ".claude/settings.json"
    settings.parent.mkdir()
    for foreign in (b'{"disableAllHooks":true}', b'{"hooks":'):
        settings.write_bytes(foreign)
        assert a.f7.main(["--repo", str(repo), "--request", UPDATE, "--format", "json"],
                         runtime_authority=lambda i, r, h, c: h == "claude") == 1
        result = json.loads(capsys.readouterr().out)
        assert not result["write_targets"] and settings.read_bytes() == foreign


def test_real_cli_scope_can_defer_only_a_missing_prerequisite(product, capsys, tmp_path):
    import hashlib
    repo, _, _ = product
    base = ["--repo", str(repo), "--format", "json"]
    direct = ["--authorize", "claude:tool_hooks,claude_worktree_cleanup"]
    assert a.f7.main(base + ["--adopt-all"] + direct) == 0
    assert not json.loads(capsys.readouterr().out)["preview"]["planned_files"]
    assert a.f7.main(base + ["--adopt-all", "--independent-targets"] + direct) == 0
    data = capsys.readouterr().out.encode()
    preview = tmp_path / "approved.json"
    preview.write_bytes(data)
    assert json.loads(data)["preview"]["planned_files"] and not (repo / ".claude").exists()
    handoff = ["--approved-preview", str(preview), "--approved-preview-sha256", hashlib.sha256(data).hexdigest()]
    assert a.f7.main(base + ["--request", UPDATE] + handoff) == 1
    body = json.loads(capsys.readouterr().out)
    assert body["goal_source"] == "approved_preview" and body["status"] == "incomplete"
    assert body["write_targets"] == {"claude": ["tool_hooks"]}
    assert body["configuration"]["platforms"]["claude"]["missing"] == ["claude_worktree_cleanup"]


@pytest.mark.parametrize("argv", [["--request", UPDATE], ["--status"], ["--adopt-all", "--init-missing",
                          "--authorize", "claude:tool_hooks"]])
def test_independent_mode_cannot_supply_authority(product, argv):
    with pytest.raises(SystemExit):
        a.f7.main(argv + ["--independent-targets"])
    assert not product[2]


def test_revocation_during_platform_application_prevents_later_writes(product, capsys, monkeypatch):
    repo, _, _ = product
    writes = []
    original = a.infra._install_harness

    def install(*args, **kwargs):
        result = original(*args, **kwargs)
        writes.append(args[1])
        return result

    monkeypatch.setattr(a.infra, "_install_harness", install)
    def live(identity, revision, host, capability):
        return not writes and host in {"claude", "antigravity"} and capability == "tool_hooks"

    assert a.f7.main(["--repo", str(repo), "--request", UPDATE, "--format", "json"],
                     runtime_authority=live) == 1
    body = json.loads(capsys.readouterr().out)
    assert len(writes) == 1
    assert "Runtime authorization changed" in json.dumps(body)
