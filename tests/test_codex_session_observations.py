"""The Codex observer records native facts without joining the closeout chain."""
from pathlib import Path
import json
import subprocess
import sys

import pytest

from runtime_hooks.adapters.codex import session_observations as observer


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


def test_session_end_writes_advisory_record_only_and_rejects_stop(tmp_path):
    ordinary_stop = cli(tmp_path, "SessionEnd", payload(tmp_path, "Stop"))
    assert ordinary_stop.returncode == 1 and not (tmp_path / "artifacts").exists()
    end = cli(tmp_path, "SessionEnd", {**payload(tmp_path, "SessionEnd"), "reason": "other"})
    assert end.returncode == 0 and json.loads(end.stdout) == {}
    record, = read_records(tmp_path, "session-lifecycle-events.jsonl")
    assert record["event"] == "session_end" and record["reason"] == "other"
    assert record["formal_closeout"] is False
    assert sorted(p.name for p in (tmp_path / "artifacts/runtime").iterdir()) == ["hook-observations"]


def test_model_attempts_preserve_retry_status_only_and_allowlisted_usage(tmp_path):
    base = {**payload(tmp_path, "PostModelRequest"), "turn_id": "turn-1",
            "thread_id": "harness-thread", "model": "gpt-5.4", "request_id": "request-1"}
    attempted = [
        {**base, "attempt_number": 1, "status": "failed", "error": "sensitive", "token_usage": None},
        {**base, "attempt_number": 2, "status": "completed", "error": None,
         "token_usage": {"input_tokens": 37, "output_tokens": 5, "cached_input_tokens": 0,
                         "cache_write_input_tokens": False, "reasoning_output_tokens": -1,
                         "total_tokens": 42, "unknown": 71}},
        {**base, "request_id": "request-2", "attempt_number": 1, "status": "cancelled"},
    ]
    for event in attempted:
        result = cli(tmp_path, "PostModelRequest", event)
        assert result.returncode == 0 and json.loads(result.stdout) == {}
    found = read_records(tmp_path, "model-request-events.jsonl")
    assert [(r["request_id"], r["attempt_number"], r["status"]) for r in found] == [
        ("request-1", 1, "failed"), ("request-1", 2, "completed"), ("request-2", 1, "cancelled")]
    assert [r["token_usage"] for r in found] == [
        None, {"input_tokens": 37, "output_tokens": 5, "cached_input_tokens": 0, "total_tokens": 42}, None]
    assert [r["error_present"] for r in found] == [True, False, False]
    assert all(r["thread_id"] == "harness-thread" and r["turn_id"] == "turn-1" for r in found)
    assert all("sensitive" not in json.dumps(r) and "transcript_path" not in r for r in found)


@pytest.mark.parametrize("bad_field", [
    {"session_id": "../parent"}, {"cwd": "."}, {"hook_event_name": "Stop"}, {"reason": "unknown"},
])
def test_session_end_rejects_unbound_or_invalid_event(tmp_path, bad_field):
    result = cli(tmp_path, "SessionEnd", {**payload(tmp_path, "SessionEnd"), "reason": "other", **bad_field})
    assert result.returncode == 1 and result.stdout == ""
    assert list(tmp_path.iterdir()) == []


def test_wrong_worktree_cannot_receive_observation(tmp_path):
    root, other = tmp_path / "allowed", tmp_path / "other"
    root.mkdir()
    other.mkdir()
    result = cli(root, "SessionEnd", {**payload(other, "SessionEnd"), "reason": "other"})
    assert result.returncode == 1
    assert not (root / "artifacts").exists()
    assert not (other / "artifacts").exists()


def test_redirected_observation_cannot_write_to_another_session(tmp_path):
    observations = tmp_path / "artifacts/runtime/hook-observations"
    other = observations / "other-session"
    other.mkdir(parents=True)
    target = observations / "probe-session"
    try:
        target.symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    result = cli(tmp_path, "SessionEnd", {**payload(tmp_path, "SessionEnd"), "reason": "other"})
    assert result.returncode == 1 and list(other.iterdir()) == []
