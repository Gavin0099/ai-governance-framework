import os
import time
from pathlib import Path

from governance_tools.memory_freshness_guard import evaluate


DAY = 24 * 60 * 60


def _write_memory_file(memory_root: Path, name: str) -> Path:
    path = memory_root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("memory\n", encoding="utf-8")
    return path


def _write_required_memory(memory_root: Path) -> tuple[Path, Path]:
    active = _write_memory_file(memory_root, "01_active_task.md")
    knowledge = _write_memory_file(memory_root, "03_knowledge_base.md")
    return active, knowledge


def _check_by_name(result: dict, logical_name: str) -> dict:
    return next(item for item in result["checks"] if item["logical_name"] == logical_name)


def test_fresh_required_memory_files_pass(tmp_path: Path) -> None:
    _write_required_memory(tmp_path / "memory")

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is True
    assert result["failures"] == []
    active = _check_by_name(result, "active_task")
    assert active["exists"] is True
    assert active["is_file"] is True
    assert active["stale"] is False
    assert active["reason"] is None


def test_missing_required_memory_file_blocks(tmp_path: Path) -> None:
    _write_memory_file(tmp_path / "memory", "03_knowledge_base.md")

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is False
    active = _check_by_name(result, "active_task")
    assert active["exists"] is False
    assert active["is_file"] is False
    assert active["stale"] is True
    assert active["reason"] == "missing"
    assert active in result["failures"]


def test_stale_required_memory_file_blocks(tmp_path: Path) -> None:
    active, _knowledge = _write_required_memory(tmp_path / "memory")
    old = time.time() - (40 * DAY)
    os.utime(active, (old, old))

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is False
    active_check = _check_by_name(result, "active_task")
    assert active_check["is_file"] is True
    assert active_check["stale"] is True
    assert active_check["reason"] == "stale"
    assert active_check in result["failures"]


def test_future_required_memory_mtime_blocks(tmp_path: Path) -> None:
    active, _knowledge = _write_required_memory(tmp_path / "memory")
    future = time.time() + (40 * DAY)
    os.utime(active, (future, future))

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is False
    active_check = _check_by_name(result, "active_task")
    assert active_check["is_file"] is True
    assert active_check["future_mtime"] is True
    assert active_check["stale"] is True
    assert active_check["reason"] == "future_mtime"
    assert active_check in result["failures"]


def test_directory_at_required_memory_path_blocks(tmp_path: Path) -> None:
    memory_root = tmp_path / "memory"
    (memory_root / "01_active_task.md").mkdir(parents=True)
    _write_memory_file(memory_root, "03_knowledge_base.md")

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is False
    active_check = _check_by_name(result, "active_task")
    assert active_check["exists"] is True
    assert active_check["is_file"] is False
    assert active_check["stale"] is True
    assert active_check["reason"] == "not_file"
    assert active_check in result["failures"]


def test_zero_max_age_keeps_fresh_file_boundary(tmp_path: Path) -> None:
    _write_required_memory(tmp_path / "memory")

    result = evaluate(tmp_path, max_age_days=0)

    assert result["ok"] is True
    active_check = _check_by_name(result, "active_task")
    assert active_check["reason"] is None


def test_mtime_inside_clock_skew_tolerance_is_not_treated_as_future(tmp_path: Path) -> None:
    """The witnessed flake: an mtime fractionally ahead of `now` is not a stale file.

    Deterministic stand-in for the quantization skew measured on Windows/NTFS, where
    166 of 400 writes reported a negative age. Half a second is far larger than any
    skew observed there and still well inside the tolerance.
    """
    active, _knowledge = _write_required_memory(tmp_path / "memory")
    ahead = time.time() + 0.5
    os.utime(active, (ahead, ahead))

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is True
    active_check = _check_by_name(result, "active_task")
    assert active_check["future_mtime"] is False
    assert active_check["clock_skew_tolerated"] is True
    assert active_check["stale"] is False
    assert active_check["reason"] is None


def test_mtime_inside_tolerance_passes_the_zero_max_age_boundary(tmp_path: Path) -> None:
    """At max_age_days=0 there is no slack, so the clamp has to apply to the decision."""
    active, _knowledge = _write_required_memory(tmp_path / "memory")
    ahead = time.time() + 0.5
    os.utime(active, (ahead, ahead))

    result = evaluate(tmp_path, max_age_days=0)

    assert result["ok"] is True
    active_check = _check_by_name(result, "active_task")
    assert active_check["clock_skew_tolerated"] is True
    assert active_check["reason"] is None


def test_mtime_beyond_clock_skew_tolerance_still_blocks(tmp_path: Path) -> None:
    """The tolerance must not swallow the check it is scoped inside.

    A materially future mtime means a wrong clock or a tampered timestamp. Ten seconds
    is only five times the tolerance, so this also pins the bound rather than merely
    re-testing the existing forty-day case.
    """
    active, _knowledge = _write_required_memory(tmp_path / "memory")
    ahead = time.time() + 10.0
    os.utime(active, (ahead, ahead))

    result = evaluate(tmp_path, max_age_days=30)

    assert result["ok"] is False
    active_check = _check_by_name(result, "active_task")
    assert active_check["future_mtime"] is True
    assert active_check["clock_skew_tolerated"] is False
    assert active_check["stale"] is True
    assert active_check["reason"] == "future_mtime"
    assert active_check in result["failures"]


def test_blocked_future_mtime_still_reports_the_measured_negative_age(tmp_path: Path) -> None:
    """Clamping the decision must not overwrite the measured observation.

    Half a day is beyond the tolerance, so this is the blocked case: the result has to
    carry the real negative age for diagnosis, not the clamped zero used to decide.
    """
    active, _knowledge = _write_required_memory(tmp_path / "memory")
    ahead = time.time() + (0.5 * DAY)
    os.utime(active, (ahead, ahead))

    result = evaluate(tmp_path, max_age_days=30)

    active_check = _check_by_name(result, "active_task")
    assert active_check["future_mtime"] is True
    assert active_check["age_days"] < 0
