"""Spec: classify rejected attempts; escalate only on confirmed capability failure (O300 Batch 2 R04).

Owner decision 2026-12-10, aligned with ``.agent/model-routing.md`` "Replacement
and hold" (escalate only on concrete capability evidence; diagnose environment
and permission failures on their own evidence). Observed case: Antigravity T2
answered correctly but omitted the ``VERDICT:`` line and was escalated to T3.

Contract for ``model_select_dispatch.dispatch_task``. Every rejected attempt gets
``failure_class``; classes are evaluated in this order (case-insensitive):

1. ``permission``: rc != 0 and stderr has ``PermissionError``, ``permission denied``,
   ``access is denied``, ``EACCES``, ``EPERM``, ``unauthorized``, ``forbidden`` or
   HTTP ``401``/``403``.  -> HOLD ``permission_denied`` at once, no retry.
2. ``dependency``: rc != 0 and stderr has ``ModuleNotFoundError``, ``No module named``,
   ``FileNotFoundError``, ``command not found``,
   ``is not recognized as an internal or external command`` or ``ENOENT``.
   -> HOLD ``environment_dependency_missing``, no retry.
3. ``transient``: rc != 0 and stderr has ``ECONNRESET``, ``ECONNREFUSED``, ``ETIMEDOUT``,
   ``Could not resolve host``, ``Temporary failure in name resolution`` or HTTP
   ``502``/``503``/``504``.  -> one same-tier retry with the original task text.
4. ``format``: rc == 0 and the acceptance reason starts with ``format:`` (declared
   ``--format-pattern`` / ``cli_acceptance_check(format_patterns=...)``).
   -> one same-tier retry; the task text gains a reminder naming the format.
5. ``capability``: rc == 0 and an explicit rejection such as a content pattern
   miss (``acceptance_pattern_missing:``), ``acceptance_command_failed:``, or
   a custom reason. Verifier infrastructure failures fall under ``unknown``.
   -> existing strict / escalation logic, unchanged.
6. ``unknown``: everything else (rc != 0 without a signal above, executor exceptions
   without a signal, ``acceptance_command_timeout``, ``acceptance_check_error:``,
   ``telemetry_verification_failed:``, HTTP 429 / rate limits).
   -> HOLD ``unclassified_failure``; never escalates.

Retry budget: one same-tier retry per task, shared by ``transient`` and ``format``.
A second transient/format failure HOLDs as ``transient_environment_failure_persisted``
/ ``format_failure_persisted``. The same route (tier and profile) is reused and
``escalation_count`` does not change. The audit always carries
``same_tier_retry_count`` (0 or 1).

Unchanged: unconfirmed dispatch (``dispatch_uncertain``) HOLDs before
classification (the completion-event requirement is not relaxed); scoped-read and
telemetry HOLDs come first; a strict explicit profile still HOLDs as
``strict_profile_escalation_blocked`` on a capability failure, while
permission/dependency/unknown HOLD with their own reason. A deterministic T0
route (no model) is never retried or HOLDed by classification: its exit status is
the product verdict (Common Flow repairs on FAILED).
"""
import copy
import subprocess
from unittest.mock import Mock, patch

import pytest

from governance_tools import model_select_dispatch as dispatch

POLICY = """# Model Routing

## Task Routing Table

Use the authorized task tiers.

## Replacement and hold

Use authorized replacements; hold when none exists.
"""
VERDICT = "VERDICT: (ACCEPT|CHANGES_REQUESTED)"


@pytest.fixture(autouse=True)
def model_clis(monkeypatch):
    monkeypatch.setenv("MODEL_SELECT_CLAUDE_BIN", "claude.cmd")
    monkeypatch.setenv("MODEL_SELECT_CODEX_BIN", "codex.cmd")


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "model-routing.md"
    path.write_text(POLICY, encoding="utf-8")
    return path


def obs(model="gpt-6-luna", *, rc=0, stdout="answer", stderr=None):
    return {"rc": rc, "stdout": stdout, "stderr": ("" if rc == 0 else "failed") if stderr is None else stderr,
            "effective_model": model,
            "usage": {"input_tokens": 12, "output_tokens": 3, "cache_read_tokens": 4,
                      "reasoning_tokens": 2, "cost_usd": 0.25, "duration_ms": 10}}


def scripted(*results):
    return Mock(side_effect=copy.deepcopy(results))


def missing_verdict(attempt):
    return (True, None) if "VERDICT: ACCEPT" in attempt["stdout"] else (
        False, f"format: missing pattern {VERDICT}")


def run(policy, executor, acceptance=missing_verdict, **kwargs):
    with patch.object(dispatch, "escalate_route", wraps=dispatch.escalate_route) as escalate:
        result = dispatch.dispatch_task("Summarize input", platform="codex", policy_path=policy,
                                        executor=executor, acceptance_check=acceptance, **kwargs)
    return result, escalate


def missing_verdict(attempt):
    return (True, None) if "VERDICT: ACCEPT" in attempt["stdout"] else (
        False, f"format: missing pattern {VERDICT}")


# --- format ---------------------------------------------------------------

def test_format_failure_reasks_same_tier_with_reminder_and_completes(policy):
    executor = scripted(obs(stdout="looks good"), obs(stdout="looks good\nVERDICT: ACCEPT"))
    result, escalate = run(policy, executor)
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 0
    assert result["same_tier_retry_count"] == 1 and result["final_tier"] == "T1"
    assert result["attempts"][0]["route"] == result["attempts"][1]["route"]
    assert result["attempts"][0]["failure_class"] == "format"
    assert "failure_class" not in result["attempts"][1]
    first, second = (call.args[1] for call in executor.call_args_list)
    assert first == "Summarize input" and second.startswith("Summarize input") and VERDICT in second
    escalate.assert_not_called()


def test_builtin_format_pattern_drives_same_tier_reask(policy):
    check = dispatch.cli_acceptance_check(format_patterns=[VERDICT])
    result, escalate = run(policy, scripted(obs(stdout="ok"), obs(stdout="VERDICT: ACCEPT")), acceptance=check)
    assert result["status"] == "COMPLETED" and result["attempts"][0]["failure_class"] == "format"
    escalate.assert_not_called()


def test_builtin_format_pattern_reports_format_before_content():
    check = dispatch.cli_acceptance_check([r"line 18"], format_patterns=[VERDICT])
    assert check({"stdout": "line 18"}) == (False, f"format: missing pattern {VERDICT}")
    assert check({"stdout": "VERDICT: ACCEPT"}) == (False, "acceptance_pattern_missing: line 18")
    assert check({"stdout": "VERDICT: ACCEPT\nline 18"}) == (True, None)


def test_repeated_format_failure_holds_without_escalation(policy):
    executor = scripted(obs(stdout="no"), obs(stdout="still no"), obs(stdout="VERDICT: ACCEPT"))
    result, escalate = run(policy, executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "format_failure_persisted"
    assert executor.call_count == 2 and result["escalation_count"] == 0
    escalate.assert_not_called()


# --- permission and dependency: HOLD at once --------------------------------

PERMISSION = ["PermissionError: [Errno 13] Permission denied: 'x'", "Error: Access is denied.",
              "request failed: 403 Forbidden", "HTTP 401 Unauthorized", "EACCES: open failed",
              "EPERM: operation not permitted"]
DEPENDENCY = ["ModuleNotFoundError: No module named 'yaml'",
              "FileNotFoundError: [WinError 2] The system cannot find the file specified",
              "'codex' is not recognized as an internal or external command", "bash: gh: command not found",
              "spawn codex ENOENT"]


@pytest.mark.parametrize("stderr", PERMISSION)
def test_permission_failure_holds_immediately(policy, stderr):
    result, escalate = run(policy, scripted(obs(rc=1, stderr=stderr), obs()), acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "permission_denied"
    assert len(result["attempts"]) == 1 and result["attempts"][0]["failure_class"] == "permission"
    assert result["same_tier_retry_count"] == 0 and result["escalation_count"] == 0
    escalate.assert_not_called()


@pytest.mark.parametrize("stderr", DEPENDENCY)
def test_missing_dependency_holds_without_retry(policy, stderr):
    result, escalate = run(policy, scripted(obs(rc=1, stderr=stderr), obs()), acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "environment_dependency_missing"
    assert len(result["attempts"]) == 1 and result["attempts"][0]["failure_class"] == "dependency"
    escalate.assert_not_called()


def test_executor_exception_with_dependency_signal_holds(policy):
    executor = Mock(side_effect=[FileNotFoundError("CLI missing"), copy.deepcopy(obs())])
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "environment_dependency_missing"
    assert executor.call_count == 1
    escalate.assert_not_called()


def test_permission_is_checked_before_dependency(policy):
    stderr = "PermissionError: denied while loading; ModuleNotFoundError: No module named 'x'"
    result, _ = run(policy, scripted(obs(rc=1, stderr=stderr)), acceptance=None)
    assert result["attempts"][0]["failure_class"] == "permission"


# --- transient: one retry only when positively recoverable ------------------

TRANSIENT = ["ConnectionError: ECONNRESET", "connect ECONNREFUSED 127.0.0.1:443", "read ETIMEDOUT",
             "fatal: unable to access: Could not resolve host: github.com",
             "Temporary failure in name resolution", "HTTP 502 Bad Gateway", "503 Service Unavailable",
             "upstream returned 504"]


@pytest.mark.parametrize("stderr", TRANSIENT)
def test_transient_failure_retries_once_with_original_task(policy, stderr):
    executor = scripted(obs(rc=1, stderr=stderr), obs())
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "COMPLETED" and result["same_tier_retry_count"] == 1
    assert result["attempts"][0]["failure_class"] == "transient"
    assert [call.args[1] for call in executor.call_args_list] == ["Summarize input", "Summarize input"]
    assert result["attempts"][0]["route"] == result["attempts"][1]["route"]
    escalate.assert_not_called()


def test_repeated_transient_failure_holds(policy):
    executor = scripted(obs(rc=1, stderr="ECONNRESET"), obs(rc=1, stderr="ECONNRESET"), obs())
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "transient_environment_failure_persisted"
    assert executor.call_count == 2
    escalate.assert_not_called()


@pytest.mark.parametrize("stderr", ["HTTP 429 Too Many Requests", "rate limit exceeded"])
def test_rate_limit_is_not_transient_and_holds_unclassified(policy, stderr):
    result, escalate = run(policy, scripted(obs(rc=1, stderr=stderr), obs()), acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert len(result["attempts"]) == 1
    escalate.assert_not_called()


def test_retry_budget_is_shared_between_format_and_transient(policy):
    acceptance = Mock(side_effect=[(False, f"format: missing pattern {VERDICT}"), (True, None)])
    executor = scripted(obs(stdout="x"), obs(rc=1, stderr="ECONNRESET"), obs())
    result, escalate = run(policy, executor, acceptance=acceptance)
    assert result["status"] == "HOLD" and result["hold_reason"] == "transient_environment_failure_persisted"
    assert executor.call_count == 2 and result["same_tier_retry_count"] == 1
    escalate.assert_not_called()


# --- capability: the only class that escalates -----------------------------

@pytest.mark.parametrize("reason", ["acceptance_pattern_missing: most severe", "acceptance_command_failed: 1",
                                    "source fidelity failure"])
def test_explicit_rejection_is_capability_and_escalates(policy, reason):
    acceptance = Mock(side_effect=[(False, reason), (True, None)])
    result, escalate = run(policy, scripted(obs(), obs("gpt-6.1-terra")), acceptance=acceptance)
    assert result["attempts"][0]["failure_class"] == "capability"
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 1
    assert result["same_tier_retry_count"] == 0 and escalate.call_count == 1


def test_capability_after_format_retry_escalates(policy):
    acceptance = Mock(side_effect=[(False, f"format: missing pattern {VERDICT}"), (False, "wrong answer"), (True, None)])
    result, _ = run(policy, scripted(obs(), obs(), obs("gpt-6.1-terra")), acceptance=acceptance)
    assert [a["failure_class"] for a in result["attempts"][:2]] == ["format", "capability"]
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 1 and result["final_tier"] == "T2"


def test_strict_profile_capability_failure_keeps_strict_hold(policy):
    acceptance = Mock(return_value=(False, "wrong answer"))
    result, escalate = run(policy, scripted(obs()), acceptance=acceptance,
                           requested_profile="gpt-6-luna", strict_profile=True)
    assert result["status"] == "HOLD" and result["hold_reason"] == "strict_profile_escalation_blocked"
    escalate.assert_not_called()


# --- unknown: HOLD, never escalate ----------------------------------------

def test_unrecognized_nonzero_exit_holds_unclassified(policy):
    result, escalate = run(policy, scripted(obs(rc=7), obs("gpt-6.1-terra")), acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert result["attempts"][0]["failure_class"] == "unknown"
    assert len(result["attempts"]) == 1 and result["escalation_count"] == 0
    escalate.assert_not_called()


def test_unrecognized_executor_exception_holds_unclassified(policy):
    executor = Mock(side_effect=[RuntimeError("boom"), copy.deepcopy(obs())])
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert executor.call_count == 1
    escalate.assert_not_called()


def test_acceptance_check_error_holds_unclassified(policy):
    def broken(attempt):
        raise RuntimeError("check crashed")
    result, escalate = run(policy, scripted(obs(), obs()), acceptance=broken)
    assert result["attempts"][0]["acceptance_reason"].startswith("acceptance_check_error:")
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    escalate.assert_not_called()


def test_acceptance_command_timeout_holds_without_escalating(policy):
    command = ["validate-response"]
    check = dispatch.cli_acceptance_check(command=command, timeout_seconds=30)
    executor = scripted(obs(), obs("gpt-6.1-terra"))
    with patch.object(
        dispatch, "_run_native_command", side_effect=subprocess.TimeoutExpired(command, 30)
    ):
        result, escalate = run(policy, executor, acceptance=check, max_escalations=1)

    assert result["escalation_count"] == 0
    assert result["same_tier_retry_count"] == 0
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    assert executor.call_count == 1
    attempt, = result["attempts"]
    assert attempt["acceptance_reason"] == "acceptance_command_timeout"
    assert attempt["failure_class"] == "unknown"
    escalate.assert_not_called()


def test_telemetry_verification_failure_holds_unclassified(policy):
    bad = {**obs(), "telemetry_error": "ValueError: usage mismatch"}
    result, escalate = run(policy, scripted(bad, obs()), acceptance=None)
    assert result["attempts"][0]["acceptance_reason"].startswith("telemetry_verification_failed:")
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"
    escalate.assert_not_called()


def test_strict_profile_unknown_failure_holds_with_its_own_reason(policy):
    result, _ = run(policy, scripted(obs(rc=7)), acceptance=None, requested_profile="gpt-6-luna", strict_profile=True)
    assert result["status"] == "HOLD" and result["hold_reason"] == "unclassified_failure"


# --- unchanged boundaries --------------------------------------------------

def test_dispatch_uncertain_still_holds_before_classification(policy):
    uncertain = {**obs(rc=1, stderr="native dispatch timed out"), "dispatch_uncertain": True}
    result, escalate = run(policy, scripted(uncertain, obs()), acceptance=None)
    assert result["status"] == "HOLD" and len(result["attempts"]) == 1
    assert result["hold_reason"] != "unclassified_failure" and result["same_tier_retry_count"] == 0
    escalate.assert_not_called()


def test_accepted_first_attempt_reports_zero_retries(policy):
    result, _ = run(policy, scripted(obs(stdout="VERDICT: ACCEPT")))
    assert result["status"] == "COMPLETED" and result["same_tier_retry_count"] == 0
    assert "failure_class" not in result["attempts"][0]


def test_cli_format_pattern_is_reserved_for_operators(capsys):
    with patch.object(dispatch, "_live_executor") as execute:
        rc = dispatch.main(["--task", "Summarize input", "--platform", "codex", "--agent", "--tool-grant", "read",
                            "--format-pattern", VERDICT])
    assert rc != 0 and "agent dispatch reserves" in capsys.readouterr().out
    execute.assert_not_called()


def test_deterministic_t0_failure_keeps_product_verdict(policy):
    executor = scripted({**obs("deterministic", rc=1, stderr="1 failed"), "usage": None}, obs("deterministic"))
    result = dispatch.dispatch_task("run tests", platform="codex", task_kind="test_run", policy_path=policy,
                                    max_escalations=0, deterministic_cmd=["python", "-m", "pytest"], executor=executor)
    assert result["status"] == "FAILED" and executor.call_count == 1
    assert result["hold_reason"] is None and result["same_tier_retry_count"] == 0
    assert result["attempts"][0]["failure_class"] == "unknown"
