"""A route the dispatcher would refuse is refused before any worker starts (#499).

A Packet whose reviewer asked for an unregistered effort used to pay for the
implementation and the tests first, and then HOLD at the review.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from governance_tools import orchestrator_delivery as delivery, orchestrator_dispatch
from governance_tools.orchestrator_packet import materialize_packet
from governance_tools.orchestrator_status import _json_block, _section
from tests.test_orchestrator_delivery import advance, product, route  # noqa: F401  (product is a fixture)
from tests.test_orchestrator_patch_format_retry import MALFORMED, _run


def packet(product, edit=None, repair=False):
    root, _, head = product
    rows = [route("implement", "implement_patch", "implementer", ["counter.txt"]),
            route("test", "test_candidate", "tester", [], ("implement", "implementer")),
            route("review", "review_candidate", "reviewer", [], ("test", "tester"))]
    if repair:
        rows += [route("repair", "implement_patch", "implementer", ["counter.txt"], ("review", "reviewer"),
                       repair_for="review"),
                 route("retest", "test_candidate", "tester", [], ("repair", "implementer"), repair_for="review"),
                 route("rereview", "review_candidate", "reviewer", [], ("retest", "tester"), repair_for="review")]
    if edit:
        edit({row["stage"]: row for row in rows})
    return materialize_packet(
        repo_root=root, output_dir=root / "memory" / "cfi-delivery", task_id="counter-improvement",
        requirement="Increase the product counter.", done="A verified increase has an independent review.",
        routes=rows, controller_thread_id="main-thread", controller_invocation_id="main-invocation",
        allowed_paths=("counter.txt",), allowed_profiles=("gpt-6.1-terra",), expected_head=head)


@pytest.fixture
def workers(monkeypatch):
    calls = []

    def called(**kwargs):
        calls.append(kwargs)
        raise AssertionError("a worker was started")

    monkeypatch.setattr(delivery, "request_patch", called)
    monkeypatch.setattr(delivery, "review_patch", called)
    monkeypatch.setattr(delivery, "_run_t0", called)
    return calls


def effort(stage, value):
    def edit(rows):
        rows[stage]["candidates"][0]["effort"] = value
    return edit


def refused(product, plan, workers, *words, **kwargs):
    state = Path(plan["run_state"])
    before = state.read_bytes()
    with pytest.raises(ValueError) as error:
        advance(product, plan, **kwargs)
    for word in words:
        assert word in str(error.value)
    assert workers == [] and state.read_bytes() == before
    assert not list(state.parent.glob("dispatch-*.json"))
    assert (product[1] / "counter.txt").read_bytes() == b"1\n"


@pytest.mark.parametrize("stage", ["implement", "review"])
@pytest.mark.parametrize("value", ["high", None])
def test_an_unregistered_effort_starts_no_worker(product, workers, stage, value):
    refused(product, packet(product, effort(stage, value)), workers, stage, "gpt-6.1-terra", str(value))


@pytest.mark.parametrize("stage", ["repair", "rereview"])
def test_an_authorized_repair_lane_is_checked_too(product, workers, stage):
    refused(product, packet(product, effort(stage, "high"), repair=True), workers, stage, allow_repair=True)


def test_the_command_line_reports_failure(product, workers, capsys):
    plan = packet(product, effort("review", "high"))
    root, worktree, head = product
    with pytest.raises(SystemExit) as stop:
        orchestrator_dispatch.main([
            "--task-packet", plan["task_packet"], "--repo-root", str(root), "--delivery-worktree", str(worktree),
            "--approved-packet-sha256", plan["packet_sha256"], "--expected-head", head,
            "--approved-profile", "gpt-6.1-terra", "--allow-path", "counter.txt", "--test-file", "test_counter.py"])
    assert stop.value.code == 2 and "review" in capsys.readouterr().err
    assert workers == []


def test_an_unavailable_candidate_does_not_block_a_registered_one(product, monkeypatch):
    def edit(rows):
        first = rows["review"]["candidates"][0]
        rows["review"]["candidates"] = [{**first, "id": "first", "effort": "high", "available": False},
                                        {**first, "id": "second"}]

    plan = packet(product, edit)
    monkeypatch.setattr("tests.test_orchestrator_patch_format_retry.make_plan", lambda _: plan)
    from tests.test_orchestrator_delivery import patch
    result, stages, calls, reviews = _run(product, monkeypatch, [patch(1, 2)])
    assert stages["review"]["status"] == "COMPLETED" and len(calls) == len(reviews) == 1


def test_a_packet_without_budget_keeps_its_ordinary_hold(product, monkeypatch):
    plan = packet(product, lambda rows: rows["review"].update(budget_remaining=0))
    monkeypatch.setattr("tests.test_orchestrator_patch_format_retry.make_plan", lambda _: plan)
    from tests.test_orchestrator_delivery import patch
    _, stages, calls, reviews = _run(product, monkeypatch, [patch(1, 2)])
    assert stages["test"]["status"] == "COMPLETED" and stages["review"]["status"] == "HOLD"
    assert len(calls) == 1 and reviews == []


def test_a_started_packet_is_left_to_the_scheduler(product, monkeypatch):
    plan = packet(product)
    monkeypatch.setattr("tests.test_orchestrator_patch_format_retry.make_plan", lambda _: plan)
    _, stages, calls, reviews = _run(product, monkeypatch, [MALFORMED])
    assert stages["implement"]["status"] != "COMPLETED" and reviews == []
    monkeypatch.setattr(delivery, "select_route", lambda *args, **kwargs: {"decision": "HOLD"})
    started = len(calls)
    again = {row["stage"]: row for row in advance(product, plan)["advance"]["routes"]}
    assert again["implement"]["status"] == stages["implement"]["status"]
    assert len(calls) == started and reviews == []


def test_a_repair_route_without_task_text_does_not_block_the_primary_lane(product, monkeypatch):
    plan = packet(product, lambda rows: rows["repair"].pop("task"), repair=True)
    monkeypatch.setattr("tests.test_orchestrator_patch_format_retry.make_plan", lambda _: plan)
    monkeypatch.setattr("tests.test_orchestrator_patch_format_retry.advance",
                        lambda *args: advance(*args, allow_repair=True))
    from tests.test_orchestrator_delivery import patch
    _, stages, calls, reviews = _run(product, monkeypatch, [patch(1, 2)])
    assert stages["review"]["status"] == "COMPLETED" and len(calls) == len(reviews) == 1


def test_a_run_state_with_recorded_dispatches_is_not_fresh(product, monkeypatch):
    plan = packet(product, effort("review", "high"))
    monkeypatch.setattr("tests.test_orchestrator_patch_format_retry.make_plan", lambda _: plan)
    path = Path(plan["run_state"])
    state = _json_block(_section(path, "routing observations"))
    main, now = state["main"], state["main"]["started_at"]
    link = {"dispatch_id": "earlier", "parent_id": main["thread_id"]}
    entry = {**link, "stage": "review", "role": "reviewer", "thread_id": "child", "started_at": now,
             "ack": {**link, "thread_id": "child", "observed_at": now, "evidence_ref": "dispatch-tool"}}
    text = path.read_text(encoding="utf-8")
    assert text.count('"dispatches": []') == 1
    path.write_text(text.replace('"dispatches": []', '"dispatches": [' + json.dumps(entry) + "]"),
                    encoding="utf-8", newline="\n")
    from tests.test_orchestrator_delivery import patch
    _, stages, calls, reviews = _run(product, monkeypatch, [patch(1, 2)])
    assert stages["implement"]["status"] == "COMPLETED" and len(calls) == 1 and reviews == []


@pytest.mark.parametrize("stage", ["implement", "review"])
def test_a_primary_route_without_task_text_starts_no_worker(product, workers, stage):
    refused(product, packet(product, lambda rows: rows[stage].pop("task")), workers, stage,
            "task text is missing")


@pytest.mark.parametrize("stage", ["implement", "review"])
def test_the_compiler_rejects_empty_task_text(product, stage):
    with pytest.raises(ValueError):
        packet(product, lambda rows: rows[stage].update(task=""))


def test_a_refused_test_route_is_not_blamed_on_missing_task_text(product, workers):
    def edit(rows):
        rows["test"].pop("task", None)
        rows["test"]["provider"] = rows["test"]["candidates"][0]["provider"] = "anthropic"
    plan = packet(product, edit)
    refused(product, plan, workers, "test", "anthropic")
    with pytest.raises(ValueError) as error:
        advance(product, plan)
    assert "task text" not in str(error.value)


@pytest.mark.parametrize("stage", ["implement", "review"])
def test_a_primary_route_for_another_provider_starts_no_worker(product, workers, stage):
    def edit(rows):
        rows[stage]["provider"] = rows[stage]["candidates"][0]["provider"] = "anthropic"
    refused(product, packet(product, edit), workers, stage, "anthropic")
