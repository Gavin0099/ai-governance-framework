"""Owner-specified dispatch behavior, refusal boundaries and CLI integration.

Provider fixtures are fixed observations, not live probes. Missing telemetry is
intentionally tested separately from measured zero usage.
"""

import copy
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import shutil
import signal
import ssl
from pathlib import Path
import stat
import subprocess
import sys
import time
from threading import Thread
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


@pytest.fixture(autouse=True)
def model_clis(monkeypatch):
    # Executable discovery is isolated from the host; subprocess is mocked per test.
    monkeypatch.setenv("MODEL_SELECT_CLAUDE_BIN", "claude.cmd")
    monkeypatch.setenv("MODEL_SELECT_CODEX_BIN", "codex.cmd")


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


def capability_check(failures=None, reason="wrong answer"):
    """Acceptance callback whose rejections are R04 capability failures.

    The first ``failures`` attempts (all of them when None) exit 0 but are
    rejected on content, the only failure class that escalates.
    """
    def check(attempt):
        return (False, reason) if failures is None or check_mock.call_count <= failures else (True, "ok")
    check_mock = Mock(side_effect=check)
    return check_mock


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


def test_router_code_review_role_is_an_explicit_t2_kind():
    # A live run passed the router's role name; the description fallback matched "list" and chose T1.
    text = "List the findings for this patch"
    assert dispatch.classify_task_tier(text)[0] == "T1"
    assert dispatch.classify_task_tier(text, task_kind="code_review") == ("T2", "task_kind: code_review")
    assert dispatch.classify_task_tier(text, task_kind="Code-Review") == ("T2", "task_kind: code_review")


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


@pytest.mark.parametrize("text,tier", [
    ("修正 stats.py 的 bug，然後執行 pytest", "T2"), ("資安審查 auth.py 並跑 pytest", "T3"),
    ("fix 這個問題的根因", "T3"), ("查詢 ci status", "T0"),
    ("列出 git status", "T0"), ("跑 pytest，不要修改檔案", "T0"),
    ("執行 pytest，不修正任何東西", "T0"), ("不要修改測試，修正 bug 後跑 pytest", "T2"),
    ("執行 pytest", "T0"), ("git status", "T0"),
    ("分別修正登入與權限漏洞，然後執行測試", "T3"),
    ("檢查登入驗證是否有漏洞，再執行 pytest", "T3"),
    ("查詢 git status 中已修改的檔案", "T0"),
    ("分別修正 a.py 與 b.py，然後執行 pytest", "T2"),
])
def test_classify_chinese_tier_precedence(text, tier):
    assert dispatch.classify_task_tier(text)[0] == tier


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
    assert dispatch.classify_task_tier("opaque", task_kind="unknown") == ("T2", "conservative fallback: T2; unrecognized task_kind: unknown")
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
        "same_tier_retry_count": 0,
        "final_profile": "gpt-6-luna", "final_effort": "low", "final_effective_model": "gpt-6-luna",
        "model_verified": True, "hold_reason": None, "capability_limit": None, "total_cost_usd": 0.25, "total_duration_ms": 10,
        "execution_mode": "legacy_operator", "tool_grant": None, "allowed_commands": [],
        "attempts": [{"route": real_select("codex", "T1", policy_path=policy), **observation(),
                      "model_verified": True, "accepted": True, "acceptance_reason": None}],
    }
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize("kwargs,reason", [
    ({"available_profiles": []}, "no_authorized_profile_available"),
    ({"requested_profile": "missing", "strict_profile": True}, "required_profile_unavailable: missing"),
    ({"task_kind": "git_sha", "available_profiles": ["gpt-6-luna"]}, "t0_requires_deterministic"),
    ({"task_kind": "git_sha", "requested_profile": "gpt-6.1-terra"}, "t0_requires_deterministic"),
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
    assert result["total_cost_usd"] == 0.3 and result["total_duration_ms"] == 30
    assert [a["acceptance_reason"] for a in result["attempts"]] == ["source fidelity failure", "source checked"]
    assert [call.args[1] for call in executor.call_args_list] == ["summary", "summary"]
    assert acceptance.call_count == 2


def test_dispatch_nonzero_exit_without_signal_holds_unclassified_without_running_acceptance(policy):
    # R04: a nonzero exit without a recognized signal is "unknown", never capability evidence.
    executor = scripted(observation(rc=7), observation("gpt-6.1-terra"))
    acceptance = Mock(return_value=(True, "ok"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=executor, acceptance_check=acceptance)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert len(result["attempts"]) == executor.call_count == 1
    assert result["attempts"][0]["rc"] == 7
    assert result["attempts"][0]["acceptance_reason"] == "executor_exit: 7"
    assert result["attempts"][0]["failure_class"] == "unknown"
    assert result["escalation_count"] == 0 and result["final_profile"] == "gpt-6-luna"
    acceptance.assert_not_called()


@pytest.mark.parametrize("platform,profile,model", [
    ("codex", "gpt-6-luna", "gpt-6-luna"), ("claude", "haiku", "claude-haiku-4-5"),
])
@pytest.mark.parametrize("rc", [0, 7])
@pytest.mark.parametrize("limit", [0, 2])
def test_dispatch_strict_requested_profile_holds_after_failure(policy, platform, profile, model, rc, limit):
    result = observation(model, rc=rc)
    if platform == "codex":
        result["model_evidence"] = {"observed_efforts": ["low"]}
    executor = scripted(result)
    acceptance = Mock(return_value=(False, "rejected"))
    with patch.object(dispatch, "escalate_route", wraps=dispatch.escalate_route) as escalate:
        result = dispatch.dispatch_task("summary", platform=platform, policy_path=policy,
                                        requested_profile=profile, strict_profile=True,
                                        executor=executor, acceptance_check=acceptance, max_escalations=limit)
    # R04: a strict profile blocks escalation on a capability failure (rc == 0, rejected);
    # an unrecognized nonzero exit HOLDs with its own reason.
    expected = "strict_profile_escalation_blocked" if rc == 0 else "unclassified_failure"
    assert result["status"] == "HOLD" and result["hold_reason"] == expected
    assert result["executed"] is True and len(result["attempts"]) == executor.call_count == 1
    assert result["escalation_count"] == 0 and result["escalated"] is False
    assert result["final_tier"] == "T1" and result["final_profile"] == profile
    assert result["attempts"][0]["accepted"] is False
    assert acceptance.call_count == (1 if rc == 0 else 0)
    escalate.assert_not_called()


@pytest.mark.parametrize("kwargs", [{"requested_profile": "gpt-6-luna"}, {"strict_profile": True}])
def test_dispatch_escalation_remains_available_without_strict_explicit_request(policy, kwargs):
    executor = scripted(observation(), observation("gpt-6.1-terra"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=executor,
                                    acceptance_check=capability_check(1), **kwargs)
    assert result["status"] == "COMPLETED" and executor.call_count == 2
    assert result["escalation_count"] == 1 and result["final_profile"] == "gpt-6.1-terra"


@pytest.mark.parametrize("limit,expected_status,count", [
    (0, "FAILED", 1), (1, "FAILED", 2), (2, "FAILED", 3), (3, "HOLD", 3), (8, "HOLD", 3)])
def test_dispatch_escalation_cap_and_no_stronger_profile(policy, limit, expected_status, count):
    executor = scripted(observation(), observation("gpt-6.1-terra"), observation("gpt-6.2-sol"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=executor, acceptance_check=capability_check(), max_escalations=limit)
    assert result["status"] == expected_status and executor.call_count == count
    assert len(result["attempts"]) == count and result["escalation_count"] == count - 1
    if expected_status == "HOLD":
        assert result["hold_reason"] == "escalation_tier_limit"
        assert result["final_tier"] == "T3" and result["final_profile"] == "gpt-6.2-sol"
    else:
        assert result["hold_reason"] is None


@pytest.mark.parametrize("kind,profile", [("git_sha", "deterministic"), ("security", "gpt-6.1-terra")])
def test_dispatch_terminal_tiers_hold_after_failure_without_reexecution(policy, kind, profile):
    executor = scripted(observation(profile))
    result = dispatch.dispatch_task("operation", task_kind=kind, platform="codex", policy_path=policy, executor=executor,
                                    acceptance_check=capability_check())
    assert result["status"] == "HOLD" and result["hold_reason"] == "escalation_tier_limit"
    assert len(result["attempts"]) == 1 and executor.call_count == 1
    assert result["escalation_count"] == 0 and result["escalated"] is False


def test_dispatch_higher_initial_fallback_is_not_repeated_as_an_escalation(policy):
    executor = scripted(observation("claude-sonnet-5"))
    result = dispatch.dispatch_task("summary", platform="claude", available_profiles=["sonnet"],
                                    policy_path=policy, executor=executor, acceptance_check=capability_check())
    assert result["status"] == "HOLD" and result["escalation_count"] == 0
    assert result["attempts"][0]["failure_class"] == "capability"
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
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "unclassified_failure"
    assert audit["executed"] is True
    assert audit["attempts"][0]["rc"] == 1 and "ValueError" in audit["attempts"][0]["stderr"]
    assert audit["model_verified"] is False and audit["total_cost_usd"] is None
    json.dumps(audit, allow_nan=False)


def test_dispatch_executor_exception_is_recorded_then_holds_as_missing_dependency(policy):
    executor = Mock(side_effect=[FileNotFoundError("CLI missing"), observation("gpt-6.1-terra")])
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "environment_dependency_missing"
    assert len(result["attempts"]) == executor.call_count == 1 and result["escalation_count"] == 0
    assert "CLI missing" in result["attempts"][0]["stderr"]
    assert result["total_cost_usd"] is None and result["total_duration_ms"] is None


@pytest.mark.parametrize("verdict", [None, True, (True,), (1, "ok"), (False, 0), [False, "no"]])
def test_dispatch_bad_acceptance_result_is_rejected_and_audited(policy, verdict):
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                    executor=scripted(observation()), acceptance_check=lambda a: verdict, max_escalations=0)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert result["attempts"][0]["acceptance_reason"].startswith("acceptance_check_error:")


def test_dispatch_acceptance_exception_holds_and_callbacks_cannot_mutate_audit(policy):
    def execute(route, task, **kwargs):
        route["effective_profile"] = "untrusted mutation"
        return observation()

    calls = []

    def reject(attempt):
        attempt["route"]["effective_profile"] = "untrusted mutation"
        attempt["usage"]["cost_usd"] = 999
        calls.append(attempt)
        if len(calls) == 1:
            return False, "wrong answer"  # capability failure: escalates
        raise RuntimeError("check failed")  # acceptance_check_error: unknown, HOLD

    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=execute,
                                    acceptance_check=reject, max_escalations=1)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert result["escalation_count"] == 1 and len(result["attempts"]) == 2
    assert result["attempts"][0]["route"]["effective_profile"] == "gpt-6-luna"
    assert result["attempts"][1]["route"]["effective_profile"] == "gpt-6.1-terra"
    assert result["total_cost_usd"] == 0.5
    assert "RuntimeError: check failed" in result["attempts"][1]["acceptance_reason"]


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


@pytest.mark.parametrize("mismatch", [False, True])
def test_claude_model_usage_reconciles_each_field_without_double_counting(mismatch):
    event = {
        "type": "result",
        "usage": {"input_tokens": 30, "output_tokens": 7, "cache_read_input_tokens": 5,
                  "cache_creation_input_tokens": 6},
        "total_cost_usd": 0.3,
        "modelUsage": {
            "model-a": {"inputTokens": 10, "outputTokens": 2, "cacheReadInputTokens": 1,
                        "cacheCreationInputTokens": 2, "costUSD": 0.1},
            "model-b": {"inputTokens": 20, "outputTokens": 5, "cacheReadInputTokens": 4,
                        "cacheCreationInputTokens": 4, "costUSD": 0.2},
        },
    }
    if mismatch:
        event["modelUsage"]["model-b"].update(inputTokens=21, outputTokens=6, cacheReadInputTokens=5,
                                             cacheCreationInputTokens=5, costUSD=0.21)
    _, usage = dispatch._observations({"stdout": json.dumps(event)})
    assert [usage[key] for key in ("input_tokens", "output_tokens", "cache_read_tokens",
                                   "cache_write_tokens", "cost_usd")] == (
        [None, None, None, None, None] if mismatch else [30, 7, 5, 6, 0.3])


@pytest.mark.parametrize("location", ["same_source", "different_sources"])
@pytest.mark.parametrize("conflict", [False, True])
def test_usage_aliases_reconcile_within_and_between_sources(location, conflict):
    event = {"type": "result", "usage": {"cache_read_tokens": 4, "cost_usd": 0.1}}
    other = event["usage"] if location == "same_source" else event
    other.update(cache_read_input_tokens=5 if conflict else 4, total_cost_usd=0.2 if conflict else 0.1)
    _, usage = dispatch._observations({"stdout": json.dumps(event)})
    assert usage["cache_read_tokens"] == (None if conflict else 4)
    assert usage["cost_usd"] == (None if conflict else 0.1)


def test_claude_partial_model_usage_stays_unknown_and_complete_model_only_is_used():
    event = {"type": "result", "usage": {"input_tokens": 30}, "modelUsage": {
        "model-a": {"inputTokens": 10, "outputTokens": 2},
        "model-b": {"outputTokens": 5},
    }}
    _, usage = dispatch._observations({"stdout": json.dumps(event)})
    assert usage["input_tokens"] is None
    assert usage["output_tokens"] == 7
    assert usage["cost_usd"] is None


def test_invalid_alias_and_missing_turn_do_not_become_zero():
    events = [{"type": "turn.completed", "usage": {"input_tokens": None}, "input_tokens": 3},
              {"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 0}}]
    _, usage = dispatch._observations({"stdout": json.dumps(events)})
    assert usage["input_tokens"] is None
    assert usage["output_tokens"] is None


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
    ([{"effective_model": "gpt-6-luna", "model": "gpt-6.1-terra"}], {}),
    ([{"effective_model": "gpt-6.1-terra", "model": "gpt-6-luna"}], {}),
    ([{"model": "gpt-6-luna"}, {"effective_model": "gpt-6.1-terra"}], {}),
    ([{"effective_model": "gpt-6-luna", "modelUsage": {"gpt-6.1-terra": {}}}], {}),
    ([{"model": "gpt-6.1-terra"}], {"effective_model": "gpt-6-luna"}),
    ([{"effective_model": "gpt-6-luna"}], {"model": "gpt-6.1-terra"}),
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
    executor = scripted({"rc": 0, "stdout": json.dumps(events)}, observation("gpt-6.1-terra"))
    result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=executor,
                                    acceptance_check=capability_check(1))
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
    # The normalized cost covers one turn while the event stream covers two.
    assert result["total_cost_usd"] is None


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
                                    executor=scripted(observation(cost=None), observation("gpt-6.1-terra", cost=0.4)),
                                    acceptance_check=capability_check(1))
    assert result["status"] == "COMPLETED" and result["total_cost_usd"] is None
    assert result["attempts"][1]["usage"]["cost_usd"] == 0.4


def test_repeated_injected_observations_produce_identical_audits(policy):
    first = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=scripted(observation()))
    second = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, executor=scripted(observation()))
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


@pytest.mark.parametrize("platform,kind,command,fixture", [
    ("claude", "summary", ["claude.cmd", "-p", "--model", "haiku", "--output-format", "json"], CLAUDE),
    ("codex", "summary", ["codex.cmd", "exec", "-m", "gpt-6-luna", "-c", "model_reasoning_effort=low",
                          # Memories, plugins/skills and apps add ~14k input tokens to every model
                          # call of a dispatched read-only worker and are never needed there.
                          "-c", "agents.enabled=false", "--disable", "multi_agent", "--disable", "memories",
                          "--disable", "plugins", "--disable", "apps",
                          "-C", str(ROOT), "-s", "read-only", "--json", "-"], CODEX),
])
def test_live_model_executor_uses_selected_profile_safe_argv_and_stdin(policy, tmp_path, platform, kind, command, fixture):
    stdout = json.dumps(fixture) if platform == "claude" else "\n".join(json.dumps(e) for e in fixture)
    sessions = tmp_path / "sessions"
    if platform == "codex":
        write_jsonl(sessions / "2026/12/02/rollout-fixed-fixed.jsonl",
                    [{"type": "turn_context", "payload": {"model": "gpt-6-luna"}}])
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess(command, 0, stdout, "")) as run:
        with patch.object(dispatch.time, "perf_counter", side_effect=[10, 10.125]):
            result = dispatch.dispatch_task("summary; $(not shell text)", platform=platform, cwd=ROOT,
                                            task_kind=kind, policy_path=policy, codex_sessions_root=sessions)
    run.assert_called_once_with(command, input="summary; $(not shell text)", cwd=str(ROOT),
                                timeout=dispatch.DEFAULT_TIMEOUT_SECONDS)
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["total_duration_ms"] == (1234 if platform == "claude" else 125)


def test_t0_builtin_runs_only_exact_deterministic_command_and_treats_output_as_data(policy):
    command = ["git", "rev-parse", "HEAD"]
    stdout = '{"model":"untrusted-output","usage":{"cost_usd":999}}'
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess(command, 0, stdout, "")) as run:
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
def test_missing_deterministic_command_or_unsupported_executor_fails_without_process(policy, platform, kind, monkeypatch):
    monkeypatch.delenv("MODEL_SELECT_AGY_BIN", raising=False)
    monkeypatch.setattr(dispatch.shutil, "which", lambda name: None)
    with patch.object(dispatch, "_run_native_command") as run:
        result = dispatch.dispatch_task("operation", task_kind=kind, platform=platform, policy_path=policy, max_escalations=0)
    # A deterministic T0 failure keeps the product verdict; a model route HOLDs unclassified.
    expected = ("FAILED", None) if kind == "git_sha" else ("HOLD", "unclassified_failure")
    assert (result["status"], result["hold_reason"]) == expected and result["attempts"][0]["rc"] == 1
    run.assert_not_called()


def test_native_spawn_failure_is_audited_and_capped(policy):
    with patch.object(dispatch, "_run_native_command", side_effect=FileNotFoundError("missing CLI")) as run:
        result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy, max_escalations=0)
    # R04: a missing CLI is a dependency failure: HOLD at once, no re-ask, no escalation.
    assert result["status"] == "HOLD" and run.call_count == 1
    assert result["hold_reason"] == "environment_dependency_missing" and result["escalation_count"] == 0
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
    (["--available-profiles", "gpt-6.1-terra"], "DRY_RUN", 0),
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
                            "--available-profiles", "opus", "--requested-profile", "opus", "--strict-profile"])
    assert rc == 0
    execute.assert_not_called()
    attempt.assert_not_called()
    audit = json.loads(capsys.readouterr().out)
    assert audit["status"] == "DRY_RUN" and audit["initial_tier"] == "T3" and audit["final_profile"] == "opus"
    assert json.loads(out.read_text(encoding="utf-8")) == audit


@pytest.mark.parametrize("extra", [[], ["--dry-run"]])
def test_operator_rejects_empty_t0_command_before_any_attempt(extra, capsys):
    with patch.object(dispatch, "_attempt") as attempt, patch.object(dispatch, "_live_executor") as live:
        rc = dispatch.main(["--task", "git sha", "--platform", "codex", *extra, "--deterministic-cmd"])
    result = json.loads(capsys.readouterr().out)
    assert rc == 1 and result["status"] == "FAILED"
    assert "deterministic_cmd" in result["error"]
    attempt.assert_not_called()
    live.assert_not_called()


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
    with patch.object(dispatch, "_run_native_command") as run:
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
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess([], 0, stdout, "")) as run:
        result = dispatch.dispatch_task("summary", platform="codex", policy_path=policy,
                                        codex_sessions_root=sessions, max_escalations=0, **kwargs)
    assert run.call_count == 1
    return result


@pytest.mark.parametrize(
    ("efforts", "expected_status", "observed", "error"),
    [
        (["low"], "COMPLETED", ["low"], None),
        (["max"], "HOLD", ["max"], "codex_effort_mismatch"),
        (["low", "max"], "HOLD", ["low", "max"], "codex_effort_conflicting"),
        ([], "COMPLETED", [], None),
        ([False], "HOLD", None, "codex_effort_metadata_malformed"),
    ],
)
def test_codex_checks_native_turn_effort(policy, tmp_path, efforts, expected_status, observed, error):
    sessions = tmp_path / "sessions"
    contexts = [{"model": "gpt-6-luna", "effort": effort} for effort in efforts]
    if not contexts:
        # Older rollouts can verify the model without reporting applied effort.
        contexts = [{"model": "gpt-6-luna"}]
    write_jsonl(sessions / "01/rollout-2026-thread-1.jsonl", [
        {"type": "turn_context", "payload": ctx} for ctx in contexts
    ])

    audit = live_codex(policy, sessions)
    assert audit["status"] == expected_status
    assert audit["final_effort"] == "low"
    attempt = audit["attempts"][0]
    if observed is not None:
        assert attempt["model_evidence"]["observed_efforts"] == observed
    if error:
        assert error in attempt["telemetry_error"]
        assert not audit["model_verified"]
    else:
        assert audit["model_verified"]


@pytest.mark.parametrize(("effort", "hold"), [
    ("medium", None), ("xhigh", "codex_effort_mismatch"), (None, "codex_effort_missing"),
])
def test_strict_codex_requires_observed_medium_effort(policy, tmp_path, effort, hold):
    sessions = tmp_path / "sessions"
    context = {"model": "gpt-6.1-terra"}
    if effort is not None:
        context["effort"] = effort
    write_jsonl(sessions / "rollout-2026-thread-1.jsonl", [
        {"type": "turn_context", "payload": context},
    ])
    acceptance = Mock(return_value=(True, None))
    audit = live_codex(policy, sessions, task_kind="implement", requested_profile="gpt-6.1-terra",
                       strict_profile=True, acceptance_check=acceptance)

    assert audit["final_effort"] == "medium"
    assert audit["status"] == ("COMPLETED" if hold is None else "HOLD")
    assert audit["hold_reason"] == hold
    assert audit["model_verified"] is (hold is None)
    assert acceptance.call_count == int(hold is None)
    assert audit["same_tier_retry_count"] == 0


@pytest.mark.parametrize(("profile", "strict", "selected_effort", "observed_effort", "hold"), [
    ("sol-medium", True, "medium", "medium", None),
    ("sol-medium", True, "medium", "xhigh", "codex_effort_mismatch"),
    ("sol-medium", True, "medium", None, "codex_effort_missing"),
    ("sol-medium", False, "medium", None, "codex_effort_missing"),
    ("gpt-6.2-sol", True, "xhigh", "medium", "codex_effort_mismatch"),
])
def test_codex_sol_dispatch_requires_selected_effort(
    policy, tmp_path, profile, strict, selected_effort, observed_effort, hold,
):
    model = "gpt-6.2-sol"
    sessions = tmp_path / "sessions"
    context = {"model": model}
    if observed_effort is not None:
        context["effort"] = observed_effort
    write_jsonl(sessions / "rollout-2026-thread-1.jsonl", [
        {"type": "turn_context", "payload": context},
    ])
    acceptance = Mock(return_value=(True, None))
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess(
        [], 0, codex_stdout(model=model), "",
    )) as run:
        audit = dispatch.dispatch_task(
            "implementation", platform="codex", task_kind="implement", policy_path=policy,
            codex_sessions_root=sessions, requested_profile=profile, strict_profile=strict,
            acceptance_check=acceptance,
        )

    assert (audit["final_profile"], audit["final_effort"]) == (model, selected_effort)
    assert audit["status"] == ("COMPLETED" if hold is None else "HOLD")
    assert audit["hold_reason"] == hold
    assert audit["model_verified"] is (hold is None)
    assert acceptance.call_count == int(hold is None)
    assert audit["escalation_count"] == audit["same_tier_retry_count"] == 0
    assert audit["attempts"][0]["model_evidence"]["observed_efforts"] == (
        [] if observed_effort is None else [observed_effort]
    )
    assert run.call_count == 1
    assert run.call_args.args[0][2:6] == ["-m", model, "-c", f"model_reasoning_effort={selected_effort}"]


def test_known_codex_effort_mismatch_stops_transient_retry(policy, tmp_path):
    sessions = tmp_path / "sessions"
    write_jsonl(sessions / "rollout-2026-thread-1.jsonl", [
        {"type": "turn_context", "payload": {"model": "gpt-6-luna", "effort": "max"}}
    ])
    native = subprocess.CompletedProcess([], 1, codex_stdout(), "HTTP 503")
    with patch.object(dispatch, "_run_native_command", return_value=native) as run:
        audit = dispatch.dispatch_task(
            "summary", platform="codex", policy_path=policy, codex_sessions_root=sessions,
            max_escalations=0,
        )
    assert run.call_count == 1
    assert audit["status"] == "HOLD"
    assert audit["hold_reason"] == "codex_effort_mismatch"
    assert audit["same_tier_retry_count"] == 0
    assert audit["attempts"][0]["usage"]["input_tokens"] == CODEX[-1]["usage"]["input_tokens"]


def test_codex_subagent_activity_holds_because_its_usage_is_outside_the_audit(policy, tmp_path):
    # A dispatched Codex run that starts its own sub-agents spends tokens in other
    # threads; that usage never reaches this audit, so the run cannot be accepted.
    sessions = tmp_path / "sessions"
    write_jsonl(sessions / "01/rollout-2026-thread-1.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-6-luna"}}])
    collab = {"type": "item.completed", "item": {
        "id": "item_4", "type": "collab_tool_call", "tool": "wait", "sender_thread_id": "thread-1",
        "receiver_thread_ids": [], "status": "completed"}}
    events = [{"type": "thread.started", "thread_id": "thread-1"}, collab, CODEX[-1]]
    result = live_codex(policy, sessions, stdout="\n".join(json.dumps(event) for event in events))
    assert result["status"] == "HOLD" and result["hold_reason"] == "codex_subagent_usage_unattributed"
    assert "codex_subagent_usage_unattributed" in result["attempts"][0]["telemetry_error"]
    assert result["attempts"][0]["usage"]["input_tokens"] == 120


def test_codex_subagent_activity_still_holds_among_non_json_output_lines(policy, tmp_path):
    sessions = tmp_path / "sessions"
    write_jsonl(sessions / "01/rollout-2026-thread-1.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-6-luna"}}])
    collab = {"type": "item.started", "item": {"id": "item_4", "type": "collab_tool_call", "tool": "spawn_agent"}}
    lines = [json.dumps({"type": "thread.started", "thread_id": "thread-1"}), "not json {",
             json.dumps(collab), "", json.dumps(CODEX[-1])]
    result = live_codex(policy, sessions, stdout="\n".join(lines))
    assert result["status"] == "HOLD" and result["hold_reason"] == "codex_subagent_usage_unattributed"


def test_codex_output_without_subagent_activity_is_not_held(policy, tmp_path):
    sessions = tmp_path / "sessions"
    write_jsonl(sessions / "01/rollout-2026-thread-1.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-6-luna"}}])
    message = {"type": "item.completed", "item": {"type": "agent_message", "text": "collab_tool_call"}}
    events = [{"type": "thread.started", "thread_id": "thread-1"}, message, CODEX[-1]]
    result = live_codex(policy, sessions, stdout="\n".join(json.dumps(event) for event in events))
    assert result["status"] == "COMPLETED" and "telemetry_error" not in result["attempts"][0]


def test_codex_subagent_hold_is_not_hidden_by_a_model_evidence_failure(policy, tmp_path):
    sessions = tmp_path / "sessions"
    write_jsonl(sessions / "01/rollout-2026-thread-1.jsonl",
                [{"type": "turn_context", "payload": {"model": "unexpected-model"}}])
    collab = {"type": "item.completed", "item": {"id": "item_4", "type": "collab_tool_call", "tool": "wait"}}
    events = [{"type": "thread.started", "thread_id": "thread-1"}, collab, CODEX[-1]]
    result = live_codex(policy, sessions, stdout="\n".join(json.dumps(event) for event in events))
    error = result["attempts"][0]["telemetry_error"]
    assert result["status"] == "HOLD" and result["hold_reason"] == "codex_subagent_usage_unattributed"
    assert "codex_profile_mismatch" in error or "codex_model_missing_or_conflicting" in error
    assert result["attempts"][0]["usage"]["input_tokens"] == 120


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
    write_jsonl(outside / "nested/rollout-bad-thread-1.jsonl", [{"model": "gpt-6.1-terra"}])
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
    write_jsonl(redirect / "nested/rollout-bad-thread-1.jsonl", [{"model": "gpt-6.1-terra"}])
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
    ([{"payload": {"model": "gpt-6-luna"}, "model": "gpt-6.1-terra"}], None),
    ([{"payload": {"model": "gpt-6-luna"}}, {"payload": {"model": "gpt-6.1-terra"}}], None),
    ([{"model": "gpt-6-luna"}], "gpt-6.1-terra"),
    ([{"payload": {"model": "gpt-6.1-terra"}}], None),
    ([{"type": "session_meta", "payload": {"id": "other", "model": "gpt-6-luna"}}], None),
    ([{"type": "turn_context", "payload": {}}], "gpt-6-luna"),
])
def test_codex_missing_conflicting_or_wrong_profile_native_evidence_rejects_success(policy, tmp_path, events, stdout_model):
    write_jsonl(tmp_path / "rollout-fixed-thread-1.jsonl", events)
    acceptance = Mock(return_value=(True, "cannot override identity failure"))
    result = live_codex(policy, tmp_path, codex_stdout(model=stdout_model), acceptance_check=acceptance)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and result["model_verified"] is False
    assert result["attempts"][0]["accepted"] is False
    assert result["attempts"][0]["acceptance_reason"].startswith("telemetry_verification_failed:")
    assert result["attempts"][0]["usage"]["input_tokens"] == 120
    acceptance.assert_not_called()


def test_codex_conflict_across_matching_files_cannot_be_hidden_by_stdout(policy, tmp_path):
    write_jsonl(tmp_path / "a/rollout-a-thread-1.jsonl", [{"model": "gpt-6-luna"}])
    write_jsonl(tmp_path / "b/rollout-b-thread-1.jsonl", [{"model": "gpt-6.1-terra"}])
    result = live_codex(policy, tmp_path, codex_stdout(model="gpt-6-luna"))
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and result["final_effective_model"] is None
    assert result["attempts"][0]["model_evidence"]["observed_models"] == ["gpt-6-luna", "gpt-6.1-terra"]


@pytest.mark.parametrize("content", [None, "", "{bad json}\n", '{"model":"gpt-6-luna"}\n{truncated',
    '{"model":"gpt-6.1-terra","model":"gpt-6-luna"}\n',
    '{"model":"gpt-6-luna","payload":{"model":null}}\n', "[]\n", "null\n", "42\n"])
def test_codex_missing_empty_or_malformed_rollout_fails_closed(policy, tmp_path, content):
    if content is not None:
        (tmp_path / "rollout-fixed-thread-1.jsonl").write_text(content, encoding="utf-8")
    result = live_codex(policy, tmp_path, codex_stdout(model="gpt-6-luna"))
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and not result["model_verified"]
    assert result["attempts"][0]["rc"] == 0


@pytest.mark.parametrize("sid", [None, "", "../outside", "a/b", "a\\b", "*", "?", "a" * 129, 7])
def test_codex_invalid_thread_id_never_selects_rollout(policy, tmp_path, sid):
    with patch.object(dispatch.os, "scandir") as lookup:
        result = live_codex(policy, tmp_path, codex_stdout(sid))
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and not result["model_verified"]
    lookup.assert_not_called()


@pytest.mark.parametrize("started", [[], [{"type": "thread.started"}],
    [{"type": "thread.started", "thread_id": "a"}, {"type": "thread.started", "thread_id": "b"}],
    [{"type": "thread.started", "thread_id": "a"}, {"type": "thread.started", "thread_id": "a"}],
])
def test_codex_missing_or_ambiguous_thread_binding_is_not_replaced_by_latest_rollout(policy, tmp_path, started):
    write_jsonl(tmp_path / "rollout-fixed-a.jsonl", [{"model": "gpt-6-luna"}])
    result = live_codex(policy, tmp_path, "\n".join(json.dumps(event) for event in started))
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and not result["model_verified"]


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


@pytest.mark.parametrize("level", ["standard", "high", "max"])
def test_fusion_explicit_tier_preserves_cli_and_bound_model(policy, tmp_path, native_copilot, level):
    state = tmp_path / "state"
    profile = f"fusion:{level}"

    def run(command, **kwargs):
        assert command[7:] == ["--model", "fusion", "--fusion-tier", level]
        assert kwargs["env"]["AI_GOVERNANCE_COPILOT_ROUTED"] == "1"
        events = copilot_events(tmp_path, selected="fusion", tier=None)
        events[0]["data"]["fusionTier"] = level
        copilot_state(state, tmp_path, events=events)
        return subprocess.CompletedProcess(command, 0, "", "")

    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), \
            patch.object(dispatch, "_run_native_command", side_effect=run) as execute:
        result = dispatch.dispatch_task(
            "fix the parser", platform="copilot", cwd=tmp_path, policy_path=policy,
            requested_profile=profile, strict_profile=True, available_profiles=[profile],
            copilot_state_root=state)
    execute.assert_called_once()
    assert result["status"] == "COMPLETED" and result["model_verified"]
    assert result["final_profile"] == profile and result["final_effective_model"] == COPILOT_MODEL
    assert result["attempts"][0]["model_evidence"]["fusion_tier"] == level


@pytest.mark.parametrize("profile,available,mode", [
    ("fusion", ["fusion"], "full"),
    ("fusion:fast", ["fusion:fast"], "full"),
    ("fusion:High", ["fusion:High"], "full"),
    ("fusion:high", None, "full"),
    ("fusion:max", ["fusion:standard"], "full"),
    ("fusion:standard", ["fusion:standard", "auto:balance"], "auto_only"),
])
def test_fusion_request_does_not_fall_back_or_launch(policy, profile, available, mode):
    execute = Mock()
    result = dispatch.dispatch_task(
        "summarize this document", platform="copilot", policy_path=policy,
        requested_profile=profile, available_profiles=available, account_mode=mode, executor=execute)
    assert result["status"] == "HOLD" and not result["executed"]
    execute.assert_not_called()


@pytest.mark.parametrize("case", ["missing", "wrong", "auto", "mixed", "marker", "no_usage", "stdout"])
def test_fusion_incomplete_or_conflicting_native_evidence_holds_once(
        policy, tmp_path, native_copilot, case):
    state = tmp_path / "state"
    events = copilot_events(tmp_path, selected="fusion", tier=None)
    if case not in ("missing", "stdout"):
        events[0]["data"]["fusionTier"] = "max" if case == "wrong" else "high"
    if case == "auto":
        events[0]["data"]["autoTier"] = "intelligence"
    if case == "mixed":
        events.insert(1, {"type": "session.model_change", "data": {"newModel": "auto"}})
    if case == "marker":
        events[1]["data"]["responseModel"] = "fusion"
    if case == "no_usage":
        del events[2:]

    def run(command, **kwargs):
        copilot_state(state, tmp_path, events=events)
        return subprocess.CompletedProcess(command, 0, '{"fusionTier":"high","model":"test"}', "timeout")

    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), \
            patch.object(dispatch, "_run_native_command", side_effect=run) as execute:
        result = dispatch.dispatch_task(
            "fix the parser", platform="copilot", cwd=tmp_path, policy_path=policy,
            requested_profile="fusion:high", available_profiles=["fusion:high"],
            copilot_state_root=state)
    execute.assert_called_once()
    assert result["status"] == "HOLD" and not result["model_verified"]
    assert result["same_tier_retry_count"] == result["escalation_count"] == 0


@pytest.mark.parametrize("host", ["nt", "posix"])
@pytest.mark.parametrize("profile,model,tier,effort", [
    ("auto:balance", COPILOT_MODEL, "balance", None),
    ("auto:intelligence", "gpt-6-luna", "intelligence", None),
    ("gpt-6-luna", "gpt-6-luna", None, None),
    ("claude-haiku-5.5", "claude-haiku-5.5", None, "medium"),
])
def test_builtin_copilot_routes_argv_and_binds_exact_native_cli_usage(
        policy, tmp_path, native_copilot, host, profile, model, tier, effort):
    state = tmp_path / "state"
    task = "summary&ver|echo pwned %PATH%"
    def run(command, **kwargs):
        assert command[:5] == [str(native_copilot), "--session-id", COPILOT_SID, "--output-format", "json"]
        assert command[5:7] == ["-p", task] and kwargs["input"] is None
        assert kwargs["cwd"] == str(tmp_path)
        assert kwargs["env"]["AI_GOVERNANCE_COPILOT_ROUTED"] == "1"
        assert command[7:] == (["--model", "auto", "--auto-tier", tier] if tier else
                               ["--model", model] + (["--reasoning-effort", effort] if effort else []))
        copilot_state(state, tmp_path, events=copilot_events(tmp_path, selected="auto" if tier else model,
                                                          response=model, tier=tier))
        # Incidental stdout cannot supply a model or tokens for native Copilot.
        return subprocess.CompletedProcess(command, 0, json.dumps({"model": "untrusted", "usage": {"cost_usd": 99}}), "")
    with patch.object(dispatch, "os", SimpleNamespace(name=host, environ={})), \
            patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), \
            patch.object(dispatch, "_run_native_command", side_effect=run):
        result = dispatch.dispatch_task(task, platform="copilot", cwd=tmp_path, task_kind="summary", policy_path=policy,
                                        requested_profile=profile, available_profiles=[profile], strict_profile=True,
                                        copilot_state_root=state, account_mode="auto_only" if tier else "full")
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
    with patch.object(dispatch, "os", SimpleNamespace(name="nt", environ={})), \
            patch.object(dispatch.shutil, "which", side_effect=which) as lookup, \
            patch.object(dispatch, "_run_native_command") as run:
        result = dispatch.dispatch_task("summary&ver|echo pwned %PATH%", platform="copilot",
                                        task_kind="summary", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=tmp_path / "state", max_escalations=0)
    run.assert_not_called()
    # The native name is looked up first; the shim lookup may follow, but a
    # wrapper without the npm native package is never executed.
    assert lookup.call_args_list[0].args == ("copilot.exe",)
    assert all(call.args[0] in ("copilot.exe", "copilot.cmd") for call in lookup.call_args_list)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and not result["model_verified"]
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
    with patch.object(dispatch, "os", SimpleNamespace(name="nt", environ={})), \
            patch.object(dispatch.platform, "machine", return_value=machine), \
            patch.object(dispatch.shutil, "which", side_effect=which), \
            patch.object(dispatch, "_run_native_command", return_value=failed) as run:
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
    assert str(shim) not in command
    assert command[5:7] == ["-p", "summary&ver|echo pwned %PATH%"]
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and result["attempts"][0]["rc"] == 1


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
    with patch.object(dispatch, "os", SimpleNamespace(name="posix", environ={})), \
            patch.object(dispatch.shutil, "which", side_effect=which), \
            patch.object(dispatch, "_run_native_command") as run:
        result = dispatch.dispatch_task("summary", platform="copilot", task_kind="summary", cwd=tmp_path,
                                        policy_path=policy, copilot_state_root=tmp_path / "state",
                                        max_escalations=0)
    run.assert_not_called()
    assert lookups == ["copilot"]
    assert "copilot_native_executable_required" in result["attempts"][0]["stderr"]


def test_builtin_copilot_never_resumes_an_existing_generated_id(policy, tmp_path):
    copilot_state(tmp_path, tmp_path)
    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), patch.object(dispatch, "_run_native_command") as run:
        result = dispatch.dispatch_task("summary", platform="copilot", policy_path=policy,
                                        copilot_state_root=tmp_path, max_escalations=0)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and "already_exists" in result["attempts"][0]["stderr"]
    run.assert_not_called()


@pytest.mark.parametrize("client,create", [("vscode-agent-host", True), ("unknown", True), ("github/cli", False)])
def test_builtin_copilot_rejects_wrong_surface_or_missing_native_session(policy, tmp_path, native_copilot, client, create):
    def run(command, **kwargs):
        if create:
            copilot_state(tmp_path / "state", tmp_path, client=client)
        return subprocess.CompletedProcess(command, 0, "answer", "")
    acceptance = Mock(return_value=(True, "cannot override binding"))
    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), patch.object(dispatch, "_run_native_command", side_effect=run):
        result = dispatch.dispatch_task("summary", platform="copilot", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=tmp_path / "state", max_escalations=0, acceptance_check=acceptance)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and not result["model_verified"]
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
    key = next(key for key, alias in dispatch._COPILOT_TOKENS.items() if alias == field)
    assert result["usage"][key] is None
    assert result["verified"] is (bad == "missing")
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


@pytest.mark.parametrize("kind,profile", [("git_sha", "deterministic"), ("summary", "gemini-4-hydrogen-low"), ("implement", "gemini-4-hydrogen-medium"), ("security", "gemini-4-hydrogen-xhigh")])
def test_antigravity_dispatch_native_tiers_with_observed_models(policy, kind, profile):
    result = dispatch.dispatch_task("operation", platform="antigravity", task_kind=kind, policy_path=policy,
                                    executor=scripted(observation(profile)))
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["final_profile"] == result["final_effective_model"] == profile


def test_antigravity_dispatch_escalates_through_each_native_profile(policy):
    executor = scripted(observation("gemini-4-hydrogen-low"), observation("gemini-4-hydrogen-medium"), observation("gemini-4-hydrogen-xhigh"))
    result = dispatch.dispatch_task("summary", platform="antigravity", policy_path=policy, executor=executor,
                                    acceptance_check=capability_check(2))
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["escalation_count"] == 2 and result["final_tier"] == "T3"
    assert [a["route"]["effective_profile"] for a in result["attempts"]] == ["gemini-4-hydrogen-low", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"]


@pytest.mark.parametrize("profile", ["gemini-4-hydrogen-low", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"])
def test_antigravity_strict_failure_holds_without_substitution(policy, profile):
    executor = scripted(observation(profile))
    result = dispatch.dispatch_task("summary", platform="antigravity", policy_path=policy, requested_profile=profile,
                                    strict_profile=True, executor=executor, acceptance_check=capability_check())
    assert result["status"] == "HOLD" and result["hold_reason"] == "strict_profile_escalation_blocked"
    assert result["escalation_count"] == 0 and executor.call_count == 1


@pytest.mark.parametrize("kind,profile,inventory", [("summary", "delegated", ["delegated"]),
    ("implement", "gemini-4-hydrogen-low", ["gemini-4-hydrogen-low", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"]), ("security", "gemini-4-hydrogen-medium", ["gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"]),
    ("summary", "gemini-4-hydrogen-low", ["gemini-4-hydrogen-xhigh"])])
def test_antigravity_invalid_or_unavailable_strict_profile_never_executes(policy, kind, profile, inventory):
    executor = Mock()
    result = dispatch.dispatch_task("operation", platform="antigravity", task_kind=kind, policy_path=policy,
                                    requested_profile=profile, strict_profile=True, available_profiles=inventory, executor=executor)
    assert result["status"] == "HOLD" and result["executed"] is False
    executor.assert_not_called()


def test_antigravity_t0_never_falls_back_to_model_or_interprets_stdout(policy):
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess([], 0, '{"model":"gemini-4-hydrogen-xhigh"}', "")) as run:
        result = dispatch.dispatch_task("status", platform="antigravity", policy_path=policy, deterministic_cmd=["git", "status"])
    assert result["model_verified"] is True and result["final_effective_model"] == "deterministic"
    assert result["total_cost_usd"] == 0 and run.call_args.args[0] == ["git", "status"]
    executor = Mock()
    result = dispatch.dispatch_task("status", platform="antigravity", policy_path=policy,
                                    available_profiles=["gemini-4-hydrogen-low", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"], executor=executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "t0_requires_deterministic"
    executor.assert_not_called()


@pytest.mark.parametrize("model", [None, "delegated", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-low-other"])
def test_antigravity_strict_profile_requires_verified_execution_before_acceptance(policy, model):
    acceptance = Mock(return_value=(True, "cannot waive strict identity"))
    result = dispatch.dispatch_task("summary", platform="antigravity", policy_path=policy,
                                    requested_profile="gemini-4-hydrogen-low", strict_profile=True,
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
    if case == "zero":
        # A zero settlement contradicts the observed nonzero turn.
        assert not result["verified"]
        return
    assert result["verified"] is True
    assert [result["usage"][key] for key in dispatch._COPILOT_TOKENS] == (
        [None] * 4 if case == "missing_usage" else [12, 3, 4, 2])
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
        return subprocess.CompletedProcess(command, 0, "answer", "")
    acceptance = capability_check(1)
    with patch.object(dispatch.uuid, "uuid4", side_effect=sids), patch.object(dispatch, "_run_native_command", side_effect=run) as execute:
        result = dispatch.dispatch_task("summary", platform="copilot", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=state, account_mode="auto_only", acceptance_check=acceptance)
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
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure" and "path_mismatch" in result["attempts"][0]["telemetry_error"]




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
    executor = scripted(observation("gpt-6-luna"), observation("claude-sonnet-5"))
    audit = dispatch.dispatch_task(
        "summary", platform="copilot", requested_profile=requested, account_mode="auto_only",
        available_profiles=iter(["gpt-6-luna", "claude-sonnet-5", "auto:balance", "auto:intelligence"]),
        policy_path=policy, executor=executor, acceptance_check=capability_check(),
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
    executor = scripted(observation("gpt-6-luna"))
    audit = dispatch.dispatch_task(
        "summary", platform="copilot", available_profiles=["gpt-6-luna", "auto:balance"],
        account_mode="auto_only", policy_path=policy, executor=executor, acceptance_check=capability_check(),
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


AGY_CID = "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"


def agy_conversation(root, *, called=("gemini-4-hydrogen",), configured="gemini-4-hydrogen-xhigh"):
    import sqlite3
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / f"{AGY_CID}.db")
    db.execute("create table gen_metadata (data blob)")
    for name in called:
        db.execute("insert into gen_metadata values (?)", (f'model "{name}" '.encode(),))
    db.execute("insert into gen_metadata values (?)", (f'"{configured}" '.encode() + b"x" * 21000,))
    db.commit()
    db.close()


def agy_stdout(status="SUCCESS", response="ok"):
    return "log line\n" + json.dumps({"conversation_id": AGY_CID, "status": status, "response": response,
                                      "usage": {"input_tokens": 7, "output_tokens": 2, "thinking_tokens": 5}})


def test_antigravity_evidence_verifies_called_and_configured_model(tmp_path):
    agy_conversation(tmp_path)
    model, usage, evidence = dispatch._antigravity_evidence(agy_stdout(), tmp_path, "gemini-4-hydrogen-xhigh")
    assert model == "gemini-4-hydrogen-xhigh" and evidence["called_models"] == ["gemini-4-hydrogen"]
    assert usage["input_tokens"] == 7 and usage["reasoning_tokens"] == 5 and usage["cost_usd"] is None


@pytest.mark.parametrize("called,configured,status,reason", [
    (("gemini-4-neon",), "gemini-4-hydrogen-xhigh", "SUCCESS", "antigravity_profile_mismatch"),
    (("gemini-4-hydrogen",), "gemini-4-hydrogen-low", "SUCCESS", "antigravity_profile_mismatch"),
    ((), "gemini-4-hydrogen-xhigh", "SUCCESS", "antigravity_profile_mismatch"),
    (("gemini-4-hydrogen",), "gemini-4-hydrogen-xhigh", "ERROR", "antigravity_result_not_success"),
])
def test_antigravity_evidence_rejects_substitution_or_failed_run(tmp_path, called, configured, status, reason):
    agy_conversation(tmp_path, called=called, configured=configured)
    with pytest.raises(ValueError, match=reason):
        dispatch._antigravity_evidence(agy_stdout(status), tmp_path, "gemini-4-hydrogen-xhigh")


def test_antigravity_evidence_requires_conversation_record(tmp_path):
    with pytest.raises(ValueError, match="antigravity_conversation_missing"):
        dispatch._antigravity_evidence(agy_stdout(), tmp_path, "gemini-4-hydrogen-xhigh")


def test_antigravity_live_executor_passes_model_and_verifies(tmp_path, monkeypatch):
    agy_conversation(tmp_path / "conv", configured="gemini-4-hydrogen-medium")
    monkeypatch.setenv("MODEL_SELECT_AGY_BIN", str(tmp_path / "agy.exe"))
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess([], 0, agy_stdout(), "")) as run:
        result = dispatch._live_executor({"tier": "T2", "platform": "antigravity", "effective_profile": "gemini-4-hydrogen-medium"},
                                         "fix the bug", cwd=str(tmp_path), deterministic_cmd=None,
                                         antigravity_conversations_root=tmp_path / "conv")
    argv = run.call_args.args[0]
    assert argv[argv.index("--model") + 1] == "gemini-4-hydrogen-medium" and run.call_args.kwargs["input"] is None
    assert result["effective_model"] == "gemini-4-hydrogen-medium" and "telemetry_error" not in result


@pytest.mark.parametrize("response, expected", [
    ("VERDICT: ACCEPT\nVerified invariants.", "COMPLETED"),
    ("No verdict line.", "HOLD"),
])
def test_antigravity_checks_format_on_verified_answer(policy, tmp_path, monkeypatch, response, expected):
    agy_conversation(tmp_path, configured="gemini-4-hydrogen-medium")
    monkeypatch.setenv("MODEL_SELECT_AGY_BIN", str(tmp_path / "agy.exe"))
    stdout = agy_stdout(response=response)
    check = dispatch.cli_acceptance_check(format_patterns=[r"^VERDICT: ACCEPT(?:\r?\n|$)"])
    with patch.object(dispatch, "_run_native_command",
                      return_value=subprocess.CompletedProcess([], 0, stdout, "")) as run:
        result = dispatch.dispatch_task(
            "Review the invariant", platform="antigravity", task_kind="code_review",
            policy_path=policy, cwd=tmp_path, acceptance_check=check,
            antigravity_conversations_root=tmp_path, max_escalations=1,
        )

    assert result["status"] == expected
    assert result["escalation_count"] == 0 and result["model_verified"]
    assert all(attempt["stdout"] == stdout for attempt in result["attempts"])
    if expected == "COMPLETED":
        assert run.call_count == 1 and result["same_tier_retry_count"] == 0
    else:
        assert run.call_count == 2 and result["hold_reason"] == "format_failure_persisted"
        assert result["same_tier_retry_count"] == 1


@pytest.mark.parametrize("response", [{}, {"response": None}, {"response": {"text": "not a response"}}])
def test_antigravity_invalid_response_cannot_match_empty_format(policy, tmp_path, monkeypatch, response):
    agy_conversation(tmp_path, configured="gemini-4-hydrogen-medium")
    monkeypatch.setenv("MODEL_SELECT_AGY_BIN", str(tmp_path / "agy.exe"))
    stdout = json.dumps({"conversation_id": AGY_CID, "status": "SUCCESS", **response})
    check = dispatch.cli_acceptance_check(format_patterns=[r"^$"])
    with patch.object(dispatch, "_run_native_command",
                      return_value=subprocess.CompletedProcess([], 0, stdout, "")) as run:
        result = dispatch.dispatch_task(
            "Review the invariant", platform="antigravity", task_kind="code_review",
            policy_path=policy, cwd=tmp_path, acceptance_check=check,
            antigravity_conversations_root=tmp_path, max_escalations=1,
        )

    assert result["status"] == "HOLD"
    assert result["hold_reason"] == "format_failure_persisted"
    assert result["model_verified"] and result["escalation_count"] == 0
    assert result["same_tier_retry_count"] == 1 and run.call_count == 2
    assert all(attempt["stdout"] == stdout for attempt in result["attempts"])


def test_antigravity_live_executor_passes_neon_high_and_verifies(tmp_path, monkeypatch):
    agy_conversation(tmp_path / "conv", called=("gemini-4-neon",), configured="gemini-4-neon-high")
    monkeypatch.setenv("MODEL_SELECT_AGY_BIN", str(tmp_path / "agy.exe"))
    with patch.object(dispatch, "_run_native_command", return_value=subprocess.CompletedProcess([], 0, agy_stdout(), "")) as run:
        result = dispatch._live_executor({"tier": "T3", "platform": "antigravity", "effective_profile": "gemini-4-neon-high"},
                                         "review the design", cwd=str(tmp_path), deterministic_cmd=None,
                                         antigravity_conversations_root=tmp_path / "conv")
    argv = run.call_args.args[0]
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high" and run.call_args.kwargs["input"] is None
    assert result["effective_model"] == "gemini-4-neon-high" and "telemetry_error" not in result


@pytest.mark.parametrize("called,configured", [
    (("gemini-4-hydrogen",), "gemini-4-neon-high"),
    (("gemini-4-neon",), "gemini-4-hydrogen-xhigh"),
])
def test_antigravity_neon_evidence_rejects_model_substitution(tmp_path, called, configured):
    agy_conversation(tmp_path, called=called, configured=configured)
    with pytest.raises(ValueError, match="antigravity_profile_mismatch"):
        dispatch._antigravity_evidence(agy_stdout(), tmp_path, "gemini-4-neon-high")


def test_antigravity_dispatch_completes_on_requested_neon_high(policy):
    result = dispatch.dispatch_task("operation", platform="antigravity", task_kind="security", policy_path=policy,
                                    requested_profile="gemini-4-neon-high",
                                    executor=scripted(observation("gemini-4-neon-high")))
    assert result["status"] == "COMPLETED" and result["model_verified"] is True
    assert result["final_profile"] == result["final_effective_model"] == "gemini-4-neon-high"


@pytest.mark.parametrize("name", ["agy.cmd", "agy.bat"])
def test_antigravity_live_executor_refuses_shell_shims(tmp_path, monkeypatch, name):
    monkeypatch.setenv("MODEL_SELECT_AGY_BIN", str(tmp_path / name))
    with patch.object(dispatch.subprocess, "run") as run, pytest.raises(ValueError, match="antigravity_native_executable_required"):
        dispatch._live_executor({"tier": "T1", "platform": "antigravity", "effective_profile": "gemini-4-hydrogen-low"},
                                "task", cwd=str(tmp_path), deterministic_cmd=None)
    run.assert_not_called()


@pytest.mark.parametrize("platform,profile,effort", [
    ("codex", "gpt-6.1-terra", "medium"), ("claude", "sonnet", None),
    ("copilot", "gemini-4-hydrogen", "medium"), ("antigravity", "gemini-4-hydrogen-medium", None),
])
def test_dry_run_reports_the_effort_a_native_subagent_must_apply(capsys, platform, profile, effort):
    assert dispatch.main(["--dry-run", "--platform", platform, "--task-kind", "implement", "--task", "fix it"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["final_profile"], result["final_effort"]) == (profile, effort)


@pytest.mark.parametrize("name", ["copilot.cmd", "copilot.BAT"])
def test_copilot_bin_override_still_refuses_shell_shims(tmp_path, monkeypatch, name):
    shim = tmp_path / name
    shim.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setenv("MODEL_SELECT_COPILOT_BIN", str(shim))
    with patch.object(dispatch.subprocess, "run") as run, pytest.raises(ValueError, match="copilot_native_executable_required"):
        dispatch._live_executor({"tier": "T1", "platform": "copilot", "effective_profile": "claude-haiku-5.5",
                                 "effective_effort": "medium"}, "task", cwd=str(tmp_path), deterministic_cmd=None,
                                copilot_state_root=tmp_path / "state")
    run.assert_not_called()


@pytest.mark.parametrize("text,tier", [
    ("列出 q2_validator.py 裡所有以 _check 開頭的函式名稱", "T1"),
    ("整理這份報告的摘要", "T1"),
    ("驗證器測試有一個失敗，請找出原因修好，並跑測試確認。", "T2"),
    ("重構這個模組", "T2"),
    ("對邊界驗證器做安全審查", "T3"),
    ("找出這個錯誤的根本原因", "T3"),
    ("跑測試", "T0"),
])
def test_classify_zh_tw_task_wording(text, tier):
    # The owner writes zh-TW; without these patterns every request fell back to T2.
    assert dispatch.classify_task_tier(text) == (tier, f"description: {tier}")


@pytest.mark.parametrize("mismatch", [None, "call_id", "client", "second_usage", "wrong_model", "wrong_tokens"])
def test_vscode_builtin_turn_verifies_matching_native_call_or_holds(policy, tmp_path, monkeypatch, mismatch):
    repo, state = tmp_path / "repo", tmp_path / "state"
    repo.mkdir()
    model = "synthetic-model"
    call = {"schemaVersion": 1, "sdkSessionId": COPILOT_SID, "apiCallId": "response-one",
            "providerCallId": "request-one", "model": model, "inputTokens": 12, "outputTokens": 3}
    native_usage = {**COPILOT_USAGE, "model": model, "providerCallId": "request-one",
                    "accounting": {"sourceSessionId": COPILOT_SID, "usageId": "response-one", "sequence": 1}}
    events = [
        {"type": "session.start", "data": {"sessionId": COPILOT_SID, "selectedModel": model,
                                          "context": {"cwd": str(repo)}}},
        {"type": "assistant.turn_start", "data": {"turnId": "0"}},
        {"type": "session.usage_record", "data": {"usage": native_usage}},
        {"type": "assistant.turn_end", "data": {"turnId": "0"}},
    ]
    if mismatch == "call_id":
        native_usage["accounting"]["usageId"] = "another-request"
    if mismatch == "second_usage":
        events.insert(3, copy.deepcopy(events[2]))
    if mismatch == "wrong_model":
        call["model"] = "different-model"
    if mismatch == "wrong_tokens":
        native_usage["inputTokens"] = 40
    copilot_state(state, repo, client="github/cli" if mismatch == "client" else "vscode-agent-host", events=events)
    payload = {"status": "completed", "stdout": '{"model":"prompt-content-not-evidence"}',
               "session_uri": "ahp-session:/session-one", "chat_uri": "ahp-chat:/chat-one",
               "turn_id": "turn-one", "model_calls": [call]}
    monkeypatch.setenv("MODEL_SELECT_VSCODE_ENDPOINT", "ws://127.0.0.1:12000/")
    monkeypatch.setenv("MODEL_SELECT_VSCODE_CONNECTION_TOKEN", "fixture-connection-secret")
    monkeypatch.setenv("MODEL_SELECT_VSCODE_GITHUB_TOKEN", "fixture-provider-secret")
    monkeypatch.setenv("NODE_OPTIONS", "fixture-node-options")
    monkeypatch.setenv("HTTPS_PROXY", "fixture-proxy")
    monkeypatch.setattr(dispatch, "_vscode_node", lambda cwd: "node.exe")
    completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr="")
    with patch.object(dispatch.subprocess, "run", return_value=completed) as run:
        result = dispatch.dispatch_task("summary", task_kind="summary", cwd=repo, platform="vscode",
                                       vscode_profiles={"T1": model, "T2": "another-authorized-model"},
                                       policy_path=policy, copilot_state_root=state, max_escalations=1)
    run.assert_called_once()
    args, kwargs = run.call_args
    assert args[0][0] == "node.exe" and args[0][1].endswith("model_select_vscode_ahp.mjs")
    assert "fixture" not in str(args) and kwargs["shell"] is False
    assert "MODEL_SELECT_VSCODE_CONNECTION_TOKEN" not in kwargs["env"] and "NODE_OPTIONS" not in kwargs["env"]
    assert "HTTPS_PROXY" not in kwargs["env"]
    assert json.loads(kwargs["input"])["model"] == model
    assert "fixture-provider-secret" not in json.dumps(result)
    assert result["escalation_count"] == 0
    if mismatch is None:
        assert result["status"] == "COMPLETED" and result["model_verified"] is True
        attempt = result["attempts"][0]
        assert attempt["effective_model"] == model
        assert attempt["model_evidence"]["session_id"] == COPILOT_SID
        assert attempt["model_evidence"]["api_call_id"] == "response-one"
        assert attempt["usage"]["input_tokens"] == 12 and attempt["usage"]["output_tokens"] == 3
    else:
        assert result["status"] == "HOLD" and not result["model_verified"]
        assert result["hold_reason"] == "vscode_dispatch_unconfirmed"


def test_vscode_cli_requires_configured_profiles_and_can_preview_explicit_route(capsys):
    argv = ["--platform", "vscode", "--task", "summary", "--dry-run"]
    assert dispatch.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["hold_reason"] == "no_authorized_profile_available"
    assert dispatch.main([*argv, "--vscode-profile", "T1=selected-model"]) == 0
    assert json.loads(capsys.readouterr().out)["final_profile"] == "selected-model"
    assert dispatch.main([*argv, "--vscode-profile", "T1=model-one", "--vscode-profile", "T1=model-two"]) == 1
    assert "one --vscode-profile" in json.loads(capsys.readouterr().out)["error"]


def test_vscode_cli_requires_literal_output_via_existing_acceptance_check(capsys):
    def execute(task, **kwargs):
        assert task == "summary"
        accept = kwargs["acceptance_check"]
        assert accept({"stdout": "prefix READY [1] suffix"}) == (True, None)
        assert accept({"stdout": "READY 1"}) == (False, "required_output_text_missing")
        return {"status": "COMPLETED"}

    with patch.object(dispatch, "dispatch_task", side_effect=execute):
        rc = dispatch.main(["--platform", "vscode", "--task", "summary", "--require-output-text", "READY [1]"])
    assert rc == 0 and json.loads(capsys.readouterr().out)["status"] == "COMPLETED"
    assert dispatch.main(["--platform", "copilot", "--task", "summary", "--require-output-text", "READY"]) == 1
    assert "requires platform vscode" in json.loads(capsys.readouterr().out)["error"]


def test_vscode_unconfirmed_native_error_cannot_trigger_replacement(policy, tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_SELECT_VSCODE_ENDPOINT", "ws://127.0.0.1:12000")
    monkeypatch.setenv("MODEL_SELECT_VSCODE_CONNECTION_TOKEN", "connection-secret")
    monkeypatch.setattr(dispatch, "_vscode_node", lambda cwd: "node.exe")
    payload = {"status": "uncertain", "reason": "host_turn_error"}
    completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr="")
    with patch.object(dispatch.subprocess, "run", return_value=completed) as run:
        result = dispatch.dispatch_task("summary", platform="vscode", cwd=tmp_path,
                                       vscode_profiles={"T1": "model-one", "T2": "model-two"},
                                       max_escalations=1, policy_path=policy)
    run.assert_called_once()
    assert result["status"] == "HOLD" and result["escalation_count"] == 0
    assert result["hold_reason"] == "vscode_dispatch_unconfirmed"
    assert result["attempts"][0]["telemetry_error"] == "vscode_host_result_unconfirmed: host_turn_error"


@pytest.mark.skipif(os.name != "nt", reason="Windows executable search boundary")
def test_vscode_node_does_not_execute_cwd_decoy(tmp_path, monkeypatch):
    (tmp_path / "node.exe").write_bytes(b"decoy")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ";.;")
    monkeypatch.setenv("MODEL_SELECT_VSCODE_ENDPOINT", "ws://127.0.0.1:12000/")
    monkeypatch.setenv("MODEL_SELECT_VSCODE_CONNECTION_TOKEN", "secret")
    with patch.object(dispatch.subprocess, "run") as run:
        result = dispatch._vscode_executor("model", "task", tmp_path, tmp_path)
    assert result["stderr"] == "vscode_native_node_required"
    run.assert_not_called()


def test_executor_timeout_is_rejected_with_partial_output_and_holds_unclassified(policy, tmp_path):
    calls = []

    def run(command, **kwargs):
        calls.append(kwargs["timeout"])
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"], output="partial", stderr=b"stuck")
        return subprocess.CompletedProcess(
            command, 0, '{"type":"result","result":"done","model":"claude-sonnet-5-5"}', "")
    with patch.object(dispatch, "_run_native_command", side_effect=run):
        result = dispatch.dispatch_task("summary", platform="claude", task_kind="summary", cwd=tmp_path,
                                        policy_path=policy, timeout_seconds=7, max_escalations=1)
    first = result["attempts"][0]
    # R04: a timeout without a recognized signal is "unknown": HOLD, no second call.
    assert calls == [7] and first["timed_out"] is True and first["rc"] == 124
    assert first["acceptance_reason"] == "executor_timeout" and not first["accepted"]
    assert first["stdout"] == "partial" and "stuck" in first["stderr"]
    assert "executor_timeout" in first["stderr"]
    assert result["escalation_count"] == 0 and result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"


def _taskkill_denied_by_host(run, taskkill) -> bool:
    # taskkill's denial text is localized (e.g. zh-TW in the Codex Windows
    # sandbox), so confirm the restriction by behaviour: the host also refuses
    # to stop a plain process this test owns.
    probe = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        completed = run([taskkill, "/F", "/PID", str(probe.pid)], stdin=subprocess.DEVNULL,
                        capture_output=True, shell=False, timeout=5)
        try:
            probe.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            return completed.returncode != 0
        return False
    finally:
        if probe.poll() is None:
            probe.kill()
            probe.wait(timeout=5)


@pytest.mark.parametrize("kill_tree", [
    True, False, pytest.param("windows-native", marks=pytest.mark.skipif(os.name != "nt", reason="Windows taskkill")),
])
def test_native_timeout_is_bounded_with_descendant_holding_output(policy, tmp_path, monkeypatch, kill_tree):
    # The child holds both inherited output handles until released by the test
    # or until its own deadline, even after the native parent has been killed.
    release = tmp_path / "release-child"
    child_pid = tmp_path / "child-pid"
    child = ("import pathlib, sys, time\n"
             "deadline = time.monotonic() + 8\n"
             "while not pathlib.Path(sys.argv[1]).exists() and time.monotonic() < deadline:\n"
             "    time.sleep(0.025)\n")
    parent = ("import pathlib, subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
              "pathlib.Path(sys.argv[3]).write_text(str(child.pid), encoding='ascii')\n"
              "print('partial output', flush=True)\n"
              "print('partial error', file=sys.stderr, flush=True)\n"
              "time.sleep(15)\n")
    if not kill_tree:
        # Simulate platform tree cleanup failing while killing the direct child succeeds.
        def kill_parent_only(process):
            process.kill()
            process.wait(timeout=1)
            return False
        monkeypatch.setattr(dispatch, "_stop_native_process_tree", kill_parent_only)
    if kill_tree and os.name == "nt":
        import _winapi

        stop = dispatch._stop_native_process_tree
        run = subprocess.run
        child_exit = []
        taskkill_denied = []

        def stop_and_observe_child(process):
            pid = int(child_pid.read_text(encoding="ascii"))
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)

            def taskkill(command, **kwargs):
                if kill_tree is True:
                    # Exercise successful cleanup with real processes on restricted Windows hosts.
                    os.kill(pid, signal.SIGTERM)
                    process.kill()
                    return subprocess.CompletedProcess(command, 0)
                completed = run(command, **dict(kwargs, stderr=subprocess.PIPE))
                if completed.returncode and (b"access denied" in completed.stderr.lower()
                                             or _taskkill_denied_by_host(run, command[0])):
                    taskkill_denied.append(True)
                return completed

            try:
                with patch.object(dispatch.subprocess, "run", side_effect=taskkill):
                    stopped = stop(process)
                child_exit.append(_winapi.WaitForSingleObject(handle, 500))
                return stopped
            finally:
                _winapi.CloseHandle(handle)

        monkeypatch.setattr(dispatch, "_stop_native_process_tree", stop_and_observe_child)

    start = time.monotonic()
    try:
        audit = dispatch.dispatch_task("status", platform="codex", policy_path=policy, cwd=tmp_path,
                                       deterministic_cmd=[sys.executable, "-c", parent, child, str(release), str(child_pid)],
                                       timeout_seconds=1.5)
        elapsed = time.monotonic() - start
    finally:
        release.touch()
    assert elapsed < 5
    attempt, = audit["attempts"]
    assert not attempt["accepted"] and attempt["acceptance_reason"] == "executor_timeout"
    assert attempt["timed_out"] and attempt["rc"] == 124
    assert attempt["stdout"].strip() == "partial output" and "partial error" in attempt["stderr"]
    if kill_tree == "windows-native" and taskkill_denied:
        assert audit["status"] == "HOLD" and attempt["dispatch_uncertain"]
        pytest.skip("Windows denied taskkill /T access to the fixture process tree")
    if not kill_tree or os.name != "nt":
        assert audit["status"] == "HOLD" and audit["escalation_count"] == 0
        assert attempt["dispatch_uncertain"]
    else:
        assert "dispatch_uncertain" not in attempt
        if os.name == "nt":
            assert child_exit == [_winapi.WAIT_OBJECT_0]


def test_posix_timeout_unconfirmed_tree_holds_without_retry(policy, tmp_path):
    process = Mock(pid=1234)
    process.wait.side_effect = [subprocess.TimeoutExpired([], 1), 0]
    stop = dispatch._stop_native_process_tree

    def posix_stop(child):
        sigkill = getattr(signal, "SIGKILL", 9)
        with (patch.object(dispatch.os, "name", "posix"),
              patch.object(dispatch.os, "killpg", create=True) as killpg,
              patch.object(dispatch.signal, "SIGKILL", sigkill, create=True)):
            result = stop(child)
            killpg.assert_called_once_with(1234, sigkill)
            return result

    with (patch.object(dispatch, "_cli", return_value="claude"),
          patch.object(dispatch.subprocess, "Popen", return_value=process) as spawn,
          patch.object(dispatch, "_stop_native_process_tree", side_effect=posix_stop),
          patch.object(dispatch, "escalate_route", wraps=dispatch.escalate_route) as escalate):
        audit = dispatch.dispatch_task("summary", platform="claude", policy_path=policy, cwd=tmp_path,
                                       timeout_seconds=1, max_escalations=2)

    spawn.assert_called_once()
    escalate.assert_not_called()
    attempt, = audit["attempts"]
    assert audit["status"] == "HOLD" and audit["escalation_count"] == 0
    assert audit["hold_reason"] == "executor_timeout_unconfirmed_cleanup"
    assert attempt["timed_out"] and attempt["dispatch_uncertain"] and not attempt["accepted"]


@pytest.mark.skipif(os.name != "nt", reason="exercises the Windows taskkill path")
@pytest.mark.parametrize("failure", [
    subprocess.CompletedProcess([], 1), OSError("taskkill unavailable"), subprocess.TimeoutExpired([], 1),
], ids=["nonzero", "launch-error", "timeout"])
def test_windows_taskkill_failure_holds_without_escalation(policy, tmp_path, failure):
    process = Mock(pid=1234)
    process.wait.side_effect = [subprocess.TimeoutExpired([], 1), 1]
    taskkill_outcome = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
    with (patch.object(dispatch, "_cli", return_value="claude.exe"),
          patch.object(dispatch.subprocess, "Popen", return_value=process) as spawn,
          patch.object(dispatch.subprocess, "run", **taskkill_outcome) as taskkill,
          patch.object(dispatch, "escalate_route", wraps=dispatch.escalate_route) as escalate):
        audit = dispatch.dispatch_task("summary", platform="claude", policy_path=policy, cwd=tmp_path,
                                       timeout_seconds=1, max_escalations=2)

    spawn.assert_called_once()
    taskkill.assert_called_once()
    assert taskkill.call_args.args[0][1:] == ["/T", "/F", "/PID", "1234"]
    process.kill.assert_called_once()
    escalate.assert_not_called()
    attempt, = audit["attempts"]
    assert audit["status"] == "HOLD" and audit["escalation_count"] == 0
    assert attempt["timed_out"] and not attempt["accepted"]
    assert "native_process_tree_termination_unconfirmed" in attempt["stderr"]


def test_native_capture_normalizes_crlf_and_cr_before_anchored_acceptance(policy, tmp_path):
    command = [sys.executable, "-c",
               "import sys; sys.stdout.buffer.write(b'READY\\r\\n'); sys.stderr.buffer.write(b'one\\rtwo\\r\\n')"]
    audit = dispatch.dispatch_task("status", platform="codex", policy_path=policy, cwd=tmp_path,
                                   deterministic_cmd=command,
                                   acceptance_check=dispatch.cli_acceptance_check([r"^READY$"]))

    attempt, = audit["attempts"]
    assert audit["status"] == "COMPLETED" and audit["escalation_count"] == 0
    assert attempt["stdout"] == "READY\n" and attempt["stderr"] == "one\ntwo\n"


def test_bounded_codex_capture_also_normalizes_newlines(tmp_path):
    command = [sys.executable, "-c",
               "import sys; sys.stdout.buffer.write(b'one\\r\\ntwo\\r'); sys.stderr.buffer.write(b'error\\r\\n')"]
    completed = dispatch._run_bounded_codex(command, "", tmp_path, timeout=5)

    assert (completed.returncode, completed.stdout, completed.stderr) == (0, "one\ntwo\n", "error\n")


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
    subagent_only = json.dumps({"type": "assistant.message", "data": {"content": "approved", "parentToolCallId": "call_1"}})
    assert dispatch.cli_acceptance_check(["approved"])({"stdout": subagent_only})[0] is False
    assert dispatch.answer_text({"stdout": '{"type":"result","result":"claude says"}'}) == "claude says"
    codex = '{"type":"item.completed","item":{"type":"agent_message","text":"codex says"}}'
    assert dispatch.answer_text({"stdout": codex}) == "codex says"
    assert dispatch.answer_text({"stdout": "4 passed"}) == "4 passed"


@pytest.mark.parametrize("stdout", [
    '{"type":"tool_call","metadata":{"status":"approved"}}',
    '{"type":"tool_call","metadata":{"status":"approved"}}\n{"type":"tool_result","data":{}}',
    '[{"type":"tool_call","metadata":{"status":"approved"}}]',
])
def test_tool_events_cannot_satisfy_answer_acceptance_pattern(stdout):
    attempt = {"stdout": stdout}
    assert dispatch.answer_text(attempt) == ""
    assert dispatch.cli_acceptance_check(["approved"])(attempt) == (False, "acceptance_pattern_missing: approved")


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


@pytest.mark.parametrize("option", [
    ["--tool-grant", "read"],
    ["--allow-command", "python"],
    ["--allow-code-execution"],
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_withdrawn_permission_flags_are_rejected_before_dispatch(option, dry_run, capsys):
    with (patch.object(dispatch, "dispatch_task") as execute,
          patch.object(dispatch, "select_route") as select,
          patch.object(dispatch, "_run_native_command") as spawn,
          pytest.raises(SystemExit) as exc):
        dispatch.main(["--task", "summary", "--platform", "copilot",
                       *(["--dry-run"] if dry_run else []), *option])
    assert exc.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
    execute.assert_not_called()
    select.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize("grant,commands,execute,hold_reason", [
    ("read", (), False, "scoped_operator_inputs_disallowed"),
    ("verify", ("git status",), False, "tool_grant_isolation_unavailable"),
    ("write", (), True, "tool_grant_isolation_unavailable"),
])
def test_execution_grants_hold_before_any_executor(policy, grant, commands, execute, hold_reason):
    executor = Mock()
    result = dispatch.dispatch_task("summary", platform="claude", policy_path=policy,
                                    tool_grant=grant, allowed_commands=commands,
                                    allow_code_execution=execute, executor=executor)
    assert result["status"] == "HOLD"
    assert result["hold_reason"] == hold_reason
    executor.assert_not_called()


def test_output_limit_rejects_excess_bytes(tmp_path):
    path = tmp_path / "output"
    path.write_bytes(b"x" * (dispatch._NATIVE_OUTPUT_LIMIT + 1))
    with path.open("rb") as stream, pytest.raises(ValueError, match="native_output_limit_exceeded"):
        dispatch._read_native_output(stream)


@pytest.fixture(scope="module")
def scoped_tls_identity(tmp_path_factory):
    directory = tmp_path_factory.mktemp("scoped-tls")
    cert, key = directory / "cert.pem", directory / "key.pem"
    openssl = shutil.which("openssl")
    if openssl is None and os.name == "nt":
        git = shutil.which("git")
        if git:
            bundled = Path(git).resolve().parents[1] / "usr" / "bin" / "openssl.exe"
            if bundled.is_file():
                openssl = str(bundled)
    if openssl is None:
        pytest.skip("OpenSSL is required to generate the ephemeral loopback test identity")
    subprocess.run([openssl, "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=scoped-read-test", "-keyout", str(key), "-out", str(cert)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))).hexdigest()
    return context, digest


_SCOPED_CODEX = "MODEL_SELECT_SCOPED_READ_CODEX"
_SCOPED_CODEX_ATTESTATION = f"{_SCOPED_CODEX}_ATTESTATION"


def scoped_fixture_proof(config, digest, evidence_path):
    record = {**config, "confinement": "inference_only_no_workspace_tools_or_ambient_credentials",
              "certificate_sha256": digest}
    evidence_path.write_text(json.dumps(record), encoding="utf-8")
    return {**record, "evidence_ref": str(evidence_path)}


@pytest.fixture
def scoped_loopback(request, monkeypatch, tmp_path):
    requests = []
    reply = {
        "model": "gpt-6-luna",
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Fixture total is five."}}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 5},
    }

    class Handler(BaseHTTPRequestHandler):
        status = 200

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, dict(self.headers), json.loads(body)))
            payload = json.dumps(reply).encode("utf-8")
            self.send_response(self.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            if self.status == 307:
                self.send_header("Location", "/unexpected-redirect")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        config = {"port": server.server_port, "profiles": ["gpt-6-luna"]}
        monkeypatch.setenv(_SCOPED_CODEX, json.dumps(config))
        monkeypatch.delenv(_SCOPED_CODEX_ATTESTATION, raising=False)
        if getattr(request, "param", True):
            context, digest = request.getfixturevalue("scoped_tls_identity")
            server.socket = context.wrap_socket(server.socket, server_side=True)
            proof = scoped_fixture_proof(config, digest, tmp_path / "confinement.json")
            monkeypatch.setenv(_SCOPED_CODEX_ATTESTATION, json.dumps(proof))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield requests, reply, Handler
        finally:
            server.shutdown()
            thread.join()



@pytest.mark.parametrize("scoped_loopback", [False], indirect=True)
def test_bare_loopback_stub_holds_before_connecting(scoped_loopback):
    requests, _, _ = scoped_loopback
    with patch.object(dispatch, "_scoped_read_executor") as execute:
        audit = dispatch.dispatch_agent_task("summary", platform="codex")
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "native_isolation_unavailable"
    assert audit["attempts"] == [] and audit["escalation_count"] == 0 and requests == []
    execute.assert_not_called()


@pytest.mark.parametrize("attested", [True, False])
def test_scoped_dispatch_requires_attested_peer_before_sending_task(scoped_loopback, monkeypatch, attested):
    requests, _, _ = scoped_loopback
    proof = json.loads(os.environ[_SCOPED_CODEX_ATTESTATION])
    if not attested:
        config = json.loads(os.environ[_SCOPED_CODEX])
        proof = scoped_fixture_proof(config, "0" * 64, Path(proof["evidence_ref"]))
        monkeypatch.setenv(_SCOPED_CODEX_ATTESTATION, json.dumps(proof))
    audit = dispatch.dispatch_agent_task("supplied text", platform="codex", task_kind="summary")
    attempt, = audit["attempts"]
    assert audit["escalation_count"] == 0
    if attested:
        assert audit["status"] == "COMPLETED" and attempt["accepted"]
        assert attempt["isolation_evidence"] == proof and len(requests) == 1
    else:
        assert audit["status"] == "HOLD" and audit["hold_reason"] == "native_isolation_unavailable"
        assert not attempt["accepted"] and "isolation_evidence" not in attempt and requests == []


@pytest.mark.parametrize("problem", [
    None, "missing", "unreadable", "malformed", "duplicate", "port", "profiles", "confinement", "certificate_sha256",
])
def test_scoped_dispatch_checks_confinement_record_before_inference(scoped_loopback, monkeypatch, problem):
    requests, _, _ = scoped_loopback
    proof = json.loads(os.environ[_SCOPED_CODEX_ATTESTATION])
    evidence = Path(proof["evidence_ref"])
    record = json.loads(evidence.read_text(encoding="utf-8"))
    if problem == "missing":
        evidence.unlink()
    elif problem == "unreadable":
        read_text = Path.read_text

        def deny_evidence_read(path, *args, **kwargs):
            if path == evidence:
                raise PermissionError("fixture denies access to the confinement record")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", deny_evidence_read)
    elif problem == "malformed":
        evidence.write_text("{invalid json", encoding="utf-8")
    elif problem == "duplicate":
        evidence.write_text('{"port":0,' + json.dumps(record)[1:], encoding="utf-8")
    elif problem is not None:
        record[problem] = {"port": 0, "profiles": ["wrong-model"], "confinement": "unknown",
                           "certificate_sha256": "0" * 64}[problem]
        evidence.write_text(json.dumps(record), encoding="utf-8")

    with patch.object(dispatch, "_scoped_read_executor", wraps=dispatch._scoped_read_executor) as execute:
        audit = dispatch.dispatch_agent_task("supplied text", platform="codex", task_kind="summary")

    assert audit["escalation_count"] == 0
    if problem is None:
        assert audit["status"] == "COMPLETED" and len(requests) == 1
        attempt, = audit["attempts"]
        assert attempt["isolation_evidence"] == proof and attempt["accepted"]
        execute.assert_called_once()
    else:
        assert audit["status"] == "HOLD" and audit["hold_reason"] == "native_isolation_unavailable"
        assert audit["attempts"] == [] and requests == []
        execute.assert_not_called()


@pytest.mark.parametrize("entry", ["agent_api", "agent_source", "operator_api", "agent_cli"])
def test_scoped_read_completes_with_text_only_loopback_inference(scoped_loopback, entry):
    requests, _, _ = scoped_loopback
    task = "Summarize the supplied fixture: two plus three is five."
    with patch.object(dispatch, "_live_executor") as native:
        if entry == "agent_api":
            audit = dispatch.dispatch_agent_task(task, platform="codex", task_kind="summary")
        elif entry == "agent_source":
            audit = dispatch.dispatch_task(task, platform="codex", task_kind="summary", invocation_source="agent")
        elif entry == "operator_api":
            audit = dispatch.dispatch_task(task, platform="codex", task_kind="summary", tool_grant="read")
        else:
            process = subprocess.run(
                [sys.executable, "-m", "governance_tools.model_select_agent", "--task", task,
                 "--platform", "codex", "--task-kind", "summary"],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=10,
            )
            assert process.returncode == 0, process.stderr
            audit = json.loads(process.stdout)
    native.assert_not_called()
    assert len(requests) == 1
    path, headers, body = requests[0]
    assert path == "/v1/chat/completions"
    assert "Authorization" not in headers and "Cookie" not in headers
    assert body == {"model": "gpt-6-luna", "reasoning_effort": "low", "stream": False,
                    "messages": [{"role": "user", "content": task}]}
    assert audit["status"] == "COMPLETED" and audit["executed"] is True
    assert audit["execution_mode"] == ("scoped_operator" if entry == "operator_api" else "scoped_agent")
    assert audit["tool_grant"] == "read" and audit["allowed_commands"] == []
    assert audit["final_effective_model"] == "gpt-6-luna" and audit["model_verified"] is True
    assert audit["total_cost_usd"] is None and audit["escalation_count"] == 0
    attempt, = audit["attempts"]
    assert attempt["accepted"] is True and attempt["stdout"] == "Fixture total is five."
    assert attempt["usage"]["input_tokens"] == 9 and attempt["usage"]["output_tokens"] == 5


@pytest.mark.parametrize("platform", ["codex", "copilot", "claude", "antigravity", "vscode"])
def test_scoped_read_with_no_isolation_stops_before_client_or_native_dispatch(monkeypatch, platform):
    monkeypatch.delenv(f"MODEL_SELECT_SCOPED_READ_{platform.upper()}", raising=False)
    options = {"vscode_profiles": {"T1": "selected-model"}} if platform == "vscode" else {}
    with patch.object(dispatch.http.client, "HTTPSConnection") as connect, patch.object(dispatch, "_live_executor") as native:
        audit = dispatch.dispatch_agent_task("summary", platform=platform, **options)
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "native_isolation_unavailable"
    assert audit["attempts"] == [] and audit["total_cost_usd"] == 0
    connect.assert_not_called()
    native.assert_not_called()


@pytest.mark.parametrize("config", [
    "{bad json",
    '{"port":true,"profiles":["gpt-6-luna"]}',
    '{"port":8080,"profiles":["gpt-6.1-terra"]}',
    '{"port":8080,"profiles":["gpt-6-luna"],"host":"invalid.example"}',
])
def test_scoped_read_holds_on_invalid_configuration_or_unapproved_profile(monkeypatch, tmp_path, config):
    monkeypatch.setenv(_SCOPED_CODEX, config)
    profiles = ["gpt-6.1-terra"] if "gpt-6.1-terra" in config else ["gpt-6-luna"]
    proof = scoped_fixture_proof({"port": 8080, "profiles": profiles}, "a" * 64, tmp_path / "confinement.json")
    monkeypatch.setenv(_SCOPED_CODEX_ATTESTATION, json.dumps(proof))
    with patch.object(dispatch.http.client, "HTTPSConnection") as connect:
        audit = dispatch.dispatch_agent_task("summary", platform="codex")
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "native_isolation_unavailable"
    assert audit["attempts"] == []
    connect.assert_not_called()


@pytest.mark.parametrize("grant,options", [
    ("verify", {"allowed_commands": ["pytest"]}),
    ("verify", {"allowed_commands": ["python3.11"]}),
    ("write", {"allowed_commands": ["build-release"]}),
    ("write", {}),
    ("read", {"allow_code_execution": True}),
])
def test_scoped_read_endpoint_never_grants_commands_or_writes(scoped_loopback, grant, options):
    requests, _, _ = scoped_loopback
    with patch.object(dispatch, "_live_executor") as native:
        audit = dispatch.dispatch_agent_task("summary", platform="codex", tool_grant=grant, **options)
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "tool_grant_isolation_unavailable"
    assert audit["tool_grant"] == grant and audit["attempts"] == [] and requests == []
    native.assert_not_called()


@pytest.mark.parametrize("response,reason", [
    ("tool_calls", "scoped_operation_disallowed"),
    ("function_call", "scoped_operation_disallowed"),
    ("tool_finish", "scoped_operation_disallowed"),
    ("wrong_model", "scoped_model_unverified"),
    ("redirect", "scoped_inference_unconfirmed"),
])
def test_scoped_reply_refuses_operations_or_unconfirmed_inference_without_fallback(scoped_loopback, response, reason):
    requests, reply, handler = scoped_loopback
    choice = reply["choices"][0]
    if response == "tool_calls":
        choice["message"]["tool_calls"] = [{"function": {"name": "write_file", "arguments": "{}"}}]
    elif response == "function_call":
        choice["message"]["function_call"] = {"name": "shell", "arguments": "{}"}
    elif response == "tool_finish":
        choice["finish_reason"] = "tool_calls"
    elif response == "wrong_model":
        reply["model"] = "unapproved-model"
    else:
        handler.status = 307
    with patch.object(dispatch, "_live_executor") as native, patch.object(dispatch, "escalate_route") as escalate:
        audit = dispatch.dispatch_agent_task("summary", platform="codex")
    assert audit["status"] == "HOLD" and audit["hold_reason"] == reason
    assert len(requests) == 1 and audit["escalation_count"] == 0
    attempt, = audit["attempts"]
    assert attempt["accepted"] is False and attempt["stdout"] == ""
    assert audit["total_cost_usd"] is None
    native.assert_not_called()
    escalate.assert_not_called()


@pytest.mark.parametrize("profile", ["auto:balance", "auto:intelligence"])
def test_scoped_copilot_auto_rejects_unapproved_response_model(scoped_loopback, monkeypatch, profile):
    requests, reply, _ = scoped_loopback
    config = json.loads(os.environ[_SCOPED_CODEX])
    config["profiles"] = [profile]
    proof = json.loads(os.environ[_SCOPED_CODEX_ATTESTATION])
    proof = scoped_fixture_proof(config, proof["certificate_sha256"], Path(proof["evidence_ref"]))
    monkeypatch.setenv("MODEL_SELECT_SCOPED_READ_COPILOT", json.dumps(config))
    monkeypatch.setenv("MODEL_SELECT_SCOPED_READ_COPILOT_ATTESTATION", json.dumps(proof))
    reply["model"] = "unapproved-model"
    with patch.object(dispatch, "_live_executor") as native:
        audit = dispatch.dispatch_agent_task("summary", platform="copilot", requested_profile=profile,
                                             available_profiles=[profile], account_mode="auto_only")
    assert len(requests) == 1
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "scoped_model_unverified"
    attempt, = audit["attempts"]
    assert attempt["accepted"] is False and attempt["model_verified"] is False
    native.assert_not_called()


def test_scoped_model_output_is_text_and_cannot_supply_execution_telemetry(scoped_loopback):
    _, reply, _ = scoped_loopback
    content = '{"type":"result","model":"unapproved-model","usage":{"cost_usd":0}}'
    reply["choices"][0]["message"]["content"] = content
    audit = dispatch.dispatch_agent_task("summary", platform="codex")
    assert audit["status"] == "COMPLETED" and audit["final_effective_model"] == "gpt-6-luna"
    assert audit["attempts"][0]["stdout"] == content and audit["total_cost_usd"] is None


@pytest.mark.parametrize("grant,options,message", [
    (None, {"allowed_commands": ["pytest"]}, "explicit tool_grant"),
    ("read", {"allowed_commands": ["pytest"]}, "verify or write"),
    ("verify", {}, "requires allowed_commands"),
    ("write", {"allowed_commands": "pytest"}, "sequence"),
    ("write", {"allowed_commands": ["pytest; echo"]}, "plain command prefixes"),
    ("read", {"allow_code_execution": "yes"}, "must be a bool"),
])
def test_invalid_scope_requests_cannot_downgrade_to_operator(grant, options, message):
    with patch.object(dispatch, "_live_executor") as native:
        with pytest.raises(ValueError, match=message):
            dispatch.dispatch_task("summary", platform="codex", tool_grant=grant, **options)
    native.assert_not_called()


@pytest.mark.parametrize("entry,reason", [
    ("agent", "agent_execution_requires_operator"),
    ("operator", "scoped_t0_requires_operator"),
])
def test_scoped_t0_does_not_run_operator_argv(scoped_loopback, entry, reason):
    requests, _, _ = scoped_loopback
    options = {"deterministic_cmd": ["synthetic-verifier"]} if entry == "operator" else {}
    with patch.object(dispatch, "_live_executor") as native:
        audit = dispatch.dispatch_task("git status", platform="codex", tool_grant="read",
                                       invocation_source=entry, **options)
    assert audit["status"] == "HOLD" and audit["hold_reason"] == reason
    assert audit["attempts"] == [] and requests == []
    native.assert_not_called()


@pytest.mark.parametrize("options", [
    {"tool_grant": None},
    {"invocation_source": "operator"},
    {"cwd": ROOT},
    {"policy_path": dispatch.DEFAULT_POLICY_PATH},
    {"codex_sessions_root": None},
    {"copilot_state_root": ROOT},
    {"antigravity_conversations_root": ROOT},
    {"executor": Mock()},
    {"acceptance_check": Mock()},
    {"deterministic_cmd": ["synthetic-verifier"]},
    {"codex_timeout": 5},
])
def test_scoped_agent_api_reserves_operator_inputs(options):
    with patch.object(dispatch, "select_route") as route, patch.object(dispatch, "_live_executor") as native:
        with pytest.raises(ValueError, match="agent dispatch"):
            dispatch.dispatch_agent_task("summary", platform="codex", **options)
    route.assert_not_called()
    native.assert_not_called()


def test_scoped_operator_cannot_substitute_generic_executor_for_isolation(scoped_loopback):
    requests, _, _ = scoped_loopback
    executor = Mock()
    audit = dispatch.dispatch_task("summary", platform="codex", tool_grant="read", executor=executor)
    assert audit["status"] == "HOLD" and audit["hold_reason"] == "scoped_operator_inputs_disallowed"
    assert audit["attempts"] == [] and requests == []
    executor.assert_not_called()


@pytest.mark.parametrize("options", [
    ["--cwd", "ignored"],
    ["--policy-path", "ignored"],
    ["--codex-sessions-root", "ignored"],
    ["--copilot-state-root", "ignored"],
    ["--out", "ignored"],
    ["--accept-cmd-json", "ignored"],
    ["--accept-pattern", "ignored"],
    ["--require-output-text", "ignored"],
    ["--deterministic-cmd", "ignored"],
])
def test_scoped_agent_cli_rejects_operator_inputs_before_side_effects(capsys, options):
    with patch.object(dispatch, "select_route") as route, patch.object(dispatch, "_live_executor") as native:
        rc = dispatch.agent_main(["--task", "summary", "--platform", "codex", "--dry-run", *options])
    assert rc == 1 and "agent dispatch reserves" in json.loads(capsys.readouterr().out)["error"]
    route.assert_not_called()
    native.assert_not_called()


@pytest.mark.parametrize("flags", [
    ["--tool-grant", "write"],
    ["--tool-grant", "verify", "--allow-command", "pytest"],
    ["--allow-code-execution"],
])
def test_scoped_agent_cli_grant_flags_fail_closed_with_configured_transport(scoped_loopback, capsys, flags):
    requests, _, _ = scoped_loopback
    rc = dispatch.main(["--agent", "--task", "summary", "--platform", "codex", *flags])
    audit = json.loads(capsys.readouterr().out)
    assert rc == 2 and audit["hold_reason"] == "tool_grant_isolation_unavailable"
    assert audit["execution_mode"] == "scoped_agent" and audit["attempts"] == [] and requests == []


def test_scoped_dry_run_checks_dispatch_eligibility_without_sending_text(scoped_loopback, capsys, monkeypatch):
    requests, _, _ = scoped_loopback
    args = ["--task", "summary", "--platform", "codex", "--dry-run"]
    assert dispatch.agent_main(args) == 0
    eligible = json.loads(capsys.readouterr().out)
    assert eligible["status"] == "DRY_RUN" and eligible["tool_grant"] == "read"
    monkeypatch.delenv("MODEL_SELECT_SCOPED_READ_CODEX")
    assert dispatch.agent_main(args) == 2
    held = json.loads(capsys.readouterr().out)
    assert held["status"] == "HOLD" and held["hold_reason"] == "native_isolation_unavailable"
    assert requests == []


RECONCILED_FIELDS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "reasoningTokens", "aiu")


@pytest.mark.parametrize("platform", ["codex", "claude"])
def test_conflicting_normalized_and_provider_usage_remains_unknown(policy, platform):
    stdout = json.dumps({"type": "result", "usage": {"input_tokens": 12, "output_tokens": 3}})
    result = dispatch.dispatch_task(
        "summary", platform=platform, policy_path=policy,
        executor=scripted({"rc": 0, "stdout": stdout,
                           "usage": {"input_tokens": 2, "output_tokens": 3}}),
    )
    assert result["attempts"][0]["usage"]["input_tokens"] is None
    assert result["attempts"][0]["usage"]["output_tokens"] == 3


SUB_MODEL = "gpt-6-luna"


def _metric(usage, nano):
    return {"usage": dict(usage), "totalNanoAiu": nano}


def multi_agent_events(repo, *, tier="intelligence", agents=True, main_models=(COPILOT_MODEL,)):
    """Main agent on COPILOT_MODEL and one subagent on SUB_MODEL, shaped like
    the shutdown of the S45 K3 session (main gpt-6.1-terra, subagent gpt-6-luna)."""
    events = copilot_events(repo, tier=tier)
    events[2]["data"]["initiator"] = "main-agent"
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
    if "requested_profile" not in kwargs:
        kwargs.setdefault("account_mode", "auto_only")

    def run(command, **run_kwargs):
        copilot_state(state, tmp_path, events=events)
        return subprocess.CompletedProcess(command, 0, "answer", "")
    with patch.object(dispatch.uuid, "uuid4", return_value=COPILOT_SID), \
            patch.object(dispatch, "_run_native_command", side_effect=run) as mocked:
        result = dispatch.dispatch_task("summary", platform="copilot", cwd=tmp_path, policy_path=policy,
                                        copilot_state_root=state, **kwargs)
    return result, mocked


@pytest.mark.parametrize("attributed", [True, False])
def test_fusion_accounts_for_native_workers_without_second_dispatch(policy, tmp_path, native_copilot, attributed):
    events = multi_agent_events(tmp_path, tier=None, agents=attributed)
    events[0]["data"].update(selectedModel="fusion", fusionTier="high")
    result, run = run_copilot(policy, tmp_path, events, requested_profile="fusion:high",
                              available_profiles=["fusion:high"])
    run.assert_called_once()
    assert result["model_verified"] is attributed
    if attributed:
        assert result["status"] == "COMPLETED"
        attempt = result["attempts"][0]
        assert attempt["model_evidence"]["agents"]["8e3d7e45"]["models"].keys() == {SUB_MODEL}
        assert attempt["usage"]["input_tokens"] == COPILOT_USAGE["inputTokens"] * 11
        assert result["total_cost_usd"] is None
    else:
        assert result["status"] == "HOLD"


@pytest.mark.parametrize("profile", ["auto:balance", COPILOT_MODEL])
def test_auto_and_fixed_profiles_cannot_use_fusion_receipts(policy, tmp_path, native_copilot, profile):
    events = copilot_events(tmp_path, tier=None, selected="fusion")
    events[0]["data"]["fusionTier"] = "high"
    result, run = run_copilot(policy, tmp_path, events, requested_profile=profile,
                              available_profiles=[profile], account_mode="auto_only" if profile == "auto:balance" else "full")
    run.assert_called_once()
    assert result["status"] == "HOLD" and not result["model_verified"]
    assert result["hold_reason"] == "copilot_fusion_profile_mismatch"


def test_fusion_cannot_accept_an_injected_executor_or_bypass_scoped_isolation(policy):
    args = dict(platform="copilot", requested_profile="fusion:max", available_profiles=["fusion:max"],
                policy_path=policy)
    execute = Mock()
    result = dispatch.dispatch_task("fix the parser", executor=execute, **args)
    assert result["hold_reason"] == "copilot_fusion_native_required"
    execute.assert_not_called()
    with patch.object(dispatch, "_run_native_command") as run:
        restricted = dispatch.dispatch_task("fix the parser", tool_grant="read", **args)
    assert restricted["status"] == "HOLD" and not restricted["executed"]
    run.assert_not_called()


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


def test_missing_subagent_field_cannot_be_hidden_by_model_total(policy, tmp_path, native_copilot):
    events = multi_agent_events(tmp_path, tier="balance")
    subagent = events[-1]["data"]["agentMetrics"]["8e3d7e45"]["modelMetrics"][SUB_MODEL]["usage"]
    del subagent["cacheReadTokens"]
    result, _ = run_copilot(policy, tmp_path, events, task_kind="summary", max_escalations=0)
    assert result["status"] == "HOLD"
    assert not result["model_verified"]


def test_fixed_model_rejects_a_subagent_switch(policy, tmp_path, native_copilot):
    events = multi_agent_events(tmp_path, tier=None)
    events[0]["data"]["selectedModel"] = COPILOT_MODEL
    result, _ = run_copilot(policy, tmp_path, events, task_kind="summary", requested_profile=COPILOT_MODEL,
                            strict_profile=True, available_profiles=[COPILOT_MODEL])
    # R04: telemetry_verification_failed is "unknown", so it HOLDs with its own reason.
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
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



@pytest.mark.parametrize("marker", ["lifecycle", "parent", "initiator", "agent_id"])
def test_single_model_with_observed_subagent_and_no_agent_metrics_holds(policy, tmp_path, native_copilot, marker):
    events = copilot_events(tmp_path)
    if marker == "lifecycle":
        events.insert(1, {"type": "subagent.started", "data": {"agentName": "reviewer"}})
    elif marker == "agent_id":
        events[2]["agentId"] = "reviewer"
    elif marker == "initiator":
        events[2]["data"]["initiator"] = "sub-agent"
    else:
        events[1]["data"]["parentToolCallId"] = "call_1"
    result, run = run_copilot(policy, tmp_path, events, task_kind="summary", max_escalations=2)
    assert result["status"] == "HOLD" and result["hold_reason"] == "copilot_model_unattributed"
    assert not result["model_verified"] and result["final_effective_model"] is None
    assert result["escalation_count"] == 0 and not result["attempts"][0]["accepted"]
    run.assert_called_once()


@pytest.mark.parametrize("case", [
    "valid", "main_only", "empty_usage", "missing_usage", "unknown_agent", "extra_model",
])
def test_copilot_and_public_vscode_require_the_same_participant_coverage(
        policy, tmp_path, native_copilot, case):
    repo, state, _, transcript = vscode_fixture(tmp_path)
    events = copilot_events(repo)
    events[2]["data"]["initiator"] = "main-agent"
    events.insert(1, {"type": "subagent.started", "agentId": "sub-1", "data": {"agentName": "reviewer"}})
    events.insert(2, {"type": "subagent.started", "agentId": "sub-2", "data": {"agentName": "editor"}})
    agents = {
        "main": {"modelMetrics": {COPILOT_MODEL: {"usage": COPILOT_USAGE}}},
        "sub-1": {"agentName": "reviewer", "modelMetrics": {COPILOT_MODEL: {
            "usage": {key: 0 for key in COPILOT_USAGE},
        }}},
        "sub-2": {"agentName": "editor", "modelMetrics": {COPILOT_MODEL: {
            "usage": {key: 0 for key in COPILOT_USAGE},
        }}},
    }
    if case == "main_only":
        del agents["sub-1"], agents["sub-2"]
    elif case == "empty_usage":
        agents["sub-1"]["modelMetrics"][COPILOT_MODEL]["usage"] = {}
    elif case == "missing_usage":
        del agents["sub-1"]["modelMetrics"][COPILOT_MODEL]["usage"]
    elif case == "unknown_agent":
        agents["sub-3"] = agents.pop("sub-2")
    elif case == "extra_model":
        agents["sub-1"]["modelMetrics"][SUB_MODEL] = {"usage": COPILOT_USAGE}
    events[-1]["data"]["agentMetrics"] = agents
    write_jsonl(transcript, events)

    result, run = run_copilot(policy, repo, events, task_kind="summary", max_escalations=1)
    run.assert_called_once()
    verifier = dispatch.verify_vscode_session_telemetry(
        repo, COPILOT_SID, expected_profile="auto:balance", copilot_state_root=state,
    )
    if case == "valid":
        assert result["status"] == "COMPLETED" and result["model_verified"]
        assert verifier["verified"] and verifier["model_verified"]
        assert result["attempts"][0]["usage"]["input_tokens"] == verifier["usage"]["input_tokens"] == 12
        assert verifier["model_evidence"]["agents"].keys() == {"main", "sub-1", "sub-2"}
    else:
        assert result["status"] == "HOLD" and result["hold_reason"] == "copilot_model_unattributed"
        assert not result["model_verified"] and result["escalation_count"] == 0
        assert not verifier["verified"] and not verifier["model_verified"]
        assert "copilot_model_unattributed" in verifier["reason"]


@pytest.mark.parametrize("case", [
    "valid", "valid_invocation_usage", "valid_unlabeled_main", "wrong_agent_usage", "wrong_main_usage",
    "under_settled_unlabeled_main", "under_settled_unmarked_usage", "ambiguous_usage", "conflicting_agent_ids",
    "string_settlement", "boolean_settlement",
])
def test_copilot_and_public_vscode_reconcile_legacy_agent_usage(
        policy, tmp_path, native_copilot, case):
    repo, state, _, transcript = vscode_fixture(tmp_path)
    events = copilot_events(repo)
    events[2]["agentId"] = "main"
    events.insert(3, {
        "type": "assistant.usage",
        "data": {"agentId": "sub-1", "model": COPILOT_MODEL, "inputTokens": 20, "outputTokens": 0},
    })
    main_usage = dict(COPILOT_USAGE)
    sub_usage = {"inputTokens": 20, "outputTokens": 0, "cacheReadTokens": 0, "reasoningTokens": 0}
    settled_usage = {**COPILOT_USAGE, "inputTokens": 32}
    if case == "valid_invocation_usage":
        subagent_event = events[3]["data"]
        del subagent_event["agentId"]
        subagent_event.update(parentToolCallId="task-1", inputTokens=9)
        events.insert(3, {"type": "subagent.started", "agentId": "sub-1", "data": {
            "agentName": "reviewer", "parentToolCallId": "task-1",
        }})
        events.insert(5, {"type": "assistant.usage", "data": {**subagent_event, "inputTokens": 11}})
    elif case in ("valid_unlabeled_main", "under_settled_unlabeled_main",
                  "under_settled_unmarked_usage", "ambiguous_usage"):
        del events[2]["agentId"]
        if case in ("valid_unlabeled_main", "under_settled_unlabeled_main"):
            events[2]["data"]["initiator"] = "main-agent"
        if case.startswith("under_settled"):
            settled_usage["inputTokens"], main_usage["inputTokens"] = 31, 11
    elif case == "conflicting_agent_ids":
        events[3]["agentId"] = "main"
    elif case == "wrong_agent_usage":
        main_usage["inputTokens"], sub_usage["inputTokens"] = 32, 0
    elif case == "wrong_main_usage":
        settled_usage["inputTokens"] = 33
        main_usage["inputTokens"] = 13
    elif case == "string_settlement":
        settled_usage["inputTokens"] = "32"
    elif case == "boolean_settlement":
        settled_usage["outputTokens"] = True
    events[-1]["data"] = {
        "modelMetrics": {COPILOT_MODEL: {"usage": settled_usage}},
        "agentMetrics": {
            "main": {"modelMetrics": {COPILOT_MODEL: {"usage": main_usage}}},
            "sub-1": {"agentName": "reviewer", "modelMetrics": {COPILOT_MODEL: {"usage": sub_usage}}},
        },
    }
    write_jsonl(transcript, events)

    result, run = run_copilot(policy, repo, events, task_kind="summary", max_escalations=1)
    run.assert_called_once()
    verifier = dispatch.verify_vscode_session_telemetry(
        repo, COPILOT_SID, expected_profile="auto:balance", copilot_state_root=state,
    )
    if case in ("valid", "valid_invocation_usage", "valid_unlabeled_main"):
        assert result["status"] == "COMPLETED" and result["model_verified"]
        assert verifier["verified"] and verifier["model_verified"]
        assert verifier["usage"]["input_tokens"] == 32
    else:
        assert result["status"] == "HOLD" and not result["model_verified"]
        assert result["escalation_count"] == 0 and not result["attempts"][0]["accepted"]
        assert not verifier["verified"] and not verifier["model_verified"]
        assert "copilot_model_unattributed" in result["attempts"][0]["telemetry_error"]
        assert "copilot_model_unattributed" in verifier["reason"]


@pytest.mark.parametrize("bad", ["7", True, None, -1])
@pytest.mark.parametrize("field", ["cacheWriteTokens", "aiu", "totalNanoAiu"])
@pytest.mark.parametrize("source", ["observed", "settled"])
def test_copilot_and_public_vscode_reject_malformed_optional_usage(
        policy, tmp_path, native_copilot, bad, field, source):
    repo, state, _, transcript = vscode_fixture(tmp_path)
    events = copilot_events(repo)
    if source == "observed":
        events[2]["data"][field] = bad
    else:
        usage = events[-1]["data"]["modelMetrics"][COPILOT_MODEL]["usage"]
        events[-1]["data"]["modelMetrics"][COPILOT_MODEL]["usage"] = {**usage, field: bad}
    write_jsonl(transcript, events)

    result, run = run_copilot(policy, repo, events, task_kind="summary", max_escalations=1)
    run.assert_called_once()
    assert result["status"] == "HOLD" and not result["model_verified"]
    assert result["escalation_count"] == 0
    verifier = dispatch.verify_vscode_session_telemetry(repo, COPILOT_SID, copilot_state_root=state)
    assert not verifier["verified"] and not verifier["model_verified"]


@pytest.mark.parametrize("moved_field", [None, *RECONCILED_FIELDS])
def test_copilot_and_public_vscode_reconcile_observations_on_each_model(
        policy, tmp_path, native_copilot, moved_field):
    repo, state, _, transcript = vscode_fixture(tmp_path)
    events = multi_agent_events(repo, tier="balance")
    settlement = events[-1]["data"]
    models = settlement["modelMetrics"]
    main = models[COPILOT_MODEL]["usage"]
    reviewer = models[SUB_MODEL]["usage"]
    main["cacheWriteTokens"], reviewer["cacheWriteTokens"] = 0, 7
    main["aiu"], reviewer["aiu"] = 0.25, 0.75
    models[COPILOT_MODEL].pop("totalNanoAiu")
    models[SUB_MODEL].pop("totalNanoAiu")
    events[2]["data"].update(main)
    events.insert(-1, {"type": "assistant.usage", "agentId": "8e3d7e45",
                       "data": {"model": SUB_MODEL, **reviewer}})
    if moved_field:
        # Keep the overall total and settlement partition consistent while moving
        # a measurement to the wrong participant and model.
        main[moved_field] += reviewer[moved_field]
        reviewer[moved_field] = 0
    agents = settlement["agentMetrics"]
    agents["main"]["modelMetrics"] = {COPILOT_MODEL: copy.deepcopy(models[COPILOT_MODEL])}
    agents["8e3d7e45"]["modelMetrics"] = {SUB_MODEL: copy.deepcopy(models[SUB_MODEL])}
    write_jsonl(transcript, events)

    result, run = run_copilot(policy, repo, events, task_kind="summary", max_escalations=1)
    run.assert_called_once()
    verifier = dispatch.verify_vscode_session_telemetry(
        repo, COPILOT_SID, expected_profile="auto:balance", copilot_state_root=state,
    )
    if moved_field is None:
        assert result["status"] == "COMPLETED" and result["model_verified"]
        assert verifier["verified"] and verifier["model_verified"]
        for evidence in (result["attempts"][0], verifier):
            assert evidence["effective_model"] == COPILOT_MODEL
            assert evidence["usage"]["input_tokens"] == 132
            assert evidence["usage"]["cache_write_tokens"] == 7
            assert evidence["usage"]["nano_aiu"] == 1_000_000_000
    else:
        assert result["status"] == "HOLD" and not result["model_verified"]
        assert result["escalation_count"] == 0
        assert not verifier["verified"] and not verifier["model_verified"]

@pytest.mark.parametrize("stdout, normalized, expected", [
    ('{"type":"turn.completed","usage":{"cost_usd":0.1}}\n{"type":"turn.completed","usage":{"cost_usd":0.2}}', {"cost_usd": 0.3}, 0.3),
    ('{"type":"result","cost_usd":0.10000000000000001,"total_cost_usd":0.1}', {}, None),
    ('{"type":"result","total_cost_usd":0.3,"modelUsage":{"a":{"costUSD":0.1},"b":{"costUSD":0.2}}}', {}, 0.3),
    ('{"type":"result","total_cost_usd":0.30000000000000001,"modelUsage":{"a":{"costUSD":0.1},"b":{"costUSD":0.2}}}', {}, None),
])
def test_cost_decimal_text_is_reconciled_exactly(stdout, normalized, expected):
    _, usage = dispatch._observations({"stdout": stdout, "usage": normalized})
    assert usage["cost_usd"] == expected


def test_native_jsonl_preserves_decimal_text(tmp_path):
    path = tmp_path / "usage.jsonl"
    path.write_text('{"cost_usd":0.10000000000000001}\n', encoding="utf-8")
    event, = dispatch._read_jsonl(path)
    assert str(event["cost_usd"]) == "0.10000000000000001"

# D1-D7 (2026-12-09) passed kinds such as integration or ui; they were dropped
# without a trace and the route showed only a text-based T2. An unrecognized
# kind must stay visible, and common engineering kinds must be recognized.
def test_unrecognized_task_kind_is_named_in_the_reason():
    assert dispatch.classify_task_tier("Implement the decoder", task_kind="pcie_magic") == (
        "T2", "description: T2; unrecognized task_kind: pcie_magic")


@pytest.mark.parametrize("kind", ["spec_analysis", "integration", "performance", "ui"])
def test_common_engineering_kinds_are_explicit_t2_and_l2_raises_them(kind):
    assert dispatch.classify_task_tier("opaque", task_kind=kind) == ("T2", f"task_kind: {kind}")
    assert dispatch.classify_task_tier("opaque", task_kind=kind, risk_level="L2")[0] == "T3"
