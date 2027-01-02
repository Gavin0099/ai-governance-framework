import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from governance_tools.orchestrator_status import handoff_inventory, main


START = "2026-12-30T00:00:00Z"
FINISH = "2026-12-30T00:01:00Z"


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
        data.update(task_id=self.task, **({"worktree": str(self.worktree), "expected_head": self.head, "dispatch": None,
                                           "preflight": {"status": "COMPLETED"}}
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
        return next(handoff_inventory({self.task: str(self.packet)}))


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
    cmd = [sys.executable, "-B", "-m", "governance_tools.orchestrator_status", *args]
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


def test_handoff_preserves_settlement_timestamps_and_new_reservations(checkout):
    repo, _ = checkout
    run = Run(repo, "gap", [route("done"), route("later", parent="done")])
    attempt = run.attempt(0, "COMPLETED")
    run.receipt(attempt, legacy=True)
    row = run.read()
    assert row["state"] == "settled" and row["attempts"][0]["finished_at"] == FINISH
    run.attempt(1, "RESERVED", reserved_at=FINISH)
    row = run.read()
    assert row["attempts"][1]["dependents_blocked"] == []
    assert row["state"] == "reserved with receipt absent"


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
        assert row["branch"] == ("renamed" if change == "rename" else "older")
        assert row["head_descends_from_base"] is (change == "rename")
        assert row["head"] == original_head
    assert main(["--handoff", "--text", "--unit", f"{run.task}={run.packet}"]) == 0
    line = capsys.readouterr().out.splitlines()[1]
    assert "recorded: reserved with receipt absent (2 attempts)" in line
    assert row["git_reason"] in line and "next: reconcile existing reservations" in line
    assert "do not repeat: recorded attempts or start a route from this Packet" in line


def reviewed_run(checkout, verdict="ACCEPT", *, checks=None, synthetic=False, task=None, other_test=False):
    repo, worker = checkout
    test = route("test", "test_candidate")
    review = route("review", "review_candidate", role="reviewer", parent="test")
    review["freeze_from"] = {"stage": "test", "role": "worker"}
    correction = route("correction", "implement_patch", parent="review")
    correction["depends_on"] = [correction["depends_on"][0] | {"role": "reviewer"}]
    correction["repair_for"] = correction["depends_on"][0]
    routes = [test, review, correction]
    if other_test:
        routes.append(route("other-test", "test_candidate"))
    run = Run(repo, task or f"review-{verdict}", routes, worker)
    (worker / "tracked").write_text("reviewed candidate\n", encoding="utf-8")
    patch = hashlib.sha256(git(worker, "diff", "--binary").encode("utf-8")).hexdigest()
    test_attempt = run.attempt(0, "COMPLETED")
    success = {"status": "COMPLETED", "executed": True,
               "attempts": [{"accepted": True, "rc": 0, "stdout": "1 passed in 0.01s"}]}
    run.receipt(test_attempt, candidate_sha256=patch, checks=success if checks is None else checks)
    refs = [test_attempt["evidence_ref"]]
    test_attempt["review_candidate"] = {"target": patch, "evidence_refs": refs}
    item = run.attempt(1, "COMPLETED", review_decision="ACCEPT_FOR_COMMIT" if verdict == "ACCEPT" else verdict)
    result = {"task_id": run.task, "target": patch, "verdict": verdict, "inspected_evidence_refs": refs}
    run.receipt(item, status=item["status"], native={"session_id": "other", "review": result})
    event = {"dispatch_id": item["attempt_id"], "parent_id": "controller-session", "observed_at": FINISH}
    run.state["dispatches"] = [{**event, "role": "reviewer", "stage": "review", "thread_id": "other",
                               "started_at": START, "fresh_context": True, "target": patch, "synthetic": synthetic,
                               "ack": {**event, "thread_id": "other", "evidence_ref": "native acknowledgement"},
                               "result": {**event, **result, "source_thread_id": "other",
                                          "evidence_ref": item["evidence_ref"] + "#/native/review"}}]
    if other_test:
        run.receipt(run.attempt(3, "COMPLETED"), candidate_sha256=patch, checks=success)
    run.save()
    return run, patch, refs


@pytest.mark.parametrize(("verdict", "committed", "expected"), [
    ("ACCEPT", False, "accepted by a non-author review"),
    ("ACCEPT", True, "accepted by a non-author review"),
    ("CHANGES_REQUESTED", False, "needs repair"),
])
def test_handoff_binds_review_to_patch_and_keeps_checkpoint_unknown(checkout, capsys, verdict, committed, expected):
    repo, worker = checkout
    run, patch, refs = reviewed_run(checkout, verdict)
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


def test_handoff_acceptance_requires_real_review_and_passing_frozen_test(checkout):
    rejected_test, _, _ = reviewed_run(checkout, checks={"status": "FAILED", "executed": False}, other_test=True)
    bad_test = rejected_test.read()
    synthetic_review, _, _ = reviewed_run(checkout, synthetic=True, task="synthetic-review")
    bad_review = synthetic_review.read()
    assert [(row["state"], clue in row["reason"]) for row, clue in
            [(bad_test, "passed, executed test"), (bad_review, "synthetic")]] == [
                ("UNKNOWN", True), ("UNKNOWN", True)]


def test_handoff_names_merge_prerequisite(checkout, capsys):
    repo, _ = checkout
    run = Run(repo, "dependent", [route("check")])
    pr = "owner/repo#123"
    run.packet.write_text(run.packet.read_text(encoding="utf-8").replace(
        "\n## routing", f"- depends_on_merged: {pr}\n\n## routing"), encoding="utf-8")
    row = run.read()
    main(["--handoff", "--text", "--unit", f"{run.task}={run.packet}"])
    assert row.get("depends_on_merged") == pr
    assert row["next_action"] == f"confirm merge of {pr}" and row["next_action"] in capsys.readouterr().out


def test_handoff_held_legacy_preflight_cannot_unlock_route(checkout):
    repo, _ = checkout
    run = Run(repo, "legacy-hold", [route("first"), route("later", parent="first")])
    run.receipt(run.attempt(0, "COMPLETED"), legacy=True, preflight={"status": "HOLD"})
    row = run.read()
    assert row["state"] == "UNKNOWN" and "preflight" in row["reason"]
    assert row["next_action"] == "resolve missing or conflicting evidence"


def test_handoff_renamed_receipt_keeps_other_attempts_readable(checkout):
    repo, _ = checkout
    run = Run(repo, "original", [route("first"), route("second")])
    first = run.attempt(0, "COMPLETED")
    receipt = run.receipt(first)
    run.receipt(run.attempt(1, "RESERVED"))
    moved = run.packet.parent.rename(run.packet.parent.with_name("renamed"))
    run.packet = moved / run.packet.name
    row = run.read()
    conflict, pending = row["attempts"]
    assert row["state"] == "UNKNOWN" and pending.get("receipt", {}).get("state") == "present"
    reason = conflict["receipt"]["reason"]
    assert "reference" in reason and first["evidence_ref"] in reason
    assert (moved / receipt.name).relative_to(repo).as_posix() in reason


def test_handoff_git_uses_no_fetch_or_optional_locks(checkout, monkeypatch):
    repo, worker = checkout
    run = Run(repo, "git-drift", [route("check")], worker)
    run.attempt(0, "RESERVED")
    (worker / "tracked").write_text("new HEAD\n", encoding="utf-8")
    commit(worker, "new HEAD")
    commands = []
    original = subprocess.run

    def record(command, *args, **kwargs):
        commands.append((command, kwargs.get("env", {})))
        return original(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    row = run.read()
    assert row["head_descends_from_base"] is True and row["git_drift"] is True
    assert any("merge-base" in command for command, _ in commands)
    assert all(env.get("GIT_NO_LAZY_FETCH") == "1" and (
        "--no-optional-locks" in command or env.get("GIT_OPTIONAL_LOCKS") == "0") for command, env in commands)


def test_handoff_duplicate_keys_and_unencodable_text_keep_later_rows(checkout, monkeypatch):
    repo, _ = checkout
    duplicate = Run(repo, "duplicate", [route("check")])
    duplicate.attempt(0, "RESERVED")
    document = duplicate.state_file.read_text(encoding="utf-8").replace('"attempts": [', '"attempts": [], "attempts": [')
    duplicate.state_file.write_text(document, encoding="utf-8")
    unusual = Run(repo, "unusual", [route("check")])
    unusual.attempt(0, "HOLD", reason="paused \ud800")
    ready = Run(repo, "ready", [route("check")])
    args = ["--handoff", "--text"]
    for run in (duplicate, unusual, ready):
        args.extend(("--unit", f"{run.task}={run.packet}"))
    with io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict", write_through=True) as stream:
        monkeypatch.setattr(sys, "stdout", stream)
        assert main(args) == 2
        lines = stream.buffer.getvalue().decode("utf-8").splitlines()
    assert "recorded: UNKNOWN" in lines[1] and "duplicate" in lines[1]
    assert r"paused \ud800" in lines[2]
    assert lines[3].startswith("ready | recorded: not started")


def test_handoff_runbook_command_skips_cold_bytecode_cache(tmp_path):
    root = Path(__file__).resolve().parents[1]
    section = (root / "docs/agent-run-and-quiet-watch.md").read_text(encoding="utf-8").split(
        "## 4. Read a controller handover", 1)[1]
    command = shlex.split(next(line for line in section.splitlines() if line.startswith("python ")))
    cache = tmp_path / "bytecode"
    env = os.environ.copy()
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    env["PYTHONPYCACHEPREFIX"] = str(cache)
    result = subprocess.run([sys.executable, *command[1:command.index("--unit")], "--unit", "local"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 2 and '"task_id": "local"' in result.stdout
    assert not list(cache.rglob("*.pyc"))


def test_handoff_missing_field_identifies_record_and_attempt(checkout):
    repo, _ = checkout
    run = Run(repo, "missing", [route("check")])
    attempt = run.attempt(0, "RESERVED")
    del attempt["reserved_at"]
    run.save()
    row = run.read()
    assert row["state"] == "UNKNOWN"
    assert all(part in row["reason"] for part in ("Run State", attempt["attempt_id"], "reserved_at"))


@pytest.mark.parametrize("omit_dispatch", [False, True])
def test_handoff_t1_receipt_without_dispatch_blocks_dependents(checkout, monkeypatch, omit_dispatch):
    from governance_tools import orchestrator_dispatch

    repo, _ = checkout
    lookup = route("lookup", "read_git_head")
    lookup["tier"] = "T1"
    lookup["candidates"][0].update(tier="T1", model="gpt-6-luna", effort="low")
    run = Run(repo, "missing-dispatch", [lookup, route("later", "implement_patch", parent="lookup")])
    monkeypatch.setattr(orchestrator_dispatch, "_codex_sandbox_command", lambda *_: ["host-probe"])
    monkeypatch.setattr(orchestrator_dispatch, "dispatch_task", lambda *args, **kwargs: {"status": "COMPLETED"})
    result = orchestrator_dispatch.advance_codex(
        run.packet, repo_root=repo, expected_head=run.head, approved_profiles=("gpt-6-luna",),
        approved_packet_sha256=hashlib.sha256(run.packet.read_bytes()).hexdigest(),
    )
    attempt, = result["advance"]["attempts"]
    receipt = repo / attempt["evidence_ref"]
    original = run.read()
    assert original["state"] == "settled" and original["next_action"] == "consider next route"
    data = json.loads(receipt.read_bytes())
    assert data["dispatch"]["status"] == "COMPLETED" and "receipt_sha256" not in attempt
    if omit_dispatch:
        del data["dispatch"]
    else:
        data["dispatch"] = None
    receipt.write_text(json.dumps(data), encoding="utf-8")

    row = run.read()
    assert (row["state"], row["next_action"]) == ("UNKNOWN", "resolve missing or conflicting evidence")
    assert row["attempts"][0]["receipt"]["outcome"] == "UNKNOWN"


@pytest.mark.parametrize("case", ["hold", "completed", "missing_dispatch"])
def test_handoff_t1_host_probe_exception(checkout, monkeypatch, case):
    from governance_tools import orchestrator_dispatch

    repo, _ = checkout
    lookup = route("lookup", "read_git_head")
    lookup["tier"] = "T1"
    lookup["candidates"][0].update(tier="T1", model="gpt-6-luna", effort="low")
    run = Run(repo, "host-probe", [lookup, route("later", "implement_patch", parent="lookup")])

    def host_probe_command(*_):
        if case != "completed":
            raise OSError("host probe unavailable")
        return ["host-probe"]

    def dispatch_task(*args, **kwargs):
        assert kwargs["task_kind"] == "git_sha" or case == "completed"
        return {"status": "COMPLETED"}

    monkeypatch.setattr(orchestrator_dispatch, "_codex_sandbox_command", host_probe_command)
    monkeypatch.setattr(orchestrator_dispatch, "dispatch_task", dispatch_task)
    result = orchestrator_dispatch.advance_codex(
        run.packet, repo_root=repo, expected_head=run.head, approved_profiles=("gpt-6-luna",),
        approved_packet_sha256=hashlib.sha256(run.packet.read_bytes()).hexdigest(),
    )
    attempt, = result["advance"]["attempts"]
    receipt = repo / attempt["evidence_ref"]
    data = json.loads(receipt.read_bytes())
    assert data["preflight"]["status"] == "COMPLETED"
    if case == "completed":
        assert attempt["status"] == "COMPLETED"
        data.update(codex_sandbox_preflight=None, dispatch=None)
    else:
        assert attempt["status"] == "HOLD"
        assert data["codex_sandbox_preflight"] is data["dispatch"] is None
        if case == "missing_dispatch":
            del data["dispatch"]
    if case != "hold":
        receipt.write_text(json.dumps(data), encoding="utf-8")

    row = run.read()
    if case == "hold":
        assert (row["state"], row["next_action"]) == ("held", "resolve recorded hold")
        assert row["attempts"][0]["receipt"]["outcome"] == "HOLD"
    else:
        assert (row["state"], row["next_action"]) == ("UNKNOWN", "resolve missing or conflicting evidence")
        assert row["attempts"][0]["receipt"]["outcome"] == "UNKNOWN"


def written_delivery(checkout):
    from datetime import datetime, timezone

    from governance_tools.orchestrator_delivery import _native_observation, _write_receipt
    from governance_tools.orchestrator_status import _json_block, _section, advance

    repo, worker = checkout
    run = Run(repo, "delivery", [route("first"), route("middle", parent="first"), route("last", parent="middle")], worker)

    def dispatch(task, declared, profile, attempt_id):
        path = run.packet.with_name(f"dispatch-{attempt_id}.json")
        ref = path.relative_to(repo).as_posix()
        session = f"worker-{attempt_id}"
        native = {"session_id": session, "transport": {"thread_started": {"thread_id": session},
                   "turn_completed": {"type": "turn.completed"}},
                  "audit": {"model_verified": True, "final_profile": profile["model"],
                            "final_effort": profile.get("effort")}}
        observation = _native_observation(
            run.state, declared, profile, attempt_id, native, ref, datetime.now(timezone.utc).isoformat(),
        )
        digest = _write_receipt(path, {
            "task_id": task, "stage": declared["stage"], "role": declared["role"], "attempt_id": attempt_id,
            "operation": declared["operation"], "status": "COMPLETED", "worktree": str(worker),
            "base_commit": run.head, "native": native,
        })
        return {"status": "COMPLETED", "evidence_ref": ref, "receipt_sha256": digest, "observation": observation}

    advance(run.packet, approved_packet_sha256=hashlib.sha256(run.packet.read_bytes()).hexdigest(),
            authority_binding={"controller": str(repo), "worktree": str(worker), "head": run.head},
            authorize=lambda *_: True, dispatch=dispatch)
    run.state = _json_block(_section(run.state_file, "routing observations"))
    assert all(item["receipt"]["state"] == "present" for item in run.read()["attempts"])
    return run


@pytest.mark.parametrize(("damage", "receipt_state", "clue"), [
    ("field", "UNKNOWN", "reserved_at"), ("observation", "UNKNOWN", "synthetic"),
    ("observation_time", "UNKNOWN", "Invalid isoformat"), ("file", "absent", "receipt is missing"),
    ("receipt", "UNKNOWN", "receipt bytes differ"),
])
def test_handoff_isolates_damage_to_one_attempt(checkout, damage, receipt_state, clue):
    run = written_delivery(checkout)
    _, attempt, _ = run.state["advance"]["attempts"]
    receipt = run.repo / attempt["evidence_ref"]
    if damage == "field":
        del attempt["reserved_at"]
        run.save()
    elif damage in {"observation", "observation_time"}:
        observation = run.state["dispatches"][1]
        if damage == "observation":
            observation["synthetic"] = True
        else:
            observation["started_at"] = "invalid"
        run.save()
    elif damage == "file":
        receipt.unlink()
    else:
        data = json.loads(receipt.read_bytes())
        data["status"] = "FAILED"
        receipt.write_text(json.dumps(data), encoding="utf-8")

    row = run.read()
    assert row["state"] == "UNKNOWN"
    first, damaged, last = row["attempts"]
    assert first["receipt"]["state"] == last["receipt"]["state"] == "present"
    assert damaged["receipt"]["path"] == receipt.name and damaged["receipt"]["state"] == receipt_state
    assert clue in damaged["receipt"]["reason"]


def test_handoff_drift_names_current_controller_and_worker(checkout, capsys):
    repo, _ = checkout
    run = written_delivery(checkout)
    assert run.read()["git_drift"] is False
    controller_head = git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                          "commit-tree", "HEAD^{tree}", "-p", run.head, "-m", "controller moved")
    git(repo, "switch", "-c", "controller-moved", controller_head)

    row = run.read()
    assert row["git_drift"] is True
    assert (row["branch"], row["head"]) == ("worker", run.head)
    assert (row["controller_branch"], row["controller_head"]) == ("controller-moved", controller_head)
    assert main(["--handoff", "--text", "--unit", f"{run.task}={run.packet}"]) == 0
    line = capsys.readouterr().out
    assert f"worker @ {run.head}" in line and f"controller-moved @ {controller_head}" in line
