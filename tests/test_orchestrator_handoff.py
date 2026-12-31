from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools.orchestrator_status import handoff_inventory, main


START = "2026-12-30T00:00:00Z"
FINISH = "2026-12-30T00:01:00Z"
NOW = datetime(2026, 12, 30, 0, 19, 15, tzinfo=timezone.utc)


def git(repo, *args):
    from governance_tools.composed_hook import _git_environment

    return subprocess.check_output(["git", "-C", str(repo), *args], env=_git_environment(), text=True).strip()


def block(name, value):
    return f"## {name}\n\n```json\n{json.dumps(value)}\n```\n"


def route(stage, operation="verify_git_head", role="worker", parent=None):
    return {"stage": stage, "role": role, "operation": operation, "tier": "T0", "provider": "openai",
            "budget_remaining": 8, "write_paths": [], "depends_on": [] if parent is None else [
                {"stage": parent, "role": "worker"}], "candidates": [
                {"id": "primary", "model": "deterministic", "available": True, "allowed": True,
                 "provider": "openai", "tier": "T0", "estimated_cost": 0}]}


class Run:
    def __init__(self, repo, task, routes, worktree=None):
        self.repo, self.task, self.routes = repo, task, routes
        self.head = git(repo, "rev-parse", "HEAD")
        self.worktree = worktree or repo
        folder = repo / "memory" / task
        folder.mkdir(parents=True)
        self.packet, self.state_file = folder / "packet.md", folder / "state.md"
        self.identity = (f"## identity\n\n- task_id: {task}\n- worktree: {json.dumps(str(repo))}\n"
                         f"- branch: controller\n- base_commit: {self.head}\n")
        self.packet.write_text(self.identity + "\n" + block("routing", {
            "run_state": self.state_file.name, "routes": routes,
        }) + "\n## mission authorization\n\n- mission_id: trial\n- slice_id: slice\n- grant_sha256: "
            + "a" * 64 + "\n", encoding="utf-8")
        self.state = {"task_id": task, "as_of": FINISH,
                      "main": {"thread_id": "controller-session", "invocation_id": "controller-call", "started_at": START},
                      "dispatches": []}
        self.save()

    def save(self):
        self.state_file.write_text(self.identity + "\n" + block("routing observations", self.state), encoding="utf-8")

    def attempt(self, index, status, **fields):
        if "advance" not in self.state:
            self.state["advance"] = {"packet_sha256": hashlib.sha256(self.packet.read_bytes()).hexdigest(),
                                     "main": dict(self.state["main"]), "authority": {
                                         "controller": str(self.repo), "worktree": str(self.worktree), "head": self.head,
                                     }, "attempts": []}
        row = self.routes[index]
        result = {"stage": row["stage"], "role": row["role"], "attempt_id": f"{index:032x}",
                  "status": status, "profile": "primary", "reserved_at": START, **fields}
        if status != "RESERVED":
            result.setdefault("finished_at", FINISH)
        self.state["advance"]["attempts"].append(result)
        self.save()
        return result

    def receipt(self, attempt, *, legacy=False, **fields):
        filename = self.packet.with_name(f"dispatch-{attempt['attempt_id']}.json")
        data = {key: attempt[key] for key in ("stage", "role", "attempt_id")}
        data.update(task_id=self.task, **({"worktree": str(self.worktree), "expected_head": self.head, "dispatch": None}
                    if legacy else {"status": "COMPLETED", "operation": next(
                        row["operation"] for row in self.routes if row["stage"] == attempt["stage"])}))
        data.update(fields)
        filename.write_text(json.dumps(data), encoding="utf-8")
        if attempt["status"] != "RESERVED":
            attempt.update(evidence_ref=filename.relative_to(self.repo).as_posix(),
                           receipt_sha256=hashlib.sha256(filename.read_bytes()).hexdigest())
            self.save()
        return filename

    def read(self):
        return next(handoff_inventory({self.task: str(self.packet)}, now=NOW))


def commit(repo, message):
    git(repo, "add", "tracked")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def snapshot(*roots):
    return {p: p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "controller")
    (repo / "tracked").write_text("base\n", encoding="utf-8")
    commit(repo, "test base")
    worker = root / "worker"
    git(repo, "worktree", "add", "-b", "worker", str(worker))
    return repo.resolve(), worker.resolve()


def test_handoff_reports_absent_and_published_receipts_without_writing(checkout, capsys):
    repo, worker = checkout
    run = Run(repo, "reserved", [route("first"), route("second")], worker)
    first = run.attempt(0, "RESERVED")
    second = run.attempt(1, "RESERVED")
    row = run.read()
    assert row["state"] == "reserved with receipt absent"
    assert row["matches_packet"] == {"worktree": False, "branch": False, "head_at_base": True}
    assert row["branch"] == "worker" and Path(row["worktree"]) == worker
    assert row["base_commit"] == row["head"] == run.head and row["roles"] == ["worker"]
    assert row["mission"] == {"mission_id": "trial", "slice_id": "slice", "grant_sha256": "a" * 64}
    assert row["packet_matches_ledger"] is True
    run.receipt(first, legacy=True)
    mixed = run.read()
    assert [item["receipt"]["state"] for item in mixed["attempts"]] == ["present", "absent"]
    assert mixed["state"] == "reserved with receipt absent"
    run.receipt(second)

    (worker / "tracked").write_text("candidate\n", encoding="utf-8")

    before = snapshot(repo, worker)
    args = ["--handoff", "--unit", f"reserved={run.packet}"]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["notice"] == "This view grants no authority."
    row, = report["tasks"]
    assert row["state"] == "reserved with receipt present"
    assert row["liveness"] == "UNKNOWN" and row["do_not_repeat"] == "recorded attempts"
    assert row["next_action"] == "reconcile existing reservations"
    assert row["attempts"][0]["reserved_at"] == START and row["attempts"][0]["finished_at"] == "UNKNOWN"
    assert row["time_without_a_recorded_start_seconds"] == "UNKNOWN"
    cmd = [sys.executable, "-m", "governance_tools.orchestrator_status", *args]
    assert json.loads(subprocess.check_output(cmd, text=True)) == report
    assert "finished, result not yet recorded" in subprocess.check_output([*cmd, "--text"], text=True)
    assert snapshot(repo, worker) == before


def test_handoff_keeps_unstarted_and_held_units_visible_when_one_is_unknown(checkout, capsys):
    repo, _ = checkout
    ready = Run(repo, "queued", [route("ready")])
    held = Run(repo, "held", [route("check")])
    held.attempt(0, "HOLD", reason="owner chose to pause")
    args = ["--handoff", "--unit", f"queued={ready.packet}", "--unit", "local", "--unit", f"held={held.packet}"]
    assert main(args) == 2
    queued, unresolved, paused = json.loads(capsys.readouterr().out)["tasks"]
    assert queued["state"] == "not started" and queued["requires"] == "fresh WIP observation and applicable grant"
    assert unresolved["state"] == "UNKNOWN" and unresolved["reason"] == "no Task Packet assigned"
    assert paused["state"] == "held" and paused["reason"] == "owner chose to pause"
    assert "owner decision" in paused["requires"]
    extra = [argument for i in range(30) for argument in ("--unit", f"extra{i}")]
    assert main([*args, "--text", *extra]) == 2
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 34 and lines[-1].startswith("extra29 | recorded: UNKNOWN")
    assert "no Task Packet assigned" in lines[2]
    assert "owner chose to pause" in lines[3]


def test_handoff_reports_settlement_gap_until_new_reservation(checkout):
    repo, _ = checkout
    run = Run(repo, "gap", [route("done"), route("later", parent="done")])
    attempt = run.attempt(0, "COMPLETED")
    run.receipt(attempt, legacy=True)
    row = run.read()
    assert row["state"] == "settled" and row["attempts"][0]["finished_at"] == FINISH
    assert row["time_without_a_recorded_start_seconds"] == 1095
    run.attempt(1, "RESERVED", reserved_at=FINISH)
    row = run.read()
    assert row["attempts"][1]["dependents_blocked"] == []
    assert row["time_without_a_recorded_start_seconds"] == "UNKNOWN"


@pytest.mark.parametrize(("change", "reason"), [
    ("attempt", "different attempt_id"), ("packet", "different approved packet"),
    ("session", "different approved packet or invocation"), ("worker_session", "another session"),
    ("receipt_tree", "another worktree"), ("ledger_tree", "another worktree"),
    ("digest", "receipt bytes differ"), ("malformed", "Expecting property name"), ("timestamp", "timezone"),
    ("missing_receipt", "missing for the recorded outcome"),
])
def test_handoff_rejects_conflicting_sources_but_keeps_attempts(checkout, capsys, change, reason):
    repo, worker = checkout
    run = Run(repo, f"bad-{change}", [route("check"), route("later")])
    settled = change in {"digest", "missing_receipt"}
    attempt = run.attempt(0, "COMPLETED" if settled else "RESERVED")
    fields = {"attempt": {"attempt_id": "f" * 32}, "receipt_tree": {"worktree": str(worker)},
              "worker_session": {"native": {"session_id": run.state["main"]["thread_id"]}}}
    receipt = run.receipt(attempt, **fields.get(change, {}))
    later = run.attempt(1, "RESERVED")
    if change == "packet":
        run.packet.write_bytes(run.packet.read_bytes() + b"\n")
    elif change == "session":
        run.state["main"]["invocation_id"] = "another-invocation"
    elif change == "ledger_tree":
        run.state["advance"]["authority"] = {"head": run.head, "worktree": str(worker)}
    elif change == "malformed":
        receipt.write_text("{invalid", encoding="utf-8")
    elif change == "digest":
        receipt.write_bytes(receipt.read_bytes() + b"\n")
    elif change == "timestamp":
        attempt["reserved_at"] = "2026-12-30T00:00:00"
    elif change == "missing_receipt":
        receipt.unlink()
    run.save()
    git(repo, "branch", "-m", "moved")
    row = run.read()
    assert row["state"] == "UNKNOWN" and reason in row["reason"] and row["git_drift"] is True
    assert [item["attempt_id"] for item in row["attempts"]] == [attempt["attempt_id"], later["attempt_id"]]
    if change == "packet":
        assert row["packet_matches_ledger"] is False
    assert main(["--handoff", "--text", "--unit", f"{run.task}={run.packet}"]) == 2
    line = capsys.readouterr().out.splitlines()[1]
    assert f"recorded: UNKNOWN (2 attempts) | " in line and reason in line and "Git: moved @" in line


@pytest.mark.parametrize("change", ["rename", "switch", "remove"])
def test_handoff_preserves_reservations_when_git_changes(checkout, capsys, change):
    repo, worker = checkout
    original_head = git(repo, "rev-parse", "HEAD")
    if change == "switch":
        (repo / "tracked").write_text("new base\n", encoding="utf-8")
        commit(repo, "new base")
    run = Run(repo, "pending", [route("check"), route("later")], worker if change == "remove" else repo)
    run.attempt(0, "HOLD", reason="owner chose to pause")
    run.attempt(1, "RESERVED")
    if change == "rename":
        git(repo, "branch", "-m", "renamed")
    elif change == "switch":
        git(repo, "switch", "-c", "older", original_head)
    else:
        git(repo, "worktree", "remove", str(worker))
    row = run.read()
    assert row["state"] == "reserved with receipt absent"
    assert [item["status"] for item in row["attempts"]] == ["HOLD", "RESERVED"]
    assert "owner chose to pause" in row["reason"]
    assert row["next_action"] == "reconcile existing reservations"
    assert "start a route from this Packet" in row["do_not_repeat"]
    if change == "remove":
        assert row["worktree_exists"] is False
        assert row["head"] == row["branch"] == row["head_descends_from_base"] == row["git_drift"] == "UNKNOWN"
        assert "recorded worktree is missing" in row["git_reason"]
    else:
        assert row["worktree_exists"] and row["git_drift"] is True
        assert row["matches_packet"]["branch"] is False
        assert row["branch"] == ("renamed" if change == "rename" else "older")
        assert row["head_descends_from_base"] is (change == "rename")
        assert row["head"] == original_head
    assert main(["--handoff", "--text", "--unit", f"{run.task}={run.packet}"]) == 0
    line = capsys.readouterr().out.splitlines()[1]
    assert "recorded: reserved with receipt absent (2 attempts)" in line
    assert row["git_reason"] in line and "next: reconcile existing reservations" in line
    assert "do not repeat: recorded attempts or start a route from this Packet" in line


@pytest.mark.parametrize(("verdict", "committed", "expected"), [
    ("ACCEPT", False, "accepted by a non-author review"),
    ("ACCEPT", True, "accepted by a non-author review"),
    ("CHANGES_REQUESTED", False, "needs repair"),
])
def test_handoff_binds_review_to_patch_and_keeps_checkpoint_unknown(checkout, capsys, verdict, committed, expected):
    repo, worker = checkout
    test = route("test", "test_candidate")
    review = route("review", "review_candidate", role="reviewer", parent="test")
    review["freeze_from"] = {"stage": "test", "role": "worker"}
    correction = route("correction", "implement_patch", parent="review")
    correction["depends_on"] = [correction["depends_on"][0] | {"role": "reviewer"}]
    correction["repair_for"] = correction["depends_on"][0]
    run = Run(repo, f"review-{verdict}", [test, review, correction], worker)
    (worker / "tracked").write_text("reviewed candidate\n", encoding="utf-8")
    patch = hashlib.sha256(git(worker, "diff", "--binary").encode("utf-8")).hexdigest()
    test_attempt = run.attempt(0, "COMPLETED")
    run.receipt(test_attempt, candidate_sha256=patch)
    refs = [test_attempt["evidence_ref"]]
    test_attempt["review_candidate"] = {"target": patch, "evidence_refs": refs}
    item = run.attempt(1, "COMPLETED", review_decision="ACCEPT_FOR_COMMIT" if verdict == "ACCEPT" else verdict)
    result = {"target": patch, "verdict": verdict, "inspected_evidence_refs": refs}
    run.receipt(item, status=item["status"], native={"session_id": "other", "review": result})
    event = {"dispatch_id": item["attempt_id"], "parent_id": "controller-session", "observed_at": FINISH}
    run.state["dispatches"] = [{**event, "role": "reviewer", "stage": "review", "thread_id": "other",
                               "started_at": START, "fresh_context": True, "target": patch,
                               "ack": {**event, "thread_id": "other", "evidence_ref": "native acknowledgement"},
                               "result": {**event, **result, "source_thread_id": "other",
                                          "evidence_ref": item["evidence_ref"] + "#/native/review"}}]
    run.save()
    before_commit = run.read()
    assert before_commit["state"] == expected
    head = commit(worker, "accepted candidate") if committed else run.head
    before_view = snapshot(repo, worker)
    row = run.read()
    assert row["state"] == expected, row
    assert before_commit["git_drift"] is False
    assert row["candidate"] == {"kind": "uncommitted patch", "sha256": patch, "evidence_ref": refs[0]}
    assert row["attempts"] == before_commit["attempts"]
    assert row["review"] == before_commit["review"]
    assert row["accepted_git_checkpoint"] == "UNKNOWN"
    assert row["head"] == head and row["head_descends_from_base"] is True
    assert row["git_drift"] is committed
    if committed:
        assert row["next_action"] == "compare the present commit with the accepted candidate"
        assert main(["--handoff", "--text", "--unit", f"{run.task}={run.packet}"]) == 0
        line = capsys.readouterr().out.splitlines()[1]
        assert "recorded: accepted by a non-author review (2 attempts)" in line and head in line
        assert row["next_action"] in line and "start a route from this Packet" in line
    assert snapshot(repo, worker) == before_view
    run.state["dispatches"][0]["fresh_context"] = False
    run.save()
    assert run.read()["state"] == "UNKNOWN"
