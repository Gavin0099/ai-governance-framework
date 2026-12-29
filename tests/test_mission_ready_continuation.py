"""Exercise a second approved packet after a local hold on the bound Stop stream."""
import json
from pathlib import Path
from time import time

import pytest

from governance_tools import codex_stop_controller as stop, orchestrator_status, plan_current_state
from governance_tools.orchestrator_packet import materialize_packet
from tests.test_dispatch_support import _CODEX_PROFILE, _prepare_foreground_worker
from tests.test_dispatch_support_mission import _packet
from tests.test_orchestrator_delivery import product, route
from tests.test_orchestrator_native_work import worker


@pytest.mark.parametrize("boundary", ["continue", "accepted", "revoked", "completed_turn", "no_fresh_progress", "limit"])
def test_stop_rechecks_remaining_inventory_before_stopping(product, worker, monkeypatch, boundary):
    repo, tree, head = product
    calls = _prepare_foreground_worker(worker, monkeypatch)
    monkeypatch.setattr(orchestrator_status, "_governed_worktree", lambda _: True)
    monkeypatch.setattr(plan_current_state.O300, "observe", lambda *_a, **_kw: {"global": "UNKNOWN"})
    monkeypatch.setattr(stop.ownership, "_consumer_worktree_root", lambda value: value.resolve())
    first, peer = "held-slice", "counter-improvement"
    if boundary == "accepted":
        from tests.test_orchestrator_packet import _route
        blocked = materialize_packet(
            repo_root=repo, output_dir=repo / "memory" / first, task_id=first,
            requirement="Confirm this checkout.", done="Approved HEAD is verified.",
            routes=[_route("check", "tester", "verify_git_head", "T0")],
            controller_thread_id="main-thread", controller_invocation_id="main-invocation",
            allowed_paths=(), allowed_profiles=("deterministic",), expected_head=head,
        )
    else:
        blocked = _blocked_packet(repo, first, head)
    approved = _packet(product, "limited")

    debits = []

    def delivery(task, entry):
        packet = Path(entry["task_packet"])
        admission = plan_current_state.O300(finish=task, units=(f"{task}={packet}",), qualified_by="fixture")
        if boundary == "accepted" and task == first:
            return stop.ActiveCheck(packet, entry["packet_sha256"], head, admission)

        def before_model():
            debits.append(task)
            return task == peer

        return stop.Delivery(packet, entry["packet_sha256"], head, tree, "counter.txt", "test_counter.py",
                             _CODEX_PROFILE, before_model, admission)

    active = True
    controller = stop.StopController(
        repo, "main-thread", repo / "request",
        {first: delivery(first, blocked), peer: delivery(peer, approved)}, lambda: active,
        limit=1 if boundary == "limit" else 2, expires_at=time() + 300,
        goal_active=lambda: False, require_progress=True,
    )
    event = {"hook_event_name": "Stop", "cwd": str(repo), "session_id": "main-thread", "turn_id": "turn"}

    def item(kind, name):
        return controller.handle_event({
            "type": "item.completed", "turn_id": "turn", "session_id": "main-thread",
            "item": {"type": kind, "id": name},
        })

    item("agent_message", "initial")
    assert controller.stop(dict(event, stop_hook_active=False))["decision"] == "block"
    result = item("hook_prompt", "claim-first")
    attempt = result["advance"]["attempts"][0]
    if boundary == "accepted":
        assert attempt["status"] == "COMPLETED" and not debits
        assert (repo / "request-0.done").read_text() == "claim-first"
    else:
        receipt = json.loads((repo / attempt["evidence_ref"]).read_text(encoding="utf-8"))
        assert receipt["reason"] == "model budget unavailable"
        assert debits == [first] and not calls
        assert (repo / "request-0.held").read_text() == "claim-first"
    active = boundary != "revoked"
    if boundary == "completed_turn":
        controller.handle_event({"type": "turn.completed"})
    item("agent_message", "initial" if boundary == "no_fresh_progress" else "next")
    decision = controller.stop(dict(event, stop_hook_active=True))
    if boundary not in {"continue", "accepted"}:
        assert not decision and not calls and debits == [first]
        return
    assert decision["decision"] == "block"
    assert json.loads((repo / "request-1").read_text())[-1] == peer
    assert item("hook_prompt", "claim-first") is None
    result = item("hook_prompt", "claim-second")
    assert debits == ([peer] if boundary == "accepted" else [first, peer]) and len(calls) == 1
    assert "Controller-provided work steps" in calls[0][1]
    assert result["advance"]["attempts"]
    assert not controller.stop(dict(event, stop_hook_active=True))



def _blocked_packet(repo, first, head):
    return materialize_packet(
        repo_root=repo, output_dir=repo / "memory" / first, task_id=first,
        requirement="Check an independently authorized change.", done="The change is reviewed.",
        routes=[route("implement", "implement_patch", "implementer", ["counter.txt"]),
                route("test", "test_candidate", "tester", [], ("implement", "implementer")),
                route("review", "review_candidate", "reviewer", [], ("test", "tester"))],
        controller_thread_id="main-thread", controller_invocation_id="main-invocation",
        allowed_paths=("counter.txt",), allowed_profiles=(_CODEX_PROFILE,), expected_head=head,
    )
