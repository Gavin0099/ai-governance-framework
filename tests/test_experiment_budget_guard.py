"""D3 budget guard cases; all paid callables are local mocks, so no call costs money.

Behaviour source: governance_tools/experiment_budget_guard.py's documented
contract (TESTING.md 7.4). These are contract tests, not a reproduction of the
original overrun incident: that runner is not in this repository, so the
incident's shape is not evidence available here.
"""

import builtins
import importlib
import importlib.machinery
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from governance_tools.experiment_budget_guard import (
    BudgetCap,
    BudgetExceededError,
    ExperimentBudgetGuard,
    ImportSideEffectError,
    require_main_entrypoint,
)


def test_import_has_no_side_effects(monkeypatch, capsys):
    # Preload source and dependencies: Python's import loader itself reads files.
    # Still perform a fresh import, but supply its compiled code from memory so
    # every I/O below would originate in module execution, not source loading.
    name = "governance_tools.experiment_budget_guard"
    path = Path(__file__).parent.parent / "governance_tools" / "experiment_budget_guard.py"
    code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
    original_get_code = importlib.machinery.SourceFileLoader.get_code

    def get_code(loader, fullname):
        return code if fullname == name else original_get_code(loader, fullname)

    probes = []
    with monkeypatch.context() as patch:
        # Import also assigns the child module on its package; restore that too.
        patch.setattr(sys.modules["governance_tools"], "experiment_budget_guard", sys.modules[name])
        patch.delitem(sys.modules, name)
        patch.setattr(importlib.machinery.SourceFileLoader, "get_code", get_code)
        for owner, attr in (
            (builtins, "open"), (io, "open"), (os, "open"),
            (os, "system"), (subprocess, "Popen"), (subprocess, "run"),
            (subprocess, "call"), (socket, "socket"),
            (socket, "create_connection"), (builtins, "print"),
        ):
            probe = Mock(side_effect=AssertionError(f"import attempted {attr}"))
            patch.setattr(owner, attr, probe)
            probes.append(probe)
        imported = importlib.import_module(name)
        assert callable(imported.ExperimentBudgetGuard)
        assert all(probe.call_count == 0 for probe in probes)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "cap_key,estimate_key,cap,excess",
    [
        ("max_usd", "estimated_usd", 1.0, 1e-9),
        ("max_premium_requests", "estimated_premium_requests", 4.0, 1.0),
    ],
)
def test_exact_boundary_allowed_and_excess_blocks_before_callable(
    cap_key, estimate_key, cap, excess,
):
    allowed = ExperimentBudgetGuard(**{cap_key: cap})
    paid = Mock(return_value="local result")
    assert allowed.run_guarded(paid, **{estimate_key: cap}) == "local result"
    assert paid.call_count == 1
    assert allowed.snapshot()["exhausted"] is True

    blocked = ExperimentBudgetGuard(**{cap_key: cap})
    never_paid = Mock()
    with pytest.raises(BudgetExceededError):
        blocked.run_guarded(never_paid, **{estimate_key: cap + excess}, label="over cap")
    assert never_paid.call_count == 0
    assert blocked.call_count == 0
    assert blocked.spent_usd == blocked.spent_premium_requests == 0.0
    assert blocked.audit_log[0]["event"] == "blocked"
    assert blocked.audit_log[0]["label"] == "over cap"


def test_four_premium_calls_pass_and_fifth_never_executes():
    guard = ExperimentBudgetGuard(BudgetCap(max_premium_requests=4.0))
    paid = Mock(return_value="local result")
    for index in range(4):
        guard.run_guarded(paid, estimated_premium_requests=1.0, label=f"call {index + 1}")
    assert guard.spent_premium_requests == 4.0
    assert guard.call_count == paid.call_count == 4
    with pytest.raises(BudgetExceededError):
        guard.run_guarded(paid, estimated_premium_requests=1.0, label="fifth")
    assert guard.call_count == paid.call_count == 4
    assert [event["event"] for event in guard.audit_log] == ["spent"] * 4 + ["blocked"]
    assert guard.snapshot()["remaining_premium_requests"] == 0.0


@pytest.mark.parametrize("cap_key", ["max_usd", "max_premium_requests"])
def test_exhausted_cap_blocks_even_zero_estimate(cap_key):
    guard = ExperimentBudgetGuard(**{cap_key: 0.0})
    paid = Mock()
    with pytest.raises(BudgetExceededError):
        guard.run_guarded(paid)
    assert paid.call_count == guard.call_count == 0
    assert guard.audit_log[0]["event"] == "blocked"


def test_either_of_two_caps_can_block_and_unconfigured_dimension_is_unlimited():
    for estimates in ({"estimated_usd": 2.0}, {"estimated_premium_requests": 3.0}):
        guard = ExperimentBudgetGuard(max_usd=1.0, max_premium_requests=2.0)
        paid = Mock()
        with pytest.raises(BudgetExceededError):
            guard.run_guarded(paid, **estimates)
        assert paid.call_count == 0
    guard = ExperimentBudgetGuard(max_usd=1.0)
    guard.run_guarded(Mock(), estimated_premium_requests=100.0)
    assert guard.spent_premium_requests == 100.0
    assert guard.snapshot()["remaining_premium_requests"] is None


INVALID = [True, False, -1.0, float("nan"), float("inf"), -float("inf"), "1", None]


@pytest.mark.parametrize("invalid", INVALID[:-1])
@pytest.mark.parametrize("cap_key", ["max_usd", "max_premium_requests"])
def test_invalid_caps_rejected(invalid, cap_key):
    with pytest.raises(ValueError):
        BudgetCap(**{cap_key: invalid})
    with pytest.raises(ValueError):
        ExperimentBudgetGuard(**{cap_key: invalid})


def test_missing_or_conflicting_cap_configuration_rejected():
    with pytest.raises(ValueError):
        BudgetCap()
    with pytest.raises(ValueError):
        ExperimentBudgetGuard()
    with pytest.raises(ValueError):
        ExperimentBudgetGuard(BudgetCap(max_usd=1.0), max_usd=2.0)
    with pytest.raises(ValueError):
        ExperimentBudgetGuard(True)


@pytest.mark.parametrize("invalid", INVALID)
@pytest.mark.parametrize("dimension", ["usd", "premium_requests"])
def test_invalid_estimates_never_invoke_callable_or_mutate_state(invalid, dimension):
    guard = ExperimentBudgetGuard(max_usd=10.0)
    before = guard.snapshot()
    paid = Mock()
    with pytest.raises(ValueError):
        guard.run_guarded(paid, **{f"estimated_{dimension}": invalid})
    assert paid.call_count == 0
    assert guard.snapshot() == before


@pytest.mark.parametrize("invalid", INVALID)
@pytest.mark.parametrize("dimension", ["usd", "premium_requests"])
def test_invalid_actual_spend_is_atomic(invalid, dimension):
    guard = ExperimentBudgetGuard(max_usd=10.0)
    guard.record_spend(actual_usd=1.0, actual_premium_requests=1.0)
    before = guard.snapshot()
    amounts = {"actual_usd": 2.0, "actual_premium_requests": 2.0}
    amounts[f"actual_{dimension}"] = invalid
    with pytest.raises(ValueError):
        guard.record_spend(**amounts)
    assert guard.snapshot() == before


def test_actual_extraction_records_actuals_and_preserves_result():
    guard = ExperimentBudgetGuard(max_usd=5.0, max_premium_requests=4.0)
    result = {"usd": 0.75, "premium": 0.5, "answer": "local fixture"}
    assert guard.run_guarded(
        lambda: result, estimated_usd=2.0, estimated_premium_requests=1.0,
        extract_actual=lambda value: {
            "actual_usd": value["usd"], "actual_premium_requests": value["premium"],
        }, label="actuals",
    ) is result
    assert guard.spent_usd == 0.75
    assert guard.spent_premium_requests == 0.5
    assert guard.call_count == 1
    assert guard.audit_log[0]["label"] == "actuals"


def test_record_spend_summary_and_overrun_block_next_call():
    guard = ExperimentBudgetGuard(max_usd=1.0)
    summary = guard.record_spend(actual_usd=1.25, actual_premium_requests=0.5)
    assert summary == {
        "max_usd": 1.0, "max_premium_requests": None,
        "spent_usd": 1.25, "spent_premium_requests": 0.5, "call_count": 1,
        "unknown_spend_calls": 0,
        "remaining_usd": 0.0, "remaining_premium_requests": None, "exhausted": True,
    }
    paid = Mock()
    with pytest.raises(BudgetExceededError):
        guard.run_guarded(paid)
    assert paid.call_count == 0
    assert guard.call_count == 1
    assert json.loads(json.dumps(summary, allow_nan=False)) == summary


def test_callable_failure_propagates_without_inventing_spend():
    guard = ExperimentBudgetGuard(max_usd=1.0)
    failure = RuntimeError("local failure")
    paid = Mock(side_effect=failure)
    extractor = Mock()
    before = guard.snapshot()
    with pytest.raises(RuntimeError) as raised:
        guard.run_guarded(paid, estimated_usd=0.5, extract_actual=extractor)
    assert raised.value is failure
    assert paid.call_count == 1
    assert extractor.call_count == 0
    assert guard.snapshot() == before


def test_invalid_extracted_spend_fails_closed_after_payment():
    """A completed call whose spend cannot be recorded exhausts the budget.

    The call already cost money, so the guard must not return to a clean state:
    an unknown amount cannot be shown to fit under the cap.
    """
    guard = ExperimentBudgetGuard(max_usd=1.0)
    paid = Mock(return_value="fixture")
    with pytest.raises(ValueError):
        guard.run_guarded(paid, extract_actual=lambda _: {"actual_usd": float("nan")})
    assert paid.call_count == 1
    assert guard.call_count == 1
    assert guard.unknown_spend_calls == 1
    assert guard.audit_log[-1]["event"] == "unknown_spend"
    assert guard.snapshot()["exhausted"] is True

    later = Mock()
    with pytest.raises(BudgetExceededError):
        guard.run_guarded(later, estimated_usd=0.0)
    assert later.call_count == 0


def test_raising_extractor_fails_closed_and_propagates():
    """The documented extractor-exception path is the same unknown-spend path."""
    guard = ExperimentBudgetGuard(max_usd=1.0)
    failure = KeyError("usd")
    paid = Mock(return_value={"unexpected": "payload"})
    with pytest.raises(KeyError) as raised:
        guard.run_guarded(paid, estimated_usd=0.9, label="arm-a",
                          extract_actual=lambda result: {"actual_usd": result["usd"]})
    assert raised.value.args == failure.args
    assert paid.call_count == 1
    assert guard.unknown_spend_calls == 1
    event = guard.audit_log[-1]
    assert event["event"] == "unknown_spend"
    assert event["label"] == "arm-a"
    assert event["error_type"] == "KeyError"
    assert guard.snapshot()["exhausted"] is True


def test_extractor_returning_unexpected_keys_fails_closed():
    """A stray key is a clear error, not a TypeError from keyword collision."""
    guard = ExperimentBudgetGuard(max_premium_requests=4.0)
    paid = Mock(return_value="fixture")
    with pytest.raises(ValueError, match="unexpected keys: label"):
        guard.run_guarded(paid, estimated_premium_requests=1.0,
                          extract_actual=lambda _: {"actual_usd": 0.1, "label": "x"})
    assert paid.call_count == 1
    assert guard.unknown_spend_calls == 1
    assert guard.snapshot()["exhausted"] is True


def test_extractor_returning_non_mapping_fails_closed():
    guard = ExperimentBudgetGuard(max_premium_requests=4.0)
    paid = Mock(return_value="fixture")
    with pytest.raises(ValueError, match="must return a dict"):
        guard.run_guarded(paid, estimated_premium_requests=1.0,
                          extract_actual=lambda _: ("actual_usd", 1.0))
    assert paid.call_count == 1
    assert guard.unknown_spend_calls == 1
    assert guard.snapshot()["exhausted"] is True


def test_base_exception_from_extractor_still_fails_closed():
    """BaseException is caught deliberately: a Ctrl-C after payment loses the
    same money as an extractor raising, so narrowing this to Exception would
    reopen the hole. The original exception must reach the caller unchanged.
    """
    for sentinel in (KeyboardInterrupt(), SystemExit(), BaseException()):
        guard = ExperimentBudgetGuard(max_usd=1.0)
        paid = Mock(return_value="fixture")

        def extractor(_result, exc=sentinel):
            raise exc

        with pytest.raises(BaseException) as raised:
            guard.run_guarded(paid, estimated_usd=0.5, extract_actual=extractor)
        assert raised.value is sentinel
        assert paid.call_count == 1
        assert guard.unknown_spend_calls == 1
        assert guard.snapshot()["exhausted"] is True

        later = Mock()
        with pytest.raises(BudgetExceededError):
            guard.run_guarded(later, estimated_usd=0.0)
        assert later.call_count == 0


def test_unknown_spend_event_reports_the_closed_state_it_created():
    """The event is built after the counters move, so it is self-consistent.

    An event saying the guard is still open, on the very call that closed it,
    would make the audit trail disagree with the guard.
    """
    guard = ExperimentBudgetGuard(max_usd=1.0)
    paid = Mock(return_value="fixture")
    with pytest.raises(ValueError):
        guard.run_guarded(paid, estimated_usd=0.5, label="arm-b",
                          extract_actual=lambda _: {"actual_usd": float("nan")})
    event = guard.audit_log[-1]
    assert event["exhausted"] is True
    assert event["call_count"] == 1
    assert event["unknown_spend_calls"] == 1
    assert event == guard.snapshot()["audit_log"][-1]


def test_exhausted_guard_reports_no_budget_remaining():
    """A closed guard must not report a positive remainder in its snapshot."""
    guard = ExperimentBudgetGuard(max_usd=10.0)
    guard.record_spend(actual_usd=2.0, label="known")
    assert guard.snapshot()["remaining_usd"] == 8.0
    paid = Mock(return_value="fixture")
    with pytest.raises(ValueError):
        guard.run_guarded(paid, estimated_usd=1.0, label="unknown",
                          extract_actual=lambda _: {"actual_usd": float("nan")})
    snapshot = guard.snapshot()
    assert snapshot["exhausted"] is True
    assert snapshot["remaining_usd"] == 0.0
    assert snapshot["spent_usd"] == 2.0
    assert guard.audit_log[-1]["remaining_usd"] == 0.0


def test_exhausted_guard_reports_no_premium_requests_remaining():
    guard = ExperimentBudgetGuard(max_premium_requests=5.0)
    guard.record_spend(actual_premium_requests=1.0, label="known")
    assert guard.snapshot()["remaining_premium_requests"] == 4.0
    paid = Mock(return_value="fixture")
    with pytest.raises(ValueError):
        guard.run_guarded(paid, estimated_premium_requests=1.0,
                          extract_actual=lambda _: {"actual_premium_requests": -1.0})
    snapshot = guard.snapshot()
    assert snapshot["exhausted"] is True
    assert snapshot["remaining_premium_requests"] == 0.0
    assert snapshot["spent_premium_requests"] == 1.0
    # An unconfigured cap stays None: "no cap set" is not "nothing left".
    assert snapshot["remaining_usd"] is None
    assert snapshot["max_usd"] is None


def test_unaccountable_call_is_visible_in_snapshot_totals():
    """The audit trail keeps the unknown-spend call recoverable, not erased."""
    guard = ExperimentBudgetGuard(max_usd=10.0)
    guard.record_spend(actual_usd=2.0, label="known")
    paid = Mock(return_value={"unexpected": "payload"})
    with pytest.raises(KeyError):
        guard.run_guarded(paid, estimated_usd=3.0, label="unknown",
                          extract_actual=lambda result: {"actual_usd": result["usd"]})
    snapshot = guard.snapshot()
    assert snapshot["spent_usd"] == 2.0
    assert snapshot["unknown_spend_calls"] == 1
    assert snapshot["call_count"] == 2
    assert snapshot["exhausted"] is True
    assert [event["event"] for event in snapshot["audit_log"]] == ["spent", "unknown_spend"]


def test_finite_estimates_whose_sum_overflows_still_block_before_call():
    guard = ExperimentBudgetGuard(max_usd=1.7e308)
    guard.record_spend(actual_usd=1e308)
    paid = Mock()
    with pytest.raises(BudgetExceededError):
        guard.run_guarded(paid, estimated_usd=1e308)
    assert paid.call_count == 0
    assert guard.call_count == 1
    assert guard.audit_log[-1]["event"] == "blocked"
    json.dumps(guard.snapshot(), allow_nan=False)


def test_actual_total_overflow_is_rejected_atomically():
    guard = ExperimentBudgetGuard(max_premium_requests=10.0)
    guard.record_spend(actual_usd=1e308)
    before = guard.snapshot()
    with pytest.raises(ValueError):
        guard.record_spend(actual_usd=1e308)
    assert guard.snapshot() == before


@pytest.mark.parametrize("method", ["check_before_call", "record_spend"])
def test_invalid_label_is_rejected_without_mutation(method):
    guard = ExperimentBudgetGuard(max_usd=1.0)
    before = guard.snapshot()
    with pytest.raises(ValueError):
        getattr(guard, method)(label=object())
    assert guard.snapshot() == before


def test_entrypoint_guard_rejects_runner_executed_through_import():
    """Constructed case: the named module is hypothetical, not a repo runner."""
    paid = Mock()
    runner = (
        "require_main_entrypoint(__name__)\n"
        "for _ in range(2):\n"
        "    paid()\n"
    )
    with pytest.raises(ImportSideEffectError, match="run_d_copilot_ab"):
        exec(runner, {
            "__name__": "run_d_copilot_ab",
            "require_main_entrypoint": require_main_entrypoint, "paid": paid,
        })
    assert paid.call_count == 0
    assert issubclass(ImportSideEffectError, RuntimeError)


@pytest.mark.parametrize(
    "name,allow_direct", [("__main__", False), ("run_d_copilot_ab", True)],
)
def test_entrypoint_guard_allows_main_or_explicit_override(name, allow_direct):
    assert require_main_entrypoint(name, allow_direct=allow_direct) is None


def test_snapshot_json_is_deterministic_and_detached():
    def replay():
        guard = ExperimentBudgetGuard(max_usd=2.0, max_premium_requests=2.0)
        guard.run_guarded(Mock(), estimated_usd=0.5, estimated_premium_requests=1.0)
        with pytest.raises(BudgetExceededError):
            guard.check_before_call(estimated_usd=2.0, label="blocked")
        return guard

    guard = replay()
    snapshot = guard.snapshot()
    payload = json.dumps(snapshot, allow_nan=False)
    assert payload == json.dumps(guard.snapshot(), allow_nan=False)
    assert payload == json.dumps(replay().snapshot(), allow_nan=False)
    assert json.loads(payload) == snapshot
    assert snapshot["remaining_usd"] == 1.5
    assert snapshot["remaining_premium_requests"] == 1.0
    assert snapshot["exhausted"] is False
    snapshot["audit_log"][0]["event"] = "tampered"
    snapshot["spent_usd"] = 999.0
    log = guard.audit_log
    log.clear()
    assert json.dumps(guard.snapshot(), allow_nan=False) == payload
