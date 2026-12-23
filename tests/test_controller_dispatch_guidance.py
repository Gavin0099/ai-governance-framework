"""Acceptance tests for two guidance gaps observed on 2026-12-23.

1. The owner asked for Codex to implement, and the Claude hook still ordered a
   `sonnet` subagent.
2. The #574 Packet was compiled without a correction lane. Nothing said so, and
   its changes-requested review could not advance.

These tests start no Git process, so they also run in the read-only T0 sandbox.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from governance_tools import orchestrator_packet
from runtime_hooks.adapters.claude_code import model_route_hint as hint

OWNER_CHOICE = (
    "If the owner's own message assigns this work to another executor "
    "(for example Codex), follow that assignment instead."
)
NOTE = "no repair lane"
HEAD = "a" * 40


@pytest.mark.parametrize("prompt, profile", [
    ("你統整 codex實作", "sonnet"),
    ("fix the parser bug, let Codex implement it", "sonnet"),
    ("security review of the boundary validator", "opus"),
])
def test_claude_model_hint_yields_to_an_executor_named_by_the_owner(prompt, profile):
    text = hint.route_hint(prompt)
    assert text.count(OWNER_CHOICE) == 1
    # The default for everyone who named no executor stays in place.
    assert f"Agent tool and model `{profile}`" in text
    assert "also when your session model is stronger" in text


def test_hints_without_a_claude_delegation_order_are_unchanged():
    assert OWNER_CHOICE not in hint.route_hint("run the tests")
    for platform in ("copilot", "antigravity"):
        text = hint.route_hint("fix the parser bug", platform)
        assert text and OWNER_CHOICE not in text
    assert hint.route_hint("ok") is None


def _ref(stage, role):
    return {"stage": stage, "role": role}


def _route(stage, role, operation, tier, depends=(), paths=(), repair=False):
    model = "deterministic" if tier == "T0" else "gpt-6.1-sol"
    row = {
        "stage": stage, "role": role, "operation": operation, "tier": tier, "provider": "openai",
        "budget_remaining": 1, "write_paths": list(paths), "depends_on": list(depends),
        "candidates": [{"id": model, "model": model, "tier": tier, "provider": "openai", "effort": None,
                        "allowed": True, "available": True, "estimated_cost": int(tier != "T0")}],
    }
    return row | ({"repair_for": _ref("review", "reviewer")} if repair else {})


def _plan(repair):
    rows = [
        _route("build", "implementer", "implement_patch", "T2", paths=("src/a.py",)),
        _route("test", "tester", "test_candidate", "T0", (_ref("build", "implementer"),)),
        _route("review", "reviewer", "review_candidate", "T2", (_ref("test", "tester"),)),
    ]
    if repair:
        rows += [
            _route("fix", "implementer", "implement_patch", "T2", (_ref("review", "reviewer"),), ("src/a.py",), True),
            _route("retest", "tester", "test_candidate", "T0", (_ref("fix", "implementer"),), (), True),
            _route("rereview", "reviewer", "review_candidate", "T2", (_ref("retest", "tester"),), (), True),
        ]
    return rows


@pytest.fixture
def compile_cli(tmp_path, monkeypatch, capsys):
    repo = (tmp_path / "repo").resolve()
    (repo / "memory").mkdir(parents=True)
    monkeypatch.setattr(orchestrator_packet, "_git_identity", lambda root, expected: (HEAD, "main"))

    def run(routes):
        requirement, plan = tmp_path / "requirement.txt", tmp_path / "plan.json"
        requirement.write_text("Count wrong answers.", encoding="utf-8")
        plan.write_text(json.dumps({"done": "Counts are right.", "routes": routes}), encoding="utf-8")
        code = orchestrator_packet.main([
            "--repo-root", str(repo), "--output-dir", str(repo / "memory/run"), "--task-id", "stats",
            "--requirement-file", str(requirement), "--plan-file", str(plan),
            "--controller-thread-id", "thread", "--controller-invocation-id", "turn",
            "--allow-path", "src/a.py", "--allow-profile", "gpt-6.1-sol", "--expected-head", HEAD,
        ])
        streams = capsys.readouterr()
        return code, json.loads(streams.out), streams.err

    return run


def test_packet_without_a_correction_lane_says_so_and_still_compiles(compile_cli):
    code, result, err = compile_cli(_plan(repair=False))
    assert code == 0 and Path(result["task_packet"]).is_file()
    assert result["repair_lane"] is False
    assert err.count(NOTE) == 1 and "repair_for" in err


def test_packet_with_a_correction_lane_is_silent(compile_cli):
    code, result, err = compile_cli(_plan(repair=True))
    assert code == 0 and result["repair_lane"] is True and err == ""


def test_packet_without_implementation_work_needs_no_note(compile_cli):
    code, result, err = compile_cli([_route("head", "tester", "verify_git_head", "T0")])
    assert code == 0 and result["repair_lane"] is False and err == ""
