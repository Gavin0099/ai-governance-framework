"""
Unit tests for governance_tools/memory_authority_guard.py

Coverage target: non_canonical_writer check (check_daily_memory)

Test cases:
  A. canonical writer entry          → no non_canonical_writer violation
  B. manual session-derived entry    → non_canonical_writer violation
  C. manual non-session-derived      → no non_canonical_writer violation unless session-shaped
  D. pre-cutoff old-format entry     → grandfathered (no non_canonical_writer)
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from governance_tools.memory_authority_guard import (
    _git_path_is_ignored,
    _git_paths_ignored,
    _EVIDENCE_RECEIPT_ADVISORY_FROM,
    check_daily_memory,
    filter_active_non_canonical_writer_violations,
    run_guard,
)


def test_batch_ignore_matches_single_path(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("*.json\n", encoding="utf-8")
    tracked = repo / "tracked.json"
    tracked.write_text("{}", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", "tracked.json"], check=True)
    paths = [repo / "ignored.json", repo / "plain.txt", tracked, tmp_path / "outside.json"]
    for path in paths:
        if not path.exists():
            path.write_text("{}", encoding="utf-8")
    expected = {str(p.resolve()): _git_path_is_ignored(repo, p) for p in paths}
    assert list(expected.values()) == [True, False, False, False]
    assert _git_paths_ignored(repo, paths) == expected


def test_batch_ignore_git_error_is_not_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 128, b"ignored\0"))
    path = tmp_path / "ignored"
    assert _git_paths_ignored(tmp_path, [path]) == {str(path.resolve()): False}
    assert not _git_path_is_ignored(tmp_path, path)


def test_batch_ignore_git_error_falls_back_per_path(tmp_path):
    # A path inside a submodule makes `git check-ignore` exit 128 for the
    # whole batch; another path's ignored verdict must still be found.
    sub = tmp_path / "sub"
    sub.mkdir()
    subprocess.run(["git", "init", "-q", str(sub)], check=True)
    subprocess.run(["git", "-C", str(sub), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "--allow-empty", "-m", "s"], check=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("ign/\n", encoding="utf-8")
    (repo / "ign").mkdir()
    ignored = repo / "ign" / "r.json"
    ignored.write_text("{}", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "-c", "protocol.file.allow=always",
                    "submodule", "add", "-q", str(sub), "sub"], check=True,
                   capture_output=True)
    inside = repo / "sub" / "e.json"
    inside.write_text("{}", encoding="utf-8")
    paths = [ignored, inside]
    expected = {str(p.resolve()): _git_path_is_ignored(repo, p) for p in paths}
    assert list(expected.values()) == [True, False]
    assert _git_paths_ignored(repo, paths) == expected


def test_batch_ignore_keeps_single_path_verdict_for_dash_paths(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("-evidence/\n", encoding="utf-8")
    (repo / "-evidence").mkdir()
    dash = repo / "-evidence" / "r.json"
    dash.write_text("{}", encoding="utf-8")
    plain = repo / "plain.json"
    plain.write_text("{}", encoding="utf-8")
    paths = [dash, plain]
    expected = {str(p.resolve()): _git_path_is_ignored(repo, p) for p in paths}
    assert _git_paths_ignored(repo, paths) == expected


def test_guard_batches_receipt_ignore_checks(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("artifacts/\n", encoding="utf-8")
    memory = repo / "memory"
    memory.mkdir()
    receipts = repo / "artifacts" / "runtime" / "test-results"
    receipts.mkdir(parents=True)
    payload = {"receipt_schema": "test_evidence_receipt.v0.1", "status": "report_only", "command": "pytest", "exit_code": 0, "started_at": "2026-07-05T10:00:00Z", "finished_at": "2026-07-05T10:00:12Z", "runner": "pytest", "linked_commit": "22e3ff0", "output_artifacts": ["artifacts/runtime/test-results/out.txt"], "cannot_claim": ["correctness"]}
    entries = []
    for i in range(8):
        (receipts / f"{i}.json").write_text(json.dumps(payload), encoding="utf-8")
        entries.append(f"- what_changed: receipt {i}\n  test_evidence: PASS: artifacts/runtime/test-results/{i}.json\n")
    (memory / f"{_EVIDENCE_RECEIPT_ADVISORY_FROM}.md").write_text("\n".join(entries), encoding="utf-8")
    real_run = subprocess.run
    calls = []

    def counting_run(args, *a, **kw):
        if "check-ignore" in args:
            calls.append(args)
        return real_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", counting_run)
    result = run_guard(memory, repo, skip_git=True)
    assert len(calls) == 1
    assert result["violation_counts_by_code"]["test_evidence_artifact_not_durable"] == 8
    import governance_tools.memory_authority_guard as guard
    monkeypatch.setattr(guard, "_git_paths_ignored", lambda root, paths: {
        str(path.resolve()): _git_path_is_ignored(root, path) for path in paths
    })
    assert run_guard(memory, repo, skip_git=True) == result

# ── helpers ───────────────────────────────────────────────────────────────────

POST_CUTOFF = "2026-05-15.md"
PRE_CUTOFF  = "2026-04-15.md"

CANONICAL_ENTRY = """\
- memory_type: session-derived
  writer: governance_tools.memory_record
  record_format_version: 1.0
  commit: abc1234def5
  session_id: test-session-001
  what_changed: verified canonical writer path
  next_step: none
"""

MANUAL_SESSION_DERIVED_ENTRY = """\
- memory_type: session-derived
  what_changed: manually appended session entry
  commit: abc1234def5
"""

MANUAL_HUMAN_NOTE_ENTRY = """\
- memory_type: human-note
  what_changed: human curated note about the project
"""

SESSION_LIKE_NOTE_ENTRY = """\
- memory_type: note
  record_format_version: 1.0
  writer: manual.editor
  what_changed: mislabeled session entry
  commit: abc1234def5
  memory_binding: bound
  test_evidence: not relevant
  next_step: none
"""

OLD_FORMAT_ENTRY = """\
- what_changed: completed some task
  commit: abc1234def5
"""

# Claude Code's actual direct-write format (space, not underscore)
CLAUDE_CODE_DIRECT_ENTRY = """\
- what changed: added some feature
- commit hash: abc1234def5
- test evidence: manual
- next step: none
"""


def _write_daily(memory_root: Path, filename: str, content: str) -> None:
    (memory_root / filename).write_text(content, encoding="utf-8")


def _violation_codes(violations: list) -> list[str]:
    return [v["code"] for v in violations]


# ── A. Canonical writer passes ────────────────────────────────────────────────

class TestCanonicalWriterPasses:
    def test_no_non_canonical_writer_violation(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, CANONICAL_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert ncw == [], f"unexpected non_canonical_writer violations: {ncw}"

    def test_clean_guard_output_disambiguates_ok_meaning(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()

        result = run_guard(mem, tmp_path, skip_git=True)

        assert result["ok"] is True
        assert result["ok_meaning"] == "guard_executed_report_only_not_authority_clean"
        assert result["authority_integrity_status"] == "clean"
        assert result["enforcement_action"] == "allow"
        assert result["blocking_violation_codes"] == []
        assert result["report_only_violation_codes"] == []
        assert "blocking_enforcement" in result["not_claimed"]
        assert "semantic_truth_verification" in result["not_claimed"]
        assert "memory_authority_clean" not in result["not_claimed"]


# ── B. Manual session-derived fails ───────────────────────────────────────────

class TestManualSessionDerivedFails:
    def test_non_canonical_writer_violation_raised(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, MANUAL_SESSION_DERIVED_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert len(ncw) >= 1, "expected non_canonical_writer violation for manual session-derived entry"
        assert ncw[0]["severity"] == "warning"

    def test_violation_reason_identifies_canonical_writer_requirement(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, MANUAL_SESSION_DERIVED_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert any("session_derived" in v["reason"] for v in ncw)

    def test_warning_guard_output_does_not_let_ok_mean_clean(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, MANUAL_SESSION_DERIVED_ENTRY)

        result = run_guard(mem, tmp_path, skip_git=True)

        assert result["ok"] is True
        assert result["ok_meaning"] == "guard_executed_report_only_not_authority_clean"
        assert result["authority_integrity_status"] == "warnings_present"
        assert result["enforcement_action"] == "allow"
        assert result["blocking_violation_codes"] == []
        assert "non_canonical_writer" in result["report_only_violation_codes"]
        assert "memory_authority_clean" in result["not_claimed"]


# ── C. Manual non-session-derived is ignored ──────────────────────────────────

class TestManualNonSessionDerivedIgnored:
    def test_human_note_memory_type_not_flagged(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, MANUAL_HUMAN_NOTE_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert ncw == [], f"human-note entry must not trigger non_canonical_writer: {ncw}"

    def test_session_shaped_note_reports_bypass_warning(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, "2026-06-09.md", SESSION_LIKE_NOTE_ENTRY)
        violations, _ = check_daily_memory(mem)

        bypass = [
            v
            for v in violations
            if v["code"] == "session_like_non_session_memory_type"
        ]

        assert len(bypass) == 1
        assert bypass[0]["severity"] == "warning"
        assert "non_session_memory_type_with_session_fields:note" in bypass[0]["reason"]

    def test_session_shaped_note_before_active_window_is_grandfathered(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, "2026-06-01.md", SESSION_LIKE_NOTE_ENTRY)
        violations, _ = check_daily_memory(mem)

        bypass = [
            v
            for v in violations
            if v["code"] == "session_like_non_session_memory_type"
        ]

        assert bypass == []


# ── D. Pre-cutoff old-format is grandfathered ─────────────────────────────────

class TestPreCutoffGrandfathered:
    def test_old_format_entry_before_cutoff_not_flagged(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, PRE_CUTOFF, OLD_FORMAT_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert ncw == [], (
            f"pre-cutoff old-format entries are grandfathered and must not "
            f"trigger non_canonical_writer: {ncw}"
        )

    def test_same_old_format_post_cutoff_is_flagged(self, tmp_path):
        """Contrast: same format in a post-cutoff file IS flagged."""
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, OLD_FORMAT_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert len(ncw) >= 1, (
            "old-format entries in post-cutoff files must trigger non_canonical_writer"
        )


# ── E. Claude Code direct-write format (regression) ──────────────────────────

class TestClaudeCodeDirectWriteFlagged:
    """Regression: Claude Code's '- what changed:' (space) direct-write format
    must be flagged as non_canonical_writer in post-cutoff files."""

    def test_claude_code_direct_write_is_flagged(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, POST_CUTOFF, CLAUDE_CODE_DIRECT_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert len(ncw) >= 1, (
            "Claude Code direct '- what changed:' format must trigger non_canonical_writer"
        )
        assert any(
            "old_format_entry_after_canonical_writer_cutoff" in v["reason"]
            for v in ncw
        )

    def test_claude_code_direct_write_pre_cutoff_is_grandfathered(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, PRE_CUTOFF, CLAUDE_CODE_DIRECT_ENTRY)
        violations, _ = check_daily_memory(mem)
        ncw = [v for v in violations if v["code"] == "non_canonical_writer"]
        assert ncw == [], (
            "pre-cutoff direct-write entries are grandfathered and must not be flagged"
        )


class TestActiveNonCanonicalWriterSentinel:
    def test_filter_ignores_historical_non_canonical_writer(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, "2026-06-01.md", CLAUDE_CODE_DIRECT_ENTRY)
        violations, _ = check_daily_memory(mem)

        active = filter_active_non_canonical_writer_violations(
            violations,
            active_from="2026-06-02",
        )

        assert active == []

    def test_filter_flags_active_non_canonical_writer(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, "2026-06-02.md", CLAUDE_CODE_DIRECT_ENTRY)
        violations, _ = check_daily_memory(mem)

        active = filter_active_non_canonical_writer_violations(
            violations,
            active_from="2026-06-02",
        )

        assert len(active) == 1
        assert active[0]["file"] == "2026-06-02.md"

    def test_cli_fail_flag_exits_nonzero_for_active_violation(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, "2026-06-03.md", CLAUDE_CODE_DIRECT_ENTRY)

        completed = subprocess.run(
            [
                sys.executable,
                "governance_tools/memory_authority_guard.py",
                "--memory-root",
                str(mem),
                "--project-root",
                str(tmp_path),
                "--skip-git",
                "--fail-on-active-non-canonical-writer",
                "--active-from",
                "2026-06-02",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        assert completed.returncode == 2
        assert '"count": 1' in completed.stdout

    def test_cli_fail_flag_allows_historical_only_violation(self, tmp_path):
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(mem, "2026-06-01.md", CLAUDE_CODE_DIRECT_ENTRY)

        completed = subprocess.run(
            [
                sys.executable,
                "governance_tools/memory_authority_guard.py",
                "--memory-root",
                str(mem),
                "--project-root",
                str(tmp_path),
                "--skip-git",
                "--fail-on-active-non-canonical-writer",
                "--active-from",
                "2026-06-02",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        assert completed.returncode == 0
        assert '"count": 0' in completed.stdout

    def test_fixture_reports_active_non_canonical_writer_without_blocking(self):
        fixture_memory = (
            Path(__file__).parent
            / "fixtures"
            / "memory_authority"
            / "active_non_canonical_writer"
            / "memory"
        )

        completed = subprocess.run(
            [
                sys.executable,
                "governance_tools/memory_authority_guard.py",
                "--memory-root",
                str(fixture_memory),
                "--project-root",
                str(fixture_memory.parent),
                "--skip-git",
                "--active-from",
                "2026-06-08",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        assert completed.returncode == 0
        payload = json.loads(completed.stdout)
        active = payload["active_non_canonical_writer"]
        assert payload["mode"] == "warning"
        assert payload["ok"] is True
        assert active["mode"] == "report_only"
        assert active["count"] == 1
        assert active["violations"][0]["file"] == "2026-06-09.md"
        assert active["violations"][0]["code"] == "non_canonical_writer"


class TestRepoAwareCommitBinding:
    def test_repo_aware_scan_accepts_existing_commit_anchor(self, tmp_path):
        subprocess.run(
            ["git", "-C", str(tmp_path), "init"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "config",
                "user.email",
                "test@example.invalid",
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(tmp_path), "config", "user.name", "Test User"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(tmp_path), "commit", "--allow-empty", "-m", "seed"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        head = subprocess.run(
            ["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        ).stdout.strip()

        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(
            mem,
            POST_CUTOFF,
            CANONICAL_ENTRY.replace("abc1234def5", head).replace(
                "test-session-001", "missing-session"
            ),
        )

        violations, coverage = check_daily_memory(mem, tmp_path)

        unbound = [v for v in violations if v["code"] == "unbound_memory"]
        assert coverage == {"total_entries": 1, "bound_entries": 1}
        assert unbound == []

    def test_repo_aware_scan_rejects_missing_commit_anchor(self, tmp_path):
        subprocess.run(
            ["git", "-C", str(tmp_path), "init"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        mem = tmp_path / "memory"
        mem.mkdir()
        _write_daily(
            mem,
            POST_CUTOFF,
            CANONICAL_ENTRY.replace(
                "abc1234def5",
                "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
            ).replace("test-session-001", "missing-session"),
        )

        violations, coverage = check_daily_memory(mem, tmp_path)

        unbound = [v for v in violations if v["code"] == "unbound_memory"]
        assert coverage == {"total_entries": 1, "bound_entries": 0}
        assert len(unbound) == 1
        assert unbound[0]["reason"] == "commit_hash_not_found_session_id_provenance_not_found"
