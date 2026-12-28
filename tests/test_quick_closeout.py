"""Owner #334 acceptance: one command, real ingestion, delegated R1/R2 only.

Unit tests isolate binding/preparation; integration tests use committed disposable
submodule consumers and the actual preparer. No product worktree is committed.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from governance_tools import quick_closeout as quick
from tests import test_prepare_closeout_candidate as fixtures


LATEST = "artifacts/runtime/test-results/latest.json"
SUMMARY = {"passed": 3, "failed": 0, "skipped": 0}
EVIDENCE = {"summary": SUMMARY, "warnings": [], "errors": [], "ok": True}
IDENTITY = {"relative_path": "candidate.json", "sha256": "a" * 64}
TOOLS = ["python", "test_result_ingestor", "prepare_closeout_candidate", "quick_closeout"]
CLEAN_DELIVERY = dict(state="CLEAN", head_commit="b" * 40, dirty_paths=[], fingerprint=None)


def write_evidence(root, data=EVIDENCE):
    path = root / LATEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def call(root, **kwargs):
    options = dict(task_intent="Implement #334", work_summary="Closeout accelerator 已實作。")
    options.update(kwargs)
    return quick.quick_closeout(root, fixtures.FRAMEWORK, "session-A", **options)


def command(output, rc=0):
    return [sys.executable, "-B", "-c", f"import sys; sys.stdout.reconfigure(encoding='utf-8'); print({output!r}); sys.exit({rc})"]


@pytest.fixture
def unit(tmp_path, monkeypatch):
    # Only the adapter is isolated here; ingestion runs the real stdlib tool.
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    calls = []
    monkeypatch.setattr(quick.preparation, "validate_framework_binding",
                        lambda consumer, framework: (consumer, framework))
    monkeypatch.setattr(quick.preparation, "_preflight_session", lambda root, sid: None)
    monkeypatch.setattr(quick, "_inspect_delivery_worktree", lambda root: copy.deepcopy(CLEAN_DELIVERY))

    def prepare(root, framework, sid, payload):
        calls.append(copy.deepcopy(payload))
        return dict(status="PREPARED", generation=7, candidate_identity=IDENTITY)

    monkeypatch.setattr(quick.preparation, "prepare", prepare)
    write_evidence(tmp_path)
    return tmp_path, calls


def assert_rejected(report, calls, status="REJECTED"):
    assert report["status"] == status
    assert report["session_id"] == "session-A"
    assert report["generation"] is None
    assert report["candidate_identity"] is None
    assert report["error"]
    assert calls == []


@pytest.fixture
def delivery_repo(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    fixtures.git(tmp_path, "init", "--quiet")
    (tmp_path / "tracked.txt").write_text("original\n", encoding="utf-8")
    fixtures.git(tmp_path, "add", ".")
    fixtures.git(tmp_path, "commit", "-qm", "delivery fixture")
    return tmp_path


def test_delivery_clean_reports_exact_head_without_fingerprint(delivery_repo):
    root = delivery_repo
    assert quick._inspect_delivery_worktree(root) == dict(
        state="CLEAN", head_commit=fixtures.git(root, "rev-parse", "HEAD"),
        dirty_paths=[], fingerprint=None)


@pytest.mark.parametrize("stage", [False, True])
def test_delivery_dirty_tracks_content_and_status_deterministically(delivery_repo, stage):
    root = delivery_repo
    target = root / "tracked.txt"
    target.write_text("first edit\n", encoding="utf-8")
    if stage:
        fixtures.git(root, "add", "tracked.txt")
    first = quick._inspect_delivery_worktree(root)
    assert first["state"] == "UNCOMMITTED_HANDOFF"
    assert first["head_commit"] == fixtures.git(root, "rev-parse", "HEAD")
    assert first["dirty_paths"] == ["tracked.txt"]
    assert len(first["fingerprint"]) == 64
    assert quick._inspect_delivery_worktree(root) == first
    target.write_text("second edit\n", encoding="utf-8")
    assert quick._inspect_delivery_worktree(root)["fingerprint"] != first["fingerprint"]
    target.write_text("first edit\n", encoding="utf-8")
    assert quick._inspect_delivery_worktree(root) == first
    fixtures.git(root, "reset", "--quiet", "HEAD", "tracked.txt")
    unstaged = quick._inspect_delivery_worktree(root)
    fixtures.git(root, "add", "tracked.txt")
    assert quick._inspect_delivery_worktree(root)["fingerprint"] != unstaged["fingerprint"]


def test_delivery_deleted_and_untracked_paths_are_sorted_and_missing_is_stable(delivery_repo):
    root = delivery_repo
    (root / "tracked.txt").unlink()
    (root / 'new file "quoted".txt' if os.name != "nt" else root / "new file.txt").write_text("new")
    (root / "unicode-\u6e2c\u8a66.txt").write_text("evidence", encoding="utf-8")
    result = quick._inspect_delivery_worktree(root)
    expected = sorted(["tracked.txt", "unicode-\u6e2c\u8a66.txt",
                       'new file "quoted".txt' if os.name != "nt" else "new file.txt"])
    assert result["dirty_paths"] == expected
    assert result["state"] == "UNCOMMITTED_HANDOFF"
    assert quick._inspect_delivery_worktree(root) == result
    fixtures.git(root, "add", "-u")
    assert quick._inspect_delivery_worktree(root)["fingerprint"] != result["fingerprint"]


@pytest.mark.parametrize("runtime_file", ["artifacts/runtime", "artifacts/runtime/sessions/a/session.json"])
def test_delivery_ignores_runtime_itself_and_nested_artifacts(delivery_repo, runtime_file):
    root = delivery_repo
    runtime = root / runtime_file
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text("runtime")
    assert quick._inspect_delivery_worktree(root)["state"] == "CLEAN"
    fixtures.git(root, "add", runtime_file)
    assert quick._inspect_delivery_worktree(root)["state"] == "CLEAN"
    (root / "artifacts/runtime-other.txt").write_text("delivery")
    first = quick._inspect_delivery_worktree(root)
    assert first["dirty_paths"] == ["artifacts/runtime-other.txt"]
    runtime.write_text("changed runtime")
    assert quick._inspect_delivery_worktree(root) == first


@pytest.mark.parametrize("into_runtime", [False, True])
def test_delivery_rename_across_runtime_boundary_keeps_nonruntime_path(delivery_repo, into_runtime):
    root = delivery_repo
    if into_runtime:
        (root / "artifacts/runtime").mkdir(parents=True)
        fixtures.git(root, "mv", "tracked.txt", "artifacts/runtime/moved.txt")
        expected = ["tracked.txt"]
    else:
        fixtures.git(root, "mv", "tracked.txt", "renamed file.txt")
        expected = ["renamed file.txt", "tracked.txt"]
    result = quick._inspect_delivery_worktree(root)
    assert result["state"] == "UNCOMMITTED_HANDOFF" and result["dirty_paths"] == expected
    assert quick._inspect_delivery_worktree(root) == result


def test_delivery_git_children_are_isolated_and_do_not_lock(delivery_repo, monkeypatch):
    actual_run, commands = subprocess.run, []
    monkeypatch.setenv("GIT_EDITOR", "false")
    before = dict(os.environ)

    def inspect(args, **kwargs):
        commands.append(args)
        assert not any(key.upper().startswith("GIT_") for key in kwargs["env"])
        # #355-B: every governed child also disables the fsmonitor helper.
        assert args[:6] == ["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                            "-C", str(delivery_repo)]
        return actual_run(args, **kwargs)

    monkeypatch.setattr(quick.subprocess, "run", inspect)
    assert quick._inspect_delivery_worktree(delivery_repo)["state"] == "CLEAN"
    assert commands[0][6:] == ["rev-parse", "HEAD"]
    assert commands[1][6:] == ["status", "--porcelain=v1", "--untracked-files=all", "-z"]
    assert dict(os.environ) == before


def test_delivery_unsupported_git_override_is_not_used(delivery_repo, monkeypatch):
    monkeypatch.setenv("GIT_INDEX_FILE", "untrusted")
    monkeypatch.setattr(quick.subprocess, "run", lambda *a, **k: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="Git environment overrides unsupported"):
        quick._inspect_delivery_worktree(delivery_repo)


def test_uncommitted_handoff_prepares_and_appends_risk_without_mutating_caller(unit, monkeypatch):
    root, calls = unit
    delivery = dict(state="UNCOMMITTED_HANDOFF", head_commit="12345678" + "a" * 32,
                    dirty_paths=["one.txt", "two.txt"], fingerprint="f" * 64)
    monkeypatch.setattr(quick, "_inspect_delivery_worktree", lambda root: delivery)
    risks = ["Pending review"]
    report = call(root, open_risks=risks)
    assert report["status"] == "PREPARED" and report["delivery_worktree"] == delivery
    assert risks == ["Pending review"]
    assert calls[0]["open_risks"] == [
        "Pending review",
        "UNCOMMITTED_HANDOFF: 2 path(s) uncommitted at HEAD 12345678 "
        "(fingerprint=ffffffffffffffff); not committed final delivery",
    ]


def test_delivery_symlink_hashes_link_target_without_dereferencing(delivery_repo, monkeypatch):
    link = delivery_repo / "link.txt"
    link.write_text("same-content", encoding="utf-8")
    runtime_target = delivery_repo / "artifacts" / "runtime" / "secret.txt"
    runtime_target.parent.mkdir(parents=True, exist_ok=True)
    runtime_target.write_text("v1", encoding="utf-8")
    link_dest = {"value": "artifacts/runtime/secret.txt"}
    real_is_symlink = Path.is_symlink

    def fake_is_symlink(self):
        return True if self == link else real_is_symlink(self)

    def fake_readlink(path):
        if Path(path) == link:
            return link_dest["value"]
        raise AssertionError(f"unexpected readlink: {path}")

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr(quick.os, "readlink", fake_readlink)
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail("must not dereference symlink")
                        if self == link else Path.open(self, "rb").read())

    fp_target_a = quick._inspect_delivery_worktree(delivery_repo)["fingerprint"]
    runtime_target.write_text("v2-changed", encoding="utf-8")
    assert quick._inspect_delivery_worktree(delivery_repo)["fingerprint"] == fp_target_a
    link_dest["value"] = "other-target.txt"
    fp_target_b = quick._inspect_delivery_worktree(delivery_repo)["fingerprint"]
    assert fp_target_b != fp_target_a


def test_complete_eight_key_defaults_use_real_counts_without_invented_tools(unit):
    root, calls = unit
    result = call(root)
    assert result == dict(status="PREPARED", session_id="session-A", generation=7,
                          candidate_identity=IDENTITY, test_summary=SUMMARY, ingestor_warnings=[],
                          delivery_worktree=CLEAN_DELIVERY)
    assert calls == [dict(
        task_intent="Implement #334", work_summary="Closeout accelerator 已實作。",
        tools_used=TOOLS, artifacts_referenced=[], open_risks=[], not_done="None",
        checks_run=f"Tests: 3 passed; 0 failed; 0 skipped ({LATEST})",
        recommended_memory_update="Closeout accelerator 已實作。",
    )]
    assert not set(calls[0]["tools_used"]) & {"pytest", "test", "build", "lint", "make"}


def test_explicit_eight_key_values_are_preserved(unit):
    root, calls = unit
    assert call(root, artifacts_referenced=("evidence.txt",), open_risks=("Pending review",),
                tools_used=["python"], checks_run="Reviewed actual artifact", not_done="Review",
                recommended_memory_update="NO_UPDATE")["status"] == "PREPARED"
    assert calls[0]["artifacts_referenced"] == ["evidence.txt"]
    assert calls[0]["open_risks"] == ["Pending review"]
    assert calls[0]["tools_used"] == ["python"]
    assert calls[0]["checks_run"] == "Reviewed actual artifact"
    assert calls[0]["not_done"] == "Review"
    assert calls[0]["recommended_memory_update"] == "NO_UPDATE"


@pytest.mark.parametrize("field", ["task_intent", "work_summary"])
@pytest.mark.parametrize("value", ["", " \t", None, "line\nbreak"])
def test_invalid_required_input_rejects_before_execution(unit, monkeypatch, field, value):
    root, calls = unit
    monkeypatch.setattr(quick.subprocess, "run", lambda *a, **k: pytest.fail("must not execute"))
    assert_rejected(call(root, **{field: value}, test_cmd=command("3 passed")), calls)


@pytest.mark.parametrize("sid", ["", " ", None])
def test_empty_session_rejects_without_preparation(unit, sid):
    root, calls = unit
    result = quick.quick_closeout(root, fixtures.FRAMEWORK, sid,
                                  task_intent="Intent", work_summary="Summary")
    assert result["status"] == "REJECTED" and result["session_id"] == sid
    assert result["generation"] is None and calls == []


@pytest.mark.parametrize("value", [[], "python --version", [1], [""], ["x\0y"], {}, [" "]])
def test_invalid_test_command_rejects_without_shell_or_preparation(unit, value):
    root, calls = unit
    assert_rejected(call(root, test_cmd=value), calls)


@pytest.mark.parametrize("options", [
    {"artifacts_referenced": "evidence.txt"}, {"open_risks": "risk"},
    {"tools_used": "pytest"}, {"checks_run": ""}, {"not_done": "\n"},
    {"recommended_memory_update": ""}, {"test_kind": "invented"},
    {"artifacts_referenced": ["evidence.txt,other.txt"]},
])
def test_invalid_optional_payload_rejects(unit, options):
    root, calls = unit
    assert_rejected(call(root, **options), calls)


@pytest.mark.parametrize(("kind", "output", "expected"), [
    ("auto", "3 passed in 0.1s", SUMMARY),
    ("pytest-text", "3 passed, 2 skipped in 0.1s", dict(passed=3, failed=0, skipped=2)),
    ("generic", "ℹ tests 3\nℹ pass 3\nℹ fail 0\nℹ skipped 0", SUMMARY),
    ("tap", "TAP version 13\nok 1 - sample\n# tests 3\n# pass 3\n# fail 0", SUMMARY),
    ("auto", "# tests 3\n# pass 3\n# fail 0", SUMMARY),
    ("tap", "TAP version 13\n1..3\nok 1 - first\nok 2 - second\nok 3 - third", SUMMARY),
    ("junit-xml", '<testsuite tests="3" failures="0"/>', SUMMARY),
    ("auto", '<testsuite tests="3" failures="0"/>', SUMMARY),
])
def test_actual_ingestor_coverage_exit_one_is_advisory_with_passing_evidence(unit, kind, output, expected):
    root, calls = unit
    result = call(root, test_cmd=command(output), test_kind=kind)
    assert result["status"] == "PREPARED", result
    assert result["test_summary"] == expected
    assert len(calls) == 1
    latest = json.loads((root / LATEST).read_bytes())
    assert latest["summary"] == expected
    assert latest["ok"] is False  # Raw coverage classification was not weakened.
    assert "Missing required failure-test coverage: invalid_input" in result["ingestor_warnings"]
    assert not (root / LATEST).read_bytes().startswith(b"\xef\xbb\xbf")


def test_junit_file_with_bom_and_relative_path_is_ingested_without_test_command(unit):
    root, calls = unit
    (root / "results.xml").write_text('<testsuite tests="4" failures="0" skipped="1"/>', encoding="utf-8-sig")
    result = call(root, junit_xml="results.xml")
    assert result["status"] == "PREPARED", result
    assert result["test_summary"] == dict(passed=3, failed=0, skipped=1)
    assert len(calls) == 1


def test_captured_stderr_is_ingested_and_both_children_strip_git_environment(unit, monkeypatch):
    root, calls = unit
    monkeypatch.setenv("GIT_EDITOR", "false")
    monkeypatch.setenv("OPT334_SENTINEL", "kept")
    before = dict(os.environ)
    actual_run = subprocess.run
    commands = []

    def checked_run(args, **kwargs):
        assert kwargs["cwd"] == root and kwargs["shell"] is False
        assert kwargs["capture_output"] is True
        assert not any(key.upper().startswith("GIT_") for key in kwargs["env"])
        assert kwargs["env"]["OPT334_SENTINEL"] == "kept"
        commands.append(args)
        return actual_run(args, **kwargs)

    monkeypatch.setattr(quick.subprocess, "run", checked_run)
    cmd = [sys.executable, "-B", "-c", "import sys; print('3 passed',file=sys.stderr)"]
    assert call(root, test_cmd=cmd)["status"] == "PREPARED"
    assert commands[0] == [str(Path(cmd[0]).resolve()), *cmd[1:]] and len(commands) == 2
    assert len(calls) == 1 and dict(os.environ) == before


def test_failed_test_command_cannot_use_prior_passing_evidence(unit):
    root, calls = unit
    before = (root / LATEST).read_bytes()
    result = call(root, test_cmd=command("99 passed", rc=1))
    assert_rejected(result, calls, "TESTS_FAILED")
    assert result["test_summary"] is None
    assert (root / LATEST).read_bytes() == before


def test_test_command_launch_failure_rejects(unit):
    root, calls = unit
    assert_rejected(call(root, test_cmd=[str(root / "missing-executable")]), calls)


@pytest.mark.parametrize("suffix", [".bat", ".cmd", ".BAT", ".CmD"])
@pytest.mark.parametrize("relative", [False, True])
def test_batch_test_command_path_rejected_before_execution(unit, monkeypatch, suffix, relative):
    root, calls = unit
    target = root / ("test-runner" + suffix)
    target.write_text("@echo 3 passed\n", encoding="utf-8")
    monkeypatch.setattr(quick.subprocess, "run", lambda *a, **k: pytest.fail("must not execute"))
    executable = "./" + target.name if relative else str(target)
    result = call(root, test_cmd=[executable, "value & echo injected"])
    assert_rejected(result, calls)
    assert "batch" in result["error"] and ".exe" in result["error"]
    assert result["test_summary"] is None


@pytest.mark.parametrize("suffix", [".bat", ".cmd", ".BAT", ".CmD"])
def test_resolved_batch_launcher_rejected_before_execution(unit, monkeypatch, suffix):
    root, calls = unit
    target = root / ("test-runner" + suffix)
    target.write_text("@echo 3 passed\n", encoding="utf-8")
    lookups = []

    def which(name):
        lookups.append(name)
        return str(target)

    monkeypatch.setattr(quick.shutil, "which", which)
    monkeypatch.setattr(quick.subprocess, "run", lambda *a, **k: pytest.fail("must not execute"))
    result = call(root, test_cmd=["test-runner", "value & echo injected"])
    assert_rejected(result, calls)
    assert "batch" in result["error"] and ".exe" in result["error"]
    assert result["test_summary"] is None
    assert lookups == ["test-runner"]


@pytest.mark.skipif(os.name != "nt", reason="Windows PATH/PATHEXT resolution")
@pytest.mark.parametrize("suffix", [".bat", ".cmd"])
def test_windows_path_batch_launcher_rejected_before_execution(unit, monkeypatch, suffix):
    root, calls = unit
    target = root / ("test-runner" + suffix)
    target.write_text("@echo 3 passed\n", encoding="utf-8")
    monkeypatch.setenv("PATH", str(root))
    monkeypatch.setenv("PATHEXT", suffix.upper())
    monkeypatch.setattr(quick.subprocess, "run", lambda *a, **k: pytest.fail("must not execute"))
    result = call(root, test_cmd=["test-runner", "value & echo injected"])
    assert_rejected(result, calls)
    assert "batch" in result["error"] and ".exe" in result["error"]
    assert result["test_summary"] is None


def test_test_command_preserves_literal_empty_and_shell_arguments(unit):
    root, calls = unit
    cmd = [sys.executable, "-B", "-c",
           "import sys; assert sys.argv[1:] == ['', '; not a shell']; print('3 passed')",
           "", "; not a shell"]
    assert call(root, test_cmd=cmd)["status"] == "PREPARED"
    assert len(calls) == 1


@pytest.mark.parametrize("data", [
    [], None, {}, {"summary": []}, {"summary": {"passed": 1}},
    {"summary": {"passed": "3", "failed": 0}},
    {"summary": {"passed": True, "failed": 0}},
    {"summary": {"passed": -1, "failed": 0}},
    {"summary": {"passed": 1, "failed": -1}},
    {"summary": {"passed": 1, "failed": 0, "skipped": False}},
    {"summary": SUMMARY, "errors": "unexpected"},
    {"summary": SUMMARY, "warnings": [1]},
    {"summary": SUMMARY, "errors": ["parser failed"]},
    {"summary": SUMMARY, "ok": False},
    {"summary": SUMMARY, "ok": "true"},
])
def test_invalid_json_summary_or_noncoverage_error_rejects(unit, data):
    root, calls = unit
    write_evidence(root, data)
    assert_rejected(call(root), calls)


@pytest.mark.parametrize("raw", [None, "not json", "\ufeff{broken", "{}"])
def test_missing_or_malformed_latest_rejects(unit, raw):
    root, calls = unit
    path = root / LATEST
    if raw is None:
        path.unlink()
    else:
        path.write_text(raw, encoding="utf-8")
    assert_rejected(call(root), calls)


def test_existing_bom_json_is_read_without_llm_retry(unit):
    root, calls = unit
    (root / LATEST).write_text(json.dumps(EVIDENCE), encoding="utf-8-sig")
    assert call(root)["status"] == "PREPARED"
    assert len(calls) == 1


@pytest.mark.parametrize("summary", [dict(passed=0, failed=0), dict(passed=0, failed=0, skipped=9)])
def test_zero_passing_boundary_rejects(unit, summary):
    root, calls = unit
    write_evidence(root, {"summary": summary})
    assert_rejected(call(root), calls)


def test_summary_failure_blocks_even_when_ingestor_claims_ok(unit):
    root, calls = unit
    write_evidence(root, {**EVIDENCE, "summary": dict(passed=3, failed=1, skipped=0)})
    assert_rejected(call(root), calls, "TESTS_FAILED")


@pytest.mark.parametrize("kind,output", [
    ("pytest-text", "3 passed, 1 failed"),
    ("generic", "# pass 3\n# fail 1\n# tests 4"),
    ("junit-xml", '<testsuite tests="4" failures="1"/>'),
])
def test_actual_failing_output_blocks_even_with_command_exit_zero(unit, kind, output):
    root, calls = unit
    assert_rejected(call(root, test_cmd=command(output), test_kind=kind), calls, "TESTS_FAILED")


@pytest.mark.parametrize("output", [
    "all good", "# pass 3", "# pass 3\n# fail 0\n# tests 4",
    "# pass 3\n# pass 3\n# fail 0", "not ok 1\n# pass 3\n# fail 0",
    "Bail out! stopped\n# pass 3\n# fail 0", "1..3\nok 1 - incomplete",
    "1..1\n    ok 1 - nested\nok 1 - suite", "1..0",
])
def test_generic_negative_and_incomplete_evidence_cannot_invent_passes(unit, output):
    root, calls = unit
    assert_rejected(call(root, test_cmd=command(output), test_kind="generic"), calls)


@pytest.mark.parametrize("xml", ["<bad>", "<invalid/>", '<testsuite tests="0"/>',
                                     '<testsuite tests="2"><testcase name="test_invalid_boundary_failure"/></testsuite>'])
def test_malformed_or_contradictory_junit_rejects(unit, xml):
    root, calls = unit
    assert_rejected(call(root, test_cmd=command(xml), test_kind="junit-xml"), calls)


def test_junit_failure_without_diagnostic_reports_the_failure_and_prepares_nothing(unit):
    root, calls = unit
    xml = '<testsuite tests="1"><testcase name="x"><failure/></testcase></testsuite>'
    report = call(root, test_cmd=command(xml), test_kind="junit-xml")
    assert report["test_summary"]["failed"] == 1
    assert_rejected(report, calls, "TESTS_FAILED")


@pytest.mark.parametrize("rc,raw", [
    (0, None), (1, None), (2, json.dumps(EVIDENCE)), (1, json.dumps(EVIDENCE)),
    (0, "invalid json"), (1, "invalid json"),
])
def test_ingestor_failed_or_missing_write_never_reuses_stale_latest(unit, monkeypatch, rc, raw):
    root, calls = unit
    actual_run = subprocess.run

    def ingest_failure(args, **kwargs):
        if "--out" not in args:
            return actual_run(args, **kwargs)
        target = Path(args[args.index("--out") + 1])
        assert not target.exists()  # The old passing evidence has been removed.
        if raw is not None:
            target.write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(args, rc, "", "ingestor error")

    monkeypatch.setattr(quick.subprocess, "run", ingest_failure)
    assert_rejected(call(root, test_cmd=command("3 passed")), calls)


def test_prepare_exception_stays_rejected_and_does_not_forge_identity(unit, monkeypatch):
    root, calls = unit

    def reject(*args):
        raise quick.preparation.PreparationError("OWNER_CONFLICT")

    monkeypatch.setattr(quick.preparation, "prepare", reject)
    result = call(root)
    assert_rejected(result, calls)
    assert result["error"] == "OWNER_CONFLICT"


@pytest.fixture(scope="module")
def framework_source(tmp_path_factory):
    root = tmp_path_factory.mktemp("quick-closeout-source")
    fixtures.git(root, "init", "--quiet")
    for name in [*fixtures.SOURCES, "governance_tools/quick_closeout.py",
                 "governance_tools/test_result_ingestor.py", "governance_tools/failure_test_validator.py",
                 "governance_tools/failure_disposition.py"]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fixtures.FRAMEWORK / name, root / name)
    (root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    fixtures.git(root, "add", ".")
    fixtures.git(root, "commit", "-qm", "disposable quick-closeout source")
    return root


consumer = fixtures.consumer


def invoke(root, *extra, sid="session-A", env=None):
    return subprocess.run(
        [sys.executable, "-B", "-S", "-m", "governance_tools.quick_closeout",
         "--consumer-root", str(root), "--framework-root", str(root / fixtures.SUBMODULE),
         "--session-id", sid, "--task-intent", "Implement #334",
         "--work-summary", "Closeout accelerator 已實作。", *extra],
        cwd=root, env={**(env or fixtures.environment()), "PYTHONPATH": str(root / fixtures.SUBMODULE)},
        capture_output=True, encoding="utf-8", timeout=45,
    )


def test_cli_real_prepare_reserves_bomless_candidate_r2_and_does_not_close_or_promote(consumer):
    before = fixtures.runtime_bytes(consumer)
    result = invoke(consumer, "--test-cmd-json", json.dumps(command("3 passed")),
                    "--artifacts", "evidence.txt", "--not-done", "Independent review",
                    "--recommended-memory-update", "NO_UPDATE")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    owner = fixtures.owner(consumer)
    assert report["status"] == "PREPARED" and owner["state"] == "OWNED"
    assert report["generation"] == owner["generation"] == 1
    assert report["candidate_identity"] == owner["candidate_identity"]
    candidate = consumer / report["candidate_identity"]["relative_path"]
    raw, text = candidate.read_bytes(), (consumer / "artifacts/session-closeout.txt").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and not text.startswith(b"\xef\xbb\xbf")
    assert hashlib.sha256(raw).hexdigest() == report["candidate_identity"]["sha256"]
    assert hashlib.sha256(text).hexdigest() == owner["text_digest"]
    assert json.loads(raw)["tools_used"] == TOOLS
    assert json.loads(raw)["artifacts_referenced"] == ["evidence.txt"]
    assert b"CHECKS_RUN: Tests: 3 passed; 0 failed; 0 skipped" in text
    assert b"NOT_DONE: Independent review" in text
    assert b"RECOMMENDED_MEMORY_UPDATE: NO_UPDATE" in text
    from governance_tools.session_end_hook import _parse_fields, _check_schema, _assess_candidate_content_binding
    fields = _parse_fields(text.decode("utf-8"))
    assert _check_schema(fields)[0] == "valid"
    assert _assess_candidate_content_binding(fields, json.loads(raw))["status"] == "valid"
    after = fixtures.runtime_bytes(consumer)
    assert all(after[name] == data for name, data in before.items())
    assert not (consumer / fixtures.SUBMODULE / "artifacts").exists()
    assert not (consumer / "memory").exists()
    for name in ("closeouts", "closeout-receipts", "closeout-completions"):
        assert not (consumer / "artifacts/runtime" / name).exists()


@pytest.mark.parametrize("mutation", ["head", "lock", "source", "modules", "missing-session", "consumed"])
def test_cli_invalid_binding_or_session_rejects_before_test_execution(consumer, mutation):
    if mutation == "head":
        fixtures.git(consumer / fixtures.SUBMODULE, "commit", "--allow-empty", "-qm", "changed HEAD")
    elif mutation == "lock":
        (consumer / "governance/framework.lock.json").write_text('{}', encoding="utf-8")
    elif mutation == "source":
        (consumer / fixtures.SUBMODULE / ".gitignore").write_text("changed\n")
    elif mutation == "modules":
        (consumer / ".gitmodules").write_text("# changed\n")
    elif mutation == "missing-session":
        (consumer / "artifacts/runtime/sessions/session-A/session-envelope.json").unlink()
    else:
        path = consumer / "artifacts/runtime/closeout-completions/session-A.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"session_id": "session-A", "required_artifacts": ["evidence.txt"]}))
    before = fixtures.runtime_bytes(consumer)
    marker = consumer / "must-not-execute.txt"
    cmd = [sys.executable, "-c", "from pathlib import Path; Path('must-not-execute.txt').touch()"]
    result = invoke(consumer, "--test-cmd-json", json.dumps(cmd))
    assert result.returncode == 1, result.stdout + result.stderr
    assert json.loads(result.stdout)["status"] == "REJECTED"
    assert not marker.exists() and fixtures.runtime_bytes(consumer) == before


@pytest.mark.parametrize("override", ["GIT_INDEX_FILE", "GIT_DIR", "GIT_CONFIG_GLOBAL"])
def test_cli_git_override_cannot_redirect_binding_or_tests(consumer, override):
    before = fixtures.runtime_bytes(consumer)
    result = invoke(consumer, "--test-cmd-json", json.dumps(command("3 passed")),
                    env={**fixtures.environment(), override: "untrusted"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Git environment overrides unsupported" in json.loads(result.stdout)["error"]
    assert fixtures.runtime_bytes(consumer) == before


def test_cli_second_session_cannot_replace_owner_and_same_session_retry_increments_generation(consumer):
    write_evidence(consumer)
    first = json.loads(invoke(consumer).stdout)
    assert first["status"] == "PREPARED"
    fixtures.start(consumer, "session-B")
    before = fixtures.runtime_bytes(consumer)
    other = invoke(consumer, sid="session-B")
    assert other.returncode == 1 and "OWNER_CONFLICT" in other.stdout
    assert fixtures.runtime_bytes(consumer) == before
    retry = json.loads(invoke(consumer).stdout)
    assert retry["status"] == "PREPARED" and retry["generation"] == first["generation"] + 1
    assert retry["candidate_identity"] != first["candidate_identity"]
    assert (consumer / first["candidate_identity"]["relative_path"]).is_file()


def test_cli_junit_file_option_and_coverage_complete_exit_zero(consumer):
    (consumer / "results.xml").write_text(
        '<testsuite tests="1"><testcase name="invalid_boundary_failure_cleanup"/></testsuite>',
        encoding="utf-8-sig")
    result = invoke(consumer, "--junit-xml", "results.xml", "--test-kind", "junit-xml")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["test_summary"] == dict(passed=1, failed=0, skipped=0)
    assert report["ingestor_warnings"] == []
    assert json.loads((consumer / LATEST).read_bytes())["ok"] is True
    delivery = report["delivery_worktree"]
    assert delivery["state"] == "UNCOMMITTED_HANDOFF"
    assert delivery["dirty_paths"] == ["results.xml"]
    candidate = json.loads((consumer / report["candidate_identity"]["relative_path"]).read_bytes())
    assert candidate["open_risks"] == [
        f"UNCOMMITTED_HANDOFF: 1 path(s) uncommitted at HEAD {delivery['head_commit'][:8]} "
        f"(fingerprint={delivery['fingerprint'][:16]}); not committed final delivery"]


def test_cli_script_hint_runs_without_pythonpath(unit):
    root, calls = unit
    env = fixtures.environment()
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-B", "-S", str(fixtures.FRAMEWORK / "governance_tools/quick_closeout.py"), "--help"],
        cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    assert "--consumer-root" in result.stdout and "--session-id" in result.stdout
    assert calls == []


def test_binding_changed_by_test_command_is_rechecked_by_real_preparer(consumer):
    cmd = [sys.executable, "-B", "-c",
           "from pathlib import Path; Path('governance/framework.lock.json').write_text('{}'); print('3 passed')"]
    result = invoke(consumer, "--test-cmd-json", json.dumps(cmd))
    assert result.returncode == 1
    assert json.loads(result.stdout)["status"] == "REJECTED"
    assert not (consumer / "artifacts/session-closeout.txt").exists()
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()


def test_partial_preparation_io_failure_preserves_r2_hold_and_retry_appends(consumer):
    write_evidence(consumer)
    code = """
from pathlib import Path
import json
from governance_tools import quick_closeout as q
def fail_write(path, data, *, exclusive):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data[:12])
    raise OSError('injected partial write')
q.preparation._write_payload = fail_write
report = q.quick_closeout(Path(sys.argv[2]), Path(sys.argv[1]), 'session-A',
                          task_intent='Intent', work_summary='Summary')
print(json.dumps(report))
"""
    failure = fixtures.script(consumer, code, consumer)
    assert failure.returncode == 0, failure.stdout + failure.stderr
    report = json.loads(failure.stdout)
    assert report["status"] == "REJECTED" and "injected partial write" in report["error"]
    held = fixtures.owner(consumer)
    assert held["state"] == "HOLD" and held["hold_reason"] == "preparation_pending"
    partial = consumer / held["candidate_identity"]["relative_path"]
    old_bytes = partial.read_bytes()
    assert len(old_bytes) == 12
    retry = invoke(consumer)
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert fixtures.owner(consumer)["state"] == "OWNED"
    assert json.loads(retry.stdout)["generation"] == held["generation"] + 1
    assert partial.read_bytes() == old_bytes


@pytest.mark.parametrize("raw", ["{broken", "null", '"python"', "[]", "[42]"])
def test_cli_invalid_command_json_exits_one_with_deterministic_report(unit, capsys, raw):
    root, calls = unit
    assert quick.main(["--consumer-root", str(root), "--framework-root", str(fixtures.FRAMEWORK),
                       "--session-id", "session-A", "--task-intent", "Intent",
                       "--work-summary", "Summary", "--test-cmd-json", raw]) == 1
    assert_rejected(json.loads(capsys.readouterr().out), calls)


def test_cli_failed_tests_exit_one_instead_of_preparing(consumer):
    result = invoke(consumer, "--test-cmd-json", json.dumps(command("3 passed", rc=2)))
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["status"] == "TESTS_FAILED"
    assert not (consumer / "artifacts/session-closeout.txt").exists()
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()


def test_cli_argument_failure_uses_exit_one_and_complete_json(capsys):
    assert quick.main([]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report == dict(status="REJECTED", session_id=None, generation=None,
                          candidate_identity=None, test_summary=None, ingestor_warnings=[],
                          error="invalid CLI arguments")


def test_cli_help_returns_zero_without_preparation(capsys):
    assert quick.main(["--help"]) == 0
    assert "--test-cmd-json" in capsys.readouterr().out
