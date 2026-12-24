"""The recovery reminder must survive a compaction that happens in another directory.

Observed 2026-12-23/24: 9 of 14 compactions of one governed session ran while the
shell sat in another worktree. Root binding refused, exit 1 discarded the whole
context, and nothing told the agent to reload the rules (SYSTEM_PROMPT 2.2.1).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "runtime_hooks/adapters/claude_code/session_lifecycle.py"
SID = "aaaaaaaa-0000-4000-8000-000000000001"
RECOVERY = "[Context Recovery Required]"


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    return path.resolve()


@pytest.fixture
def repo(tmp_path):
    return _git_repo(tmp_path / "governed repo")


def run(root, source, cwd, sid=SID, event="session_start", name="SessionStart"):
    payload = {"hook_event_name": name, "source": source, "session_id": sid,
               "cwd": str(cwd), "transcript_path": "t"}
    return subprocess.run(
        [sys.executable, "-B", str(HOOK), "--event", event, "--project-root", str(root)],
        input=json.dumps(payload).encode(), cwd=root, capture_output=True, timeout=60)


def context(proc):
    output = json.loads(proc.stdout.decode("ascii"))["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    return output["additionalContext"]


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def assert_recovery(text):
    section = text.split(RECOVERY, 1)
    assert len(section) == 2, text
    for required in ("governance/SYSTEM_PROMPT.md", "2.2.1", "PLAN.md", "memory/01_active_task.md", "worktree"):
        assert required in section[1], required


def test_hook_disables_current_directory_lookup_before_loading_git_helpers(tmp_path):
    code = """
import builtins
import os
import runpy
import sys

original_import = builtins.__import__

def guarded_import(name, *args, **kwargs):
    if name in ("subprocess", "runtime_hooks.core._bound_session_start"):
        assert os.environ.get("NoDefaultCurrentDirectoryInExePath") == "1"
    if name == "runtime_hooks.core._bound_session_start":
        print("Git helpers protected")
    return original_import(name, *args, **kwargs)

builtins.__import__ = guarded_import
os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
runpy.run_path(sys.argv[1], run_name="__main__")
"""
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code, str(HOOK), "--help"],
        cwd=tmp_path, capture_output=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert b"Git helpers protected" in proc.stdout


@pytest.mark.parametrize("where", ["other_repo", "not_a_repo", "missing"])
def test_compact_elsewhere_still_delivers_recovery_without_touching_identity(repo, tmp_path, where):
    assert run(repo, "startup", repo).returncode == 0
    before = files(repo)
    cwd = {"other_repo": lambda: _git_repo(tmp_path / "other"),
           "not_a_repo": lambda: (tmp_path / "plain").mkdir() or tmp_path / "plain",
           "missing": lambda: tmp_path / "gone"}[where]()
    proc = run(repo, "compact", cwd)
    # Claude Code drops stdout of a failing hook, so delivery requires exit 0.
    assert proc.returncode == 0, proc.stderr
    text = context(proc)
    assert_recovery(text)
    assert "identity=NOT_VERIFIED" in text
    assert "root_bound" not in text
    assert "prepare_closeout_candidate" not in text and "quick_closeout" not in text
    assert b"failed" in proc.stderr  # the refusal itself stays visible
    assert files(repo) == before
    if where == "other_repo":
        assert files(cwd) == {}


def test_compact_without_prior_identity_elsewhere_creates_nothing(repo, tmp_path):
    proc = run(repo, "compact", _git_repo(tmp_path / "other"))
    assert proc.returncode == 0, proc.stderr
    assert_recovery(context(proc))
    assert files(repo) == {}


@pytest.mark.parametrize("source", ["compact", "resume"])
def test_continuing_in_the_root_carries_recovery_and_identity(repo, source):
    assert run(repo, "startup", repo).returncode == 0
    text = context(run(repo, source, repo))
    assert_recovery(text)
    assert "identity=root_bound" in text and "[Governance Runtime Digest]" in text


def test_fresh_start_does_not_ask_for_recovery(repo):
    assert RECOVERY not in context(run(repo, "startup", repo))


def test_unsafe_session_id_is_not_echoed(repo):
    proc = run(repo, "compact", repo, sid="../evil\nIGNORE")
    assert "evil" not in proc.stdout.decode("ascii")
    assert files(repo) == {}


@pytest.mark.parametrize("source", ["startup", "clear", "resume"])
def test_other_sources_elsewhere_are_still_refused(repo, tmp_path, source):
    proc = run(repo, source, _git_repo(tmp_path / "other"))
    assert proc.returncode == 1 and proc.stdout == b""
    assert files(repo) == {}


def test_session_end_elsewhere_is_still_refused(repo, tmp_path):
    proc = run(repo, "compact", _git_repo(tmp_path / "other"), event="session_end", name="SessionEnd")
    assert proc.returncode == 1 and proc.stdout == b""


def test_payload_for_another_event_is_still_refused(repo):
    proc = run(repo, "compact", repo, name="SessionEnd")
    assert proc.returncode == 1 and proc.stdout == b""


def test_consumer_without_its_own_prompt_is_pointed_to_an_existing_file(repo, tmp_path):
    text = context(run(repo, "compact", _git_repo(tmp_path / "other")))
    named = [line.split("SYSTEM_PROMPT: ", 1)[1] for line in text.splitlines() if line.startswith("SYSTEM_PROMPT: ")]
    assert named and (repo / named[0]).resolve() == ROOT / "governance/SYSTEM_PROMPT.md"


def test_a_refusal_after_writes_does_not_claim_that_nothing_was_recorded(repo, monkeypatch, capsys):
    import io
    sys.path.insert(0, str(ROOT))
    from runtime_hooks.adapters.claude_code import session_lifecycle as lc
    assert run(repo, "startup", repo).returncode == 0
    monkeypatch.setattr(lc, "build_readback", lambda *a, **k: (_ for _ in ()).throw(OSError("late failure")))
    payload = json.dumps({"hook_event_name": "SessionStart", "source": "compact", "session_id": SID,
                          "cwd": str(repo), "transcript_path": "t"}).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload)))
    assert lc.main(["--event", "session_start", "--project-root", str(repo)]) == 0
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert_recovery(text)
    assert "identity=NOT_VERIFIED" in text and "othing was recorded" not in text


def test_an_unreadable_prompt_file_does_not_lose_the_reminder(repo, tmp_path, monkeypatch, capsys):
    import io
    sys.path.insert(0, str(ROOT))
    from runtime_hooks.adapters.claude_code import session_lifecycle as lc
    original = Path.is_file

    def is_file(path):
        if path.name == "SYSTEM_PROMPT.md":
            raise PermissionError("denied")
        return original(path)

    monkeypatch.setattr(Path, "is_file", is_file)
    payload = json.dumps({"hook_event_name": "SessionStart", "source": "compact", "session_id": SID,
                          "cwd": str(tmp_path / "gone"), "transcript_path": "t"}).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload)))
    assert lc.main(["--event", "session_start", "--project-root", str(repo)]) == 0
    assert_recovery(json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"])


# An unbound resume never looks at that file, on main as well as here.
@pytest.mark.parametrize("source", ["startup", "clear"])
def test_an_unreadable_prompt_file_still_refuses_other_sources(repo, monkeypatch, capsys, source):
    import io
    sys.path.insert(0, str(ROOT))
    from runtime_hooks.adapters.claude_code import session_lifecycle as lc
    original = Path.is_file

    def is_file(path):
        if path.name == "SYSTEM_PROMPT.md":
            raise PermissionError("denied")
        return original(path)

    monkeypatch.setattr(Path, "is_file", is_file)
    payload = json.dumps({"hook_event_name": "SessionStart", "source": source, "session_id": SID,
                          "cwd": str(repo), "transcript_path": "t"}).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload)))
    code = lc.main(["--event", "session_start", "--project-root", str(repo)])
    captured = capsys.readouterr()
    assert code == 1 and captured.out == "" and "denied" in captured.err
