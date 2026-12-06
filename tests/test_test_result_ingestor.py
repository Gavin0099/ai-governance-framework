import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from governance_tools.test_result_ingestor import (
    classify_product_test_failure,
    ingest_msbuild_warning_text,
    ingest_junit_xml,
    ingest_pytest_text,
    ingest_sarif,
    ingest_sdv_text,
    ingest_wdk_analysis_text,
)


def test_ingest_pytest_text_success_summary():
    payload = ingest_pytest_text(
        """
============================= test session starts =============================
collected 3 items

tests/test_demo.py::test_invalid_input_rejected .
tests/test_demo.py::test_boundary_max_size .
tests/test_demo.py::test_dependency_failure_timeout .                   [100%]

============================== 3 passed in 0.12s ==============================
""".strip()
    )
    assert payload["ok"] is True
    assert payload["summary"]["passed"] == 3
    assert payload["summary"]["failed"] == 0
    assert len(payload["test_names"]) == 3
    assert payload["failure_test_validation"]["ok"] is True


def test_ingest_pytest_text_failures_and_warnings():
    payload = ingest_pytest_text(
        """
FAILED tests/test_demo.py::test_refactor_guard - AssertionError: behavior changed
tests/test_demo.py::test_invalid_payload_rejected .
tests/test_demo.py::test_boundary_min_value .
warning: something noisy
PytestCacheWarning: cache write skipped
========================= 1 failed, 2 passed in 0.50s =========================
""".strip()
    )
    assert payload["ok"] is False
    assert payload["summary"]["failed"] == 1
    assert any("FAILED tests/test_demo.py::test_refactor_guard" in e for e in payload["errors"])
    assert len(payload["warnings"]) >= 2
    assert payload["failure_test_validation"]["ok"] is False
    assert any("failure_path" in e for e in payload["errors"])


ASSERTION_OUTPUT = (
    "F. [100%]\n"
    "=========================== short test summary info ===========================\n"
    "FAILED tests/test_demo.py::test_refactor_guard - AssertionError: behavior changed\n"
    "1 failed, 1 passed in 0.50s\n"
)


def failed_test_audit(**attempt_changes):
    return {
        "status": "FAILED", "executed": True, "initial_tier": "T0", "final_tier": "T0",
        "final_profile": "deterministic",
        "attempts": [{"rc": 1, "stdout": ASSERTION_OUTPUT, "stderr": "", "accepted": False, **attempt_changes}],
    }


def test_classify_product_failure_reports_only_approved_assertions_with_bounded_diagnostics():
    output = ASSERTION_OUTPUT.replace("behavior changed", "x" * 3000)
    report = classify_product_test_failure(failed_test_audit(stdout=output), [r"tests\test_demo.py"])
    assert report["failed_tests"] == ["tests/test_demo.py::test_refactor_guard"]
    assert report["summary"] == "1 failed, 1 passed in 0.50s"
    diagnostic, = report["diagnostics"]
    assert diagnostic.startswith("FAILED tests/test_demo.py::test_refactor_guard - AssertionError: ")
    assert len(diagnostic) == 2000


def test_classify_product_failure_distinguishes_a_timeout_setting_assertion_from_infrastructure():
    output = ASSERTION_OUTPUT.replace("AssertionError: behavior changed", "assert client.timeout_ms == 30")
    report = classify_product_test_failure(failed_test_audit(stdout=output), ["tests/test_demo.py"])
    assert report["diagnostics"] == ["FAILED tests/test_demo.py::test_refactor_guard - assert client.timeout_ms == 30"]


def test_classify_product_failure_preserves_a_parametrized_test_label_with_a_separator():
    case = "TestFeature::test_refactor_guard[label - assert text]"
    output = ASSERTION_OUTPUT.replace("test_refactor_guard", case)
    report = classify_product_test_failure(failed_test_audit(stdout=output), ["tests/test_demo.py"])
    assert report["failed_tests"] == [f"tests/test_demo.py::{case}"]


@pytest.mark.parametrize("changes", [
    {"rc": 0}, {"rc": True}, {"rc": 2}, {"stderr": "Permission denied"}, {"dispatch_uncertain": True},
    {"stdout": ASSERTION_OUTPUT.replace("1 failed", "2 failed")},
    {"stdout": ASSERTION_OUTPUT.replace("1 passed", "1 error")},
    {"stdout": ASSERTION_OUTPUT.replace("test_demo.py", "test_unapproved.py")},
    {"stdout": ASSERTION_OUTPUT.replace("test_refactor_guard", "")},
    {"stdout": ASSERTION_OUTPUT.replace("AssertionError", "PermissionError")},
    {"stdout": ASSERTION_OUTPUT.replace("AssertionError", "TimeoutError")},
    {"stdout": ASSERTION_OUTPUT.replace("behavior changed", "[Errno 13] Permission denied")},
    {"stdout": ASSERTION_OUTPUT.replace("behavior changed", "operation timed out waiting for dependency")},
    {"stdout": ASSERTION_OUTPUT.replace(
        "behavior changed", "test runner could not start: FileNotFoundError: [Errno 2] No such file or directory",
    )},
    {"stdout": "E   AssertionError: test sandbox unavailable: app runtime provisioning service unavailable\n"
               + ASSERTION_OUTPUT},
    {"stdout": "E   AssertionError: [WinError 5] Access is denied\n" + ASSERTION_OUTPUT},
    {"stdout": "E   AssertionError: subprocess timed out\n" + ASSERTION_OUTPUT},
    {"stdout": ASSERTION_OUTPUT.replace(
        "test_refactor_guard - AssertionError", "test_refactor_guard[label] - assert text] - RuntimeError",
    )},
    {"stdout": "ERROR collecting tests/test_demo.py\n" + ASSERTION_OUTPUT},
    {"stdout": "E   PermissionError: execution sandbox unavailable\n" + ASSERTION_OUTPUT},
    {"stdout": ASSERTION_OUTPUT.replace("short test summary info", "ordinary program output")},
    {"stdout": ASSERTION_OUTPUT + "execution was interrupted\n"},
])
def test_classify_product_failure_holds_infrastructure_and_unqualified_evidence(changes):
    assert classify_product_test_failure(failed_test_audit(**changes), ["tests/test_demo.py"]) is None


def test_ingest_junit_xml_collects_failures():
    payload = ingest_junit_xml(
        """
<testsuite name="pytest" tests="4" failures="1" errors="0" skipped="0">
  <testcase classname="tests.test_demo" name="test_invalid_payload" />
  <testcase classname="tests.test_demo" name="test_boundary_max_value" />
  <testcase classname="tests.test_demo" name="test_dependency_failure_timeout">
    <failure message="behavior changed">assert 1 == 2</failure>
  </testcase>
  <testcase classname="tests.test_demo" name="test_other" />
</testsuite>
""".strip()
    )
    assert payload["ok"] is False
    assert payload["summary"]["passed"] == 3
    assert payload["summary"]["failed"] == 1
    assert any("tests.test_demo::test_dependency_failure_timeout - behavior changed" == e for e in payload["errors"])
    assert "tests.test_demo::test_invalid_payload" in payload["test_names"]
    assert payload["failure_test_validation"]["ok"] is True


def test_ingest_sdv_text_emits_driver_analysis_signals():
    payload = ingest_sdv_text(
        """
Static Driver Verifier: rule set completed successfully
SAL analysis: pageable code not reachable from DISPATCH_LEVEL path
""".strip()
    )
    assert payload["ok"] is True
    assert payload["sdv_verified"] is True
    assert payload["driver_analysis_verified"] is True
    assert len(payload["diagnostics"]) == 2


def test_ingest_msbuild_warning_text_collects_driver_related_diagnostics():
    payload = ingest_msbuild_warning_text(
        """
driver.c(42): warning C28167: IRQL mismatch detected for dispatch path
driver.c(50): warning C6387: user buffer length may be null
Build succeeded.
""".strip()
    )
    assert payload["ok"] is True
    assert len(payload["warnings"]) == 2
    assert payload["irql_verified"] is True
    assert payload["ioctl_boundary_verified"] is True


def test_ingest_sarif_collects_diagnostics_and_driver_signals():
    payload = ingest_sarif(
        """
{
  "version": "2.1.0",
  "runs": [
    {
      "results": [
        {
          "ruleId": "SDV001",
          "level": "warning",
          "message": {"text": "Static Driver Verifier reports IRQL contract for dispatch path."}
        },
        {
          "ruleId": "SAL100",
          "level": "note",
          "message": {"text": "SAL analysis confirmed invalid input buffer length validation."}
        }
      ]
    }
  ]
}
""".strip()
    )
    assert payload["ok"] is True
    assert len(payload["diagnostics"]) == 2
    assert payload["driver_analysis_verified"] is True
    assert payload["irql_verified"] is True
    assert payload["ioctl_boundary_verified"] is True


def test_ingest_wdk_analysis_text_collects_driver_analysis_signals():
    payload = ingest_wdk_analysis_text(
        """
WDK Analysis: Static Driver Verifier and SAL checks completed
driver.c(42): warning C28167: IRQL mismatch detected for dispatch path
driver.c(50): warning C6387: invalid input buffer length may be null
""".strip()
    )
    assert payload["ok"] is True
    assert payload["driver_analysis_verified"] is True
    assert payload["irql_verified"] is True
    assert payload["ioctl_boundary_verified"] is True
    assert len(payload["warnings"]) == 2



def test_ingest_junit_xml_node22_top_level_testcases_without_testsuite():
    payload = ingest_junit_xml(
        """
<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testcase name="rejects invalid payload" time="0.001" classname="test"/>
  <testcase name="enforces boundary max retry delay" time="0.002" classname="test"/>
  <testcase name="preserves conflict draft on failure" time="0.003" classname="test">
    <failure type="testCodeFailure" message="expected 409">AssertionError</failure>
  </testcase>
  <testcase name="skips optional browser test" time="0.000" classname="test">
    <skipped type="skipped" message="headless only"/>
  </testcase>
  <!-- tests 4 -->
  <!-- pass 2 -->
  <!-- fail 1 -->
  <!-- skipped 1 -->
</testsuites>
""".strip()
    )
    assert payload["ok"] is False
    assert payload["summary"] == {"passed": 2, "failed": 1, "skipped": 1}
    assert len(payload["test_names"]) == 4
    assert "test::rejects invalid payload" in payload["test_names"]
    assert "test::preserves conflict draft on failure - expected 409" in payload["errors"]
    assert payload["failure_test_validation"]["ok"] is True


def test_ingest_junit_xml_mixed_testsuites_and_direct_testcases():
    payload = ingest_junit_xml(
        """
<testsuites>
  <testsuite name="suite-a" tests="2" failures="0" errors="0" skipped="0">
    <testcase classname="suite.a" name="test_invalid_input" />
    <testcase classname="suite.a" name="test_boundary_limit" />
  </testsuite>
  <testcase classname="test" name="handles dependency failure cleanly" />
</testsuites>
""".strip()
    )
    assert payload["ok"] is True
    assert payload["summary"] == {"passed": 3, "failed": 0, "skipped": 0}
    assert payload["test_names"] == [
        "suite.a::test_invalid_input",
        "suite.a::test_boundary_limit",
        "test::handles dependency failure cleanly",
    ]
    assert payload["failure_test_validation"]["ok"] is True


def test_ingest_junit_xml_rejects_empty_testsuites():
    payload = ingest_junit_xml("<testsuites></testsuites>")
    assert payload["ok"] is False
    assert payload["summary"] == {"passed": 0, "failed": 0, "skipped": 0}
    assert any("no test" in err.lower() for err in payload["errors"])


def test_ingest_junit_xml_rejects_unexpected_root_element():
    payload = ingest_junit_xml("<report><item name='fake'/></report>")
    assert payload["ok"] is False
    assert any("root" in err.lower() for err in payload["errors"])
