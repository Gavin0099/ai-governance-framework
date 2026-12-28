#!/usr/bin/env python3
"""
Normalize test runner output into runtime-governance check payloads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from governance_tools.failure_test_validator import validate_failure_test_coverage
from governance_tools.failure_disposition import classify_batch


def _base_result(source: str, passed: int = 0, failed: int = 0, skipped: int = 0) -> dict:
    return {
        "source": source,
        "summary": {
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
        },
        "test_names": [],
        "failure_test_validation": None,
        "failure_disposition": None,
        "diagnostics": [],
        "warnings": [],
        "errors": [],
        "ok": failed == 0,
    }


def _apply_failure_disposition(result: dict) -> dict:
    """
    Classify all failing test IDs through the failure_disposition pipeline.

    Failing tests are derived from result["errors"] (lines starting with
    FAILED/ERROR) plus any names already in result["test_names"].

    The disposition result is stored in result["failure_disposition"].
    If any failure has action=production_fix_required, a governance warning
    is promoted to result["warnings"] so it surfaces without blocking the
    ingestor's ok flag (Slice 3 gate is in session_end_hook).
    """
    # Collect failing test IDs from errors list
    failing_ids: list[str] = []
    extra_signals_map: dict[str, list[str]] = {}

    for err_line in result.get("errors", []):
        # Only consume lines that are actual test failure records.
        # "FAILED tests/foo.py::bar - message" or "ERROR tests/foo.py::bar"
        # Governance/validator error messages (e.g. "failure_path_missing: …")
        # must not be treated as test IDs.
        if not (err_line.startswith("FAILED ") or err_line.startswith("ERROR ")):
            continue
        cleaned = err_line[7:] if err_line.startswith("FAILED ") else err_line[6:]
        parts = cleaned.split(" - ", 1)
        test_id = parts[0].strip()
        extra = [parts[1].strip()] if len(parts) > 1 else []
        if test_id and test_id not in failing_ids:
            failing_ids.append(test_id)
            if extra:
                extra_signals_map[test_id] = extra

    if not failing_ids:
        result["failure_disposition"] = None
        return result

    disposition = classify_batch(failing_ids, extra_signals_map=extra_signals_map)
    result["failure_disposition"] = disposition.to_dict()

    # Promote production_fix_required to advisory warning (not a hard block here)
    if disposition.by_action.get("production_fix_required", 0) > 0:
        result["warnings"].append(
            f"[failure_disposition] {disposition.by_action['production_fix_required']} failure(s) "
            f"classified as production_fix_required — verdict_blocked={disposition.verdict_blocked}"
        )

    # Promote taxonomy_expansion_signal
    if disposition.taxonomy_expansion_signal:
        result["warnings"].append(
            f"[failure_disposition] taxonomy_expansion_signal: "
            f"{disposition.unknown_count} unknown failures >= threshold ({disposition.unknown_threshold})"
        )

    return result


def _finalize_result(result: dict, require_rollback: bool = False, validate_failure_tests: bool = True) -> dict:
    if validate_failure_tests:
        failure_validation = validate_failure_test_coverage(
            result.get("test_names", []),
            require_rollback=require_rollback,
        )
        result["failure_test_validation"] = failure_validation
        result["warnings"].extend(failure_validation["warnings"])
        result["errors"].extend(failure_validation["errors"])
    else:
        result["failure_test_validation"] = None

    # Always apply failure disposition — raw pytest result must not be
    # the final decision input. Disposition runs on all failed test IDs.
    _apply_failure_disposition(result)

    result["ok"] = result["summary"]["failed"] == 0 and len(result["errors"]) == 0
    return result


def ingest_pytest_text(text: str, require_rollback: bool = False) -> dict:
    result = _base_result("pytest-text")
    normalized = text.replace("\r\n", "\n")

    passed_match = re.search(r"(\d+)\s+passed\b", normalized, re.IGNORECASE)
    failed_match = re.search(r"(\d+)\s+failed\b", normalized, re.IGNORECASE)
    skipped_match = re.search(r"(\d+)\s+skipped\b", normalized, re.IGNORECASE)
    passed = int(passed_match.group(1)) if passed_match else 0
    failed = int(failed_match.group(1)) if failed_match else 0
    skipped = int(skipped_match.group(1)) if skipped_match else 0
    result["summary"] = {"passed": passed, "failed": failed, "skipped": skipped}
    result["ok"] = failed == 0

    for line in normalized.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("FAILED ") or stripped.startswith("ERROR "):
            result["errors"].append(stripped)
            case_id = stripped.split(" ", 1)[1].split(" - ", 1)[0].strip()
            if case_id not in result["test_names"]:
                result["test_names"].append(case_id)
        elif "PytestCacheWarning" in stripped or stripped.startswith("warning:"):
            result["warnings"].append(stripped)
        elif stripped.startswith("tests/") and "::" in stripped:
            case_id = stripped.split()[0].strip()
            if case_id not in result["test_names"]:
                result["test_names"].append(case_id)

    if result["summary"]["failed"] > 0 and not result["errors"]:
        result["errors"].append(f"pytest reported {result['summary']['failed']} failing test(s)")

    return _finalize_result(result, require_rollback=require_rollback)


_PYTEST_SHORT_SUMMARY = re.compile(r"=+ short test summary info =+")
_PYTEST_TEST_SELECTOR = re.compile(r"\w+(?:::\w+)*(?:\[.*\])?")
_PYTEST_ASSERTION_REASON = re.compile(r"assert .+|AssertionError(?:: .*)?")
_PYTEST_SUMMARY_SEPARATOR = re.compile(r" - ")
_PYTEST_EVIDENCE_LIMIT = 2000
_PYTEST_FAILURE_TOTAL = re.compile(
    r"(?:=+ )?([1-9]\d{0,3}) failed(?:, \d+ (?:passed|skipped|deselected|xfailed|warnings?))*"
    r" in \d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?(?: =+)?"
)
_PYTEST_INFRASTRUCTURE = re.compile(
    r"(?:=+ )?ERRORS\b|ERROR(?: |:|$)|INTERNALERROR\b|(?:[-=]+ )?Interrupted\b|"
    r"(?:E\s+)?OSError:|PytestCacheWarning\b",
    re.IGNORECASE,
)
_PYTEST_ENVIRONMENT_DIAGNOSTIC = re.compile(
    r"\[(?:Errno (?:1|13|28|30|110)|WinError (?:5|121|1314|1460))\]|"
    r"\b(?:permission denied|access (?:is )?denied|operation not permitted|"
    r"read-only file system|no space left on device|required privilege is not held|"
    r"operation timed out|timed out (?:while )?waiting for (?:the )?(?:dependency|runner|subprocess)|"
    r"(?:test runner|subprocess|sandbox) timed out|"
    r"(?:test runner|test sandbox|app runtime provisioning service) (?:is )?unavailable|"
    r"(?:test runner|test sandbox) (?:could not|cannot|failed to) (?:start|launch|initialize)|"
    r"(?:PermissionError|TimeoutError|ModuleNotFoundError|ImportError):)",
    re.IGNORECASE,
)


def _pytest_failure_row(line: str, approved: set[str]) -> tuple[str, str] | None:
    if not line.startswith("FAILED ") or any(ord(char) < 32 for char in line):
        return None
    # A parametrized node or assertion message may itself contain " - ".
    # Require exactly one separator after a complete approved test node.
    pair = None
    detail = line.removeprefix("FAILED ")
    for separator in _PYTEST_SUMMARY_SEPARATOR.finditer(detail, 0, _PYTEST_EVIDENCE_LIMIT + len(" - ")):
        node = detail[:separator.start()]
        path, _, case = node.partition("::")
        if path.replace("\\", "/") in approved and _PYTEST_TEST_SELECTOR.fullmatch(case):
            if pair is not None:
                return None
            pair = (node, detail[separator.end():])
    return pair


def classify_product_test_failure(audit: dict, test_files: list[str]) -> dict | None:
    """Qualify a deterministic pytest failure against previously bound test files."""
    if (audit.get("status") != "FAILED" or audit.get("executed") is not True
            or audit.get("initial_tier") != "T0" or audit.get("final_tier") != "T0"
            or audit.get("final_profile") != "deterministic"):
        return None
    attempts = audit.get("attempts")
    if not isinstance(attempts, list) or len(attempts) != 1 or not isinstance(attempts[0], dict):
        return None
    attempt = attempts[0]
    stdout = attempt.get("stdout")
    if (type(attempt.get("rc")) is not int or attempt["rc"] != 1 or attempt.get("accepted") is not False
            or attempt.get("dispatch_uncertain") is True or attempt.get("stderr") != ""
            or not isinstance(stdout, str) or len(stdout) > 1_000_000):
        return None

    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    headings = [i for i, line in enumerate(lines) if _PYTEST_SHORT_SUMMARY.fullmatch(line)]
    total = _PYTEST_FAILURE_TOTAL.fullmatch(lines[-1]) if lines and len(lines[-1]) <= 200 else None
    if len(headings) != 1 or not total:
        return None
    heading = headings[0]
    diagnostics = lines[heading + 1:-1]
    if (len(diagnostics) != int(total[1]) or not 1 <= len(diagnostics) <= 32
            or any(_PYTEST_INFRASTRUCTURE.match(line) or _PYTEST_ENVIRONMENT_DIAGNOSTIC.match(line)
                   or (line.startswith("E ") and _PYTEST_ENVIRONMENT_DIAGNOSTIC.search(line))
                   for line in lines[:heading])):
        return None

    approved = {path.replace("\\", "/") for path in test_files}
    failed = []
    for line in diagnostics:
        row = _pytest_failure_row(line, approved)
        if row is None:
            return None
        node, reason = row
        if not _PYTEST_ASSERTION_REASON.fullmatch(reason) or _PYTEST_ENVIRONMENT_DIAGNOSTIC.search(reason):
            return None
        failed.append(node)
    if len(set(failed)) != len(failed) or sum(map(len, failed)) > _PYTEST_EVIDENCE_LIMIT:
        return None
    max_diagnostic = _PYTEST_EVIDENCE_LIMIT // len(diagnostics)
    return {"summary": lines[-1], "failed_tests": failed,
            "diagnostics": [line[:max_diagnostic] for line in diagnostics]}


def _junit_testcase_label(testcase: ET.Element) -> str:
    name = testcase.attrib.get("name", "unnamed-test")
    classname = testcase.attrib.get("classname", "").strip()
    return f"{classname}::{name}" if classname else name


def _collect_junit_testcase_errors(testcase: ET.Element, label: str, errors: list[str]) -> bool:
    failure_nodes = list(testcase.findall("failure")) + list(testcase.findall("error"))
    for node in failure_nodes:
        message = (node.attrib.get("message") or node.text or "").strip()
        errors.append(f"{label} - {message}" if message else label)
    return bool(failure_nodes)


def _junit_suites(container: ET.Element) -> Iterator[ET.Element]:
    """Yield the outermost descendant suites, including those under wrappers."""
    pending = list(reversed(container))
    while pending:
        child = pending.pop()
        if child.tag == "testsuite":
            yield child
        else:
            pending.extend(reversed(child))


def _junit_supported_tests(node: ET.Element) -> int:
    """Count testcase rows plus the totals of suites that report no rows."""
    children = list(_junit_suites(node))
    rows = sum(1 for _ in node.iter("testcase"))
    direct = rows - sum(1 for child in children for _ in child.iter("testcase"))
    supported = direct + sum(map(_junit_supported_tests, children))
    return supported if rows else max(supported, int(node.get("tests") or 0))


def _check_junit_passes(node: ET.Element, errors: list[str]) -> None:
    """Refuse passes that rows cannot support; pytest counts teardown skips and errors separately."""
    passed = int(node.get("tests") or 0) - sum(
        int(value or 0) for value in (node.get("failures"), node.get("errors"), node.get("skipped", node.get("skip"))))
    if node.find(".//testcase") is not None and passed > (supported := _junit_supported_tests(node)):
        errors.append(f"JUnit tests count mismatch: declared {passed} passes, found {supported} tests")


def _junit_suite_counts(suite: ET.Element, errors: list[str]) -> tuple[int, int, int]:
    tests = int(suite.get("tests") or 0)
    failed = int(suite.get("failures") or 0) + int(suite.get("errors") or 0)
    skipped = int(suite.get("skipped", suite.get("skip", "0")) or 0)
    cases = list(suite.iter("testcase"))
    _check_junit_passes(suite, errors)

    children = list(_junit_suites(suite))
    child_cases = {case for child in children for case in child.iter("testcase")}
    local = [case for case in cases if case not in child_cases]
    local_failed = sum(case.find("failure") is not None or case.find("error") is not None for case in local)
    local_skipped = sum(case.find("skipped") is not None and case.find("failure") is None
                        and case.find("error") is None for case in local)
    if not children:
        failed, skipped = max(failed, local_failed), max(skipped, local_skipped)
        return max(tests - failed - skipped, 0), failed, skipped

    # Parent counters can describe the whole subtree or only its own rows.
    # Deduct every failure and skip from one total, so none can become a pass.
    child_counts = [_junit_suite_counts(child, errors) for child in children]
    _, child_failed, child_skipped = map(sum, zip(*child_counts))
    failed = max(failed, child_failed + local_failed)
    skipped = max(skipped, child_skipped + local_skipped)
    total = max(tests, sum(map(sum, child_counts)) + len(local))
    return max(total - failed - skipped, 0), failed, skipped


def ingest_junit_xml(text: str, require_rollback: bool = False) -> dict:
    root = ET.fromstring(text)
    if root.tag not in ("testsuite", "testsuites"):
        result = _base_result("junit-xml", passed=0, failed=0, skipped=0)
        result["errors"] = [f"Unsupported JUnit XML root element: <{root.tag}>"]
        return _finalize_result(result, require_rollback=require_rollback)

    suites = [root] if root.tag == "testsuite" else list(_junit_suites(root))
    direct_testcases = (
        [child for child in root if child.tag == "testcase"]
        if root.tag == "testsuites"
        else []
    )

    passed = 0
    failed = 0
    skipped = 0
    errors: list[str] = []
    test_names: list[str] = []
    failed_rows = 0

    for suite in suites:
        suite_passed, suite_failed, suite_skipped = _junit_suite_counts(suite, errors)
        passed += suite_passed
        failed += suite_failed
        skipped += suite_skipped

        for testcase in suite.findall(".//testcase"):
            label = _junit_testcase_label(testcase)
            failed_rows += _collect_junit_testcase_errors(testcase, label, errors)
            if label not in test_names:
                test_names.append(label)

    for testcase in direct_testcases:
        label = _junit_testcase_label(testcase)
        if _collect_junit_testcase_errors(testcase, label, errors):
            failed += 1
            failed_rows += 1
        elif testcase.find("skipped") is not None:
            skipped += 1
        else:
            passed += 1
        if label not in test_names:
            test_names.append(label)

    if failed_rows:
        failed = max(failed, failed_rows)
    if not suites and not direct_testcases:
        errors.append("JUnit XML contains no test suites or test cases")
    elif passed + failed + skipped == 0 and not test_names:
        errors.append("JUnit XML contains no recorded test results")

    result = _base_result("junit-xml", passed=passed, failed=failed, skipped=skipped)
    result["test_names"] = test_names
    result["errors"] = errors
    return _finalize_result(result, require_rollback=require_rollback)


_PYTEST_JUNIT_SHAPE = {
    "testsuites": ("name tests failures errors skipped time", {"testsuite"}),
    "testsuite": ("name tests failures errors skipped time timestamp hostname", {"testcase", "properties"}),
    "testcase": (
        "classname name time file line",
        {"failure", "error", "skipped", "properties", "system-out", "system-err"},
    ),
    "properties": ("", {"property"}),
    "property": ("name value", set()),
    "system-out": ("", set()),
    "system-err": ("", set()),
    "failure": ("message", set()),
    "error": ("message", set()),
    "skipped": ("message type", set()),
}


def _pytest_junit_cases(raw: bytes) -> tuple[list[ET.Element], Counter]:
    root = ET.fromstring(raw)
    suite = root[0] if root.tag == "testsuites" and len(root) == 1 else root
    if suite.tag != "testsuite":
        raise ValueError("Expected one pytest testsuite")
    for node in root.iter():
        attrs, children = _PYTEST_JUNIT_SHAPE[node.tag]
        tags = Counter(child.tag for child in node)
        if (node.attrib.keys() - set(attrs.split()) or tags.keys() - children
                or any(count > 1 for tag, count in tags.items() if tag not in ("testcase", "property"))
                or (children and (node.text or "").strip()) or (node.tail or "").strip()):
            raise ValueError("Unexpected pytest JUnit content")

    cases = suite.findall("testcase")
    counts = Counter()
    for case in cases:
        outcomes = [child.tag for child in case if child.tag in ("failure", "error", "skipped")]
        if len(outcomes) > 1:
            raise ValueError("Contradictory pytest JUnit outcomes")
        counts[outcomes[0] if outcomes else "pass"] += 1
    totals = dict(tests=len(cases), failures=counts["failure"], errors=counts["error"], skipped=counts["skipped"])
    if not cases or any(node.get(key, str(total)) != str(total)
                        for node in (root, suite) for key, total in totals.items()):
        raise ValueError("Inconsistent pytest JUnit totals")
    return cases, counts


def _pytest_case_paths(cases: list[ET.Element], approved: set[str]) -> dict[str, str]:
    modules = {path: path.removesuffix(".py").replace("/", ".") for path in approved if path.endswith(".py")}
    paths = {}
    for case in cases:
        classname, name = case.get("classname", ""), case.get("name", "")
        matching = [path for path, module in modules.items()
                    if re.fullmatch(rf"{re.escape(module)}(?:\.\w+)*", classname)]
        label = f"{classname}::{name}"
        if (len(matching) != 1 or not re.fullmatch(r"\w+(?:\[.*\])?", name) or label in paths
                or case.get("file", matching[0]).replace("\\", "/") != matching[0]):
            raise ValueError("Unexpected, duplicate or conflicting pytest case identity")
        paths[label] = matching[0]
    return paths


def _pytest_junit_assertion(failure: ET.Element, detail: str) -> bool:
    message = failure.get("message", "").partition("\n")[0]
    if not _PYTEST_ASSERTION_REASON.fullmatch(message):
        return False
    if message != detail and not (detail.endswith("...") and message.startswith(detail[:-3])):
        return False
    lines = (failure.text or "").rstrip().splitlines()
    # Another exception in the chain leaves the origin of the assertion open.
    if any(re.match(r"E +(?!AssertionError\b)[\w.]*(?:Error|Exception|Exit|Interrupt)\b", line)
           or line.startswith(("The above exception was the direct cause", "During handling of the above exception"))
           or line.startswith("E ") and _PYTEST_ENVIRONMENT_DIAGNOSTIC.search(line) for line in lines):
        return False
    # Pytest ends the traceback with its E lines and an optional source location.
    if lines and re.fullmatch(r"[^\n]+:\d+: AssertionError", lines[-1]):
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    while lines and re.match(r"E +", lines[-1]):
        if lines.pop()[1:].strip() == message:
            return True
    return False


def _pytest_junit_outcome(cases: list[ET.Element], paths: dict[str, str], counts: Counter,
                          stdout: str, rc: int) -> str:
    if counts["error"] or counts["skipped"]:
        return "unknown"
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    totals = ", ".join(f"{counts[key]} {word}" for key, word in (("failure", "failed"), ("pass", "passed"))
                       if counts[key])
    if not lines or not re.fullmatch(
        rf"(?:=+ )?{totals}(?:, [0-9]+ warnings?)? in [0-9]+(?:\.[0-9]+)?s"
        r"(?: \([0-9]+:[0-9]{2}:[0-9]{2}\))?(?: =+)?", lines[-1],
    ):
        return "unknown"
    headings = [i for i, line in enumerate(lines) if _PYTEST_SHORT_SUMMARY.fullmatch(line)]
    start = headings[0] + 1 if len(headings) == 1 else len(lines) - 1
    if len(headings) > 1 or any(
        line.startswith(("ERROR ", "ERROR:", "INTERNALERROR", "FAILED ", "SKIPPED ", "RERUN ", "XFAIL ", "XPASS "))
        or re.match(r"(?:=+ )?\d+ (?:passed|failed|errors?|skipped)\b", line) for line in lines[:start]
    ):
        return "unknown"
    if rc == 0 and not counts["failure"] and start == len(lines) - 1:
        return "pass"
    # Captured streams may appear only in the report, for example with --show-capture=no.
    captured = [node.text or "" for case in cases for node in case if node.tag in ("system-out", "system-err")]
    if (rc != 1 or len(headings) != 1
            or any(_PYTEST_ENVIRONMENT_DIAGNOSTIC.search(text)
                   or re.search(r"\b(?!AssertionError\b)\w*(?:Error|Exception):", text)
                   for text in lines[:start] + captured)):
        return "unknown"

    failures = {_junit_testcase_label(case): case.find("failure") for case in cases
                if case.find("failure") is not None}
    approved = set(paths.values())
    for line in lines[start:-1]:
        row = _pytest_failure_row(line, approved)
        if row is None:
            return "unknown"
        node, detail = row
        path, _, selector = node.partition("::")
        base, bracket, params = selector.partition("[")
        owner, _, name = base.rpartition("::")
        module = path.replace("\\", "/").removesuffix(".py").replace("/", ".")
        classname = module + "." + owner.replace("::", ".") if owner else module
        label = f"{classname}::{name}{bracket}{params}"
        failure = failures.pop(label, None)
        if failure is None or not _pytest_junit_assertion(failure, detail):
            return "unknown"
    return "product_assertion" if counts["failure"] and not failures else "unknown"


def qualify_junit_xml(raw: bytes, *, expected: dict, observed: dict) -> dict:
    """Corroborate pytest xUnit rows with the approved plan and native capture.

    The plan and capture bind run_id, target, candidate, tool, version, test_files
    and cases. The capture also supplies raw_sha256, completed, exit_code and streams.
    """
    result = dict(qualified=False, classification="unknown", summary=dict(passed=0, failed=0, skipped=0),
                  test_names=[], reasons=[])
    try:
        if not isinstance(raw, bytes):
            raise ValueError("Missing raw report bytes")
        cases, counts = _pytest_junit_cases(raw)
        result["summary"] = dict(passed=counts["pass"], failed=counts["failure"] + counts["error"],
                                 skipped=counts["skipped"])
        result["test_names"] = [_junit_testcase_label(case) for case in cases]
        if not isinstance(expected, dict) or not isinstance(observed, dict):
            raise ValueError("Missing execution identity")
        for key in ("run_id", "target", "candidate", "tool", "version"):
            value = expected.get(key)
            if not isinstance(value, str) or not value.strip() or value != observed.get(key):
                raise ValueError(f"Missing or mismatched {key}")
        files = expected.get("test_files")
        if (not isinstance(files, list) or not files or files != observed.get("test_files")
                or not all(isinstance(path, str) and path.strip() for path in files)):
            raise ValueError("Missing or mismatched test files")
        paths = _pytest_case_paths(cases, {path.replace("\\", "/") for path in files})
        for capture in (expected, observed):
            labels = capture.get("cases")
            if not isinstance(labels, list) or len(labels) != len(paths):
                raise ValueError("Missing, duplicated or mismatched cases")
            labels = [label[0] if isinstance(label, (tuple, list)) and tuple(label[1:]) == ("", "") else label
                      for label in labels]
            if not all(isinstance(label, str) for label in labels) or set(labels) != paths.keys():
                raise ValueError("Missing, duplicated or mismatched cases")
        if observed.get("raw_sha256") != hashlib.sha256(raw).hexdigest():
            raise ValueError("Raw report digest mismatch")
        stdout, rc = observed.get("stdout"), observed.get("exit_code")
        if (observed.get("completed") is not True or type(rc) is not int or observed.get("tool") != "pytest"
                or observed.get("stderr") != "" or not isinstance(stdout, str) or len(stdout) > 1_000_000):
            raise ValueError("Incomplete or unsupported native execution")
    except (ET.ParseError, LookupError):
        result["reasons"].append("Malformed or unsupported pytest JUnit XML")
    except ValueError as error:
        result["reasons"].append(str(error))
    else:
        classification = _pytest_junit_outcome(cases, paths, counts, stdout, rc)
        result.update(qualified=classification == "pass", classification=classification)
        if classification != "pass":
            result["reasons"].append("Native pytest assertion matches the failing case" if classification == "product_assertion"
                                     else "Outcomes or diagnostics do not corroborate the report")
    return result


def ingest_sdv_text(text: str, require_rollback: bool = False) -> dict:
    result = _base_result("sdv-text", passed=1, failed=0, skipped=0)
    normalized = text.replace("\r\n", "\n")

    for line in normalized.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        result["diagnostics"].append(stripped)
        if any(token in lower for token in ("error", "defect", "violat", "failed")):
            result["errors"].append(stripped)
        elif any(token in lower for token in ("warning", "caution")):
            result["warnings"].append(stripped)

    if result["errors"]:
        result["summary"]["failed"] = len(result["errors"])
        result["summary"]["passed"] = 0

    result["sdv_verified"] = len(result["errors"]) == 0
    result["driver_analysis_verified"] = len(result["errors"]) == 0
    result["ok"] = len(result["errors"]) == 0
    return _finalize_result(result, require_rollback=require_rollback, validate_failure_tests=False)


def ingest_msbuild_warning_text(text: str, require_rollback: bool = False) -> dict:
    result = _base_result("msbuild-warning-text", passed=1, failed=0, skipped=0)
    normalized = text.replace("\r\n", "\n")

    warning_lines = []
    error_lines = []
    for line in normalized.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if ": warning " in lower or lower.startswith("warning "):
            warning_lines.append(stripped)
            result["diagnostics"].append(stripped)
        elif ": error " in lower or lower.startswith("error "):
            error_lines.append(stripped)
            result["diagnostics"].append(stripped)

    result["warnings"].extend(warning_lines)
    result["errors"].extend(error_lines)
    if error_lines:
        result["summary"]["failed"] = len(error_lines)
        result["summary"]["passed"] = 0

    diagnostic_blob = "\n".join(result["diagnostics"]).lower()
    result["sdv_verified"] = "static driver verifier" in diagnostic_blob or " sdv" in diagnostic_blob
    result["driver_analysis_verified"] = any(
        token in diagnostic_blob for token in ("sal", "prefast", "wdk analysis", "static driver verifier", " sdv")
    )
    result["irql_verified"] = any(token in diagnostic_blob for token in ("irql", "passive_level", "dispatch_level", "pageable"))
    result["ioctl_boundary_verified"] = any(
        token in diagnostic_blob for token in ("ioctl", "user buffer", "buffer length", "malformed input")
    )
    result["ok"] = len(result["errors"]) == 0
    return _finalize_result(result, require_rollback=require_rollback, validate_failure_tests=False)


def ingest_sarif(text: str, require_rollback: bool = False) -> dict:
    data = json.loads(text)
    result = _base_result("sarif", passed=1, failed=0, skipped=0)

    warning_lines = []
    error_lines = []

    runs = data.get("runs") or []
    if not runs:
        error_lines.append("No analysis run was recorded")

    for run in runs:
        if any(invocation.get("executionSuccessful") is False for invocation in (run.get("invocations") or [])):
            error_lines.append("Tool execution failed")
        entries = run.get("results")
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise TypeError("SARIF results must be a list or null")
        for entry in entries:
            level = str(entry.get("level", "warning")).lower()
            rule_id = entry.get("ruleId", "unknown-rule")
            message = ((entry.get("message") or {}).get("text") or "").strip()
            line = f"{rule_id}: {message}".strip()
            result["diagnostics"].append(line)
            suppressions = entry.get("suppressions") or []
            if suppressions and not any(
                suppression.get("status") in ("underReview", "rejected") for suppression in suppressions
            ):
                continue
            if level == "error":
                error_lines.append(line)
            else:
                warning_lines.append(line)

    result["warnings"].extend(warning_lines)
    result["errors"].extend(error_lines)
    if error_lines:
        result["summary"]["failed"] = len(error_lines)
        result["summary"]["passed"] = 0

    diagnostic_blob = "\n".join(result["diagnostics"]).lower()
    result["sdv_verified"] = "static driver verifier" in diagnostic_blob or " sdv" in diagnostic_blob
    result["driver_analysis_verified"] = any(
        token in diagnostic_blob for token in ("sal", "prefast", "wdk analysis", "static driver verifier", " sdv", "driver verifier")
    )
    result["irql_verified"] = any(token in diagnostic_blob for token in ("irql", "passive_level", "dispatch_level", "pageable"))
    result["ioctl_boundary_verified"] = any(
        token in diagnostic_blob for token in ("ioctl", "user buffer", "buffer length", "malformed input", "invalid input")
    )
    result["ok"] = len(result["errors"]) == 0
    return _finalize_result(result, require_rollback=require_rollback, validate_failure_tests=False)


def ingest_wdk_analysis_text(text: str, require_rollback: bool = False) -> dict:
    result = _base_result("wdk-analysis-text", passed=1, failed=0, skipped=0)
    normalized = text.replace("\r\n", "\n")

    for line in normalized.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if any(token in lower for token in ("warning", "error", "analysis", "sal", "sdv", "irql", "ioctl", "buffer")):
            result["diagnostics"].append(stripped)
        if ": error " in lower or lower.startswith("error "):
            result["errors"].append(stripped)
        elif ": warning " in lower or lower.startswith("warning "):
            result["warnings"].append(stripped)

    if result["errors"]:
        result["summary"]["failed"] = len(result["errors"])
        result["summary"]["passed"] = 0

    diagnostic_blob = "\n".join(result["diagnostics"]).lower()
    result["sdv_verified"] = "static driver verifier" in diagnostic_blob or " sdv" in diagnostic_blob
    result["driver_analysis_verified"] = any(
        token in diagnostic_blob for token in ("sal", "prefast", "wdk analysis", "static driver verifier", " sdv", "driver verifier")
    )
    result["irql_verified"] = any(token in diagnostic_blob for token in ("irql", "passive_level", "dispatch_level", "pageable"))
    result["ioctl_boundary_verified"] = any(
        token in diagnostic_blob for token in ("ioctl", "user buffer", "buffer length", "malformed input", "invalid input")
    )
    result["ok"] = len(result["errors"]) == 0
    return _finalize_result(result, require_rollback=require_rollback, validate_failure_tests=False)


def ingest_test_results(path: Path, kind: str, require_rollback: bool = False) -> dict:
    text = path.read_text(encoding="utf-8")
    if kind == "pytest-text":
        return ingest_pytest_text(text, require_rollback=require_rollback)
    if kind == "junit-xml":
        return ingest_junit_xml(text, require_rollback=require_rollback)
    if kind == "sdv-text":
        return ingest_sdv_text(text, require_rollback=require_rollback)
    if kind == "msbuild-warning-text":
        return ingest_msbuild_warning_text(text, require_rollback=require_rollback)
    if kind == "sarif":
        return ingest_sarif(text, require_rollback=require_rollback)
    if kind == "wdk-analysis-text":
        return ingest_wdk_analysis_text(text, require_rollback=require_rollback)
    raise ValueError(f"Unsupported test result kind: {kind}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Normalize test results for runtime governance.")
    parser.add_argument("--file", required=True)
    parser.add_argument("--kind", choices=["pytest-text", "junit-xml", "sdv-text", "msbuild-warning-text", "sarif", "wdk-analysis-text"], required=True)
    parser.add_argument("--require-rollback", action="store_true")
    parser.add_argument(
        "--out",
        default=None,
        help="Write result JSON to this path (parent dirs are created automatically). "
             "Standard artifact path: artifacts/runtime/test-results/latest.json",
    )
    args = parser.parse_args()

    result = ingest_test_results(Path(args.file), args.kind, require_rollback=args.require_rollback)
    out_str = json.dumps(result, ensure_ascii=False, indent=2)
    print(out_str)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_str, encoding="utf-8")

    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
