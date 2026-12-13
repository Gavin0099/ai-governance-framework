"""Ingest test evidence and prepare a closeout candidate in one stdlib-only call.

Preparation, R1/R2 ownership and policy binding remain exclusively with
prepare_closeout_candidate. This entry never executes closeout or promotion.
Without test_cmd or junit_xml, an existing latest.json is validated and reused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools import prepare_closeout_candidate as preparation
from governance_tools import shared_closeout_ownership as ownership
from runtime_hooks.core._git_environment import isolated_git_environment


_LATEST = "artifacts/runtime/test-results/latest.json"
_KINDS = ("auto", "pytest-text", "junit-xml", "generic", "tap")
_TOOLS = ["python", "test_result_ingestor", "prepare_closeout_candidate", "quick_closeout"]
_COVERAGE_ERROR = re.compile(
    r"Missing required failure-test coverage: (?:invalid_input|boundary|failure_path|rollback_cleanup)"
)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _resolve_test_executable(command: str, root: Path) -> str:
    """Resolve once and reject Windows batch launchers before starting a process."""
    if os.path.dirname(command):
        executable = Path(command)
        if not executable.is_absolute():
            executable = root / executable
    else:
        resolved = shutil.which(command)
        _require(resolved is not None, "test command executable could not be resolved")
        executable = Path(resolved)
    executable = executable.resolve(strict=True)
    _require(executable.suffix.lower() not in (".cmd", ".bat"),
             "Windows batch test commands are unsupported; use a native executable (e.g. .exe)")
    return str(executable)


def _generic_junit(text: str) -> str:
    """Translate explicit Node/TAP counters, never invent a passing test.

    Node's TAP and spec reporters expose pass/fail counters. Plain TAP without
    counters must have an exact top-level plan and no nested suites.
    """
    counts = {}
    for label in ("pass", "fail", "skipped", "cancelled", "todo", "tests"):
        matches = re.findall(rf"(?m)^\s*(?:#|ℹ)\s+{label}\s+(\d+)\s*$", text)
        _require(len(matches) <= 1, f"ambiguous generic {label} count")
        if matches:
            counts[label] = int(matches[0])
    _require(not re.search(r"(?im)^\s*Bail out!", text), "TAP bailed out")
    if "pass" in counts or "fail" in counts:
        _require("pass" in counts and "fail" in counts, "generic output needs pass and fail counts")
        passed = counts["pass"]
        failed = counts["fail"] + counts.get("cancelled", 0)
        skipped = counts.get("skipped", 0) + counts.get("todo", 0)
        if "tests" in counts:
            _require(counts["tests"] == passed + failed + skipped, "inconsistent generic test total")
        _require(counts["fail"] > 0 or not re.search(r"(?m)^not ok\b", text),
                 "TAP failure contradicts passing counters")
    else:
        plans = re.findall(r"(?m)^1\.\.(\d+)\s*$", text)
        cases = re.findall(r"(?m)^(not ok|ok)\b([^\n]*)", text)
        _require(len(plans) == 1 and len(cases) == int(plans[0]), "unrecognized or incomplete TAP output")
        _require(not re.search(r"(?m)^\s+(?:not ok|ok)\b", text), "nested TAP needs explicit counters")
        skipped = sum(bool(re.search(r"#\s*(?:SKIP|TODO)\b", body, re.I)) for _, body in cases)
        failed = sum(state == "not ok" and not re.search(r"#\s*(?:SKIP|TODO)\b", body, re.I)
                     for state, body in cases)
        passed = len(cases) - skipped - failed
    suite = ET.Element("testsuite", tests=str(passed + failed + skipped),
                       failures=str(failed), errors="0", skipped=str(skipped))
    return ET.tostring(suite, encoding="unicode")


def _ingest(root: Path, framework: Path, latest: Path, output: str,
            kind: str, junit_xml: Path | str | None) -> int:
    if junit_xml is not None:
        source = Path(junit_xml)
        if not source.is_absolute():
            source = root / source
        text, kind = source.read_text(encoding="utf-8-sig"), "junit-xml"
    else:
        text = output
        if kind == "auto":
            if text.lstrip("\ufeff \t\r\n").startswith("<"):
                kind = "junit-xml"
            elif re.search(r"\d+\s+passed\b", text):
                kind = "pytest-text"
            else:
                kind = "generic"
        if kind in ("generic", "tap"):
            # Reuse the canonical JUnit ingestor; do not add parser/gate policy.
            text, kind = _generic_junit(text), "junit-xml"
    latest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="quick-closeout-") as directory:
        source = Path(directory) / "test-results.txt"
        source.write_text(text, encoding="utf-8")
        # A failed invocation must never fall back to a previous passing artifact.
        latest.unlink(missing_ok=True)
        result = subprocess.run(
            [sys.executable, "-B", str(framework / "governance_tools/test_result_ingestor.py"),
             "--file", str(source), "--kind", kind, "--out", str(latest)],
            cwd=root, shell=False, env=isolated_git_environment(),
            capture_output=True, encoding="utf-8", errors="replace",
        )
    return result.returncode


def _test_evidence(latest: Path) -> tuple[dict, list[str], list[str]]:
    data = json.loads(latest.read_text(encoding="utf-8-sig"))
    _require(isinstance(data, dict), "test results must be a JSON object")
    summary = data.get("summary")
    _require(isinstance(summary, dict), "missing test summary")
    _require(all(type(summary.get(key)) is int and summary[key] >= 0
                 for key in ("passed", "failed")), "invalid test counts")
    summary = {key: summary.get(key, 0) for key in ("passed", "failed", "skipped")}
    _require(type(summary["skipped"]) is int and summary["skipped"] >= 0, "invalid skipped count")
    warnings, errors = data.get("warnings", []), data.get("errors", [])
    _require(all(isinstance(items, list) and all(isinstance(item, str) for item in items)
                 for items in (warnings, errors)), "invalid ingestor diagnostics")
    _require(type(data.get("ok", True)) is bool, "invalid ingestor ok flag")
    _require(summary["failed"] > 0 or data.get("ok", True) or bool(errors),
             "ingestor failed without coverage diagnostics")
    return summary, warnings, errors


def _inspect_delivery_worktree(root: Path) -> dict:
    """Describe uncommitted delivery bytes without imposing a cleanliness gate."""
    env = isolated_git_environment()
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root)]
    head = subprocess.run(command + ["rev-parse", "HEAD"], env=env, check=True,
                          capture_output=True).stdout.decode("ascii").strip()
    # NUL records preserve spaces, Unicode, newlines and rename source paths.
    raw = subprocess.run(command + ["status", "--porcelain=v1", "--untracked-files=all", "-z"],
                         env=env, check=True, capture_output=True).stdout
    records = iter(raw.split(b"\0"))
    entries = set()
    for record in records:
        if not record:
            continue
        status = record[:2].decode("ascii")
        paths = [os.fsdecode(record[3:])]
        if "R" in status or "C" in status:
            paths.append(os.fsdecode(next(records)))
        for path in paths:
            if path == "artifacts/runtime" or path.startswith("artifacts/runtime/"):
                continue
            target = root / path
            try:
                if target.is_symlink():
                    link_text = os.fsencode(os.readlink(target))
                    digest = "SYMLINK:" + hashlib.sha256(link_text).hexdigest()
                elif target.is_file():
                    digest = "FILE:" + hashlib.sha256(target.read_bytes()).hexdigest()
                else:
                    digest = "MISSING"
            except FileNotFoundError:
                digest = "MISSING"
            entries.add((status, path, digest))
    dirty_paths = sorted({path for _, path, _ in entries})
    fingerprint = (hashlib.sha256(json.dumps(sorted(entries), ensure_ascii=True,
                                            separators=(",", ":")).encode("utf-8")).hexdigest()
                   if entries else None)
    return dict(state="UNCOMMITTED_HANDOFF" if entries else "CLEAN", head_commit=head,
                dirty_paths=dirty_paths, fingerprint=fingerprint)


def quick_closeout(consumer_root, framework_root, session_id, *, task_intent,
                   work_summary, artifacts_referenced=(), open_risks=(),
                   not_done="None", recommended_memory_update=None, checks_run=None,
                   tools_used=None, test_cmd=None, test_kind="auto", junit_xml=None) -> dict:
    """Fail closed before preparation unless positive, failure-free evidence exists.

    Coverage-category errors are advisory here only. The original ingestor JSON
    remains intact, and prepare() retains every ownership and Strict Gate check.
    """
    report = dict(status="REJECTED", session_id=session_id, generation=None,
                  candidate_identity=None, test_summary=None, ingestor_warnings=[],
                  delivery_worktree=None)
    try:
        _require(isinstance(session_id, str) and bool(session_id.strip()), "session_id must be nonempty")
        _require(test_kind in _KINDS, "unsupported test kind")
        _require(test_cmd is None or (isinstance(test_cmd, list) and bool(test_cmd)
                 and all(isinstance(arg, str) and "\0" not in arg for arg in test_cmd)
                 and bool(test_cmd[0].strip())),
                 "test_cmd must be a nonempty list of strings")
        _require(not isinstance(artifacts_referenced, str) and not isinstance(open_risks, str),
                 "artifact and risk collections must not be strings")
        payload = dict(task_intent=task_intent, work_summary=work_summary,
                       tools_used=list(_TOOLS) if tools_used is None else tools_used,
                       artifacts_referenced=list(artifacts_referenced), open_risks=list(open_risks),
                       checks_run="Pending test summary" if checks_run is None else checks_run,
                       not_done=not_done, recommended_memory_update=(work_summary
                       if recommended_memory_update is None else recommended_memory_update))
        preparation.render_inputs(payload)
        root, framework = preparation.validate_framework_binding(Path(consumer_root), Path(framework_root))
        preparation._preflight_session(root, session_id)
        latest = ownership._path(root, _LATEST)
        output = ""
        if test_cmd is not None:
            executable = _resolve_test_executable(test_cmd[0], root)
            result = subprocess.run([executable, *test_cmd[1:]], cwd=root, shell=False,
                                    env=isolated_git_environment(), capture_output=True,
                                    encoding="utf-8", errors="replace")
            if result.returncode != 0:
                report.update(status="TESTS_FAILED", error=f"test command exited with status {result.returncode}")
                return report
            output = result.stdout + "\n" + result.stderr
        rc = None
        if test_cmd is not None or junit_xml is not None:
            rc = _ingest(root, framework, latest, output, test_kind, junit_xml)
        summary, warnings, errors = _test_evidence(latest)
        report.update(test_summary=summary, ingestor_warnings=list(warnings))
        if summary["failed"] > 0:
            report.update(status="TESTS_FAILED", error="test summary contains failures")
            return report
        _require(summary["passed"] > 0, "test evidence contains no passing tests")
        _require(all(_COVERAGE_ERROR.fullmatch(error) for error in errors),
                 "ingestor reported non-coverage errors")
        _require(rc in (None, 0) or (rc == 1 and bool(errors)),
                 f"ingestor failed with status {rc}")
        report["ingestor_warnings"] = list(dict.fromkeys([*warnings, *errors]))
        if checks_run is None:
            payload["checks_run"] = (f"Tests: {summary['passed']} passed; {summary['failed']} failed; "
                                     f"{summary['skipped']} skipped ({_LATEST})")
        delivery = report["delivery_worktree"] = _inspect_delivery_worktree(root)
        if delivery["state"] == "UNCOMMITTED_HANDOFF":
            payload["open_risks"].append(
                f"UNCOMMITTED_HANDOFF: {len(delivery['dirty_paths'])} path(s) uncommitted "
                f"at HEAD {delivery['head_commit'][:8]} (fingerprint={delivery['fingerprint'][:16]}); "
                "not committed final delivery")
        prepared = preparation.prepare(root, framework, session_id, payload)
        _require(prepared.get("status") == "PREPARED", "candidate preparation did not succeed")
        report.update(status="PREPARED", generation=prepared["generation"],
                      candidate_identity=prepared["candidate_identity"])
    except (ValueError, TypeError, OSError, subprocess.SubprocessError, ET.ParseError) as exc:
        # prepare() may have reserved HOLD before an I/O failure; never undo R2.
        report["error"] = str(exc)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer-root", type=Path, required=True)
    parser.add_argument("--framework-root", type=Path, required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--task-intent", required=True)
    parser.add_argument("--work-summary", required=True)
    parser.add_argument("--artifacts", nargs="*", default=[])
    parser.add_argument("--not-done", default="None")
    parser.add_argument("--recommended-memory-update")
    parser.add_argument("--test-cmd-json")
    parser.add_argument("--junit-xml", type=Path)
    parser.add_argument("--test-kind", choices=_KINDS, default="auto")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        print(json.dumps(dict(status="REJECTED", session_id=None, generation=None,
                              candidate_identity=None, test_summary=None, ingestor_warnings=[],
                              error="invalid CLI arguments"), sort_keys=True))
        return 1
    try:
        command = json.loads(args.test_cmd_json) if args.test_cmd_json is not None else None
        _require(args.test_cmd_json is None or command is not None, "test command must be a JSON array")
    except ValueError as exc:
        report = dict(status="REJECTED", session_id=args.session_id, generation=None,
                      candidate_identity=None, test_summary=None, ingestor_warnings=[], error=str(exc))
    else:
        report = quick_closeout(
            args.consumer_root, args.framework_root, args.session_id,
            task_intent=args.task_intent, work_summary=args.work_summary,
            artifacts_referenced=args.artifacts, not_done=args.not_done,
            recommended_memory_update=args.recommended_memory_update, test_cmd=command,
            junit_xml=args.junit_xml, test_kind=args.test_kind,
        )
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0 if report["status"] == "PREPARED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
