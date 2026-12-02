"""Owner-specified dispatch behavior, refusal boundaries and CLI integration.

Provider fixtures are fixed observations, not live probes. Missing telemetry is
intentionally tested separately from measured zero usage.
"""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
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


def observation(model="gpt-6-luna", *, rc=0, cost=0.25, duration=10):
    return {"rc": rc, "stdout": "answer", "stderr": "" if rc == 0 else "failed",
            "effective_model": model,
            "usage": {"input_tokens": 12, "output_tokens": 3, "cache_read_tokens": 4,
                      "reasoning_tokens": 2, "cost_usd": cost, "duration_ms": duration}}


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
        "hold_reason": None, "total_cost_usd": 0.25, "total_duration_ms": 10,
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
def test_live_model_executor_uses_selected_profile_safe_argv_and_stdin(policy, platform, kind, command, fixture):
    stdout = json.dumps(fixture) if platform == "claude" else "\n".join(json.dumps(e) for e in fixture)
    with patch.object(dispatch.subprocess, "run", return_value=subprocess.CompletedProcess(command, 0, stdout, "")) as run:
        with patch.object(dispatch.time, "perf_counter", side_effect=[10, 10.125]):
            result = dispatch.dispatch_task("summary; $(not shell text)", platform=platform, cwd=ROOT,
                                            task_kind=kind, policy_path=policy)
    run.assert_called_once_with(command, input="summary; $(not shell text)", cwd=str(ROOT), text=True,
                                encoding="utf-8", errors="replace", capture_output=True, shell=False)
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


@pytest.mark.parametrize("platform,kind", [("codex", "git_sha"), ("copilot", "summary"), ("antigravity", "summary")])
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
