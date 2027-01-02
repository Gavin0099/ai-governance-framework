from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools import orchestrator_delivery as delivery, orchestrator_dispatch as dispatch
from governance_tools import orchestrator_status as status
from governance_tools.test_result_ingestor import ingest_node_junit
from tests.test_orchestrator_delivery import accept_review, git, make_plan, native_completed, patch


NODE = Path(r"C:\Program Files\nodejs\node.exe")
ORACLE = "test('counter increases', () => assert.equal(require('./counter.cjs')(), 2));"
PRELUDE = "const test = require('node:test'); const assert = require('node:assert/strict');\n"
FLAGS = ["--test", "--experimental-test-isolation=none", "--test-reporter=junit"]


@pytest.fixture
def node():
    if not NODE.is_file():
        pytest.skip("Windows Node executable absent at C:\\Program Files\\nodejs\\node.exe")
    return NODE


@pytest.fixture
def reports(tmp_path, node):
    def run(source, *, product_js=None):
        oracle = tmp_path / "oracle.cjs"
        oracle.write_text(PRELUDE + source if source else "", encoding="utf-8")
        if product_js is not None:
            (tmp_path / "counter.cjs").write_text(product_js, encoding="utf-8")
        junit, tap = tmp_path / "node-junit.xml", tmp_path / "node.tap"
        result = subprocess.run([str(node), *FLAGS, f"--test-reporter-destination={junit}",
                                 "--test-reporter=tap", f"--test-reporter-destination={tap}", str(oracle)],
                                cwd=tmp_path, env=delivery._node_environment(), capture_output=True, timeout=10)
        return junit.read_bytes(), tap.read_bytes(), result.returncode

    return run


@pytest.fixture
def flow(tmp_path, monkeypatch, plan_policy):
    def setup(source=ORACLE, *, initial=2, mutate_report=None, process_error=None, product_js=None,
              stop_after_test=False, pytest_oracle=False, glob_oracle=False):
        root, worktree = tmp_path / "product", tmp_path / "engineering worktree"
        root.mkdir()
        git(root, "init")
        git(root, "config", "core.autocrlf", "false")
        (root / "counter.txt").write_bytes(b"1\n")
        (root / "counter.cjs").write_text(product_js or
            "module.exports = () => Number(require('node:fs').readFileSync('counter.txt'));",
            encoding="utf-8")
        (root / "oracle.cjs").write_text(PRELUDE + source if source else "", encoding="utf-8")
        if glob_oracle:
            (root / "oracle[ab].cjs").write_text(PRELUDE + "test('approved file',()=>assert.fail());", encoding="utf-8")
            (root / "oraclea.cjs").write_text(PRELUDE + "test('unapproved sibling',()=>{});", encoding="utf-8")
        (root / "second.js").write_text(PRELUDE + ORACLE, encoding="utf-8")
        (root / "test_counter.py").write_text(
            "from pathlib import Path\n\n"
            "def test_counter():\n"
            "    assert int(Path('counter.txt').read_text()) > 1\n", encoding="utf-8")
        git(root, "add", ".")
        git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "product")
        head = git(root, "rev-parse", "HEAD")
        git(root, "worktree", "add", "--detach", str(worktree), head)
        (root / "memory").mkdir()
        plan = make_plan((root, worktree, head), repair=True, repair_on_test_failure=True)
        packet = Path(plan["task_packet"])
        launches, runs, reviews = [], [], []
        execute = delivery._run_bounded_codex

        def sandbox(_cwd, git_exe, command=None, *, scratch=None):
            if command is None:
                return [git_exe, "rev-parse", "HEAD"]
            assert scratch is not None and not scratch.is_relative_to(worktree)
            return command

        def run(command, prompt, cwd, timeout, *, env=None, **kwargs):
            if command[1:4] != FLAGS:
                return execute(command, prompt, cwd, timeout, env=env, **kwargs)
            runs.append(command)
            assert timeout == 120
            # The real sandbox user's own files would be unreadable to the controller.
            assert [Path(command[index].split("=", 1)[1]).read_bytes() for index in (4, 6)] == [b"", b""]
            assert {"NODE_OPTIONS", "NODE_PATH"}.isdisjoint(key.upper() for key in env)
            if process_error:
                raise process_error(command, timeout)
            result = execute(command, prompt, cwd, 1 if "while (true)" in source else timeout,
                             env=env, **kwargs)
            if mutate_report:
                junit, tap = (Path(command[index].split("=", 1)[1]) for index in (4, 6))
                mutate_report(junit, tap, result)
            return result

        def implement(*, task, task_id, excluded_sessions, **_kwargs):
            correction = "verified product test failures" in task
            if correction:
                assert "untrusted test output" in task
                evidence = json.loads(task.splitlines()[-1])
                assert set(evidence) == {"summary", "failed_tests", "diagnostics"}
                expected = "test_counter.py::test_counter" if pytest_oracle else "oracle.cjs::counter increases"
                assert evidence["failed_tests"] == [expected]
                assert "implementer" in excluded_sessions
            session = "repairer" if correction else "implementer"
            launches.append(session)
            proposal = patch(initial, 2) if correction else patch(1, initial)
            payload = json.dumps(dict(task_id=task_id, patch=proposal, additions=[], platform_effects=[]))
            events = [{"type": "thread.started", "thread_id": session}, {"type": "turn.started"},
                      {"type": "item.completed", "item": {"type": "agent_message", "text": payload}},
                      {"type": "turn.completed"}]
            outcome = native_completed(session, patch=proposal)
            outcome["transport"].update(thread_started=events[0], thread_started_index=0, turn_completed_index=3)
            outcome["audit"]["attempts"] = [{
                "model_verified": True, "stdout": "\n".join(map(json.dumps, events)),
                "model_evidence": {"provider": "codex", "session_id": session, "assistant_phases": [
                    ["final_answer", hashlib.sha256(payload.encode()).hexdigest()]]},
            }]
            return outcome

        def review(*, target, patch, evidence_refs, evidence_text, excluded_sessions, task_id, **_kwargs):
            assert target == hashlib.sha256(patch.encode()).hexdigest()
            assert "implementer" in excluded_sessions
            if initial != 2:
                assert "repairer" in excluded_sessions
            reviews.append(json.loads(evidence_text[evidence_refs[0]]))
            launches.append("reviewer")
            return accept_review("independent-reviewer", task_id, target, evidence_refs)

        monkeypatch.setattr(delivery, "_sandbox", sandbox)
        monkeypatch.setattr(delivery, "_run_bounded_codex", run)
        monkeypatch.setattr(delivery, "request_patch", implement)
        monkeypatch.setattr(delivery, "review_patch", review)

        def advance(node_exe=NODE, files=("oracle.cjs",), paths=("counter.txt",), **kwargs):
            if node_exe is not None:
                kwargs["node"] = node_exe
            if stop_after_test:
                kwargs.setdefault("dispatch_guard", lambda: not runs)
            return delivery.advance_delivery(packet, repo_root=root, worktree=worktree, expected_head=head,
                approved_packet_sha256=plan["packet_sha256"], approved_paths=paths,
                approved_profiles=("gpt-6.1-terra",), test_files=files, allow_repair=True, **kwargs)

        return advance, packet, launches, runs, reviews
    return setup


def receipt_for(packet, result, stage):
    attempt = next(row for row in result["advance"]["attempts"] if row["stage"] == stage)
    path = packet.parent / f"dispatch-{attempt['attempt_id']}.json"
    return attempt, path, json.loads(path.read_bytes())


def batch_progress(packet):
    task_id, routing = status._packet(packet.read_text(encoding="utf-8"))
    state = delivery._read_state(packet.parent / routing["run_state"])
    evaluated = status.evaluate(task_id, routing, state, packet_path=packet)
    return status._batch_progress(routing, state, evaluated, packet)


def test_node_pass_reviews_exact_target_and_counts(flow, node, monkeypatch, tmp_path):
    monkeypatch.setenv("NODE_OPTIONS", "--require=./missing.cjs")
    monkeypatch.setenv("NODE_PATH", "injected")
    advance, packet, launches, runs, reviews = flow(
        product_js="console.log('not ok 9 - x'); module.exports = () => 2;")
    result = advance(node)
    assert launches == ["implementer", "reviewer"]
    attempt, _, receipt = receipt_for(packet, result, "test")
    assert attempt["status"] == "COMPLETED"
    assert reviews[0]["summary"] == {"passed": 1, "failed": 0, "skipped": 0}
    assert reviews[0]["candidate_sha256"] == receipt["candidate_sha256"] == result["review"]["target"]
    assert receipt["checks"]["attempts"][0]["stdout"] == "not ok 9 - x\n"
    report = receipt["checks"]["node_report"]
    raw = base64.b64decode(report["raw_base64"])
    assert b"<testsuites>" in raw and hashlib.sha256(raw).hexdigest() == report["sha256"]
    tap = base64.b64decode(report["tap"]["raw_base64"])
    assert tap.startswith(b"TAP version 13\n") and hashlib.sha256(tap).hexdigest() == report["tap"]["sha256"]
    scratch = Path(runs[0][4].split("=", 1)[1]).parent
    assert report["argv"] == runs[0] == [
        str(node), *FLAGS, f"--test-reporter-destination={scratch / 'node-junit.xml'}",
        "--test-reporter=tap", f"--test-reporter-destination={scratch / 'node.tap'}",
        str(tmp_path / "engineering worktree" / "oracle.cjs"),
    ]
    assert not scratch.exists()
    state = delivery._read_state(packet.parent / status._packet(packet.read_text(encoding="utf-8"))[1]["run_state"])
    identity = state["advance"]["authority"]["node"]
    assert identity == report["identity"]
    assert identity["path"] == str(node) and identity["version"].strip() == "v22.16.0"
    assert identity["sha256"] == hashlib.sha256(node.read_bytes()).hexdigest()
    assert identity["platform"] == "win32" and identity["arch"] == "x64"


def test_node_assertion_correction_and_batch_acceptance(flow, node):
    advance, packet, launches, runs, reviews = flow(initial=0)
    result = advance(node)
    failed, _, first = receipt_for(packet, result, "test")
    retest, _, second = receipt_for(packet, result, "retest")
    assert (failed["status"], failed["failure_kind"]) == ("FAILED", "product_test_failure")
    assert retest["status"] == "COMPLETED"
    assert launches == ["implementer", "repairer", "reviewer"]
    assert len(runs) == 2 and runs[0][-1] == runs[1][-1]
    assert first["test_files"] == second["test_files"] == ["oracle.cjs"]
    assert first["candidate_sha256"] != second["candidate_sha256"] == reviews[0]["candidate_sha256"]
    assert batch_progress(packet) == ("COMPLETED", True)


def test_pytest_repair_checks_stale_candidate_before_reading_retest_stdout(flow, monkeypatch):
    # pytest prints multi-line assertion details under CI, which delivery refuses to qualify.
    for variable in ("CI", "BUILD_NUMBER"):
        monkeypatch.delenv(variable, raising=False)
    advance, packet, _, _, _ = flow(initial=0, pytest_oracle=True)
    result = advance(None, ("test_counter.py",))
    _, _, first = receipt_for(packet, result, "test")
    assert batch_progress(packet) == ("COMPLETED", True)
    bound_receipt = delivery._bound_receipt

    def stale_retest(*args):
        receipt = bound_receipt(*args)
        if receipt["stage"] == "retest":
            receipt["candidate_sha256"] = first["candidate_sha256"]
            del receipt["checks"]["attempts"][0]["stdout"]
        return receipt

    monkeypatch.setattr(delivery, "_bound_receipt", stale_retest)
    with pytest.raises(ValueError, match="^unverified or stale repair acceptance$"):
        batch_progress(packet)


@pytest.mark.parametrize(("source", "product_js"), [
    ("", None),
    ("test.skip('skipped',()=>{});", None),
    ("test('fake', {todo:true}, ()=>assert.fail());", None),
    ("test('.\\\\ORACLE.CJS',()=>{});", None),
    ("require('./missing.cjs');", None),
    ("const =;", None),
    ("test.before(()=>assert.fail()); " + ORACLE, None),
    (ORACLE + "test('todo', {todo:true}, t=>{ t.after(()=>assert.fail('hook')); });", None),
    (ORACLE + "test('slow', {todo:true,timeout:10}, ()=>new Promise(r=>setTimeout(r,100)));", None),
    (ORACLE, "module.exports=()=>{ throw new TypeError('product error'); };"),
    (ORACLE, "module.exports=()=>require('node:assert/strict').fail();"),
    ("test('environment',()=>assert.fail('Permission denied while reading fixture'));", None),
], ids=["empty", "all-skipped", "all-todo", "filename", "load", "syntax",
        "hook", "todo-hook", "todo-timeout", "product-typeerror", "product-assertion", "environment"])
def test_node_does_not_qualify_non_product_reports(reports, tmp_path, source, product_js):
    junit, tap, rc = reports(source, product_js=product_js or "module.exports = () => 2;")
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is None


@pytest.mark.parametrize("source", [
    "test('would pass',()=>{}); test('exit',()=>process.exit(0));",
    "test('timeout',()=>{ while (true) {} });",
], ids=["exit-zero", "whole-run-timeout"])
def test_node_incomplete_process_does_not_dispatch(flow, node, source):
    advance, packet, launches, runs, _ = flow(source)
    attempt, _, receipt = receipt_for(packet, advance(node), "test")
    assert attempt["status"] == "HOLD" and "failure_kind" not in attempt
    assert launches == ["implementer"]
    if "while (true)" in source:
        assert len(runs) == 1 and receipt["checks"]["attempts"][0]["timed_out"] is True


def test_node_throwing_suite_after_hook_cannot_pass(flow, node):
    source = "test.describe('group',()=>{ test.after(()=>assert.fail('after-hook assertion')); " + ORACLE + " });"
    advance, packet, launches, _, _ = flow(source)
    attempt, _, _ = receipt_for(packet, advance(node), "test")
    assert "failure_kind" not in attempt
    assert attempt["status"] == "HOLD"
    assert launches == ["implementer"]


def test_node_suite_after_hook_with_oracle_failure_cannot_trigger_correction(flow, node):
    source = "test.describe('group',()=>{ test.after(()=>assert.fail('after-hook assertion')); " + ORACLE + " });"
    advance, packet, launches, _, _ = flow(source, initial=0)
    attempt, _, receipt = receipt_for(packet, advance(node), "test")
    assert receipt["checks"]["attempts"][0]["rc"] == 1
    assert attempt["status"] == "HOLD" and "failure_kind" not in attempt
    assert launches == ["implementer"]


@pytest.mark.parametrize("kind", ["missing", "oversized", "tap-missing", "tap-oversized"])
def test_node_rejects_missing_or_oversized_report_files(flow, node, kind):
    def mutate(junit, tap, _process):
        report = tap if kind.startswith("tap-") else junit
        if kind in ("missing", "tap-missing"):
            report.unlink()
        else:
            report.write_bytes(report.read_bytes() + b" " * (1024 * 1024))

    advance, packet, launches, _, _ = flow(mutate_report=mutate)
    attempt, _, _ = receipt_for(packet, advance(node), "test")
    assert attempt["status"] == "HOLD" and "failure_kind" not in attempt
    assert launches == ["implementer"]


@pytest.mark.parametrize("kind", [
    "empty", "truncated", "nonxml", "zero-failed", "one-passed", "bad-total", "bad-outcome-total",
    "tap-truncated", "tap-tail-newline", "tap-tail-duration", "tap-missing-row", "tap-nonutf8",
    "tap-bad-header", "tap-bad-total", "tap-unmarked-failure", "junit-document-comment",
])
def test_node_requires_complete_consistent_report(reports, tmp_path, kind):
    source = "test('one',()=>{}); test('two',()=>{});"
    if kind == "zero-failed":
        source = "test('one',()=>assert.fail());"
    junit, tap, rc = reports(source)
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is not None
    if kind == "empty":
        junit = b""
    elif kind == "truncated":
        junit = junit.split(b"</testsuites>")[0]
    elif kind == "nonxml":
        junit = b"not XML"
    elif kind in ("zero-failed", "one-passed"):
        rc = 0 if kind == "zero-failed" else 1
    elif kind == "bad-total":
        # Both footers and the TAP rows describe three tests. JUnit has two rows.
        _, tap, _ = reports(source + "test('three',()=>{});")
        junit = junit.replace(b"<!-- tests 2 -->", b"<!-- tests 3 -->").replace(b"<!-- pass 2 -->", b"<!-- pass 3 -->")
    elif kind == "bad-outcome-total":
        # Keep both reporters' totals equal and both sets of rows intact.
        junit = junit.replace(b"<!-- pass 2 -->", b"<!-- pass 3 -->")
        tap = tap.replace(b"# pass 2\n", b"# pass 3\n")
    elif kind == "tap-truncated":
        tap = tap.split(b"# tests ")[0]
    elif kind == "tap-tail-newline":
        assert tap.endswith(b"\n")
        tap = tap[:-1]
    elif kind == "tap-tail-duration":
        tap = tap.rsplit(b"# duration_ms ", 1)[0] + b"# duration_ms \n"
    elif kind == "tap-missing-row":
        tap = tap.replace(b"ok 2 - two\n", b"")
    elif kind == "tap-nonutf8":
        tap = tap.replace(b"# Subtest:", b"# \xff Subtest:")
    elif kind == "tap-bad-header":
        tap = tap.replace(b"TAP version 13", b"TAP version 12")
    elif kind == "tap-bad-total":
        tap = tap.replace(b"# pass 2\n", b"# pass 3\n")
    elif kind == "tap-unmarked-failure":
        tap = tap.replace(b"ok 1 - one", b"not ok 1 - one")
    elif kind == "junit-document-comment":
        junit += b"<!-- unexpected diagnostic -->\n"
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is None


@pytest.mark.parametrize(("source", "summary", "failed_tests"), [
    ("test('parent',async t=>{await t.test('child',()=>{});});", None, []),
    ("test('parent',async t=>{await t.test('child',()=>assert.fail());});", None, []),
    ("test('parent',async t=>{await t.test('child',{skip:true},()=>{});});", None, []),
    ("test('parent',async t=>{await t.test('child',{todo:true},()=>assert.fail());});", None, []),
    ("test('parent',async t=>{await t.test('child',()=>{});t.skip();});", None, []),
    ("test('parent',async t=>{await t.test('child',()=>{});t.todo();});", None, []),
    ("test('parent',async t=>{await t.test('child',()=>{}); throw new TypeError('parent');}); "
     "test('independent assertion',()=>assert.fail());", None, []),
    ("test.describe('outer',()=>test.describe('inner',()=>{test('pass',()=>{}); "
     "test.skip('skip',()=>{});test('todo',{todo:true},()=>assert.fail());}));", (1, 0, 2), []),
    ("test('pass',()=>{}); test.describe('empty',()=>{});", None, []),
    ("test.describe('empty',()=>{});", None, []),
    ("test('pass',()=>{}); test.describe.skip('skipped',()=>test('child',()=>{}));", None, []),
    ("test('pass',()=>{}); test.skip('skip',()=>assert.fail());", (1, 0, 1), []),
    ("test.describe('group',()=>{test('pass',()=>{}); test('todo',{todo:true},()=>assert.fail());});",
     (1, 0, 1), []),
    ("test.describe('a',()=>test.describe('nested',()=>test('leaf',()=>assert.fail()))); "
     "test.describe('b',()=>test('leaf',()=>assert.fail()));",
     (0, 2, 0), ["oracle.cjs::a::nested::leaf", "oracle.cjs::b::leaf"]),
    ("test.describe('a',()=>{test('leaf',()=>assert.fail()); test('leaf',()=>assert.fail());});", None, []),
    ("test.describe('outer',()=>{test.after(()=>{}); test('pass',()=>{});});", (1, 0, 0), []),
    (r"test('multiline',()=>assert.fail('first\r\nsecond\nthird'));", (0, 1, 0), ["oracle.cjs::multiline"]),
], ids=["passing-child", "failing-child", "skipped-child", "failed-todo-child", "skipped-parent", "todo-parent",
        "parent-error", "nested-describe", "empty-describe", "empty-only",
        "skipped-describe", "skipped-test", "failed-todo", "equal-leaf", "exact-duplicate", "passing-after-hook",
        "multiline-assertion"])
def test_node_native_structures(reports, tmp_path, source, summary, failed_tests):
    junit, tap, rc = reports(source)
    outcome = ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap)
    if summary is None:
        assert outcome is None
    else:
        assert outcome is not None
        assert outcome[0] == dict(zip(("passed", "failed", "skipped"), summary, strict=True))
        assert (outcome[1]["failed_tests"] if outcome[1] else []) == failed_tests


@pytest.mark.parametrize(("callback", "frame"), [
    ("()=>assert.fail()", b"at Suite.createBuild"),
    ("async()=>{await Promise.resolve();assert.fail();}", b"at async Suite.createBuild"),
], ids=["sync", "async"])
def test_node_refuses_suite_assertion_that_offsets_an_unreported_parent_error(reports, tmp_path, callback, frame):
    junit, tap, rc = reports(
        f"test.describe('empty',{callback}); "
        "test('parent',async t=>{await t.test('child',()=>{}); throw new TypeError('parent');});"
    )
    assert rc == 1 and frame in junit and b"name: 'TypeError'" in tap
    assert b"TypeError" not in junit
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is None


@pytest.mark.parametrize("variant", ["complete", "missing-row", "unclosed", "wrong-indent"])
def test_node_tap_rows_ignore_snapshot_diagnostic(reports, tmp_path, variant):
    (tmp_path / "oracle.cjs.snapshot").write_text('exports["snapshot 1"] = `\nexpected\n`;\n', encoding="utf-8")
    junit, tap, rc = reports(
        r"test.snapshot.setDefaultSnapshotSerializers([value=>value]); test('smoke',()=>{}); "
        r"test('snapshot',{todo:true},t=>t.assert.snapshot('first\n...\nok 2 - x\nlast'));"
    )
    assert rc == 0 and b"\n    ...\n    ok 2 - x\n" in tap
    assert b"\nok 1 - smoke\n" in tap and b"\n  ...\n1..2\n" in tap
    if variant == "missing-row":
        tap = tap.replace(b"ok 1 - smoke\n", b"", 1)
    elif variant == "unclosed":
        tap = tap.replace(b"\n  ...\n1..2\n", b"\n1..2\n", 1)
    elif variant == "wrong-indent":
        tap = tap.replace(b"\n  ...\n1..2\n", b"\n ...\n1..2\n", 1)
    outcome = ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap)
    assert outcome == (({"passed": 1, "failed": 0, "skipped": 1}, None) if variant == "complete" else None)


@pytest.mark.parametrize(("source", "substitutions"), [
    ("test('one',()=>{}); test('two',()=>{});", [("pass", 2, 1), ("skipped", 0, 1)]),
    ("test('one',()=>{}); test.skip('two',()=>{});", [("pass", 1, 2), ("skipped", 1, 0)]),
    ("test('one',async t=>{await t.test('child',()=>assert.fail());}); test('two',()=>{});",
     [("pass", 1, 2), ("fail", 2, 1)]),
], ids=["missing-skip", "unaccounted-skipped-suite", "unaccounted-failing-parent"])
def test_node_rejects_totals_incompatible_with_junit_rows(reports, tmp_path, source, substitutions):
    junit, tap, rc = reports(source)
    for label, old, new in substitutions:
        junit = junit.replace(f"<!-- {label} {old} -->".encode(), f"<!-- {label} {new} -->".encode())
        tap = tap.replace(f"# {label} {old}\n".encode(), f"# {label} {new}\n".encode())
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is None


def test_node_refuses_assertion_message_containing_oracle_frame(reports, tmp_path):
    junit, tap, rc = reports(
        "test('wrapper',()=>{try {throw new Error('upstream');} "
        "catch(err) {require('./counter.cjs')(err);}});",
        product_js="module.exports = err => require('node:assert/strict').fail(err.stack);",
    )
    assert rc == 1
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is None


@pytest.mark.parametrize(("source", "diagnostic", "expected_rc"), [
    ("test('fail',()=>assert.fail()); test('late',()=>setImmediate(()=>{throw new TypeError('late');}));",
     b"uncaughtException", 1),
    ("test('fail',()=>assert.fail()); test('late',()=>setImmediate(()=>{Promise.reject(new TypeError('late'));}));",
     b"unhandledRejection", 1),
    ("test.describe('group',()=>test('pass',t=>t.diagnostic('diagnostic content')));",
     b"diagnostic content", 0),
], ids=["uncaught", "rejection", "test-diagnostic"])
def test_node_refuses_report_with_diagnostic_comment(reports, tmp_path, source, diagnostic, expected_rc):
    junit, tap, rc = reports(source)
    assert diagnostic in junit and diagnostic in tap and rc == expected_rc
    assert ingest_node_junit(junit, rc, tmp_path, "oracle.cjs", tap=tap) is None


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired, delivery._NativeProcessTreeUnconfirmed])
def test_node_timeout_does_not_retry(flow, node, error):
    advance, packet, launches, runs, _ = flow(process_error=error)
    attempt, _, receipt = receipt_for(packet, advance(node), "test")
    assert attempt["status"] == "HOLD"
    assert len(runs) == 1 and launches == ["implementer"]
    assert receipt["checks"]["attempts"][0]["timed_out"] is True


@pytest.mark.parametrize(("node_arg", "files", "paths", "message"), [
    (NODE, ("oracle.cjs", "second.js"), ("counter.txt",), "one"),
    (NODE, ("test_counter.py",), ("counter.txt",), "Node"),
    (Path("node.exe"), ("oracle.cjs",), ("counter.txt",), "absolute"),
    (Path(sys.executable).parent / "absent-node.exe", ("oracle.cjs",), ("counter.txt",), "existing"),
    (NODE, ("oracle.cjs",), ("counter.txt", "sub/Package.json"), "test-runner policy"),
    (NODE, ("oracle.cjs",), ("counter.txt", "node_modules/pkg/index.js"), "test-runner policy"),
    (NODE, ("oracle[ab].cjs",), ("counter.txt",), "glob character"),
    (None, ("second.js",), ("counter.txt",), "existing Python test files"),
])
def test_node_preflight_refuses_before_any_worker(flow, node_arg, files, paths, message):
    advance, _, launches, runs, _ = flow(glob_oracle=message == "glob character")
    with pytest.raises(ValueError, match=message):
        advance(node_arg, files, paths)
    assert not launches and not runs


@pytest.mark.parametrize("changed", ["path", "sha256", "version", "platform", "arch"])
def test_node_runner_identity_change_blocks_resume(flow, node, monkeypatch, changed):
    advance, _, launches, runs, _ = flow(stop_after_test=True)
    advance(node)
    assert launches == ["implementer"] and len(runs) == 1
    if changed == "path":
        node = node.parent / ".." / node.parent.name / node.name
    elif changed == "sha256":
        monkeypatch.setattr(delivery.hashlib, "file_digest", lambda *_: hashlib.sha256(b"different executable"))
    else:
        run = delivery._run_bounded_codex

        def observe(command, *args, **kwargs):
            result = run(command, *args, **kwargs)
            if changed == "version" and command[1] == "--version":
                result.stdout = "v22.16.1\n"
            elif command[1] == "-p":
                result.stdout = "different x64\n" if changed == "platform" else "win32 arm64\n"
            return result

        monkeypatch.setattr(delivery, "_run_bounded_codex", observe)
    with pytest.raises(ValueError, match="different Node dispatch authority"):
        advance(node, dispatch_guard=lambda: True)
    assert launches == ["implementer"] and len(runs) == 1


def alter_report(receipt, alteration, reporter):
    report = receipt["checks"]["node_report"]
    if reporter == "tap":
        report = report["tap"]
    if alteration == "missing":
        del report["raw_base64"]
    elif alteration == "digest":
        report["sha256"] = "0" * 64
    else:
        raw = base64.b64decode(report["raw_base64"])
        if reporter == "tap" and alteration == "both":
            assert raw.endswith(b"\n")
            raw = raw[:-1]
        elif reporter == "tap":
            raw = raw.replace(b"# duration_ms ", b"# duration_ms 1")
        else:
            raw = raw.replace(b'name="counter increases"', b'name="oracle.cjs"')
        report["raw_base64"] = base64.b64encode(raw).decode("ascii")
        if alteration == "both":
            report["sha256"] = hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("alteration", ["raw", "digest", "missing", "both"])
@pytest.mark.parametrize("consumer", ["review", "repair"])
@pytest.mark.parametrize("reporter", ["junit", "tap"])
def test_node_dispatch_consumers_reject_tampered_receipt(flow, node, monkeypatch, alteration, consumer, reporter):
    advance, packet, launches, _, _ = flow(initial=2 if consumer == "review" else 0)
    write = delivery._write_receipt

    def rewrite(path, receipt):
        digest = write(path, receipt)
        if receipt["stage"] == "test":
            altered = json.loads(path.read_bytes())
            alter_report(altered, alteration, reporter)
            raw = json.dumps(altered).encode()
            path.write_bytes(raw)
            return hashlib.sha256(raw).hexdigest()
        return digest

    monkeypatch.setattr(delivery, "_write_receipt", rewrite)
    downstream, _, _ = receipt_for(packet, advance(node), "review" if consumer == "review" else "correct")
    assert downstream["status"] == "HOLD"
    assert launches == ["implementer"]


@pytest.mark.parametrize(("stage", "alteration"), [
    ("test", "raw"), ("retest", "digest"), ("retest", "missing"), ("retest", "both"),
])
@pytest.mark.parametrize("reporter", ["junit", "tap"])
def test_node_repair_verifier_rejects_tampered_receipt(flow, node, stage, alteration, reporter):
    advance, packet, _, _, _ = flow(initial=0)
    attempt, path, receipt = receipt_for(packet, advance(node), stage)
    assert batch_progress(packet) == ("COMPLETED", True)
    alter_report(receipt, alteration, reporter)
    raw = json.dumps(receipt).encode()
    path.write_bytes(raw)
    _, routing = status._packet(packet.read_text(encoding="utf-8"))
    state_path = packet.parent / routing["run_state"]
    state = delivery._read_state(state_path)
    item = next(row for row in state["advance"]["attempts"] if row["attempt_id"] == attempt["attempt_id"])
    item["receipt_sha256"] = hashlib.sha256(raw).hexdigest()
    original = state_path.read_bytes()
    status._save_advance_state(state_path, original,
                               status._section_match(original.decode("utf-8"), "routing observations"), state)
    with pytest.raises(ValueError, match="Node raw report|qualified test failure|unverified or stale"):
        batch_progress(packet)


def test_pytest_keeps_exact_argv_receipt_keys_and_authority(flow, monkeypatch):
    advance, packet, _, _, _ = flow()
    execute = delivery._run_bounded_codex
    commands = []

    def run(command, *args, **kwargs):
        if "pytest" in command:
            commands.append(command)
        return execute(command, *args, **kwargs)

    monkeypatch.setattr(delivery, "_run_bounded_codex", run)
    result = advance(None, ("test_counter.py",))
    attempt, _, receipt = receipt_for(packet, result, "test")
    assert attempt["status"] == "COMPLETED"
    assert commands == [[str(Path(sys.executable).absolute()), "-I", "-B", "-m", "pytest", "-q", "--color=no",
                         "-o", "addopts=", "-p", "no:cacheprovider", "--", "test_counter.py"]]
    assert set(receipt) == {"task_id", "attempt_id", "operation", "stage", "role", "status",
                            "codex_sandbox_preflight", "integrated_proposals", "candidate_sha256",
                            "scoped_files_sha256", "proposal_digests", "test_scratch_removed", "checks",
                            "test_files"}
    _, routing = status._packet(packet.read_text(encoding="utf-8"))
    authority = delivery._read_state(packet.parent / routing["run_state"])["advance"]["authority"]
    assert set(authority) == {"controller", "worktree", "head", "paths", "profiles", "test_files",
                              "allow_repair", "materialize_at"}
    assert "node_report" not in receipt["checks"]


def test_dispatch_cli_forwards_explicit_node_only(monkeypatch):
    calls = []
    monkeypatch.setattr(delivery, "advance_delivery", lambda _packet, **kwargs: calls.append(kwargs) or {})
    args = ["--task-packet", "packet", "--repo-root", ".", "--approved-packet-sha256", "digest",
            "--expected-head", "head"]
    with pytest.raises(SystemExit, match="2"):
        dispatch.main([*args, "--node", str(NODE)])
    assert not calls
    delivery_args = [*args, "--delivery-worktree", "product"]
    assert dispatch.main(delivery_args) == 0
    assert "node" not in calls[0]
    assert dispatch.main([*delivery_args, "--node", str(NODE), "--test-file", "oracle.cjs"]) == 0
    assert calls[1]["node"] == NODE and calls[1]["test_files"] == ("oracle.cjs",)
