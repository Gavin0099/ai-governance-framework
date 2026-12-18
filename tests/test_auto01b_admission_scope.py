"""Owner-declared WIP scope and admission at the dispatch boundary."""
from dataclasses import replace
import hashlib
import json
import subprocess

import pytest

from governance_tools import orchestrator_status as status, plan_current_state as current
from tests.test_o300_wip import CONSUMER, NOW, PR, REQUEST
from tests.test_orchestrator_batch_status import make_packet
from tests.test_plan_current_state import plan


FRAMEWORK = current.FRAMEWORK.casefold()
HEADER = "### WIP 條件（Owner 核准，已啟用）\n"


def declaration(repos, review="2026-12-28"):
    return f"- 計數範圍：{repos}；依據 2026-12-14 Owner 裁決；複查 {review}。\n"


@pytest.fixture
def scope_plan(plan):
    plan.write_text(plan.read_text(encoding="utf-8").replace("- [>] Live", "- [ ] Waiting") + "\n" + HEADER + declaration(current.FRAMEWORK), encoding="utf-8")
    return plan


def observe(path, request=None, rows=None, now=NOW):
    queries = []
    rows = rows or {}
    def runner(args, *, timeout):
        repo = args[args.index("--repo") + 1].casefold()
        queries.append(repo)
        return json.dumps(rows.get(repo, []))
    request = request or replace(REQUEST, consumers=(), complete_at=now.isoformat())
    return request.admit("O300-new", None, now=now, runner=runner, plan=path), queries


def test_framework_only_does_not_query_bookstore(scope_plan):
    result, queries = observe(scope_plan, rows={CONSUMER.casefold(): [dict(PR, number=i, isDraft=True) for i in range(1, 11)]})
    assert queries == [FRAMEWORK]
    assert result["global"] == 0 and result["allowed"] and result["scope"] == [FRAMEWORK]


def test_two_repositories_and_review_date(scope_plan):
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(declaration(current.FRAMEWORK), declaration(current.FRAMEWORK + ", " + CONSUMER, "2026-12-13")), encoding="utf-8")
    result, queries = observe(scope_plan, rows={CONSUMER.casefold(): [PR]})
    assert queries == [FRAMEWORK, CONSUMER.casefold()]
    assert result["global"] == 1 and result["allowed"] and result["scope_review_due"] is True


@pytest.mark.parametrize("line", ["", declaration(current.FRAMEWORK) * 2,
                                  declaration("bad"),
                                  declaration(current.FRAMEWORK + ", " + current.FRAMEWORK),
                                  declaration(current.FRAMEWORK, "2026-02-30")])
def test_bad_scope_holds_before_any_reservation(scope_plan, tmp_path, monkeypatch, line):
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(declaration(current.FRAMEWORK), line), encoding="utf-8")
    monkeypatch.setattr(current.t0, "_runner", lambda args, timeout: "[]")
    packet = make_packet(tmp_path / "candidate", "O300-new")
    state = packet.parent / "run-state.md"
    before = state.read_bytes()
    calls = []
    request = replace(REQUEST, consumers=(), complete_at=NOW.isoformat())
    real_observe = current.O300.observe
    monkeypatch.setattr(current.O300, "observe", lambda self, **kw: real_observe(self, now=NOW, plan=scope_plan))
    result = status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                            authorize=lambda *_: True, dispatch=lambda *a: calls.append(a), o300=request)
    assert result["status"] == "HOLD" and not calls and state.read_bytes() == before
    assert result["wip"]["global"] == "UNKNOWN"
    assert result["wip"]["reason"] == "missing or invalid WIP scope declaration"


def test_owner_scope_without_the_framework_is_honoured(scope_plan):
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
        declaration(current.FRAMEWORK), declaration(CONSUMER)), encoding="utf-8")
    result, queries = observe(scope_plan, rows={FRAMEWORK: [PR, dict(PR, number=8)], CONSUMER.casefold(): [PR]})
    assert queries == [CONSUMER.casefold()]
    assert result["scope"] == [CONSUMER.casefold()] and result["global"] == 1 and result["allowed"]
    result, _ = observe(scope_plan, replace(REQUEST, consumers=(CONSUMER,), complete_at=NOW.isoformat()))
    assert result["global"] == 0
    assert result["reason"] == ""


def test_conflicting_consumer_and_outside_link(scope_plan):
    result, _ = observe(scope_plan, replace(REQUEST, consumers=(CONSUMER,)))
    assert result["reason"] == "consumer list conflicts with declared WIP scope"
    request = replace(REQUEST, consumers=(), units=("old",), links=(("old", CONSUMER + "#7", PR["headRefOid"]),))
    result, _ = observe(scope_plan, request)
    assert result["reason"] == "conflicting or stale candidate/PR link"


@pytest.fixture
def repository(tmp_path, scope_plan, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    read_scope = current.wip_scope
    monkeypatch.setattr(current, "wip_scope", lambda _: read_scope(scope_plan))
    return root


def run_advance(tmp_path, root, o300=None):
    packet = make_packet(tmp_path / "packet", "generic")
    state = packet.parent / "run-state.md"
    before = state.read_bytes()
    calls = []
    def dispatch(*args):
        calls.append(args)
        return {"status": "COMPLETED", "evidence_ref": "fixture"}
    result = status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                            authorize=lambda *_: True, dispatch=dispatch,
                            authority_binding={"worktree": str(root)}, o300=o300)
    return result, calls, before, state.read_bytes()


@pytest.mark.parametrize("url", ["https://github.com/Gavin0099/ai-governance-framework.git",
                                "git@github.com:Gavin0099/ai-governance-framework.git"])
def test_governed_origin_requires_inventory(repository, tmp_path, url):
    subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", url], check=True)
    result, calls, before, after = run_advance(tmp_path, repository)
    assert result["status"] == "HOLD" and not calls and before == after
    assert result["wip"]["reason"] == "missing WIP admission inventory for governed repository"


def test_governed_origin_with_capacity_dispatches(repository, tmp_path, monkeypatch):
    subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", "https://github.com/Gavin0099/ai-governance-framework"], check=True)
    monkeypatch.setattr(current, "_plan", lambda path, now: ({}, [], {"freshness": "FRESH"}, ""))
    monkeypatch.setattr(current.t0, "_runner", lambda args, timeout: "[]")
    class Clock(current.datetime):
        @classmethod
        def now(cls, tz):
            return NOW
    monkeypatch.setattr(current, "datetime", Clock)
    request = replace(REQUEST, start="generic", consumers=())
    result, calls, _, _ = run_advance(tmp_path, repository, request)
    assert result["wip"]["allowed"] and calls


@pytest.mark.parametrize("url,held", [(None, False), ("https://github.com/other/repo.git", False), ("https://example.com/repo", True)])
def test_other_or_missing_origin(repository, tmp_path, url, held):
    if url:
        subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", url], check=True)
    result, calls, before, after = run_advance(tmp_path, repository)
    assert bool(calls) is not held
    if held:
        assert result["status"] == "HOLD" and before == after


def test_inherited_git_dir_cannot_redirect_identity(repository, tmp_path, monkeypatch):
    subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", "git@github.com:Gavin0099/ai-governance-framework.git"], check=True)
    other = tmp_path / "other"
    subprocess.run(["git", "init", str(other)], check=True, capture_output=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    result, calls, before, after = run_advance(tmp_path, repository)
    assert result["status"] == "HOLD" and not calls and before == after


@pytest.mark.parametrize("now,review,due", [
    # 01:00 on 2026-12-14 in Taipei is still 2026-12-13 in UTC.
    ("2026-12-13T17:00:00+00:00", "2026-12-13", True),
    ("2026-12-13T17:00:00+00:00", "2026-12-14", False),
    ("2026-12-13T15:59:59+00:00", "2026-12-13", False),
])
def test_review_due_uses_the_project_calendar_day(scope_plan, now, review, due):
    config = scope_plan.parent / ".governance"
    config.mkdir()
    (config / "plan-utc-offset").write_text("+08:00\n", encoding="utf-8")
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
        declaration(current.FRAMEWORK), declaration(current.FRAMEWORK, review)), encoding="utf-8")
    instant = current.datetime.fromisoformat(now)
    result, _ = observe(scope_plan, now=instant)
    assert result["scope"] == [FRAMEWORK] and result["scope_review_due"] is due


def test_unverifiable_worktree_identity_holds(repository, tmp_path):
    # Not a repository: git fails for a reason other than a missing remote.
    plain = tmp_path / "plain"
    plain.mkdir()
    result, calls, before, after = run_advance(tmp_path, plain)
    assert result["status"] == "HOLD" and not calls and before == after


def test_unreadable_scope_holds_any_worktree_with_a_remote(repository, tmp_path, monkeypatch):
    subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", "https://github.com/other/repo.git"], check=True)
    def broken(_):
        raise ValueError("missing or invalid WIP scope declaration")
    monkeypatch.setattr(current, "wip_scope", broken)
    result, calls, before, after = run_advance(tmp_path, repository)
    assert result["status"] == "HOLD" and not calls and before == after



def remote(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.mark.parametrize("setup,held", [
    # Case and the .git suffix do not matter.
    ([("remote", "add", "origin", "https://GitHub.com/GAVIN0099/AI-Governance-Framework")], True),
    # Unparseable forms are held, never treated as outside the scope.
    ([("remote", "add", "origin", "https://github.com/Gavin0099/ai-governance-framework/")], True),
    ([("remote", "add", "origin", "ssh://git@github.com/Gavin0099/ai-governance-framework.git")], True),
    ([("remote", "add", "origin", "E:/somewhere/local-clone")], True),
    # The governed repository under another remote name, next to an outside origin.
    ([("remote", "add", "origin", "https://github.com/other/repo.git"),
      ("remote", "add", "upstream", "https://github.com/Gavin0099/ai-governance-framework.git")], True),
    # An outside fetch URL whose push URL is governed.
    ([("remote", "add", "origin", "https://github.com/other/repo.git"),
      ("remote", "set-url", "--push", "origin", "git@github.com:Gavin0099/ai-governance-framework.git")], True),
    # insteadOf rewriting in either direction.
    ([("remote", "add", "origin", "https://github.com/other/repo.git"),
      ("config", "url.https://github.com/Gavin0099/ai-governance-framework.git.insteadOf", "https://github.com/other/repo.git")], True),
    ([("remote", "add", "origin", "https://github.com/Gavin0099/ai-governance-framework.git"),
      ("config", "url.https://github.com/other/repo.git.insteadOf", "https://github.com/Gavin0099/ai-governance-framework.git")], True),
    # Only the effective fetch URL is governed (explicit outside push URL).
    ([("remote", "add", "origin", "https://github.com/other/repo.git"),
      ("remote", "set-url", "--push", "origin", "https://github.com/other/another.git"),
      ("config", "url.https://github.com/Gavin0099/ai-governance-framework.git.insteadOf", "https://github.com/other/repo.git")], True),
    # Only the effective push URL is governed (pushInsteadOf).
    ([("remote", "add", "origin", "https://github.com/other/repo.git"),
      ("config", "url.https://github.com/Gavin0099/ai-governance-framework.git.pushInsteadOf", "https://github.com/other/repo.git")], True),
    # Truly outside the scope.
    ([("remote", "add", "origin", "https://github.com/other/repo.git"),
      ("remote", "add", "upstream", "git@github.com:other/another.git")], False),
])
def test_every_remote_and_url_form_counts(repository, tmp_path, setup, held):
    for args in setup:
        remote(repository, *args)
    result, calls, before, after = run_advance(tmp_path, repository)
    assert (result.get("status") == "HOLD" and not calls and before == after) is held
    assert bool(calls) is not held


@pytest.mark.parametrize("remotes", [(), (("remote", "add", "origin", "https://github.com/other/repo.git"),)])
def test_framework_content_is_governed_whatever_its_remotes(repository, tmp_path, remotes):
    for marker in ("governance/SYSTEM_PROMPT.md", "governance_tools/plan_current_state.py"):
        (repository / marker).parent.mkdir(parents=True, exist_ok=True)
        (repository / marker).write_text("marker\n", encoding="utf-8")
    for args in remotes:
        remote(repository, *args)
    result, calls, before, after = run_advance(tmp_path, repository)
    assert result["status"] == "HOLD" and not calls and before == after


def test_framework_content_outside_a_scope_without_the_framework(repository, tmp_path, scope_plan):
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
        declaration(current.FRAMEWORK), declaration(CONSUMER)), encoding="utf-8")
    for marker in ("governance/SYSTEM_PROMPT.md", "governance_tools/plan_current_state.py"):
        (repository / marker).parent.mkdir(parents=True, exist_ok=True)
        (repository / marker).write_text("marker\n", encoding="utf-8")
    result, calls, _, _ = run_advance(tmp_path, repository)
    assert calls
