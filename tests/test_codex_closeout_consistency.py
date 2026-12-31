"""Regression for the direct protected Codex closeout. All events are local fixtures."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from governance_tools import session_closeout_entry as entry
from governance_tools import shared_closeout_ownership as own
from governance_tools.prepare_closeout_candidate import render_inputs
from governance_tools.test_result_ingestor import ingest_test_results
from runtime_hooks.core._canonical_closeout import build_candidate_artifact, write_session_envelope
from runtime_hooks.core._git_environment import isolated_git_environment


SID = "consistency-fixture"
RUNTIME = Path("artifacts/runtime")
LATEST = RUNTIME / "test-results/latest.json"
COMPLETION = RUNTIME / "closeout-completions" / f"{SID}.json"
CANONICAL = RUNTIME / "closeouts" / f"{SID}.json"
RUNTIME_CANDIDATE = RUNTIME / "candidates" / f"{SID}.json"
XML = "test-results/chain.xml"
CHECKS = "External tester ran pytest. Separate chain.xml records 3 passing checks."
FRAMEWORK = Path(__file__).resolve().parents[1]
CRASH_AFTER_RECEIPT = """
import os
from governance_tools import session_closeout_entry as entry
entry.ownership.finalize_release = lambda *args: os._exit(73)
raise SystemExit(entry.main())
"""


def read(path):
    return json.loads(path.read_bytes())


def owner(root):
    return read(root / own.AREA / "owner.json")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root):
    return {p.relative_to(root): digest(p.read_bytes())
            for folder in ("artifacts", "memory", "test-results", "archive")
            for p in (root / folder).rglob("*")
            if p.is_file() and p != root / own.AREA / "execution.lock"}


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "core.hooksPath=.no-hooks", "-c", "user.name=Fixture",
         "-c", "user.email=fixture@example.invalid", *args],
        cwd=root, check=True, env=isolated_git_environment(), capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def root(tmp_path, monkeypatch):
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    root = tmp_path.resolve()
    for name in ("HOME", "USERPROFILE", "CODEX_HOME"):
        monkeypatch.setenv(name, str(root))
    assert Path.home() == root
    git(root, "init", "--quiet")
    git(root, "commit", "--quiet", "--allow-empty", "-m", "fixture")
    (root / "AGENTS.md").write_text("# Isolated fixture\n", encoding="utf-8")
    (root / "governance").mkdir()
    write_session_envelope(SID, root, provider="codex", bound_consumer_root=root)
    return root


def record(root, relative=XML, *, text=False, alternate=False):
    # Collect a real report with the canonical ingestor, without a cache signal.
    (root / "test_chain.py").write_text(
        "import pytest\n"
        f"def test_{'alternate_' if alternate else ''}boundary(): assert int('0') == 0\n"
        "def test_invalid_input():\n"
        "    with pytest.raises(ValueError): int('')\n"
        "def test_failure_path():\n"
        "    with pytest.raises(TypeError): int(None)\n",
        encoding="utf-8",
    )
    report = root / relative
    report.parent.mkdir(exist_ok=True)
    args = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-v", "test_chain.py"]
    if not text:
        args += ["--junitxml", str(report)]
    result = subprocess.run(args, cwd=root, capture_output=True, check=True, timeout=45)
    if text:
        report.write_bytes(result.stdout)
    data = ingest_test_results(report, "pytest-text" if text else "junit-xml")
    assert data["summary"] == {"passed": 3, "failed": 0, "skipped": 0}
    latest = root / LATEST
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text(json.dumps(data), encoding="utf-8")
    return report


def prepare(root, ref=XML, *, version=1, checks=CHECKS, tools=(), sid=SID, extra_refs=()):
    # Use the existing dual-payload renderer and R2 ownership protocol. No live hooks.
    fields, text = render_inputs(dict(
        task_intent="Exercise the protected receipt chain",
        work_summary=f"Reviewed {ref} from the separate tester.",
        tools_used=list(tools), artifacts_referenced=[ref, *extra_refs], open_risks=[],
        checks_run=checks, not_done="NONE", recommended_memory_update="NO_UPDATE",
    ))
    path, _, raw = build_candidate_artifact(
        sid, fields, timestamp=f"{version:06d}", generated_at=datetime.now(timezone.utc).isoformat(),
    )
    with own.execution_exclusion(root) as lease:
        identity = dict(relative_path=path.as_posix(), sha256=digest(raw))
        generation = own.acquire_owner(lease, sid, identity, digest(text))["generation"]
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(raw)
        (root / own.TEXT).write_bytes(text)
        own.confirm_prepared(lease, sid, generation)
    return root / path


def wrapper(root, *, sid=SID, agent="codex", prefix=None, trigger="wrapper"):
    cmd = [sys.executable, "-B", "-X", "utf8"]
    cmd += (["-c", prefix] if prefix else ["-m", "governance_tools.session_closeout_entry"])
    if trigger is not None:
        cmd += ["--trigger-mode", trigger]
    return subprocess.run(
        [*cmd, "--project-root", str(root), "--agent-id", agent, "--session-id", sid,
         "--format", "json", "--no-ledger-write"],
        input="", text=True, encoding="utf-8", cwd=FRAMEWORK, capture_output=True, timeout=60,
    )


def assert_rejected(root, **options):
    before = snapshot(root)
    result = wrapper(root, **options)
    assert result.returncode == 1, result.stdout[:250] + result.stderr
    assert not json.loads(result.stdout)["ok"]
    assert snapshot(root) == before
    assert owner(root)["state"] == "OWNED" and owner(root)["receipt_identity"] is None
    assert not (root / COMPLETION).exists()


def assert_released(root, generation):
    assert not (root / "artifacts/codeburn_closeout_ingest.db").exists()
    current = owner(root)
    assert current["state"] == "RELEASED" and current["generation"] == generation
    receipts = list((root / RUNTIME / "closeout-receipts").glob("*.json"))
    releases = list((root / own.AREA / "releases").glob("*.json"))
    assert len(receipts) == len(releases) == 1
    receipt, release = read(receipts[0]), read(releases[0])
    assert receipt["session_id"] == release["session_id"] == SID
    assert receipt["agent_id"] == "codex"
    assert receipt["linked_head_commit"] == git(root, "rev-parse", "HEAD")
    assert receipt["hook_outcome"] == {"ok": True, "gate_blocked": False, "errors": []}
    assert current["receipt_sha256"] == release["receipt_sha256"] == digest(receipts[0].read_bytes())
    assert receipt["r2_binding"]["generation"] == release["generation"] == generation
    assert receipt["r2_binding"]["candidate_identity"] == current["candidate_identity"]
    assert read(root / COMPLETION)["canonical_closeout_sha256"] == digest((root / CANONICAL).read_bytes())
    canonical, runtime = read(root / CANONICAL), read(root / RUNTIME_CANDIDATE)
    assert canonical["session_id"] == runtime["session_id"] == SID
    assert canonical["closed_at"] == runtime["closed_at"]
    checks = runtime["checks"]
    assert checks["closeout_status"] == canonical["closeout_status"] == "valid"
    assert checks["closeout_evidence_consistency"] == "consistent"
    assert checks["closeout_per_layer_results"]["inconsistencies"] == []


def test_original_w8_location_refused_then_same_session_correction_and_replay(root):
    # Real XML and a passing gate alone used to release an inconsistent runtime record.
    original = record(root, "archive/chain.xml")
    first = prepare(root, "archive/chain.xml")
    frozen = first.read_bytes(), original.read_bytes(), (root / LATEST).read_bytes()
    assert_rejected(root)
    assert_rejected(root)  # separate process, same reservation-free state
    (root / XML).parent.mkdir()
    (root / XML).write_bytes(original.read_bytes())
    corrected = prepare(root, version=2)
    assert corrected != first
    result = wrapper(root)
    assert result.returncode == 0, result.stdout[:250] + result.stderr
    assert json.loads(result.stdout)["closeout_status"] == "valid"
    assert_released(root, 2)
    assert (first.read_bytes(), original.read_bytes(), (root / LATEST).read_bytes()) == frozen
    before = snapshot(root)
    replay = wrapper(root)
    assert replay.returncode == 1 and "CONSUMED_SESSION" in replay.stdout
    assert snapshot(root) == before


@pytest.mark.parametrize("fault", [
    "missing", "empty", "invalid-xml", "missing-latest", "empty-latest", "malformed",
    "different-result", "blocked", "different-session", "wrong-role", "wrong-report",
])
def test_invalid_external_results_never_reserve(root, fault):
    report = record(root)
    latest = root / LATEST
    checks = "External tester ran pytest --junitxml test-results/chain.xml"
    if fault == "wrong-report":
        checks = checks.replace("chain.xml", "other.xml")
    prepare(root, checks=checks)
    options = {}
    if fault == "missing":
        report.unlink()
    elif fault == "empty":
        report.write_bytes(b"")
    elif fault == "invalid-xml":
        report.write_text("<testsuite/>", encoding="utf-8")
    elif fault == "missing-latest":
        latest.unlink()
    elif fault == "empty-latest":
        latest.write_bytes(b"{}")
    elif fault == "malformed":
        latest.write_bytes(b"{")
    elif fault == "different-result":
        data = read(latest)
        data["summary"]["passed"] += 1
        latest.write_text(json.dumps(data), encoding="utf-8")
    elif fault == "blocked":
        data = read(latest)
        data["failure_disposition"] = {"by_action": {"production_fix_required": 1}}
        latest.write_text(json.dumps(data), encoding="utf-8")
    elif fault == "different-session":
        options["sid"] = "another-session"
    elif fault == "wrong-role":
        options["agent"] = "other"
    assert_rejected(root, **options)


def test_supported_pytest_text_result_is_not_forced_to_use_junit(root):
    ref = "test-results/pytest.log"
    record(root, ref, text=True)
    (root / "evidence.txt").write_text("Fixture evidence", encoding="utf-8")
    prepare(root, ref, checks="External tester ran pytest. See other.log.", extra_refs=["evidence.txt"])
    assert_rejected(root)
    prepare(root, ref, checks="External tester ran pytest. See pytest.log.", extra_refs=["evidence.txt"], version=2)
    result = wrapper(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_released(root, 2)


@pytest.mark.parametrize("named", ["other.xml", "other.log", "missing.txt", "unknown.out", "absent.1.xml",
                                  "other/chain.xml", "absent.chain.xml", '"different chain.xml"'])
def test_named_report_cannot_fall_back_to_a_different_passing_xml(root, named):
    record(root)
    prepare(root, checks=f"External tester ran pytest. See {named}.")
    assert_rejected(root)


@pytest.mark.parametrize("checks", [
    "External tester ran pytest. See test-results/release 3.xml.",
    "External tester ran pytest. See archive/old test-results/3.xml.",
    pytest.param("External tester ran pytest. See release 3.xml.", id="bare-see"),
    pytest.param("External tester ran pytest --junitxml=release 3.xml", id="bare-junitxml"),
])
def test_unquoted_report_path_cannot_match_just_its_tail(root, checks):
    ref = "test-results/3.xml"
    record(root, ref)
    prepare(root, ref, checks=checks)
    assert_rejected(root)


@pytest.mark.parametrize("tail", [
    "3 passed, 1 error in 0.1s", "=== 3 passed, 2 errors in 0.1s ===",
    pytest.param("\ufeff3 passed, 1 error in 0.1s", id="bom"),
    pytest.param("\x1b[32m3 passed\x1b[0m, \x1b[1;31m1 error\x1b[0m in 0.1s", id="ansi"),
])
def test_pytest_text_error_summary_never_reserves(root, tail):
    # The generic ingestor counts passed/failed/skipped, but not summary-only errors.
    ref = "test-results/pytest.log"
    report = root / ref
    report.parent.mkdir()
    report.write_text(tail + "\n", encoding="utf-8")
    latest = root / LATEST
    latest.parent.mkdir(parents=True)
    latest.write_text(json.dumps(ingest_test_results(report, "pytest-text")), encoding="utf-8")
    prepare(root, ref, checks="External tester ran pytest. See pytest.log.")
    assert_rejected(root)


@pytest.mark.parametrize("tail", [
    "ERROR: file or directory not found: missing.py\n\nno tests ran in 0.00s\n",
    "3 passed in 0.03s\n",
], ids=["fatal-diagnostic", "second-summary"])
def test_pytest_text_rejects_appended_invocation(root, tail):
    ref = "test-results/pytest.log"
    report = record(root, ref, text=True)
    with report.open("a", encoding="utf-8") as stream:
        stream.write(tail)
    assert read(root / LATEST) == ingest_test_results(report, "pytest-text")
    prepare(root, ref, checks="External tester ran pytest. See pytest.log.")
    assert_rejected(root)


@pytest.mark.parametrize("tail", ["", "\n2 passed in 0.10s", "\n3 passed in 0.10s\ntruncated output"],
                         ids=["missing-summary", "different-count", "nonterminal-summary"])
def test_pytest_text_requires_matching_terminal_summary(root, tail):
    ref = "test-results/pytest.log"
    report = root / ref
    report.parent.mkdir()
    report.write_text("tests/test_chain.py::test_case[3 passed]" + tail + "\n", encoding="utf-8")
    latest = root / LATEST
    latest.parent.mkdir(parents=True)
    latest.write_text(json.dumps(ingest_test_results(report, "pytest-text")), encoding="utf-8")
    assert read(latest)["summary"] == {"passed": 3, "failed": 0, "skipped": 0}
    prepare(root, ref, checks="External tester ran pytest. See pytest.log.")
    assert_rejected(root)


def test_pytest_text_accepts_a_single_long_summary_with_warnings(root):
    ref = "test-results/pytest.log"
    report = record(root, ref, text=True)
    lines = report.read_text(encoding="utf-8").splitlines()
    lines[-1] = "====== 3 passed, 1 warning in 65.10s (0:01:05) ======"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert read(root / LATEST) == ingest_test_results(report, "pytest-text")
    prepare(root, ref, checks="External tester ran pytest. See pytest.log.")
    result = wrapper(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_released(root, 1)


@pytest.mark.parametrize("form", [
    "dot-relative", "absolute",
    pytest.param("windows-case", marks=pytest.mark.skipif(os.name != "nt", reason="Windows path semantics")),
    "outside-root", "different-file",
])
def test_explicit_junit_path_resolves_to_the_referenced_report(root, form):
    report = record(root)
    declared = {
        "dot-relative": "./" + XML,
        "absolute": report.as_posix(),
        "windows-case": report.as_posix().swapcase(),
        "outside-root": (root.parent / XML).as_posix(),
        "different-file": (root / "archive" / report.name).as_posix(),
    }[form]
    prepare(root, checks=f'External tester ran pytest --junitxml={declared}')
    if form in {"outside-root", "different-file"}:
        assert_rejected(root)
    else:
        result = wrapper(root)
        assert result.returncode == 0, result.stdout + result.stderr
        assert_released(root, 1)


@pytest.mark.parametrize(("quote", "option", "declared", "tail"), [
    ("`", "--junitxml=", XML, " -q"), ("`", "--junitxml=", XML, ""),
    ('"', "--junit-xml ", XML, ""), ("'", "--junitxml=", XML, ""),
    ("`", "--junitxml=", "test-results/other.xml", ""), ('"', "--junit-xml ", "../chain.xml", ""),
])
def test_whole_quoted_pytest_command_binds_explicit_junit_path(root, quote, option, declared, tail):
    record(root)
    prepare(root, checks=f"External tester ran {quote}python -m pytest {option}{declared}{tail}{quote}.")
    if declared != XML:
        assert_rejected(root)
    else:
        result = wrapper(root)
        assert result.returncode == 0, result.stdout + result.stderr
        assert_released(root, 1)


@pytest.mark.parametrize("command", [
    "pytest --junitxml=test-results/current.junit",
    '"pytest --junit-xml \'test-results/current report.junit\'"',
    "`pytest > test-results/current.report`",
    "pytest >> 'test-results/current report'",
    'pytest | tee "test-results/current report"',
])
def test_explicit_report_target_cannot_fall_back_to_old_xml(root, command):
    old = "test-results/old.xml"
    record(root, old)
    prepare(root, old, checks=f"External tester ran {command}")
    assert_rejected(root)


def test_explicit_junit_option_accepts_quoted_nonstandard_report_suffix(root):
    ref = "test-results/current report.junit"
    record(root, ref)
    prepare(root, ref, checks=f'External tester ran pytest --junit-xml "{ref}".')
    result = wrapper(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_released(root, 1)


@pytest.mark.parametrize("text, outputs, accepted", [
    pytest.param(False, "--junitxml={xml} > {console}", True, id="xml-with-console"),
    pytest.param(True, "--junit-xml {xml} > {console}", True, id="console-with-xml"),
    pytest.param(False, "> {xml}", False, id="console-target-is-not-xml"),
    pytest.param(True, "--junitxml={console}", False, id="xml-target-is-not-console"),
    pytest.param(True, "-q 2>> {console}", False, id="stderr-is-not-the-console-report"),
    pytest.param(True, ". 2>> {console}", False, id="dot-argument-is-not-a-sentence-end"),
    pytest.param(True, "tests/. > {console}", True, id="directory-argument"),
    pytest.param(True, "-q > {console} 2> test-results/errors.log", True, id="console-with-stderr"),
    pytest.param(True, "-q 1> {console} 2>&1", True, id="merged-streams"),
])
def test_report_targets_bind_only_the_ingested_kind(root, text, outputs, accepted):
    xml, console = "test-results/current.xml", "test-results/console.log"
    ref = console if text else xml
    record(root, ref, text=text)
    prepare(root, ref, checks="External tester ran pytest " + outputs.format(xml=xml, console=console))
    if accepted:
        result = wrapper(root)
        assert result.returncode == 0, result.stdout + result.stderr
        assert_released(root, 1)
    else:
        assert_rejected(root)


@pytest.mark.parametrize("sink, accepted", [
    pytest.param('OuT-FiLe -Encoding utf8 -FilePath "{current}"', True, id="out-file-encoding-first"),
    pytest.param('Out-File -FilePath "{current}" -Encoding utf8', True, id="out-file-path-first"),
    pytest.param('Out-File "{current}" -Encoding utf8', True, id="out-file-positional"),
    pytest.param('tEe-ObJeCt -FilePath "{current}"', True, id="tee-object"),
    pytest.param('sEt-CoNtEnT -Path "{current}"', True, id="set-content"),
    pytest.param('Tee-Object "{current}"', True, id="tee-object-positional"),
    pytest.param('Set-Content "{current}"', True, id="set-content-positional"),
    pytest.param('Out-File -Encoding utf8 test-results/new.report', False, id="out-file-stale-log"),
    pytest.param('Tee-Object -FilePath test-results/new.report', False, id="tee-object-stale-log"),
    pytest.param('Set-Content -Path test-results/new.report', False, id="set-content-stale-log"),
    pytest.param('Out-File -Encoding utf8', False, id="out-file-missing-path"),
    pytest.param('Set-Content -Path', False, id="set-content-missing-path"),
    pytest.param('Tee-Object -FilePath $report', False, id="tee-object-unresolved-path"),
])
def test_powershell_console_sink_binds_the_ingested_report(root, sink, accepted):
    ref = "test-results/current report.log"
    record(root, ref, text=True)
    # Explicit output paths can use a suffix that the prose matcher would ignore.
    (root / "test-results/new.report").write_text("1 passed in 0.01s\n", encoding="utf-8")
    prepare(root, ref, checks=f'External tester ran `pytest | {sink.format(current=ref)}`')
    if accepted:
        result = wrapper(root)
        assert result.returncode == 0, result.stdout + result.stderr
        assert_released(root, 1)
    else:
        assert_rejected(root)


@pytest.mark.parametrize("command", [
    "`pytest > test-results/pytest.log`",
    '"pytest >> \'test-results/pytest.log\'"',
    "'pytest | tee \"test-results/pytest.log\"'",
])
def test_whole_quoted_pytest_output_redirection_binds_report(root, command):
    ref = "test-results/pytest.log"
    record(root, ref, text=True)
    prepare(root, ref, checks=f"External tester ran {command}.")
    result = wrapper(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_released(root, 1)


@pytest.mark.parametrize(("ref", "quote"), [
    ("test-results/chain release.1.xml", '"'), ("test-results/run 2.log", '"'),
    ("test-results/release 3.xml", ""),
])
def test_named_report_preserves_spaces_and_selects_among_multiple_references(root, ref, quote):
    report = record(root, ref, text=ref.endswith(".log"))
    other = f"test-results/earlier{report.suffix}"
    (root / other).write_text("Unrelated output", encoding="utf-8")
    prepare(root, ref, checks=f"External tester ran pytest. See {quote}{ref}{quote}.", extra_refs=[other])
    result = wrapper(root)
    assert result.returncode == 0, result.stdout[:250] + result.stderr
    assert_released(root, 1)


def test_crash_after_receipt_reconcile_never_replays_core_or_releases_divergent_records(root):
    record(root)
    prepare(root)
    result = wrapper(root, prefix=CRASH_AFTER_RECEIPT)
    assert result.returncode == 73, result.stdout[:250] + result.stderr
    held = owner(root)
    assert held["state"] == "HOLD"
    receipt = root / own._receipt_relative(held)
    assert held["receipt_sha256"] == digest(receipt.read_bytes())
    rid = held["receipt_identity"]
    initial = snapshot(root)
    assert wrapper(root).returncode == 1
    assert snapshot(root) == initial
    for sid, generation in [(SID, 2), ("another-session", 1)]:
        with pytest.raises(own.OwnershipError):
            own.reconcile_release(root, sid, generation, rid)

    # A rewritten trigger cannot avoid the fresh-lease refusal.
    exact = receipt.read_bytes()
    receipt.write_bytes(own._bytes({**read(receipt), "trigger_mode": "synthetic_smoke"}))
    with pytest.raises(own.OwnershipError, match="RELEASE_PROOF_INVALID"):
        own.reconcile_release(root, SID, 1, rid)
    receipt.write_bytes(exact)

    # An older, matching report and a newly generated pair are both unbound
    # once the original lease is gone. Neither can turn HOLD into RELEASED.
    saved = (root / XML).read_bytes(), (root / LATEST).read_bytes()
    for alternate in (True, False):
        if alternate:
            record(root, alternate=True)
            assert digest((root / LATEST).read_bytes()) != initial[LATEST]
            assert digest((root / XML).read_bytes()) != initial[Path(XML)]
        else:
            (root / XML).write_bytes(saved[0])
            (root / LATEST).write_bytes(saved[1])
        before = snapshot(root)
        with pytest.raises(own.OwnershipError, match="original test evidence"):
            own.reconcile_release(root, SID, 1, rid)
        assert snapshot(root) == before
    assert owner(root) == held
    assert not (root / own.AREA / "releases").exists()


def test_same_lease_rechecks_chain_before_release_then_allows_next_session(root, monkeypatch):
    record(root)
    prepare(root)
    release = own.finalize_release

    def audit(lease, receipt):
        def reject_damage(path, change):
            path = root / path
            clean = path.read_bytes()
            data = json.loads(clean)
            change(data)
            path.write_text(json.dumps(data), encoding="utf-8")
            before = snapshot(root)
            with pytest.raises(own.OwnershipError):
                release(lease, receipt)
            assert snapshot(root) == before
            path.write_bytes(clean)

        reject_damage(RUNTIME_CANDIDATE, lambda d: d["checks"].update(closeout_status="evidence_inconsistent"))
        reject_damage(RUNTIME_CANDIDATE, lambda d: d["checks"].update(closeout_evidence_consistency="unchecked"))
        reject_damage(RUNTIME_CANDIDATE, lambda d: d["checks"]["closeout_per_layer_results"].update(
            inconsistencies=["changed after reservation"]))
        reject_damage(RUNTIME_CANDIDATE, lambda d: d.update(session_id="other"))
        reject_damage(RUNTIME_CANDIDATE, lambda d: d.update(closed_at="different run"))
        reject_damage(COMPLETION, lambda d: d.pop("canonical_closeout_sha256"))
        reject_damage(COMPLETION, lambda d: d.update(required_artifacts=[own.TEXT]))
        reject_damage(LATEST, lambda d: d["summary"].update(passed=999))
        reject_damage(receipt, lambda d: d["hook_outcome"].update(gate_blocked=True))
        reject_damage(receipt, lambda d: d.pop("hook_outcome"))
        reject_damage(receipt, lambda d: d.update(linked_head_commit="0" * 40))
        reject_damage(receipt, lambda d: d.update(agent_id="copilot"))
        reject_damage(receipt, lambda d: d.update(trigger_mode="synthetic_smoke"))
        reject_damage(receipt, lambda d: d["r2_binding"].update(generation=2))
        return release(lease, receipt)

    monkeypatch.setattr(own, "finalize_release", audit)
    with own.execution_exclusion(root) as lease:
        entry._run_protected_closeout_with_lease(lease, session_id=SID, generation=1, ledger_write_allowed=False)
    assert_released(root, 1)
    rid = owner(root)["receipt_identity"]
    path = root / RUNTIME_CANDIDATE
    clean = path.read_bytes()
    altered = read(path)
    altered["checks"]["closeout_status"] = "evidence_inconsistent"
    path.write_text(json.dumps(altered), encoding="utf-8")
    with pytest.raises(own.OwnershipError):
        own.reconcile_release(root, SID, 1, rid)
    path.write_bytes(clean)
    # A later task may legitimately replace HEAD and latest after release.
    git(root, "commit", "--quiet", "--allow-empty", "-m", "next task")
    (root / LATEST).write_text("{}", encoding="utf-8")
    released = snapshot(root)
    assert own.reconcile_release(root, SID, 1, rid)["status"] == "ALREADY_RELEASED"
    assert snapshot(root) == released
    write_session_envelope("next-session", root, provider="codex", bound_consumer_root=root)
    prepare(root, sid="next-session", checks="NONE")
    assert owner(root)["session_id"] == "next-session" and owner(root)["generation"] == 2


def test_corrected_direct_wrapper_preserves_external_test_and_prior_candidate(root):
    checks = "External tester ran python -B -m pytest -q test_chain.py --junitxml test-results/chain.xml"
    report = record(root)
    first = prepare(root, checks=checks, tools=["PyTest"])
    frozen = first.read_bytes(), report.read_bytes(), (root / LATEST).read_bytes()
    assert_rejected(root)
    prepare(root, version=2, checks=checks)
    assert wrapper(root).returncode == 0
    assert_released(root, 2)
    assert read(root / CANONICAL)["evidence_summary"]["tools_used"] == []
    assert (first.read_bytes(), report.read_bytes(), (root / LATEST).read_bytes()) == frozen


def test_interruption_after_reservation_preserves_hold(root):
    record(root)
    prepare(root)
    with own.execution_exclusion(root) as lease:
        def stop(_):
            raise OSError("simulated interruption")
        with pytest.raises(OSError, match="simulated interruption"):
            entry._run_protected_closeout_with_lease(
                lease, session_id=SID, generation=1, ledger_write_allowed=False, after_begin=stop)
    before = snapshot(root)
    assert owner(root)["state"] == "HOLD"
    with pytest.raises(own.OwnershipError):
        prepare(root, version=2)
    assert wrapper(root).returncode == 1
    with pytest.raises(own.OwnershipError):
        own.reconcile_release(root, SID, 1, owner(root)["receipt_identity"])
    assert snapshot(root) == before
    assert not (root / COMPLETION).exists()


@pytest.mark.parametrize("fault", ["runtime", "gate", "head", "report-bytes"])
def test_late_inconsistency_cannot_publish_a_success_receipt(root, fault):
    record(root)
    prepare(root)
    script = """
import json
from governance_tools import session_closeout_entry as entry
real = entry.run
def inject(root, **options):
    result = real(root, **options)
    if FAULT == 'runtime':
        path = root / 'artifacts/runtime/candidates/consistency-fixture.json'
        data = json.loads(path.read_bytes())
        data['checks']['closeout_evidence_consistency'] = 'inconsistent'
        path.write_text(json.dumps(data), encoding='utf-8')
    elif FAULT == 'gate':
        result['gate_policy']['blocked'] = True
    elif FAULT == 'report-bytes':
        path = root / 'test-results/chain.xml'
        path.write_bytes(path.read_bytes() + b' ')
    else:
        entry._resolve_head_commit = lambda root: '0' * 40
    return result
entry.run = inject
raise SystemExit(entry.main())
"""
    result = wrapper(root, prefix=script.replace("FAULT", repr(fault)))
    assert result.returncode == 1, result.stdout[:250] + result.stderr
    current = owner(root)
    assert current["state"] == "HOLD" and current["receipt_identity"]
    assert not list((root / RUNTIME / "closeout-receipts").glob("*.json"))
    assert not (root / own.AREA / "releases").exists()
    assert (root / COMPLETION).is_file()
    before = snapshot(root)
    assert wrapper(root).returncode == 1
    assert snapshot(root) == before


@pytest.mark.parametrize("stage", ["digest", "receipt", "release", "released-owner"])
def test_publication_interruption_never_upgrades_hold(root, monkeypatch, stage):
    record(root)
    prepare(root)
    publish = own._publish

    def interrupt(lease, relative, value, **options):
        if "/receipt-checkpoints/" in relative:
            assert not (root / COMPLETION).exists()
            return publish(lease, relative, value, **options)
        if relative == own.AREA + "/owner.json":
            if value["state"] == "HOLD" and value["receipt_sha256"] is not None:
                point = "digest"
            elif value["state"] == "RELEASED":
                point = "released-owner"
            else:
                point = "reservation"
        elif "/closeout-receipts/" in relative:
            point = "receipt"
        elif "/releases/" in relative:
            point = "release"
        else:
            pytest.fail(f"unexpected publication {relative}")
        if point == stage:
            raise OSError("simulated interruption")
        return publish(lease, relative, value, **options)

    with monkeypatch.context() as patch:
        patch.setattr(own, "_publish", interrupt)
        with own.execution_exclusion(root) as lease:
            with pytest.raises(OSError, match="simulated interruption"):
                entry._run_protected_closeout_with_lease(
                    lease, session_id=SID, generation=1, ledger_write_allowed=False)
    current = owner(root)
    assert current["state"] == "HOLD" and current["hold_reason"] == "closeout_pending"
    assert (current["receipt_sha256"] is None) == (stage == "digest")
    receipt = root / own._receipt_relative(current)
    assert receipt.is_file() == (stage in {"release", "released-owner"})
    releases = list((root / own.AREA / "releases").glob("*.json"))
    assert len(releases) == (1 if stage == "released-owner" else 0)
    if receipt.exists():
        assert digest(receipt.read_bytes()) == current["receipt_sha256"]
    if releases:
        assert read(releases[0])["receipt_sha256"] == current["receipt_sha256"]
        assert read(root / RUNTIME_CANDIDATE)["checks"]["closeout_status"] == "valid"
    before = snapshot(root)
    with pytest.raises(own.OwnershipError):
        own.reconcile_release(root, SID, 1, current["receipt_identity"])
    assert snapshot(root) == before


def test_direct_native_path_refuses_before_begin_without_simulating_a_platform_event(root):
    record(root, "archive/chain.xml")
    prepare(root, "archive/chain.xml")
    before = snapshot(root)
    with own.execution_exclusion(root) as lease:
        with pytest.raises(own.OwnershipError, match="CODEX_CLOSEOUT_INCONSISTENT"):
            entry._run_protected_closeout_with_lease(
                lease, session_id=SID, generation=1, trigger_mode="native_hook", ledger_write_allowed=False)
    assert snapshot(root) == before
    assert owner(root)["state"] == "OWNED"


def test_nonexecution_keeps_existing_release_and_recovery_semantics(root):
    # The original, diagnostic-only R2 path may report a blocked gate. It
    # remains separate from a direct claim of external test execution.
    (root / "review.md").write_text("Fixture review", encoding="utf-8")
    prepare(root, "review.md", checks="Read pytest documentation in review.md.", tools=["inspect"])
    result = wrapper(root, prefix=CRASH_AFTER_RECEIPT)
    assert result.returncode == 73
    held = owner(root)
    receipt = read(root / own._receipt_relative(held))
    assert receipt["hook_outcome"]["gate_blocked"] is True
    assert own.reconcile_release(root, SID, 1, held["receipt_identity"])["status"] == "RELEASED"
    assert owner(root)["state"] == "RELEASED"


def test_unknown_direct_trigger_cannot_bypass_test_verification_on_restart(root):
    record(root, "archive/chain.xml")
    prepare(root, "archive/chain.xml")
    assert_rejected(root, trigger=None)
    assert_rejected(root, trigger="unknown")


@pytest.mark.parametrize("trigger, interrupted, blocked", [
    ("unknown", False, False), ("synthetic_smoke", False, False), ("unknown", True, False),
    pytest.param("wrapper", False, True, id="wrapper-finalized-with-blocked-gate"),
    pytest.param("wrapper", True, True, id="wrapper-held-with-blocked-gate"),
])
def test_base_codex_receipt_requires_finalized_owner_for_upgrade_compatibility(root, trigger, interrupted, blocked):
    record(root)
    if blocked:
        (root / LATEST).unlink()
    prepare(root)
    assert own._codex_pytest_claim(root)
    # Replay the base writers against this same disposable repository.
    prefix = """
import os
import subprocess
from pathlib import Path
from governance_tools import session_closeout_entry as entry
for module in (entry.ownership, entry):
    source = 'e0d6d821:' + module.__name__.replace('.', '/') + '.py'
    args = ['git', '-c', 'safe.directory=' + Path.cwd().as_posix(), 'show', source]
    exec(compile(subprocess.check_output(args), source, 'exec'), vars(module))
"""
    if interrupted:
        prefix += "entry.ownership.finalize_release = lambda *args: os._exit(73)\n"
    result = wrapper(root, trigger=trigger, prefix=prefix + "raise SystemExit(entry.main())")
    assert result.returncode == (73 if interrupted else 0), result.stdout + result.stderr
    previous = owner(root)
    receipt_path = root / own._receipt_relative(previous)
    receipt = read(receipt_path)
    assert receipt["trigger_mode"] == trigger
    assert receipt["hook_outcome"]["gate_blocked"] is blocked
    before = snapshot(root)
    if interrupted:
        assert previous["state"] == "HOLD"
        with pytest.raises(own.OwnershipError, match="RELEASE_PROOF_INVALID"):
            own.reconcile_release(root, SID, 1, previous["receipt_identity"])
        assert snapshot(root) == before
        return
    if blocked:
        assert previous["state"] == "RELEASED" and previous["generation"] == 1
        release = read(root / own.AREA / "releases/1.json")
        assert previous["receipt_sha256"] == release["receipt_sha256"] == digest(receipt_path.read_bytes())
    else:
        assert_released(root, 1)
    assert own.reconcile_release(root, SID, 1, previous["receipt_identity"])["status"] == "ALREADY_RELEASED"
    assert snapshot(root) == before
    write_session_envelope("next-session", root, provider="codex", bound_consumer_root=root)
    prepare(root, sid="next-session", checks="NONE")
    assert owner(root)["session_id"] == "next-session" and owner(root)["generation"] == 2


@pytest.mark.parametrize("agent", ["codex", "copilot"])
def test_prepared_codex_pytest_claim_cannot_use_synthetic_trigger(root, agent):
    record(root)
    prepare(root)
    (root / LATEST).unlink()
    assert_rejected(root, agent=agent, trigger="synthetic_smoke")


def test_unpinned_synthetic_receipt_cannot_release_prepared_codex_claim(root):
    record(root)
    prepare(root)
    result = wrapper(root, prefix=CRASH_AFTER_RECEIPT)
    assert result.returncode == 73
    held = owner(root)
    receipt = root / own._receipt_relative(held)
    receipt.write_bytes(own._bytes({**read(receipt), "trigger_mode": "synthetic_smoke"}))
    # A receipt issued through the old synthetic path did not pin its digest.
    (root / own.AREA / "owner.json").write_bytes(own._bytes({**held, "receipt_sha256": None}))
    before = snapshot(root)
    with pytest.raises(own.OwnershipError, match="RELEASE_PROOF_INVALID"):
        own.reconcile_release(root, SID, 1, held["receipt_identity"])
    assert snapshot(root) == before
