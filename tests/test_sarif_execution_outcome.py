"""SARIF evidence separates a failed tool run from findings the project suppressed (#334).

The shapes come from real `dotnet build -p:ErrorLog=...` output of a C# consumer:
a clean Roslyn run has no `invocations`, and a `#pragma warning disable` finding is
still listed, at level `error` under TreatWarningsAsErrors, while the build succeeds.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools.test_result_ingestor import ingest_sarif

ROSLYN = {"driver": {"name": "Microsoft (R) Visual C# Compiler", "version": "4.14.0"}}


def finding(level="error", rule="CS8602", **extra):
    return {"ruleId": rule, "level": level, "message": {"text": "Possible null dereference."}, **extra}


def report(*runs):
    return json.dumps({"version": "2.1.0", "runs": list(runs)})


def run(*results, **extra):
    return {"tool": ROSLYN, "results": list(results), **extra}


def assert_not_a_pass(payload):
    assert payload["ok"] is False
    assert payload["summary"]["passed"] == 0 and payload["summary"]["failed"] >= 1
    assert payload["errors"]


@pytest.mark.parametrize("invocations", [
    [{"executionSuccessful": False}],
    [{"executionSuccessful": True}, {"executionSuccessful": False}],
])
def test_a_failed_tool_run_is_not_a_pass(invocations):
    payload = ingest_sarif(report(run(invocations=invocations)))
    assert_not_a_pass(payload)
    assert "execution" in " ".join(payload["errors"]).lower()


@pytest.mark.parametrize("text", ['{"version": "2.1.0", "runs": []}', "{}", '{"version": "2.1.0", "runs": null}'])
def test_a_report_without_any_run_is_not_a_pass(text):
    assert_not_a_pass(ingest_sarif(text))


def test_a_failed_run_after_a_clean_one_is_not_a_pass():
    assert_not_a_pass(ingest_sarif(report(run(), run(invocations=[{"executionSuccessful": False}]))))


@pytest.mark.parametrize("extra", [{}, {"invocations": [{"executionSuccessful": True}]}])
def test_a_clean_run_still_passes(extra):
    payload = ingest_sarif(report(run(**extra)))
    assert payload["ok"] is True and payload["errors"] == payload["warnings"] == []


@pytest.mark.parametrize("suppression", [{"kind": "inSource"}, {"kind": "external", "status": "accepted"}])
def test_an_accepted_suppression_is_not_a_failure(suppression):
    payload = ingest_sarif(report(run(finding(suppressions=[suppression]))))
    assert payload["ok"] is True and payload["errors"] == payload["warnings"] == []


@pytest.mark.parametrize("suppressions", [
    [], None, [{"kind": "external", "status": "underReview"}], [{"kind": "external", "status": "rejected"}],
    [{"kind": "inSource"}, {"kind": "external", "status": "rejected"}],
])
def test_an_unaccepted_suppression_still_fails(suppressions):
    assert_not_a_pass(ingest_sarif(report(run(finding(suppressions=suppressions)))))


def test_a_suppressed_finding_does_not_hide_a_real_one():
    payload = ingest_sarif(report(run(finding(suppressions=[{"kind": "inSource"}]), finding(rule="CS0029"))))
    assert_not_a_pass(payload)
    assert len(payload["errors"]) == 1 and payload["errors"][0].startswith("CS0029")


def test_warnings_still_do_not_fail():
    payload = ingest_sarif(report(run(finding("warning", "CS0219"))))
    assert payload["ok"] is True and len(payload["warnings"]) == 1


def test_the_command_reports_a_failed_tool_run(tmp_path):
    source = tmp_path / "failed.sarif"
    source.write_text(report(run(invocations=[{"executionSuccessful": False}])), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-m", "governance_tools.test_result_ingestor", "--file", str(source), "--kind", "sarif"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 1 and json.loads(done.stdout)["ok"] is False


@pytest.mark.parametrize("results", [None, []])
def test_a_failed_run_without_results_is_a_structured_failure(results):
    assert_not_a_pass(ingest_sarif(report({"tool": ROSLYN, "results": results,
                                           "invocations": [{"executionSuccessful": False}]})))


def test_a_clean_run_with_null_results_passes():
    assert ingest_sarif(report({"tool": ROSLYN, "results": None}))["ok"] is True


@pytest.mark.parametrize("results", [False, 0, "", {}])
def test_malformed_results_never_pass(results):
    with pytest.raises(TypeError):
        ingest_sarif(report({"tool": ROSLYN, "results": results}))
