import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from governance_tools import memory_freshness_guard
from governance_tools.memory_freshness_guard import evaluate


DAY = 24 * 60 * 60
FIXED_MTIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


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


def _evaluate_with_active_mtime_ahead(
    tmp_path: Path, skew: timedelta, max_age_days: int
) -> dict:
    active, knowledge = _write_required_memory(tmp_path / "memory")
    # Keep on-disk mtimes on even seconds and vary the clock at microsecond precision.
    now = FIXED_MTIME - skew
    active_mtime = FIXED_MTIME.timestamp()
    knowledge_mtime = now.timestamp() // 2 * 2
    os.utime(active, (active_mtime, active_mtime))
    os.utime(knowledge, (knowledge_mtime, knowledge_mtime))
    with patch.object(memory_freshness_guard, "datetime", wraps=datetime) as clock:
        clock.now.return_value = now
        return evaluate(tmp_path, max_age_days)


def test_microsecond_future_mtime_passes(tmp_path: Path) -> None:
    result = _evaluate_with_active_mtime_ahead(tmp_path, timedelta(microseconds=1), max_age_days=30)

    assert result["ok"] is True
    active_check = _check_by_name(result, "active_task")
    assert active_check["future_mtime"] is False
    assert active_check["stale"] is False
    assert active_check["reason"] is None
    assert active_check["clock_skew_tolerated"] is True


def test_guard_and_delivery_use_identical_physical_limits(tmp_path: Path) -> None:
    for days, limit in [(30, timedelta(days=30)), (0, timedelta(seconds=2))]:
        for offset_us, expected in [(0, None), (1, "stale_source")]:
            directory = tmp_path / f"{days}-{offset_us}"
            elapsed = limit + timedelta(microseconds=offset_us)
            result = _evaluate_with_active_mtime_ahead(directory, -elapsed, days)
            active = _check_by_name(result, "active_task")
            path = Path(active["path"])
            assert memory_freshness_guard.file_age_rejection(path, FIXED_MTIME + elapsed, days) == expected
            assert active["stale"] is (expected is not None)


def test_two_second_future_mtime_passes_at_zero_max_age(tmp_path: Path) -> None:
    result = _evaluate_with_active_mtime_ahead(tmp_path, timedelta(seconds=2), max_age_days=0)

    assert result["ok"] is True
    active_check = _check_by_name(result, "active_task")
    assert active_check["age_days"] == 0.0
    assert active_check["reason"] is None
    assert active_check["clock_skew_tolerated"] is True


def test_future_mtime_one_microsecond_beyond_two_seconds_blocks(tmp_path: Path) -> None:
    result = _evaluate_with_active_mtime_ahead(
        tmp_path, timedelta(seconds=2, microseconds=1), max_age_days=30
    )

    assert result["ok"] is False
    active_check = _check_by_name(result, "active_task")
    assert active_check["future_mtime"] is True
    assert active_check["stale"] is True
    assert active_check["reason"] == "future_mtime"
    assert active_check in result["failures"]
    assert active_check["clock_skew_tolerated"] is False


def test_blocked_future_mtime_reports_rounded_negative_age(tmp_path: Path) -> None:
    result = _evaluate_with_active_mtime_ahead(
        tmp_path, timedelta(hours=12, minutes=3), max_age_days=30
    )

    active_check = _check_by_name(result, "active_task")
    assert active_check["future_mtime"] is True
    assert active_check["age_days"] == -0.5
