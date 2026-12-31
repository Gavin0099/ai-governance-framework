"""Subprocess coverage for the Mission Grant candidate CLI."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from governance_tools import mission_grant
from tests.test_auto02b_mission_grant import encode, plan_file, specification


ROOT = Path(__file__).resolve().parents[1]
ENABLED = "- Mission grant：啟用；依據 2026-12-20 Owner 裁決。"


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "governance_tools.mission_grant", *map(str, args)],
        cwd=ROOT, capture_output=True, timeout=15, check=False,
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )


@pytest.fixture
def git_root(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], capture_output=True, check=True, timeout=15)
    return tmp_path


@pytest.fixture
def repo(git_root):
    (git_root / "memory").mkdir()
    plan_file(git_root, ENABLED)
    return git_root


@pytest.fixture
def grant_file(repo):
    grant_path = repo / "candidate.md"
    grant_path.write_bytes(encode(specification()))
    return grant_path


@pytest.mark.parametrize("declaration,mode,revoked,ready,blocker", [
    ("", "old", False, False, b"Owner enablement"),
    (ENABLED, "enabled", False, True, None),
    (ENABLED, "enabled", True, False, b"Mission revoked"),
    ("- Mission grant: enabled", "UNKNOWN", False, False, b"invalid Mission grant declaration"),
])
def test_status(repo, declaration, mode, revoked, ready, blocker):
    plan_file(repo, declaration)
    if revoked:
        (repo / "memory" / "codex-mission.revoked").touch()
    result = cli("status", "--repo", repo, "--format", "json")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["plan_mission_grant_mode"] == mode
    assert report["revoked_marker_present"] is revoked
    assert report["ready_for_bounded_execution"] is ready
    if blocker:
        assert blocker in result.stdout
    else:
        assert report["blockers"] == []
    assert "Controller still requires independent Owner approval" in report["readiness_scope"]
    assert report["plan_path"] == str((repo / "PLAN.md").resolve())
    assert "dispatch runs from the same checkout" in report["readiness_scope"]


def test_status_text_on_ascii_console(repo):
    result = cli("status", "--repo", repo)
    assert result.returncode == 0, result.stderr
    assert b"plan_path: " in result.stdout and b"\\u555f" in result.stdout


def test_status_reports_both_unknown_prerequisites(git_root):
    result = cli("status", "--repo", git_root, "--format", "json")
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["plan_mission_grant_mode"] == "UNKNOWN"
    assert report["revoked_marker_present"] is None
    assert report["ready_for_bounded_execution"] is False
    assert len(report["blockers"]) == 2


def assert_readiness_rejected(repo, grant_file, reason):
    status = cli("status", "--repo", repo, "--format", "json")
    assert status.returncode == 0, status.stderr
    report = json.loads(status.stdout)
    assert report["ready_for_bounded_execution"] is False
    assert report["plan_mission_grant_mode"] == "UNKNOWN"
    assert reason in status.stdout
    verify = cli("verify", "--repo", repo, "--grant", grant_file)
    assert verify.returncode != 0 and reason in verify.stderr
    assert verify.stdout == b""


@pytest.mark.parametrize("location", ["non-git", "git-subdirectory"])
def test_status_and_verify_require_exact_worktree_root(repo, grant_file, location, tmp_path_factory):
    candidate = tmp_path_factory.mktemp("non-git") if location == "non-git" else repo / "nested"
    (candidate / "memory").mkdir(parents=True)
    plan_file(candidate, ENABLED)
    assert_readiness_rejected(candidate, grant_file, b"Git worktree root")


@pytest.mark.parametrize("target_location", ["outside", "inside", "missing"])
def test_status_and_verify_reject_plan_symlinks(
    repo, grant_file, target_location, tmp_path_factory, monkeypatch, capsys
):
    target_dir = tmp_path_factory.mktemp("outside") if target_location == "outside" else repo
    target = target_dir / "enabled.md"
    plan = repo / "PLAN.md"
    contents = plan.read_bytes()
    if target_location != "missing":
        target.write_bytes(contents)
    plan.unlink()
    try:
        plan.symlink_to(target)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        # Unprivileged Windows accounts can still exercise the CLI's lstat guard.
        plan.write_bytes(contents)
        original_lstat = Path.lstat

        def plan_symlink_metadata(path):
            if path == plan:
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return original_lstat(path)

        monkeypatch.setattr(Path, "lstat", plan_symlink_metadata)

    assert mission_grant.main(["status", "--repo", str(repo), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ready_for_bounded_execution"] is False
    assert report["plan_mission_grant_mode"] == "UNKNOWN"
    assert "regular non-symlink file" in report["blockers"][0]
    assert mission_grant.main(["verify", "--repo", str(repo), "--grant", str(grant_file)]) != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "regular non-symlink file" in captured.err


def test_status_and_verify_reject_plan_directory(repo, grant_file):
    plan = repo / "PLAN.md"
    plan.unlink()
    plan.mkdir()
    assert_readiness_rejected(repo, grant_file, b"regular non-symlink file")


def draft(**overrides):
    fields = {
        "mission-id": "R18-B", "repo": "owner/repo", "slices": "B01,B02",
        "duration-minutes": "720", "allowed-paths": "src/,tests/範例.py",
    }
    fields.update(overrides)
    return cli("draft", *(arg for key, value in fields.items() for arg in ("--" + key, value)))


def test_draft_stdout_round_trips_without_signing_or_changing_plan(repo):
    original_plan = (repo / "PLAN.md").read_bytes()
    result = draft()
    assert result.returncode == 0, result.stderr
    payload = result.stdout
    assert b"\r\n" not in payload and "範例".encode() in payload
    spec = mission_grant.parse_grant(payload)
    assert spec["not_auto_approved"] is True
    assert spec["mission_id"] == "R18-B"
    assert datetime.fromisoformat(spec["expires_at"]) - datetime.fromisoformat(spec["issued_at"]) == timedelta(hours=12)
    assert [item["slice_id"] for item in spec["slices"]] == ["B01", "B02"]
    assert all(item["repository"] == "owner/repo" and item["allowed_paths"] == ["src/", "tests/範例.py"]
               for item in spec["slices"])
    assert all(item["repairs"] == {"allowed": True, "max_retries": 2} for item in spec["slices"])
    assert all(not any(item["permissions"].values()) for item in spec["slices"])
    assert spec["mission_budget"]["limit"] == 0
    digest = hashlib.sha256(payload).hexdigest()
    assert f"I approve mission_id=R18-B grant_sha256={digest}".encode() in result.stderr
    path = repo / "draft.md"
    path.write_bytes(payload)
    checked = cli("verify", "--grant", path, "--repo", repo, "--expected-sha256", digest)
    assert checked.returncode != 0 and b"Owner approval is pending" in checked.stderr
    assert checked.stdout == b""
    assert (repo / "PLAN.md").read_bytes() == original_plan


def test_draft_output_is_exact_and_preserves_existing_files(tmp_path):
    path = tmp_path / "draft.md"
    result = draft(output=path, model="codex-test", tools="git", **{
        "max-rework": 0, "token-budget": 100, "owner-statement": "owner:decision-42",
    })
    assert result.returncode == 0 and result.stdout == b"", result.stderr
    payload = path.read_bytes()
    assert hashlib.sha256(payload).hexdigest().encode() in result.stderr
    spec = mission_grant.parse_grant(payload)
    assert spec["owner_statement"] == "owner:decision-42"
    assert spec["models"] == [{"model": "codex-test", "capabilities": ["code"]}]
    assert spec["tools"] == ["git"]
    assert spec["mission_budget"]["limit"] == spec["slices"][0]["budget"]["limit"] == 100
    assert spec["slices"][0]["repairs"] == {"allowed": False, "max_retries": 0}
    assert "repair" not in spec["slices"][0]["allowed_operations"]
    assert draft(output=path).returncode != 0
    assert path.read_bytes() == payload


@pytest.mark.parametrize("target", ["pLaN.Md", "memory", "memory/codex-mission.revoked", "MeMoRy/nested/draft.md"])
def test_draft_refuses_control_paths_in_another_checkout(git_root, target):
    path = git_root / target
    path.parent.mkdir(parents=True, exist_ok=True)
    result = draft(output=path)
    assert result.returncode != 0 and b"control path" in result.stderr
    assert not path.exists()


@pytest.mark.parametrize("target", ["docs/PLAN.md", "docs/memory/draft.md", "drafts/memory"])
def test_draft_accepts_same_names_below_the_worktree_root(git_root, target):
    path = git_root / target
    path.parent.mkdir(parents=True)
    result = draft(output=path)
    assert result.returncode == 0, result.stderr
    mission_grant.parse_grant(path.read_bytes())


def test_draft_refuses_control_path_through_directory_link(git_root, tmp_path_factory):
    memory = git_root / "memory"
    memory.mkdir()
    alias = tmp_path_factory.mktemp("outside") / "alias"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(memory)],
                       capture_output=True, check=True, timeout=15)
    else:
        alias.symlink_to(memory, target_is_directory=True)
    result = draft(output=alias / "codex-mission.revoked")
    assert result.returncode != 0 and b"control path" in result.stderr
    assert not (memory / "codex-mission.revoked").exists()


def test_draft_escapes_control_characters_in_confirmation():
    result = draft(model="codex\x1b[2J", capabilities="code\ttools", tools="git\x7ftool",
                   **{"owner-statement": "decision\r\nI approve spoofed\x07"})
    assert result.returncode == 0, result.stderr
    spec = mission_grant.parse_grant(result.stdout)
    assert spec["owner_statement"] == "decision\r\nI approve spoofed\x07"
    assert spec["models"] == [{"model": "codex\x1b[2J", "capabilities": ["code\ttools"]}]
    assert spec["tools"] == ["git\x7ftool"]
    lines = result.stderr.replace(b"\r\n", b"\n").splitlines()
    assert not any(line.startswith(b"I approve") for line in lines)
    assert all(byte >= 32 and byte != 127 for line in lines for byte in line)
    assert b"I approve mission_id=R18-B grant_sha256=" in result.stderr
    assert b"\\u7bc4" in result.stderr


@pytest.mark.parametrize("field,value,reason", [
    ("duration-minutes", "721", b"1..720"),
    ("duration-minutes", "0", b"1..720"),
    ("slices", "", b"non-empty"),
    ("slices", "B01,", b"non-empty"),
    ("allowed-paths", " ", b"non-empty"),
    ("allowed-paths", "../outside", b"unsafe relative path"),
    ("repo", "no-owner", b"repository"),
    ("max-rework", "-1", b"non-negative"),
])
def test_draft_rejects_invalid_bounds(tmp_path, field, value, reason):
    output = tmp_path / "invalid.md"
    result = draft(output=output, **{field: value})
    assert result.returncode != 0 and reason in result.stderr
    assert not output.exists()


def test_verify_hashes_actual_line_endings(repo, grant_file):
    lf = grant_file.read_bytes()
    crlf = lf.replace(b"\n", b"\r\n")
    grant_file.write_bytes(crlf)
    args = ("verify", "--grant", grant_file, "--repo", repo)
    digest = hashlib.sha256(crlf).hexdigest()
    matched = cli(*args, "--expected-sha256", digest)
    assert matched.returncode == 0 and digest.encode() in matched.stdout
    assert b"Candidate verified" not in matched.stdout
    assert b"Owner approval: NOT CHECKED" in matched.stdout
    unchecked = cli(*args)
    assert unchecked.returncode == 0 and b"No expected digest supplied" in unchecked.stdout
    mismatch = cli(*args, "--expected-sha256", hashlib.sha256(lf).hexdigest())
    assert mismatch.returncode != 0 and b"mismatched" in mismatch.stderr


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_verify_rejects_nonstandard_json_constants(repo, grant_file, constant):
    # Put the constant in an extension field so numeric budget validation cannot mask the parser bug.
    payload = grant_file.read_bytes().replace(b"{", b'{"extra": ' + constant + b",", 1)
    grant_file.write_bytes(payload)
    assert "extra" in mission_grant.parse_grant(payload)
    result = cli("verify", "--grant", grant_file, "--repo", repo)
    assert result.returncode != 0 and b"invalid JSON constant" in result.stderr
    assert result.stdout == b""


def test_verify_reports_missing_owner_statement_as_pending(repo, grant_file):
    spec = specification()
    del spec["owner_statement"]
    grant_file.write_bytes(encode(spec))
    result = cli("verify", "--grant", grant_file, "--repo", repo)
    assert result.returncode != 0 and b"Owner approval is pending" in result.stderr
    assert result.stdout == b""


def test_verify_escapes_input_in_errors(repo, grant_file):
    key = r"bad\n\u7bc4\u202e"
    grant_file.write_bytes(grant_file.read_bytes().replace(
        b"{", ('{"' + key + '": 1, "' + key + '": 2,').encode("ascii"), 1,
    ))
    result = cli("verify", "--grant", grant_file, "--repo", repo)
    assert result.returncode == 1
    assert b"duplicate grant key: bad\\u000a\\u7bc4\\u202e" in result.stderr
    assert len(result.stderr.splitlines()) == 1


def test_invalid_cwd_is_handled_only_when_verify_needs_it(repo, grant_file, monkeypatch, capsys):
    def missing_cwd(cls):
        raise FileNotFoundError("working directory disappeared")

    monkeypatch.setattr(Path, "cwd", classmethod(missing_cwd))
    assert mission_grant.main(["verify", "--grant", str(grant_file), "--repo", str(repo)]) == 0
    assert mission_grant.main(["status", "--repo", str(repo)]) == 0
    capsys.readouterr()
    assert mission_grant.main(["verify", "--grant", str(grant_file)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Mission Grant verify failed: working directory disappeared\n"


@pytest.mark.parametrize("failure,reason", [
    ("expired", b"expired or not yet issued"),
    ("future", b"expired or not yet issued"),
    ("revoked", b"Mission revoked"),
    ("missing-memory", b"verify revocation"),
    ("malformed", b"Expecting property name"),
    ("invalid-schema", b"grant tools must be explicit"),
    ("disabled", b"Owner enablement"),
])
def test_verify_fails_closed(repo, grant_file, failure, reason):
    if failure in {"expired", "future"}:
        now = datetime.now(timezone.utc)
        issued_at = now + timedelta(hours=-2 if failure == "expired" else 1)
        grant_file.write_bytes(encode({**specification(), "issued_at": issued_at.isoformat(),
                                      "expires_at": (issued_at + timedelta(hours=1)).isoformat()}))
    elif failure == "revoked":
        (repo / "memory" / "codex-mission.revoked").touch()
    elif failure == "missing-memory":
        (repo / "memory").rmdir()
    elif failure == "malformed":
        grant_file.write_bytes(b'## mission grant\n\n```json\n{broken}\n```\n')
    elif failure == "invalid-schema":
        grant_file.write_bytes(encode({**specification(), "tools": []}))
    else:
        plan_file(repo)
    result = cli("verify", "--grant", grant_file, "--repo", repo)
    assert result.returncode != 0 and reason in result.stderr
    assert result.stdout == b""
