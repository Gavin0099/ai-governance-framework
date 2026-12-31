from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from threading import Barrier

import pytest

from governance_tools import orchestrator_delivery as delivery
from governance_tools.orchestrator_packet import materialize_packet
from runtime_hooks.core._bound_session_start import MEMORY_DELIVERY_OPT_IN, memory_delivery_opt_in_path
from runtime_hooks.core._canonical_closeout import (
    build_canonical_closeout,
    write_canonical_closeout,
    write_closeout_completion_marker,
    write_session_envelope,
)


def git(root, *args):
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, encoding="utf-8", check=True)
    return proc.stdout.strip()


def test_pytest_review_receipt_missing_rc_and_stdout_raises_for_rc_first(tmp_path):
    (tmp_path / "test_product.py").write_text("def test_product(): pass\n", encoding="utf-8")
    test_files = ("test_product.py",)
    files_digest = delivery._files_digest(delivery._scoped_files(tmp_path, set(test_files)))
    evidence = {"candidate_sha256": "unused", "checks": {"status": "PASS", "attempts": [{}]}}

    with pytest.raises(KeyError) as exc:
        delivery._review_test_evidence(tmp_path, evidence, set(), test_files, files_digest, [], patch="")
    assert exc.value.args == ("rc",)


@pytest.fixture
def product(tmp_path, plan_policy):
    root = tmp_path / "product"
    root.mkdir()
    git(root, "init")
    git(root, "config", "core.autocrlf", "false")
    (root / ".gitattributes").write_bytes(b"counter.txt text eol=lf\ntest_counter.py text eol=lf\n")
    (root / "counter.txt").write_bytes(b"1\n")
    (root / "fixed.txt").write_bytes(b"unchanged\n")
    (root / "extra.txt").write_bytes(b"unrelated\n")
    (root / "test_counter.py").write_text(
        "from pathlib import Path\n\n"
        "def test_counter_increases():\n"
        "    value = int(Path('counter.txt').read_text())\n"
        "    assert value != -2, '[Errno 13] Permission denied while reading fixture'\n"
        "    assert value > 1\n", encoding="utf-8", newline="\n",
    )
    git(root, "add", "--", ".gitattributes", "counter.txt", "fixed.txt", "extra.txt", "test_counter.py")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "product")
    head = git(root, "rev-parse", "HEAD")
    candidate = tmp_path / "named engineering worktree"
    git(root, "worktree", "add", "--detach", str(candidate), head)
    (root / "memory").mkdir()
    return root.resolve(), candidate.resolve(), head


def route(stage, operation, role, paths, *dependencies, repair_for=None, repair_on_test_failure=False):
    tier, profile, effort = ("T0", "deterministic", None) if operation == "test_candidate" else (
        "T2", "gpt-6.1-terra", "medium",
    )
    data = {
        "stage": stage, "operation": operation, "role": role, "tier": tier, "task": f"Deliver {stage}",
        "provider": "openai", "write_paths": paths, "risk_level": "L1", "budget_remaining": 2,
        "depends_on": [{"stage": parent, "role": parent_role} for parent, parent_role in dependencies],
        "candidates": [{"id": profile, "provider": "openai", "model": profile, "effort": effort, "tier": tier,
                        "allowed": True, "available": True, "estimated_cost": 1}],
    }
    if repair_for is not None:
        data["repair_for"] = {"stage": repair_for, "role": "reviewer"}
        if repair_on_test_failure:
            data["repair_on_test_failure"] = True
    return data


def make_plan(product, repair=False, *, parallel=False, repair_on_test_failure=False, extra_path=None):
    root, _, head = product
    routes = [route("implement", "implement_patch", "implementer", ["counter.txt"])]
    paths = ["counter.txt"]
    if parallel:
        routes.append(route("implement-other", "implement_patch", "implementer", ["fixed.txt"]))
        paths.append("fixed.txt")
    if extra_path:
        paths.append(extra_path)
    parents = [(item["stage"], item["role"]) for item in routes]
    routes.extend([
        route("test", "test_candidate", "tester", [], *parents),
        route("review", "review_candidate", "reviewer", [], ("test", "tester")),
    ])
    if repair:
        routes.extend([
            route("correct", "implement_patch", "implementer", ["counter.txt"], ("review", "reviewer"),
                  repair_for="review", repair_on_test_failure=repair_on_test_failure),
            route("retest", "test_candidate", "tester", [], ("correct", "implementer"), repair_for="review", repair_on_test_failure=repair_on_test_failure),
            route("rereview", "review_candidate", "reviewer", [], ("retest", "tester"), repair_for="review", repair_on_test_failure=repair_on_test_failure),
        ])
    return materialize_packet(
        repo_root=root, output_dir=root / "memory" / "cfi-delivery", task_id="counter-improvement",
        requirement="Increase the product counter.", done="A verified increase has an independent review.",
        routes=routes, controller_thread_id="main-thread", controller_invocation_id="main-invocation",
        allowed_paths=tuple(paths), allowed_profiles=("gpt-6.1-terra",), expected_head=head,
    )


def advance(product, packet, *, allow_repair=False, paths=("counter.txt",), **callbacks):
    root, candidate, head = product
    return delivery.advance_delivery(
        Path(packet["task_packet"]), repo_root=root, worktree=candidate, expected_head=head,
        approved_packet_sha256=packet["packet_sha256"], approved_paths=paths,
        approved_profiles=("gpt-6.1-terra",), test_files=("test_counter.py",), allow_repair=allow_repair,
        **callbacks,
    )


def patch(old, new, path="counter.txt"):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n")


def _scratch_cleanup(command):
    return command[1:3] == ["-I", "-c"] and "os.listdir(sys.argv[1])" in command[3]


@pytest.mark.parametrize("case", ["accepted", "repair", "unsafe_path", "sandbox_block", "test_failure", "blocked_review"])
def test_bounded_product_flow_with_real_git_and_t0_oracle(product, monkeypatch, case):
    root, candidate, head = product
    plan = make_plan(product, repair=case in {"repair", "accepted"})
    launched = []
    git_exe = shutil.which("git")

    scratches = []

    def sandbox(_cwd, _git_exe, command=None, *, scratch=None):
        if command is not None:
            assert scratch is not None and scratch.is_dir()
            assert candidate.resolve() not in scratch.parents and root.resolve() not in scratch.parents
            scratches.append(scratch)
            return command
        assert scratch is None
        return [git_exe, "--version"] if case == "sandbox_block" else [git_exe, "rev-parse", "HEAD"]

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    if case == "accepted":
        memory_delivery_opt_in_path(root, "codex").write_bytes(MEMORY_DELIVERY_OPT_IN)
        session = "65fe0ce6-89a2-4f43-92a9-3b2750489610"
        write_session_envelope(session, root, provider="codex", bound_consumer_root=root)
        closeout = build_canonical_closeout(
            session_id=session, closed_at=datetime.now(timezone.utc).isoformat(),
            candidate_payload={"task_intent": "Inspect the current counter",
                               "work_summary": "Confirmed its previously stored value",
                               "tools_used": [], "artifacts_referenced": ["counter.txt"], "open_risks": []},
            existing_artifacts=frozenset({"counter.txt"}), runtime_signals={},
        )
        assert closeout["closeout_status"] == "valid"
        canonical_path = write_canonical_closeout(closeout, root)
        write_closeout_completion_marker(
            session, root, [canonical_path],
            canonical_closeout_sha256=hashlib.sha256(canonical_path.read_bytes()).hexdigest(),
            session_binding_verified=True,
        )

    def response(role):
        launched.append(role)
        session = f"{role}-{len(launched)}"
        return {"status": "COMPLETED", "session_id": session, "reason": None,
                "transport": {"thread_started": {"thread_id": session},
                              "turn_completed": {"type": "turn.completed"}},
                "audit": {"final_profile": "gpt-6.1-terra", "final_effort": "medium", "model_verified": True}}

    def implement(*, allowed_paths, excluded_sessions, task, **kwargs):
        assert allowed_paths == ("counter.txt",)
        assert "main-thread" in excluded_sessions
        assert ("[WORKING_STATE_DATA]" in task) == (case == "accepted")
        assert "Confirmed its previously stored value" not in task
        attempt = response("implementer")
        if case == "unsafe_path":
            diff = patch("unchanged", "forbidden", "fixed.txt")
        elif case == "test_failure":
            diff = patch(1, 0)
        elif "previous verified review findings" in task:
            assert "increase to 3" in task
            diff = patch(2, 3)
        else:
            diff = patch(1, 2)
        return {**attempt, "patch": diff}

    def review(*, target, patch, evidence_refs, evidence_text, excluded_sessions, task_id, **kwargs):
        assert all(name in excluded_sessions for name in ("main-thread", "implementer-1"))
        assert json.loads(evidence_text[evidence_refs[0]])["summary"]["passed"] == 1
        attempt = response("reviewer")
        verdict = "ACCEPT"
        if case == "repair" and "+2\n" in patch:
            verdict = "CHANGES_REQUESTED"
        if case == "blocked_review":
            verdict = "BLOCKED"
        return {**attempt, "review": {
            "task_id": task_id, "target": target, "verdict": verdict, "reason": "Review outcome",
            "inspected_evidence_refs": list(evidence_refs),
            "findings": [{"severity": "P1", "file": "counter.txt", "issue": "increase to 3",
                          "recommendation": "set the counter to 3"}] if verdict == "CHANGES_REQUESTED" else [],
        }}

    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    allow_repair = case in {"repair", "accepted"}
    result = advance(product, plan, allow_repair=allow_repair)
    outcomes = {item["stage"]: item["status"] for item in result["advance"]["routes"]}
    assert not result["commit_authorized"] and not result["push_authorized"]
    assert (root / "counter.txt").read_text(encoding="utf-8").strip() == "1"
    assert git(candidate, "diff", "--cached") == ""
    if case in {"repair", "accepted"}:
        assert result["review"]["candidate_for_commit"], json.dumps(result["advance"], indent=2)
        assert outcomes["test"] == "COMPLETED"
        assert scratches and not any(path.exists() for path in scratches)
        assert outcomes["correct"] == ("COMPLETED" if case == "repair" else "SKIPPED")
        assert outcomes["rereview"] == ("COMPLETED" if case == "repair" else "SKIPPED")
        assert (candidate / "counter.txt").read_text(encoding="utf-8").strip() == ("3" if case == "repair" else "2")
        assert len(launched) == (4 if case == "repair" else 2)
        assert advance(product, plan, allow_repair=allow_repair) == result
        assert len(launched) == (4 if case == "repair" else 2)
        if case == "accepted":
            for attempt in result["advance"]["attempts"]:
                receipt = root / attempt["evidence_ref"]
                original = receipt.read_bytes()
                receipt.write_bytes(original + b" ")
                with pytest.raises(ValueError, match="receipt bytes differ"):
                    advance(product, plan, allow_repair=allow_repair)
                receipt.write_bytes(original)
            counter = candidate / "counter.txt"
            canonical_patch, original_identity = delivery._bound_snapshot(candidate, head, {"counter.txt"})
            assert counter.read_bytes() == b"2\n"
            counter.write_bytes(b"2\r\n")
            normalized_patch, changed_identity = delivery._bound_snapshot(candidate, head, {"counter.txt"})
            assert normalized_patch == canonical_patch
            assert changed_identity != original_identity
            with pytest.raises(ValueError, match="bytes|last controller-applied candidate"):
                advance(product, plan, allow_repair=allow_repair)
            counter.write_bytes(b"2\n")
            product_test = candidate / "test_counter.py"
            prior_status = git(candidate, "status", "--porcelain")
            product_test.write_bytes(product_test.read_bytes().replace(b"\n", b"\r\n"))
            git(candidate, "add", "--", "test_counter.py")
            assert git(candidate, "diff", "--cached") == ""
            assert git(candidate, "status", "--porcelain") == prior_status
            with pytest.raises(ValueError, match="product test bytes differ"):
                advance(product, plan, allow_repair=allow_repair)
            assert launched == ["implementer", "reviewer"]
    else:
        assert not result["review"]["candidate_for_commit"]
        assert len(launched) == {"unsafe_path": 1, "sandbox_block": 0, "test_failure": 1, "blocked_review": 2}[case]
        assert (candidate / "fixed.txt").read_text(encoding="utf-8").strip() == "unchanged"
        assert outcomes["review"] in {"BLOCKED", "HOLD"}


def native_completed(session, **payload):
    return {
        "status": "COMPLETED", "session_id": session, "reason": None,
        "transport": {"thread_started": {"thread_id": session},
                      "turn_completed": {"type": "turn.completed"}},
        "audit": {"final_profile": "gpt-6.1-terra", "final_effort": "medium", "model_verified": True},
        **payload,
    }


def accept_review(session, task_id, target, evidence_refs):
    return native_completed(session, review={
        "task_id": task_id, "target": target, "verdict": "ACCEPT", "reason": "Exact tested candidate reviewed",
        "inspected_evidence_refs": list(evidence_refs), "findings": [],
    })


@pytest.mark.parametrize("case", ["combined", "one_held", "base_drift", "join_drift", "join_mode_drift"])
def test_independent_implementations_overlap_and_join_at_product_test(product, monkeypatch, case):
    root, candidate, head = product
    if case == "join_mode_drift":
        if os.name == "nt":
            pytest.skip("Git executable-bit drift requires POSIX file modes")
        git(candidate, "config", "core.filemode", "true")
    extra_path = "extra.txt" if case in {"join_drift", "join_mode_drift"} else None
    plan = make_plan(product, parallel=True, extra_path=extra_path)
    overlap = Barrier(2, timeout=15)
    proposals = []
    reviews = []
    test_commands = []

    def sandbox(_cwd, git_exe, command=None, **_kwargs):
        if command is None:
            return [git_exe, "rev-parse", "HEAD"]
        if _scratch_cleanup(command):
            return command
        test_commands.append(command)
        return command

    def implement(*, cwd, allowed_paths, **_kwargs):
        (path,) = allowed_paths
        assert cwd == candidate
        assert git(candidate, "rev-parse", "HEAD") == head
        assert (candidate / "counter.txt").read_bytes() == b"1\n"
        assert (candidate / "fixed.txt").read_bytes() == b"unchanged\n"
        proposals.append(path)
        overlap.wait()
        if path == "fixed.txt" and case == "one_held":
            return {"status": "HOLD", "reason": "native worker unavailable"}
        if path == "fixed.txt" and case == "base_drift":
            (candidate / path).write_bytes(b"external edit\n")
        diff = patch(1, 2) if path == "counter.txt" else patch("unchanged", "updated", path)
        return native_completed(f"worker-{path}", patch=diff)

    def review(*, task_id, target, patch, evidence_refs, excluded_sessions, **_kwargs):
        reviews.append(target)
        assert {f"worker-{path}" for path in proposals} <= set(excluded_sessions)
        assert "+2\n" in patch and "+updated\n" in patch
        return accept_review("independent-reviewer", task_id, target, evidence_refs)

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    paths = ("counter.txt", "fixed.txt")
    if extra_path:
        original_apply = delivery._apply

        def apply_with_external_drift(worktree, joined_patch, writable, *, check_only=False):
            if not check_only:
                if case == "join_mode_drift":
                    (worktree / extra_path).chmod(0o755)
                else:
                    (worktree / extra_path).write_bytes(b"unexpected edit\n")
            original_apply(worktree, joined_patch, writable, check_only=check_only)

        monkeypatch.setattr(delivery, "_apply", apply_with_external_drift)
        paths += (extra_path,)
    result = advance(product, plan, paths=paths)
    outcomes = {item["stage"]: item["status"] for item in result["advance"]["routes"]}
    assert sorted(proposals) == ["counter.txt", "fixed.txt"]
    assert git(candidate, "diff", "--cached") == ""
    assert (root / "counter.txt").read_bytes() == b"1\n"
    assert (root / "fixed.txt").read_bytes() == b"unchanged\n"
    if case == "combined":
        assert result["review"]["candidate_for_commit"], outcomes
        receipts = {
            item["stage"]: json.loads((root / item["evidence_ref"]).read_text(encoding="utf-8"))
            for item in result["advance"]["attempts"]
        }
        first, second = receipts["implement"], receipts["implement-other"]
        assert first["base_commit"] == second["base_commit"] == head
        assert first["base_patch_sha256"] == second["base_patch_sha256"]
        assert first["base_files_sha256"] == second["base_files_sha256"]
        assert first["write_paths"] == ["counter.txt"] and second["write_paths"] == ["fixed.txt"]
        assert len(receipts["test"]["integrated_proposals"]) == 2
        assert receipts["test"]["candidate_sha256"] == reviews[0]
        assert advance(product, plan, paths=paths) == result
        assert len(proposals) == 2 and len(reviews) == len(test_commands) == 1
    elif extra_path:
        assert outcomes == {"implement": "COMPLETED", "implement-other": "COMPLETED",
                            "test": "HOLD", "review": "BLOCKED"}
        assert not reviews and not test_commands and not result["review"]["candidate_for_commit"]
        held = next(item for item in result["advance"]["attempts"] if item["stage"] == "test")
        assert f"out-of-scope change: {extra_path}" in held["reason"]
        if case == "join_mode_drift":
            assert "new mode 100755" in git(candidate, "diff", "--", extra_path)
        else:
            assert (candidate / extra_path).read_bytes() == b"unexpected edit\n"
        with pytest.raises(ValueError, match=f"out-of-scope change: {extra_path}"):
            advance(product, plan, paths=paths)
    else:
        assert not reviews and not result["review"]["candidate_for_commit"]
        assert outcomes["implement-other"] == "HOLD" and outcomes["test"] == "BLOCKED"
        if case == "one_held":
            assert outcomes["implement"] == "COMPLETED"
        assert (candidate / "counter.txt").read_bytes() == b"1\n"
        expected_fixed = b"external edit\n" if case == "base_drift" else b"unchanged\n"
        assert (candidate / "fixed.txt").read_bytes() == expected_fixed


@pytest.mark.parametrize("case", ["fixed", "still_failing", "environment", "runner_error", "ambiguous"])
def test_product_assertions_repair_once_and_retest_before_independent_review(product, monkeypatch, case):
    root, candidate, _ = product
    plan = make_plan(product, repair=True, repair_on_test_failure=True)
    launches = []
    test_runs = []

    def sandbox(_cwd, git_exe, command=None, **_kwargs):
        if command is None:
            return [git_exe, "rev-parse", "HEAD"]
        if _scratch_cleanup(command):
            return command
        test_runs.append(command)
        if case == "runner_error":
            return [sys.executable, "-c", "raise PermissionError('unavailable test environment')"]
        if case == "ambiguous":
            return [sys.executable, "-c", "print('1 failed in 0.01s'); raise SystemExit(1)"]
        return command

    def implement(*, task, allowed_paths, **_kwargs):
        assert allowed_paths == ("counter.txt",)
        if "verified product test failures" in task:
            assert "test_counter.py::test_counter_increases" in task
            assert "assert 0 > 1" in task
            assert (candidate / "counter.txt").read_bytes() == b"0\n"
            launches.append("repair")
            return native_completed("repairer", patch=patch(0, 2 if case == "fixed" else -1))
        launches.append("implement")
        return native_completed("implementer", patch=patch(1, -2 if case == "environment" else 0))

    def review(*, target, patch, evidence_refs, evidence_text, excluded_sessions, task_id, **_kwargs):
        assert case == "fixed"
        assert len(test_runs) == 2 and "+2\n" in patch
        assert {"implementer", "repairer"} <= set(excluded_sessions)
        assert json.loads(evidence_text[evidence_refs[0]])["summary"]["passed"] == 1
        launches.append("review")
        return accept_review("independent-reviewer", task_id, target, evidence_refs)

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    result = advance(product, plan, allow_repair=True)
    outcomes = {item["stage"]: item["status"] for item in result["advance"]["routes"]}
    assert outcomes["review"] == "BLOCKED"
    if case in {"fixed", "still_failing"}:
        assert outcomes["test"] == "FAILED" and outcomes["correct"] == "COMPLETED", outcomes
        attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "test")
        receipt = json.loads((root / attempt["evidence_ref"]).read_text(encoding="utf-8"))
        assert attempt["failure_kind"] == "product_test_failure"
        assert receipt["product_test_failure"]["failed_tests"] == ["test_counter.py::test_counter_increases"]
        assert len(test_runs) == 2
        if case == "fixed":
            assert launches == ["implement", "repair", "review"]
            assert (outcomes["retest"], outcomes["rereview"]) == ("COMPLETED", "COMPLETED")
        else:
            assert launches == ["implement", "repair"]
            assert (outcomes["retest"], outcomes["rereview"]) == ("FAILED", "BLOCKED")
    else:
        assert outcomes["test"] == "HOLD"
        assert outcomes["correct"] != "COMPLETED"
        # An unqualified outcome is retried once on the same candidate, never re-implemented.
        assert launches == ["implement"] and len(test_runs) == 2
        attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "test")
        receipt = json.loads((root / attempt["evidence_ref"]).read_text(encoding="utf-8"))
        assert len(receipt["unqualified_test_runs"]) == 1
        assert receipt["unqualified_test_runs"][0]["status"] != "COMPLETED"
    assert result["review"]["candidate_for_commit"] == (case == "fixed")
    assert advance(product, plan, allow_repair=True) == result


@pytest.mark.parametrize("allowed_runs", [0, 1], ids=["first-launch", "retry"])
def test_pytest_launch_rechecks_dispatch_guard(product, monkeypatch, allowed_runs):
    plan = make_plan(product)
    admitted = True
    runs = []
    first_audit = {"status": "FAILED", "attempts": [{"stderr": "runner unavailable"}]}

    def sandbox(_cwd, _git_exe, command=None, **_kwargs):
        nonlocal admitted
        if command is not None and len(runs) == allowed_runs:
            admitted = False
        return command

    def run(_worktree, command, *, expected=None, **_kwargs):
        if expected is not None:
            return {"status": "COMPLETED"}
        runs.append(command)
        return first_audit

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "_run_t0", run)
    monkeypatch.setattr(delivery, "_clear_scratch", lambda _w, _g, _p, scratch: scratch.rmdir() is None)
    monkeypatch.setattr(delivery, "request_patch", lambda **_: native_completed("worker", patch=patch(1, 2)))

    result = advance(product, plan, dispatch_guard=lambda: admitted)
    attempt = next(row for row in result["advance"]["attempts"] if row["stage"] == "test")
    assert attempt["status"] == "HOLD"
    assert len(runs) == allowed_runs
    assert "admission expired or revoked" in attempt["reason"]
    receipt = json.loads((product[0] / attempt["evidence_ref"]).read_bytes())
    if allowed_runs:
        assert receipt["checks"] == first_audit
        assert receipt["unqualified_test_runs"] == [first_audit]
    else:
        assert "checks" not in receipt


@pytest.mark.parametrize("initial_failure", [False, True], ids=["first-launch", "retry"])
def test_unconfirmed_pytest_cleanup_blocks_retry_and_stop_peer(product, monkeypatch, initial_failure):
    from unittest.mock import Mock

    from governance_tools import codex_stop_controller as stop
    from governance_tools.model_select_dispatch import _NativeProcessTreeUnconfirmed

    root, worktree, head = product
    plan = make_plan(product)
    path = Path(plan["task_packet"])
    admission = Mock()
    admission.admit.return_value = {"allowed": True, "decision": "finish"}
    check = stop.Delivery(path, plan["packet_sha256"], head, worktree, "counter.txt",
                          "test_counter.py", "gpt-6.1-terra", lambda: True, admission)
    task = "counter-improvement"
    controller = stop.StopController(root, "main-thread", root / "request", {task: check, "peer": check},
                                     lambda: True, limit=2, expires_at=float("inf"))
    monkeypatch.setattr(controller, "next_check", lambda completed: "peer" if completed else task)
    event = dict(hook_event_name="Stop", cwd=str(root), session_id="main-thread", turn_id="turn")
    launches = []
    execute = delivery._run_bounded_codex

    def run(command, *args, **kwargs):
        if command[0] != "fixture-oracle":
            return execute(command, *args, **kwargs)
        if "pytest" not in command:
            return subprocess.CompletedProcess(command, 0, head + "\n", "")
        launches.append(command)
        if len(launches) == 1 and initial_failure:
            return subprocess.CompletedProcess(command, 2, "no tests ran in 0.02s\n", "")
        raise _NativeProcessTreeUnconfirmed(command, 120)

    monkeypatch.setattr(delivery, "_run_bounded_codex", run)
    monkeypatch.setattr(delivery, "_sandbox", lambda _w, _g, command=None, **_: ["fixture-oracle", *(command or [])])
    monkeypatch.setattr(delivery, "_clear_scratch", lambda _w, _g, _p, scratch: scratch.rmdir() is None)
    monkeypatch.setattr(delivery, "request_patch", lambda **_: native_completed("worker", patch=patch(1, 2)))
    assert controller.stop({**event, "stop_hook_active": False})["decision"] == "block"
    result = controller.resume({"type": "item.completed", "item": {"type": "hook_prompt", "id": "prompt"}})
    attempt = next(row for row in result["advance"]["attempts"] if row["stage"] == "test")
    assert attempt["status"] == "HOLD"
    assert len(launches) == 1 + initial_failure
    receipt = json.loads((root / attempt["evidence_ref"]).read_bytes())
    audit = receipt["checks"]
    assert audit["hold_reason"] == "executor_timeout_unconfirmed_cleanup"
    timed_out, = audit["attempts"]
    assert timed_out["dispatch_uncertain"] is timed_out["timed_out"] is True
    assert timed_out["process_tree_stopped"] is False
    assert len(receipt.get("unqualified_test_runs", [])) == initial_failure
    assert controller.stop({**event, "stop_hook_active": True}) == {}
    assert not (root / "request-0.held").exists()
    assert not (root / "request-1").exists()


def test_resume_base_delivery_keeps_approved_wider_scope(product, monkeypatch):
    _, _, head = product
    plan = make_plan(product)
    path = Path(plan["task_packet"])
    wide = ("counter.txt", "extra.txt")
    receipt_calls = []
    execute = delivery._run_bounded_codex

    def review(**kwargs):
        receipt_calls.append(kwargs["target"])
        return accept_review("independent", kwargs["task_id"], kwargs["target"], kwargs["evidence_refs"])

    def run(command, *args, **kwargs):
        if command[0] != "fixture-oracle":
            return execute(command, *args, **kwargs)
        output = "1 passed in 0.02s\n" if "pytest" in command else head + "\n"
        return subprocess.CompletedProcess(command, 0, output, "")

    # Run the base delivery writer up to the review reservation, then reopen its ledger.
    from governance_tools import orchestrator_status as status

    source = "e0d6d821:governance_tools/orchestrator_delivery.py"
    base = {"__name__": "base_delivery"}
    framework = Path(__file__).resolve().parents[1]
    raw = subprocess.check_output(["git", "-c", f"safe.directory={framework.as_posix()}", "show", source],
                                  cwd=framework)
    exec(compile(raw, source, "exec"), base)

    def pause_before_review(packet, *, authorize, **kwargs):
        return status.advance(packet, authorize=lambda task, route, profile:
                              route["operation"] != "review_candidate" and authorize(task, route, profile), **kwargs)

    replacements = {
        "_run_bounded_codex": run,
        "_sandbox": lambda _w, _g, command=None, **_: ["fixture-oracle", *(command or [])],
        "_clear_scratch": lambda _w, _g, _p, scratch: scratch.rmdir() is None,
        "request_patch": lambda **_: native_completed("worker", patch=patch(1, 2)),
        "review_patch": review,
    }
    base.update(replacements, advance=pause_before_review)
    with monkeypatch.context() as legacy:
        legacy.setattr(delivery, "advance_delivery", base["advance_delivery"])
        partial = advance(product, plan, paths=wide)
    assert [row["status"] for row in partial["advance"]["attempts"]] == ["COMPLETED", "COMPLETED"]
    state_file = path.parent / "run-state.md"
    assert delivery._read_state(state_file)["advance"]["authority"]["paths"] == list(wide)
    before = state_file.read_bytes()
    for name, replacement in replacements.items():
        monkeypatch.setattr(delivery, name, replacement)
    with pytest.raises(ValueError, match="dispatch authority|approved allowlist"):
        advance(product, plan)
    assert state_file.read_bytes() == before
    assert not receipt_calls
    result = advance(product, plan, paths=wide)
    assert result["review"]["candidate_for_commit"]
    assert delivery._read_state(state_file)["advance"]["authority"]["paths"] == list(wide)
    assert len(receipt_calls) == 1


@pytest.mark.parametrize("stage", ["implement", "review", "correct"])
def test_model_launches_do_not_retry_inside_a_single_budget_debit(product, monkeypatch, stage):
    from governance_tools import model_select_dispatch as dispatcher

    plan = make_plan(product, repair=stage == "correct", repair_on_test_failure=stage == "correct")
    events, launches = [], []
    request_patch = delivery.request_patch

    def debit():
        events.append("debit")
        return True

    def guard():
        events.append("guard")
        return True

    def launch(*args, **kwargs):
        launches.append(events[-2:])
        events.append("launch")
        return {"rc": 1, "stderr": "ECONNRESET"}

    def implement(**kwargs):
        if stage == "implement" or "verified product test failures" in kwargs["task"]:
            return request_patch(**kwargs)
        return native_completed("implementer", patch=patch(1, 0 if stage == "correct" else 2))

    def sandbox(_cwd, git_exe, command=None, **_kwargs):
        return command if command is not None else [git_exe, "rev-parse", "HEAD"]

    monkeypatch.setenv("MODEL_SELECT_CODEX_BIN", "codex-worker-fixture")
    monkeypatch.setattr(dispatcher, "_live_executor", launch)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    result = advance(product, plan, allow_repair=stage == "correct", before_model=debit, dispatch_guard=guard)
    assert launches == [["debit", "guard"]]
    attempt = next(row for row in result["advance"]["attempts"] if row["stage"] == stage)
    assert attempt["status"] == "HOLD"
    receipt = json.loads((product[0] / attempt["evidence_ref"]).read_bytes())
    native_attempt, = receipt["native"]["audit"]["attempts"]
    assert native_attempt["failure_class"] == "transient"


def test_unowned_changes_and_unapproved_repair_fail_before_a_worker_starts(product):
    _, candidate, _ = product
    plan = make_plan(product, repair=True)
    with pytest.raises(ValueError, match="repair lane requires"):
        advance(product, plan)
    (candidate / "fixed.txt").write_text("outside scope", encoding="utf-8")
    with pytest.raises(ValueError, match="out-of-scope"):
        advance(product, plan, allow_repair=True)



def test_index_flags_cannot_hide_unapproved_tracked_changes(product):
    _, candidate, _ = product
    plan = make_plan(product, repair=False)
    git(candidate, "update-index", "--assume-unchanged", "fixed.txt")
    (candidate / "fixed.txt").write_bytes(b"hidden change\n")
    assert git(candidate, "status", "--porcelain") == ""
    with pytest.raises(ValueError, match="index flags"):
        advance(product, plan)


def test_terminal_summary_requires_a_real_positive_result():
    assert delivery._product_summary("1 passed in 0.10s\n")["verified_run"]
    assert delivery._product_summary("1 passed, 1 warning in 65.00s (0:01:05)\n")["verified_run"]
    assert not delivery._product_summary("1 passed in 0.10s\n1 skipped in 0.09s\n")["verified_run"]
    assert not delivery._product_summary("1 passed, 1 failed in 0.10s\n")["verified_run"]



@pytest.mark.parametrize("check_only", [False, True])
@pytest.mark.parametrize(("prefix", "extra"), [
    (" ", ""),
    (None, ""),
    ("", "+ignored\n"),
    ("", "-ignored\n"),
    ("", " ignored\n"),
])
def test_apply_refuses_unaccounted_patch_rows(product, check_only, prefix, extra):
    _, candidate, _ = product
    second = patch("unchanged", "changed", "fixed.txt")
    second = second.split("\n", 1)[1] if prefix is None else prefix + second

    with pytest.raises(ValueError):
        delivery._apply(candidate, patch(1, 2) + second + extra,
                        {"counter.txt", "fixed.txt"}, check_only=check_only)

    assert (candidate / "counter.txt").read_bytes() == b"1\n"
    assert (candidate / "fixed.txt").read_bytes() == b"unchanged\n"


@pytest.mark.parametrize(("eol", "ending"), [(b"\n", b"\n"), (b"\r\n", b"")])
def test_apply_accepts_git_generated_text_patch(product, eol, ending):
    _, candidate, _ = product
    target = candidate / "fixed.txt"
    context = [b"diff --git a/other b/other", b"@@ -9 +9 @@", b"function", b"context"]
    before = eol.join([b"-- a/fixed.txt", *context, b"old"]) + ending
    after = eol.join([b"++ b/fixed.txt", *context, b"new"]) + ending
    target.write_bytes(before)
    git(candidate, "add", "--", "fixed.txt")
    target.write_bytes(after)
    git_patch = subprocess.run(
        ["git", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-U1", "--", "fixed.txt"],
        cwd=candidate, capture_output=True, check=True,
    ).stdout.decode("utf-8")
    assert git_patch.count("\n@@ ") == 2
    if not ending:
        assert "\r\n" in git_patch
        assert git_patch.count("\\ No newline at end of file\n") == 2
    target.write_bytes(before)

    delivery._apply(candidate, git_patch, {"fixed.txt"}, check_only=True)
    assert target.read_bytes() == before
    delivery._apply(candidate, git_patch, {"fixed.txt"})
    assert target.read_bytes() == after


def test_apply_accepts_git_rewrite_with_dissimilarity_index(product):
    _, candidate, _ = product
    target = candidate / "counter.txt"
    before = b"obsolete\n" * 100
    after = b"replacement\n" * 50
    target.write_bytes(before)
    git(candidate, "add", "--", "counter.txt")
    target.write_bytes(after)
    git_patch = subprocess.run(
        ["git", "diff", "-B", "--no-color", "--no-ext-diff", "--no-textconv", "--", "counter.txt"],
        cwd=candidate, capture_output=True, check=True,
    ).stdout.decode("utf-8")
    target.write_bytes(before)

    assert "\ndissimilarity index 100%\nindex " in git_patch
    delivery._apply(candidate, git_patch, {"counter.txt"})
    assert target.read_bytes() == after
    assert delivery._patch_file_removals(git_patch, {"counter.txt"}) == {
        "counter.txt": [{"id": "counter.txt#1", "path": "counter.txt", "lines": ["obsolete"] * 100}],
    }


@pytest.mark.parametrize("headers", [
    "new file mode 100644\ndissimilarity index 50%\nindex 0000000..1234567",
    "dissimilarity index 50%\ndissimilarity index 50%\nindex 1234567..89abcde 100644",
    "dissimilarity index 50%",
    "index 1234567..89abcde 100644\ndissimilarity index 50%",
    "dissimilarity index 101%\nindex 1234567..89abcde 100644",
], ids=["new-file", "duplicate", "missing-index", "after-index", "over-100"])
def test_file_removals_refuses_invalid_dissimilarity_index(headers):
    if headers.startswith("new file mode "):
        body = "--- /dev/null\n+++ b/counter.txt\n@@ -0,0 +1 @@\n+2"
    else:
        body = "--- a/counter.txt\n+++ b/counter.txt\n@@ -1 +1 @@\n-1\n+2"
    with pytest.raises(ValueError, match="malformed patch file headers"):
        delivery._file_removals("counter.txt", (headers + "\n" + body).splitlines())


_NO_NEWLINE = "\\ No newline at end of file\n"


@pytest.mark.parametrize("body", [
    f"@@ -0,0 +1,2 @@\n+first\n{_NO_NEWLINE}+second\n",
    f"@@ -1,2 +0,0 @@\n-first\n{_NO_NEWLINE}-second\n",
    f"@@ -1,2 +1,2 @@\n-old\n{_NO_NEWLINE}+new\n context\n",
    f"@@ -1,2 +1,2 @@\n-old\n+new\n{_NO_NEWLINE} context\n",
    f"@@ -1,2 +1,2 @@\n context\n{_NO_NEWLINE}-old\n+new\n",
    f"@@ -1 +1 @@\n-old\n{_NO_NEWLINE}+new\n@@ -3 +3 @@\n-old\n+new\n",
    f"@@ -1 +1 @@\n-old\n+new\n{_NO_NEWLINE}@@ -3,0 +4 @@\n+later\n",
    f"@@ -1,2 +1,2 @@\n-old\n+new\n context\n{_NO_NEWLINE}@@ -3,0 +4 @@\n+later\n",
])
def test_file_removals_refuses_rows_after_no_newline_marker(body):
    lines = ["--- a/counter.txt", "+++ b/counter.txt", *body.splitlines()]
    with pytest.raises(ValueError, match="malformed patch hunk line"):
        delivery._file_removals("counter.txt", lines)


@pytest.mark.parametrize("body", [
    f"@@ -1 +1 @@\n-old\n{_NO_NEWLINE}+new\n",
    f"@@ -1 +1 @@\n-old\n{_NO_NEWLINE}+new\n{_NO_NEWLINE}",
    f"@@ -1,2 +1,2 @@\n-old\n+new\n context\n{_NO_NEWLINE}",
])
def test_file_removals_accepts_final_no_newline_markers(body):
    lines = ["--- a/counter.txt", "+++ b/counter.txt", *body.splitlines()]
    assert delivery._file_removals("counter.txt", lines) == []


@pytest.mark.parametrize("body", [
    "",
    "new file mode 100644\n\n",
    "new file mode 100644\nindex 0000000..ce01362\n",
    "new file mode 100644\nindex 000..e69\n",
    "new file mode 100644\nindex 000..e69d\n",
    "new file mode 100644\nindex 0000..e69\n",
    "new file mode 100644\nindex 1000000..e69de29\n",
    "new file mode 100644\nindex 0000000..e69de29\n\n",
    "new file mode 100644\nindex 0000000..e69de29\nextra\n",
])
def test_apply_refuses_other_hunkless_sections(product, body):
    _, candidate, _ = product
    git_patch = patch(1, 2) + "diff --git a/__init__.py b/__init__.py\n" + body
    paths = {"counter.txt", "__init__.py"}
    with pytest.raises(ValueError, match="malformed patch file headers"):
        delivery._patch_file_removals(git_patch, paths)
    with pytest.raises(ValueError):
        delivery._apply(candidate, git_patch, paths)
    assert not (candidate / "__init__.py").exists()
    assert (candidate / "counter.txt").read_bytes() == b"1\n"


@pytest.mark.parametrize("blob_id", [
    "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
])
@pytest.mark.parametrize("length", [None, 4, 7])
def test_patch_removals_accept_empty_blob_ids(blob_id, length):
    blob_id = blob_id[:length]
    zeros = "0" * len(blob_id)
    git_patch = (
        "diff --git a/__init__.py b/__init__.py\n"
        "new file mode 100644\n"
        f"index {zeros}..{blob_id}\n"
    )
    assert delivery._patch_file_removals(git_patch, {"__init__.py"}) == {"__init__.py": []}


def test_patch_removals_accept_unequal_index_id_lengths():
    git_patch = (
        "diff --git a/__init__.py b/__init__.py\n"
        "new file mode 100644\n"
        "index 0000..e69de\n"
    )
    assert delivery._patch_file_removals(git_patch, {"__init__.py"}) == {"__init__.py": []}


def test_apply_accepts_mode_only_empty_file(product):
    _, candidate, _ = product
    empty = "diff --git a/__init__.py b/__init__.py\nnew file mode 100644\n"
    delivery._apply(candidate, empty + patch(1, 2), {"__init__.py", "counter.txt"})
    assert (candidate / "__init__.py").read_bytes() == b""
    assert (candidate / "counter.txt").read_bytes() == b"2\n"


def test_added_scoped_file_is_part_of_the_exact_candidate(product):
    root, candidate, head = product
    paths = {"__init__.py", "widget.py"}
    (root / "__init__.py").write_bytes(b"")
    (root / "widget.py").write_bytes(b"VALUE = 3\n")
    git(root, "add", "--", *sorted(paths))
    git_patch = subprocess.run(
        ["git", "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "--", *sorted(paths)],
        cwd=root, capture_output=True, check=True,
    ).stdout.decode("utf-8")

    delivery._apply(candidate, git_patch, paths, check_only=True)
    assert all(not (candidate / path).exists() for path in paths)
    delivery._apply(candidate, git_patch, paths)
    assert (candidate / "__init__.py").read_bytes() == b""
    assert (candidate / "widget.py").read_bytes() == b"VALUE = 3\n"
    snapshot = delivery._snapshot(candidate, head, paths)
    assert "diff --git a/__init__.py b/__init__.py" in snapshot
    assert "diff --git a/widget.py b/widget.py" in snapshot
    assert "+VALUE = 3" in snapshot
    assert git(candidate, "diff", "--cached") == ""


def passive_fixture_repo(tmp_path, attribute_target=None):
    root = (tmp_path / "fixture").resolve()
    root.mkdir()
    git(root, "init")
    git(root, "config", "core.autocrlf", "false")
    (root / "tracked.txt").write_bytes(b"initial\n")
    git(root, "add", "--", "tracked.txt")
    if attribute_target is not None:
        (root / ".gitattributes").write_bytes(f"{attribute_target} filter=cfi-fixture\n".encode())
        git(root, "add", "--", ".gitattributes")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")
    return root, git(root, "rev-parse", "HEAD")


@pytest.mark.parametrize("attribute_target", ["tracked.txt", "approved.txt", "unused.txt"])
def test_controller_git_calls_refuse_active_external_filters(tmp_path, attribute_target):
    root, head = passive_fixture_repo(tmp_path, attribute_target)
    marker = tmp_path / "filter-marker.txt"
    script = tmp_path / "filter.py"
    script.write_text(
        "from pathlib import Path\nimport sys\n"
        f"Path({str(marker)!r}).write_bytes(b'filter invoked')\n"
        "sys.stdout.buffer.write(sys.stdin.buffer.read())\n", encoding="utf-8", newline="\n",
    )
    command = shlex.join([Path(sys.executable).as_posix(), script.as_posix()])
    git(root, "config", "filter.cfi-fixture.clean", command)
    git(root, "config", "filter.cfi-fixture.required", "true")
    if attribute_target == "tracked.txt":
        (root / "tracked.txt").write_bytes(b"changed outside the approved scope\n")

    if attribute_target == "unused.txt":
        assert delivery._snapshot(root, head, {"approved.txt"}) == ""
    else:
        with pytest.raises(ValueError, match="(?i)filter"):
            delivery._snapshot(root, head, {"approved.txt"})
    assert not marker.exists()


def test_controller_git_calls_disable_configured_fsmonitor(tmp_path):
    root, head = passive_fixture_repo(tmp_path)
    marker = tmp_path / "fsmonitor-marker.txt"
    monitor = tmp_path / "monitor.sh"
    monitor.write_text(
        f"#!/bin/sh\nprintf called > {shlex.quote(marker.as_posix())}\nexit 1\n",
        encoding="utf-8", newline="\n",
    )
    monitor.chmod(0o700)
    git(root, "config", "core.fsmonitor", monitor.as_posix())

    assert delivery._snapshot(root, head, {"tracked.txt"}) == ""
    assert not marker.exists()


@pytest.mark.parametrize("case", ["git_crlf_checkout", "edited_crlf_checkout", "crlf_git_would_not_write"])
def test_test_file_bytes_accept_only_git_checkout_conversion(product, monkeypatch, case):
    # Live C3 run: Git for Windows defaults to core.autocrlf=true, so the
    # checkout holds CRLF bytes for an LF blob and delivery stopped before dispatch.
    _, candidate, _ = product
    plan = make_plan(product, repair=False)
    target = candidate / "test_counter.py"
    if case == "crlf_git_would_not_write":
        target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
    else:
        common = Path(git(candidate, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        (common / "info").mkdir(exist_ok=True)
        (common / "info" / "attributes").write_bytes(b"test_counter.py text eol=crlf\n")
        target.unlink()
        git(candidate, "checkout", "--", "test_counter.py")
        assert b"\r\n" in target.read_bytes()
        if case == "edited_crlf_checkout":
            target.write_bytes(target.read_bytes() + b"assert True\r\n")
    monkeypatch.setattr(delivery, "advance", lambda *args, **kwargs: {"reached": True})

    if case == "git_crlf_checkout":
        assert advance(product, plan) == {"reached": True}
    else:
        with pytest.raises(ValueError, match="tracked product test bytes differ"):
            advance(product, plan)


def test_t0_scratch_profile_grants_write_to_one_directory_only(monkeypatch, tmp_path):
    base = ["codex.exe", "sandbox", "--permission-profile", ":read-only", "--cd", "repo",
            "--", "git", "rev-parse", "--verify", "HEAD"]
    monkeypatch.setattr(delivery, "_codex_sandbox_command", lambda _repo, _git: list(base))
    assert delivery._sandbox(Path("repo"), "git") == base
    assert delivery._sandbox(Path("repo"), "git", ["py", "-m", "pytest"]) == [*base[:-4], "py", "-m", "pytest"]
    scratch = tmp_path / "cf-t0-x"
    argv = delivery._sandbox(Path("repo"), "git", ["py", "-m", "pytest"], scratch=scratch)
    profile = delivery._T0_SCRATCH_PROFILE
    assert argv == [
        "codex.exe", "sandbox",
        "-c", f'permissions.{profile}.extends=":read-only"',
        "-c", f'permissions.{profile}.filesystem={{{json.dumps(scratch.as_posix())}="write"}}',
        "--permission-profile", profile, "--cd", "repo", "--", "py", "-m", "pytest",
    ]
    assert ":read-only" not in argv[argv.index("--permission-profile") + 1]


@pytest.mark.parametrize("writable_scratch", [False, True])
def test_sandbox_disables_project_config_before_selecting_permissions(monkeypatch, tmp_path, writable_scratch):
    import tomllib

    from governance_tools import orchestrator_dispatch

    launcher = tmp_path / "codex.exe"
    launcher.touch()
    monkeypatch.setattr(orchestrator_dispatch, "_cli", lambda name: str(launcher))
    repo = tmp_path / "Reviewed copy.v1"
    repo.mkdir()
    scratch = tmp_path / "scratch" if writable_scratch else None
    argv = delivery._sandbox(repo, "git", scratch=scratch)
    options = argv[2:argv.index("--")]
    config = [value for flag, value in zip(options, options[1:]) if flag == "-c"]
    config = tomllib.loads("\n".join(config))
    assert config["project_root_markers"] == []
    trust_key = str(repo.resolve())
    if os.name == "nt":
        trust_key = trust_key.lower()
    assert config["projects"] == {trust_key: {"trust_level": "untrusted"}}
    assert options[options.index("--cd") + 1] == str(repo)
    assert options[options.index("--permission-profile") + 1] == (
        delivery._T0_SCRATCH_PROFILE if writable_scratch else ":read-only"
    )


def test_t0_scratch_points_temp_variables_at_the_granted_directory(monkeypatch, tmp_path):
    seen = {}

    def bounded(argv, stdin, cwd, timeout, env):
        seen.update(env)
        return subprocess.CompletedProcess(argv, 0, "1 passed in 0.01s", "")

    monkeypatch.setattr(delivery, "_run_bounded_codex", bounded)
    delivery._run_t0(tmp_path, ["py"], timeout=5, scratch=tmp_path)
    assert {seen[key] for key in ("TEMP", "TMP", "TMPDIR")} == {str(tmp_path)}
    seen.clear()
    delivery._run_t0(tmp_path, ["py"], timeout=5)
    assert all(seen.get(key) != str(tmp_path) for key in ("TEMP", "TMP", "TMPDIR"))


def _eol_repo(tmp_path, autocrlf, attributes, blob):
    root = (tmp_path / "eol").resolve()
    (root / "src").mkdir(parents=True)
    git(root, "init")
    git(root, "config", "core.autocrlf", "false")
    for name, text in attributes.items():
        (root / name).write_bytes(text)
    (root / "src" / "value.txt").write_bytes(blob)
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "eol")
    # Let Git write the file again the way a normal checkout with this setting does.
    git(root, "config", "core.autocrlf", autocrlf)
    (root / "src" / "value.txt").unlink()
    git(root, "checkout", "--", "src/value.txt")
    return root


_LF_RULE = b"*.txt text eol=lf\n"
_CRLF_RULE = b"*.txt text eol=crlf\n"


# Expected bytes are Git's documented checkout rules, not values read from the code.
@pytest.mark.parametrize("change", ["edit", "add"])
@pytest.mark.parametrize("autocrlf,attributes,crlf", [
    pytest.param("true", {}, True, id="autocrlf-no-attributes"),
    pytest.param("false", {}, False, id="plain-lf"),
    pytest.param("true", {".gitattributes": _LF_RULE}, False, id="autocrlf-lf-project"),
    pytest.param("false", {".gitattributes": _LF_RULE}, False, id="lf-project"),
    pytest.param("true", {".gitattributes": _CRLF_RULE}, True, id="autocrlf-crlf-project"),
    pytest.param("false", {".gitattributes": _CRLF_RULE}, True, id="crlf-project"),
    pytest.param("true", {"src/.gitattributes": _LF_RULE}, False, id="autocrlf-nested-lf"),
    pytest.param("true", {".gitattributes": _LF_RULE, "src/.gitattributes": _CRLF_RULE}, True,
                 id="nested-overrides-root"),
])
def test_integration_preview_matches_applied_line_endings(tmp_path, autocrlf, attributes, crlf, change):
    root = _eol_repo(tmp_path, autocrlf, attributes, b"one\ntwo\n")
    eol = b"\r\n" if crlf else b"\n"
    assert (root / "src" / "value.txt").read_bytes() == b"one" + eol + b"two" + eol
    if change == "edit":
        name, expected = "src/value.txt", b"one" + eol + b"2" + eol
        diff = (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
                "@@ -1,2 +1,2 @@\n one\n-two\n+2\n")
    else:
        name, expected = "src/added.txt", b"new" + eol
        diff = (f"diff --git a/{name} b/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/{name}\n"
                "@@ -0,0 +1 @@\n+new\n")
    writable = {name}
    base = delivery._scoped_files(root, writable)
    before = git(root, "status", "--porcelain")

    preview = delivery._preview_files(root, root / ".git", diff, writable, base)
    assert git(root, "status", "--porcelain") == before
    assert not list((root / ".git").glob("cf-join-*"))
    delivery._apply(root, diff, writable)

    assert (root / name).read_bytes() == expected
    assert preview == delivery._files_digest(delivery._scoped_files(root, writable))


def test_integration_preview_matches_for_committed_crlf_bytes(tmp_path):
    root = _eol_repo(tmp_path, "false", {}, b"one\r\ntwo\r\n")
    name = "src/value.txt"
    diff = (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            "@@ -1,2 +1,2 @@\n one\r\n-two\r\n+2\r\n")
    preview = delivery._preview_files(root, root / ".git", diff, {name}, delivery._scoped_files(root, {name}))
    delivery._apply(root, diff, {name})

    assert (root / name).read_bytes() == b"one\r\n2\r\n"
    assert preview == delivery._files_digest(delivery._scoped_files(root, {name}))


@pytest.mark.parametrize("drift", [False, True])
def test_delivery_completes_with_autocrlf_in_an_lf_project_and_still_refuses_drift(product, monkeypatch, drift):
    # Git for Windows sets core.autocrlf=true; four real deliveries stopped here.
    root, candidate, _ = product
    git(root, "config", "core.autocrlf", "true")
    plan = make_plan(product)
    launched = []

    def sandbox(_cwd, git_exe, command=None, **_kwargs):
        return [git_exe, "rev-parse", "HEAD"] if command is None else command

    def implement(**_kwargs):
        launched.append("implementer")
        return native_completed("worker", patch=patch(1, 2))

    def review(*, task_id, target, evidence_refs, **_kwargs):
        launched.append("reviewer")
        return accept_review("independent-reviewer", task_id, target, evidence_refs)

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    if drift:
        original_apply = delivery._apply

        def apply_other_line_endings(worktree, joined_patch, writable, *, check_only=False):
            original_apply(worktree, joined_patch, writable, check_only=check_only)
            if not check_only:
                (worktree / "counter.txt").write_bytes(b"2\r\n")

        monkeypatch.setattr(delivery, "_apply", apply_other_line_endings)

    result = advance(product, plan)
    if drift:
        assert "integrated candidate differs from the approved proposals" in json.dumps(result)
        assert not result["review"]["candidate_for_commit"]
        assert launched == ["implementer"]
    else:
        assert result["review"]["candidate_for_commit"], json.dumps(result["advance"], indent=2)
        assert (candidate / "counter.txt").read_bytes() == b"2\n"
        assert launched == ["implementer", "reviewer"]
