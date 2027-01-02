from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from governance_tools import model_select_dispatch, orchestrator_dispatch, orchestrator_status


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def _route(stage, operation="verify_git_head", *, prerequisite=None, native=False):
    model = "gpt-6-luna" if native else "deterministic"
    tier = "T1" if native else "T0"
    return {
        "stage": stage, "role": "tester", "tier": tier, "provider": "openai",
        "operation": operation, "write_paths": [], "budget_remaining": 1,
        "depends_on": [{"stage": prerequisite, "role": "tester"}] if prerequisite else [],
        "candidates": [{
            "id": model, "provider": "openai", "model": model,
            "effort": "low" if native else None,
            "tier": tier, "allowed": True, "available": True, "estimated_cost": 1,
        }],
    }


@pytest.fixture
def worktree(tmp_path, plan_policy):
    _git(tmp_path, "init")
    _git(tmp_path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "--allow-empty", "-m", "Fixture")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD")


def _packet(repo, routes):
    evidence = repo / "memory"
    evidence.mkdir()
    state = evidence / "run-state.md"
    state.write_text(
        "## routing observations\n\n" + "```json\n" + json.dumps({
            "task_id": "cfi-fixture", "as_of": "2026-12-04T10:10:00Z",
            "main": {"thread_id": "controller", "invocation_id": "test",
                     "started_at": "2026-12-04T10:00:00Z"},
            "dispatches": [],
        }) + "\n```\n", encoding="utf-8",
    )
    packet = evidence / "packet.md"
    packet.write_text(
        "## identity\n\n- task_id: cfi-fixture\n\n## routing\n\n" + "```json\n"
        + json.dumps({"run_state": state.name, "routes": routes}) + "\n```\n",
        encoding="utf-8",
    )
    return packet, hashlib.sha256(packet.read_bytes()).hexdigest()


def test_existing_dispatcher_executes_local_head_checks_and_advances_dependencies(worktree):
    repo, head = worktree
    packet, digest = _packet(repo, [
        _route("version"), _route("parallel"), _route("next", prerequisite="version"),
    ])

    first = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
    )
    replay = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
    )

    assert {entry["status"] for entry in first["advance"]["routes"]} == {"COMPLETED"}
    assert first["advance"] == replay["advance"]
    receipts = list(packet.parent.glob("dispatch-*.json"))
    assert len(receipts) == 3
    for receipt in receipts:
        audit = json.loads(receipt.read_text(encoding="utf-8"))
        assert audit["dispatch"] is None
        assert audit["preflight"]["attempts"][0]["usage"]["input_tokens"] == 0


@pytest.mark.parametrize("case", ["no_authority", "wrong_head", "wrong_effort", "observed_mismatch",
                                  "missing_effort", "verified", "different_answer", "no_tool",
                                  "tool_failure", "host_failure"])
def test_native_model_lookup_requires_authority_and_acceptance(worktree, monkeypatch, case):
    repo, head = worktree
    native = _route("lookup", "read_git_head", native=True)
    if case == "wrong_effort":
        native["candidates"][0]["effort"] = "high"
    packet, digest = _packet(repo, [native, _route("next", prerequisite="lookup")])
    launches = []

    def native_sandbox(route, prompt, *, cwd, deterministic_cmd, **kwargs):
        launches.append((route, cwd))
        text = "8" * 40 if case == "different_answer" else head
        assert kwargs["timeout"] == 120
        records = [{"type": "item.completed", "item": {"type": "agent_message", "text": text}}]
        if case != "no_tool":
            records.insert(0, {"type": "item.completed", "item": {
                "type": "command_execution", "command": "git rev-parse --verify HEAD",
                "exit_code": int(case == "tool_failure"), "aggregated_output": head,
            }})
        observed = {"observed_mismatch": ["xhigh"], "missing_effort": []}.get(case, ["low"])
        return {"rc": 0, "stdout": "\n".join(map(json.dumps, records)), "effective_model": "gpt-6-luna",
                "model_evidence": {"observed_efforts": observed}}

    monkeypatch.setattr(model_select_dispatch, "_live_executor", native_sandbox)
    def sandbox_command(repo_root, git):
        assert repo_root == repo
        return [git, "--version"] if case == "host_failure" else [git, "rev-parse", "--verify", "HEAD"]

    monkeypatch.setattr(orchestrator_dispatch, "_codex_sandbox_command", sandbox_command)
    profiles = () if case == "no_authority" else ("gpt-6-luna",)
    expected = "9" * len(head) if case == "wrong_head" else head
    result = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=expected,
        approved_profiles=profiles,
    )

    if case == "wrong_head":
        assert result["status"] == "HOLD"
        assert result["preflight"]["attempts"][0]["acceptance_reason"] == "worktree_head_mismatch"
        assert launches == []
        return
    routes = {entry["stage"]: entry["status"] for entry in result["advance"]["routes"]}
    if case == "verified":
        assert routes == {"lookup": "COMPLETED", "next": "COMPLETED"}
    else:
        assert routes == {"lookup": "HOLD", "next": "BLOCKED"}
    assert len(launches) == int(case in {"verified", "different_answer", "no_tool", "tool_failure",
                                         "observed_mismatch", "missing_effort"})
    if case in {"observed_mismatch", "missing_effort"}:
        attempt = result["advance"]["attempts"][0]
        receipt = json.loads((repo / attempt["evidence_ref"]).read_text(encoding="utf-8"))
        expected_hold = "codex_effort_missing" if case == "missing_effort" else "codex_effort_mismatch"
        assert receipt["dispatch"]["hold_reason"] == expected_hold
    if case == "host_failure":
        attempt = result["advance"]["attempts"][0]
        receipt = json.loads((repo / attempt["evidence_ref"]).read_text(encoding="utf-8"))
        assert receipt["codex_sandbox_preflight"]["status"] != "COMPLETED"
        assert receipt["dispatch"] is None
    if launches:
        route, cwd = launches[0]
        assert route["requested_profile"] == "gpt-6-luna"
        assert route["effective_effort"] == "low"
        assert cwd == str(repo)



def test_head_change_between_dependent_routes_holds_later_route(worktree, monkeypatch):
    repo, head = worktree
    packet, digest = _packet(repo, [_route("first"), _route("second", prerequisite="first")])
    finish_attempt = orchestrator_status._finish_attempt
    advanced = []

    def finish_then_advance_head(state, attempt, outcome, packet_data, *, packet_path):
        finish_attempt(state, attempt, outcome, packet_data, packet_path=packet_path)
        # The dependent route cannot start until this completed attempt is recorded.
        if attempt["stage"] == "first" and outcome["status"] == "COMPLETED":
            _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-m", "Advance HEAD")
            advanced.append(_git(repo, "rev-parse", "HEAD"))

    monkeypatch.setattr(orchestrator_status, "_finish_attempt", finish_then_advance_head)
    result = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
    )

    routes = {entry["stage"]: entry["status"] for entry in result["advance"]["routes"]}
    assert routes == {"first": "COMPLETED", "second": "HOLD"}
    attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "second")
    receipt = json.loads((repo / attempt["evidence_ref"]).read_text(encoding="utf-8"))
    assert receipt["preflight"]["attempts"][0]["acceptance_reason"] == "worktree_head_mismatch"
    assert receipt["expected_head"] == head
    assert len(advanced) == 1 and advanced[0] != head


def test_head_change_after_preflight_before_model_read_holds(worktree, monkeypatch):
    repo, head = worktree
    packet, digest = _packet(repo, [
        _route("lookup", "read_git_head", native=True), _route("next", prerequisite="lookup"),
    ])

    def native_sandbox(route, prompt, *, cwd, deterministic_cmd, **kwargs):
        # This executor starts only after both dispatch preflights have succeeded.
        _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "commit", "--allow-empty", "-m", "Advance HEAD")
        new_head = _git(repo, "rev-parse", "HEAD")
        assert new_head != head
        records = [
            {"type": "item.completed", "item": {"type": "command_execution",
             "command": "git rev-parse --verify HEAD", "exit_code": 0, "aggregated_output": new_head}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": new_head}},
        ]
        return {"rc": 0, "stdout": "\n".join(map(json.dumps, records)), "effective_model": "gpt-6-luna",
                "model_evidence": {"observed_efforts": ["low"]}}

    monkeypatch.setattr(model_select_dispatch, "_live_executor", native_sandbox)
    monkeypatch.setattr(orchestrator_dispatch, "_codex_sandbox_command",
                        lambda repo_root, git: [git, "rev-parse", "--verify", "HEAD"])
    result = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
        approved_profiles=("gpt-6-luna",),
    )

    routes = {entry["stage"]: entry["status"] for entry in result["advance"]["routes"]}
    assert routes == {"lookup": "HOLD", "next": "BLOCKED"}
    attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "lookup")
    receipt = json.loads((repo / attempt["evidence_ref"]).read_text(encoding="utf-8"))
    assert receipt["preflight"]["status"] == "COMPLETED"
    assert receipt["codex_sandbox_preflight"]["status"] == "COMPLETED"
    assert receipt["dispatch"]["attempts"][0]["acceptance_reason"] == "native_git_read_unverified"


def test_previously_completed_run_holds_after_worktree_head_changes(worktree):
    repo, head = worktree
    packet, digest = _packet(repo, [_route("check-head")])
    orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
    )
    before = (packet.parent / "run-state.md").read_bytes()

    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "--allow-empty", "-m", "Advance HEAD")
    result = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
    )

    assert result["status"] == "HOLD"
    assert (packet.parent / "run-state.md").read_bytes() == before
    assert len(list(packet.parent.glob("dispatch-*.json"))) == 1


def test_foreground_codex_timeout_leaves_hold_without_replacement(tmp_path, monkeypatch):
    launches = []
    popen = subprocess.Popen

    # The bounded Codex runner waits on a Popen and stops the process tree on
    # timeout (O300 B2 W15-W17), so the fixture times out the wait instead of run().
    class TimedOut:
        def __init__(self, command, *args, **kwargs):
            launches.append(command)
            assert "timeout" not in kwargs and "capture_output" not in kwargs
            assert kwargs["stdin"].read() == b"Lookup"
            assert kwargs["stdout"].fileno() >= 0 and kwargs["stderr"].fileno() >= 0
            self.command = command

        def wait(self, timeout=None):
            assert timeout == 120
            raise subprocess.TimeoutExpired(self.command, timeout)

    def fake_popen(command, *args, **kwargs):
        if command[:2] == ["codex-fixture", "exec"]:
            return TimedOut(command, *args, **kwargs)
        return popen(command, *args, **kwargs)

    monkeypatch.setattr(model_select_dispatch, "_cli", lambda _: "codex-fixture")
    monkeypatch.setattr(model_select_dispatch.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(model_select_dispatch, "_stop_native_process_tree", lambda _process: True)
    audit = model_select_dispatch.dispatch_task(
        "Lookup", platform="codex", cwd=tmp_path, task_kind="lookup",
        codex_timeout=120,
    )
    assert audit["status"] == "HOLD"
    assert audit["hold_reason"] == "codex_dispatch_unconfirmed"
    assert len(launches) == 1
    assert audit["attempts"][0]["usage"]["input_tokens"] is None
