"""O300 Batch 2 W15-W17 spec: one bounded re-dispatch after a stalled native Codex call.

Observed (#487, 2026-12-10, units cf-s9b-1 and cf-s9b-2):
    Both implement dispatches ended HOLD with stderr "native dispatch timed out".
    The Codex rollouts show the provider stream stalled before ``response.completed``:
    run 1 stopped writing after a reasoning item 22 s in; run 2 wrote the final
    answer (a complete patch) but never got ``token_usage_record``/``token_count``
    /``task_complete``. The CLI then sat idle until the dispatcher's 300 s limit
    (orchestrator_native_work._CODEX_TIMEOUT), which equals Codex's own default
    stream idle timeout, so Codex's built-in stream retry could never fire.
    The only recovery was a brand-new packet run by the controller.

Owner decision kept: the completion-event requirement is NOT relaxed. A rollout
that has a final answer but no completion event is still not accepted.

Change points (smallest)
    1. governance_tools/model_select_dispatch.py ``_run_bounded_codex``: on timeout
       stop the whole native process tree (reuse ``_stop_native_process_tree``) and
       raise ``subprocess.TimeoutExpired`` when the tree stop was confirmed, or
       ``_NativeProcessTreeUnconfirmed`` when it was not. ``_live_executor``'s
       bounded-Codex timeout result keeps rc 1, stderr "native dispatch timed out"
       and ``dispatch_uncertain`` True, and adds ``process_tree_stopped``
       (True only when the stop was confirmed).
    2. governance_tools/orchestrator_delivery.py, ``implement_patch`` branch of
       ``dispatch``: a TIMEOUT failure is a request_patch HOLD whose
       ``audit["attempts"][-1]`` has stderr starting with "native dispatch timed out"
       AND ``process_tree_stopped is True``. On a timeout failure the same dispatch
       makes exactly ONE more request_patch call with the identical task, tier,
       profile, allowed_paths and excluded_sessions, only when
       route["budget_remaining"] >= 2 * profile["estimated_cost"].
       The receipt records ``dispatch_timeout_retry`` =
       {"attempts": 2, "first_error": "native dispatch timed out", "first_attempt":
       {route, rc, dispatch_uncertain, process_tree_stopped} of the stalled attempt}.
    * At most one extra request per dispatch whatever the cause: a timeout retry
      followed by a malformed patch, or a format retry followed by a timeout, ends
      HOLD after exactly two requests.
    * Unconfirmed tree stop, any other HOLD reason, or a second timeout -> HOLD as
      today, with no further request.
    * No change to Run State statuses, request_patch's acceptance contract, or the
      completion-event requirement.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from governance_tools import model_select_dispatch as dispatch
from governance_tools import orchestrator_delivery as delivery
from tests.test_orchestrator_delivery import (  # noqa: F401  (product is a fixture)
    accept_review, advance, make_plan, native_completed, patch, product,
)
from tests.test_orchestrator_patch_format_retry import MALFORMED, _plan_with_budget


def timed_out(stopped=True, stderr="native dispatch timed out"):
    attempt = {"rc": 1, "stderr": stderr, "dispatch_uncertain": True, "accepted": False,
               "acceptance_reason": "executor_exit: 1"}
    if stopped is not None:
        attempt["process_tree_stopped"] = stopped
    return {"status": "HOLD", "reason": "executor_exit: 1", "session_id": None, "transport": None,
            "patch": None, "audit": {"status": "HOLD", "hold_reason": "codex_dispatch_unconfirmed",
                                     "attempts": [attempt]}}


def _run(product, monkeypatch, replies, budget=None):
    plan = make_plan(product) if budget is None else _plan_with_budget(product, budget)
    git_exe = shutil.which("git")
    calls, reviews = [], []

    def sandbox(_cwd, _git, command=None, *, scratch=None):
        return command if command is not None else [git_exe, "rev-parse", "HEAD"]

    def implement(*, task, allowed_paths, **kwargs):
        calls.append({"task": task, "allowed_paths": allowed_paths, **kwargs})
        reply = replies[min(len(calls), len(replies)) - 1]
        if isinstance(reply, dict):
            return reply
        return native_completed(f"implementer-{len(calls)}", patch=reply)

    def review(*, target, evidence_refs, task_id, **kwargs):
        reviews.append(target)
        return accept_review("independent-reviewer", task_id, target, evidence_refs)

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    result = advance(product, plan)
    stages = {item["stage"]: item for item in result["advance"]["routes"]}
    return result, stages, calls, reviews


def _receipt(product, result, stage="implement"):
    attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == stage)
    return json.loads((product[0] / attempt["evidence_ref"]).read_text(encoding="utf-8"))


def test_timeout_then_valid_patch_completes_with_one_identical_extra_request(product, monkeypatch):
    result, stages, calls, reviews = _run(product, monkeypatch, [timed_out(), patch(1, 2)])
    assert len(calls) == 2
    assert stages["implement"]["status"] == "COMPLETED"
    assert stages["review"]["status"] == "COMPLETED" and len(reviews) == 1
    for key in ("task", "tier", "profile", "allowed_paths", "excluded_sessions"):
        assert calls[1][key] == calls[0][key]
    receipt = _receipt(product, result)
    retry = receipt["dispatch_timeout_retry"]
    assert (retry["attempts"], retry["first_error"]) == (2, "native dispatch timed out")
    # Review P3: the stalled first attempt stays in the receipt, not only a constant.
    assert retry["first_attempt"] == {"route": None, "rc": 1, "dispatch_uncertain": True,
                                      "process_tree_stopped": True}
    assert (product[1] / "counter.txt").read_bytes() == b"2\n"


def test_two_timeouts_hold_after_exactly_two_requests(product, monkeypatch):
    result, stages, calls, _ = _run(product, monkeypatch, [timed_out(), timed_out()])
    assert len(calls) == 2
    assert stages["implement"]["status"] == "HOLD"
    assert stages["review"]["status"] != "COMPLETED"
    assert _receipt(product, result)["dispatch_timeout_retry"]["attempts"] == 2


@pytest.mark.parametrize("stopped", [False, None])
def test_unconfirmed_process_tree_stop_is_not_retried(product, monkeypatch, stopped):
    result, stages, calls, _ = _run(product, monkeypatch, [timed_out(stopped=stopped), patch(1, 2)])
    assert len(calls) == 1
    assert stages["implement"]["status"] == "HOLD"
    assert "dispatch_timeout_retry" not in _receipt(product, result)


def test_other_uncertain_holds_are_not_retried(product, monkeypatch):
    other = timed_out(stderr="codex_dispatch_unconfirmed")
    _, stages, calls, _ = _run(product, monkeypatch, [other, patch(1, 2)])
    assert len(calls) == 1 and stages["implement"]["status"] == "HOLD"


def test_exhausted_budget_blocks_the_timeout_retry(product, monkeypatch):
    _, stages, calls, _ = _run(product, monkeypatch, [timed_out(), patch(1, 2)], budget=1)
    assert len(calls) == 1 and stages["implement"]["status"] == "HOLD"


def test_timeout_retry_then_malformed_patch_gets_no_third_request(product, monkeypatch):
    _, stages, calls, _ = _run(product, monkeypatch, [timed_out(), MALFORMED, patch(1, 2)])
    assert len(calls) == 2 and stages["implement"]["status"] == "HOLD"


def test_format_retry_then_timeout_gets_no_third_request(product, monkeypatch):
    _, stages, calls, _ = _run(product, monkeypatch, [MALFORMED, timed_out(), patch(1, 2)])
    assert len(calls) == 2 and stages["implement"]["status"] == "HOLD"


def test_final_answer_without_completion_event_is_still_not_accepted():
    # Owner decision: the rollout from #487 run 2 had the final patch but no
    # turn.completed. Acceptance must keep rejecting that shape.
    from governance_tools import orchestrator_native_work as work
    stdout = json.dumps({"type": "thread.started", "thread_id": "01a25e3c-9aef-76a1-8d2b-785b1c55aaaa"}) + "\n"
    stdout += json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                                                               "text": '{"task_id":"t","patch":"x"}'}}) + "\n"
    with pytest.raises(ValueError):
        work._native_result({"stdout": stdout}, frozenset(), 10_000)


SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


def test_bounded_codex_timeout_with_confirmed_tree_stop_raises_plain_timeout(tmp_path, monkeypatch):
    # Deterministic stand-in: inside a Codex sandbox taskkill cannot confirm the
    # stop (observed in O300 B2 c1 run 1), so the real stopper is not used here.
    stops = []

    def stop(process):
        stops.append(process.pid)
        process.kill()
        process.wait(timeout=5)
        return True

    monkeypatch.setattr(dispatch, "_stop_native_process_tree", stop)
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        dispatch._run_bounded_codex(SLEEPER, "", tmp_path, timeout=1)
    assert not isinstance(caught.value, dispatch._NativeProcessTreeUnconfirmed)
    assert len(stops) == 1


def test_bounded_codex_timeout_with_unconfirmed_tree_stop_raises_unconfirmed(tmp_path, monkeypatch):
    def stop(process):
        process.kill()
        process.wait(timeout=5)
        return False

    monkeypatch.setattr(dispatch, "_stop_native_process_tree", stop)
    with pytest.raises(dispatch._NativeProcessTreeUnconfirmed):
        dispatch._run_bounded_codex(SLEEPER, "", tmp_path, timeout=1)


CODEX_ROUTE = {"effective_profile": "gpt-6.1-terra", "effective_effort": "medium", "tier": "T2",
               "platform": "codex"}


@pytest.mark.parametrize("error, stopped", [
    (subprocess.TimeoutExpired(["codex"], 1), True),
    (dispatch._NativeProcessTreeUnconfirmed(["codex"], 1), False),
])
def test_live_executor_reports_whether_the_stalled_tree_was_stopped(tmp_path, monkeypatch, error, stopped):
    monkeypatch.setenv("MODEL_SELECT_CODEX_BIN", sys.executable)

    def bounded(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(dispatch, "_run_bounded_codex", bounded)
    result = dispatch._live_executor(CODEX_ROUTE, "task", cwd=tmp_path, deterministic_cmd=None, timeout=1)
    assert result["rc"] == 1 and result["dispatch_uncertain"] is True
    assert result["stderr"] == "native dispatch timed out"
    assert result["process_tree_stopped"] is stopped


# PR #490 review (Codex bot P2): subprocess.run used to kill the child on ANY
# exception from the wait. With Popen + start_new_session the POSIX child no
# longer gets the terminal's SIGINT, so a KeyboardInterrupt (or any other
# non-timeout exception) during the wait must stop the native process tree
# with _stop_native_process_tree before the exception propagates unchanged.

@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_interrupted_bounded_codex_wait_stops_the_tree_and_reraises(tmp_path, monkeypatch, error):
    stops = []
    popen = subprocess.Popen

    class Interrupted:
        def __init__(self, *args, **kwargs):
            self.real = popen(SLEEPER, stdin=kwargs["stdin"], stdout=kwargs["stdout"],
                              stderr=kwargs["stderr"], cwd=kwargs.get("cwd"))
            self.pid = self.real.pid

        def wait(self, timeout=None):
            raise error()

        def kill(self):
            self.real.kill()

    def stop(process):
        stops.append(process.pid)
        process.real.kill()
        process.real.wait(timeout=5)
        return True

    monkeypatch.setattr(dispatch.subprocess, "Popen", Interrupted)
    monkeypatch.setattr(dispatch, "_stop_native_process_tree", stop)
    with pytest.raises(error):
        dispatch._run_bounded_codex(["codex"], "", tmp_path, timeout=30)
    assert len(stops) == 1
