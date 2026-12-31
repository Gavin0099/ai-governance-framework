from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from governance_tools import codex_stop_controller as controller
from governance_tools import orchestrator_delivery as delivery
from governance_tools import orchestrator_status as status
from governance_tools import plan_current_state as current
from tests.test_auto02b_mission_grant import encode, facts, reference, specification
from tests.test_orchestrator_delivery import make_plan, patch, product
from tests.test_orchestrator_dispatch import _git, _route, worktree


def mission(monkeypatch, repo, *, revoked=False, expired=False, full=False):
    _git(repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: ("enabled", "fixture owner enablement"))
    monkeypatch.setattr(current.O300, "observe", lambda *_args, **_kwargs: {
        "mode": "dual", "maintenance": {"mode": "old"}, "shadow": {"start_allowed": not full},
    })
    spec = specification()
    if expired:
        spec.update(issued_at="2000-01-01T00:00:00Z", expires_at="2001-01-01T00:00:00Z")
    spec["slices"][0]["allowed_paths"] = ["counter.txt"]
    spec["models"].extend({"model": model, "capabilities": ["read"]} for model in
                         ("deterministic", "gpt-6.1-terra", "gpt-6.2-sol"))
    payload = encode(spec)
    checks = []

    def context():
        checks.append("grant")
        return {**facts(payload), "revoked": revoked, "estimated_usage": {
            name: {"tokens": cost} for name, cost in (("head/tester", 0), ("implement/implementer", 1),
                                                      ("test/tester", 0), ("review/reviewer", 1))
        }}

    return payload, context, checks


def add_grant(path, payload, *, edit=None):
    document = path.read_text(encoding="utf-8")
    _, routing = status._packet(document)
    for route in routing["routes"]:
        route.update(tools=["git"], required_capabilities=["read"])
    if edit is not None:
        edit(routing)
    section = status._section_match(document, "routing")[1]
    section_with_routes = section.replace(status._json_block_match(section)[1], json.dumps(routing) + "\n")
    identity = status._section_match(document, "identity")
    document = document[:identity.end()] + "- target_repository: owner/repo\n\n" + document[identity.end():]
    path.write_text(document.replace(section, section_with_routes) +
                    "\n## mission authorization\n\n" + reference(payload), encoding="utf-8", newline="\n")
    return sha256(path.read_bytes()).hexdigest()


def active_check(repo, head, task, payload, *, effort=None, session="controller"):
    folder = repo / "memory" / task
    folder.mkdir(parents=True)
    state = {"task_id": task, "as_of": "2025-12-04T10:10:00Z", "dispatches": [],
             "main": {"thread_id": session, "invocation_id": "mission", "started_at": "2025-12-04T10:00:00Z"}}
    (folder / "state.md").write_text("## routing observations\n\n```json\n" +
                                    json.dumps(state) + "\n```\n", encoding="utf-8")
    route = _route("head", "read_git_head")
    route["candidates"][0]["effort"] = effort
    path = folder / "packet.md"
    path.write_text(f"## identity\n\n- task_id: {task}\n\n## routing\n\n```json\n" +
                    json.dumps({"run_state": "state.md", "routes": [route]}) + "\n```\n", encoding="utf-8")
    return controller.ActiveCheck(path, add_grant(path, payload), head,
                                  current.O300(start=task, qualified_by="fixture approval"))


def launch(repo, inventory, session="controller"):
    return controller.StopController(repo, session, repo / "memory" / "private-ticket",
                                     inventory, lambda: True)


@pytest.mark.parametrize("case", [
    "active", "expired", "missing", "tampered_receipt", "repo_revoked", "revocation_unreadable",
])
def test_production_cli_verifies_completion_and_dispatches_once(worktree, monkeypatch, capsys, case):
    repo, head = worktree
    payload, context, _ = mission(monkeypatch, repo)
    first = active_check(repo, head, "one", payload)
    initial = controller.advance_codex(
        first.packet, repo_root=repo, expected_head=head, approved_packet_sha256=first.digest,
        o300=first.admission, mission_context=context, require_mission_grant=True,
        dispatch_guard=lambda: True,
    )
    attempt, = initial["advance"]["attempts"]
    assert attempt["status"] == "COMPLETED"
    if case == "tampered_receipt":
        (repo / attempt["evidence_ref"]).write_text("{}", encoding="utf-8")
    grant_payload = payload.replace(b"2099-01-01", b"2026-12-02") if case == "expired" else payload
    second = active_check(repo, head, "two", grant_payload)
    grant_facts = {**context(), "approved_grant_sha256": sha256(grant_payload).hexdigest()}
    grant_facts.pop("grant_bytes")
    manifest = repo / "memory" / "launcher.json"
    manifest.write_text(json.dumps({
        "repo": str(repo), "session": "controller", "head": head,
        "inventory": {task: {"packet": check.packet.relative_to(repo).as_posix(),
                             "sha256": check.digest, "qualified_by": "fixture approval"}
                      for task, check in (("one", first), ("two", second))},
        "mission_facts": grant_facts if case != "missing" else {},
        "grant": grant_payload.decode() if case != "missing" else None,
    }), encoding="utf-8")
    args = ["--repo", str(repo), "--launcher-context", str(manifest),
            "--context-sha256", sha256(manifest.read_bytes()).hexdigest(), "--completed-task", "one"]
    marker = repo / "memory" / "codex-mission.revoked"
    if case == "repo_revoked":
        marker.touch()
    elif case == "revocation_unreadable":
        original_lstat = Path.lstat

        def deny_marker(path):
            if path == marker:
                raise PermissionError("revocation marker access denied")
            return original_lstat(path)

        monkeypatch.setattr(Path, "lstat", deny_marker)
    if case in {"repo_revoked", "revocation_unreadable"}:
        assert grant_facts["revoked"] is False
    code = controller.main(args)
    receipt = json.loads(capsys.readouterr().out)
    assert set(receipt) == {"action", "dispatched_task_id", "stop_reason", "ticket_id"}
    if case != "active":
        assert code == 2 and receipt["action"] == "hold"
        assert receipt["dispatched_task_id"] is None and receipt["ticket_id"] is None
        assert {
            "expired": "expired", "missing": "unavailable", "tampered_receipt": "differs",
            "repo_revoked": "revoked", "revocation_unreadable": "revocation marker access denied",
        }[case] in receipt["stop_reason"]
        assert not list(second.packet.parent.glob("dispatch-*.json"))
        return
    assert code == 0 and receipt["action"] == "dispatched"
    assert receipt["dispatched_task_id"] == "two" and receipt["stop_reason"] is None
    assert receipt["ticket_id"]
    assert controller.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "action": "no_change", "dispatched_task_id": None,
        "stop_reason": "completion already consumed", "ticket_id": receipt["ticket_id"],
    }
    assert len(list(second.packet.parent.glob("dispatch-*.json"))) == 1


@pytest.mark.parametrize("args,reason", [([], "required"), (["--repo"], "expected one argument")])
def test_module_entrypoint_returns_hold_for_invalid_arguments(args, reason):
    result = subprocess.run(
        [sys.executable, "-m", "governance_tools.codex_stop_controller", *args],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 2
    receipt = json.loads(result.stdout)
    assert receipt == {
        "action": "hold", "dispatched_task_id": None, "stop_reason": receipt["stop_reason"], "ticket_id": None,
    }
    assert reason in receipt["stop_reason"]


def test_module_entrypoint_refuses_missing_trusted_context(worktree):
    repo, _ = worktree
    result = subprocess.run([
        sys.executable, "-m", "governance_tools.codex_stop_controller", "--repo", str(repo),
        "--launcher-context", str(repo / "memory/absent.json"), "--context-sha256", "0" * 64,
        "--completed-task", "one",
    ], capture_output=True, text=True, encoding="utf-8", timeout=20)
    receipt = json.loads(result.stdout)
    assert result.returncode == 2
    assert receipt["action"] == "hold" and receipt["stop_reason"]
    assert receipt["ticket_id"] is None and receipt["dispatched_task_id"] is None
    assert not list(repo.rglob("dispatch-*.json"))


def test_verified_receipt_advances_next_packet_once(worktree, monkeypatch):
    repo, head = worktree
    payload, context, checks = mission(monkeypatch, repo)
    first = active_check(repo, head, "one", payload)
    second = active_check(repo, head, "two", payload)
    result = controller.advance_codex(
        first.packet, repo_root=repo, expected_head=head, approved_packet_sha256=first.digest,
        o300=first.admission, mission_context=context, require_mission_grant=True,
        dispatch_guard=lambda: True,
    )
    attempt, = result["advance"]["attempts"]
    first_ref = repo / attempt["evidence_ref"]
    assert attempt["status"] == "COMPLETED"
    assert sha256(first_ref.read_bytes()).hexdigest() == attempt["receipt_sha256"]
    event = controller.VerifiedCompletion("one", repo, "controller", first.digest,
                                          attempt["evidence_ref"], "RUNNING", "COMPLETED")
    stop = launch(repo, {"one": first, "two": second, "manual": None})
    checks.clear()
    advanced = stop.continue_mission(event, mission_context=context)
    assert advanced["task_id"] == "two"
    assert advanced["inventory"] == [("one", "COMPLETED", ""), ("two", "READY", ""),
                                    ("manual", "UNKNOWN", "no packet assigned")]
    assert advanced["carrier"]["wip"]["decision"] == "start"
    assert advanced["carrier"]["mission_grant"]["mode"] == "enabled"
    assert checks
    second_attempt, = advanced["carrier"]["advance"]["attempts"]
    receipt = (repo / second_attempt["evidence_ref"]).read_bytes()
    assert sha256(receipt).hexdigest() == second_attempt["receipt_sha256"]
    assert json.loads(receipt)["preflight"]["status"] == "COMPLETED"
    assert second_attempt["status"] == "COMPLETED"
    ticket, = second.packet.parent.parent.glob("*.result")
    recorded = json.loads(ticket.read_text(encoding="utf-8"))
    assert recorded["decision_to_dispatch_ms"] >= 0
    assert recorded["attempts"] == [second_attempt]
    checks.clear()
    restarted = launch(repo, stop.inventory)
    assert restarted.continue_mission(event, mission_context=context) == {"status": "no_change", "wakeups": 0}
    assert checks == []
    assert len(list((repo / "memory").rglob("dispatch-*.json"))) == 2


@pytest.mark.parametrize(("case", "outcome", "wakeups", "count"), [
    ("local_hold", "carrier_returned", 1, 1),
    ("terminal_ci", "carrier_returned", 1, 1),
    ("revoked", "HOLD", 1, 0),
    ("expired", "HOLD", 1, 0),
    ("wrong_root", "HOLD", 0, 0),
    ("wrong_target", "HOLD", 1, 0),
    ("wrong_session", "HOLD", 1, 0),
    ("wip_full", "HOLD", 1, 0),
    ("no_ready", "STOP", 1, 0),
    ("wrong_effort", "HOLD", 1, 0),
    ("changed_packet", "HOLD", 1, 0),
    ("wrong_packet_receipt", "HOLD", 0, 0),
    ("no_grant", "HOLD", 1, 0),
    ("unchanged", "no_change", 0, 0),
])
def test_backfill_and_negative_controls(worktree, monkeypatch, case, outcome, wakeups, count):
    repo, head = worktree
    payload, context, checks = mission(monkeypatch, repo, revoked=case == "revoked",
                                        expired=case == "expired", full=case == "wip_full")
    if case == "wrong_target":
        _git(repo, "remote", "set-url", "origin", "https://github.com/other/repo.git")
    inventory = {"held": None}
    if case != "no_ready":
        peer = active_check(repo, head, "peer", payload,
                            effort="medium" if case == "wrong_effort" else None,
                            session="other" if case == "wrong_session" else "controller")
        if case == "changed_packet":
            with peer.packet.open("a", encoding="utf-8") as stream:
                stream.write("\nchanged\n")
        if case == "no_grant":
            peer.packet.write_text(peer.packet.read_text(encoding="utf-8").split("## mission authorization")[0],
                                   encoding="utf-8")
            peer = replace(peer, digest=sha256(peer.packet.read_bytes()).hexdigest())
        inventory["peer"] = peer
    (repo / "memory").mkdir(exist_ok=True)
    stop = launch(repo, inventory)
    event = controller.VerifiedCompletion("held", repo.parent if case == "wrong_root" else repo, "controller",
                                          "wrong" if case == "wrong_packet_receipt" else None, "verified:terminal",
                                          "HOLD" if case == "unchanged" else "WAITING",
                                          "CI_FAILURE" if case == "terminal_ci" else "HOLD")
    result = stop.continue_mission(event, mission_context=context)
    assert (result["status"], result["wakeups"]) == (outcome, wakeups), result
    assert len(list((repo / "memory").rglob("dispatch-*.json"))) == count
    if not wakeups:
        assert checks == []
        assert not list((repo / "memory").glob("*.completion-*"))
    if case == "wip_full":
        assert result["holds"]["peer"]["decision"] == "no confirmed capacity"
    if case == "wrong_target":
        assert result["holds"]["peer"] == "worktree does not match declared target repository"


def test_external_hold_skips_its_ready_packet_and_completed_id_stays_excluded(worktree, monkeypatch):
    repo, head = worktree
    payload, context, _ = mission(monkeypatch, repo)
    first = active_check(repo, head, "one", payload)
    second = active_check(repo, head, "two", payload)
    stop = launch(repo, {"one": first, "two": second, "other-ci": None})
    event = controller.VerifiedCompletion("one", repo, "controller", first.digest,
                                          "fixture:waiting-review", "RUNNING", "HOLD")
    result = stop.continue_mission(event, mission_context=context)
    assert result["inventory"][0] == ("one", "READY", "")
    assert result["task_id"] == "two"
    assert not list(first.packet.parent.glob("dispatch-*.json"))

    review = replace(event, evidence_ref="fixture:external-review", previous="HOLD", current="REVIEW_ACCEPTED")
    assert stop.continue_mission(review, mission_context=context)["status"] == "STOP"
    ci = replace(event, task_id="other-ci", packet_sha256=None, evidence_ref="fixture:another-ci",
                 previous="WAITING", current="CI_SUCCESS")
    assert stop.continue_mission(ci, mission_context=context)["status"] == "STOP"
    assert not list(first.packet.parent.glob("dispatch-*.json"))


def test_execution_exclusion_refuses_concurrent_event_without_consuming_it(worktree, monkeypatch):
    repo, head = worktree
    payload, context, checks = mission(monkeypatch, repo)
    peer = active_check(repo, head, "peer", payload)
    stop = launch(repo, {"held": None, "peer": peer})
    event = controller.VerifiedCompletion("held", repo, "controller", None,
                                          "fixture:pending-ci", "RUNNING", "HOLD")
    with controller.ownership.execution_exclusion(repo):
        outcome = stop.continue_mission(event, mission_context=context)
        assert outcome["status"] == "HOLD"
        assert outcome["wakeups"] == 0
        assert checks == []
    assert stop.continue_mission(event, mission_context=context)["task_id"] == "peer"


@pytest.mark.parametrize(("model", "effort", "case"), [
    ("gpt-6.1-terra", "medium", "accepted"),
    ("gpt-6.2-sol", "xhigh", "accepted"),
    ("gpt-6.2-sol", "medium", "mismatch"),
    ("gpt-6.1-terra", "medium", "bad_patch"),
])
def test_delivery_carrier_preserves_exact_model_effort(product, monkeypatch, model, effort, case):
    repo, worktree, head = product
    payload, context, checks = mission(monkeypatch, repo)
    plan = make_plan(product)
    path = Path(plan["task_packet"])

    def use_profile(routing):
        for route in routing["routes"]:
            if route["tier"] == "T2":
                route["candidates"][0].update(id=model, model=model, effort=effort)

    digest = add_grant(path, payload, edit=use_profile)
    candidate = controller.Delivery(path, digest, head, worktree, "counter.txt", "test_counter.py",
                                    model, lambda: True,
                                    current.O300(start="counter-improvement", qualified_by="fixture approval"))
    launches = []

    def response(role):
        launches.append(role)
        return {"status": "COMPLETED", "session_id": role, "reason": None,
                "transport": {"thread_started": {"thread_id": role},
                              "turn_completed": {"type": "turn.completed"}},
                "audit": {"final_profile": model, "final_effort": effort, "model_verified": True}}

    def implement(**kwargs):
        assert kwargs["profile"] == model
        assert kwargs["allow_same_tier_retry"] is False
        if case == "bad_patch":
            return {**response("impl"), "status": "HOLD", "reason": "not a bounded textual unified patch"}
        return {**response("impl"), "patch": patch(1, 2)}

    def review(*, task_id, target, evidence_refs, **kwargs):
        assert kwargs["profile"] == model
        return {**response("review"), "review": {"task_id": task_id, "target": target, "verdict": "ACCEPT",
                "reason": "fixture acceptance", "inspected_evidence_refs": list(evidence_refs), "findings": []}}

    monkeypatch.setattr(delivery, "_sandbox", lambda cwd, git, command=None, **_: command or
                        [shutil.which("git"), "rev-parse", "HEAD"])
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    stop = launch(repo, {"pending-ci": None, "counter-improvement": candidate}, "main-thread")
    event = controller.VerifiedCompletion("pending-ci", repo, "main-thread", None,
                                          "fixture:CI-terminal", "WAITING", "CI_SUCCESS")
    result = stop.continue_mission(event, mission_context=context)
    if case == "mismatch":
        assert result["status"] == "HOLD", result
        assert f"requested effort {effort}" in result["holds"]["counter-improvement"]
        assert launches == []
        return
    assert result["status"] == "carrier_returned", result
    if case == "bad_patch":
        assert checks and launches == ["impl"]
        attempt, = result["carrier"]["advance"]["attempts"]
        assert attempt["status"] == "HOLD" and attempt["receipt_sha256"]
        return
    assert checks and launches == ["impl", "review"]
    assert result["carrier"]["review"]["decision"] == "ACCEPT_FOR_COMMIT"
    attempts = result["carrier"]["advance"]["attempts"]
    assert len(attempts) == 3
    assert all(row["status"] == "COMPLETED" and row["receipt_sha256"] for row in attempts)
    assert (worktree / "counter.txt").read_text(encoding="utf-8") == "2\n"
