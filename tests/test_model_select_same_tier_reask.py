"""Spec: non-capability failures re-ask once at the same tier (O300 Batch 2 R04).

Owner decision 2026-12-10: a format failure, an environment failure or a
permission failure is not evidence that the model is too weak, so it must not
escalate to a stronger (more expensive) tier. Observed case: Antigravity T2
answered a review correctly but omitted the ``VERDICT:`` line; the dispatcher
escalated to T3 xhigh (22 generations, 5.66M cache-read) and failed the same way.

Contract pinned here, for ``model_select_dispatch.dispatch_task``:

* Every rejected attempt carries ``failure_class``: one of ``format``,
  ``environment``, ``permission`` or ``capability``. Accepted attempts carry none.
  - ``format``: the executor exited 0 and the acceptance reason starts with
    ``format:``. The built-in check reports a missing *format* pattern
    (``cli_acceptance_check(format_patterns=...)``, CLI ``--format-pattern``) as
    ``format: missing pattern <regex>``; custom checks use the same prefix.
    A missing *content* pattern (``--accept-pattern``) stays
    ``acceptance_pattern_missing: ...`` and is a capability failure, because a
    content check (for example "most severe finding is line 18") measures
    answer quality, not layout.
  - ``permission``: non-zero exit or executor exception whose stderr names a
    permission/authorization denial (``PermissionError``, ``permission denied``,
    ``access is denied``, ``EACCES``, ``EPERM``, ``unauthorized``, ``forbidden``,
    HTTP 401/403).
  - ``environment``: non-zero exit or executor exception whose stderr names a
    missing tool/module or a network failure (``FileNotFoundError``,
    ``ModuleNotFoundError``, ``No module named``, ``command not found``,
    ``is not recognized as an internal or external command``, ``ENOENT``,
    ``ConnectionError``, ``ECONNRESET``, ``ECONNREFUSED``, ``Could not resolve host``).
  - ``capability``: every other rejection (unchanged behaviour: escalate).
  Permission is checked before environment.
* A non-capability failure re-asks ONCE per task with the same route (same
  tier, same profile); ``escalation_count`` does not change. A format re-ask
  appends a reminder naming the missing format to the original task text;
  environment and permission re-asks reuse the original task text.
* If the re-ask is accepted the task COMPLETES at the original tier.
* If the re-ask fails with a non-capability class again, the task HOLDs with
  ``hold_reason == f"{failure_class}_failure_persisted"`` and never escalates.
* If the re-ask fails with ``capability``, normal escalation resumes.
* The audit always carries ``same_tier_retry_count`` (0 or 1).
* A strict explicit profile may use the same-tier re-ask (the profile does not
  change); after it, strict behaviour is unchanged.
* Unconfirmed dispatch (``dispatch_uncertain``) still HOLDs immediately with no
  re-ask: the completion-event requirement is not relaxed.
"""
import copy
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


def test_format_failure_reasks_same_tier_with_reminder_and_completes(policy):
    executor = scripted(obs(stdout="looks good"), obs(stdout="looks good\nVERDICT: ACCEPT"))
    result, escalate = run(policy, executor)
    assert result["status"] == "COMPLETED"
    assert result["escalation_count"] == 0 and result["escalated"] is False
    assert result["same_tier_retry_count"] == 1
    assert result["initial_tier"] == result["final_tier"] == "T1"
    routes = [a["route"] for a in result["attempts"]]
    assert routes[0] == routes[1] and routes[0]["effective_profile"] == "gpt-6-luna"
    assert result["attempts"][0]["failure_class"] == "format"
    assert "failure_class" not in result["attempts"][1]
    first_task, second_task = (call.args[1] for call in executor.call_args_list)
    assert first_task == "Summarize input"
    assert second_task.startswith("Summarize input") and second_task != first_task
    assert VERDICT in second_task
    escalate.assert_not_called()


def test_custom_format_reason_prefix_is_a_format_failure(policy):
    acceptance = Mock(side_effect=[(False, "format: missing JSON block"), (True, None)])
    result, escalate = run(policy, scripted(obs(), obs()), acceptance=acceptance)
    assert result["status"] == "COMPLETED" and result["same_tier_retry_count"] == 1
    assert result["attempts"][0]["failure_class"] == "format"
    escalate.assert_not_called()


def test_repeated_format_failure_holds_without_escalation(policy):
    executor = scripted(obs(stdout="no verdict"), obs(stdout="still no verdict"), obs(stdout="VERDICT: ACCEPT"))
    result, escalate = run(policy, executor)
    assert result["status"] == "HOLD" and result["hold_reason"] == "format_failure_persisted"
    assert executor.call_count == 2 and result["escalation_count"] == 0
    assert result["final_tier"] == "T1" and result["same_tier_retry_count"] == 1
    assert [a["failure_class"] for a in result["attempts"]] == ["format", "format"]
    escalate.assert_not_called()


@pytest.mark.parametrize("stderr,expected", [
    ("PermissionError: [Errno 13] Permission denied: 'x'", "permission"),
    ("Error: Access is denied.", "permission"),
    ("request failed: 403 Forbidden", "permission"),
    ("HTTP 401 Unauthorized", "permission"),
    ("EACCES: open failed", "permission"),
    ("FileNotFoundError: [WinError 2] The system cannot find the file specified", "environment"),
    ("ModuleNotFoundError: No module named 'yaml'", "environment"),
    ("'codex' is not recognized as an internal or external command", "environment"),
    ("bash: gh: command not found", "environment"),
    ("fatal: unable to access: Could not resolve host: github.com", "environment"),
    ("ConnectionError: ECONNRESET", "environment"),
])
def test_environment_and_permission_failures_reask_original_task_then_complete(policy, stderr, expected):
    executor = scripted(obs(rc=1, stderr=stderr), obs())
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 0
    assert result["same_tier_retry_count"] == 1
    assert result["attempts"][0]["failure_class"] == expected
    assert [call.args[1] for call in executor.call_args_list] == ["Summarize input", "Summarize input"]
    assert result["attempts"][0]["route"] == result["attempts"][1]["route"]
    escalate.assert_not_called()


def test_executor_exception_with_environment_signal_is_environment(policy):
    executor = Mock(side_effect=[FileNotFoundError("CLI missing"), copy.deepcopy(obs())])
    result, escalate = run(policy, executor, acceptance=None)
    assert result["attempts"][0]["failure_class"] == "environment"
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 0
    escalate.assert_not_called()


@pytest.mark.parametrize("stderr,cls", [
    ("PermissionError: denied", "permission"), ("ModuleNotFoundError: No module named 'yaml'", "environment")])
def test_repeated_environment_or_permission_failure_holds(policy, stderr, cls):
    executor = scripted(obs(rc=1, stderr=stderr), obs(rc=1, stderr=stderr), obs())
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "HOLD" and result["hold_reason"] == f"{cls}_failure_persisted"
    assert executor.call_count == 2 and result["escalation_count"] == 0
    escalate.assert_not_called()


def test_capability_failure_still_escalates_without_reask(policy):
    executor = scripted(obs(rc=7), obs("gpt-6.1-terra"))
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 1
    assert result["same_tier_retry_count"] == 0
    assert result["attempts"][0]["failure_class"] == "capability"
    assert result["final_tier"] == "T2" and escalate.call_count == 1


def test_capability_rejection_reason_escalates(policy):
    acceptance = Mock(side_effect=[(False, "source fidelity failure"), (True, None)])
    result, escalate = run(policy, scripted(obs(), obs("gpt-6.1-terra")), acceptance=acceptance)
    assert result["attempts"][0]["failure_class"] == "capability"
    assert result["escalation_count"] == 1 and result["same_tier_retry_count"] == 0


def test_reask_then_capability_failure_resumes_escalation(policy):
    acceptance = Mock(side_effect=[(False, f"format: missing pattern {VERDICT}"),
                                   (False, "wrong answer"), (True, None)])
    executor = scripted(obs(), obs(), obs("gpt-6.1-terra"))
    result, escalate = run(policy, executor, acceptance=acceptance)
    assert result["status"] == "COMPLETED" and executor.call_count == 3
    assert [a["failure_class"] for a in result["attempts"][:2]] == ["format", "capability"]
    assert result["same_tier_retry_count"] == 1 and result["escalation_count"] == 1
    assert result["final_tier"] == "T2"


def test_reask_budget_is_once_per_task(policy):
    # format at T1 (re-ask), capability at T1 (escalate), format at T2: no second re-ask -> HOLD.
    acceptance = Mock(side_effect=[(False, f"format: missing pattern {VERDICT}"), (False, "wrong answer"),
                                   (False, f"format: missing pattern {VERDICT}"), (True, None)])
    executor = scripted(obs(), obs(), obs("gpt-6.1-terra"), obs("gpt-6.1-terra"))
    result, _ = run(policy, executor, acceptance=acceptance)
    assert result["status"] == "HOLD" and result["hold_reason"] == "format_failure_persisted"
    assert executor.call_count == 3 and result["same_tier_retry_count"] == 1
    assert result["escalation_count"] == 1 and result["final_tier"] == "T2"


def test_max_escalations_zero_still_allows_same_tier_reask(policy):
    executor = scripted(obs(stdout="x"), obs(stdout="VERDICT: ACCEPT"))
    result, _ = run(policy, executor, max_escalations=0)
    assert result["status"] == "COMPLETED" and result["same_tier_retry_count"] == 1


def test_strict_profile_may_reask_same_profile_then_holds_as_before(policy):
    executor = scripted(obs(stdout="x"), obs(stdout="y"))
    result, escalate = run(policy, executor, requested_profile="gpt-6-luna", strict_profile=True)
    assert executor.call_count == 2 and result["same_tier_retry_count"] == 1
    assert result["status"] == "HOLD" and result["hold_reason"] == "format_failure_persisted"
    assert {a["route"]["effective_profile"] for a in result["attempts"]} == {"gpt-6-luna"}
    escalate.assert_not_called()


def test_dispatch_uncertain_still_holds_immediately_without_reask(policy):
    uncertain = {**obs(rc=1, stderr="native dispatch timed out"), "dispatch_uncertain": True}
    executor = scripted(uncertain, obs())
    result, escalate = run(policy, executor, acceptance=None)
    assert result["status"] == "HOLD" and executor.call_count == 1
    assert result["same_tier_retry_count"] == 0
    escalate.assert_not_called()


def test_accepted_first_attempt_reports_zero_retries(policy):
    result, _ = run(policy, scripted(obs(stdout="VERDICT: ACCEPT")))
    assert result["status"] == "COMPLETED" and result["same_tier_retry_count"] == 0
    assert "failure_class" not in result["attempts"][0]


def test_builtin_format_pattern_reports_format_before_content():
    check = dispatch.cli_acceptance_check([r"line 18"], format_patterns=[VERDICT])
    assert check({"stdout": "line 18"}) == (False, f"format: missing pattern {VERDICT}")
    assert check({"stdout": "VERDICT: ACCEPT"}) == (False, "acceptance_pattern_missing: line 18")
    assert check({"stdout": "VERDICT: ACCEPT\nline 18"}) == (True, None)
    assert dispatch.cli_acceptance_check(format_patterns=[VERDICT]) is not None


def test_builtin_format_pattern_drives_same_tier_reask(policy):
    executor = scripted(obs(stdout="looks good"), obs(stdout="VERDICT: ACCEPT"))
    check = dispatch.cli_acceptance_check(format_patterns=[VERDICT])
    result, escalate = run(policy, executor, acceptance=check)
    assert result["status"] == "COMPLETED" and result["same_tier_retry_count"] == 1
    assert result["attempts"][0]["failure_class"] == "format" and result["escalation_count"] == 0
    escalate.assert_not_called()


def test_missing_content_pattern_is_capability_and_escalates(policy):
    executor = scripted(obs(stdout="ranked line 18 as MEDIUM"), obs("gpt-6.1-terra", stdout="most severe: line 18"))
    check = dispatch.cli_acceptance_check([r"most severe\D{0,20}18"])
    result, escalate = run(policy, executor, acceptance=check)
    assert result["attempts"][0]["failure_class"] == "capability"
    assert result["status"] == "COMPLETED" and result["escalation_count"] == 1
    assert result["same_tier_retry_count"] == 0


def test_cli_format_pattern_is_reserved_for_operators(capsys):
    with patch.object(dispatch, "_live_executor") as execute:
        rc = dispatch.main(["--task", "Summarize input", "--platform", "codex", "--agent", "--tool-grant", "read",
                            "--format-pattern", VERDICT])
    assert rc != 0 and "agent dispatch reserves" in capsys.readouterr().out
    execute.assert_not_called()
