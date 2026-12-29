from __future__ import annotations

import json
from pathlib import Path

import pytest

from governance_tools import model_select_dispatch as dispatch
from governance_tools import orchestrator_delivery as delivery
from governance_tools import orchestrator_packet as compiler
from governance_tools.orchestrator_packet import materialize_packet
from tests.test_dispatch_support import (
    _CODEX_PROFILE, _delivery_cli, _implementation_receipt, _prepare_foreground_worker, _support, native_worker,
)
from tests.test_orchestrator_delivery import advance as advance_product, product, route
from tests.test_orchestrator_native_work import worker


def _controller_capabilities(level="qualified"):
    observation = _support()["observations"][0]
    observation.update(role="implementer", task_kind="implementation", tool_environment="codex-cli-readonly")
    for ability in ("planning", "decomposition", "implementation"):
        observation["capabilities"][ability]["status"] = level
    return {
        "observations": [observation],
        "tool_environments": {
            "codex_cli": {
                "tool_environment": "codex-cli-readonly",
                "available_tools": ["read_workspace", "propose_text_patch", "inspect_terminal"],
            },
            "vscode_agent_host": {
                "tool_environment": "editor-readonly",
                "available_tools": ["read_workspace", "propose_text_patch", "inspect_editor"],
            },
        },
    }


def _routes():
    return [
        route("implement", "implement_patch", "implementer", ["counter.txt"]),
        route("test", "test_candidate", "tester", [], ("implement", "implementer")),
        route("review", "review_candidate", "reviewer", [], ("test", "tester")),
    ]


def _packet(product, level="qualified", *, routes=None, capabilities=None):
    root, _, head = product
    return materialize_packet(
        repo_root=root, output_dir=root / "memory" / "mission-allocation", task_id="counter-improvement",
        requirement="Increase the counter.", done="The tracked counter test and independent review pass.",
        routes=_routes() if routes is None else routes,
        controller_thread_id="main-thread", controller_invocation_id="main-invocation",
        allowed_paths=("counter.txt",), allowed_profiles=(_CODEX_PROFILE,), expected_head=head,
        controller_capabilities=_controller_capabilities(level) if capabilities is None else capabilities,
    )


def test_compiler_automatically_builds_reviewable_support_from_controller_observations(product, worker, monkeypatch, capsys):
    calls = _prepare_foreground_worker(worker, monkeypatch)
    packet = _packet(product, "limited")

    assert _delivery_cli(product, packet) == 0
    audit = _implementation_receipt(product, json.loads(capsys.readouterr().out))["native"]["audit"]

    assert len(calls) == 1
    assert "Controller-provided work steps" in calls[0][1]
    assert "counter.txt" in calls[0][1]
    assert audit["dispatch_support"]["decisions"][0]["responsible"] == "controller"


@pytest.mark.parametrize("ide_case", ["different_tools", "missing_required_tool", "exact_ide_evidence", "wrong_environment"])
def test_c25_same_model_refits_tools_and_evidence_in_cli_and_ide(product, native_worker, monkeypatch, ide_case):
    controller = _controller_capabilities()
    ide = controller["tool_environments"]["vscode_agent_host"]
    if ide_case == "missing_required_tool":
        ide["available_tools"].remove("propose_text_patch")
    if ide_case in {"exact_ide_evidence", "wrong_environment"}:
        observation = dict(controller["observations"][0])
        observation.update(
            platform="vscode", entrypoint="vscode_agent_host", effort=None,
            tool_environment="editor-readonly" if ide_case == "exact_ide_evidence" else "older-editor",
        )
        controller["observations"].append(observation)
    packet = _packet(product, capabilities=controller)
    support = delivery._approved_dispatch_support(Path(packet["task_packet"]).read_text(encoding="utf-8"))["implement"]
    actions = []

    def editor(profile, task, cwd, state_root):
        action = "checked controller first batch" if "Controller-provided work steps" in task else "planned independently"
        actions.append((profile, action))
        return {"rc": 0, "stdout": action, "stderr": "", "effective_model": profile}

    monkeypatch.setattr(dispatch, "_vscode_executor", editor)
    common = dict(
        task_kind="implementation", requested_profile=_CODEX_PROFILE, strict_profile=True,
        max_escalations=0, dispatch_support=support,
    )
    task = "Increase the counter within the approved path."
    cli_result = dispatch.dispatch_task(task, platform="codex", **common)
    ide_result = dispatch.dispatch_task(
        task, platform="vscode", vscode_profiles={"T1": "bounded-summary-model", "T2": _CODEX_PROFILE},
        **common,
    )
    cli_decision = cli_result["dispatch_support"]["decisions"][0]
    ide_decision = ide_result["dispatch_support"]["decisions"][0]

    assert cli_result["status"] == "COMPLETED"
    assert cli_decision["responsible"] == "worker"
    assert len(native_worker) == 1
    assert "Plan and sequence" in native_worker[0][1]
    assert cli_decision["identity"]["model"] == ide_decision["identity"]["model"] == _CODEX_PROFILE
    assert cli_decision["identity"]["entrypoint"] == "codex_cli"
    assert ide_decision["identity"]["entrypoint"] == "vscode_agent_host"
    assert "inspect_terminal" in cli_decision["tools"]["available"]
    assert "inspect_terminal" not in ide_decision["tools"]["available"]
    assert "inspect_editor" in ide_decision["tools"]["available"]

    if ide_case == "missing_required_tool":
        assert ide_result["status"] == "HOLD"
        assert ide_result["hold_reason"] == "dispatch_support_required_tools_unavailable"
        assert ide_decision["missing_tools"] == ["propose_text_patch"]
        assert not actions
    else:
        assert ide_result["status"] == "COMPLETED"
        assert ide_decision["state"] == "APPLIED"
        if ide_case == "exact_ide_evidence":
            assert ide_decision["responsible"] == "worker"
            assert actions == [(_CODEX_PROFILE, "planned independently")]
        else:
            assert ide_decision["responsible"] == "controller"
            assert ide_decision["capabilities"]["planning"]["status"] == "unknown"
            assert actions == [(_CODEX_PROFILE, "checked controller first batch")]


@pytest.mark.parametrize("level", ["qualified", "limited", "unknown", "unavailable"])
@pytest.mark.parametrize("blocked_by", ["revocation", "debit", "path", "other_agent_profile"])
def test_c28_all_capability_levels_keep_dispatch_guards(product, worker, monkeypatch, level, blocked_by):
    root, worktree, head = product
    calls = _prepare_foreground_worker(worker, monkeypatch)
    controller = _controller_capabilities(level)
    alternate = dict(controller["observations"][0], role="reviewer", model="gpt-6.2-sol")
    controller["observations"].append(alternate)
    packet = _packet(product, capabilities=controller)
    path = Path(packet["task_packet"])
    options = dict(
        repo_root=root, worktree=worktree, expected_head=head,
        approved_packet_sha256=packet["packet_sha256"], approved_paths=("counter.txt",),
        approved_profiles=(_CODEX_PROFILE,), test_files=("test_counter.py",),
    )
    if blocked_by == "revocation":
        options["dispatch_guard"] = lambda: False
    elif blocked_by == "debit":
        options["before_model"] = lambda: False
    elif blocked_by == "path":
        options["approved_paths"] = ("fixed.txt",)
    else:
        options["approved_profiles"] = ("gpt-6.2-sol",)

    if blocked_by == "debit":
        result = delivery.advance_delivery(path, **options)
        assert _implementation_receipt(product, result)["reason"] == "model budget unavailable"
    else:
        reason = "exceeds the approved allowlist" if blocked_by == "path" else "dispatcher refused"
        with pytest.raises(ValueError, match=reason):
            delivery.advance_delivery(path, **options)

    assert not calls
    assert (worktree / "counter.txt").read_text(encoding="utf-8").strip() == "1"


def test_observation_from_another_agent_role_does_not_qualify_implementation(product, worker, monkeypatch, capsys):
    calls = _prepare_foreground_worker(worker, monkeypatch)
    facts = _controller_capabilities()
    facts["observations"][0]["role"] = "reviewer"
    packet = _packet(product, capabilities=facts)

    assert _delivery_cli(product, packet) == 0
    audit = _implementation_receipt(product, json.loads(capsys.readouterr().out))["native"]["audit"]
    decision = audit["dispatch_support"]["decisions"][0]

    assert decision["responsible"] == "controller"
    assert decision["capabilities"]["planning"]["status"] == "unknown"
    assert "Controller-provided work steps" in calls[0][1]


def test_packet_compiler_cli_keeps_controller_capabilities_out_of_planner_input(product, worker, monkeypatch, capsys):
    root, _, head = product
    calls = _prepare_foreground_worker(worker, monkeypatch)
    plan_file = root / "memory" / "planner.json"
    facts_file = root / "memory" / "observations.json"
    requirement = root / "memory" / "requirement.md"
    proposed = {"done": "Verify and review the increase.", "routes": _routes()}
    facts = _controller_capabilities("limited")
    plan_file.write_text(json.dumps({**proposed, "controller_capabilities": facts}), encoding="utf-8")
    facts_file.write_text(json.dumps(facts), encoding="utf-8")
    requirement.write_text("Increase the counter.", encoding="utf-8")
    argv = [
        "--repo-root", str(root), "--output-dir", str(root / "memory" / "cli-allocation"),
        "--task-id", "counter-improvement", "--requirement-file", str(requirement),
        "--plan-file", str(plan_file), "--controller-capabilities-file", str(facts_file),
        "--controller-thread-id", "main-thread", "--controller-invocation-id", "main-invocation",
        "--allow-path", "counter.txt", "--allow-profile", _CODEX_PROFILE, "--expected-head", head,
    ]
    with pytest.raises(SystemExit) as error:
        compiler.main(argv)
    assert error.value.code == 2
    assert "planner input must supply done and routes" in capsys.readouterr().err

    plan_file.write_text(json.dumps(proposed), encoding="utf-8")
    assert compiler.main(argv) == 0
    packet = json.loads(capsys.readouterr().out)
    assert _delivery_cli(product, packet) == 0
    result = json.loads(capsys.readouterr().out)
    audit = _implementation_receipt(product, result)["native"]["audit"]
    assert audit["dispatch_support"]["decisions"][0]["responsible"] == "controller"
    assert "Controller-provided work steps" in calls[0][1]


@pytest.mark.parametrize("level", ["qualified", "limited", "unknown", "unavailable"])
def test_c28_late_revocation_after_budget_callback_prevents_worker(product, worker, monkeypatch, level):
    packet = _packet(product, level)
    calls = _prepare_foreground_worker(worker, monkeypatch)
    permission = True
    debit_attempts = []

    def reserve_budget():
        nonlocal permission
        debit_attempts.append("reserved")
        permission = False
        return True

    result = advance_product(
        product, packet, before_model=reserve_budget, dispatch_guard=lambda: permission,
    )

    assert debit_attempts == ["reserved"]
    assert _implementation_receipt(product, result)["reason"] == "implementation admission expired or revoked"
    assert not calls


def test_c28_strong_observation_cannot_replace_packet_budget(product, worker, monkeypatch):
    plan = _routes()
    plan[0]["budget_remaining"] = 0
    packet = _packet(product, routes=plan)
    calls = _prepare_foreground_worker(worker, monkeypatch)

    result = advance_product(product, packet)

    assert not result["advance"]["attempts"]
    assert not calls
