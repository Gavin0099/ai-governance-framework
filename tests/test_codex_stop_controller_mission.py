from dataclasses import replace
from datetime import datetime, timedelta, timezone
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


def active_check(repo, head, task, payload, *, effort=None, session="controller", depends_on=()):
    folder = repo / "memory" / task
    folder.mkdir(parents=True)
    state = {"task_id": task, "as_of": "2025-12-04T10:10:00Z", "dispatches": [],
             "main": {"thread_id": session, "invocation_id": "mission", "started_at": "2025-12-04T10:00:00Z"}}
    (folder / "state.md").write_text("## routing observations\n\n```json\n" +
                                    json.dumps(state) + "\n```\n", encoding="utf-8")
    route = _route("head", "read_git_head")
    route["candidates"][0]["effort"] = effort
    if depends_on:
        route["depends_on"] = list(depends_on)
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
        "wip_inventory": {"complete_at": datetime.now(timezone.utc).isoformat()},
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


def _run_real_inventory_cli(manifest, case):
    """Run in a fresh interpreter with a fixture PLAN and the real admission code."""
    repo = Path.cwd()
    data = json.loads(manifest.read_bytes())
    observing_candidate = False

    def empty_pr_listing(argv, *, timeout):
        assert argv[:3] == ["gh", "pr", "list"] and timeout > 0
        if observing_candidate and case in {"dispatch_expiry", "dispatch_deadline"}:
            complete_at = datetime.fromisoformat(data["wip_inventory"]["complete_at"])
            elapsed = 301 if case == "dispatch_expiry" else 300
            controller.time = lambda: complete_at.timestamp() + elapsed
        return "[]"

    current.t0._runner = empty_pr_listing
    first = data["inventory"]["one"]
    initial = controller.advance_codex(
        repo / first["packet"], repo_root=repo, expected_head=data["head"],
        approved_packet_sha256=first["sha256"],
        o300=current.O300(start="one", qualified_by=first["qualified_by"],
                          complete_at=datetime.now(timezone.utc).isoformat()),
        mission_context=lambda: {**data["mission_facts"], "grant_bytes": data["grant"].encode()},
        require_mission_grant=True,
    )
    attempt, = initial["advance"]["attempts"]
    assert attempt["status"] == "COMPLETED"
    digest = sha256(manifest.read_bytes()).hexdigest()
    if case == "revoked":
        (repo / "memory" / "codex-mission.revoked").touch()
    elif case == "grant_disabled":
        plan = repo / "PLAN.md"
        plan.write_text(plan.read_text(encoding="utf-8").replace("Mission grant：啟用", "Mission grant：停用"),
                        encoding="utf-8")
    elif case == "tampered_inventory":
        data["wip_inventory"]["units"].remove("active-c")
        manifest.write_text(json.dumps(data), encoding="utf-8")
    completed_task = "one"
    if case == "reused_inventory":
        first_completion = controller._run_launcher(repo, manifest, digest, completed_task)
        assert first_completion["action"] == "dispatched"
        assert first_completion["dispatched_task_id"] == "two"
        assert controller._run_launcher(repo, manifest, digest, completed_task)["action"] == "no_change"
        # Re-approve the same inventory with different JSON key order.
        data["wip_inventory"] = dict(reversed(tuple(data["wip_inventory"].items())))
        manifest.write_text(json.dumps(data), encoding="utf-8")
        digest = sha256(manifest.read_bytes()).hexdigest()
        completed_task = "two"
    if case == "dispatch_expiry_after_claim":
        complete_at = datetime.fromisoformat(data["wip_inventory"]["complete_at"]).timestamp()
        controller.time = lambda: complete_at + 30
        admit = controller._WipDispatchAdmission.admit

        def admit_and_advance_clock(admission, task, packet):
            result = admit(admission, task, packet)
            assert result["allowed"] is True
            # Claim before the real carrier reaches its pre-reservation guard.
            assert admission.allow_dispatch() is True
            assert admission.claimed and admission.marker.is_file()
            controller.time = lambda: complete_at + 301
            return result

        controller._WipDispatchAdmission.admit = admit_and_advance_clock
    observing_candidate = True
    return controller.main([
        "--repo", str(repo), "--launcher-context", str(manifest),
        "--context-sha256", digest, "--completed-task", completed_task,
    ])


@pytest.mark.parametrize("case", [
    "fresh", "missing", "stale", "future", "missing_complete_at", "malformed",
    "wrong_type", "wrong_row", "invalid_timestamp", "reserved_field", "full", "revoked", "grant_disabled",
    "tampered_inventory", "dispatch_expiry", "dispatch_expiry_after_claim", "dispatch_deadline",
    "reused_inventory", "null",
    "reserved_start", "reserved_qualified_by",
])
def test_cli_wip_inventory_uses_real_o300(tmp_path, fd7_plan, case):
    repo = tmp_path.resolve()
    root = Path(__file__).resolve().parents[1]
    _git(repo, "init")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "--allow-empty", "-m", "Fixture")
    _git(repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
    head = _git(repo, "rev-parse", "HEAD")
    # These modules resolve the authoritative PLAN relative to their own files.
    # Load unchanged copies so the child interpreter uses the fixture's real PLAN.
    (repo / "governance_tools").mkdir()
    for name in ("plan_current_state.py", "orchestrator_status.py"):
        shutil.copyfile(root / "governance_tools" / name, repo / "governance_tools" / name)
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    plan = fd7_plan.read_text(encoding="utf-8")
    plan = plan.replace("> **最後更新**: 2026-12-18", f"> **最後更新**: {day}", 1)
    plan = plan.replace("- 計數範圍：", f"- Mission grant：啟用；依據 {day} Owner 裁決。\n"
                        f"- 雙佇列：啟用；依據 {day} Owner 裁決。\n- 計數範圍：", 1)
    (repo / "PLAN.md").write_text(plan, encoding="utf-8")

    spec = specification()
    spec.update(issued_at=(now - timedelta(days=1)).isoformat(), expires_at=(now + timedelta(days=1)).isoformat())
    spec["models"].append({"model": "deterministic", "capabilities": ["read"]})
    payload = encode(spec)
    mission_facts = facts(payload)
    mission_facts.pop("grant_bytes")
    mission_facts["estimated_usage"] = {"head/tester": {"tokens": 0}}
    tasks = ("one", "two", "three") if case == "reused_inventory" else ("one", "two")
    checks = {task: active_check(repo, head, task, payload) for task in tasks}
    candidate_state = checks["two"].packet.with_name("state.md")
    initial_state = candidate_state.read_bytes()
    data = {"repo": str(repo), "head": head, "session": "controller", "grant": payload.decode(),
            "mission_facts": mission_facts,
            "inventory": {task: {"packet": check.packet.relative_to(repo).as_posix(),
                                 "sha256": check.digest, "qualified_by": "fixture approval"}
                          for task, check in checks.items()}}
    wip = {"complete_at": (now - timedelta(seconds=30)).isoformat(),
           "units": ["existing", "active-a", "active-b", "active-c"],
           "consumers": [], "links": [], "ready": [], "waiting": [],
           "parked": [["existing", "fixture:owner", "waiting for owner", (now + timedelta(days=1)).isoformat()]]}
    if case == "stale":
        wip["complete_at"] = (now - timedelta(minutes=6)).isoformat()
    elif case == "future":
        wip["complete_at"] = (now + timedelta(minutes=1)).isoformat()
    elif case == "missing_complete_at":
        del wip["complete_at"]
    elif case == "wrong_type":
        wip["units"] = "existing"
    elif case == "wrong_row":
        wip["ready"] = [["owner/repo#1", False, "fixture:review"]]
    elif case == "invalid_timestamp":
        wip["complete_at"] = day
    elif case == "reserved_field":
        wip["finish"] = "two"
    elif case in {"reserved_start", "reserved_qualified_by"}:
        wip[case.removeprefix("reserved_")] = "two"
    elif case == "full":
        wip["units"].append("active-d")
    if case != "missing":
        data["wip_inventory"] = {"malformed": [], "null": None}.get(case, wip)
    manifest = repo / "memory" / "launcher.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-B", "-c",
         "import sys; from pathlib import Path; sys.path.insert(1, sys.argv[1]); "
         "from tests.test_codex_stop_controller_mission import _run_real_inventory_cli; "
         "raise SystemExit(_run_real_inventory_cli(Path(sys.argv[2]), sys.argv[3]))",
         str(root), str(manifest), case],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert not result.stderr, result.stderr
    receipt = json.loads(result.stdout)
    assert set(receipt) == {"action", "dispatched_task_id", "stop_reason", "ticket_id"}
    dispatches = list(checks["two"].packet.parent.glob("dispatch-*.json"))
    if case in {"fresh", "dispatch_deadline"}:
        assert result.returncode == 0 and receipt["action"] == "dispatched"
        assert receipt["dispatched_task_id"] == "two" and receipt["ticket_id"]
        dispatch, = dispatches
        receipt_data = json.loads(dispatch.read_bytes())
        assert receipt_data["task_id"] == "two"
        assert receipt_data["preflight"]["status"] == "COMPLETED"
    elif case == "reused_inventory":
        assert result.returncode == 2 and receipt["action"] == "hold"
        assert receipt["dispatched_task_id"] is None
        assert "fresh WIP inventory required after prior dispatch" in receipt["stop_reason"]
        assert len(dispatches) == 1
        assert not list(checks["three"].packet.parent.glob("dispatch-*.json"))
    else:
        assert result.returncode == 2 and receipt["action"] == "hold"
        assert receipt["dispatched_task_id"] is None and receipt["stop_reason"]
        assert dispatches == []
        if case in {"missing", "stale", "future", "missing_complete_at", "invalid_timestamp", "full"}:
            decision, = manifest.parent.glob("*.result")
            wip_result = json.loads(decision.read_bytes())["holds"]["two"]
            assert wip_result["decision"] == "no confirmed capacity"
            assert wip_result["global"] == (4 if case == "full" else "UNKNOWN")
        elif case == "revoked":
            assert "revoked" in receipt["stop_reason"]
        elif case == "tampered_inventory":
            assert "approved digest" in receipt["stop_reason"]
        elif case == "dispatch_expiry":
            assert "wip_inventory.complete_at" in receipt["stop_reason"]
            assert not list(manifest.parent.glob("codex-mission.wip-*.used"))
        elif case == "dispatch_expiry_after_claim":
            assert "wip_inventory.complete_at" in receipt["stop_reason"]
            marker, = manifest.parent.glob("codex-mission.wip-*.used")
            assert marker.is_file()
            assert candidate_state.read_bytes() == initial_state
        elif case == "grant_disabled":
            decision, = manifest.parent.glob("*.result")
            assert json.loads(decision.read_bytes())["holds"]["two"] == "live Mission Grant and WIP admission required"
        else:
            assert "wip_inventory" in receipt["stop_reason"]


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


@pytest.mark.parametrize("recorded_result", [False, True])
def test_same_state_review_replay_holds_mismatched_wip_claim(worktree, monkeypatch, recorded_result):
    repo, head = worktree
    payload, context, checks = mission(monkeypatch, repo)
    peer = active_check(repo, head, "peer", payload)
    stop = launch(repo, {"reviewed": None, "peer": peer})
    event = controller.VerifiedCompletion("reviewed", repo, "controller", None, "verified:review",
                                          "REVIEW_ACCEPTED", "REVIEW_ACCEPTED")
    ticket = stop._mission_ticket(event.task_id, event.current, event.evidence_ref)
    ticket.write_text(json.dumps({"task_id": "reviewed", "outcome": "REVIEW_ACCEPTED",
                                  "evidence_ref": "verified:review", "packet_sha256": None}), encoding="utf-8")
    binding = {"task_id": "peer", "ticket": ticket.name, "packet_sha256": peer.digest}
    if recorded_result:
        result_path = ticket.with_suffix(ticket.suffix + ".result")
        result_path.write_text(json.dumps({"status": "carrier_returned", "task_id": "peer",
                                           "continuation": binding}), encoding="utf-8")
    marker = repo / "memory" / "wip-claim.json"
    marker.write_text(json.dumps({**binding, "packet_sha256": "0" * 64}), encoding="utf-8")

    result = stop.continue_mission(event, mission_context=context, wip_marker=marker)
    assert result["status"] == "HOLD"
    assert result["reason"] == "WIP claim belongs to a different continuation"
    assert checks == []
    assert not list((repo / "memory").rglob("dispatch-*.json"))


@pytest.mark.parametrize("recorded_result", [False, True])
@pytest.mark.parametrize("case", ["valid", "self", "delivery", "changed_packet", "wrong_effort",
                                  "undeclared_dependency"])
def test_mission_replay_requires_eligible_wip_successor(worktree, monkeypatch, recorded_result, case):
    repo, head = worktree
    payload, context, checks = mission(monkeypatch, repo)
    source = active_check(repo, head, "source", payload)
    peer = active_check(repo, head, "peer", payload, effort="high" if case == "wrong_effort" else None,
                        depends_on=[{"stage": "missing", "role": "worker"}] if case == "undeclared_dependency" else ())
    successor = "source" if case == "self" else "peer"
    if case == "changed_packet":
        peer.packet.write_bytes(peer.packet.read_bytes() + b"\n")
    elif case == "delivery":
        peer = controller.Delivery(peer.packet, peer.digest, head, repo, "counter.txt", "test_counter.py",
                                   "gpt-6.1-terra", lambda: True, peer.admission)
    stop = launch(repo, {"source": source, "peer": peer})
    event = controller.VerifiedCompletion("source", repo, "controller", source.digest, "verified:review",
                                          "REVIEW_ACCEPTED", "REVIEW_ACCEPTED")
    ticket = stop._mission_ticket(event.task_id, event.current, event.evidence_ref)
    ticket.write_text(json.dumps({"task_id": event.task_id, "outcome": event.current,
                                  "evidence_ref": event.evidence_ref, "packet_sha256": source.digest}),
                      encoding="utf-8")
    binding = {"task_id": successor, "ticket": ticket.name, "packet_sha256": stop.inventory[successor].digest}
    if recorded_result:
        ticket.with_suffix(ticket.suffix + ".result").write_text(
            json.dumps({"status": "carrier_returned", "task_id": successor, "continuation": binding}),
            encoding="utf-8")
    marker = repo / "memory" / "wip-claim.json"
    marker.write_text(json.dumps(binding), encoding="utf-8")

    result = stop.continue_mission(event, mission_context=context, wip_marker=marker)
    assert result["status"] == ("no_change" if case == "valid" else "HOLD")
    if case == "delivery" and recorded_result:
        result = stop.continue_mission(event, mission_context=context)
        assert result["status"] == "HOLD"
        assert result["reason"] == "recorded continuation requires its on-disk WIP claim"
    if case == "undeclared_dependency":
        assert result["reason"] == "route graph references an undeclared dependency"
    assert checks == []
    assert not list((repo / "memory").rglob("dispatch-*.json"))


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
