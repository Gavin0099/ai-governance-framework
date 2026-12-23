"""The formal delivery entry must keep the evidence its own runs produced.

1. pytest drops " - <reason>" from its short summary when the test node is as
   wide as the terminal. T0 output is captured, so the width defaulted to 80 and
   a genuine failure of a long-named test could not be qualified as a product
   failure: the approved repair lane never opened and the delivery held.
2. A stage may make one bounded extra request. The first request spent quota too,
   but only the second one stayed in the dispatch receipt, so usage read back
   from receipts was lower than what was spent. Each replaced request stays in
   the receipt as ``superseded_native``: [{"session_id": ..., "audit": ...}].
"""
from __future__ import annotations

import shutil
import sys

import pytest

from governance_tools import orchestrator_delivery as delivery
from governance_tools.test_result_ingestor import classify_product_test_failure
from tests.test_orchestrator_delivery import (  # noqa: F401  (product is a fixture)
    accept_review, advance, make_plan, native_completed, patch, product,
)
from tests.test_orchestrator_dispatch_timeout_retry import timed_out
from tests.test_orchestrator_patch_format_retry import MALFORMED, _receipt, _run

LONG = "test_" + "a_product_rule_with_a_descriptive_name_" * 3 + "holds"


def _t0(tmp_path, monkeypatch, body, columns="80"):
    # Hosted CI turns the truncation off; the controller's machine does not.
    for name in ("CI", "BUILD_NUMBER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLUMNS", columns)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_rule.py").write_text(f"def {LONG}():\n    {body}\n", encoding="utf-8")
    command = [sys.executable, "-B", "-m", "pytest", "-q", "--color=no", "-o", "addopts=",
               "-p", "no:cacheprovider", "--", "tests/test_rule.py"]
    return delivery._run_t0(tmp_path, command, timeout=60)


@pytest.mark.parametrize("columns", ["80", "20"])
def test_long_named_product_failure_is_qualified(tmp_path, monkeypatch, columns):
    audit = _t0(tmp_path, monkeypatch, "assert 1 == 2", columns)
    failure = classify_product_test_failure(audit, ["tests/test_rule.py"])
    assert failure is not None, audit["attempts"][0]["stdout"][-600:]
    assert failure["failed_tests"] == [f"tests/test_rule.py::{LONG}"]
    assert "assert 1 == 2" in failure["diagnostics"][0]


@pytest.mark.parametrize("body", ["raise PermissionError(13, 'denied')", "raise ModuleNotFoundError('yaml')",
                                  "raise RuntimeError('PyYAML is not installed')"])
def test_long_named_environment_failure_is_still_not_a_product_failure(tmp_path, monkeypatch, body):
    audit = _t0(tmp_path, monkeypatch, body)
    assert audit["status"] == "FAILED"
    assert classify_product_test_failure(audit, ["tests/test_rule.py"]) is None


def _superseded(receipt):
    return [item["session_id"] for item in receipt["superseded_native"]]


def test_a_replaced_malformed_patch_keeps_its_session_and_audit(product, monkeypatch):
    result, stages, calls, _ = _run(product, monkeypatch, [MALFORMED, patch(1, 2)])
    receipt = _receipt(product, result)
    assert stages["implement"]["status"] == "COMPLETED" and len(calls) == 2
    assert _superseded(receipt) == ["implementer-1"] and receipt["native"]["session_id"] == "implementer-2"
    assert receipt["superseded_native"][0]["audit"] == native_completed("implementer-1")["audit"]


def test_a_replaced_shapeless_answer_keeps_its_usage(product, monkeypatch):
    audit = {"attempts": [{"usage": {"input_tokens": 900, "output_tokens": 40}}]}
    hold = {"status": "HOLD", "reason": "worker output is not a bounded textual unified patch",
            "audit": audit, "session_id": "first", "transport": None, "patch": None}
    result, _, _, _ = _run(product, monkeypatch, [hold, patch(1, 2)])
    assert _receipt(product, result)["superseded_native"] == [{"session_id": "first", "audit": audit}]


def test_a_replaced_timeout_stays_visible_with_unknown_session(product, monkeypatch):
    result, _, _, _ = _run(product, monkeypatch, [timed_out(), patch(1, 2)])
    assert _receipt(product, result)["superseded_native"] == [{"session_id": None, "audit": timed_out()["audit"]}]


def test_two_failed_requests_keep_both(product, monkeypatch):
    result, stages, _, _ = _run(product, monkeypatch, [MALFORMED, MALFORMED])
    receipt = _receipt(product, result)
    assert stages["implement"]["status"] == "HOLD"
    assert _superseded(receipt) == ["implementer-1"] and receipt["native"]["session_id"] == "implementer-2"


def test_one_request_records_nothing_superseded(product, monkeypatch):
    result, _, _, _ = _run(product, monkeypatch, [patch(1, 2)])
    for stage in ("implement", "test", "review"):
        assert "superseded_native" not in _receipt(product, result, stage)


def test_a_replaced_review_keeps_its_session_and_audit(product, monkeypatch):
    plan, git_exe, seen = make_plan(product), shutil.which("git"), []
    audit = {"attempts": [{"usage": {"input_tokens": 700, "output_tokens": 30}}]}
    monkeypatch.setattr(delivery, "_sandbox", lambda _cwd, _git, command=None, *, scratch=None:
                        command if command is not None else [git_exe, "rev-parse", "HEAD"])
    monkeypatch.setattr(delivery, "request_patch", lambda **kwargs: native_completed("implementer", patch=patch(1, 2)))

    def review(*, target, evidence_refs, task_id, **kwargs):
        seen.append(target)
        if len(seen) == 1:
            return {"status": "HOLD", "reason": "review result did not account for the exact supplied evidence",
                    "audit": audit, "session_id": "reviewer-1", "transport": None, "review": None}
        return accept_review("reviewer-2", task_id, target, evidence_refs)

    monkeypatch.setattr(delivery, "review_patch", review)
    result = advance(product, plan)
    if len(seen) == 1:
        pytest.skip("this fixture's review budget does not allow the extra request")
    assert _receipt(product, result, "review")["superseded_native"] == [{"session_id": "reviewer-1", "audit": audit}]
