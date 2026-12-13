"""The Codex observer records native facts without joining the closeout chain."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
from threading import Barrier

import pytest

from runtime_hooks.adapters.codex import session_observations as observer


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def cli(root, event, payload):
    return subprocess.run(
        [sys.executable, observer.__file__, "--project-root", str(root), "--event", event],
        input=json.dumps(payload), text=True, capture_output=True, check=False,
    )


def payload(root, event):
    return {"hook_event_name": event, "session_id": "probe-session", "cwd": str(root),
            "transcript_path": "private transcript never read"}


def read_records(root, filename):
    path = root / "artifacts/runtime/hook-observations/probe-session" / filename
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_session_end_writes_advisory_record_only_and_rejects_stop(repo):
    ordinary_stop = cli(repo, "SessionEnd", payload(repo, "Stop"))
    assert ordinary_stop.returncode == 1 and not (repo / "artifacts").exists()
    end = cli(repo, "SessionEnd", {**payload(repo, "SessionEnd"), "reason": "other"})
    assert end.returncode == 0 and json.loads(end.stdout) == {}
    record, = read_records(repo, "session-lifecycle-events.jsonl")
    assert record["event"] == "session_end" and record["reason"] == "other"
    assert record["formal_closeout"] is False
    assert sorted(p.name for p in (repo / "artifacts/runtime").iterdir()) == ["hook-observations"]


def test_model_attempts_preserve_retry_status_only_and_allowlisted_usage(repo):
    base = {**payload(repo, "PostModelRequest"), "turn_id": "turn-1",
            "thread_id": "harness-thread", "model": "gpt-5.4", "request_id": "request-1",
            "kind": "sampling"}
    attempted = [
        {**base, "attempt_number": 1, "status": "failed", "error": "sensitive", "token_usage": None},
        {**base, "attempt_number": 2, "status": "completed", "error": None,
         "token_usage": {"input_tokens": 37, "output_tokens": 5, "cached_input_tokens": 0,
                         "cache_write_input_tokens": False, "reasoning_output_tokens": -1,
                         "total_tokens": 42, "unknown": 71}},
        {**base, "request_id": "request-2", "attempt_number": 1, "status": "cancelled",
         "kind": "foreground_compaction"},
    ]
    for event in attempted:
        result = cli(repo, "PostModelRequest", event)
        assert result.returncode == 0 and json.loads(result.stdout) == {}
    found = read_records(repo, "model-request-events.jsonl")
    assert [(r["request_id"], r["attempt_number"], r["status"]) for r in found] == [
        ("request-1", 1, "failed"), ("request-1", 2, "completed"), ("request-2", 1, "cancelled")]
    assert [r["token_usage"] for r in found] == [
        None, {"input_tokens": 37, "output_tokens": 5, "cached_input_tokens": 0, "total_tokens": 42}, None]
    assert [r["error_present"] for r in found] == [True, False, False]
    assert [r["kind"] for r in found] == ["sampling", "sampling", "foreground_compaction"]
    assert all(r["thread_id"] == "harness-thread" and r["turn_id"] == "turn-1" for r in found)
    assert all("sensitive" not in json.dumps(r) and "transcript_path" not in r for r in found)


@pytest.mark.parametrize("bad_field", [
    {"session_id": "../parent"}, {"cwd": "."}, {"hook_event_name": "Stop"}, {"reason": "unknown"},
])
def test_session_end_rejects_unbound_or_invalid_event(repo, bad_field):
    result = cli(repo, "SessionEnd", {**payload(repo, "SessionEnd"), "reason": "other", **bad_field})
    assert result.returncode == 1 and result.stdout == ""
    assert not (repo / "artifacts").exists()


def test_wrong_worktree_cannot_receive_observation(repo):
    root, other = repo, repo.with_name(repo.name + "-outside")
    other.mkdir()
    result = cli(root, "SessionEnd", {**payload(other, "SessionEnd"), "reason": "other"})
    assert result.returncode == 1
    assert not (root / "artifacts").exists()
    assert not (other / "artifacts").exists()


def test_redirected_observation_cannot_write_to_another_session(repo):
    observations = repo / "artifacts/runtime/hook-observations"
    other = observations / "other-session"
    other.mkdir(parents=True)
    target = observations / "probe-session"
    try:
        target.symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    result = cli(repo, "SessionEnd", {**payload(repo, "SessionEnd"), "reason": "other"})
    assert result.returncode == 1 and list(other.iterdir()) == []


def test_subdirectory_must_belong_to_installed_git_project(repo):
    cwd = repo / "valid-subdirectory"
    cwd.mkdir()
    nested = repo / "independent-repository"
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    good = cli(repo, "SessionEnd", {**payload(cwd, "SessionEnd"), "reason": "other"})
    wrong = cli(repo, "SessionEnd", {**payload(nested, "SessionEnd"), "reason": "other"})
    assert good.returncode == 0 and wrong.returncode == 1
    only, = read_records(repo, "session-lifecycle-events.jsonl")
    assert only["session_id"] == "probe-session"
    assert not (nested / "artifacts").exists()


def test_parallel_model_attempt_hooks_preserve_every_record(repo):
    workers = 24
    attempts = 120
    barrier = Barrier(workers)

    def invoke(index):
        native = {**payload(repo, "PostModelRequest"), "turn_id": "turn-1",
                  "thread_id": f"thread-{index}", "model": "gpt-5.4",
                  "request_id": f"request-{index}", "attempt_number": 1, "status": "completed"}
        barrier.wait(timeout=10)
        return cli(repo, "PostModelRequest", native)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(invoke, range(attempts)))
    assert not [result.stderr for result in results if result.returncode]
    records = read_records(repo, "model-request-events.jsonl")
    assert sorted(record["request_id"] for record in records) == sorted(
        f"request-{index}" for index in range(attempts))


def test_exact_bound_directory_remains_supported_without_git(tmp_path):
    result = cli(tmp_path, "SessionEnd", {**payload(tmp_path, "SessionEnd"), "reason": "other"})
    assert result.returncode == 0
    row, = read_records(tmp_path, "session-lifecycle-events.jsonl")
    assert row["reason"] == "other"


def test_native_utf8_worktree_path_does_not_depend_on_console_code_page(repo):
    directory = repo / "治理標記"
    directory.mkdir()
    event = {**payload(directory, "SessionEnd"), "reason": "other"}
    command = [sys.executable, "-X", "utf8=0", observer.__file__,
               "--project-root", str(directory), "--event", "SessionEnd"]
    result = subprocess.run(command, input=json.dumps(event, ensure_ascii=False).encode("utf-8"),
                            capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    row, = read_records(directory, "session-lifecycle-events.jsonl")
    assert row["reason"] == "other"


@pytest.mark.parametrize("alias_scope", ("observation_root", "session_dir"))
def test_observer_rejects_sessions_alias_to_observations(repo, alias_scope):
    runtime = repo / "artifacts/runtime"
    observations = runtime / "hook-observations"
    observations.mkdir(parents=True)
    sessions = runtime / "sessions"
    destination = observations if alias_scope == "observation_root" else observations / "probe-session"
    destination.mkdir(exist_ok=True)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(sessions), str(destination)],
                       capture_output=True, check=True)
    else:
        sessions.symlink_to(destination, target_is_directory=True)
    assert sessions.resolve() == destination
    result = cli(repo, "SessionEnd", {**payload(repo, "SessionEnd"), "reason": "other"})
    assert result.returncode == 1 and result.stdout == ""
    assert not list(destination.iterdir())
