#!/usr/bin/env python3
"""
Normalize test runner output into runtime-governance check payloads.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit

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
_MAX_FAILED_TESTS = 32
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
    if (len(diagnostics) != int(total[1]) or not 1 <= len(diagnostics) <= _MAX_FAILED_TESTS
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


def _junit_case_outcome(case: ET.Element, *, node: bool = False) -> str:
    skipped = case.find("skipped")
    if node and skipped is not None:
        return skipped.attrib["type"]
    if case.find("failure") is not None or case.find("error") is not None:
        return "failed"
    return "skipped" if skipped is not None else "passed"


def _junit_case_counts(cases: list[ET.Element], *, node: bool = False) -> Counter:
    return Counter(_junit_case_outcome(case, node=node) for case in cases)


def _junit_suites(container: ET.Element) -> Iterator[ET.Element]:
    """Yield the outermost descendant suites, including those under wrappers."""
    pending = list(reversed(container))
    while pending:
        child = pending.pop()
        if child.tag == "testsuite":
            yield child
        else:
            pending.extend(reversed(child))


def _junit_suite_counts(suite: ET.Element) -> tuple[int, int, int]:
    tests = int(suite.get("tests") or 0)
    failed = int(suite.get("failures") or 0) + int(suite.get("errors") or 0)
    skipped = int(suite.get("skipped", suite.get("skip", "0")) or 0)
    cases = list(suite.iter("testcase"))

    children = list(_junit_suites(suite))
    child_cases = {case for child in children for case in child.iter("testcase")}
    local = [case for case in cases if case not in child_cases]
    local_counts = _junit_case_counts(local)
    local_failed, local_skipped = local_counts["failed"], local_counts["skipped"]
    if not children:
        # Node includes one failed todo or skipped test in both counters.
        skipped -= sum(case.find("failure") is not None and node.get("type") in ("skipped", "todo")
                       for case in local for node in case.findall("skipped"))
        failed, skipped = max(failed, local_failed), max(skipped, local_skipped)
        return max(tests - failed - skipped, 0), failed, skipped

    child_counts = [_junit_suite_counts(child) for child in children]
    _, child_failed, child_skipped = map(sum, zip(*child_counts))
    row_failed, row_skipped = child_failed + local_failed, child_skipped + local_skipped
    total = sum(map(sum, child_counts)) + len(local)
    # Node counts a failed child suite as one failure and one skip of its parent.
    if tests <= total == len(cases) and (row_failed or row_skipped and not failed):
        return total - row_failed - row_skipped, row_failed, row_skipped

    # Parent counters can describe the whole subtree or only its own rows.
    # Deduct every failure and skip from one total, so none can become a pass.
    failed, skipped, total = max(failed, row_failed), max(skipped, row_skipped), max(tests, total)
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
        suite_passed, suite_failed, suite_skipped = _junit_suite_counts(suite)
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
        failed_rows += _collect_junit_testcase_errors(testcase, label, errors)
        if label not in test_names:
            test_names.append(label)

    direct_counts = _junit_case_counts(direct_testcases)
    passed += direct_counts["passed"]
    failed += direct_counts["failed"]
    skipped += direct_counts["skipped"]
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


_NODE_TOTALS = ("tests", "suites", "pass", "fail", "cancelled", "skipped", "todo")
_NODE_ASSERTION = re.compile(
    r"\A\n(?P<bracket>\[)?Error \[ERR_TEST_FAILURE\]: (?P<message>[\s\S]*?)"
    r"(?(bracket)\]|(?:\n[ \t]+at [^\n]+)+) \{\n"
    r"  code: 'ERR_TEST_FAILURE',\n  failureType: 'testCodeFailure',\n"
    r"  cause: (?:\[)?AssertionError \[ERR_ASSERTION\](?=[:\s\]])",
)
_NODE_FRAME = re.compile(r"^[ \t]+at (.+)$", re.MULTILINE)
_NODE_TAP_ROW = re.compile(r"[ \t]*(?:not )?ok [0-9]+(?:[ \t]|$)")


def _node_report_path(name: str, worktree: Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.join(worktree, name)))


def _node_oracle_assertion(failure: ET.Element, worktree: Path, test_path: str) -> bool:
    detail = failure.text or ""
    cause = _NODE_ASSERTION.match(detail)
    message = failure.get("message", "")
    if (failure.get("type") != "testCodeFailure" or cause is None
            or _PYTEST_ENVIRONMENT_DIAGNOSTIC.search(detail)
            or _PYTEST_ENVIRONMENT_DIAGNOSTIC.search(message)):
        return False
    # The detail keeps message line breaks; the XML attribute flattens them.
    original = cause["message"]
    if ("".join(original.split()) != "".join(message.split())
            or re.search(r"^[ \t]*at ", original, re.MULTILINE)):
        return False
    # A describe callback can fail as a testcase without counting as a test.
    if re.search(r"^[ \t]+at Suite\.createBuild \(node:internal/test_runner/test:", detail[cause.end():], re.MULTILINE):
        return False
    for frame in _NODE_FRAME.finditer(detail, cause.end()):
        location = frame[1].removeprefix("async ")
        if location.endswith(")") and " (" in location:
            location = location.split(" (", 1)[1][:-1]
        if location.startswith("node:"):
            continue
        source, *position = location.rsplit(":", 2)
        if len(position) != 2 or not all(part.isdecimal() for part in position):
            return False
        if source.startswith("file://"):
            uri = urlsplit(source)
            source = unquote(uri.path)
            if uri.netloc:
                source = "//" + uri.netloc + source
            elif os.name == "nt" and re.match(r"^/[a-zA-Z]:", source):
                source = source[1:]
        return _node_report_path(source, worktree) == test_path
    return False


def _node_tap_agrees(raw: bytes, rc: int, totals: list[int]) -> bool:
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeError:
        return False
    if (len(lines) < 3 or lines[0] != "TAP version 13" or lines[-1]
            or not re.fullmatch(r"# duration_ms [0-9]+(?:\.[0-9]+)?", lines[-2])):
        return False
    footer = [f"# {label} {count}" for label, count in zip(_NODE_TOTALS, totals, strict=True)]
    if lines[-len(footer) - 2:-2] != footer:
        return False
    rows = [line for line in lines if _NODE_TAP_ROW.match(line)]
    if len(rows) != totals[0] + totals[1]:
        return False
    if any(line.strip() == "failureType: 'hookFailed'" for line in lines):
        return False
    return rc != 0 or not any(
        line.lstrip(" \t").startswith("not ok ") and not re.search(r"[ \t]# TODO(?:[ \t]|$)", line)
        for line in rows
    )


def ingest_node_junit(raw: bytes, rc: int, worktree: Path, test_file: str, *,
                      tap: bytes, stderr: str = "") -> tuple[dict, dict | None] | None:
    """Qualify the Node reporter's case rows against its own terminal counters."""
    if type(rc) is not int or rc not in (0, 1) or b"<!DOCTYPE" in raw:
        return None
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        root = ET.fromstring(raw.decode("utf-8"), parser=parser)
    except (ET.ParseError, UnicodeError, ValueError):
        return None
    if root.tag != "testsuites" or root.attrib or len(root) < 9:
        return None
    footer = root[-8:]
    if any(node.tag is not ET.Comment for node in footer) or raw.count(b"<!--") != len(footer):
        return None
    totals = []
    for label, comment in zip(_NODE_TOTALS, footer[:-1], strict=True):
        match = re.fullmatch(rf" {label} ([0-9]{{1,9}}) ", comment.text or "")
        if match is None:
            return None
        totals.append(int(match[1]))
    if not re.fullmatch(r" duration_ms [0-9]+(?:\.[0-9]+)? ", footer[-1].text or ""):
        return None
    if not _node_tap_agrees(tap, rc, totals):
        return None

    test_path = _node_report_path(test_file, worktree)
    cases = []
    parents = {}
    groups = list(root.iter("testsuite"))
    for group in [root, *groups]:
        children = root[:-8] if group is root else list(group)
        if ((group.text or "").strip() or any((child.tail or "").strip() for child in group)
                or any(child.tag not in ("testcase", "testsuite") for child in children)):
            return None
        if group is not root:
            name = group.get("name")
            if not children or not name or _node_report_path(name, worktree) == test_path:
                return None
            # The suite attributes tally immediate children, counting a child
            # suite with a nonzero failures attribute as both failed and skipped.
            failed_suites = sum(c.tag == "testsuite" and c.get("failures") not in (None, "0") for c in children)
            expected = (len(children), failed_suites + sum(c.find("failure") is not None for c in children),
                        failed_suites + sum(c.find("skipped") is not None for c in children), 0, 0)
            if tuple(group.get(key) for key in ("tests", "failures", "skipped", "errors", "disabled")) != tuple(map(str, expected)):
                return None
        parents.update((child, group) for child in children)
        cases.extend(child for child in children if child.tag == "testcase")

    failed = []
    failed_groups = set()
    for case in cases:
        name = case.get("name")
        if not name or _node_report_path(name, worktree) == test_path:
            return None
        skipped, failures = case.findall("skipped"), case.findall("failure")
        if (len(case) != len(skipped) + len(failures) or len(skipped) > 1 or len(failures) > 1
                or (case.text or "").strip() or any(len(child) or (child.tail or "").strip() for child in case)
                or (skipped and skipped[0].get("type") not in ("todo", "skipped"))
                or (skipped and failures and (skipped[0].get("type") != "todo"
                                             or failures[0].get("type") != "testCodeFailure"))
                or bool(failures) != ("failure" in case.attrib)
                or (failures and failures[0].get("message") != case.get("failure"))):
            return None
        if failures and not skipped:
            parts = [name]
            group = parents[case]
            while group is not root:
                parts.append(group.attrib["name"])
                failed_groups.add(group)
                group = parents[group]
            parts.append(test_file)
            failed.append(("::".join(reversed(parts)), failures[0]))

    row_counts = _junit_case_counts(cases, node=True)
    tests, suites, passed, failures, cancelled, skipped, todo = totals
    # Each TAP result has one JUnit node. A t.test() parent is a testsuite,
    # while an empty or skipped describe is a testcase. Only test outcomes
    # enter pass/fail/skip/todo. A failing parent has no JUnit failure row,
    # so require every counted failure to have one and reserve its ancestors
    # as suites. Excess skipped rows must also fit in the suite total.
    skipped_suites = row_counts["skipped"] - skipped
    if (not cases or tests + suites != len(cases) + len(groups)
            or tests != passed + failures + skipped + todo or cancelled
            or failures != len(failed) or todo != row_counts["todo"]
            or skipped_suites < 0 or len(failed_groups) + skipped_suites > suites):
        return None
    summary = {"passed": passed, "failed": len(failed), "skipped": skipped + todo}
    if rc == 0:
        return (summary, None) if passed and not failed else None
    if not 1 <= len(failed) <= _MAX_FAILED_TESTS or _PYTEST_ENVIRONMENT_DIAGNOSTIC.search(stderr):
        return None
    names = [name for name, _ in failed]
    if (sum(map(len, names)) > _PYTEST_EVIDENCE_LIMIT or len(set(names)) != len(names)
            or any(not _node_oracle_assertion(failure, worktree, test_path) for _, failure in failed)):
        return None
    diagnostic_limit = _PYTEST_EVIDENCE_LIMIT // len(failed)
    return summary, {
        "summary": f"{len(failed)} failed, {passed} passed, {skipped + todo} skipped",
        "failed_tests": names,
        "diagnostics": [f"{name} - {failure.get('message', '')}"[:diagnostic_limit] for name, failure in failed],
    }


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
