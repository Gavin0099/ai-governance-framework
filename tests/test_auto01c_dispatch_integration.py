"""Declared target binding at the existing admission/dispatch boundary."""
from dataclasses import replace
import hashlib
import json
import subprocess

import pytest

from governance_tools import orchestrator_dispatch as cli, orchestrator_status as status, plan_current_state as current
from tests.test_auto01b_admission_scope import repository, scope_plan, remote
from tests.test_auto01b_ready_shadow import check_response, ready, row
from tests.test_o300_wip import NOW, PR, REQUEST
from tests.test_orchestrator_batch_status import make_packet
from tests.test_plan_current_state import plan


def packet(tmp_path, target=None, task="generic", *, declaration=None):
    path = make_packet(tmp_path, task)
    if target is not None:
        declaration = f"- target_repository: {target}"
    if declaration is not None:
        text = path.read_text(encoding="utf-8")
        text = text.replace("## identity\n", f"## identity\n{declaration}\n")
        path.write_text(text, encoding="utf-8")
    return path


def invoke(path, root=None, request=None, *, calls=None):
    calls = [] if calls is None else calls
    def dispatch(*args):
        calls.append(args)
        return {"status": "COMPLETED", "evidence_ref": "fixture"}
    state = path.parent / "run-state.md"
    before = state.read_bytes()
    result = status.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            authorize=lambda *_: True, dispatch=dispatch,
                            authority_binding=None if root is None else {"worktree": str(root)}, o300=request)
    return result, calls, before == state.read_bytes()


@pytest.fixture
def admission(scope_plan, monkeypatch):
    read_scope = current.wip_scope
    monkeypatch.setattr(current, "wip_scope", lambda _: read_scope(scope_plan))
    read_plan = current._plan
    monkeypatch.setattr(current, "_plan", lambda _, now: read_plan(scope_plan, now))
    class Clock(current.datetime):
        @classmethod
        def now(cls, tz):
            return NOW
    monkeypatch.setattr(current, "datetime", Clock)
    monkeypatch.setattr(current.t0, "_runner", lambda *a, **kw: "[]")
    return replace(REQUEST, start="generic", consumers=())


def test_in_scope_without_worktree_requires_inventory(tmp_path, admission):
    result, calls, unchanged = invoke(packet(tmp_path / "p", current.FRAMEWORK))
    assert result["status"] == "HOLD" and "missing WIP admission inventory" in result["wip"]["reason"]
    assert not calls and unchanged


def test_matching_worktree_dispatches_and_reports_admission(tmp_path, repository, admission):
    remote(repository, "remote", "add", "origin", "https://github.com/" + current.FRAMEWORK + ".git")
    result, calls, _ = invoke(packet(tmp_path / "p", current.FRAMEWORK.upper()), repository, admission)
    assert calls and result["wip"]["allowed"] and result["wip"]["scope"] == [current.FRAMEWORK.casefold()]
    assert "shadow" in result["wip"] and result["advance"]["attempts"]


@pytest.mark.parametrize("remote_url", [None, "https://github.com/other/repo.git"])
def test_mismatch_holds_without_state_change(tmp_path, repository, admission, remote_url):
    if remote_url:
        remote(repository, "remote", "add", "origin", remote_url)
    result, calls, unchanged = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    assert result["status"] == "HOLD" and result["reason"] == "worktree does not match declared target repository"
    assert not calls and unchanged


def test_framework_content_matches_without_remote(tmp_path, repository, admission):
    for marker in status._FRAMEWORK_MARKERS:
        path = repository / marker
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("marker", encoding="utf-8")
    result, calls, _ = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    assert calls and result["wip"]["allowed"]


def test_outside_target_uses_existing_inference(tmp_path, repository, admission):
    remote(repository, "remote", "add", "origin", "https://github.com/other/repo.git")
    result, calls, _ = invoke(packet(tmp_path / "p", "other/repo"), repository)
    assert calls and "wip" not in result


@pytest.mark.parametrize("target", ["bad", "owner/repo/extra", "", "owner/repo name"])
def test_invalid_target_rejected_before_dispatch(tmp_path, admission, target):
    path = packet(tmp_path / "p", target)
    before = (path.parent / "run-state.md").read_bytes()
    with pytest.raises(ValueError, match="target_repository"):
        invoke(path)
    assert (path.parent / "run-state.md").read_bytes() == before


@pytest.mark.parametrize("field", ["-  target_repository:", "  - target_repository:",
                                   "* target_repository:", "- TARGET_REPOSITORY:",
                                   "\t* \tTarget_Repository :"])
@pytest.mark.parametrize("with_inventory", [False, True])
def test_target_field_variants_preserve_declared_admission(tmp_path, admission, field, with_inventory):
    path = packet(tmp_path / "p", declaration=f"{field} {current.FRAMEWORK}")
    result, calls, unchanged = invoke(path, request=admission if with_inventory else None)
    if with_inventory:
        assert status._packet(path.read_text(encoding="utf-8"))[1]["target_repository"] == current.FRAMEWORK
        assert len(calls) == 2 and result["wip"]["allowed"]
        assert {route["status"] for route in result["advance"]["routes"]} == {"COMPLETED"}
    else:
        assert result["status"] == "HOLD" and "missing WIP admission inventory" in result["wip"]["reason"]
        assert not calls and unchanged


@pytest.mark.parametrize("declaration", [
    f"- target_repository {current.FRAMEWORK}",
    f"- target_repository={current.FRAMEWORK}",
    f"target_repository: {current.FRAMEWORK}",
    f"+ target_repository: {current.FRAMEWORK}",
    f"- `target_repository`: {current.FRAMEWORK}",
    "  * TARGET_REPOSITORY:",
    "* target_repository: https://github.com/owner/repo",
    f"- target_repository: {current.FRAMEWORK}\n  * TARGET_REPOSITORY: {current.FRAMEWORK}",
])
def test_malformed_target_declaration_cannot_fall_back_to_inference(tmp_path, admission, declaration):
    path = packet(tmp_path / "p", declaration=declaration)
    before = (path.parent / "run-state.md").read_bytes()
    calls = []
    with pytest.raises(ValueError, match="target_repository"):
        invoke(path, calls=calls)
    assert not calls and (path.parent / "run-state.md").read_bytes() == before


@pytest.mark.parametrize("url", [
    "https://github.com/Gavin0099/ai-governance-framework.git",
    "git@github.com:Gavin0099/ai-governance-framework.git",
    "ssh://git@github.com/Gavin0099/ai-governance-framework",
    "ssh://git@github.com/Gavin0099/ai-governance-framework.git",
    "ssh://git@github.com/Gavin0099/ai-governance-framework/",
    "ssh://git@github.com/Gavin0099/ai-governance-framework.git/",
    "ssh://git@github.com:22/Gavin0099/ai-governance-framework.git",
    "ssh://git@GitHub.com:443/GAVIN0099/AI-GOVERNANCE-FRAMEWORK.git/",
])
def test_github_remote_forms_match_declared_target(tmp_path, repository, admission, url):
    remote(repository, "remote", "add", "origin", url)
    result, calls, _ = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    assert len(calls) == 2 and result["wip"]["allowed"]
    assert {route["status"] for route in result["advance"]["routes"]} == {"COMPLETED"}


@pytest.mark.parametrize("url", [
    "ssh://git@github.com.evil/Gavin0099/ai-governance-framework.git",
    "ssh://git@notgithub.com/Gavin0099/ai-governance-framework.git",
    "ssh://git@github.com@evil.com/Gavin0099/ai-governance-framework.git",
    "ssh://git@github.com:bad/Gavin0099/ai-governance-framework.git",
    "ssh://git@github.com/other/ai-governance-framework.git",
    "ssh://git@github.com/Gavin0099/other.git",
    "ssh://git@github.com/Gavin0099/ai-governance-framework/extra",
    "ssh://git@github.com/Gavin0099/ai-governance-framework.git?extra",
])
def test_invalid_or_different_ssh_identity_holds(tmp_path, repository, admission, url):
    remote(repository, "remote", "add", "origin", url)
    result, calls, unchanged = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    assert result["status"] == "HOLD" and result["reason"] == "worktree does not match declared target repository"
    assert not calls and unchanged


@pytest.mark.parametrize("broken_name", ["a-broken", "z-broken"])
@pytest.mark.parametrize("fetch_failure", [False, True])
def test_push_only_remote_does_not_hide_framework_content(tmp_path, repository, admission, monkeypatch,
                                                        broken_name, fetch_failure):
    for marker in status._FRAMEWORK_MARKERS:
        path = repository / marker
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("marker", encoding="utf-8")
    remote(repository, "remote", "add", "origin", "https://github.com/" + current.FRAMEWORK + ".git")
    remote(repository, "config", f"remote.{broken_name}.pushurl", "https://github.com/" + current.FRAMEWORK + ".git")
    run = status.subprocess.run
    def missing_fetch(args, **kwargs):
        if fetch_failure and args[3:5] == ["remote", "get-url"] and args[-1] == broken_name and "--push" not in args:
            return subprocess.CompletedProcess(args, 128, "", "no fetch URL")
        return run(args, **kwargs)
    monkeypatch.setattr(status.subprocess, "run", missing_fetch)
    result, calls, _ = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    assert len(calls) == 2 and result["wip"]["allowed"]
    assert {route["status"] for route in result["advance"]["routes"]} == {"COMPLETED"}


@pytest.mark.parametrize("marker_count", [0, 1, 2])
def test_unreadable_remote_is_not_matching_evidence(tmp_path, repository, admission, monkeypatch, marker_count):
    for marker in status._FRAMEWORK_MARKERS[:marker_count]:
        path = repository / marker
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("marker", encoding="utf-8")
    remote(repository, "config", "remote.broken.pushurl", "https://github.com/" + current.FRAMEWORK + ".git")
    run = status.subprocess.run
    def unreadable(args, **kwargs):
        if args[3:5] == ["config", "--get-all"]:
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[3:5] == ["remote", "get-url"]:
            # Failed command output must not become matching identity evidence.
            return subprocess.CompletedProcess(args, 128, "https://github.com/" + current.FRAMEWORK, "unreadable")
        return run(args, **kwargs)
    monkeypatch.setattr(status.subprocess, "run", unreadable)
    result, calls, unchanged = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    if marker_count == 2:
        assert len(calls) == 2 and result["wip"]["allowed"]
        assert {route["status"] for route in result["advance"]["routes"]} == {"COMPLETED"}
    else:
        assert result["status"] == "HOLD" and not calls and unchanged


@pytest.mark.parametrize("broken", [False, True])
def test_readable_conflicting_remote_overrides_framework_markers(tmp_path, repository, admission, broken):
    for marker in status._FRAMEWORK_MARKERS:
        path = repository / marker
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("marker", encoding="utf-8")
    if broken:
        remote(repository, "config", "remote.a-broken.pushurl", "https://github.com/" + current.FRAMEWORK + ".git")
    remote(repository, "remote", "add", "origin", "https://github.com/other/repo.git")
    result, calls, unchanged = invoke(packet(tmp_path / "p", current.FRAMEWORK), repository, admission)
    assert result["status"] == "HOLD" and result["reason"] == "worktree does not match declared target repository"
    assert not calls and unchanged


@pytest.mark.parametrize("url", ["ssh://git@github.com/other/repo.git", "https://github.com/" + current.FRAMEWORK + ".git"])
def test_no_target_keeps_unparseable_or_unreadable_remote_inference(tmp_path, repository, admission, url):
    if url.startswith("ssh:"):
        remote(repository, "remote", "add", "origin", url)
    else:
        remote(repository, "config", "remote.broken.pushurl", url)
    result, calls, unchanged = invoke(packet(tmp_path / "p"), repository)
    assert result["status"] == "HOLD" and not calls and unchanged


@pytest.mark.parametrize("task", ["generic", "target_repository"])
def test_no_target_mentions_are_not_declarations(tmp_path, admission, task):
    path = packet(tmp_path / "p", task=task, declaration="- purpose: target_repository binding")
    result, calls, _ = invoke(path)
    assert len(calls) == 2 and "wip" not in result
    assert {route["status"] for route in result["advance"]["routes"]} == {"COMPLETED"}


@pytest.mark.parametrize("url,held", [(None, False), ("https://github.com/Gavin0099/ai-governance-framework", True)])
def test_no_target_preserves_inference(tmp_path, repository, admission, url, held):
    if url:
        remote(repository, "remote", "add", "origin", url)
    result, calls, unchanged = invoke(packet(tmp_path / "p"), repository)
    assert bool(calls) is not held
    if held:
        assert result["status"] == "HOLD" and unchanged


def test_unreadable_scope_requires_admission_without_worktree(tmp_path, admission, monkeypatch):
    def broken(_):
        raise ValueError("unreadable scope")
    monkeypatch.setattr(current, "wip_scope", broken)
    result, calls, unchanged = invoke(packet(tmp_path / "p", "other/repo"))
    assert result["status"] == "HOLD" and not calls and unchanged


def test_live_capacity_wins_over_shadow(tmp_path, admission, monkeypatch):
    rows = [row(1), row(2)]
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps(rows)
        if args[1:3] == ["pr", "view"]:
            return json.dumps(rows[int(args[3]) - 1])
        if "/protection/required_status_checks" in args[-1]:
            return json.dumps({"contexts": ["build"]})
        response = check_response(args[-1])
        if response is not None:
            return json.dumps(response)
        number = int(args[-1].split("/")[-1])
        return json.dumps({"issue_url": f"https://api.github.com/repos/{current.FRAMEWORK.casefold()}/issues/{number}",
                           "body": f"ACCEPT for HEAD `{PR['headRefOid']}`"})
    monkeypatch.setattr(current.t0, "_runner", runner)
    request = replace(admission, ready=(ready(1), ready(2)))
    result, calls, unchanged = invoke(packet(tmp_path / "p", current.FRAMEWORK), request=request)
    assert result["status"] == "HOLD" and result["wip"]["global"] == 2
    assert result["wip"]["shadow"]["start_allowed"] and not calls and unchanged


def test_exact_active_packet_can_finish_at_capacity(tmp_path, admission, monkeypatch):
    active = packet(tmp_path / "active", current.FRAMEWORK, "active")
    monkeypatch.setattr(current.t0, "_runner", lambda *a, **kw: json.dumps([PR]))
    request = replace(admission, start=None, finish="active", units=(f"active={active}",))
    result, calls, _ = invoke(active, request=request)
    assert calls and result["wip"]["global"] == 2 and result["wip"]["decision"] == "finish"


@pytest.mark.parametrize("delivery", [False, True])
def test_cli_serializes_wip(monkeypatch, capsys, delivery):
    from governance_tools import orchestrator_delivery
    outcome = {"wip": {"allowed": True, "scope": ["owner/repo"], "shadow": {"start_allowed": True}}}
    monkeypatch.setattr(cli, "advance_codex", lambda *a, **kw: outcome)
    monkeypatch.setattr(orchestrator_delivery, "advance_delivery", lambda *a, **kw: outcome)
    args = ["--task-packet", "p", "--repo-root", ".", "--approved-packet-sha256", "x", "--expected-head", "x"]
    if delivery:
        args += ["--delivery-worktree", "."]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["wip"] == outcome["wip"]
