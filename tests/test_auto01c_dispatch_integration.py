"""Declared target binding at the existing admission/dispatch boundary."""
from dataclasses import replace
import hashlib
import json

import pytest

from governance_tools import orchestrator_dispatch as cli, orchestrator_status as status, plan_current_state as current
from tests.test_auto01b_admission_scope import repository, scope_plan, remote
from tests.test_auto01b_ready_shadow import check_response, ready, row
from tests.test_o300_wip import NOW, PR, REQUEST
from tests.test_orchestrator_batch_status import make_packet
from tests.test_plan_current_state import plan


def packet(tmp_path, target=None, task="generic"):
    path = make_packet(tmp_path, task)
    if target is not None:
        text = path.read_text(encoding="utf-8")
        text = text.replace("## identity\n", f"## identity\n- target_repository: {target}\n")
        path.write_text(text, encoding="utf-8")
    return path


def invoke(path, root=None, request=None):
    calls = []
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
