"""
Tests for runtime_hooks/core/_canonical_closeout_context.py
"""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from runtime_hooks.core._canonical_closeout_context import load_closeout_context
from runtime_hooks.core._canonical_closeout import write_closeout_completion_marker, write_session_envelope

_FIXTURE_ROOT = Path(__file__).parent / "_tmp_canonical_closeout_context"


@pytest.fixture(autouse=True)
def _isolate_fixture_root(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "_FIXTURE_ROOT", tmp_path)


def _reset_fixture(name: str) -> Path:
    path = _FIXTURE_ROOT / name
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_closeout(repo_root, session_id, status, closed_at="2026-04-08T00:00:00+00:00", *,
                    completed=True, **extra):
    d = repo_root / "artifacts" / "runtime" / "closeouts"
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "session_id": session_id,
        "closed_at": closed_at,
        "closeout_status": status,
        "task_intent": extra.get("task_intent"),
        "work_summary": extra.get("work_summary"),
        "evidence_summary": {
            "tools_used": extra.get("tools_used", []),
            "artifacts_referenced": extra.get("artifacts_referenced", []),
        },
        "open_risks": extra.get("open_risks", []),
    }
    path = d / f"{session_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if completed and status == "valid":
        if not (repo_root / ".git").exists():
            subprocess.run(["git", "-C", str(repo_root), "init", "--quiet"], check=True)
        write_session_envelope(session_id, repo_root, provider="codex", bound_consumer_root=repo_root,
                               started_at="2026-04-06T00:00:00+00:00")
        write_closeout_completion_marker(
            session_id, repo_root, [path], canonical_closeout_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            session_binding_verified=True,
        )
    return path


_NO_CONTEXT = {
    "inject": False,
    "closeout_status": None,
    "session_id": None,
    "closed_at": None,
    "injection_level": "none",
    "task_intent": None,
    "work_summary": None,
    "open_risks": [],
    "diagnostic": None,
}


class TestMalformedLatestCloseout:
    @pytest.mark.parametrize(
        "open_risks",
        [7, "risk", {"a": "b"}, [1, "valid"]],
        ids=["integer", "string", "object", "mixed-list"],
    )
    def test_invalid_risks_degrade_without_older_fallback_or_writes(self, open_risks):
        repo = _reset_fixture("invalid_risks")
        _write_closeout(repo, "older", "valid", closed_at="2026-04-07T00:00:00+00:00", task_intent="older task", work_summary="older summary", open_risks=["older risk"])
        _write_closeout(repo, "latest", "valid", task_intent="latest task", work_summary="latest summary", open_risks=open_risks)
        paths = list((repo / "artifacts" / "runtime" / "closeouts").glob("*.json"))
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}

        assert load_closeout_context(repo) == _NO_CONTEXT
        assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths} == before

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("task_intent", ["task"]),
            ("work_summary", {"summary": "text"}),
            ("session_id", ["latest"]),
            ("closed_at", 7),
            ("closeout_status", {"status": "valid"}),
        ],
    )
    def test_invalid_context_field_degrades_without_older_fallback(self, field, value):
        repo = _reset_fixture("invalid_context_field")
        _write_closeout(repo, "older", "valid", closed_at="2026-04-07T00:00:00+00:00", work_summary="older summary")
        _write_closeout(repo, "latest", "valid", task_intent="latest task", work_summary="latest summary")
        latest = repo / "artifacts" / "runtime" / "closeouts" / "latest.json"
        payload = json.loads(latest.read_text(encoding="utf-8"))
        payload[field] = value
        latest.write_text(json.dumps(payload), encoding="utf-8")
        before = latest.read_bytes()

        assert load_closeout_context(repo) == _NO_CONTEXT
        assert latest.read_bytes() == before

    @pytest.mark.parametrize("raw", [b"{invalid JSON", b"\xff\xfe", b"[1, 2]"], ids=["bad-json", "bad-utf8", "non-object"])
    def test_unreadable_or_non_object_record_does_not_expose_older_summary(self, raw):
        repo = _reset_fixture("unreadable_record")
        _write_closeout(repo, "older", "valid", closed_at="2026-04-07T00:00:00+00:00", work_summary="older summary")
        damaged = repo / "artifacts" / "runtime" / "closeouts" / "damaged.json"
        damaged.write_bytes(raw)

        assert load_closeout_context(repo) == _NO_CONTEXT
        assert damaged.read_bytes() == raw

    def test_directory_read_error_returns_exact_no_context(self, monkeypatch):
        repo = _reset_fixture("directory_read_error")

        def unreadable(_path):
            raise OSError("directory inaccessible")

        monkeypatch.setattr(Path, "is_dir", unreadable)
        assert load_closeout_context(repo) == _NO_CONTEXT

    def test_normal_payload_is_fully_compatible_and_read_only(self):
        repo = _reset_fixture("normal_payload")
        _write_closeout(repo, "latest", "valid", task_intent="latest task", work_summary="latest summary", open_risks=["risk A", "risk B"])
        path = repo / "artifacts" / "runtime" / "closeouts" / "latest.json"
        before = path.read_bytes()

        assert load_closeout_context(repo) == {
            "inject": True,
            "closeout_status": "valid",
            "session_id": "latest",
            "closed_at": "2026-04-08T00:00:00+00:00",
            "injection_level": "full",
            "task_intent": "latest task",
            "work_summary": "latest summary",
            "open_risks": ["risk A", "risk B"],
            "diagnostic": None,
        }
        assert path.read_bytes() == before


class TestGracefulDegradation:
    def test_no_closeouts_dir_returns_no_context(self):
        assert load_closeout_context(_reset_fixture("no_closeouts_dir"))["inject"] is False

    def test_empty_closeouts_dir_returns_no_context(self):
        repo = _reset_fixture("empty_closeouts_dir")
        (repo / "artifacts" / "runtime" / "closeouts").mkdir(parents=True)
        assert load_closeout_context(repo)["inject"] is False

    def test_unreadable_json_returns_no_context(self):
        repo = _reset_fixture("unreadable_json")
        d = repo / "artifacts" / "runtime" / "closeouts"
        d.mkdir(parents=True)
        (d / "bad.json").write_text("NOT JSON {{{{", encoding="utf-8")
        assert load_closeout_context(repo)["inject"] is False

    def test_always_returns_required_keys(self):
        result = load_closeout_context(_reset_fixture("required_keys"))
        required = {"inject", "closeout_status", "session_id", "closed_at", "injection_level", "task_intent", "work_summary", "open_risks", "diagnostic"}
        assert required.issubset(result.keys())


class TestValidCloseout:
    def test_valid_gives_full_injection(self):
        repo = _reset_fixture("valid_full")
        _write_closeout(repo, "s-001", "valid", task_intent="add feature X", work_summary="implemented X in src/x.py", open_risks=["migration needed"])
        result = load_closeout_context(repo)
        assert result["inject"] is True
        assert result["injection_level"] == "full"
        assert result["closeout_status"] == "valid"

    def test_valid_populates_task_intent(self):
        repo = _reset_fixture("valid_task_intent")
        _write_closeout(repo, "s-001", "valid", task_intent="build Y")
        assert load_closeout_context(repo)["task_intent"] == "build Y"

    def test_valid_populates_work_summary(self):
        repo = _reset_fixture("valid_work_summary")
        _write_closeout(repo, "s-001", "valid", work_summary="edited foo.py")
        assert load_closeout_context(repo)["work_summary"] == "edited foo.py"

    def test_valid_populates_open_risks(self):
        repo = _reset_fixture("valid_open_risks")
        _write_closeout(repo, "s-001", "valid", open_risks=["risk A", "risk B"])
        assert load_closeout_context(repo)["open_risks"] == ["risk A", "risk B"]

    def test_valid_diagnostic_is_none(self):
        repo = _reset_fixture("valid_diagnostic_none")
        _write_closeout(repo, "s-001", "valid")
        assert load_closeout_context(repo)["diagnostic"] is None


@pytest.mark.parametrize("status", ["content_insufficient", "missing", "schema_invalid", "inconsistent"])
def test_unqualified_closeout_does_not_supply_context_or_diagnostics(status):
    repo = _reset_fixture(f"unqualified_{status}")
    _write_closeout(repo, "s-001", status)
    assert load_closeout_context(repo) == _NO_CONTEXT


class TestLatestSelection:
    def test_selects_most_recent_completion(self):
        repo = _reset_fixture("latest_completion")
        _write_closeout(repo, "old-session", "valid", closed_at="2026-04-07T00:00:00+00:00", task_intent="older task")
        _write_closeout(repo, "new-session", "valid", closed_at="2026-04-08T12:00:00+00:00", task_intent="newer task")
        result = load_closeout_context(repo)
        assert result["task_intent"] == "newer task"
        assert result["session_id"] == "new-session"

    @pytest.mark.parametrize("timestamp", ["missing", "null", "empty"])
    def test_unusable_timestamp_degrades_without_older_fallback_or_writes(self, timestamp):
        repo = _reset_fixture("unusable_timestamp")
        d = repo / "artifacts" / "runtime" / "closeouts"
        d.mkdir(parents=True)
        damaged = {"session_id": "latest", "closeout_status": "valid", "work_summary": "latest summary"}
        if timestamp != "missing":
            damaged["closed_at"] = None if timestamp == "null" else ""
        (d / "latest.json").write_text(json.dumps(damaged), encoding="utf-8")
        _write_closeout(repo, "older", "valid", closed_at="2026-04-07T00:00:00+00:00", work_summary="older summary")
        paths = list(d.glob("*.json"))
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}

        assert load_closeout_context(repo) == _NO_CONTEXT
        assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths} == before

    def test_session_id_and_closed_at_present_in_result(self):
        repo = _reset_fixture("session_id_and_closed_at")
        _write_closeout(repo, "my-session", "valid", closed_at="2026-04-08T09:00:00+00:00")
        result = load_closeout_context(repo)
        assert result["session_id"] == "my-session"
        assert result["closed_at"] == "2026-04-08T09:00:00+00:00"


class TestTrustBoundary:
    @pytest.mark.parametrize("completed", [False, True])
    def test_unverified_latest_full_context_is_suppressed(self, completed):
        repo = _reset_fixture("unverified_latest")
        _write_closeout(repo, "older", "valid", closed_at="2026-04-07T00:00:00+00:00",
                        work_summary="Verified prior work")
        path = _write_closeout(repo, "latest", "valid", completed=completed, work_summary="Original")
        path.write_bytes(path.read_bytes().replace(b"Original", b"Changed"))
        assert load_closeout_context(repo) == _NO_CONTEXT

    def test_does_not_read_candidates_dir(self):
        repo = _reset_fixture("trust_candidates")
        cand_dir = repo / "artifacts" / "runtime" / "closeout_candidates" / "s-001"
        cand_dir.mkdir(parents=True)
        (cand_dir / "20260408T000000000000Z.json").write_text(json.dumps({"task_intent": "from candidate"}), encoding="utf-8")
        assert load_closeout_context(repo)["inject"] is False

    def test_does_not_read_session_index(self):
        repo = _reset_fixture("trust_session_index")
        artifacts_dir = repo / "artifacts"
        artifacts_dir.mkdir(parents=True)
        (artifacts_dir / "session-index.ndjson").write_text(json.dumps({"session_id": "x", "closeout_status": "valid", "task_intent": "from index"}) + "\n", encoding="utf-8")
        assert load_closeout_context(repo)["inject"] is False
