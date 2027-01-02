"""Specification: read-only multi-packet status for one Mission batch (W14).

Why: a Mission runs one Common Flow Task Packet per unit, each with its own
Run State in its own worktree. ``orchestrator_status --task-packet P`` judges
exactly one packet, so the controller kept a hand-written ledger of which
units are READY, RUNNING, HOLD, FAILED or COMPLETED. The fix is small and
reuses the existing evaluator (no orchestration platform, no new state).

Contract
--------
* ``evaluate_many(paths) -> dict`` is a public function of
  ``governance_tools.orchestrator_status``; the CLI uses it when
  ``--task-packet`` is given two or more times.
* One ``--task-packet``: stdout and exit code are byte-for-byte what they were
  (the plain ``evaluate`` result, no ``task_packet``/``status`` keys).
* Two or more: one JSON object ``{"packets": [...], "summary": {...}}``.
  - ``packets`` keeps input order. A readable packet yields
    ``{**evaluate(...), "task_packet": <path as given>, "status": S}``.
    An unreadable one yields ``{"task_packet": <path as given>, "error": msg}``
    (missing file, task_id/identity mismatch, or any ValueError, KeyError,
    TypeError, AttributeError, OSError the single-packet CLI already treats as
    an error) and never stops the others.
  - ``status`` S is derived read-only from the packet routes and the Run State
    ``advance`` ledger (the same attempt records ``advance`` writes), with
    precedence READY > FAILED > HOLD > RUNNING > COMPLETED > WAITING:
      READY     some unattempted route has a selected profile, eligible
                dependencies and a free worker slot
      FAILED    a route attempt failed
      HOLD      a route is held or blocked
      RUNNING   a reservation is outstanding
      COMPLETED every route completed or its conditional repair was skipped
      WAITING   anything else
  - ``summary``: ``total`` = number of packets given (errors included);
    ``by_status`` counts readable packets only (errors excluded);
    ``next`` = task_ids of READY packets in input order;
    ``terminal`` = task_ids of COMPLETED or FAILED packets with no
    outstanding reservation, in input order
    (HOLD is neither next nor terminal: it needs a human);
    ``errors`` = ``task_packet`` paths (as given) of unreadable packets.
* Exit code (CLI, multi-packet): 0 when every packet was evaluated, 2 when any
  packet errored (same code the single-packet CLI uses for its errors). A
  packet's own status (HOLD, FAILED, ...) never changes the exit code, as in
  the single-packet CLI where every evaluated result exits 0. The JSON is
  printed even when the exit code is 2.
* ``--native-events``, ``--approved-native-sha256`` and
  ``--approved-native-provenance`` are bound to one packet: with more than one
  ``--task-packet`` they are rejected by argparse (exit 2, nothing on stdout).
* Evaluating many packets is read-only: Run State and packet bytes are
  unchanged and no lock/sidecar file is created.
"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools import orchestrator_status
from governance_tools.orchestrator_status import evaluate

ROOT = Path(__file__).resolve().parents[1]
START, NOW = "2026-11-30T10:00:00Z", "2026-11-30T10:10:00Z"
FENCE = "```"


def _route(stage, *parents):
    return {
        "stage": stage, "role": "worker", "tier": "T2", "provider": "openai",
        "budget_remaining": 8, "write_paths": [f"out/{stage}"],
        "depends_on": [{"stage": parent, "role": "worker"} for parent in parents],
        "candidates": [{
            "id": "primary", "model": "primary", "effort": "high", "provider": "openai",
            "allowed": True, "available": True, "tier": "T2", "estimated_cost": 4,
        }],
    }


ROUTES = [_route("build"), _route("verify", "build")]


def _attempt(stage, status, number):
    attempt = {"stage": stage, "role": "worker", "status": status,
               "attempt_id": f"{number:032x}", "profile": "primary"}
    if status in {"COMPLETED", "FAILED"}:
        attempt["evidence_ref"] = f"evidence-{stage}"
    if status == "HOLD":
        attempt["reason"] = "needs a human"
    if status == "RESERVED":
        attempt["reserved_at"] = NOW
    return attempt


def make_packet(directory, task_id, attempts=(), *, routes=ROUTES):
    """Write a real Task Packet and linked Run State; return the packet path."""
    directory.mkdir(parents=True, exist_ok=True)
    routing = {"run_state": "run-state.md", "routes": routes}
    packet = (f"## identity\n\n- task_id: {task_id}\n\n"
              f"## routing\n\n{FENCE}json\n{json.dumps(routing)}\n{FENCE}\n")
    packet_path = directory / "task.md"
    packet_path.write_bytes(packet.encode("utf-8"))
    main = {"thread_id": "main", "invocation_id": "main-turn", "started_at": START}
    state = {"task_id": task_id, "as_of": NOW, "main": main, "dispatches": []}
    if attempts:
        state["advance"] = {
            "packet_sha256": hashlib.sha256(packet_path.read_bytes()).hexdigest(),
            "main": dict(main), "authority": None,
            "attempts": [_attempt(stage, status, index + 1)
                         for index, (stage, status) in enumerate(attempts)],
        }
    text = f"## routing observations\n\n{FENCE}json\n{json.dumps(state)}\n{FENCE}\n"
    (directory / "run-state.md").write_bytes(text.encode("utf-8"))
    return packet_path


DONE = (("build", "COMPLETED"), ("verify", "COMPLETED"))


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "governance_tools.orchestrator_status", *args],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )


def packet_args(*paths):
    args = []
    for path in paths:
        args += ["--task-packet", str(path)]
    return args


@pytest.fixture
def batch(tmp_path):
    return {
        "done-a": make_packet(tmp_path / "a", "done-a", DONE),
        "hold-b": make_packet(tmp_path / "b", "hold-b", (("build", "COMPLETED"), ("verify", "HOLD"))),
        "done-c": make_packet(tmp_path / "c", "done-c", DONE),
        "ready-d": make_packet(tmp_path / "d", "ready-d", (("build", "COMPLETED"),)),
    }


def test_evaluate_many_is_public_and_summarizes_a_mixed_batch(batch):
    result = orchestrator_status.evaluate_many(list(batch.values()))
    assert [item["task_id"] for item in result["packets"]] == list(batch)
    assert [item["status"] for item in result["packets"]] == ["COMPLETED", "HOLD", "COMPLETED", "READY"]
    assert [item["task_packet"] for item in result["packets"]] == [str(p) for p in batch.values()]
    assert result["summary"] == {
        "total": 4,
        "by_status": {"COMPLETED": 2, "HOLD": 1, "READY": 1},
        "next": ["ready-d"],
        "terminal": ["done-a", "done-c"],
        "errors": [],
    }


def test_cli_with_two_or_more_packets_prints_the_batch_object_and_exits_zero(batch):
    process = cli(*packet_args(*batch.values()))
    assert process.returncode == 0, process.stderr
    printed = json.loads(process.stdout)
    assert set(printed) == {"packets", "summary"}
    assert printed == json.loads(json.dumps(orchestrator_status.evaluate_many(list(batch.values()))))
    assert printed["summary"]["next"] == ["ready-d"]


def test_status_precedence_and_next_follow_input_order(tmp_path):
    paths = [
        make_packet(tmp_path / "1", "ready-1", (("build", "COMPLETED"),)),
        make_packet(tmp_path / "2", "running-2", (("build", "COMPLETED"), ("verify", "RESERVED"))),
        make_packet(tmp_path / "3", "failed-3", (("build", "FAILED"),)),
        make_packet(tmp_path / "4", "ready-4", (("build", "COMPLETED"),)),
        make_packet(tmp_path / "5", "fresh-5"),
    ]
    summary = orchestrator_status.evaluate_many(paths)["summary"]
    assert summary["by_status"] == {"READY": 3, "RUNNING": 1, "FAILED": 1}
    assert summary["next"] == ["ready-1", "ready-4", "fresh-5"]
    assert summary["terminal"] == ["failed-3"]


@pytest.mark.parametrize("blocked_status", ["FAILED", "HOLD", "RESERVED"])
def test_independent_work_is_next_despite_a_blocked_sibling(tmp_path, blocked_status):
    routes = [_route("blocked"), _route("dependent", "blocked"), _route("independent")]
    path = make_packet(tmp_path, "mixed", [("blocked", blocked_status)], routes=routes)
    state = (tmp_path / "run-state.md").read_bytes()

    batch = orchestrator_status.evaluate_many([path])

    assert batch["packets"][0]["status"] == "READY"
    assert batch["summary"]["next"] == ["mixed"]
    assert batch["summary"]["terminal"] == []
    assert (tmp_path / "run-state.md").read_bytes() == state


@pytest.mark.parametrize("outcome", ["FAILED", "HOLD"])
def test_reservation_does_not_hide_an_unresolved_sibling_or_finish_the_packet(tmp_path, outcome):
    routes = [_route("interrupted"), _route("other")]
    path = make_packet(tmp_path, "mixed", [("interrupted", "RESERVED"), ("other", outcome)],
                       routes=routes)
    batch = orchestrator_status.evaluate_many([path])
    assert batch["packets"][0]["status"] == outcome
    assert batch["summary"]["next"] == batch["summary"]["terminal"] == []


def test_full_reservation_capacity_prevents_another_start(tmp_path):
    routes = [_route("first"), _route("second"), _route("next")]
    path = make_packet(tmp_path, "occupied", [("first", "RESERVED"), ("second", "RESERVED")],
                       routes=routes)
    batch = orchestrator_status.evaluate_many([path])
    assert batch["packets"][0]["status"] == "RUNNING"
    assert batch["summary"]["next"] == []


def test_route_over_its_packet_budget_is_held_before_dispatch(tmp_path):
    route = {**_route("expensive"), "budget_remaining": 0}
    path = make_packet(tmp_path, "over-budget", routes=[route])
    batch = orchestrator_status.evaluate_many([path])
    assert batch["packets"][0]["status"] == "HOLD"
    assert batch["summary"]["next"] == []


def test_unreadable_packets_become_error_entries_and_do_not_stop_the_batch(tmp_path, batch):
    missing = tmp_path / "gone" / "task.md"
    mismatched = make_packet(tmp_path / "m", "claims-x")
    state = mismatched.parent / "run-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace('"task_id": "claims-x"', '"task_id": "other"'),
                     encoding="utf-8")
    paths = [batch["done-a"], missing, mismatched, batch["ready-d"]]
    result = orchestrator_status.evaluate_many(paths)
    ok_a, gone, bad, ok_d = result["packets"]
    assert ok_a["status"] == "COMPLETED" and ok_d["status"] == "READY"
    assert set(gone) == {"task_packet", "error"} and gone["task_packet"] == str(missing)
    assert set(bad) == {"task_packet", "error"} and bad["task_packet"] == str(mismatched)
    assert gone["error"] and bad["error"]
    assert result["summary"] == {
        "total": 4, "by_status": {"COMPLETED": 1, "READY": 1},
        "next": ["ready-d"], "terminal": ["done-a"], "errors": [str(missing), str(mismatched)],
    }


def test_cli_exits_two_when_any_packet_errors_but_still_prints_every_result(tmp_path, batch):
    missing = tmp_path / "gone" / "task.md"
    process = cli(*packet_args(batch["done-a"], missing, batch["ready-d"]))
    assert process.returncode == 2
    printed = json.loads(process.stdout)
    assert [("error" in item) for item in printed["packets"]] == [False, True, False]
    assert printed["summary"]["errors"] == [str(missing)]
    assert printed["summary"]["next"] == ["ready-d"]


def test_hold_or_failed_packets_alone_do_not_change_the_exit_code(tmp_path, batch):
    failed = make_packet(tmp_path / "f", "failed-f", (("build", "FAILED"),))
    assert cli(*packet_args(batch["hold-b"], failed)).returncode == 0


def test_single_packet_output_and_exit_code_are_unchanged(batch):
    path = batch["ready-d"]
    routing = json.loads(path.read_text(encoding="utf-8").split(FENCE + "json\n")[1].split("\n" + FENCE)[0])
    state_text = (path.parent / "run-state.md").read_text(encoding="utf-8")
    state = json.loads(state_text.split(FENCE + "json\n")[1].split("\n" + FENCE)[0])
    process = cli("--task-packet", str(path))
    assert process.returncode == 0, process.stderr
    printed = json.loads(process.stdout)
    assert printed == json.loads(json.dumps(evaluate("ready-d", routing, state)))
    assert "packets" not in printed and "task_packet" not in printed and "status" not in printed
    assert process.stdout == json.dumps(printed, indent=2) + "\n"


def test_single_packet_error_still_exits_two_without_stdout(tmp_path):
    process = cli("--task-packet", str(tmp_path / "gone" / "task.md"))
    assert process.returncode == 2
    assert process.stdout == ""


@pytest.mark.parametrize("flags", [
    ["--native-events", "native.json"],
    ["--approved-native-sha256", "0" * 64],
    ["--approved-native-provenance", "checked elsewhere"],
])
def test_native_flags_are_rejected_with_more_than_one_packet(batch, flags):
    process = cli(*packet_args(batch["done-a"], batch["ready-d"]), *flags)
    assert process.returncode == 2
    assert process.stdout == ""
    assert "usage:" in process.stderr


def test_batch_evaluation_never_writes_run_state_or_sidecars(tmp_path, batch):
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    orchestrator_status.evaluate_many(list(batch.values()))
    assert cli(*packet_args(*batch.values())).returncode == 0
    after = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert after == before


# Added after the W14 independent review (2026-12-10): a later attempt for the
# same route must never hide an earlier HOLD, FAILED or RESERVED attempt.
@pytest.mark.parametrize("earlier", ["HOLD", "FAILED", "RESERVED"])
def test_duplicate_route_attempts_are_an_error_not_a_hidden_status(tmp_path, earlier):
    path = make_packet(tmp_path / "dup", "dup-x",
                       (("build", earlier), ("build", "COMPLETED"), ("verify", "COMPLETED")))
    result = orchestrator_status.evaluate_many([path, path])
    for entry in result["packets"]:
        assert set(entry) == {"task_packet", "error"}
    assert result["summary"]["by_status"] == {} and result["summary"]["terminal"] == []


def test_units_keep_partial_results_and_reject_wrong_identity(batch, tmp_path):
    missing = tmp_path / "missing.md"
    shared = batch["ready-d"].rename(tmp_path / "d" / "check=1.md")
    result = cli("--unit", f"hold-b={batch['hold-b']}", "--unit", "diagnostic",
                 "--unit", f"missing={missing}", "--unit", f"other={shared}",
                 "--unit", f"ready-d={shared}")
    assert result.returncode == 2
    rows = json.loads(result.stdout)
    assert [row[:2] for row in rows] == [
        ["hold-b", "HOLD"], ["diagnostic", "UNKNOWN"], ["missing", "UNKNOWN"],
        ["other", "UNKNOWN"], ["ready-d", "READY"]]
    assert "no packet" in rows[1][2] and "missing.md" in rows[2][2]
    assert "ready-d" in rows[3][2]


def test_unit_status_is_compact_even_for_one_packet(batch):
    result = cli("--unit", f"done-a={batch['done-a']}")
    assert result.returncode == 0
    assert json.loads(result.stdout) == [["done-a", "COMPLETED", ""]]


@pytest.mark.parametrize("extra", [
    ["--unit", "same"], ["--unit", "=packet"], ["--unit", "bad="],
    ["--task-packet", "p.md"], ["--native-events", "capture.json"],
    ["--approved-native-sha256", "a" * 64], ["--approved-native-provenance", "ref"],
])
def test_units_reject_ambiguous_input_and_unrelated_evidence(extra):
    result = cli("--unit", "same", *extra)
    assert result.returncode == 2 and not result.stdout
    assert "usage:" in result.stderr


def test_inventory_reads_one_shared_packet_and_state_once(batch, monkeypatch):
    from governance_tools import review_evidence

    packet = batch["ready-d"]
    calls = []
    read_text = Path.read_text
    read_controller_file = review_evidence.read_controller_file

    def counted_packet(path, *args, **kwargs):
        calls.append(path)
        return read_text(path, *args, **kwargs)

    def counted_state(path, root):
        calls.append(path)
        return read_controller_file(path, root)

    monkeypatch.setattr(Path, "read_text", counted_packet)
    monkeypatch.setattr(review_evidence, "read_controller_file", counted_state)
    rows = list(orchestrator_status.inspect_inventory({"wrong": str(packet), "ready-d": packet}))
    assert [row[1] for row in rows] == ["UNKNOWN", "READY"]
    assert calls == [packet, packet.with_name("run-state.md")]
