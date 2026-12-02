"""Owner-specified dispatch behavior, refusal boundaries and CLI integration.

Provider fixtures are fixed observations, not live probes. Missing telemetry is
intentionally tested separately from measured zero usage. Native transport
fixtures prove argv and telemetry behavior, not operating-system confinement.
Boundary acceptance below proves pre-execution refusal when confinement is absent.
"""

import copy
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from governance_tools import model_select_dispatch as dispatch


ROOT = Path(__file__).resolve().parents[1]
POLICY = """# Model Routing

## Task Routing Table

Use the authorized task tiers.

## Replacement and hold

Use authorized replacements; hold when none exists.
"""
CLAUDE = {
    "type": "result", "result": "bounded summary", "is_error": False,
    "usage": {"input_tokens": 100, "output_tokens": 25, "cache_read_input_tokens": 40},
    "modelUsage": {"claude-haiku-4-5-20251001": {"inputTokens": 100, "outputTokens": 25}},
    "total_cost_usd": 0.0125, "duration_ms": 1234,
}
CODEX = [
    {"type": "thread.started", "thread_id": "fixed", "model": "gpt-6-luna"},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "summary"}},
    {"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 60,
                                         "output_tokens": 30, "output_tokens_details": {"reasoning_tokens": 10}}},
]


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "model-routing.md"
    path.write_text(POLICY, encoding="utf-8")
    return path


@pytest.fixture
def native_copilot(tmp_path, monkeypatch):
    # Discovery is isolated from the host installation; subprocess is mocked
    # separately by each test so this fixture can never invoke a provider.
    executable = tmp_path / "copilot.exe"
    executable.write_bytes(b"native executable fixture")
    monkeypatch.setattr(dispatch.shutil, "which", Mock(return_value=str(executable)))
    return executable


def observation(model="gpt-6-luna", *, rc=0, cost=0.25, duration=10):
    return {"rc": rc, "stdout": "answer", "stderr": "" if rc == 0 else "failed",
            "effective_model": model,
            "usage": {"input_tokens": 12, "output_tokens": 3, "cache_read_tokens": 4,
                      "reasoning_tokens": 2, "cost_usd": cost, "duration_ms": duration}}


def write_jsonl(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    return path


def scripted(*results):
    return Mock(side_effect=copy.deepcopy(results))


@pytest.mark.parametrize("kind,tier", [
    ("git_sha", "T0"), ("sha", "T0"), ("status", "T0"), ("git_status", "T0"),
    ("ci", "T0"), ("test_run", "T0"), ("arithmetic", "T0"),
    ("summary", "T1"), ("list", "T1"), ("format", "T1"), ("lookup", "T1"),
    ("implement", "T2"), ("bugfix", "T2"), ("refactor", "T2"),
    ("review", "T2"), ("test_author", "T2"), ("security", "T3"),
    ("architecture", "T3"), ("governance_authority", "T3"), ("ambiguous_root_cause", "T3"),
])
def test_classify_explicit_kinds_without_model_hints(kind, tier):
    assert dispatch.classify_task_tier("A bounded operation", task_kind=kind) == (tier, f"task_kind: {kind}")
    assert dispatch.classify_task_tier(kind)[0] == tier


@pytest.mark.parametrize("text,tier", [
    ("Retrieve git SHA", "T0"), ("git status --short", "T0"), ("Query CI", "T0"),
    ("Check CI status", "T0"), ("Run the tests", "T0"), ("pytest tests/test_x.py", "T0"),
    ("Arithmetic over measured data", "T0"), ("2 * (3 + 4)", "T0"), ("Calculate 2 + 2", "T0"),
    ("Summarize the supplied notes", "T1"), ("List the supplied filenames", "T1"),
    ("Format this supplied table", "T1"), ("Look up a known entry", "T1"),
    ("Summarize the git diff", "T1"), ("Implement a helper", "T2"), ("Fix the parser", "T2"),
    ("Refactor a helper", "T2"), ("Review CI failures", "T2"), ("Write tests for a helper", "T2"),
    ("Assess security implications", "T3"), ("Choose the architecture", "T3"),
    ("Decide governance authority", "T3"), ("Investigate an ambiguous root cause", "T3"),
    ("Investigate CI failure", "T2"), ("Please handle this", "T2"), ("處理這份資料", "T2"),
])
def test_classify_description_without_profile_hints(text, tier):
    result = dispatch.classify_task_tier(text)
    assert result[0] == tier
    assert result == dispatch.classify_task_tier(text)
    assert isinstance(result[1], str) and result[1]


@pytest.mark.parametrize("value", [None, "", " \n\t", 0, False, [], {}, b"git sha"])
def test_classify_empty_or_non_string_fails_closed(value):
    with pytest.raises(ValueError, match="task_description"):
        dispatch.classify_task_tier(value, task_kind="git_sha")


@pytest.mark.parametrize("kwargs", [{"task_kind": []}, {"task_kind": " "}, {"risk_level": 2}, {"risk_level": ""}])
def test_classify_malformed_metadata_is_rejected(kwargs):
    with pytest.raises(ValueError):
        dispatch.classify_task_tier("summary", **kwargs)


@pytest.mark.parametrize("kind", ["git_sha", "status", "ci", "test_run", "arithmetic"])
def test_classify_t0_stays_deterministic_in_l2_work(kind):
    assert dispatch.classify_task_tier("Perform the operation", task_kind=kind, risk_level="L2")[0] == "T0"
    assert dispatch.classify_task_tier(kind, risk_level="L2")[0] == "T0"


def test_classify_risk_and_kind_normalization_and_conservative_fallback():
    assert dispatch.classify_task_tier("opaque", task_kind=" TEST-RUN ", risk_level="l2")[0] == "T0"
    assert dispatch.classify_task_tier("security text", task_kind="summary")[0] == "T1"
    assert dispatch.classify_task_tier("summary", risk_level=" L2 ")[0] == "T3"
    assert dispatch.classify_task_tier("security", risk_level="L0")[0] == "T3"
    assert dispatch.classify_task_tier("opaque", task_kind="unknown") == ("T2", "conservative fallback: T2")
    assert dispatch.classify_task_tier("haiku sonnet gpt-6-luna")[0] == "T2"


def test_dispatch_selects_real_route_before_executor_and_returns_full_audit(policy):
    order = []
    real_select = dispatch.select_route

    def select(*args, **kwargs):
        order.append("select")
        return real_select(*args, **kwargs)

    def execute(route, task, *, cwd, deterministic_cmd):
        order.append("execute")
        assert route["effective_profile"] == "gpt-6-luna"
        assert task == "Summarize input"
        assert cwd == str(ROOT) and deterministic_cmd is None
        return observation()

    with patch.object(dispatch, "select_route", side_effect=select) as router:
        result = dispatch.dispatch_task("Summarize input", platform="codex", cwd=ROOT,
                                        policy_path=policy, executor=execute)
    assert order == ["select", "execute"] and router.call_count == 1
    assert result == {
        "status": "COMPLETED", "executed": True, "initial_tier": "T1", "final_tier": "T1",
        "tier_reason": "description: T1", "escalated": False, "escalation_count": 0,
        "final_profile": "gpt-6-luna", "final_effective_model": "gpt-6-luna", "model_verified": True,
        "hold_reason": None, "capability_limit": None, "total_cost_usd": 0.25, "total_duration_ms": 10,
        "tool_grant": None, "allowed_commands": [], "execution_mode": "legacy_operator",
        "attempts": [{"route": real_select("codex", "T1", policy_path=policy), **observation(),
                      "model_verified": True, "accepted": True, "acceptance_reason": None}],
    }
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize("kwargs,reason", [
    ({"available_profiles": []}, "no_authorized_profile_available"),
    ({"requested_profile": "missing", "strict_profile": True}, "required_profile_unavailable: missing"),
    ({"task_kind": "git_sha", "available_profiles": ["gpt-6-luna"]}, "t0_requires_deterministic"),
    ({"task_kind": "git_sha", "requested_profile": "gpt-6.1-sol"}, "t0_requires_deterministic"),
])
def test_dispatch_hold_never_calls_executor_or_acceptance(policy, kwargs, reason):
    executor, acceptance = Mock(), Mock()
    with patch.object(dispatch, "select_route", wraps=dispatch.select_route) as select:
        result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                        executor=executor, acceptance_check=acceptance, **kwargs)
    assert select.call_count == 1
    executor.assert_not_called()
    acceptance.assert_not_called()
    assert result["status"] == "HOLD" and result["executed"] is False
    assert result["hold_reason"] == reason
    assert result["attempts"] == [] and result["escalation_count"] == 0
    assert result["total_cost_usd"] == 0 and result["total_duration_ms"] == 0
    assert result["final_effective_model"] is None and result["model_verified"] is False


@pytest.mark.parametrize("content", [None, "", "## Task Routing Table\n\nx\n"])
def test_dispatch_policy_gate_prevents_all_execution(tmp_path, content):
    policy = tmp_path / "policy.md"
    if content is not None:
        policy.write_text(content, encoding="utf-8")
    executor = Mock()
    result = dispatch.dispatch_task("summary", platform="claude", policy_path=policy, executor=executor)
    assert result["status"] == "HOLD" and result["hold_reason"].startswith("policy_")
    assert result["attempts"] == []
    executor.assert_not_called()


def test_dispatch_rejected_attempt_escalates_with_same_task_and_acceptance(policy):
    executor = scripted(observation("claude-haiku-4-5", cost=0.1, duration=10),
                        observation("claude-sonnet-5", cost=0.2, duration=20))
    acceptance = Mock(side_effect=[(False, "source fidelity failure"), (True, "source checked")])
    with patch.object(dispatch, "escalate_route", wraps=dispatch.escalate_route) as escalate:
        result = dispatch.dispatch_task("summary", platform="claude", policy_path=policy, executor=executor,
                                        acceptance_check=acceptance, available_profiles=iter(["haiku", "sonnet"]))
    assert result["status"] == "COMPLETED" and result["escalated"] is True
    assert result["escalation_count"] == 1 and escalate.call_count == 1
    assert result["initial_tier"] == "T1" and result["final_tier"] == "T2"
    assert result["final_profile"] == "sonnet" and result["model_verified"] is True
    assert result["final_effective_model"] == "claude-sonnet-5"
    assert result["total_cost_usd"] == pytest.approx(0.3) and result["total_duration_ms"] == 30
    assert [a["acceptance_reason"] for a in result["attempts"]] == ["source fidelity failure", "source checked"]
    assert [call.args[1] for call in executor.call_args_list] == ["summary", "summary"]
    assert acceptance.call_count == 2


def test_dispatch_nonzero_exit_escalates_without_running_acceptance_on_failure(policy):
    executor = scripted(observation(rc=7), observation("gpt-6.1-sol"))
    acceptance = Mock(return_value=(True, "ok"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=executor, acceptance_check=acceptance)
    assert result["status"] == "COMPLETED" and len(result["attempts"]) == 2
    assert result["attempts"][0]["rc"] == 7
    assert result["attempts"][0]["acceptance_reason"] == "executor_exit: 7"
    assert result["final_profile"] == "gpt-6.1-sol" and result["model_verified"] is True
    acceptance.assert_called_once()


@pytest.mark.parametrize("platform,profile,model", [
    ("codex", "gpt-6-luna", "gpt-6-luna"), ("claude", "haiku", "claude-haiku-4-5"),
])
@pytest.mark.parametrize("rc", [0, 7])
@pytest.mark.parametrize("limit", [0, 2])
def test_dispatch_strict_requested_profile_holds_after_failure(policy, platform, profile, model, rc, limit):
    executor = scripted(observation(model, rc=rc))
    acceptance = Mock(return_value=(False, "rejected"))
    with patch.object(dispatch, "escalate_route", wraps=dispatch.escalate_route) as escalate:
        result = dispatch.dispatch_task("summary", platform=platform, policy_path=policy,
                                        requested_profile=profile, strict_profile=True,
                                        executor=executor, acceptance_check=acceptance, max_escalations=limit)
    assert result["status"] == "HOLD" and result["hold_reason"] == "strict_profile_escalation_blocked"
    assert result["executed"] is True and len(result["attempts"]) == executor.call_count == 1
    assert result["escalation_count"] == 0 and result["escalated"] is False
    assert result["final_tier"] == "T1" and result["final_profile"] == profile
    assert result["attempts"][0]["accepted"] is False
    assert acceptance.call_count == (1 if rc == 0 else 0)
    escalate.assert_not_called()


@pytest.mark.parametrize("kwargs", [{"requested_profile": "gpt-6-luna"}, {"strict_profile": True}])
def test_dispatch_escalation_remains_available_without_strict_explicit_request(policy, kwargs):
    executor = scripted(observation(rc=1), observation("gpt-6.1-sol"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=executor, **kwargs)
    assert result["status"] == "COMPLETED" and executor.call_count == 2
    assert result["escalation_count"] == 1 and result["final_profile"] == "gpt-6.1-sol"


@pytest.mark.parametrize("limit,expected_status,count", [(0, "FAILED", 1), (1, "FAILED", 2), (2, "HOLD", 2), (8, "HOLD", 2)])
def test_dispatch_escalation_cap_and_no_stronger_profile(policy, limit, expected_status, count):
    executor = scripted(observation(rc=1), observation("gpt-6.1-sol", rc=1))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=executor, max_escalations=limit)
    assert result["status"] == expected_status and executor.call_count == count
    assert len(result["attempts"]) == count and result["escalation_count"] == count - 1
    if expected_status == "HOLD":
        assert result["hold_reason"] == "no_stronger_profile_available"
        assert result["final_tier"] == "T3" and result["final_profile"] == "gpt-6.1-sol"
    else:
        assert result["hold_reason"] is None


@pytest.mark.parametrize("kind,profile", [("git_sha", "deterministic"), ("security", "gpt-6.1-sol")])
def test_dispatch_terminal_tiers_hold_after_failure_without_reexecution(policy, kind, profile):
    executor = scripted(observation(profile, rc=1))
    result = dispatch.dispatch_task("operation", task_kind=kind, platform="codex", policy_path=policy, executor=executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "escalation_tier_limit"
    assert len(result["attempts"]) == 1 and executor.call_count == 1
    assert result["escalation_count"] == 0 and result["escalated"] is False


def test_dispatch_higher_initial_fallback_is_not_repeated_as_an_escalation(policy):
    executor = scripted(observation("claude-sonnet-5", rc=1))
    result = dispatch.dispatch_task("summary", platform="claude", available_profiles=["sonnet"],
                                    policy_path=policy, executor=executor)
    assert result["status"] == "HOLD" and result["escalation_count"] == 0
    assert result["attempts"][0]["route"]["decision"] == "FALLBACK"
    assert result["final_profile"] == "sonnet" and executor.call_count == 1


def test_dispatch_policy_revocation_is_rechecked_on_escalation(policy):
    def revoke(attempt):
        policy.write_text("revoked", encoding="utf-8")
        return False, "retry needed"

    executor = scripted(observation())
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=executor, acceptance_check=revoke)
    assert result["status"] == "HOLD" and result["hold_reason"].startswith("policy_missing_section")
    assert executor.call_count == 1 and len(result["attempts"]) == 1


@pytest.mark.parametrize("kwargs", [
    {"max_escalations": -1}, {"max_escalations": True}, {"max_escalations": 1.5},
    {"executor": False}, {"acceptance_check": []}, {"available_profiles": "haiku"},
    {"available_profiles": 4}, {"available_profiles": [""]}, {"platform": "unknown"},
    {"requested_profile": []}, {"strict_profile": 1}, {"deterministic_cmd": "git status"},
    {"deterministic_cmd": []}, {"deterministic_cmd": ["git", 1]}, {"deterministic_cmd": [""]},
])
def test_dispatch_invalid_arguments_never_start_live_executor(policy, kwargs):
    arguments = {"platform": "codex", "policy_path": policy, **kwargs}
    with patch.object(dispatch, "_live_executor") as execute, pytest.raises(ValueError):
        dispatch.dispatch_task("summary", **arguments)
    execute.assert_not_called()


@pytest.mark.parametrize("result", [None, [], {}, {"rc": False}, {"rc": "0"}, {"rc": 0, "stdout": b"x"}])
def test_dispatch_malformed_executor_result_is_audited_failure(policy, result):
    audit = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                  executor=scripted(result), max_escalations=0)
    assert audit["status"] == "FAILED" and audit["executed"] is True
    assert audit["attempts"][0]["rc"] == 1 and "ValueError" in audit["attempts"][0]["stderr"]
    assert audit["model_verified"] is False and audit["total_cost_usd"] is None
    json.dumps(audit, allow_nan=False)


def test_dispatch_executor_exception_is_recorded_then_replaced(policy):
    executor = Mock(side_effect=[FileNotFoundError("CLI missing"), observation("gpt-6.1-sol")])
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=executor)
    assert result["status"] == "COMPLETED" and len(result["attempts"]) == 2
    assert "CLI missing" in result["attempts"][0]["stderr"]
    assert result["total_cost_usd"] is None and result["total_duration_ms"] is None


@pytest.mark.parametrize("verdict", [None, True, (True,), (1, "ok"), (False, 0), [False, "no"]])
def test_dispatch_bad_acceptance_result_is_rejected_and_audited(policy, verdict):
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted(observation()), acceptance_check=lambda a: verdict, max_escalations=0)
    assert result["status"] == "FAILED"
    assert result["attempts"][0]["acceptance_reason"].startswith("acceptance_check_error:")


def test_dispatch_acceptance_exception_escalates_and_callbacks_cannot_mutate_audit(policy):
    def execute(route, task, **kwargs):
        route["effective_profile"] = "untrusted mutation"
        return observation()

    def reject(attempt):
        attempt["route"]["effective_profile"] = "untrusted mutation"
        attempt["usage"]["cost_usd"] = 999
        raise RuntimeError("check failed")

    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=execute,
                                    acceptance_check=reject, max_escalations=1)
    assert result["status"] == "FAILED" and result["escalation_count"] == 1
    assert result["attempts"][0]["route"]["effective_profile"] == "gpt-6-luna"
    assert result["attempts"][1]["route"]["effective_profile"] == "gpt-6.1-sol"
    assert result["total_cost_usd"] == 0.5
    assert "RuntimeError: check failed" in result["attempts"][0]["acceptance_reason"]


@pytest.mark.parametrize("platform,kind,model,verified", [
    ("claude", "summary", "claude-haiku-4-5-20251001", True),
    ("claude", "implement", "claude-sonnet-5", True),
    ("claude", "summary", "claude-sonnet-5", False),
    ("claude", "summary", "haiku", False), ("claude", "summary", "claude-haiku-", False),
    ("claude", "summary", "prefix-claude-haiku-4", False),
    ("codex", "summary", "gpt-6-luna", True), ("codex", "summary", "gpt-6-luna-other", False),
    ("codex", "summary", None, False), ("codex", "summary", "", False),
    ("codex", "git_sha", "deterministic", True), ("codex", "git_sha", "gpt-6-luna", False),
])
def test_dispatch_effective_model_verification_is_observed_not_assumed(policy, platform, kind, model, verified):
    result = dispatch.dispatch_task("operation", task_kind=kind, platform=platform, policy_path=policy,
                                    executor=scripted(observation(model)))
    assert result["status"] == "COMPLETED" and result["model_verified"] is verified
    assert result["attempts"][0]["model_verified"] is verified


def test_dispatch_can_require_model_verification_in_acceptance(policy):
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, max_escalations=0,
                                    executor=scripted(observation("unexpected")),
                                    acceptance_check=lambda a: (a["model_verified"], "verify selected model"))
    assert result["status"] == "FAILED" and result["model_verified"] is False


def test_dispatch_acceptance_success_can_have_no_reason(policy):
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted(observation()), acceptance_check=lambda a: (True, None))
    assert result["status"] == "COMPLETED" and result["attempts"][0]["acceptance_reason"] is None


def test_claude_json_parses_model_usage_and_all_reported_measurements(policy):
    result = dispatch.dispatch_task("summary", platform="claude", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(CLAUDE)}))
    assert result["model_verified"] is True
    assert result["attempts"][0]["usage"] == {
        "input_tokens": 100, "output_tokens": 25, "cache_read_tokens": 40,
        "reasoning_tokens": None, "cost_usd": 0.0125, "duration_ms": 1234,
    }
    assert result["total_cost_usd"] == 0.0125 and result["total_duration_ms"] == 1234


def test_codex_jsonl_parses_usage_and_nested_reasoning_without_inventing_price(policy):
    stdout = "\n".join(json.dumps(event) for event in CODEX)
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"returncode": 0, "stdout": stdout}))
    assert result["model_verified"] is True and result["final_effective_model"] == "gpt-6-luna"
    assert result["attempts"][0]["usage"] == {
        "input_tokens": 120, "output_tokens": 30, "cache_read_tokens": 60,
        "reasoning_tokens": 10, "cost_usd": None, "duration_ms": None,
    }
    assert result["total_cost_usd"] is None and result["total_duration_ms"] is None


def test_codex_multiple_turns_sum_usage_and_do_not_double_count_other_events(policy):
    events = CODEX + [{"type": "turn.completed", "usage": {"input_tokens": 20, "output_tokens": 5}}]
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(events)}))
    assert result["attempts"][0]["usage"]["input_tokens"] == 140
    assert result["attempts"][0]["usage"]["output_tokens"] == 35


@pytest.mark.parametrize("stdout", ["", "not JSON", "[]", "null", "42", "{}", "{bad}\n{}"])
def test_unobservable_model_and_usage_are_unknown_even_when_rc_zero(policy, stdout):
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": stdout}))
    assert result["status"] == "COMPLETED" and result["model_verified"] is False
    assert result["final_effective_model"] is None and result["total_cost_usd"] is None
    assert all(value is None for value in result["attempts"][0]["usage"].values())


def test_conflicting_or_multiple_models_are_not_verified(policy):
    payload = {**CLAUDE, "modelUsage": {"claude-haiku-4-5": {}, "claude-sonnet-5": {}}}
    result = dispatch.dispatch_task("summary", platform="claude", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(payload)}))
    assert result["model_verified"] is False and result["final_effective_model"] is None


@pytest.mark.parametrize("events,normalized", [
    ([{"effective_model": "gpt-6-luna", "model": "gpt-6.1-sol"}], {}),
    ([{"effective_model": "gpt-6.1-sol", "model": "gpt-6-luna"}], {}),
    ([{"model": "gpt-6-luna"}, {"effective_model": "gpt-6.1-sol"}], {}),
    ([{"effective_model": "gpt-6-luna", "modelUsage": {"gpt-6.1-sol": {}}}], {}),
    ([{"model": "gpt-6.1-sol"}], {"effective_model": "gpt-6-luna"}),
    ([{"effective_model": "gpt-6-luna"}], {"model": "gpt-6.1-sol"}),
])
@pytest.mark.parametrize("jsonl", [False, True])
def test_all_conflicting_model_observations_fail_verification(policy, events, normalized, jsonl):
    stdout = "\n".join(json.dumps(event) for event in events) if jsonl else json.dumps(events)
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": stdout, **normalized}))
    assert result["final_effective_model"] is None and result["model_verified"] is False
    assert result["attempts"][0]["effective_model"] is None
    assert result["attempts"][0]["model_verified"] is False


def test_repeated_matching_model_observations_remain_verified(policy):
    events = [{"effective_model": "gpt-6-luna", "model": "gpt-6-luna"},
              {"modelUsage": {"gpt-6-luna": {}}}]
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(events),
                                                       "effective_model": "gpt-6-luna"}))
    assert result["final_effective_model"] == "gpt-6-luna" and result["model_verified"] is True


@pytest.mark.parametrize("field", [
    "input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens", "cost_usd", "duration_ms",
])
@pytest.mark.parametrize("unknown", [None, "invalid", "missing"])
@pytest.mark.parametrize("unknown_first", [False, True])
def test_unknown_turn_measurement_propagates_without_losing_other_totals(policy, field, unknown, unknown_first):
    known = {"type": "turn.completed", "usage": observation()["usage"]}
    incomplete = copy.deepcopy(known)
    if unknown == "missing":
        del incomplete["usage"][field]
    else:
        incomplete["usage"][field] = unknown
    turns = [incomplete, known] if unknown_first else [known, incomplete]
    events = [{"type": "thread.started", "model": "gpt-6-luna"}, *turns]
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": "\n".join(json.dumps(e) for e in events)}))
    expected = {"input_tokens": 24, "output_tokens": 6, "cache_read_tokens": 8,
                "reasoning_tokens": 4, "cost_usd": 0.5, "duration_ms": 20}
    expected[field] = None
    assert result["attempts"][0]["usage"] == expected
    assert result["total_cost_usd"] == expected["cost_usd"]
    assert result["total_duration_ms"] == expected["duration_ms"]
    assert result["model_verified"] is True


@pytest.mark.parametrize("incomplete", [
    {"type": "turn.completed"}, {"type": "turn.completed", "usage": None},
    {"type": "turn.completed", "usage": {}}, {"type": "turn.completed", "usage": "invalid"},
])
def test_turn_without_usage_cannot_disappear_from_attempt_or_dispatch_totals(policy, incomplete):
    events = [{"type": "turn.completed", "usage": observation()["usage"]}, incomplete]
    executor = scripted({"rc": 1, "stdout": json.dumps(events)}, observation("gpt-6.1-sol"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=executor)
    assert result["status"] == "COMPLETED" and len(result["attempts"]) == 2
    assert all(value is None for value in result["attempts"][0]["usage"].values())
    assert result["total_cost_usd"] is None and result["total_duration_ms"] is None


@pytest.mark.parametrize("field", [
    "input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens", "cost_usd",
])
def test_normalized_usage_cannot_mask_unknown_turn_cost_or_tokens(policy, field):
    incomplete = observation()["usage"]
    del incomplete[field]
    events = [{"type": "turn.completed", "usage": observation()["usage"]},
              {"type": "turn.completed", "usage": incomplete}]
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(events),
                                                       "usage": observation()["usage"]}))
    assert result["attempts"][0]["usage"][field] is None
    assert result["total_cost_usd"] == (None if field == "cost_usd" else 0.25)


def test_measured_zero_turn_usage_remains_known_and_metadata_does_not_poison_totals(policy):
    events = [{"type": "thread.started", "model": "gpt-6-luna"},
              {"type": "turn.completed", "usage": {key: 0 for key in observation()["usage"]}},
              {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
              {"type": "turn.completed", "usage": observation()["usage"]}]
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(events)}))
    assert result["attempts"][0]["usage"] == observation()["usage"]
    assert result["total_cost_usd"] == 0.25 and result["total_duration_ms"] == 10


@pytest.mark.parametrize("bad", [-1, True, "12", float("nan"), float("inf"), {}, []])
def test_invalid_usage_values_cannot_become_json_numbers_or_cost_evidence(policy, bad):
    value = observation()
    value["usage"] = {key: bad for key in value["usage"]}
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=scripted(value))
    assert all(value is None for value in result["attempts"][0]["usage"].values())
    assert result["total_cost_usd"] is None
    json.dumps(result, allow_nan=False)


def test_usage_overflow_cannot_break_json_audit(policy):
    events = [{"usage": {"cost_usd": 1e308}}, {"usage": {"cost_usd": 1e308}}]
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted({"rc": 0, "stdout": json.dumps(events)}))
    assert result["total_cost_usd"] is None and result["attempts"][0]["usage"]["cost_usd"] is None
    json.dumps(result, allow_nan=False)


def test_unknown_cost_of_any_attempt_does_not_disappear_from_total(policy):
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted(observation(rc=1, cost=None), observation("gpt-6.1-sol", cost=0.4)))
    assert result["status"] == "COMPLETED" and result["total_cost_usd"] is None
    assert result["attempts"][1]["usage"]["cost_usd"] == 0.4


def test_repeated_injected_observations_produce_identical_audits(policy):
    first = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=scripted(observation()))
    second = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=scripted(observation()))
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


@pytest.mark.parametrize("platform,kind,command,fixture", [
    ("claude", "summary", ["claude.cmd", "-p", "--model", "haiku", "--output-format", "json"], CLAUDE),
    ("codex", "summary", ["codex.cmd", "exec", "-m", "gpt-6-luna", "-C", str(ROOT), "-s", "read-only", "--json", "-"], CODEX),
])
def test_live_model_executor_uses_selected_profile_safe_argv_and_stdin(policy, tmp_path, platform, kind, command, fixture):
    stdout = json.dumps(fixture) if platform == "claude" else "\n".join(json.dumps(e) for e in fixture)
    sessions = tmp_path / "sessions"
    if platform == "codex":
        write_jsonl(sessions / "2026/12/02/rollout-fixed-fixed.jsonl",
                    [{"type": "turn_context", "payload": {"model": "gpt-6-luna"}}])
    with patch.object(dispatch.subprocess, "run", return_value=subprocess.CompletedProcess(command, 0, stdout, "")) as run:
        with patch.object(dispatch.time, "perf_counter", side_effect=[10, 10.125]):
            result = dispatch.dispatch_task("summary; $(not shell text)", platform=platform, cwd=ROOT,
                                            task_kind=kind, policy_path=policy, codex_sessions_root=sessions)
    run.assert_called_once_with(command, input="summary; $(not shell text)", cwd=str(ROOT), text=True,
                                encoding="utf-8", errors="replace", capture_output=True, shell=False,
                                timeout=dispatch.DEFAULT_TIMEOUT_SECONDS)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["total_duration_ms"] == (1234 if platform == "claude" else 125)


def test_t0_builtin_runs_only_exact_deterministic_command_and_treats_output_as_data(policy):
    command = ["git", "rev-parse", "HEAD"]
    stdout = '{"model":"untrusted-output","usage":{"cost_usd":999}}'
    with patch.object(dispatch.subprocess, "run", return_value=subprocess.CompletedProcess(command, 0, stdout, "")) as run:
        with patch.object(dispatch.time, "perf_counter", side_effect=[1, 1.025]):
            result = dispatch.dispatch_task("git SHA", platform="claude", risk_level="L2", policy_path=policy,
                                            deterministic_cmd=command)
    assert run.call_args.args[0] == command and run.call_args.kwargs["input"] is None
    assert result["status"] == "COMPLETED" and result["initial_tier"] == "T0"
    assert result["final_profile"] == result["final_effective_model"] == "deterministic"
    assert result["model_verified"] is True and result["total_cost_usd"] == 0
    assert result["attempts"][0]["usage"] == {
        "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "reasoning_tokens": 0,
        "cost_usd": 0, "duration_ms": 25,
    }


def test_t0_real_subprocess_integration_uses_cwd_without_any_model(policy, tmp_path):
    result = dispatch.dispatch_task("status", platform="codex", policy_path=policy, cwd=tmp_path,
                                    deterministic_cmd=[sys.executable, "-B", "-c", "import os; print(os.getcwd())"])
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert Path(result["attempts"][0]["stdout"].strip()) == tmp_path
    assert result["total_cost_usd"] == 0 and result["total_duration_ms"] >= 0


@pytest.mark.parametrize("platform,kind", [("codex", "git_sha"), ("antigravity", "summary")])
def test_missing_deterministic_command_or_unsupported_executor_fails_without_process(policy, platform, kind):
    with patch.object(dispatch.subprocess, "run") as run:
        result = dispatch.dispatch_task("operation", task_kind=kind, platform=platform, policy_path=policy, max_escalations=0)
    assert result["status"] == "FAILED" and result["attempts"][0]["rc"] == 1
    run.assert_not_called()


def test_native_spawn_failure_is_audited_and_capped(policy):
    with patch.object(dispatch.subprocess, "run", side_effect=FileNotFoundError("missing CLI")) as run:
        result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, max_escalations=0)
    assert result["status"] == "FAILED" and run.call_count == 1
    assert "FileNotFoundError: missing CLI" in result["attempts"][0]["stderr"]


def test_injected_completed_process_is_supported(policy):
    result = dispatch.dispatch_task("summary", platform="claude", policy_path=policy,
                                    executor=scripted(subprocess.CompletedProcess([], 0, json.dumps(CLAUDE), "")))
    assert result["status"] == "COMPLETED" and result["model_verified"] is True


def run_cli(*args, cwd=ROOT):
    return subprocess.run([sys.executable, "-B", "-m", "governance_tools.model_select_dispatch", *args],
                          cwd=cwd, env=dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1"),
                          text=True, capture_output=True, timeout=20)


@pytest.mark.parametrize("extra,status,exit_code", [
    ([], "DRY_RUN", 0), (["--available-profiles"], "HOLD", 2),
    (["--requested-profile", "sonnet", "--strict-profile"], "HOLD", 2),
    (["--available-profiles", "gpt-6.1-sol"], "DRY_RUN", 0),
])
def test_cli_dry_run_routes_without_execution_from_another_cwd(tmp_path, extra, status, exit_code):
    result = run_cli("--task", "summary", "--platform", "codex", "--dry-run", *extra, cwd=tmp_path)
    assert result.returncode == exit_code and result.stderr == ""
    audit = json.loads(result.stdout)
    assert audit["status"] == status and audit["executed"] is False and audit["attempts"] == []
    assert audit["model_verified"] is False and audit["total_cost_usd"] == 0


def test_cli_dry_run_never_calls_any_executor_and_honors_options(policy, tmp_path, capsys):
    out = tmp_path / "audit.json"
    with patch.object(dispatch, "_live_executor") as execute, patch.object(dispatch, "_attempt") as attempt:
        rc = dispatch.main(["--task", "opaque", "--platform", "claude", "--task-kind", "summary", "--risk-level", "L2",
                            "--policy-path", str(policy), "--cwd", str(tmp_path), "--dry-run", "--out", str(out),
                            "--available-profiles", "sonnet", "--requested-profile", "sonnet", "--strict-profile"])
    assert rc == 0
    execute.assert_not_called()
    attempt.assert_not_called()
    audit = json.loads(capsys.readouterr().out)
    assert audit["status"] == "DRY_RUN" and audit["initial_tier"] == "T3" and audit["final_profile"] == "sonnet"
    assert json.loads(out.read_text(encoding="utf-8")) == audit


def test_cli_dry_run_t0_model_fallback_holds_without_executor(policy, capsys):
    with patch.object(dispatch, "_live_executor") as execute:
        rc = dispatch.main(["--task", "git sha", "--platform", "claude", "--dry-run", "--risk-level", "L2",
                            "--policy-path", str(policy), "--available-profiles", "haiku"])
    audit = json.loads(capsys.readouterr().out)
    assert rc == 2 and audit["status"] == "HOLD" and audit["hold_reason"] == "t0_requires_deterministic"
    assert audit["executed"] is False and audit["attempts"] == []
    execute.assert_not_called()


def test_cli_real_t0_command_completed_and_output_file_matches(policy, tmp_path):
    out = tmp_path / "audit.json"
    result = run_cli("--task", "git sha", "--platform", "codex", "--risk-level", "L2", "--cwd", str(tmp_path),
                     "--policy-path", str(policy), "--out", str(out),
                     "--deterministic-cmd", sys.executable, "-B", "-c", "print('fixed-sha')")
    assert result.returncode == 0 and result.stderr == ""
    audit = json.loads(result.stdout)
    assert audit["status"] == "COMPLETED" and audit["final_effective_model"] == "deterministic"
    assert audit["attempts"][0]["stdout"].strip() == "fixed-sha"
    assert out.read_text(encoding="utf-8") == result.stdout


def test_cli_failed_execution_exits_one(policy):
    result = run_cli("--task", "arithmetic", "--platform", "codex", "--policy-path", str(policy),
                     "--max-escalations", "0", "--deterministic-cmd", sys.executable, "-B", "-c", "raise SystemExit(7)")
    assert result.returncode == 1 and json.loads(result.stdout)["status"] == "FAILED"
    assert json.loads(result.stdout)["attempts"][0]["rc"] == 7


def test_cli_missing_policy_exits_two_without_spawn(tmp_path, capsys):
    with patch.object(dispatch.subprocess, "run") as run:
        rc = dispatch.main(["--task", "summary", "--platform", "codex", "--policy-path", str(tmp_path / "absent")])
    assert rc == 2 and json.loads(capsys.readouterr().out)["hold_reason"] == "policy_unreadable"
    run.assert_not_called()


def codex_stdout(sid="thread-1", model=None):
    events = [{"type": "thread.started", "thread_id": sid}, CODEX[-1]]
    if model is not None:
        events[0]["model"] = model
    return "\n".join(json.dumps(event) for event in events)


def live_codex(policy, sessions, stdout=None, **kwargs):
    stdout = codex_stdout() if stdout is None else stdout
    with patch.object(dispatch.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout, "")) as run:
        result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                        codex_sessions_root=sessions, max_escalations=0, **kwargs)
    assert run.call_count == 1
    return result


@pytest.mark.parametrize("field", ["payload", "top", "both"])
def test_codex_binds_thread_to_all_matching_rollouts_and_ignores_other_threads(policy, tmp_path, field):
    sessions = tmp_path / "sessions"
    event = {"type": "turn_context"}
    if field in ("payload", "both"):
        event["payload"] = {"model": "gpt-6-luna"}
    if field in ("top", "both"):
        event["model"] = "gpt-6-luna"
    paths = [write_jsonl(sessions / f"{day}/rollout-2026-thread-1.jsonl", [event]) for day in ("01", "02")]
    write_jsonl(sessions / "02/rollout-2026-thread-2.jsonl", [{"model": "unrelated"}])
    result = live_codex(policy, sessions)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["final_effective_model"] == "gpt-6-luna"
    attempt = result["attempts"][0]
    assert attempt["model_evidence"]["session_id"] == "thread-1"
    assert attempt["model_evidence"]["paths"] == [str(path) for path in paths]
    assert attempt["model_evidence"]["observed_models"] == ["gpt-6-luna"]
    assert attempt["usage"]["input_tokens"] == 120 and attempt["usage"]["reasoning_tokens"] == 10
    assert result["total_cost_usd"] is None


def test_codex_sessions_root_defaults_to_native_home(policy, tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch.Path, "home", lambda: tmp_path)
    write_jsonl(tmp_path / ".codex/sessions/2026/rollout-fixed-thread-1.jsonl",
                [{"payload": {"model": "gpt-6-luna"}}])
    assert live_codex(policy, None)["model_verified"] is True


def test_codex_directory_link_is_pruned_before_descent(policy, tmp_path):
    sessions, outside = tmp_path / "sessions", tmp_path / "outside"
    trusted = write_jsonl(sessions / "2026/rollout-good-thread-1.jsonl", [{"model": "gpt-6-luna"}])
    write_jsonl(outside / "nested/rollout-bad-thread-1.jsonl", [{"model": "gpt-6.1-sol"}])
    redirect = sessions / "redirect"
    if os.name == "nt":
        # Junction creation does not require the symlink privilege on Windows.
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(redirect), str(outside)],
                       check=True, capture_output=True, shell=False)
    else:
        redirect.symlink_to(outside, target_is_directory=True)
    scandir, scanned = os.scandir, []
    def scan(path):
        directory = Path(path)
        assert not directory.is_relative_to(redirect), "redirected directory was entered"
        scanned.append(directory)
        return scandir(path)
    with patch.object(dispatch.os, "scandir", side_effect=scan):
        result = live_codex(policy, sessions)
    assert sessions in scanned and trusted.parent in scanned
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["attempts"][0]["model_evidence"]["paths"] == [str(trusted)]


@pytest.mark.parametrize("redirect_kind", ["symlink", "reparse", "escape", "root_alias"])
def test_codex_validates_each_directory_before_scandir(policy, tmp_path, monkeypatch, redirect_kind):
    sessions = tmp_path / "sessions"
    trusted = write_jsonl(sessions / "2026/rollout-good-thread-1.jsonl", [{"model": "gpt-6-luna"}])
    redirect = sessions / "redirect"
    write_jsonl(redirect / "nested/rollout-bad-thread-1.jsonl", [{"model": "gpt-6.1-sol"}])
    lstat, resolve, scandir = os.lstat, Path.resolve, os.scandir
    monkeypatch.setattr(dispatch.stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400, raising=False)
    def metadata(path, *args, **kwargs):
        observed = lstat(path, *args, **kwargs)
        if Path(path) == redirect and redirect_kind in {"symlink", "reparse"}:
            return SimpleNamespace(st_mode=stat.S_IFLNK if redirect_kind == "symlink" else observed.st_mode,
                                   st_file_attributes=0x400 if redirect_kind == "reparse" else 0)
        return observed
    def resolved(path, *args, **kwargs):
        if path == redirect and redirect_kind in {"escape", "root_alias"}:
            return tmp_path / "outside" if redirect_kind == "escape" else sessions
        return resolve(path, *args, **kwargs)
    def scan(path):
        assert not Path(path).is_relative_to(redirect), "unchecked directory was entered"
        return scandir(path)
    with patch.object(dispatch.os, "lstat", side_effect=metadata), patch.object(Path, "resolve", resolved), \
            patch.object(dispatch.os, "scandir", side_effect=scan):
        result = live_codex(policy, sessions)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["attempts"][0]["model_evidence"]["paths"] == [str(trusted)]


@pytest.mark.parametrize("events,stdout_model", [
    ([{"payload": {"model": "gpt-6-luna"}, "model": "gpt-6.1-sol"}], None),
    ([{"payload": {"model": "gpt-6-luna"}}, {"payload": {"model": "gpt-6.1-sol"}}], None),
    ([{"model": "gpt-6-luna"}], "gpt-6.1-sol"),
    ([{"payload": {"model": "gpt-6.1-sol"}}], None),
    ([{"type": "session_meta", "payload": {"id": "other", "model": "gpt-6-luna"}}], None),
    ([{"type": "turn_context", "payload": {}}], "gpt-6-luna"),
])
def test_codex_missing_conflicting_or_wrong_profile_native_evidence_rejects_success(policy, tmp_path, events, stdout_model):
    write_jsonl(tmp_path / "rollout-fixed-thread-1.jsonl", events)
    acceptance = Mock(return_value=(True, "cannot override identity failure"))
    result = live_codex(policy, tmp_path, codex_stdout(model=stdout_model), acceptance_check=acceptance)
    assert result["status"] == "FAILED" and result["model_verified"] is False
    assert result["attempts"][0]["accepted"] is False
    assert result["attempts"][0]["acceptance_reason"].startswith("telemetry_verification_failed:")
    assert result["attempts"][0]["usage"]["input_tokens"] == 120
    acceptance.assert_not_called()


def test_codex_conflict_across_matching_files_cannot_be_hidden_by_stdout(policy, tmp_path):
    write_jsonl(tmp_path / "a/rollout-a-thread-1.jsonl", [{"model": "gpt-6-luna"}])
    write_jsonl(tmp_path / "b/rollout-b-thread-1.jsonl", [{"model": "gpt-6.1-sol"}])
    result = live_codex(policy, tmp_path, codex_stdout(model="gpt-6-luna"))
    assert result["status"] == "FAILED" and result["final_effective_model"] is None
    assert result["attempts"][0]["model_evidence"]["observed_models"] == ["gpt-6-luna", "gpt-6.1-sol"]


@pytest.mark.parametrize("content", [None, "", "{bad json}\n", '{"model":"gpt-6-luna"}\n{truncated',
    '{"model":"gpt-6.1-sol","model":"gpt-6-luna"}\n',
    '{"model":"gpt-6-luna","payload":{"model":null}}\n', "[]\n", "null\n", "42\n"])
def test_codex_missing_empty_or_malformed_rollout_fails_closed(policy, tmp_path, content):
    if content is not None:
        (tmp_path / "rollout-fixed-thread-1.jsonl").write_text(content, encoding="utf-8")
    result = live_codex(policy, tmp_path, codex_stdout(model="gpt-6-luna"))
    assert result["status"] == "FAILED" and not result["model_verified"]
    assert result["attempts"][0]["rc"] == 0


@pytest.mark.parametrize("sid", [None, "", "../outside", "a/b", "a\\b", "*", "?", "a" * 129, 7])
def test_codex_invalid_thread_id_never_selects_rollout(policy, tmp_path, sid):
    with patch.object(dispatch.os, "scandir") as lookup:
        result = live_codex(policy, tmp_path, codex_stdout(sid))
    assert result["status"] == "FAILED" and not result["model_verified"]
    lookup.assert_not_called()


@pytest.mark.parametrize("started", [[], [{"type": "thread.started"}],
    [{"type": "thread.started", "thread_id": "a"}, {"type": "thread.started", "thread_id": "b"}],
    [{"type": "thread.started", "thread_id": "a"}, {"type": "thread.started", "thread_id": "a"}],
])
def test_codex_missing_or_ambiguous_thread_binding_is_not_replaced_by_latest_rollout(policy, tmp_path, started):
    write_jsonl(tmp_path / "rollout-fixed-a.jsonl", [{"model": "gpt-6-luna"}])
    result = live_codex(policy, tmp_path, "\n".join(json.dumps(event) for event in started))
    assert result["status"] == "FAILED" and not result["model_verified"]


COPILOT_SID = "12345678-1234-1234-1234-123456789abc"
COPILOT_MODEL = "mai-code-2-flash"
COPILOT_USAGE = {"inputTokens": 12, "outputTokens": 3, "cacheReadTokens": 4, "reasoningTokens": 2}


def copilot_events(repo, sid=COPILOT_SID, *, selected="auto", response=COPILOT_MODEL, tier="balance"):
    start = {"sessionId": sid, "context": {"cwd": str(repo), "gitRoot": str(repo)}, "selectedModel": selected}
    if tier is not None:
        start["autoTier"] = tier
    return [
        {"id": "start", "type": "session.start", "data": start},
        {"id": "message", "type": "assistant.message", "data": {"responseModel": response}},
        {"id": "usage", "type": "assistant.usage", "data": {"model": response, **COPILOT_USAGE}},
        {"id": "shutdown", "type": "session.shutdown",
         "data": {"modelMetrics": {response: {"usage": COPILOT_USAGE}}}},
    ]


def copilot_state(state_root, repo, *, sid=COPILOT_SID, client="github/cli", events=None):
    events = copilot_events(repo, sid) if events is None else events
    path = write_jsonl(state_root / sid / "events.jsonl", events)
    (path.parent / "workspace.yaml").write_text(f'id: {sid}\nclient_name: "{client}"\n', encoding="utf-8")
    return path


def vscode_fixture(tmp_path):
    repo, state = tmp_path / "repo", tmp_path / "state"
    envelope = repo / f"artifacts/runtime/sessions/{COPILOT_SID}/session-envelope.json"
    envelope.parent.mkdir(parents=True)
    envelope.write_text(json.dumps({"schema_version": "1.1", "session_id": COPILOT_SID,
        "provider": "github-copilot-vscode", "repo_binding": {
            "consumer_root": str(repo), "source": "vscode_session_start"}}), encoding="utf-8")
    path = copilot_state(state, repo, client="vscode-agent-host")
    return repo, state, envelope, path


@pytest.mark.parametrize("host", ["nt", "posix"])
@pytest.mark.parametrize("profile,model,tier", [
    ("auto:balance", COPILOT_MODEL, "balance"),
    ("auto:intelligence", "gpt-6-luna", "intelligence"),
    ("gpt-6-luna", "gpt-6-luna", None),
])
def test_builtin_copilot_routes_argv_and_binds_exact_native_cli_usage(
        policy, tmp_path, native_copilot, host, profile, model, tier):
    state = tmp_path / "state"
    task = "summary&ver|echo pwned %PATH%"
    def run(command, **kwargs):
        assert command[:5] == [str(native_copilot), "--session-id", COPILOT_SID, "--output-format", "json"]
        assert command[5:7] == ["-p", task] and kwargs["input"] is None and kwargs["shell"] is False
        assert kwargs["cwd"] == str(tmp_path)
        assert command[7:] == (["--model", "auto", "--auto-tier", tier] if tier else ["--model", model])
        copilot_state(state, tmp_path, events=copilot_events(tmp_path, selected="auto" if tier else model,
                                                          response=model, tier=tier))
        # Incidental stdout cannot supply a model or tokens for native Copilot.
        return subprocess.CompletedProcess(command, 0, json.dumps({"model": "untrusted", "usage": {"cost_usd": 99}}), "")
    with patch.object(dispatch, "os", SimpleNamespace(name=host)), \
            patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), \
            patch.object(dispatch.subprocess, "run", side_effect=run):
        result = dispatch.dispatch_task(task, platform="copilot", cwd=tmp_path, task_kind="summary", policy_path=policy,
                                        requested_profile=profile, available_profiles=[profile], strict_profile=True,
                                        copilot_state_root=state)
    dispatch.shutil.which.assert_called_once_with("copilot.exe" if host == "nt" else "copilot")
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["final_profile"] == profile and result["final_effective_model"] == model
    attempt = result["attempts"][0]
    assert {key: attempt["usage"][key] for key in dispatch._COPILOT_TOKENS} == {
        "input_tokens": 12, "output_tokens": 3, "cache_read_tokens": 4, "reasoning_tokens": 2}
    assert attempt["model_evidence"]["provider"] == "github-copilot"
    assert attempt["model_evidence"]["session_id"] == COPILOT_SID
    assert result["total_cost_usd"] is None and result["total_duration_ms"] >= 0


@pytest.mark.parametrize("suffix", [".cmd", ".bat", ".CMD", ".BAT"])
@pytest.mark.parametrize("lookup_returns_wrapper", [False, True])
def test_copilot_cmd_metacharacters_never_reach_batch_wrapper_argv(
        policy, tmp_path, suffix, lookup_returns_wrapper):
    wrapper = tmp_path / ("copilot" + suffix)
    wrapper.write_text("@echo off\n", encoding="utf-8")
    def which(name):
        return str(wrapper) if name == "copilot" or lookup_returns_wrapper else None
    with patch.object(dispatch, "os", SimpleNamespace(name="nt")), \
            patch.object(dispatch.shutil, "which", side_effect=which) as lookup, \
            patch.object(dispatch.subprocess, "run") as run:
        result = dispatch.dispatch_task("summary&ver|echo pwned %PATH%", platform="copilot",
                                        task_kind="summary", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=tmp_path / "state", max_escalations=0)
    run.assert_not_called()
    # The native name is looked up first; the shim lookup may follow, but a
    # wrapper without the npm native package is never executed.
    assert lookup.call_args_list[0].args == ("copilot.exe",)
    assert all(call.args[0] in ("copilot.exe", "copilot.cmd") for call in lookup.call_args_list)
    assert result["status"] == "FAILED" and not result["model_verified"]
    assert "copilot_native_executable_required" in result["attempts"][0]["stderr"]


def _npm_install(root, *, hoisted=False, arch="x64"):
    root.mkdir(parents=True, exist_ok=True)
    shim = root / "copilot.cmd"
    shim.write_text("@echo off\nnode npm-loader.js %*\n", encoding="utf-8")
    package = root / "node_modules" / "@github"
    package = package if hoisted else package / "copilot" / "node_modules" / "@github"
    native = package / f"copilot-win32-{arch}" / "copilot.exe"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"native executable fixture")
    return shim, native


def _run_npm_copilot(policy, tmp_path, shim, machine):
    def which(name):
        return str(shim) if name == "copilot.cmd" else None
    failed = subprocess.CompletedProcess([], 1, "", "provider failed")
    with patch.object(dispatch, "os", SimpleNamespace(name="nt")), \
            patch.object(dispatch.platform, "machine", return_value=machine), \
            patch.object(dispatch.shutil, "which", side_effect=which), \
            patch.object(dispatch.subprocess, "run", return_value=failed) as run:
        result = dispatch.dispatch_task("summary&ver|echo pwned %PATH%", platform="copilot",
                                        task_kind="summary", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=tmp_path / "state", max_escalations=0)
    return result, run


@pytest.mark.parametrize("hoisted", [False, True])
@pytest.mark.parametrize("machine, arch", [("AMD64", "x64"), ("ARM64", "arm64")])
def test_npm_shim_runs_the_packaged_native_binary_never_the_shim(policy, tmp_path, hoisted, machine, arch):
    shim, native = _npm_install(tmp_path / "npm", hoisted=hoisted, arch=arch)
    result, run = _run_npm_copilot(policy, tmp_path, shim, machine)
    run.assert_called_once()
    command = run.call_args.args[0]
    assert command[0] == str(native) and command[0].endswith("copilot.exe")
    assert str(shim) not in command and run.call_args.kwargs["shell"] is False
    assert command[5:7] == ["-p", "summary&ver|echo pwned %PATH%"]
    assert result["status"] == "FAILED" and result["attempts"][0]["rc"] == 1


def test_npm_shim_without_native_package_is_refused(policy, tmp_path):
    shim, native = _npm_install(tmp_path / "npm")
    native.unlink()
    result, run = _run_npm_copilot(policy, tmp_path, shim, "AMD64")
    run.assert_not_called()
    assert "copilot_native_executable_required" in result["attempts"][0]["stderr"]


def test_npm_shim_on_unknown_architecture_is_refused(policy, tmp_path):
    shim, _native = _npm_install(tmp_path / "npm")
    result, run = _run_npm_copilot(policy, tmp_path, shim, "riscv64")
    run.assert_not_called()
    assert "copilot_native_executable_required" in result["attempts"][0]["stderr"]


def test_npm_shim_lookup_is_windows_only(policy, tmp_path):
    shim, _native = _npm_install(tmp_path / "npm")
    lookups = []
    def which(name):
        lookups.append(name)
        return str(shim) if name == "copilot.cmd" else None
    with patch.object(dispatch, "os", SimpleNamespace(name="posix")), \
            patch.object(dispatch.shutil, "which", side_effect=which), \
            patch.object(dispatch.subprocess, "run") as run:
        result = dispatch.dispatch_task("summary", platform="copilot", task_kind="summary", cwd=tmp_path,
                                        policy_path=policy, copilot_state_root=tmp_path / "state",
                                        max_escalations=0)
    run.assert_not_called()
    assert lookups == ["copilot"]
    assert "copilot_native_executable_required" in result["attempts"][0]["stderr"]


def test_builtin_copilot_never_resumes_an_existing_generated_id(policy, tmp_path):
    copilot_state(tmp_path, tmp_path)
    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), patch.object(dispatch.subprocess, "run") as run:
        result = dispatch.dispatch_task("summary", platform="copilot", policy_path=policy,
                                        copilot_state_root=tmp_path, max_escalations=0)
    assert result["status"] == "FAILED" and "already_exists" in result["attempts"][0]["stderr"]
    run.assert_not_called()


@pytest.mark.parametrize("client,create", [("vscode-agent-host", True), ("unknown", True), ("github/cli", False)])
def test_builtin_copilot_rejects_wrong_surface_or_missing_native_session(policy, tmp_path, native_copilot, client, create):
    def run(command, **kwargs):
        if create:
            copilot_state(tmp_path / "state", tmp_path, client=client)
        return subprocess.CompletedProcess(command, 0, "answer", "")
    acceptance = Mock(return_value=(True, "cannot override binding"))
    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), patch.object(dispatch.subprocess, "run", side_effect=run):
        result = dispatch.dispatch_task("summary", platform="copilot", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=tmp_path / "state", max_escalations=0, acceptance_check=acceptance)
    assert result["status"] == "FAILED" and not result["model_verified"]
    assert result["attempts"][0]["rc"] == 0 and not result["attempts"][0]["accepted"]
    acceptance.assert_not_called()


@pytest.mark.parametrize("expected_profile", [None, "auto:balance", COPILOT_MODEL])
def test_vscode_telemetry_verifies_exact_envelope_native_surface_and_usage_readonly(tmp_path, expected_profile):
    repo, state, envelope, events = vscode_fixture(tmp_path)
    if expected_profile == COPILOT_MODEL:
        write_jsonl(events, copilot_events(repo, selected=COPILOT_MODEL, tier=None))
    before = {path: path.read_bytes() for path in (envelope, events)}
    with patch.object(dispatch.subprocess, "run") as run:
        result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, expected_profile=expected_profile,
                                                         copilot_state_root=state)
    assert result["verified"] is True and result["model_verified"] is True and result["reason"] is None
    assert result["effective_model"] == COPILOT_MODEL
    assert result["usage"] == {"input_tokens": 12, "output_tokens": 3, "cache_read_tokens": 4,
                               "reasoning_tokens": 2, "cost_usd": None, "duration_ms": None}
    assert result["model_evidence"]["envelope_path"] == str(envelope)
    assert result["model_evidence"]["provider"] == "github-copilot-vscode"
    assert before == {path: path.read_bytes() for path in before}
    run.assert_not_called()


@pytest.mark.parametrize("case", [
    "cli_envelope", "foreign_envelope", "wrong_envelope_id", "wrong_envelope_root", "wrong_envelope_source",
    "missing_envelope", "malformed_envelope", "invalid_binding", "cli_workspace", "unknown_workspace",
    "wrong_workspace_id", "duplicate_workspace_id", "missing_workspace", "missing_events", "empty_events",
    "malformed_events", "nonobject_event", "malformed_data", "wrong_start_id", "wrong_later_id",
    "missing_start", "duplicate_start", "start_not_first", "wrong_cwd", "wrong_git_root", "missing_context",
    "wrong_later_cwd", "wrong_input_id", "duplicate_event_id", "conflicting_model", "multiple_models",
    "missing_response_model", "auto_response", "bad_model_metadata", "duplicate_shutdown", "conflicting_auto_tier",
])
def test_vscode_binding_and_native_telemetry_negative_cases(tmp_path, case):
    repo, state, envelope_path, events_path = vscode_fixture(tmp_path)
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    events = copilot_events(repo)
    workspace = events_path.parent / "workspace.yaml"
    if case == "cli_envelope": envelope["provider"] = "github-copilot"
    if case == "foreign_envelope": envelope["provider"] = "codex"
    if case == "wrong_envelope_id": envelope["session_id"] = "other"
    if case == "wrong_envelope_root": envelope["repo_binding"]["consumer_root"] = str(tmp_path / "other")
    if case == "wrong_envelope_source": envelope["repo_binding"]["source"] = "copilot_cli_session_start"
    if case == "invalid_binding": envelope["repo_binding"] = None
    if case == "cli_workspace": workspace.write_text(f"id: {COPILOT_SID}\nclient_name: github/cli\n", encoding="utf-8")
    if case == "unknown_workspace": workspace.write_text(f"id: {COPILOT_SID}\nclient_name: unknown\n", encoding="utf-8")
    if case == "wrong_workspace_id": workspace.write_text("id: other\nclient_name: vscode-agent-host\n", encoding="utf-8")
    if case == "duplicate_workspace_id": workspace.write_text(workspace.read_text() + f"id: {COPILOT_SID}\n", encoding="utf-8")
    if case == "missing_workspace": workspace.unlink()
    if case == "wrong_start_id": events[0]["data"]["sessionId"] = "other"
    if case == "wrong_later_id": events[1]["data"]["sessionId"] = "other"
    if case == "missing_start": events.pop(0)
    if case == "duplicate_start": events.insert(1, copy.deepcopy(events[0]))
    if case == "start_not_first": events[0], events[1] = events[1], events[0]
    if case == "wrong_cwd": events[0]["data"]["context"]["cwd"] = str(tmp_path / "other")
    if case == "wrong_git_root": events[0]["data"]["context"]["gitRoot"] = str(tmp_path / "other")
    if case == "missing_context": del events[0]["data"]["context"]
    if case == "wrong_later_cwd": events[1]["data"]["input"] = {"cwd": str(tmp_path / "other")}
    if case == "wrong_input_id": events[1]["data"]["input"] = {"sessionId": "other"}
    if case == "duplicate_event_id": events[1]["id"] = events[0]["id"]
    if case == "conflicting_model": events[1]["data"]["responseModel"] = "gpt-6-luna"
    if case == "multiple_models": events[-1]["data"]["modelMetrics"]["gpt-6-luna"] = {"usage": COPILOT_USAGE}
    if case == "missing_response_model": events = events[:1]
    if case == "auto_response": events = copilot_events(repo, response="auto")
    if case == "bad_model_metadata": events[1]["data"]["responseModel"] = None
    if case == "duplicate_shutdown": events.append({**events[-1], "id": "other-shutdown"})
    if case == "conflicting_auto_tier": events[0]["data"].update(selectedModel="auto:intelligence", autoTier="balance")
    if case == "malformed_data": events[1]["data"] = None
    if case == "nonobject_event": events.append([])
    envelope_path.write_text(json.dumps(envelope), encoding="utf-8")
    write_jsonl(events_path, events)
    if case == "missing_envelope": envelope_path.unlink()
    if case == "malformed_envelope": envelope_path.write_text("{bad", encoding="utf-8")
    if case == "missing_events": events_path.unlink()
    if case == "empty_events": events_path.write_text("", encoding="utf-8")
    if case == "malformed_events": events_path.write_text(events_path.read_text() + "{truncated", encoding="utf-8")
    result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert result["verified"] is False and result["model_verified"] is False
    assert result["effective_model"] is None and result["reason"]


@pytest.mark.parametrize("profile", ["auto:intelligence", "gpt-6-luna", "", 4])
def test_vscode_expected_profile_mismatch_fails_closed(tmp_path, profile):
    repo, state, _, _ = vscode_fixture(tmp_path)
    result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, expected_profile=profile, copilot_state_root=state)
    assert not result["verified"] and not result["model_verified"]


@pytest.mark.parametrize("sid", [None, "", "../other", "a/b", "*", 2])
def test_vscode_bad_session_id_returns_unverified_without_reading_any_file(tmp_path, sid):
    with patch.object(Path, "read_text") as read:
        result = dispatch.verify_vscode_session_telemetry(tmp_path, sid, copilot_state_root=tmp_path)
    assert result["verified"] is False and "invalid_session_id" in result["reason"]
    read.assert_not_called()


@pytest.mark.parametrize("field", list(COPILOT_USAGE))
@pytest.mark.parametrize("bad", [None, True, -1, "3", float("inf"), "missing"])
def test_copilot_unknown_or_invalid_tokens_do_not_become_zero_or_fallback_to_turn_usage(tmp_path, field, bad):
    repo, state, _, path = vscode_fixture(tmp_path)
    events = copilot_events(repo)
    usage = copy.deepcopy(COPILOT_USAGE)
    if bad == "missing": del usage[field]
    else: usage[field] = bad
    events[-1]["data"]["modelMetrics"][COPILOT_MODEL]["usage"] = usage
    write_jsonl(path, events)
    result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert result["verified"] is True
    key = next(key for key, alias in dispatch._COPILOT_TOKENS.items() if alias == field)
    assert result["usage"][key] is None
    assert sum(value is None for value in result["usage"].values()) == 3
    json.dumps(result, allow_nan=False)


def test_copilot_turn_usage_fallback_sums_with_unknown_propagation_and_ignores_message_content(tmp_path):
    repo, state, _, path = vscode_fixture(tmp_path)
    events = copilot_events(repo)[:-1]
    events.append({"id": "usage-2", "type": "assistant.usage", "data": {"model": COPILOT_MODEL, "inputTokens": 0, "outputTokens": 0}})
    events.append({"id": "user", "type": "user.message", "data": {"responseModel": "fake", **COPILOT_USAGE}})
    write_jsonl(path, events)
    result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert result["verified"] is True and result["effective_model"] == COPILOT_MODEL
    assert result["usage"]["input_tokens"] == 12 and result["usage"]["output_tokens"] == 3
    assert result["usage"]["cache_read_tokens"] is None and result["usage"]["reasoning_tokens"] is None


def test_vscode_default_copilot_state_root_uses_native_home(tmp_path, monkeypatch):
    repo, state, _, _ = vscode_fixture(tmp_path)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    copilot_state(tmp_path / "home/session-state", repo, client="vscode-agent-host")
    assert dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID)["verified"] is True


@pytest.mark.parametrize("kind,profile", [("git_sha", "deterministic"), ("summary", "flash_lite"), ("implement", "flash"), ("security", "pro")])
def test_antigravity_dispatch_native_tiers_with_observed_models(policy, kind, profile):
    result = dispatch.dispatch_task("operation", platform="antigravity", task_kind=kind, policy_path=policy,
                                    executor=scripted(observation(profile)))
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["final_profile"] == result["final_effective_model"] == profile


def test_antigravity_dispatch_escalates_through_each_native_profile(policy):
    executor = scripted(observation("flash_lite", rc=1), observation("flash", rc=1), observation("pro"))
    result = dispatch.dispatch_task("summary", platform="antigravity", policy_path=policy, executor=executor)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["escalation_count"] == 2 and result["final_tier"] == "T3"
    assert [a["route"]["effective_profile"] for a in result["attempts"]] == ["flash_lite", "flash", "pro"]


@pytest.mark.parametrize("profile", ["flash_lite", "flash", "pro"])
def test_antigravity_strict_failure_holds_without_substitution(policy, profile):
    executor = scripted(observation(profile, rc=1))
    result = dispatch.dispatch_task("summary", platform="antigravity", policy_path=policy, requested_profile=profile,
                                    strict_profile=True, executor=executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "strict_profile_escalation_blocked"
    assert result["escalation_count"] == 0 and executor.call_count == 1


@pytest.mark.parametrize("kind,profile,inventory", [("summary", "delegated", ["delegated"]),
    ("implement", "flash_lite", ["flash_lite", "flash", "pro"]), ("security", "flash", ["flash", "pro"]),
    ("summary", "flash_lite", ["pro"])])
def test_antigravity_invalid_or_unavailable_strict_profile_never_executes(policy, kind, profile, inventory):
    executor = Mock()
    result = dispatch.dispatch_task("operation", platform="antigravity", task_kind=kind, policy_path=policy,
                                    requested_profile=profile, strict_profile=True, available_profiles=inventory, executor=executor)
    assert result["status"] == "HOLD" and result["executed"] is False
    executor.assert_not_called()


def test_antigravity_t0_never_falls_back_to_model_or_interprets_stdout(policy):
    with patch.object(dispatch.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, '{"model":"pro"}', "")) as run:
        result = dispatch.dispatch_task("status", platform="antigravity", policy_path=policy, deterministic_cmd=["git", "status"])
    assert result["model_verified"] is True and result["final_effective_model"] == "deterministic"
    assert result["total_cost_usd"] == 0 and run.call_args.args[0] == ["git", "status"]
    executor = Mock()
    result = dispatch.dispatch_task("status", platform="antigravity", policy_path=policy,
                                    available_profiles=["flash_lite", "flash", "pro"], executor=executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "t0_requires_deterministic"
    executor.assert_not_called()


@pytest.mark.parametrize("model", [None, "delegated", "flash", "pro", "flash_lite-other"])
def test_antigravity_strict_profile_requires_verified_execution_before_acceptance(policy, model):
    acceptance = Mock(return_value=(True, "cannot waive strict identity"))
    result = dispatch.dispatch_task("summary", platform="antigravity", policy_path=policy,
                                    requested_profile="flash_lite", strict_profile=True,
                                    executor=scripted(observation(model)), acceptance_check=acceptance)
    assert result["status"] == "HOLD" and not result["model_verified"]
    assert result["hold_reason"] == "strict_profile_escalation_blocked"
    assert result["attempts"][0]["acceptance_reason"] == "model_verification_required"
    acceptance.assert_not_called()


@pytest.mark.parametrize("case", ["missing_tier", "wrong_tier", "wrong_auto_marker", "conflicting_selection", "bad_concrete_name"])
def test_copilot_auto_profile_verification_needs_observed_policy_and_concrete_model(tmp_path, case):
    repo, state, _, path = vscode_fixture(tmp_path)
    events = copilot_events(repo)
    if case == "missing_tier": del events[0]["data"]["autoTier"]
    if case == "wrong_tier": events[0]["data"]["autoTier"] = "intelligence"
    if case == "wrong_auto_marker": events[0]["data"]["selectedModel"] = "auto:intelligence"
    if case == "conflicting_selection": events[0]["data"]["selectedModel"] = "gpt-6-luna"
    if case == "bad_concrete_name": events = copilot_events(repo, response="not a model name")
    write_jsonl(path, events)
    result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, expected_profile="auto:balance", copilot_state_root=state)
    assert not result["verified"] and result["reason"]


def test_copilot_auto_marker_itself_can_supply_the_native_tier(tmp_path):
    repo, state, _, path = vscode_fixture(tmp_path)
    write_jsonl(path, copilot_events(repo, selected="auto:balance", tier=None))
    assert dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, expected_profile="auto:balance",
                                                   copilot_state_root=state)["verified"] is True


@pytest.mark.parametrize("case", ["zero", "missing_usage", "direct_shutdown"])
def test_copilot_usage_summary_preserves_measured_zero_and_absence(tmp_path, case):
    repo, state, _, path = vscode_fixture(tmp_path)
    events = copilot_events(repo)
    if case == "zero":
        events[-1]["data"]["modelMetrics"][COPILOT_MODEL]["usage"] = {key: 0 for key in COPILOT_USAGE}
    elif case == "missing_usage":
        events[-1]["data"]["modelMetrics"][COPILOT_MODEL] = {}
    else:
        events[-1]["data"] = {"selectedModel": "auto", "responseModel": COPILOT_MODEL, **COPILOT_USAGE}
    write_jsonl(path, events)
    result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert result["verified"] is True
    assert [result["usage"][key] for key in dispatch._COPILOT_TOKENS] == (
        [0, 0, 0, 0] if case == "zero" else [None] * 4 if case == "missing_usage" else [12, 3, 4, 2])
    assert result["usage"]["cost_usd"] is None


@pytest.mark.parametrize("case", ["events_duplicate_keys", "envelope_duplicate_keys", "invalid_utf8", "unreadable"])
def test_vscode_corrupt_native_evidence_never_verifies(tmp_path, case):
    repo, state, envelope, path = vscode_fixture(tmp_path)
    if case == "events_duplicate_keys":
        path.write_text(path.read_text().replace('"responseModel": "mai-code-2-flash"',
                        '"responseModel": "gpt-6-luna", "responseModel": "mai-code-2-flash"'), encoding="utf-8")
    if case == "envelope_duplicate_keys":
        envelope.write_text(envelope.read_text().replace('"provider":', '"provider": "github-copilot", "provider":'), encoding="utf-8")
    if case == "invalid_utf8": path.write_bytes(b"\xff")
    if case == "unreadable":
        with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    else:
        result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert not result["verified"] and not result["model_verified"] and result["reason"]


@pytest.mark.parametrize("target", ["envelope", "directory", "events", "workspace"])
def test_vscode_rejects_relocated_native_or_envelope_paths(tmp_path, target):
    repo, state, envelope, events = vscode_fixture(tmp_path)
    redirect = {"envelope": envelope, "directory": events.parent, "events": events,
                "workspace": events.parent / "workspace.yaml"}[target]
    resolve = Path.resolve
    def resolved(path, *args, **kwargs):
        return tmp_path / "elsewhere" if path == redirect else resolve(path, *args, **kwargs)
    with patch.object(Path, "resolve", resolved):
        result = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert not result["verified"] and "path_mismatch" in result["reason"]


def test_copilot_native_escalation_keeps_each_sessions_identity_and_usage(policy, tmp_path, native_copilot):
    sids = [COPILOT_SID, "aaaaaaaa-1234-1234-1234-123456789abc"]
    state = tmp_path / "state"
    def run(command, **kwargs):
        sid = command[2]
        first = sid == sids[0]
        tier = "balance" if first else "intelligence"
        model = COPILOT_MODEL if first else "gpt-6-luna"
        copilot_state(state, tmp_path, sid=sid, events=copilot_events(tmp_path, sid, response=model, tier=tier))
        return subprocess.CompletedProcess(command, 7 if first else 0, "answer", "failed" if first else "")
    with patch.object(dispatch.uuid, "uuid4", side_effect=sids), patch.object(dispatch.subprocess, "run", side_effect=run) as execute:
        result = dispatch.dispatch_task("summary", platform="copilot", cwd=tmp_path, policy_path=policy, copilot_state_root=state)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True and execute.call_count == 2
    assert result["escalation_count"] == 1 and result["final_profile"] == "auto:intelligence"
    assert [a["model_evidence"]["session_id"] for a in result["attempts"]] == sids
    assert [a["usage"]["input_tokens"] for a in result["attempts"]] == [12, 12]
    assert result["attempts"][0]["accepted"] is False and result["total_cost_usd"] is None


def test_codex_rollout_path_escape_cannot_supply_model(policy, tmp_path):
    path = write_jsonl(tmp_path / "rollout-fixed-thread-1.jsonl", [{"model": "gpt-6-luna"}])
    resolve = Path.resolve
    def resolved(candidate, *args, **kwargs):
        return tmp_path.parent / "outside.jsonl" if candidate == path else resolve(candidate, *args, **kwargs)
    with patch.object(Path, "resolve", resolved):
        result = live_codex(policy, tmp_path)
    assert result["status"] == "FAILED" and "path_mismatch" in result["attempts"][0]["telemetry_error"]




def test_cli_unwritable_out_reports_failure(tmp_path, capsys):
    rc = dispatch.main(["--task", "summary", "--platform", "codex", "--dry-run", "--out", str(tmp_path / "absent" / "out.json")])
    audit = json.loads(capsys.readouterr().out)
    assert rc == 1 and audit["status"] == "FAILED" and audit["error"]


@pytest.mark.parametrize("extra", [["--task", ""], ["--max-escalations", "-1"]])
def test_cli_semantic_invalid_arguments_report_failed_json(extra):
    result = run_cli("--task", "summary", "--platform", "codex", "--dry-run", *extra)
    assert result.returncode == 1 and json.loads(result.stdout)["status"] == "FAILED"


@pytest.mark.parametrize("args", [[], ["--task", "summary"], ["--task", "summary", "--platform", "unknown"]])
def test_cli_argparse_errors_have_no_success_json(args):
    result = run_cli(*args)
    assert result.returncode == 2 and result.stdout == "" and "error:" in result.stderr


@pytest.mark.parametrize("profile", ["gpt-6-luna", "claude-sonnet-5", "auto", "auto:efficiency", "deterministic"])
@pytest.mark.parametrize("inventory", [None, [], ["gpt-6-luna", "auto:balance", "auto:intelligence"]])
@pytest.mark.parametrize("injected", [False, True])
def test_auto_only_strict_explicit_request_holds_with_zero_executor_or_api_calls(policy, profile, inventory, injected):
    executor, acceptance = Mock(), Mock()
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch, "_attempt") as attempt,
          patch.object(dispatch.subprocess, "run") as run):
        audit = dispatch.dispatch_task(
            "summary", platform="copilot", account_mode="auto_only", requested_profile=profile,
            strict_profile=True, available_profiles=inventory, policy_path=policy,
            executor=executor if injected else None, acceptance_check=acceptance,
        )
    for callback in (executor, acceptance, live, attempt, run):
        callback.assert_not_called()
    assert audit["status"] == "HOLD" and audit["executed"] is False
    assert audit["hold_reason"] == f"account_auto_only_explicit_model_unsupported: {profile}"
    assert audit["capability_limit"] == "account_auto_only"
    assert audit["attempts"] == [] and audit["escalation_count"] == 0
    assert audit["final_profile"] is None and audit["final_effective_model"] is None
    assert audit["model_verified"] is False
    assert audit["total_cost_usd"] == 0 and audit["total_duration_ms"] == 0


@pytest.mark.parametrize("kind,inventory,profile", [
    ("summary", None, "auto:balance"),
    ("summary", ["gpt-6-luna", "auto:balance", "auto:intelligence"], "auto:balance"),
    ("summary", ["gpt-6-luna", "auto:intelligence"], "auto:intelligence"),
    ("implement", ["gpt-6-luna", "auto:balance", "auto:intelligence"], "auto:intelligence"),
    ("security", ["gpt-6-luna", "auto:intelligence"], "auto:intelligence"),
])
def test_auto_only_flexible_fallback_executes_only_selected_auto_and_audits_limit(policy, kind, inventory, profile):
    executor = scripted(observation("gpt-6-luna"))
    audit = dispatch.dispatch_task(
        "bounded operation", task_kind=kind, platform="copilot", requested_profile="gpt-6-luna",
        available_profiles=inventory, policy_path=policy, executor=executor, account_mode="auto_only",
    )
    assert audit["status"] == "COMPLETED" and audit["executed"] is True
    assert audit["final_profile"] == profile and audit["capability_limit"] == "account_auto_only_fallback"
    assert audit["hold_reason"] is None and executor.call_count == 1
    route = executor.call_args.args[0]
    assert route == audit["attempts"][0]["route"]
    assert route["decision"] == "FALLBACK" and route["fallback_used"] is True
    assert route["effective_profile"] == profile and route["account_mode"] == "auto_only"
    assert route["capability_limit"] == "account_auto_only_fallback"


@pytest.mark.parametrize("kind,inventory", [
    ("summary", []), ("summary", ["gpt-6-luna"]), ("implement", ["gpt-6-luna", "auto:balance"]),
])
def test_auto_only_flexible_request_holds_with_zero_calls_when_no_authorized_auto_exists(policy, kind, inventory):
    executor = Mock()
    audit = dispatch.dispatch_task(
        "bounded operation", task_kind=kind, platform="copilot", requested_profile="gpt-6-luna",
        available_profiles=inventory, account_mode="auto_only", policy_path=policy, executor=executor,
    )
    executor.assert_not_called()
    assert audit["status"] == "HOLD" and audit["attempts"] == []
    assert audit["hold_reason"] == "no_authorized_profile_available"
    assert audit["capability_limit"] == "account_auto_only" and audit["final_profile"] is None


@pytest.mark.parametrize("requested", [None, "gpt-6-luna"])
def test_auto_only_dispatch_escalates_balance_to_intelligence_then_holds_without_third_call(policy, requested):
    executor = scripted(observation("gpt-6-luna", rc=1), observation("claude-sonnet-5", rc=1))
    audit = dispatch.dispatch_task(
        "summary", platform="copilot", requested_profile=requested, account_mode="auto_only",
        available_profiles=iter(["gpt-6-luna", "claude-sonnet-5", "auto:balance", "auto:intelligence"]),
        policy_path=policy, executor=executor,
    )
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "no_stronger_profile_available"
    assert audit["final_tier"] == "T3" and audit["final_profile"] == "auto:intelligence"
    assert audit["escalation_count"] == 1 and audit["escalated"] is True
    assert audit["capability_limit"] == "account_auto_only"
    assert len(audit["attempts"]) == executor.call_count == 2
    routes = [call.args[0] for call in executor.call_args_list]
    assert [route["effective_profile"] for route in routes] == ["auto:balance", "auto:intelligence"]
    assert [route["account_mode"] for route in routes] == ["auto_only", "auto_only"]
    assert routes[1]["decision"] == "ESCALATED" and routes[1]["capability_limit"] == "account_auto_only"


def test_auto_only_dispatch_holds_after_balance_when_intelligence_is_unavailable(policy):
    executor = scripted(observation("gpt-6-luna", rc=1))
    audit = dispatch.dispatch_task(
        "summary", platform="copilot", available_profiles=["gpt-6-luna", "auto:balance"],
        account_mode="auto_only", policy_path=policy, executor=executor,
    )
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "no_stronger_profile_available"
    assert audit["final_profile"] == "auto:balance" and audit["escalation_count"] == 0
    assert audit["capability_limit"] == "account_auto_only" and executor.call_count == 1


def test_auto_only_dispatch_keeps_t0_deterministic_and_never_executes_auto_fallback(policy):
    executor = scripted(observation("deterministic"))
    audit = dispatch.dispatch_task("git sha", platform="copilot", account_mode="auto_only",
                                   policy_path=policy, executor=executor)
    assert audit["status"] == "COMPLETED" and audit["final_profile"] == "deterministic"
    assert audit["capability_limit"] == "account_auto_only" and executor.call_count == 1
    executor.reset_mock()
    held = dispatch.dispatch_task("git sha", platform="copilot", account_mode="auto_only",
                                  policy_path=policy, executor=executor, available_profiles=["auto:balance"])
    assert held["status"] == "HOLD" and held["hold_reason"] == "t0_requires_deterministic"
    executor.assert_not_called()


@pytest.mark.parametrize("platform", ["copilot", "codex"])
@pytest.mark.parametrize("mode", ["unknown", "AUTO_ONLY", "", None, False, 1, [], {}])
def test_dispatch_invalid_account_mode_raises_before_any_execution(policy, platform, mode):
    executor = Mock()
    with patch.object(dispatch, "_live_executor") as live, pytest.raises(ValueError, match="account_mode"):
        dispatch.dispatch_task("summary", platform=platform, policy_path=policy,
                               account_mode=mode, executor=executor)
    executor.assert_not_called()
    live.assert_not_called()


def test_dispatch_full_is_backward_compatible_default_with_explicit_copilot_model(policy):
    kwargs = dict(platform="copilot", policy_path=policy, requested_profile="gpt-6-luna",
                  strict_profile=True, available_profiles=["gpt-6-luna"])
    default = dispatch.dispatch_task("summary", executor=scripted(observation()), **kwargs)
    full = dispatch.dispatch_task("summary", account_mode="full", executor=scripted(observation()), **kwargs)
    assert default == full and full["status"] == "COMPLETED"
    assert full["final_profile"] == "gpt-6-luna" and full["capability_limit"] is None


@pytest.mark.parametrize("dry_run", [False, True])
def test_cli_auto_only_strict_hold_has_zero_executor_calls(policy, capsys, dry_run):
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch, "_attempt") as attempt,
          patch.object(dispatch.subprocess, "run") as run):
        rc = dispatch.main([
            "--task", "summary", "--platform", "copilot", "--account-mode", "auto_only",
            "--policy-path", str(policy), "--requested-profile", "gpt-6-luna", "--strict-profile",
            "--available-profiles", "gpt-6-luna", "auto:balance", *(["--dry-run"] if dry_run else []),
        ])
    audit = json.loads(capsys.readouterr().out)
    assert rc == 2 and audit["status"] == "HOLD" and audit["executed"] is False
    assert audit["hold_reason"] == "account_auto_only_explicit_model_unsupported: gpt-6-luna"
    assert audit["capability_limit"] == "account_auto_only" and audit["attempts"] == []
    for callback in (live, attempt, run):
        callback.assert_not_called()


def test_cli_auto_only_flexible_dry_run_surfaces_fallback_limit(policy):
    result = run_cli("--task", "summary", "--platform", "copilot", "--account-mode", "auto_only",
                     "--policy-path", str(policy), "--requested-profile", "gpt-6-luna", "--dry-run",
                     "--available-profiles", "gpt-6-luna", "auto:balance")
    audit = json.loads(result.stdout)
    assert result.returncode == 0 and result.stderr == ""
    assert audit["status"] == "DRY_RUN" and audit["executed"] is False
    assert audit["final_profile"] == "auto:balance" and audit["capability_limit"] == "account_auto_only_fallback"


def test_cli_invalid_account_mode_never_dispatches(capsys):
    with patch.object(dispatch, "dispatch_task") as execute, pytest.raises(SystemExit) as exc:
        dispatch.main(["--task", "summary", "--platform", "copilot", "--account-mode", "unknown"])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "invalid choice" in captured.err
    execute.assert_not_called()


# --- S50: per-agent model attribution --------------------------------------

SUB_MODEL = "gpt-6-luna"


def _metric(usage, nano):
    return {"usage": dict(usage), "totalNanoAiu": nano}


def multi_agent_events(repo, *, tier="intelligence", agents=True, main_models=(COPILOT_MODEL,)):
    """Main agent on COPILOT_MODEL and one subagent on SUB_MODEL, shaped like
    the shutdown of the S45 K3 session (main gpt-6.1-terra, subagent gpt-6-luna)."""
    events = copilot_events(repo, tier=tier)
    sub_usage = {key: value * 10 for key, value in COPILOT_USAGE.items()}
    shutdown = {"modelMetrics": {COPILOT_MODEL: _metric(COPILOT_USAGE, 7795620000),
                                 SUB_MODEL: _metric(sub_usage, 2313928350)}}
    if agents:
        main = {model: _metric(COPILOT_USAGE, 7795620000) for model in main_models}
        shutdown["agentMetrics"] = {
            "main": {"modelMetrics": main},
            "8e3d7e45": {"agentName": "security-review",
                         "modelMetrics": {SUB_MODEL: _metric(sub_usage, 2313928350.0)}},
        }
    events[-1]["data"] = shutdown
    return events


def run_copilot(policy, tmp_path, events, **kwargs):
    state = tmp_path / "state"

    def run(command, **run_kwargs):
        copilot_state(state, tmp_path, events=events)
        return subprocess.CompletedProcess(command, 0, "answer", "")
    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), \
            patch.object(dispatch.subprocess, "run", side_effect=run) as mocked:
        result = dispatch.dispatch_task("summary", platform="copilot", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=state, **kwargs)
    return result, mocked


def test_auto_subagent_on_another_model_is_attributed_and_accepted(policy, tmp_path, native_copilot):
    result, _ = run_copilot(policy, tmp_path, multi_agent_events(tmp_path), task_kind="security",
                            max_escalations=0)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["final_effective_model"] == COPILOT_MODEL
    agents = result["attempts"][0]["model_evidence"]["agents"]
    assert agents["main"]["models"].keys() == {COPILOT_MODEL}
    assert agents["8e3d7e45"]["agent_name"] == "security-review"
    assert agents["8e3d7e45"]["models"][SUB_MODEL]["nano_aiu"] == 2313928350
    # Session totals cover both agents; USD stays unknown, never zero.
    assert result["attempts"][0]["usage"]["input_tokens"] == COPILOT_USAGE["inputTokens"] * 11
    assert result["total_cost_usd"] is None


def test_fixed_model_rejects_a_subagent_switch(policy, tmp_path, native_copilot):
    events = multi_agent_events(tmp_path, tier=None)
    events[0]["data"]["selectedModel"] = COPILOT_MODEL
    result, _ = run_copilot(policy, tmp_path, events, task_kind="summary", requested_profile=COPILOT_MODEL,
                            strict_profile=True, available_profiles=[COPILOT_MODEL])
    assert result["status"] == "HOLD" and result["hold_reason"] == "strict_profile_escalation_blocked"
    assert result["attempts"][0]["telemetry_error"].endswith("copilot_profile_mismatch")


@pytest.mark.parametrize("case", ["no_agent_metrics", "model_not_in_agents", "usage_not_covered",
                                  "aiu_not_covered", "main_two_models", "agent_without_name", "no_main"])
def test_unattributable_model_holds_without_escalating(policy, tmp_path, native_copilot, case):
    events = multi_agent_events(
        tmp_path, tier="balance", agents=case != "no_agent_metrics",
        main_models=(COPILOT_MODEL, SUB_MODEL) if case == "main_two_models" else (COPILOT_MODEL,))
    shutdown = events[-1]["data"]
    if case == "model_not_in_agents":
        shutdown["modelMetrics"]["gpt-6.1-terra"] = _metric(COPILOT_USAGE, 1)
    if case == "usage_not_covered":
        shutdown["agentMetrics"]["8e3d7e45"]["modelMetrics"][SUB_MODEL]["usage"]["inputTokens"] -= 1
    if case == "aiu_not_covered":
        shutdown["agentMetrics"]["8e3d7e45"]["modelMetrics"][SUB_MODEL]["totalNanoAiu"] = 1
    if case == "agent_without_name":
        del shutdown["agentMetrics"]["8e3d7e45"]["agentName"]
    if case == "no_main":
        shutdown["agentMetrics"]["other"] = shutdown["agentMetrics"].pop("main")
    result, mocked = run_copilot(policy, tmp_path, events, task_kind="summary", max_escalations=2)
    assert result["status"] == "HOLD" and result["hold_reason"] == "copilot_model_unattributed"
    assert mocked.call_count == 1 and result["escalation_count"] == 0
    assert not result["model_verified"]


def test_single_model_session_with_agent_metrics_is_still_verified(policy, tmp_path, native_copilot):
    events = copilot_events(tmp_path)
    events[-1]["data"]["agentMetrics"] = {"main": {"modelMetrics": {COPILOT_MODEL: {"usage": COPILOT_USAGE}}}}
    result, _ = run_copilot(policy, tmp_path, events, task_kind="summary", max_escalations=0)
    assert result["status"] == "COMPLETED" and result["final_effective_model"] == COPILOT_MODEL


# --- S52: executor timeout and CLI acceptance ------------------------------

def test_executor_timeout_is_rejected_and_escalates_with_partial_output(policy, tmp_path):
    calls = []

    def run(command, **kwargs):
        calls.append(kwargs["timeout"])
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"], output="partial", stderr=b"stuck")
        return subprocess.CompletedProcess(
            command, 0, '{"type":"result","result":"done","model":"claude-sonnet-5-5"}', "")
    with patch.object(dispatch.subprocess, "run", side_effect=run):
        result = dispatch.dispatch_task("summary", platform="claude", task_kind="summary", cwd=tmp_path,
                                        policy_path=policy, timeout_seconds=7, max_escalations=1)
    first = result["attempts"][0]
    assert calls == [7, 7] and first["timed_out"] is True and first["rc"] == 124
    assert first["acceptance_reason"] == "executor_timeout" and not first["accepted"]
    assert first["stdout"] == "partial" and "stuck" in first["stderr"]
    assert "executor_timeout" in first["stderr"]
    assert result["escalation_count"] == 1 and result["status"] == "COMPLETED"


@pytest.mark.parametrize("bad", [0, -1, True, float("nan"), float("inf"), "60"])
def test_timeout_must_be_positive_finite(policy, bad):
    with pytest.raises(ValueError, match="timeout_seconds"):
        dispatch.dispatch_task("summary", platform="claude", policy_path=policy, timeout_seconds=bad,
                               executor=Mock())


def test_answer_text_ignores_subagent_messages_and_reads_each_platform():
    copilot = "\n".join(json.dumps(e) for e in [
        {"type": "assistant.message", "data": {"content": "final top-level"}},
        {"type": "assistant.message", "data": {"content": "subagent", "parentToolCallId": "call_1"}},
        {"type": "result", "exitCode": 0}])
    assert dispatch.answer_text({"stdout": copilot}) == "final top-level"
    assert dispatch.answer_text({"stdout": '{"type":"result","result":"claude says"}'}) == "claude says"
    codex = '{"type":"item.completed","item":{"type":"agent_message","text":"codex says"}}'
    assert dispatch.answer_text({"stdout": codex}) == "codex says"
    assert dispatch.answer_text({"stdout": "4 passed"}) == "4 passed"


def test_quality_failure_from_acceptance_pattern_triggers_escalation(policy):
    answers = iter(["ranked line 18 as MEDIUM", "most severe: line 18 strict"])

    def executor(route, task, **kwargs):
        return {"rc": 0, "stdout": next(answers), "stderr": ""}
    check = dispatch.cli_acceptance_check([r"most severe\D{0,20}18"])
    result = dispatch.dispatch_task("summary", platform="claude", task_kind="summary", policy_path=policy,
                                    executor=executor, acceptance_check=check, max_escalations=1)
    assert result["attempts"][0]["acceptance_reason"].startswith("acceptance_pattern_missing")
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 1


def test_acceptance_command_receives_attempt_and_rejects_on_nonzero(tmp_path):
    script = tmp_path / "check.py"
    script.write_text("import json, sys\nattempt = json.load(sys.stdin)\n"
                      "sys.exit(0 if 'ok' in attempt['stdout'] else 3)\n", encoding="utf-8")
    check = dispatch.cli_acceptance_check([], [sys.executable, str(script)], cwd=str(tmp_path),
                                          timeout_seconds=60)
    assert check({"stdout": "ok"}) == (True, None)
    assert check({"stdout": "bad"}) == (False, "acceptance_command_failed: 3")


@pytest.mark.parametrize("patterns,command", [(["("], None), ([], []), ([], "python"), ([], ["", "x"])])
def test_acceptance_configuration_errors(patterns, command):
    with pytest.raises(ValueError):
        dispatch.cli_acceptance_check(patterns, command)


def test_cli_rejects_malformed_acceptance_command():
    assert dispatch.main(["--task", "summary", "--platform", "claude", "--dry-run",
                          "--accept-cmd-json", "{not json"]) == 1


# --- S51: task-authorized tool permission ----------------------------------

@pytest.mark.parametrize("grant,commands", [
    ("verify", ["python3.13.exe -m pytest"]),
    ("verify", ["PYTHON3.13.EXE"]),
    ("verify", ["pytest.exe"]),
    ("verify", ["make test"]),
    ("verify", ["cmake --build build"]),
    ("verify", ["synthetic-check-runner test"]),
    ("write", []),
    ("write", ["python -m pytest"]),
])
@pytest.mark.parametrize("platform_name", ["copilot", "codex", "claude"])
@pytest.mark.parametrize("kind", ["summary", "security"])
def test_model_execution_grants_stop_before_provider_cost_without_isolation(
        policy, tmp_path, platform_name, kind, grant, commands):
    # A caller boolean or command spelling cannot establish an OS boundary.
    product = tmp_path / "product.txt"
    product.write_text("original product", encoding="utf-8")
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        result = dispatch.dispatch_task(
            "Review supplied synthetic notes", platform=platform_name, task_kind=kind,
            policy_path=policy, cwd=tmp_path, tool_grant=grant,
            allowed_commands=commands, allow_code_execution=True, max_escalations=2)
    live.assert_not_called()
    spawn.assert_not_called()
    assert result["status"] == "HOLD"
    assert result["hold_reason"] == "tool_grant_isolation_unavailable"
    assert result["executed"] is False and result["attempts"] == []
    assert result["escalation_count"] == 0 and result["total_cost_usd"] == 0
    assert product.read_text(encoding="utf-8") == "original product"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["model-routing.md", "product.txt"]


@pytest.mark.parametrize("platform_name", ["copilot", "codex", "claude"])
def test_unconfined_native_read_stops_before_ambient_grants_or_workspace_access(
        policy, tmp_path, monkeypatch, platform_name):
    # Harmless synthetic state only. Native flags/prompts cannot certify that
    # inherited grants, extra data paths and configured tools are contained.
    workspace = tmp_path / "authorized-workspace"
    workspace.mkdir()
    product = workspace / "product.txt"
    product.write_text("original product", encoding="utf-8")
    ambient = tmp_path / "ambient-state"
    ambient.mkdir()
    (ambient / "config.json").write_text(json.dumps({
        "allowed_tools": ["*"], "allow_all_paths": True,
    }), encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("synthetic outside data", encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(ambient))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(ambient))
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn,
          patch.object(dispatch.shutil, "which") as discover):
        result = dispatch.dispatch_task(
            "Summarize supplied synthetic notes", platform=platform_name, policy_path=policy,
            cwd=workspace, tool_grant="read", max_escalations=2)
    assert result["status"] == "HOLD" and result["executed"] is False
    assert result["hold_reason"] == "native_isolation_unavailable"
    assert result["attempts"] == [] and result["escalation_count"] == 0
    assert result["total_cost_usd"] == 0
    live.assert_not_called()
    spawn.assert_not_called()
    discover.assert_not_called()
    assert product.read_text(encoding="utf-8") == "original product"
    assert outside.read_text(encoding="utf-8") == "synthetic outside data"
    assert sorted(path.name for path in workspace.iterdir()) == ["product.txt"]


@pytest.mark.parametrize("grant,commands,message", [
    ("admin", [], "tool_grant must be"),
    ("verify", [], "requires allowed_commands"),
    ("read", ["pytest"], "require tool_grant"),
    ("verify", ["*"], "plain command prefixes"),
    ("verify", ["shell(python)"], "plain command prefixes"),
    ("verify", "python", "sequence"),
])
def test_malformed_tool_grants_fail_before_executor(policy, grant, commands, message):
    executor = Mock()
    with pytest.raises(ValueError, match=message):
        dispatch.dispatch_task("summary", platform="copilot", policy_path=policy, executor=executor,
                               tool_grant=grant, allowed_commands=commands, allow_code_execution=True)
    executor.assert_not_called()


@pytest.mark.parametrize("kind", ["summary", "security"])
@pytest.mark.parametrize("grant", ["read", "verify", "write"])
def test_injected_executor_cannot_bypass_model_execution_grant_stop(policy, kind, grant):
    executor, acceptance = Mock(), Mock()
    result = dispatch.dispatch_task(
        "synthetic review", platform="copilot", task_kind=kind, policy_path=policy,
        executor=executor, acceptance_check=acceptance, tool_grant=grant,
        allowed_commands=["python -m pytest"] if grant == "verify" else [],
        allow_code_execution=grant != "read")
    assert result["status"] == "HOLD"
    assert result["hold_reason"] == ("native_isolation_unavailable" if grant == "read"
                                      else "tool_grant_isolation_unavailable")
    assert result["attempts"] == [] and result["total_cost_usd"] == 0
    executor.assert_not_called()
    acceptance.assert_not_called()


@pytest.mark.parametrize("dry_run", [False, True])
def test_cli_execution_grant_cannot_attest_isolation_with_boolean(policy, capsys, dry_run):
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        rc = dispatch.main([
            "--task", "summary", "--platform", "copilot", "--policy-path", str(policy),
            "--allow-code-execution", "--tool-grant", "verify", "--allow-command", "python3.13.exe",
            *(["--dry-run"] if dry_run else []),
        ])
    result = json.loads(capsys.readouterr().out)
    assert rc == 2 and result["status"] == "HOLD"
    assert result["hold_reason"] == "tool_grant_isolation_unavailable"
    assert result["executed"] is False and result["attempts"] == []
    live.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("platform_name", ["copilot", "codex", "claude"])
def test_fixed_t0_supports_owner_selected_synthetic_runner_without_model_permissions(
        policy, tmp_path, platform_name):
    script = tmp_path / "fixed_check.py"
    script.write_text("print('synthetic fixture accepted')\n", encoding="utf-8")
    argv = [sys.executable, "-B", str(script)]
    with patch.object(dispatch, "_copilot_telemetry") as telemetry:
        result = dispatch.dispatch_task(
            "Run fixed synthetic check", platform=platform_name, task_kind="test_run",
            policy_path=policy, cwd=tmp_path, deterministic_cmd=argv)
    assert result["status"] == "COMPLETED" and result["initial_tier"] == "T0"
    assert result["attempts"][0]["stdout"].strip() == "synthetic fixture accepted"
    assert result["final_effective_model"] == "deterministic" and result["total_cost_usd"] == 0
    assert result["escalation_count"] == 0
    telemetry.assert_not_called()


def test_copilot_t2_failure_cannot_escalate_to_an_identical_t3_profile(policy):
    executor = Mock(return_value={"rc": 1, "stdout": "", "stderr": ""})
    result = dispatch.dispatch_task("implement", platform="copilot", task_kind="implement",
                                    policy_path=policy, executor=executor, max_escalations=2)
    assert result["final_profile"] == "auto:intelligence" and executor.call_count == 1
    assert result["status"] == "HOLD" and result["escalation_count"] == 0


@pytest.mark.parametrize("platform_name", ["copilot", "codex", "claude"])
@pytest.mark.parametrize("injected", [False, True])
def test_agent_wrapper_defaults_to_scoped_read_before_any_provider(policy, platform_name, injected):
    executor = Mock() if injected else None
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        if injected:
            with pytest.raises(ValueError):
                dispatch.dispatch_agent_task(
                    "Review supplied notes", platform=platform_name, executor=executor)
            executor.assert_not_called()
            live.assert_not_called()
            spawn.assert_not_called()
            return
        result = dispatch.dispatch_agent_task(
            "Review supplied notes", platform=platform_name)
    assert result["status"] == "HOLD" and result["hold_reason"] == "native_isolation_unavailable"
    assert result["tool_grant"] == "read" and result["execution_mode"] == "scoped_agent"
    assert result["attempts"] == [] and result["total_cost_usd"] == 0
    live.assert_not_called()
    spawn.assert_not_called()
    if injected:
        executor.assert_not_called()



@pytest.mark.parametrize("extra", [{"tool_grant": None}, {"invocation_source": "operator"}])
def test_agent_wrapper_rejects_explicit_downgrade_to_legacy_operator(policy, extra):
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn,
          pytest.raises((ValueError, TypeError))):
        dispatch.dispatch_agent_task("summary", platform="copilot", **extra)
    live.assert_not_called()
    spawn.assert_not_called()



def test_direct_agent_source_with_omitted_grant_is_scoped(policy):
    with patch.object(dispatch, "_live_executor") as executor:
        result = dispatch.dispatch_task("summary", platform="codex",
                                        invocation_source="agent")
    assert result["status"] == "HOLD" and result["tool_grant"] == "read"
    assert result["execution_mode"] == "scoped_agent" and result["attempts"] == []
    assert result["hold_reason"] == "native_isolation_unavailable"
    executor.assert_not_called()



@pytest.mark.parametrize("entry", ["operator", "agent"])
def test_scoped_read_cannot_downgrade_through_profile_fallback(policy, entry):
    executor = Mock()
    kwargs = {"tool_grant": "read"} if entry == "operator" else {"invocation_source": "agent"}
    with (patch.object(dispatch, "escalate_route") as escalate,
          patch.object(dispatch, "_live_executor") as live):
        result = dispatch.dispatch_task(
            "summary", platform="codex", policy_path=policy if entry == "operator" else dispatch.DEFAULT_POLICY_PATH,
            requested_profile="gpt-6-luna",
            available_profiles=["gpt-6.1-sol"], executor=executor if entry == "operator" else None,
            max_escalations=2, **kwargs)
    assert result["final_profile"] == "gpt-6.1-sol"
    assert result["status"] == "HOLD" and result["hold_reason"] == "native_isolation_unavailable"
    assert result["tool_grant"] == "read" and result["execution_mode"] == "scoped_" + entry
    assert result["attempts"] == [] and result["escalation_count"] == 0
    executor.assert_not_called()
    live.assert_not_called()
    escalate.assert_not_called()


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("grant", [None, "read", "verify", "write"])
@pytest.mark.parametrize("agent", [False, True])
def test_cli_scoped_entry_never_becomes_legacy_operator(policy, capsys, dry_run, grant, agent):
    options = ["--tool-grant", grant] if grant else ([] if agent else ["--tool-grant", "read"])
    if grant == "verify":
        options += ["--allow-command", "make test"]
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        rc = dispatch.main([
            "--task", "summary", "--platform", "copilot",
            *([] if agent else ["--policy-path", str(policy)]),
            *(["--agent"] if agent else []), *(["--dry-run"] if dry_run else []), *options,
        ])
    result = json.loads(capsys.readouterr().out)
    assert rc == 2 and result["status"] == "HOLD" and result["executed"] is False
    assert result["execution_mode"] == ("scoped_agent" if agent else "scoped_operator")
    assert result["tool_grant"] == (grant or "read")
    expected = "tool_grant_isolation_unavailable" if grant in {"verify", "write"} else "native_isolation_unavailable"
    assert result["hold_reason"] == expected and result["attempts"] == []
    assert result["total_cost_usd"] == 0
    live.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("kwargs", [{"allowed_commands": ["make test"]}, {"allow_code_execution": True}])
def test_omitted_grant_with_execution_options_cannot_silently_select_legacy(policy, kwargs):
    executor = Mock()
    with pytest.raises(ValueError):
        dispatch.dispatch_task("summary", platform="copilot", policy_path=policy,
                               executor=executor, **kwargs)
    executor.assert_not_called()


@pytest.mark.parametrize("grant", [None])
def test_authorized_operator_t0_remains_exact_and_separate_from_model_permissions(policy, grant):
    argv = [sys.executable, "-B", "-c", "print('fixed synthetic check')"]
    with patch.object(dispatch.subprocess, "run", return_value=subprocess.CompletedProcess(
            argv, 0, "fixed synthetic check", "")) as spawn:
        result = dispatch.dispatch_task(
            "Run fixed check", task_kind="test_run", platform="copilot", policy_path=policy,
            deterministic_cmd=argv, tool_grant=grant)
    assert result["status"] == "COMPLETED" and result["final_effective_model"] == "deterministic"
    assert result["total_cost_usd"] == 0 and result["tool_grant"] == grant
    assert spawn.call_args.args[0] == argv and spawn.call_args.kwargs["input"] is None


def test_agent_cannot_relabel_model_work_as_t0_to_obtain_an_operator_process(policy):
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        result = dispatch.dispatch_agent_task(
            "Run fixed check", task_kind="test_run", platform="copilot")
    assert result["status"] == "HOLD" and result["hold_reason"] == "agent_execution_requires_operator"
    assert result["attempts"] == [] and result["total_cost_usd"] == 0
    live.assert_not_called()
    spawn.assert_not_called()



@pytest.mark.parametrize("argument", ["executor", "acceptance_check", "deterministic_cmd"])
def test_agent_wrapper_rejects_operator_code_inputs_before_execution(policy, argument):
    callback = Mock()
    value = [sys.executable, "-B", "-c", "print('synthetic')"] if argument == "deterministic_cmd" else callback
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn,
          pytest.raises(ValueError)):
        dispatch.dispatch_agent_task("summary", platform="copilot",
                                     **{argument: value})
    callback.assert_not_called()
    live.assert_not_called()
    spawn.assert_not_called()



@pytest.mark.parametrize("option", ["--accept-cmd-json", "--accept-pattern", "--deterministic-cmd", "--out"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_agent_cli_rejects_operator_code_or_output_paths_before_side_effects(
        policy, tmp_path, capsys, option, dry_run):
    out = tmp_path / "forbidden-output.json"
    values = {
        "--accept-cmd-json": ['["synthetic-check"]'],
        "--accept-pattern": ["synthetic"],
        "--deterministic-cmd": ["synthetic-check"],
        "--out": [str(out)],
    }
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        rc = dispatch.main([
            "--task", "summary", "--platform", "copilot",
            "--agent", *(["--dry-run"] if dry_run else []), option, *values[option],
        ])
    result = json.loads(capsys.readouterr().out)
    assert rc == 1 and result["status"] == "FAILED"
    assert not out.exists()
    live.assert_not_called()
    spawn.assert_not_called()



@pytest.mark.parametrize("grant,commands,reason", [
    ("read", [], "native_isolation_unavailable"),
    ("verify", ["make test"], "tool_grant_isolation_unavailable"),
    ("write", [], "tool_grant_isolation_unavailable"),
])
def test_direct_executor_cannot_bypass_explicit_scoped_boundary(grant, commands, reason, tmp_path):
    route = {"platform": "copilot", "tier": "T1", "effective_profile": "auto:balance"}
    with (patch.object(dispatch.subprocess, "run") as spawn,
          pytest.raises(ValueError, match=reason)):
        dispatch._live_executor(route, "synthetic notes", cwd=str(tmp_path), deterministic_cmd=None,
                                tool_grant=grant, allowed_commands=commands)
    spawn.assert_not_called()


@pytest.mark.parametrize("dry_run", [False, True])
def test_dedicated_agent_cli_pins_scoped_source_without_caller_agent_option(policy, capsys, dry_run):
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        rc = dispatch.agent_main([
            "--task", "summary", "--platform", "copilot",
            *(["--dry-run"] if dry_run else []),
        ])
    result = json.loads(capsys.readouterr().out)
    assert rc == 2 and result["status"] == "HOLD"
    assert result["execution_mode"] == "scoped_agent" and result["tool_grant"] == "read"
    assert result["hold_reason"] == "native_isolation_unavailable" and result["attempts"] == []
    live.assert_not_called()
    spawn.assert_not_called()



@pytest.mark.parametrize("grant,commands,code", [
    ("verify", ["make test"], False),
    ("write", [], False),
    ("read", [], True),
])
def test_t0_selection_cannot_smuggle_a_model_execution_grant(policy, grant, commands, code):
    executor = Mock()
    with patch.object(dispatch.subprocess, "run") as spawn:
        result = dispatch.dispatch_task(
            "Run fixed check", task_kind="test_run", platform="copilot", policy_path=policy,
            deterministic_cmd=["synthetic-check"], executor=executor, tool_grant=grant,
            allowed_commands=commands, allow_code_execution=code)
    assert result["status"] == "HOLD" and result["hold_reason"] == "tool_grant_isolation_unavailable"
    assert result["attempts"] == [] and result["total_cost_usd"] == 0
    executor.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("override_source", [False, True])
def test_dedicated_agent_module_is_guarded_in_a_real_cli_process(policy, override_source):
    argv = [sys.executable, "-B", "-m", "governance_tools.model_select_agent",
            "--task", "summary", "--platform", "copilot", "--dry-run"]
    if override_source:
        argv += ["--invocation-source", "operator"]
    done = subprocess.run(
        argv, cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1"),
        text=True, capture_output=True, timeout=20)
    assert done.returncode == 2
    if override_source:
        assert done.stdout == "" and "unrecognized arguments" in done.stderr
        return
    result = json.loads(done.stdout)
    assert done.stderr == "" and result["status"] == "HOLD"
    assert result["execution_mode"] == "scoped_agent" and result["tool_grant"] == "read"
    assert result["hold_reason"] == "native_isolation_unavailable"
    assert result["attempts"] == [] and result["executed"] is False and result["total_cost_usd"] == 0



@pytest.mark.parametrize("argument", ["policy_path", "cwd", "codex_sessions_root", "copilot_state_root"])
@pytest.mark.parametrize("value", [None, "synthetic-unread-path"])
def test_agent_wrapper_reserves_filesystem_arguments_by_presence(argument, value):
    with (patch.object(dispatch, "select_route") as select,
          patch.object(dispatch.Path, "read_text") as read,
          patch.object(dispatch.subprocess, "run") as spawn,
          pytest.raises(ValueError, match=argument)):
        dispatch.dispatch_agent_task("summary", platform="copilot", **{argument: value})
    select.assert_not_called()
    read.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("argument", ["policy_path", "cwd", "codex_sessions_root", "copilot_state_root"])
def test_direct_agent_source_rejects_nondefault_filesystem_inputs_before_reads(argument):
    with (patch.object(dispatch, "select_route") as select,
          patch.object(dispatch.Path, "read_text") as read,
          patch.object(dispatch.subprocess, "run") as spawn,
          pytest.raises(ValueError, match=argument)):
        dispatch.dispatch_task("summary", platform="copilot", invocation_source="agent",
                               **{argument: "synthetic-unread-path"})
    select.assert_not_called()
    read.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("option", ["--policy-path", "--cwd", "--codex-sessions-root", "--copilot-state-root", "--out"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_agent_cli_reserves_filesystem_options_before_routing_or_access(option, dry_run, capsys):
    with (patch.object(dispatch, "select_route") as select,
          patch.object(dispatch.Path, "read_text") as read,
          patch.object(dispatch.Path, "write_text") as write,
          patch.object(dispatch.subprocess, "run") as spawn):
        rc = dispatch.main([
            "--task", "summary", "--platform", "copilot", "--agent",
            *(["--dry-run"] if dry_run else []), option, "synthetic-unread-path",
        ])
    result = json.loads(capsys.readouterr().out)
    assert rc == 1 and result["status"] == "FAILED"
    select.assert_not_called()
    read.assert_not_called()
    write.assert_not_called()
    spawn.assert_not_called()


def test_agent_wrapper_routing_receives_only_the_builtin_policy():
    route = {"decision": "EXECUTE", "hold_reason": None, "effective_profile": "auto:balance",
             "platform": "copilot", "tier": "T1", "capability_limit": None}
    with (patch.object(dispatch, "select_route", return_value=route) as select,
          patch.object(dispatch.Path, "read_text") as read,
          patch.object(dispatch.subprocess, "run") as spawn):
        result = dispatch.dispatch_agent_task("summary", platform="copilot")
    assert select.call_args.kwargs["policy_path"] == dispatch.DEFAULT_POLICY_PATH
    assert result["status"] == "HOLD" and result["hold_reason"] == "native_isolation_unavailable"
    assert result["execution_mode"] == "scoped_agent" and result["tool_grant"] == "read"
    read.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("injected", [False, True])
def test_scoped_operator_read_t0_never_runs_arbitrary_operator_code(policy, injected):
    executor, acceptance = Mock(), Mock()
    with (patch.object(dispatch, "_live_executor") as live,
          patch.object(dispatch.subprocess, "run") as spawn):
        result = dispatch.dispatch_task(
            "Run fixed check", task_kind="test_run", platform="copilot", policy_path=policy,
            tool_grant="read", deterministic_cmd=["synthetic-check"],
            executor=executor if injected else None, acceptance_check=acceptance)
    assert result["status"] == "HOLD" and result["hold_reason"] == "scoped_t0_requires_operator"
    assert result["execution_mode"] == "scoped_operator" and result["attempts"] == []
    assert result["total_cost_usd"] == 0
    executor.assert_not_called()
    acceptance.assert_not_called()
    live.assert_not_called()
    spawn.assert_not_called()
