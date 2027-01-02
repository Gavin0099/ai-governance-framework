"""R27 lane D exercises real Run State, C13, WIP admission and receipt writes."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from governance_tools import codex_stop_controller as controller
from governance_tools import orchestrator_delivery as delivery
from governance_tools import orchestrator_status as status, review_evidence
from governance_tools.orchestrator_native_work import _MAX_EVIDENCE_BYTES, _review
from governance_tools.orchestrator_packet import materialize_packet
from governance_tools.plan_current_state import O300
from governance_tools.review_evidence import preflight
from tests.test_auto02b_mission_grant import encode, evaluate, facts, request, specification, usage
from tests.test_codex_stop_controller_mission import active_check, add_grant, mission
from tests.test_orchestrator_delivery import patch, product, route


def stage(directory, target, head, artifacts, *, artifact_target=None):
    directory.mkdir(parents=True, exist_ok=True)
    binding = {"candidate_sha256": target, "head": head}
    hashes = {}
    for name, content in artifacts.items():
        raw = json.dumps({**binding, "candidate_sha256": artifact_target or target, "text": content}).encode()
        (directory / name).write_bytes(raw)
        hashes[name] = sha256(raw).hexdigest()
    (directory / "manifest.json").write_text(json.dumps({**binding, "artifacts": hashes}), encoding="utf-8")


@pytest.mark.parametrize("defect", ["valid", "missing", "unreadable", "wrong_sha", "wrong_head",
                                   "cross_candidate", "escape", "alias", "omitted"])
def test_manifest_preflight(tmp_path, monkeypatch, defect):
    target, head = "1" * 64, "2" * 40
    name = "test.json"
    stage(tmp_path, target, "3" * 40 if defect == "wrong_head" else head,
          {} if defect == "omitted" else {name: "fixture"}, artifact_target="3" * 64 if defect == "cross_candidate" else None)
    path = tmp_path / name
    if defect == "missing":
        path.unlink()
    if defect == "wrong_sha":
        path.write_bytes(b"wrong bytes")
    if defect == "alias":
        new_path = tmp_path / "alias.json"
        os.link(path, new_path)
    if defect == "unreadable":
        original = review_evidence._read_fd
        calls = 0

        def selective_denial(fd, limit):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise PermissionError("fixture denied artifact read")
            return original(fd, limit)

        monkeypatch.setattr(review_evidence, "_read_fd", selective_denial)
    required = ["../test.json"] if defect == "escape" else [name]
    if defect == "valid":
        hashes, contents = preflight(tmp_path, required=required, target=target, head=head)
        assert hashes == {name: sha256(path.read_bytes()).hexdigest()} and contents == {name: "fixture"}
    else:
        with pytest.raises((ValueError, OSError)):
            preflight(tmp_path, required=required, target=target, head=head)


def test_preflight_rejects_redirected_parent(tmp_path):
    root = tmp_path / "trusted"
    root.mkdir()
    outside = tmp_path / "outside"
    target, head = "1" * 64, "2" * 40
    stage(outside / "review", target, head, {"test.json": "fixture"})
    redirect = root / "stage"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(redirect), str(outside)],
                       capture_output=True, check=True)
    else:
        redirect.symlink_to(outside, target_is_directory=True)
    with pytest.raises((OSError, ValueError)):
        preflight(redirect / "review", root=root, required=["test.json"], target=target, head=head)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptor walk")
def test_preflight_rejects_symlink_above_controller_root(tmp_path):
    target, head = "1" * 64, "2" * 40
    actual = tmp_path / "actual"
    stage(actual / "controller" / "review", target, head, {"test.json": "fixture"})
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    root = alias / "controller"
    with pytest.raises(OSError):
        preflight(root / "review", root=root, required=["test.json"], target=target, head=head)


@pytest.mark.parametrize(("reason", "allowed"), [
    ("No security issues found.", True),
    ("Security check passed.", True),
    ("No human decision required.", True),
    ("Requires human-readable evidence. The supplied evidence passed.", True),
    ("Requires human readable evidence. The supplied evidence passed.", True),
    ("Requires human-readable evidence and approval.", False),
    ("Requires human-readable evidence of already granted human approval. The supplied evidence passed.", True),
    ("Requires human-readable evidence and human approval.", False),
    ("Requires human-readable evidence and human-approval.", False),
    ("Requires human-readable evidence and human decision.", False),
    ("Human security decision required.", False),
    ("Manual approval required.", False),
    ("Blocked by security.", False),
    ("Human security decision remains pending.", False),
    ("The decision remains pending.", False),
    ("Pending human decision.", False),
    ("Pending security.", False),
    ("Pending approval.", False),
    ("No pending approval.", True),
    ("Awaiting human.", False),
    ("Awaiting security.", False),
])
def test_native_accept_distinguishes_passing_reasons_from_holds(reason, allowed):
    target = "1" * 64
    review = {"task_id": "Ember", "target": target, "verdict": "ACCEPT", "findings": [],
              "inspected_evidence_refs": ["test.json"], "reason": reason}
    if allowed:
        assert _review(review, "Ember", target, ("test.json",))["verdict"] == "ACCEPT"
    else:
        with pytest.raises(ValueError, match="accepting with a hold is contradictory"):
            _review(review, "Ember", target, ("test.json",))


@pytest.mark.parametrize(("metadata", "allowed"), [
    ({"security_approved": True}, True),
    ({"security_approved": False}, False),
    ({"security_hold": True}, False),
    ({"security_hold": False}, True),
    ({"policy_blocked": True}, False),
    ({"policy_blocked": False}, True),
    ({"requires_human_decision": True}, False),
    ({"requires_human_decision": False}, True),
])
def test_acceptance_holds_respect_boolean_controller_metadata(metadata, allowed):
    reason = review_evidence.review_acceptance_hold({"controller": metadata})
    assert reason == (None if allowed else next(iter(metadata)))


@pytest.mark.parametrize("case", ["recovery", "arbitrary", "unknown_reason", "security_hold", "mixed_hold",
                                  "controller_hold", "state_hold", "expired", "revoked", "retry_limit",
                                  "tampered_receipt", "changed_patch", "missing_test_receipt", "corrupt_test_receipt",
                                  "contradictory_accept", "outer_accept_hold", "legacy_accept_hold",
                                  "crash_before_dispatch", "crash_after_dispatch", "crash_after_claim",
                                  "crash_after_mismatched_claim", "crash_after_dispatched_mismatched_claim",
                                  "ordinary_state_hold", "ordinary_receipt_hold", "completed_mismatched_claim",
                                  "completed_mismatched_packet", "missing_accept_receipt", "mismatched_accept_receipt",
                                  "mismatched_accept_session", "replayed_mismatched_session"])
def test_c13_recovers_only_exact_evidence_gap(product, monkeypatch, capsys, case):
    root, worktree, head = product
    base, _, _ = mission(monkeypatch, root)
    spec = controller.mission_grant.parse_grant(base)
    spec.update(budget_mode="monitor")
    spec["mission_budget"]["limit"] = 200_523
    spec["slices"][0]["budget"]["limit"] = 80_000
    payload = encode(spec)
    mission_facts = facts(payload)
    mission_facts.update(mission_usage=usage(222_222), slice_usage={}, estimated_usage={})

    original = route("review", "review_candidate", "reviewer", [], ("test", "tester"))
    resume = route("resume", "review_candidate", "reviewer", [], ("test", "tester"), ("review", "reviewer"))
    resume.update(resume_from={"stage": "review", "role": "reviewer"},
                  review_evidence=["original.json", "missing.json"])
    original["review_evidence"] = ["original.json"]
    plan = materialize_packet(
        repo_root=root, output_dir=root / "memory" / "Ember", task_id="Ember",
        requirement="Increase the product counter.", done="An independent reviewer accepts the verified increase.",
        routes=[route("implement", "implement_patch", "implementer", ["counter.txt"]),
                route("test", "test_candidate", "tester", [], ("implement", "implementer")), original, resume],
        controller_thread_id="controller", controller_invocation_id="mission", allowed_paths=("counter.txt",),
        allowed_profiles=("gpt-6.1-terra",), expected_head=head,
    )
    packet = Path(plan["task_packet"])
    packet_digest = add_grant(packet, payload)
    mend = active_check(root, head, "Mend", payload)
    mend_state = mend.packet.parent / "state.md"
    mend_before = mend_state.read_bytes()
    unit = f"Ember={packet}"
    admission = O300(finish="Ember", units=(unit,), qualified_by="fixture approval")
    check = controller.Delivery(packet, packet_digest, head, worktree, "counter.txt", "test_counter.py",
                                "gpt-6.1-terra", lambda: True, admission)
    git = shutil.which("git")
    monkeypatch.setattr(delivery, "_sandbox",
                        lambda cwd, git_exe, command=None, **_: command or [git, "rev-parse", "HEAD"])
    patch_text = patch(1, 2)
    reviews = []
    first_input_bytes = 0

    def native(session):
        return {"status": "COMPLETED", "session_id": session,
                "transport": {"thread_started": {"thread_id": session}, "turn_completed": {"type": "turn.completed"}},
                "audit": {"final_profile": "gpt-6.1-terra", "final_effort": "medium", "model_verified": True}}

    monkeypatch.setattr(delivery, "request_patch", lambda **_: {**native("implementer"), "patch": patch_text})

    def reviewer(*, task_id, target, patch, evidence_refs, evidence_text, excluded_sessions, **kwargs):
        nonlocal first_input_bytes
        assert "implementer" in excluded_sessions
        is_resume = "missing.json" in evidence_text
        reviews.append(target)
        assert kwargs["allow_same_tier_retry"] is False
        assert evidence_text["original.json"] == "original reproducible evidence"
        result = {"task_id": task_id, "target": target, "inspected_evidence_refs": list(evidence_refs),
                  "verdict": "ACCEPT" if is_resume else "BLOCKED", "reason": "Fixture independent review",
                  "findings": []}
        if is_resume:
            assert "reviewer-1" in excluded_sessions and patch.endswith("+2\n")
            assert evidence_text["missing.json"] == "supplementary evidence"
            if case == "contradictory_accept":
                # Exercise carrier defense even when native validation is bypassed.
                return {**native("reviewer-2"), "review": {**result, "reason": "Human security decision required."}}
            if case == "outer_accept_hold":
                return {**native("reviewer-2"), "controller": {"block_class": "security_hold"}, "review": result}
        elif case in {"ordinary_state_hold", "ordinary_receipt_hold"}:
            result.update(verdict="ACCEPT", reason="No security issues found.")
        elif case not in {"arbitrary", "unknown_reason", "security_hold"}:
            first_input_bytes = sum(len(value.encode("utf-8")) for value in evidence_text.values())
            result.update(reason_code="evidence_required", missing_evidence=["missing.json"],
                          reason="Human security decision required." if case == "mixed_hold"
                          else review_evidence.EVIDENCE_ONLY_REASON)
        elif case == "unknown_reason":
            # An unfamiliar structured transport outcome has no recovery meaning.
            return {**native("reviewer-1"), "review": {**result, "reason_code": "unknown",
                                                       "missing_evidence": ["missing.json"]}}
        elif case == "security_hold":
            return {"status": "HOLD", "reason": "security HOLD"}
        outcome = {**native(f"reviewer-{len(reviews)}"), "review": _review(result, task_id, target, evidence_refs)}
        if case == "controller_hold":
            outcome["audit"]["hold_reason"] = "controller requires a human security decision"
        return outcome

    monkeypatch.setattr(delivery, "review_patch", reviewer)

    def run():
        return check.run(root, lambda: True, mission_context=lambda: mission_facts, require_mission_grant=True)

    initial = run()
    target = next(row["review_candidate"]["target"] for row in initial["advance"]["attempts"] if row["stage"] == "test")
    assert reviews == []
    original_stage = packet.parent / "review-evidence" / "review"
    if case == "recovery":
        stage(original_stage, target, head, {"original.json": "original reproducible evidence"})
        original_path = original_stage / "original.json"
        original_path.write_bytes(b"not the declared artifact")
        assert next(row for row in run()["advance"]["routes"] if row["stage"] == "review")["status"] == "HOLD"
        assert reviews == []
    stage(original_stage, "f" * 64, head, {"original.json": "original reproducible evidence"})
    assert next(row for row in run()["advance"]["routes"] if row["stage"] == "review")["status"] == "HOLD"
    assert reviews == []
    stage(original_stage, target, head, {"original.json": "original reproducible evidence"})
    state_path = packet.parent / "run-state.md"
    if case == "ordinary_state_hold":
        source = state_path.read_bytes()
        state = delivery._read_state(state_path)
        state["block_class"] = "security"
        status._save_advance_state(state_path, source, status._section_match(source.decode(), "routing observations"), state)
    blocked = run()
    first = next(row for row in blocked["advance"]["attempts"] if row["stage"] == "review")
    if case == "ordinary_state_hold":
        assert reviews == [target] and first["status"] == "HOLD"
        assert not blocked["review"]["candidate_for_commit"]
        assert "security" in first["hold_reason"]
        return
    if case == "ordinary_receipt_hold":
        assert first["status"] == "COMPLETED" and blocked["review"]["candidate_for_commit"]
        assert status.evaluate_many([packet])["packets"][0]["status"] == "COMPLETED"
        source = state_path.read_bytes()
        state = delivery._read_state(state_path)
        receipt_path = root / first["evidence_ref"]
        receipt = json.loads(receipt_path.read_bytes())
        receipt["native"]["review"]["reason"] = "Human security decision required."
        raw = json.dumps(receipt).encode("utf-8")
        receipt_path.write_bytes(raw)
        next(row for row in state["advance"]["attempts"] if row["stage"] == "review")["receipt_sha256"] = sha256(raw).hexdigest()
        status._save_advance_state(state_path, source, status._section_match(source.decode(), "routing observations"), state)
        row = status.evaluate_many([packet])["packets"][0]
        assert row["status"] == "HOLD"
        assert row["review"]["candidate_for_commit"] is False
        assert "Human security decision required." in row["review"]["reason"]
        return
    assert first["status"] == "HOLD" and reviews == [target]
    if case in {"mixed_hold", "controller_hold"}:
        assert first["block_class"] == "non_recoverable"
        assert "security decision" in first["hold_reason"]
        assert "evidence_gap" not in first
    assert first["observed_usage"] == {"mission": {"unit": "tokens", "used": 222_222},
                                       "slices": {"a": {"unit": "tokens", "used": "UNKNOWN"}}}
    blocked_receipt = root / first["evidence_ref"]
    original_bytes = blocked_receipt.read_bytes()
    state_path = packet.parent / "run-state.md"
    if case == "state_hold":
        source = state_path.read_bytes()
        state = delivery._read_state(state_path)
        state["human_decision_required"] = True
        status._save_advance_state(state_path, source, status._section_match(source.decode(), "routing observations"), state)
    state_before = state_path.read_bytes()
    manifest = root / "memory" / "launcher.json"
    if case == "retry_limit":
        mission_facts["slice_retry_usage"]["a"]["other_packet_attempts"] = 2
    if case == "expired":
        payload = payload.replace(b"2099-01-01", b"2026-12-02")
    manifest.write_text(json.dumps({
        "repo": str(root), "session": "controller", "head": head,
        "inventory": {"Ember": {"packet": packet.relative_to(root).as_posix(), "sha256": packet_digest,
                                "qualified_by": "fixture approved Ember", "evidence_recovery": {
                                    "worktree": str(worktree), "path": "counter.txt", "test": "test_counter.py",
                                    "profile": "gpt-6.1-terra"}},
                      "Mend": {"packet": mend.packet.relative_to(root).as_posix(), "sha256": mend.digest,
                               "qualified_by": "fixture approved Mend"}},
        "mission_facts": {key: value for key, value in mission_facts.items() if key != "grant_bytes"},
        "grant": payload.decode(), "wip_inventory": {"complete_at": datetime.now(timezone.utc).isoformat(),
                                                     "units": [unit]},
    }), encoding="utf-8")
    args = ["--repo", str(root), "--launcher-context", str(manifest),
            "--context-sha256", sha256(manifest.read_bytes()).hexdigest(), "--completed-task", "Ember"]

    def invoke(action):
        code = controller.main(args)
        raw = json.loads(capsys.readouterr().out)
        assert raw["action"] == action, raw
        assert code == (2 if action == "hold" else 0)
        return raw

    resume_stage = packet.parent / "review-evidence" / "resume"
    if case == "recovery":
        invoke("hold")
        assert status.evaluate_many([packet])["packets"][0]["status"] == "HOLD"
        stage(resume_stage, target, head, {"original.json": "original reproducible evidence"})
        invoke("hold")
        stage(resume_stage, target, head, {"original.json": "modified prior evidence", "missing.json": "supplementary evidence"})
        invoke("hold")
        invoke("hold")
        for text in ("\u754c" * 6000, "\u754c" * ((_MAX_EVIDENCE_BYTES - first_input_bytes) // 3 + 1)):
            stage(resume_stage, target, head, {"original.json": "original reproducible evidence", "missing.json": text})
            assert len((resume_stage / "missing.json").read_bytes()) < 128_000
            assert "byte limit" in invoke("hold")["stop_reason"]
            assert state_path.read_bytes() == state_before
        assert state_path.read_bytes() == state_before
        assert reviews == [target]

    stage(resume_stage, target, head, {"original.json": "original reproducible evidence",
                                     "missing.json": "supplementary evidence"})
    if case in {"missing_accept_receipt", "mismatched_accept_receipt", "mismatched_accept_session"}:
        write_receipt = delivery._write_receipt

        def write_unverified_receipt(path, record):
            if record["stage"] != "resume":
                return write_receipt(path, record)
            if case == "mismatched_accept_session":
                return write_receipt(path, {**record, "native": {**record["native"], "session_id": "another-reviewer"}})
            digest = write_receipt(path, record)
            if case == "missing_accept_receipt":
                path.unlink()
            else:
                path.write_bytes(path.read_bytes() + b" ")
            return digest

        monkeypatch.setattr(delivery, "_write_receipt", write_unverified_receipt)
        result = run()
        resumed = next(row for row in result["advance"]["attempts"] if row["stage"] == "resume")
        assert resumed["status"] == "HOLD"
        assert resumed.get("review_decision") is None
        assert not result["review"]["candidate_for_commit"]
        invoke("hold")
        assert not list(mend.packet.parent.glob("dispatch-*.json"))
        return
    if case == "replayed_mismatched_session":
        assert run()["review"]["candidate_for_commit"]
        source = state_path.read_bytes()
        state = delivery._read_state(state_path)
        resumed = next(row for row in state["advance"]["attempts"] if row["stage"] == "resume")
        receipt_path = root / resumed["evidence_ref"]
        receipt = json.loads(receipt_path.read_bytes())
        receipt["native"]["session_id"] = "another-reviewer"
        raw = json.dumps(receipt).encode("utf-8")
        receipt_path.write_bytes(raw)
        resumed["receipt_sha256"] = sha256(raw).hexdigest()
        status._save_advance_state(state_path, source, status._section_match(source.decode(), "routing observations"), state)
        assert "bound native receipt" in invoke("hold")["stop_reason"]
        assert not list(mend.packet.parent.glob("dispatch-*.json"))
        return
    if case in {"completed_mismatched_claim", "completed_mismatched_packet"}:
        assert invoke("dispatched")["dispatched_task_id"] == "Mend"
        assert invoke("no_change")["dispatched_task_id"] is None
        if case == "completed_mismatched_claim":
            marker, = (root / "memory").glob("codex-mission.wip-*.used")
            claim = json.loads(marker.read_bytes())
            marker.write_text(json.dumps({**claim, "task_id": "Ember"}), encoding="utf-8")
            assert "WIP claim belongs to a different continuation" in invoke("hold")["stop_reason"]
        else:
            result_path, = (root / "memory").glob("*.completion-*.result")
            result = json.loads(result_path.read_bytes())
            result["continuation"]["packet_sha256"] = "0" * 64
            result_path.write_text(json.dumps(result), encoding="utf-8")
            assert "completion result does not bind" in invoke("hold")["stop_reason"]
        assert len(list(mend.packet.parent.glob("dispatch-*.json"))) == 1
        return
    if case == "revoked":
        (root / "memory" / "codex-mission.revoked").touch()
    if case == "tampered_receipt":
        blocked_receipt.write_bytes(original_bytes + b" ")
    if case == "changed_patch":
        (worktree / "counter.txt").write_text("3\n", encoding="utf-8")
    if case in {"contradictory_accept", "outer_accept_hold", "legacy_accept_hold"}:
        if case == "legacy_accept_hold":
            run()
            source = state_path.read_bytes()
            state = delivery._read_state(state_path)
            resumed = next(row for row in state["advance"]["attempts"] if row["stage"] == "resume")
            receipt_path = root / resumed["evidence_ref"]
            receipt = json.loads(receipt_path.read_bytes())
            receipt["native"]["review"]["reason"] = "Human security decision required."
            raw = json.dumps(receipt).encode("utf-8")
            receipt_path.write_bytes(raw)
            resumed["receipt_sha256"] = sha256(raw).hexdigest()
            status._save_advance_state(state_path, source, status._section_match(source.decode(), "routing observations"), state)
        response = invoke("hold")
        assert "security" in response["stop_reason"]
        if case != "legacy_accept_hold":
            attempts = delivery._read_state(state_path)["advance"]["attempts"]
            assert next(row for row in attempts if row["stage"] == "resume")["status"] == "HOLD"
        invoke("hold")
        assert reviews == [target, target]
        assert not list(mend.packet.parent.glob("dispatch-*.json"))
        assert mend_state.read_bytes() == mend_before
        return
    if case in {"missing_test_receipt", "corrupt_test_receipt"}:
        assert any(row.get("review_decision") == "ACCEPT_FOR_COMMIT" for row in run()["advance"]["attempts"])
        test_receipt = root / next(row["evidence_ref"] for row in initial["advance"]["attempts"] if row["stage"] == "test")
        if case == "missing_test_receipt":
            test_receipt.unlink()
        else:
            test_receipt.write_bytes(test_receipt.read_bytes() + b" ")
        invoke("hold")
        assert reviews == [target, target]
        assert not list(mend.packet.parent.glob("dispatch-*.json"))
        return
    if case != "recovery" and not case.startswith("crash_"):
        invoke("hold")
        assert reviews == [target]
        assert (packet.parent / "run-state.md").read_bytes() == state_before
        assert not list(mend.packet.parent.glob("dispatch-*.json"))
        return
    if case.startswith("crash_"):
        continue_ready = controller.StopController._continue_ready
        allow_dispatch = controller._WipDispatchAdmission.allow_dispatch

        class ControllerInterrupted(BaseException):
            pass

        dispatched_before_crash = case in {"crash_after_dispatch", "crash_after_dispatched_mismatched_claim"}

        def crash_before_result(*args, **kwargs):
            if dispatched_before_crash:
                assert continue_ready(*args, **kwargs)["task_id"] == "Mend"
            raise ControllerInterrupted("fixture controller interruption")

        def crash_after_claim(admission):
            allowed = allow_dispatch(admission)
            if allowed and admission.claimed:
                raise ControllerInterrupted("fixture controller interruption")
            return allowed

        with monkeypatch.context() as context:
            if case in {"crash_after_claim", "crash_after_mismatched_claim"}:
                context.setattr(controller._WipDispatchAdmission, "allow_dispatch", crash_after_claim)
            else:
                context.setattr(controller.StopController, "_continue_ready", crash_before_result)
            with pytest.raises(ControllerInterrupted, match="fixture controller interruption"):
                controller.main(args)
        assert len(list((root / "memory").glob("*.completion-*"))) == 1
        assert len(list(mend.packet.parent.glob("dispatch-*.json"))) == dispatched_before_crash
        if case == "crash_after_dispatched_mismatched_claim":
            marker, = (root / "memory").glob("codex-mission.wip-*.used")
            claim = json.loads(marker.read_bytes())
            marker.write_text(json.dumps({**claim, "task_id": "Ember"}), encoding="utf-8")
            assert "WIP claim belongs to a different continuation" in invoke("hold")["stop_reason"]
            assert len(list(mend.packet.parent.glob("dispatch-*.json"))) == 1
            assert reviews == [target, target]
            return
        if case in {"crash_after_claim", "crash_after_mismatched_claim"}:
            marker, = (root / "memory").glob("codex-mission.wip-*.used")
            assert mend_state.read_bytes() == mend_before
            if case == "crash_after_mismatched_claim":
                claim = json.loads(marker.read_bytes())
                marker.write_text(json.dumps({**claim, "task_id": "Ember"}), encoding="utf-8")
                invoke("hold")
                assert not list(mend.packet.parent.glob("dispatch-*.json"))
                assert mend_state.read_bytes() == mend_before
                return
    if case != "crash_after_dispatch":
        assert invoke("dispatched")["dispatched_task_id"] == "Mend"
    assert invoke("no_change")["dispatched_task_id"] is None
    assert reviews == [target, target]
    assert blocked_receipt.read_bytes() == original_bytes
    settled = delivery._read_state(packet.parent / "run-state.md")["advance"]["attempts"]
    assert next(row for row in settled if row["stage"] == "review") == first
    resumed = next(row for row in settled if row["stage"] == "resume")
    assert resumed["review_decision"] == "ACCEPT_FOR_COMMIT"
    assert resumed["review_evidence"]["resumes"] == first["attempt_id"]
    assert resumed["review_evidence"]["sha256"] != first["review_evidence"]["sha256"]
    assert status.evaluate_many([packet])["packets"][0]["status"] == "COMPLETED"
    if case == "recovery":
        monkeypatch.chdir(root)
        assert status.main(["--unit", "Ember=memory/Ember/task-packet.md"]) == 0
        assert json.loads(capsys.readouterr().out) == [["Ember", "COMPLETED", ""]]
    mend_receipt, = mend.packet.parent.glob("dispatch-*.json")
    assert json.loads(mend_receipt.read_bytes())["preflight"]["status"] == "COMPLETED"
    if case == "crash_after_dispatch":
        mend_receipt.unlink()
        invoke("hold")
        assert not list(mend.packet.parent.glob("dispatch-*.json"))
        assert reviews == [target, target]


@pytest.mark.parametrize("used", [222_222, None])
def test_monitor_relaxes_only_token_limits(used):
    spec = specification()
    spec["budget_mode"] = "monitor"
    spec["mission_budget"]["limit"] = 200_523
    spec["slices"][0]["budget"]["limit"] = 80_000
    inputs = {"mission_usage": usage(used) if used is not None else None,
              "slice_usage": {"a": usage(used)} if used is not None else None}
    rows = [request() | {"estimated_usage": None}]
    result = evaluate(spec, requests=rows, **inputs)
    assert result["decision"] == "START"
    observed = used if used is not None else "UNKNOWN"
    assert result["observed_usage"] == {"mission": {"unit": "tokens", "used": observed},
                                        "slices": {"a": {"unit": "tokens", "used": observed}}}
    assert evaluate(spec, requests=rows, **inputs, revoked=True)["decision"] == "MISSION_HOLD"
    assert evaluate(spec, requests=rows, **inputs, global_hold=True)["decision"] == "MISSION_HOLD"
    assert evaluate(spec, requests=[rows[0] | {"paths": ["protected.txt"]}], **inputs)["decision"] == "STOP"
    assert evaluate(spec | {"expires_at": "2026-12-19T00:00:00Z"}, requests=rows, **inputs)["decision"] == "MISSION_HOLD"
    assert evaluate(spec | {"budget_mode": "hard"}, requests=rows, **inputs)["decision"] == "MISSION_HOLD"
    assert evaluate(spec | {"budget_mode": "invalid"}, requests=rows, **inputs)["decision"] == "MISSION_HOLD"
    credits = spec | {"mission_budget": {"unit": "credits", "limit": 1, "unknown": "hold"}}
    assert evaluate(credits, requests=rows, mission_usage=usage(2, "credits"))["decision"] == "MISSION_HOLD"
