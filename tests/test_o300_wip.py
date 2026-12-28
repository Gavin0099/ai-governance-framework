"""F26: controller inventory -> GitHub + Run State -> actual dispatch boundary."""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pytest

from governance_tools import orchestrator_dispatch as dispatch, plan_current_state as current
from governance_tools import orchestrator_delivery as delivery, orchestrator_status as status
from governance_tools.codex_stop_controller import Delivery, StopController
from governance_tools.orchestrator_status import advance
from tests.test_orchestrator_batch_status import make_packet
from tests.test_orchestrator_delivery import make_plan, product
from tests.test_orchestrator_dispatch import _packet, _route, worktree
from tests.test_plan_current_state import plan, taipei_plan


NOW = datetime(2026, 12, 14, 3, tzinfo=timezone.utc)
CONSUMER = "Gavin0099/Bookstore-Scraper"
PR = dict(number=7, state="OPEN", isDraft=False, headRefOid="a" * 40)
REQUEST = current.O300(start="O300-new", qualified_by="Owner #334, defect A, prerequisites checked",
                       complete_at=NOW.isoformat(), consumers=(CONSUMER,))


@pytest.fixture
def sources(plan, monkeypatch, plan_policy):
    text = plan.read_text(encoding="utf-8").replace("- [>] Live", "- [ ] Waiting")
    text += "\n### WIP 條件（Owner 核准，已啟用）\n- 計數範圍：Gavin0099/ai-governance-framework, Gavin0099/Bookstore-Scraper；依據 2026-12-14 Owner 裁決；複查 2026-12-28。\n"
    plan.write_text(text, encoding="utf-8")
    rows = {current.FRAMEWORK: [], CONSUMER.lower(): []}

    def runner(args, *, timeout):
        assert args[:3] == ["gh", "pr", "list"] and timeout > 0
        value = rows[args[args.index("--repo") + 1]]
        if isinstance(value, Exception):
            raise value
        return json.dumps(value)

    class Clock(datetime):
        instant = NOW

        @classmethod
        def now(cls, tz):
            return cls.instant

    plan_policy(plan)
    monkeypatch.setattr(current, "datetime", Clock)
    monkeypatch.setattr(current.t0, "_runner", runner)
    return rows


def run(packet, request, authorized=True):
    def dispatch_route(*_):
        return {"status": "COMPLETED", "evidence_ref": "fixture"}

    return advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                   authorize=lambda *_: authorized, dispatch=dispatch_route, o300=request)


def test_zero_needs_qualified_task_and_original_route_authority(sources, tmp_path):
    packet = make_packet(tmp_path / "new", "O300-new")
    assert run(packet, None)["wip"]["global"] == "UNKNOWN"
    assert run(packet, replace(REQUEST, qualified_by=None))["status"] == "HOLD"
    assert run(packet, replace(REQUEST, start="another"))["status"] == "HOLD"
    assert not run(packet, REQUEST, False)["advance"]["attempts"]
    result = run(packet, REQUEST)
    assert result["wip"]["global"] == 0
    assert [r["status"] for r in result["advance"]["routes"]] == ["COMPLETED"] * 2


def test_one_allows_next_qualified_candidate(sources, tmp_path):
    sources[CONSUMER.lower()] = [PR]
    result = run(make_packet(tmp_path / "new", "O300-new"), REQUEST)
    assert result["wip"]["global"] == 1
    assert result["advance"]["attempts"]


@pytest.mark.parametrize("exact, before_model, ready", [
    pytest.param(True, lambda: True, True, id="exact-packet"),
    pytest.param(False, lambda: True, False, id="different-packet"),
    pytest.param(True, None, False, id="missing-callback"),
    pytest.param(True, True, False, id="noncallable-callback"),
])
def test_stop_delivery_requires_exact_finish_admission(product, monkeypatch, exact, before_model, ready):
    root, worktree, head = product
    plan = make_plan(product)
    packet = Path(plan["task_packet"])
    task = "counter-improvement"
    other = packet.with_name("other-packet.md")
    other.write_bytes(packet.read_bytes())
    admission = current.O300(finish=task, units=(f"{task}={packet if exact else other}",),
                             qualified_by="approved fixture")
    monkeypatch.setattr(current.O300, "observe", lambda *_args, **_kwargs: {"global": "UNKNOWN"})
    monkeypatch.setattr(status, "_governed_worktree", lambda _: True)
    monkeypatch.setattr(delivery, "request_patch", lambda **_: {
        "status": "HOLD", "reason": "fixture stopped before a model launch",
    })
    check = Delivery(packet, plan["packet_sha256"], head, worktree, "counter.txt",
                     "test_counter.py", "gpt-6.1-terra", before_model=before_model, admission=admission)
    if not callable(before_model):
        request = root / "request"
        request.with_suffix(".progress-0").touch()
        monkeypatch.setattr(status, "inspect_inventory", lambda _: [(task, "READY", None)])
        controller = StopController(root, "main-thread", request, {task: check}, lambda: True,
                                    expires_at=float("inf"), goal_active=lambda: False, require_progress=True)
        assert controller.stop(dict(hook_event_name="Stop", cwd=str(root), session_id="main-thread",
                                    turn_id="turn", stop_hook_active=False)) == {}
        assert not request.with_name("request-0").exists()
    assert check.ready(root, task, "main-thread") is ready
    if ready:
        result = check.run(root, lambda: True)
        assert result["wip"]["decision"] == "finish"
        assert result["advance"]["attempts"][0]["stage"] == "implement"


def test_taipei_morning_start_requires_capacity_and_authority(sources, taipei_plan, tmp_path):
    # 07:30 on the PLAN date. The inventory is exactly five minutes old.
    current.datetime.instant = datetime(2026, 12, 14, 23, 30, tzinfo=timezone.utc)
    request = replace(REQUEST, complete_at="2026-12-14T23:25:00+00:00")
    packet = make_packet(tmp_path / "new", "O300-new")
    sources[CONSUMER.lower()] = [PR]
    assert run(packet, replace(request, qualified_by=None))["status"] == "HOLD"
    assert not run(packet, request, False)["advance"]["attempts"]
    result = run(packet, request)
    assert result["wip"]["global"] == 1
    assert result["advance"]["attempts"]


@pytest.mark.parametrize("complete_at,prs,count,reason", [
    ("2026-12-14T23:30:00+00:00", [PR], 2, ""),
    ("2026-12-14T23:30:00+00:00", ConnectionError(), "UNKNOWN", "ConnectionError"),
    ("2026-12-14T23:24:59+00:00", [], "UNKNOWN", "missing or stale complete inventory"),
])
def test_taipei_morning_hold_still_allows_exact_finish(
        sources, taipei_plan, tmp_path, complete_at, prs, count, reason):
    current.datetime.instant = datetime(2026, 12, 14, 23, 30, tzinfo=timezone.utc)
    sources[current.FRAMEWORK] = prs
    active = make_packet(tmp_path / "active", "O300-old")
    request = replace(REQUEST, complete_at=complete_at, units=(f"O300-old={active}",))
    held = run(make_packet(tmp_path / "new", "O300-new"), request)
    assert held["status"] == "HOLD" and held["wip"]["global"] == count
    assert held["wip"]["reason"] == reason
    finish = replace(request, start=None, finish="O300-old")
    assert run(active, finish)["advance"]["attempts"]


@pytest.mark.parametrize("instant,reason", [
    ("2026-12-13T07:30:00+08:00", "future PLAN date"),
    ("2026-12-14T07:30:00+08:00", "future PLAN date"),
    ("2026-12-23T07:30:00+08:00", "PLAN STALE"),
    ("2026-12-30T07:30:00+08:00", "PLAN CRITICAL"),
])
def test_invalid_plan_day_blocks_start_with_free_capacity(sources, taipei_plan, instant, reason, plan):
    utc = datetime.fromisoformat(instant).astimezone(timezone.utc)
    request = replace(REQUEST, complete_at=utc.isoformat())
    result = request.admit("O300-new", None, now=utc, plan=plan)
    assert not result["allowed"] and result["global"] == "UNKNOWN"
    assert result["reason"] == reason


@pytest.mark.parametrize("offline", [False, True])
def test_full_or_unknown_only_exact_active_packet_can_finish(sources, tmp_path, offline):
    packet = make_packet(tmp_path / "active", "O300-old")
    other = make_packet(tmp_path / "other", "O300-old")
    request = replace(REQUEST, units=(f"O300-old={packet}",))
    sources[current.FRAMEWORK] = ConnectionError() if offline else [PR]
    new = make_packet(tmp_path / "new", "O300-new")
    state = new.parent / "run-state.md"
    before = state.read_bytes()
    held = run(new, request)
    assert held["status"] == "HOLD" and state.read_bytes() == before
    assert held["wip"]["global"] == ("UNKNOWN" if offline else 2)
    finish = replace(request, start=None, finish="O300-old")
    assert run(other, finish)["status"] == "HOLD"
    assert run(new, finish)["status"] == "HOLD"
    assert run(packet, replace(finish, units=("O300-old",)))["status"] == "HOLD"
    assert not run(packet, finish, False)["advance"]["attempts"]
    assert run(packet, finish)["advance"]["attempts"]


def test_draft_transition_and_equal_heads_in_two_repos_do_not_free_capacity(sources, plan):
    sources[current.FRAMEWORK] = [PR]
    sources[CONSUMER.lower()] = [PR]
    for draft in (False, True):
        sources[current.FRAMEWORK] = [dict(PR, isDraft=draft)]
        result = REQUEST.admit("O300-new", None, plan=plan)
        assert result["global"] == 2 and result["allowed"] is False


def test_unpublished_active_candidates_count_even_without_packet_or_after_worker_completion(sources, tmp_path, plan):
    packet = make_packet(tmp_path / "existing", "other", [("build", "COMPLETED"), ("verify", "COMPLETED")])
    request = replace(REQUEST, units=("local", f"other={packet}"))
    assert request.observe(plan=plan)["global"] == 2
    assert not request.admit("O300-new", None, plan=plan)["allowed"]


def test_one_global_identity_across_sessions_and_consumer_pr(sources, tmp_path, plan):
    packet = make_packet(tmp_path / "work", "one")
    sources[CONSUMER.lower()] = [PR]
    link = ("one", CONSUMER + "#7", PR["headRefOid"])
    request = replace(REQUEST, units=(f"one={packet}",) * 2, links=(link,))
    assert request.observe(plan=plan)["global"] == 1
    assert request.admit("O300-new", None, plan=plan)["allowed"]
    sources[current.FRAMEWORK] = [PR]
    assert request.observe(plan=plan)["global"] == 2
    sources[CONSUMER.lower()] = [dict(PR, headRefOid="b" * 40)]
    assert request.observe(plan=plan)["global"] == "UNKNOWN"


def test_one_explicit_candidate_published_across_repos_counts_once(sources, plan):
    sources[current.FRAMEWORK] = [PR]
    sources[CONSUMER.lower()] = [dict(PR, headRefOid="b" * 40, isDraft=True)]
    framework = ("same", current.FRAMEWORK + "#7", "a" * 40)
    consumer = ("same", CONSUMER + "#7", "b" * 40)
    request = replace(REQUEST, units=("same", "same"), links=(framework, consumer))
    assert request.observe(plan=plan)["global"] == 1
    assert request.admit("O300-new", None, plan=plan)["allowed"]
    assert replace(request, links=(framework, consumer, consumer)).observe(plan=plan)["global"] == 1
    sources[current.FRAMEWORK].append(dict(PR, number=8))
    assert request.observe(plan=plan)["global"] == 2
    extra = ("same", current.FRAMEWORK + "#8", "a" * 40)
    assert replace(request, links=(*request.links, extra)).observe(plan=plan)["global"] == "UNKNOWN"
    conflict = ("another", current.FRAMEWORK + "#7", "a" * 40)
    bad = replace(request, units=("same", "another"), links=(*request.links, conflict))
    assert bad.observe(plan=plan)["global"] == "UNKNOWN"


@pytest.mark.parametrize("changes", [
    {"consumers": ("other/Bookstore-Scraper",)},
    {"units": ("missing=not-present.md",)}, {"complete_at": None},
    {"complete_at": "2026-12-14T02:54:59Z"}, {"complete_at": "2026-12-14T03:01:00Z"},
    {"complete_at": "invalid"}, {"units": ("a=x", "a=y")},
])
def test_incomplete_inventory_never_grants_start(sources, changes, plan):
    result = replace(REQUEST, **changes).admit("O300-new", None, plan=plan)
    assert result["global"] == "UNKNOWN" and not result["allowed"] and result["reason"]


def test_unreconciled_plan_and_failed_consumer_never_mean_zero(sources, plan):
    sources[CONSUMER.lower()] = TimeoutError()
    assert not REQUEST.admit("O300-new", None, plan=plan)["allowed"]
    sources[CONSUMER.lower()] = []
    plan.write_text(plan.read_text(encoding="utf-8").replace("[ ] Waiting", "[>] local"), encoding="utf-8")
    assert REQUEST.observe(plan=plan)["global"] == "UNKNOWN"
    assert replace(REQUEST, units=("local",)).observe(plan=plan)["global"] == 1


def test_only_current_owner_parking_with_reason_and_review_excludes_linked_work(sources, plan):
    sources[current.FRAMEWORK] = [dict(PR, labels=["parked"], isDraft=True)]
    link = ("old", current.FRAMEWORK + "#7", PR["headRefOid"])
    request = replace(REQUEST, units=("old", "pending"), links=(link,))
    assert request.observe(plan=plan)["global"] == 2
    for ref, reason, review in [("", "waiting", "2026-12-20T00:00Z"),
                                ("Owner #334", "", "2026-12-20T00:00Z"),
                                ("Owner #334", "waiting", "2026-12-01T00:00Z")]:
        held = replace(request, parked=(("old", ref, reason, review),))
        assert not held.admit("O300-new", None, plan=plan)["allowed"]
    parked = replace(request, parked=(("old", "Owner decision 7", "waiting", "2026-12-20T00:00Z"),))
    assert parked.observe(plan=plan)["global"] == 1
    assert parked.admit("O300-new", None, plan=plan)["allowed"]
    assert not replace(parked, start="old").admit("old", None, plan=plan)["allowed"]


def test_dispatch_cli_checks_capacity_before_reservation(worktree, sources, capsys):
    root, head = worktree
    packet, digest = _packet(root, [_route("check")])
    args = ["--repo-root", str(root), "--expected-head", head, "--task-packet", str(packet),
            "--approved-packet-sha256", digest, "--o300-start", "cfi-fixture",
            "--qualified-by", "Owner scope A", "--consumer", CONSUMER, "--complete-at", NOW.isoformat()]
    assert dispatch.main(args + ["--unit", "a", "--unit", "b"]) == 2
    assert json.loads(capsys.readouterr().out)["wip"]["global"] == 2
    assert not list(packet.parent.glob("dispatch-*"))
    assert dispatch.main(args + ["--unit", "a"]) == 0
    assert json.loads(capsys.readouterr().out)["advance"]["routes"][0]["status"] == "COMPLETED"


def test_delivery_cli_holds_before_patch_or_worker_when_consumer_is_missing(product, sources, capsys):
    root, candidate, head = product
    packet = make_plan(product)
    assert dispatch.main([
        "--repo-root", str(root), "--expected-head", head, "--task-packet", str(packet["task_packet"]),
        "--approved-packet-sha256", packet["packet_sha256"], "--delivery-worktree", str(candidate),
        "--allow-path", "counter.txt", "--approved-profile", "gpt-6.1-terra", "--test-file", "test_counter.py",
        "--o300-start", "counter-improvement", "--complete-at", NOW.isoformat(), "--qualified-by", "Owner scope B",
        "--consumer", "other/repository",
    ]) == 2
    assert json.loads(capsys.readouterr().out)["wip"]["global"] == "UNKNOWN"
    assert (candidate / "counter.txt").read_bytes() == b"1\n"
    assert not list(Path(packet["task_packet"]).parent.glob("dispatch-*"))
