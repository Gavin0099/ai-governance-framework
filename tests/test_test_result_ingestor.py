import os
import subprocess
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


def test_junit_nested_suite_totals_and_diagnostics_are_counted_once():
    xml = """<testsuites tests="3"><testsuite tests="3" failures="1" skipped="1">
      <testcase name="test_invalid_boundary_failure"/>
      <testsuite tests="2" failures="1" skipped="1">
        <testcase name="test_invalid"><failure message="failed"/></testcase>
        <testcase name="test_optional"><skipped/></testcase>
      </testsuite>
    </testsuite></testsuites>"""
    result = ingest_junit_xml(xml)
    assert result["summary"] == dict(passed=1, failed=1, skipped=1)
    assert result["errors"] == ["test_invalid - failed"]
    assert result["test_names"] == ["test_invalid_boundary_failure", "test_invalid", "test_optional"]


@pytest.mark.parametrize("parent", ['tests="3"', 'tests="1"', ""])
def test_junit_nested_counts_include_parent_rows_and_child_totals(parent):
    xml = f"""<testsuite {parent}>
      <testcase name="test_invalid_boundary_failure"/>
      <testsuite tests="2" failures="1">
        <testcase name="test_passed"/>
        <testcase name="test_failed"><failure/></testcase>
      </testsuite>
    </testsuite>"""
    assert ingest_junit_xml(xml)["summary"] == dict(passed=2, failed=1, skipped=0)


def test_junit_skipped_row_without_a_skip_total_is_not_a_pass():
    xml = '<testsuite tests="1"><testcase name="test_invalid_boundary_failure"><skipped/></testcase></testsuite>'
    assert ingest_junit_xml(xml)["summary"] == {"passed": 0, "failed": 0, "skipped": 1}


def test_junit_parent_skip_total_covers_a_summary_only_child():
    xml = '<testsuite tests="1" skipped="1"><testsuite tests="1"/></testsuite>'
    assert ingest_junit_xml(xml)["summary"] == {"passed": 0, "failed": 0, "skipped": 1}


def test_junit_node_suite_counts_a_child_suite_as_one_item():
    # Layout written by `node --test-reporter=junit` (Node 22).
    xml = """<testsuites><testsuite name="outer" tests="2" failures="0" skipped="0">
      <testcase name="test_invalid_boundary_failure" classname="test"/>
      <testsuite name="inner" tests="1" failures="0" skipped="1">
        <testcase name="optional" classname="test"><skipped type="skipped" message="true"/></testcase>
      </testsuite></testsuite></testsuites>"""
    result = ingest_junit_xml(xml)
    assert result["summary"] == {"passed": 1, "failed": 0, "skipped": 1}
    assert result["ok"], result["errors"]


def test_junit_node_failed_todo_does_not_hide_a_pass():
    # Node 22 writes a failed todo as one row that is both skipped and failed.
    todo = """<testcase name="known"><skipped type="todo" message="true"/><failure message="known"/></testcase>"""
    good = '<testcase name="good"/>'
    flat = f'<testsuite tests="2" failures="1" skipped="1">{todo}{good}</testsuite>'
    assert ingest_junit_xml(flat)["summary"] == {"passed": 1, "failed": 1, "skipped": 0}
    nested = f"""<testsuite name="outer" tests="2" failures="2" skipped="2">
      <testsuite name="a" tests="1" failures="1" skipped="1">{todo}</testsuite>
      <testsuite name="b" tests="2" failures="1" skipped="0">
        <testcase name="bad"><failure message="unexpected"/></testcase>{good}
      </testsuite></testsuite>"""
    assert ingest_junit_xml(nested)["summary"] == {"passed": 1, "failed": 2, "skipped": 0}


def test_junit_pytest_teardown_skip_after_a_failure_stays_a_separate_event():
    # Rows and totals written by pytest 9.0.2. Other versions declare another total.
    xml = """<testsuite name="pytest" tests="4" failures="2" errors="1" skipped="1">
      <testcase classname="test_demo" name="test_boundary_failure">
        <failure message="assert 1 == 2"/><skipped type="pytest.skip" message="not available"/></testcase>
      <testcase classname="test_demo" name="test_invalid_input"><failure message="assert 1 == 2"/></testcase>
      <testcase classname="test_demo" name="test_invalid_input"><error message="teardown broke"/></testcase>
      <testcase classname="test_demo" name="test_valid"/></testsuite>"""
    assert ingest_junit_xml(xml)["summary"] == {"passed": 0, "failed": 3, "skipped": 1}


@pytest.mark.parametrize("mark", ["skipped", "todo"])
def test_junit_node_row_that_skips_and_then_throws_is_one_failure(mark):
    xml = f"""<testsuite name="outer" tests="2" failures="2" skipped="2">
      <testsuite name="a" tests="1" failures="1" skipped="1">
        <testcase name="x"><skipped type="{mark}" message="blocked"/><failure message="boom"/></testcase>
      </testsuite>
      <testsuite name="b" tests="2" failures="1" skipped="0">
        <testcase name="y"><failure message="bad"/></testcase><testcase name="good"/>
      </testsuite></testsuite>"""
    assert ingest_junit_xml(xml)["summary"] == {"passed": 1, "failed": 2, "skipped": 0}


def test_junit_node_failed_child_suite_is_not_also_a_skip():
    # Node 22 sets both counters of "outer" for its one failed child suite.
    xml = """<testsuites><testsuite name="outer" tests="1" failures="1" skipped="1">
      <testsuite name="inner" tests="2" failures="1" skipped="0">
        <testcase name="bad" classname="test"><failure message="boom"/></testcase>
        <testcase name="good" classname="test"/>
      </testsuite></testsuite></testsuites>"""
    assert ingest_junit_xml(xml)["summary"] == {"passed": 1, "failed": 1, "skipped": 0}


@pytest.mark.parametrize("tests", ['tests="0"', "", 'tests="1"'])
@pytest.mark.parametrize("node", ["<failure/>", "<error/>"])
def test_junit_failure_rows_set_a_floor_even_without_total(tests, node):
    xml = f'<testsuite {tests}><testcase name="test_invalid_boundary_failure">{node}</testcase></testsuite>'
    result = ingest_junit_xml(xml)
    assert result["summary"] == dict(passed=0, failed=1, skipped=0)
    assert result["errors"] == ["test_invalid_boundary_failure"]
    assert not result["ok"]


@pytest.mark.parametrize("tests", ['tests="0"', ""])
def test_junit_counter_only_failures_survive_zero_or_missing_total(tests):
    result = ingest_junit_xml(f'<testsuite {tests} failures="2" errors="1"/>')
    assert result["summary"] == dict(passed=0, failed=3, skipped=0)
    assert not result["ok"]


def run_pytest_report(tmp_path, source, *, interleaved=False):
    (tmp_path / "test_demo.py").write_text(source, encoding="utf-8")
    if interleaved:
        # Replay real reports in xdist arrival order through pytest's XML reporter.
        (tmp_path / "conftest.py").write_text(
            """
from _pytest.junitxml import LogXML

reports = []

def pytest_runtest_logreport(report):
    reports.append(report)

def pytest_sessionfinish():
    xml = LogXML("interleaved.xml", None, family="xunit2")
    xml.pytest_sessionstart()
    nodes = list(dict.fromkeys(report.nodeid for report in reports))
    for phase in ("setup", "call", "teardown"):
        ordered = reversed(reports) if phase == "teardown" else reports
        for report in ordered:
            if report.when == phase:
                report.item_index = nodes.index(report.nodeid)
                report.worker_id = f"gw{report.item_index}"
                xml.pytest_runtest_logreport(report)
    xml.pytest_sessionfinish()
""",
            encoding="utf-8",
        )
    run = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-m", "pytest", "-p", "no:cacheprovider",
         "-q", "--color=no", "--rootdir=.", "--junitxml=report.xml", "test_demo.py"],
        cwd=tmp_path, env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""},
        capture_output=True, encoding="utf-8", timeout=30,
    )
    assert run.returncode in (0, 1), run.stdout + run.stderr
    report_path = tmp_path / ("interleaved.xml" if interleaved else "report.xml")
    return report_path.read_text(encoding="utf-8"), run


PYTEST_TEARDOWN_TESTS = """
import pytest

@pytest.fixture
def broken():
    yield
    raise RuntimeError("teardown broke")

def test_boundary_failure(broken):
    assert 1 == 2

def test_invalid_optional(broken):
    pytest.skip("not available")

def test_valid():
    pass
"""


@pytest.fixture(scope="module")
def pytest_reports(tmp_path_factory):
    directory = tmp_path_factory.mktemp("pytest-junit")
    interleaved, _ = run_pytest_report(directory, PYTEST_TEARDOWN_TESTS, interleaved=True)
    return {"serial": (directory / "report.xml").read_text(encoding="utf-8"), "interleaved": interleaved}


# Snapshots of (passed, failed, skipped), errors, names and ok from e0d6d821.
@pytest.mark.parametrize("report, totals, errors, names, ok", [
    pytest.param("serial", (0, 3, 1), [
        "test_demo::test_boundary_failure - assert 1 == 2",
        'test_demo::test_boundary_failure - failed on teardown with "RuntimeError: teardown broke"',
        'test_demo::test_invalid_optional - failed on teardown with "RuntimeError: teardown broke"',
    ], ["test_demo::test_boundary_failure", "test_demo::test_invalid_optional", "test_demo::test_valid"],
        False, id="pytest-serial"),
    pytest.param("interleaved", (0, 3, 1), [
        "test_demo::test_boundary_failure - assert 1 == 2",
        'test_demo::test_invalid_optional - failed on teardown with "RuntimeError: teardown broke"',
        'test_demo::test_boundary_failure - failed on teardown with "RuntimeError: teardown broke"',
    ], ["test_demo::test_boundary_failure", "test_demo::test_invalid_optional", "test_demo::test_valid"],
        False, id="pytest-xdist-interleaved"),
    pytest.param("""<testsuites name="vitest tests" tests="2">
      <testsuite name="src/route.test.ts" tests="+1">
        <testcase classname="src/route.test.ts" name="invalid boundary failure :: v2" time="0.01"/>
        <testcase classname="src/route.test.ts" name="healthy route" time="0.01"/>
      </testsuite></testsuites>""", (1, 0, 0), [],
        ["src/route.test.ts::invalid boundary failure :: v2", "src/route.test.ts::healthy route"],
        True, id="vitest-plus-sign-and-extra-row"),
    pytest.param("""<testsuites name="jest tests" tests="2" failures="0">
      <testsuite name="routes" tests="2" skipped="1">
        <testcase classname="routes" name="handles invalid boundary failure" time="0.02"/>
        <testcase classname="routes" name="optional browser"><skipped/></testcase>
      </testsuite></testsuites>""", (1, 0, 1), [],
        ["routes::handles invalid boundary failure", "routes::optional browser"], True, id="jest"),
    pytest.param("""<testsuite name="com.example.Routes" version="3.0.2" tests="2" failures="1">
      <properties><property name="java.version" value="21"/></properties>
      <testcase classname="com.example.Routes" name="invalidBoundaryFailure">
        <flakyFailure message="first run"><stackTrace>first trace</stackTrace></flakyFailure>
      </testcase>
      <testcase classname="com.example.Routes" name="brokenRoute">
        <failure message="broken"/><rerunFailure message="still broken"/>
      </testcase></testsuite>""", (1, 1, 0), ["com.example.Routes::brokenRoute - broken"],
        ["com.example.Routes::invalidBoundaryFailure", "com.example.Routes::brokenRoute"],
        False, id="surefire-retries"),
    pytest.param("""<testsuite name="example.RouteTest" tests="1" failures="1" errors="0">
      <properties/><testcase classname="example.RouteTest" name="invalidBoundaryFailure()">
        <failure message="expected 400" type="org.opentest4j.AssertionFailedError">stack</failure>
      </testcase><system-err>stderr</system-err></testsuite>""", (0, 1, 0),
        ["example.RouteTest::invalidBoundaryFailure() - expected 400"],
        ["example.RouteTest::invalidBoundaryFailure()"], False, id="gradle"),
    pytest.param("""<testsuites tests="2">
      <testsuite name="example/route" tests="1">
        <testcase classname="example/route" name="TestInvalidBoundaryFailure"/>
      </testsuite><testsuite name="example/client" tests="1">
        <testcase classname="example/client" name="TestRetry/attempt_1"><system-out>retry</system-out></testcase>
      </testsuite></testsuites>""", (2, 0, 0), [],
        ["example/route::TestInvalidBoundaryFailure", "example/client::TestRetry/attempt_1"], True, id="go"),
    pytest.param("""<testsuites><testsuite name="Routes.Tests.dll" tests="2" failures="0" skipped="1">
      <testcase classname="Routes.Tests" name="InvalidBoundaryFailure" status="completed" result="Passed"/>
      <testcase classname="Routes.Tests" name="Browser" status="notrun" result="Skipped" disabled="true">
        <skipped message="Windows-only"/>
      </testcase></testsuite></testsuites>""", (1, 0, 1), [],
        ["Routes.Tests::InvalidBoundaryFailure", "Routes.Tests::Browser"], True, id="dotnet-metadata"),
    pytest.param('<testsuite name="tap" tests="8" failures="2" errors="1" skip="1"/>', (4, 3, 1),
        ["Missing required failure-test coverage: invalid_input", "Missing required failure-test coverage: boundary",
         "Missing required failure-test coverage: failure_path"], [], False, id="tap-counter-only"),
    pytest.param("""<testsuites><testsuite name="RouteTests" tests="2" failures="0" skipped="1">
      <testcase classname="RouteTests.RouteTests" name="testInvalidBoundaryFailure()" time="0.05"/>
      <testcase classname="RouteTests.RouteTests" name="testBrowser()" time="0.0"><skipped/></testcase>
      </testsuite></testsuites>""", (1, 0, 1), [],
        ["RouteTests.RouteTests::testInvalidBoundaryFailure()", "RouteTests.RouteTests::testBrowser()"],
        True, id="xcresult-converter"),
])
def test_junit_legacy_matches_head(report, totals, errors, names, ok, request):
    if not report.startswith("<"):
        report = request.getfixturevalue("pytest_reports")[report]
    result = ingest_junit_xml(report)
    assert (result["summary"], result["errors"], result["test_names"], result["ok"]) == (
        dict(zip(("passed", "failed", "skipped"), totals)), errors, names, ok
    )


@pytest.mark.parametrize("report", [
    '<testsuites tests="3"><testsuite tests="1"><testcase name="a"/></testsuite><testsuite tests="2"/></testsuites>',
    '<testsuite tests="3"><testsuite tests="1"><testcase name="a"/></testsuite><testsuite tests="2"/></testsuite>',
    '<testsuites tests="3"><testsuite tests="1"><testcase name="a"/></testsuite>'
    '<testsuite><testsuite tests="2"/></testsuite></testsuites>',
])
def test_junit_mixed_detailed_and_summary_only_suites_are_accepted(report):
    result = ingest_junit_xml(report)
    assert result["summary"] == {"passed": 3, "failed": 0, "skipped": 0}


def test_junit_pytest_skip_during_teardown_is_accepted(tmp_path):
    xml, run = run_pytest_report(tmp_path, """
import pytest

@pytest.fixture
def late():
    yield
    pytest.skip("not available")

def test_boundary_failure(late):
    pass

def test_invalid_input():
    pass
""")
    assert run.returncode == 0 and 'tests="3"' in xml
    result = ingest_junit_xml(xml)
    assert result["summary"] == {"passed": 2, "failed": 0, "skipped": 1}


@pytest.mark.skipif(pytest.version_tuple < (9,), reason="built-in subtests need pytest 9")
def test_junit_pytest_subtests_count_more_than_their_row(tmp_path):
    xml, run = run_pytest_report(tmp_path, """
def test_invalid_boundary_failure(subtests):
    for i in range(2):
        with subtests.test(i=i):
            pass
""")
    assert run.returncode == 0 and 'tests="3"' in xml and xml.count("<testcase") == 1
    result = ingest_junit_xml(xml)
    assert result["summary"] == {"passed": 3, "failed": 0, "skipped": 0}
    assert result["ok"]
