"""Exercise the operator guide and the T0 command it uses for CI."""

import json
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import mock_open

import pytest

from governance_tools import t0_delivery_status as t0
from tests.test_orchestrator_batch_status import make_packet


GUIDE = Path(__file__).resolve().parents[1] / "docs/agent-run-and-quiet-watch.md"
HEAD = "a" * 40


def examples():
    return re.findall(r"^```python\n(.*?)^```$", GUIDE.read_text(encoding="utf-8"),
                      flags=re.MULTILINE | re.DOTALL)


@pytest.fixture
def guide():
    namespace = {"__name__": "guide"}
    for block in examples():
        exec(compile(block, str(GUIDE), "exec"), namespace)
    return namespace


def test_inventory_keeps_missing_diagnostics_and_independent_work(guide, tmp_path):
    expected = {
        "hold": make_packet(tmp_path / "hold", "hold", [("build", "HOLD")]),
        "local-diagnostic": None,
        "missing": tmp_path / "absent.md",
        "wrong-id": make_packet(tmp_path / "other", "different-task"),
        "ready": make_packet(tmp_path / "ready", "ready"),
    }
    rows = list(guide["inspect_inventory"](expected))
    assert [(task, status) for task, status, _ in rows] == [
        ("hold", "HOLD"), ("local-diagnostic", "UNKNOWN"), ("missing", "UNKNOWN"),
        ("wrong-id", "UNKNOWN"), ("ready", "READY")]
    assert "absent.md" in rows[2][2] and "different-task" in rows[3][2]


def observation(status="in_progress", conclusion="", **changes):
    return dict({"databaseId": 7, "headSha": HEAD, "attempt": 1, "status": status,
                 "conclusion": conclusion}, **changes)


@pytest.fixture
def observe(monkeypatch, tmp_path):
    def replay(samples, deadline=60, *, terminal=None):
        seconds = 0
        queue = iter(samples)

        def sleep(duration):
            nonlocal seconds
            seconds += duration

        def run(command, *, timeout, **kwargs):
            assert command[:6] == ["gh", "run", "view", "7", "--repo", "owner/repo"]
            assert kwargs["check"] and 0 < timeout <= deadline - seconds
            if "--attempt" in command:
                assert command[command.index("--attempt") + 1] == str(samples[-1]["attempt"])
                assert "jobs" in command[command.index("--json") + 1].split(",")
                sample = terminal if terminal is not None else dict(samples[-1], jobs=[])
            else:
                assert "jobs" not in command[command.index("--json") + 1].split(",")
                sample = next(queue)
            if isinstance(sample, Exception):
                raise sample
            return SimpleNamespace(stdout=json.dumps(sample))

        clock = SimpleNamespace(monotonic=lambda: seconds, time=lambda: seconds, sleep=sleep)
        monkeypatch.setattr(t0, "time", clock)
        monkeypatch.setattr(subprocess, "run", run)
        log = tmp_path / "watch.log"
        code = t0.watch("owner/repo", "7", HEAD, log, deadline_seconds=deadline, interval=5)
        return code, log.read_text(encoding="utf-8").splitlines()

    return replay


def test_pending_is_not_success_and_identical_polls_stay_quiet(observe, capsys):
    samples = [observation("nonterminal")] * 5 + [
        observation("nonterminal", attempt=2), observation("completed", "success", attempt=2)]
    code, log = observe(samples)
    assert code == 0 and len(log) == len(samples)
    assert capsys.readouterr().out.splitlines() == [
        "attempt 1 nonterminal", "unchanged for three polls: attempt 1 nonterminal",
        "attempt 2 nonterminal", "attempt 2 completed success jobs=0"]


@pytest.mark.parametrize("sample,code", [
    (observation("completed", "failure"), 1), (observation("completed", "cancelled"), 1),
    (observation("completed", "skipped"), 1), (observation("completed", ""), 2),
    (observation("completed", "success", headSha="b" * 40), 2),
    (observation("completed", "success", databaseId=8), 2),
    (subprocess.CalledProcessError(1, ["gh"]), 2),
    (subprocess.TimeoutExpired(["gh"], 60), 2),
])
def test_failed_or_unbound_observation_never_passes(observe, sample, code):
    actual, log = observe([sample])
    assert actual == code and len(log) == 1


def test_repeated_pending_reaches_deadline_without_success(observe, capsys):
    code, log = observe([observation(), observation()], deadline=7)
    assert code == 2 and log[-1].endswith("deadline expired")
    assert capsys.readouterr().out.splitlines() == ["attempt 1 in_progress"]


@pytest.mark.parametrize("args", [
    [], ["owner/repo", "7", "short"], ["owner/repo", "bad-id", HEAD], ["owner/repo", "7", HEAD],
])
def test_cli_reports_bad_arguments_and_unusable_log_as_observation_errors(tmp_path, args):
    log = tmp_path / "missing-parent" / "watch.log"
    result = subprocess.run([sys.executable, "-I", t0.__file__, "watch", *args, str(log)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert "usage:" in result.stderr or "observation failed:" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_falls_back_to_stderr_when_writing_the_log_fails(monkeypatch, capsys):
    opened = mock_open()
    opened.return_value.write.side_effect = OSError("write failed")
    monkeypatch.setattr(Path, "open", opened)
    result = SimpleNamespace(stdout=json.dumps(observation("completed", "success", jobs=[])))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    assert t0.main(["watch", "owner/repo", "7", HEAD, "watch.log"]) == 2
    message = capsys.readouterr()
    assert "write failed" in message.err and "success" not in message.out


def test_watch_cli_counts_jobs_once_and_logs_bound_details(monkeypatch, tmp_path, capsys):
    run = observation("completed", "success", attempt=2)
    jobs = [{"name": f"build {i}", "conclusion": "success"} for i in range(7)]
    jobs += [{"name": f"policy {i}", "conclusion": "skipped"} for i in range(5)]
    answers = iter([observation(), run, dict(run, jobs=jobs)])
    calls = []

    def invoke(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=json.dumps(next(answers)))

    monkeypatch.setattr(subprocess, "run", invoke)
    monkeypatch.setattr("time.sleep", lambda _: None)
    log = tmp_path / "watch.log"
    assert t0.main(["watch", "owner/repo", "7", HEAD.upper(), str(log)]) == 0
    assert len(calls) == 3
    assert all("jobs" not in " ".join(c) for c in calls[:-1])
    assert "--attempt" in calls[-1] and calls[-1][calls[-1].index("--attempt") + 1] == "2"
    assert "jobs" in calls[-1][calls[-1].index("--json") + 1].split(",")
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["attempt 1 in_progress", "attempt 2 completed success jobs=12 skipped=5 success=7"]
    details = log.read_text(encoding="utf-8")
    assert "policy 4" in details and "build 6" in details


@pytest.mark.parametrize("changed", [
    {"attempt": 2}, {"attempt": True}, {"headSha": "b" * 40}, {"databaseId": 8},
    {"status": "in_progress"}, {"conclusion": "failure"}, {"jobs": None},
    {"jobs": [{}]}, {"jobs": [{"name": "check", "conclusion": ""}]},
])
def test_inconsistent_terminal_details_cannot_report_success(observe, capsys, changed):
    run = observation("completed", "success")
    code, log = observe([run], terminal={**run, "jobs": [], **changed})
    assert code == 2 and "observation failed" in log[-1]
    assert not capsys.readouterr().out


def test_terminal_job_query_shares_the_deadline(observe, capsys):
    code, log = observe([observation("completed", "success")],
                        terminal=subprocess.TimeoutExpired(["gh"], 10))
    assert code == 2 and log[-1].endswith("deadline expired")
    assert not capsys.readouterr().out
