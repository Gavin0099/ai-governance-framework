"""Exercise the formal C13 launcher with real Delivery and review receipts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from governance_tools import codex_stop_controller as controller
from governance_tools import model_select_dispatch as dispatcher
from governance_tools import orchestrator_delivery as delivery, orchestrator_status as status
from governance_tools.orchestrator_packet import materialize_packet
from governance_tools.plan_current_state import O300
from tests.test_auto02b_mission_grant import encode, facts, usage
from tests.test_codex_stop_controller_mission import add_grant, mission
from tests.test_orchestrator_delivery import git, patch, product, route


@pytest.mark.parametrize("case", [
    "chain", "omitted", "false", "invalid", "unreviewed", "blocked", "changes",
    "authority_hold", "missing_test", "merged", "out_of_scope", "expired", "revoked",
    "hard_budget", "unapproved", "self", "all_dependencies", "packet_scope", "wrong_candidate",
    "crash_after_claim", "crash_after_dispatch", "mismatched_claim", "replay_fsync_failure",
    "hold_at_sandbox_preflight", "hold_at_test_launch", "hold_at_native_launch",
    "hold_after_implementation", "hold_after_reservation", "missing_recorded_claim", "mismatched_recorded_claim",
])
def test_formal_product_continuation(product, monkeypatch, capsys, case):
    repo, first_worktree, head = product
    base, _, _ = mission(monkeypatch, repo)
    spec = controller.mission_grant.parse_grant(base)
    spec["budget_mode"] = "hard" if case == "hard_budget" else "monitor"
    if case != "omitted":
        spec["allow_product_continuation"] = {"false": False, "invalid": "true"}.get(case, True)
    payload = encode(spec)
    packets = {}
    inventory = {}
    launches = []
    values = {"TaskA": 2, "TaskB": 3, "TaskC": 4}

    def response(task, role):
        launches.append((task, role))
        session = f"{task}-{role}"
        return {"status": "COMPLETED", "session_id": session,
                "transport": {"thread_started": {"thread_id": session}, "turn_completed": {"type": "turn.completed"}},
                "audit": {"final_profile": "gpt-6.1-terra", "final_effort": "medium", "model_verified": True}}

    def implement(*, task_id, **kwargs):
        return {**response(task_id, "implementer"), "patch": patch(1, values[task_id])}

    def review(*, task_id, target, evidence_refs, excluded_sessions, **kwargs):
        assert f"{task_id}-implementer" in excluded_sessions
        verdict = {"blocked": "BLOCKED", "changes": "CHANGES_REQUESTED"}.get(case, "ACCEPT")
        if case == "wrong_candidate":
            target = "0" * 64
        return {**response(task_id, "reviewer"), "review": {
            "task_id": task_id, "target": target, "verdict": verdict, "reason": "Fixture review",
            "inspected_evidence_refs": list(evidence_refs), "findings": [],
        }}

    monkeypatch.setattr(delivery, "_sandbox", lambda cwd, git_exe, command=None, **_: command or
                        [git_exe, "rev-parse", "HEAD"])
    request_patch = delivery.request_patch
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    for task, parent in (("TaskA", None), ("TaskB", "TaskA"), ("TaskC", "TaskB")):
        path = "extra.txt" if task == "TaskB" and case == "out_of_scope" else "counter.txt"
        worktree = first_worktree if parent is None else repo.parent / task
        if parent:
            git(repo, "worktree", "add", "--detach", str(worktree), head)
        plan = materialize_packet(
            repo_root=repo, output_dir=repo / "memory" / task, task_id=task,
            requirement="Increase the counter.", done="Independent review accepts the passing test.",
            routes=[route("implement", "implement_patch", "implementer", [path]),
                    route("test", "test_candidate", "tester", [], ("implement", "implementer")),
                    route("review", "review_candidate", "reviewer", [], ("test", "tester"))],
            controller_thread_id="controller", controller_invocation_id="mission", allowed_paths=(path,),
            allowed_profiles=("gpt-6.1-terra",), expected_head=head,
        )
        packet = Path(plan["task_packet"])
        digest = add_grant(packet, payload)
        if parent:
            dependency = json.dumps([task if case == "self" and task == "TaskB" else parent])
            if case == "all_dependencies" and task == "TaskB":
                dependency = f"[{parent}, UnapprovedTask]"
            line = f"- depends_on_reviewed: {dependency}"
            if case == "merged" and task == "TaskB":
                line += "\n- depends_on_merged: owner/repo#123"
            document = packet.read_text(encoding="utf-8").replace(
                f"- task_id: {task}", f"- task_id: {task}\n{line}", 1)
            packet.write_text(document, encoding="utf-8", newline="\n")
            digest = sha256(packet.read_bytes()).hexdigest()
        packets[task] = packet
        inventory[task] = {"packet": packet.relative_to(repo).as_posix(), "sha256": digest,
                           "qualified_by": "fixture approval", "delivery": {
                               "worktree": str(worktree), "path": (
                                   "extra.txt" if case == "packet_scope" and task == "TaskB" else path),
                               "test": "test_counter.py",
                               "profile": "gpt-6.1-terra",
                           }}

    grant_facts = facts(payload)
    grant_facts.pop("grant_bytes")
    grant_facts.update(mission_usage=usage(222_222), slice_usage={}, estimated_usage={})
    if case not in {"unreviewed", "invalid"}:
        first = controller.Delivery(packets["TaskA"], inventory["TaskA"]["sha256"], head,
                                    first_worktree, "counter.txt", "test_counter.py", "gpt-6.1-terra",
                                    lambda: True, O300(start="TaskA", qualified_by="fixture approval"))
        # Bootstrap the source through the ordinary Delivery carrier.
        bootstrap = {**facts(payload), "estimated_usage": {
            "implement/implementer": {"tokens": 1}, "test/tester": {"tokens": 0},
            "review/reviewer": {"tokens": 1},
        }}
        result = first.run(repo, lambda: True, mission_context=lambda: bootstrap, require_mission_grant=True)
        if case not in {"blocked", "changes", "wrong_candidate"}:
            assert result["review"]["decision"] == "ACCEPT_FOR_COMMIT"
        if case == "missing_test":
            attempt = next(row for row in result["advance"]["attempts"] if row["stage"] == "test")
            (repo / attempt["evidence_ref"]).unlink()
        if case == "authority_hold":
            _, routing = status._packet(first.packet.read_text(encoding="utf-8"))
            state_file = first.packet.parent / routing["run_state"]
            source = state_file.read_text(encoding="utf-8")
            section = status._section_match(source, "routing observations")[1]
            match = status._json_block_match(section)
            state = json.loads(match[1])
            state["controller"] = {"security_hold": True}
            state_file.write_text(source.replace(match[1], json.dumps(state) + "\n"), encoding="utf-8")

    if case == "merged":
        from governance_tools import t0_delivery_status
        monkeypatch.setattr(t0_delivery_status, "_runner", lambda *_, **__: json.dumps({
            "number": 123, "merged": False, "state": "open", "base": {"repo": {"full_name": "owner/repo"}},
        }))
    snapshot = dict((task, phase) for task, phase, _ in status.inspect_inventory(packets))
    if case in {"unreviewed", "blocked", "changes", "authority_hold", "missing_test", "merged", "self",
                "all_dependencies", "wrong_candidate"}:
        assert snapshot["TaskB"] != "READY"
    elif case == "chain":
        assert snapshot == {"TaskA": "COMPLETED", "TaskB": "READY", "TaskC": "HOLD"}

    if case == "unapproved":
        del inventory["TaskB"]
    if case == "expired":
        monkeypatch.setattr(controller, "time", lambda: datetime(2100, 1, 1, tzinfo=timezone.utc).timestamp())
    if case == "revoked":
        (repo / "memory" / "codex-mission.revoked").touch()

    def context(name, offset=0):
        path = repo / "memory" / f"{name}.json"
        observation = (datetime.now(timezone.utc) - timedelta(seconds=offset)).isoformat()
        path.write_text(json.dumps({
            "repo": str(repo), "head": head, "session": "controller", "grant": payload.decode(),
            "mission_facts": grant_facts, "inventory": inventory, "wip_inventory": {"complete_at": observation},
        }), encoding="utf-8")
        return path

    def stop(task, manifest):
        code = controller.main(["--repo", str(repo), "--completed-task", task, "--launcher-context",
                                str(manifest), "--context-sha256", sha256(manifest.read_bytes()).hexdigest()])
        return code, json.loads(capsys.readouterr().out)

    manifest = context("launcher-a")
    if case in {"hold_at_sandbox_preflight", "hold_at_test_launch", "hold_at_native_launch"}:
        _, routing = status._packet(packets["TaskB"].read_text(encoding="utf-8"))
        state_file = packets["TaskB"].parent / routing["run_state"]
        triggered = []

        def hold_at_launch():
            with status._state_lock(state_file):
                source = state_file.read_text(encoding="utf-8")
                section = status._section_match(source, "routing observations")[1]
                match = status._json_block_match(section)
                state = json.loads(match[1])
                state["controller"] = {"security_hold": True}
                state_file.write_text(source.replace(match[1], json.dumps(state) + "\n"), encoding="utf-8")
            triggered.append(True)

        run_t0 = delivery._run_t0

        def run_t0_with_hold(cwd, command, **kwargs):
            if case == "hold_at_sandbox_preflight" or case == "hold_at_test_launch" and "-m" in command:
                hold_at_launch()
            return run_t0(cwd, command, **kwargs)

        if case == "hold_at_native_launch":
            monkeypatch.setattr(delivery, "request_patch", request_patch)
            monkeypatch.setattr(dispatcher, "_cli", lambda name: "fixture-codex")
            run_native = dispatcher._run_bounded_codex

            def run_native_with_hold(*args, **kwargs):
                hold_at_launch()
                return run_native(*args, **kwargs)

            monkeypatch.setattr(dispatcher, "_run_bounded_codex", run_native_with_hold)
        else:
            monkeypatch.setattr(delivery, "_run_t0", run_t0_with_hold)

        popen = dispatcher.subprocess.Popen

        def watch_spawn(command, *args, **kwargs):
            if triggered and hasattr(kwargs.get("stdin"), "read"):
                pytest.fail(f"Carrier started after security HOLD: {command}")
            return popen(command, *args, **kwargs)

        monkeypatch.setattr(dispatcher.subprocess, "Popen", watch_spawn)
        code, receipt = stop("TaskA", manifest)
        assert triggered == [True]
        assert code == 2 and receipt["action"] == "hold", receipt
        assert receipt["stop_reason"] == "security_hold"
        state = status._read_run_state(packets["TaskB"], routing)
        expected = ([("implement", "COMPLETED"), ("test", "HOLD")] if case == "hold_at_test_launch"
                    else [("implement", "HOLD")])
        assert [(row["stage"], row["status"]) for row in state["advance"]["attempts"]] == expected
        assert ("TaskB", "reviewer") not in launches
        assert not list(packets["TaskC"].parent.glob("dispatch-*.json"))
        return

    if case in {"hold_after_implementation", "hold_after_reservation"}:
        save = status._save_advance_state

        def save_with_hold(path, source, section, state, packet_path=None):
            attempts = state["advance"]["attempts"]
            trigger = (("implement", "COMPLETED") if case == "hold_after_implementation" else ("test", "RESERVED"))
            if state["task_id"] == "TaskB" and any((row["stage"], row["status"]) == trigger for row in attempts):
                state["controller"] = {"security_hold": True}
            return save(path, source, section, state, packet_path)

        apply = delivery._apply
        applied = []

        def watch_apply(worktree, *args, check_only=False, **kwargs):
            if not check_only:
                applied.append(worktree)
            return apply(worktree, *args, check_only=check_only, **kwargs)

        monkeypatch.setattr(status, "_save_advance_state", save_with_hold)
        monkeypatch.setattr(delivery, "_apply", watch_apply)
        code, receipt = stop("TaskA", manifest)
        assert code == 2 and receipt["action"] == "hold", receipt
        assert receipt["stop_reason"] == "security_hold"
        _, routing = status._packet(packets["TaskB"].read_text(encoding="utf-8"))
        state = status._read_run_state(packets["TaskB"], routing)
        expected = [("implement", "COMPLETED")]
        if case == "hold_after_reservation":
            expected.append(("test", "HOLD"))
        assert [(row["stage"], row["status"]) for row in state["advance"]["attempts"]] == expected
        assert dict((task, phase) for task, phase, _ in status.inspect_inventory(packets))["TaskB"] == "HOLD"
        assert launches.count(("TaskB", "implementer")) == 1
        assert ("TaskB", "reviewer") not in launches
        worktree = Path(inventory["TaskB"]["delivery"]["worktree"])
        assert worktree not in applied
        assert (worktree / "counter.txt").read_text(encoding="utf-8") == "1\n"
        assert not list(packets["TaskC"].parent.glob("dispatch-*.json"))
        return

    if case in {"missing_recorded_claim", "mismatched_recorded_claim"}:
        code, receipt = stop("TaskA", manifest)
        assert code == 0 and receipt["action"] == "dispatched"
        recorded, = (repo / "memory").rglob("*.result")
        assert json.loads(recorded.read_bytes())["status"] == "carrier_returned"
        marker, = (repo / "memory").glob("*.used")
        if case == "missing_recorded_claim":
            marker.unlink()
        else:
            claim = json.loads(marker.read_bytes())
            claim["packet_sha256"] = "0" * 64
            marker.write_text(json.dumps(claim), encoding="utf-8")
        previous_launches = launches[:]
        code, receipt = stop("TaskA", manifest)
        assert code == 2 and receipt["action"] == "hold", receipt
        assert "WIP claim" in receipt["stop_reason"]
        assert launches == previous_launches
        assert not list(packets["TaskC"].parent.glob("dispatch-*.json"))
        return

    if case == "crash_after_dispatch":
        run = controller.Delivery.run

        def interrupted(check, *args, **kwargs):
            result = run(check, *args, **kwargs)
            assert result["review"]["decision"] == "ACCEPT_FOR_COMMIT"
            raise KeyboardInterrupt("after Delivery settled, before C13 recorded the result")

        with monkeypatch.context() as interruption:
            interruption.setattr(controller.Delivery, "run", interrupted)
            with pytest.raises(KeyboardInterrupt):
                stop("TaskA", manifest)
        assert stop("TaskA", manifest)[1]["action"] == "no_change"
        assert launches.count(("TaskB", "implementer")) == launches.count(("TaskB", "reviewer")) == 1
        assert not list(packets["TaskC"].parent.glob("dispatch-*.json"))
        return
    if case in {"crash_after_claim", "mismatched_claim", "replay_fsync_failure"}:
        original = controller._WipDispatchAdmission.allow_dispatch

        def crash(admission):
            if original(admission) and admission.claimed:
                raise KeyboardInterrupt("after WIP claim, before reservation")
            return False

        with monkeypatch.context() as interruption:
            interruption.setattr(controller._WipDispatchAdmission, "allow_dispatch", crash)
            with pytest.raises(KeyboardInterrupt):
                stop("TaskA", manifest)
        marker, = (repo / "memory").glob("*.used")
        assert not list(packets["TaskB"].parent.glob("dispatch-*.json"))
        if case == "mismatched_claim":
            claim = json.loads(marker.read_bytes())
            claim["packet_sha256"] = "0" * 64
            marker.write_text(json.dumps(claim), encoding="utf-8")

    if case in {"crash_after_claim", "replay_fsync_failure"}:
        fsync = os.fsync
        synced = []

        def sync_claim(fd):
            if os.path.samestat(os.fstat(fd), marker.stat()):
                synced.append(True)
                if case == "replay_fsync_failure":
                    raise OSError("fixture replay fsync failure")
            return fsync(fd)

        monkeypatch.setattr(controller.os, "fsync", sync_claim)

    code, receipt = stop("TaskA", manifest)
    if case in {"crash_after_claim", "replay_fsync_failure"}:
        assert synced == [True]
    if case == "replay_fsync_failure":
        assert "fixture replay fsync failure" in receipt["stop_reason"]
        _, routing = status._packet(packets["TaskB"].read_text(encoding="utf-8"))
        state = status._read_run_state(packets["TaskB"], routing)
        assert not state.get("advance", {}).get("attempts")
        assert launches == [("TaskA", "implementer"), ("TaskA", "reviewer")]

    if case not in {"chain", "crash_after_claim"}:
        assert code == 2 and receipt["action"] == "hold", receipt
        assert not list(packets["TaskB"].parent.glob("dispatch-*.json"))
        assert not list(packets["TaskC"].parent.glob("dispatch-*.json"))
        return

    def assert_dispatched(code, receipt, task):
        assert code == 0 and receipt["action"] == "dispatched" and receipt["dispatched_task_id"] == task, receipt
        files = list(packets[task].parent.glob("dispatch-*.json"))
        assert len(files) == 3
        assert {json.loads(path.read_bytes())["operation"] for path in files} == {
            "implement_patch", "test_candidate", "review_candidate",
        }
        assert launches.count((task, "implementer")) == launches.count((task, "reviewer")) == 1
        worktree = Path(inventory[task]["delivery"]["worktree"])
        assert (worktree / "counter.txt").read_text(encoding="utf-8") == f"{values[task]}\n"
        _, routing = status._packet(packets[task].read_text(encoding="utf-8"))
        state = status._read_run_state(packets[task], routing)
        assert all(row["observed_usage"]["mission"]["used"] == 222_222 for row in state["advance"]["attempts"])

    assert_dispatched(code, receipt, "TaskB")
    assert stop("TaskA", manifest)[1]["action"] == "no_change"
    if case == "chain":
        second = context("launcher-b", offset=1)
        assert_dispatched(*stop("TaskB", second), "TaskC")
        assert stop("TaskB", second)[1]["action"] == "no_change"
        assert stop("TaskA", manifest)[1]["action"] == "no_change"
        assert len(launches) == 6
