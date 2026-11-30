#!/usr/bin/env python3
"""
Fail-closed structured memory freshness guard.

Checks key structured memory files under memory/ and blocks when stale.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory_pipeline.memory_layout import resolve_memory_file


# A file written before `now` was sampled can still report an mtime fractionally
# after it, because the system clock and the filesystem timestamp are quantized
# differently. Measured on Windows/NTFS: 166 of 400 writes reported a negative age,
# worst case one microsecond. The bound here is not that measurement but the coarsest
# timestamp granularity a repository could sit on -- FAT and some network filesystems
# quantize mtime to two seconds -- so skew up to that bound is treated as zero age.
#
# The tolerance is deliberately scoped to that one condition: an mtime ahead of now by
# no more than this, which no reading of the data calls stale. A materially future
# mtime means a wrong clock or a tampered timestamp, is a different concern, and still
# blocks. Widening this to "any negative age" would delete the only check that catches
# that, which is the mistake this constant exists to avoid.
_CLOCK_SKEW_TOLERANCE_SECONDS = 2.0
_CLOCK_SKEW_TOLERANCE_DAYS = _CLOCK_SKEW_TOLERANCE_SECONDS / 86400.0


def _age_days(path: Path, now: datetime) -> float:
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return (now - mtime).total_seconds() / 86400.0


def evaluate(project_root: Path, max_age_days: int) -> dict:
    memory_root = project_root / "memory"
    now = datetime.now(timezone.utc)
    checks = []
    failures = []

    for logical_name in ("active_task", "knowledge_base"):
        path = resolve_memory_file(memory_root, logical_name)
        exists = path.exists()
        is_file = path.is_file() if exists else False
        age = None
        future_mtime = False
        clock_skew_tolerated = False
        stale = True
        reason = "missing"
        if exists and not is_file:
            reason = "not_file"
        elif exists:
            raw_age = _age_days(path, now)
            age = round(raw_age, 2)
            future_mtime = raw_age < -_CLOCK_SKEW_TOLERANCE_DAYS
            clock_skew_tolerated = -_CLOCK_SKEW_TOLERANCE_DAYS <= raw_age < 0
            # Decide on the clamped age so tolerated skew cannot make a just-written
            # file look stale at max_age_days=0, where there is otherwise no slack at
            # all. `age` keeps the measured value, including a negative one, so the
            # observation is not lost and the tolerance is visible rather than silent.
            decision_age = round(0.0 if clock_skew_tolerated else raw_age, 2)
            stale = future_mtime or decision_age > max_age_days
            if future_mtime:
                reason = "future_mtime"
            elif stale:
                reason = "stale"
            else:
                reason = None
        check = {
            "logical_name": logical_name,
            "path": str(path),
            "exists": exists,
            "is_file": is_file,
            "age_days": age,
            "max_age_days": max_age_days,
            "future_mtime": future_mtime,
            "clock_skew_tolerated": clock_skew_tolerated,
            "stale": stale,
            "reason": reason,
        }
        checks.append(check)
        if (not exists) or (not is_file) or stale:
            failures.append(check)

    return {
        "ok": len(failures) == 0,
        "project_root": str(project_root),
        "max_age_days": max_age_days,
        "checks": checks,
        "failures": failures,
    }


def _format_human(result: dict) -> str:
    lines = ["[memory_freshness_guard]", f"ok={result['ok']} max_age_days={result['max_age_days']}"]
    for item in result["checks"]:
        lines.append(
            f"{item['logical_name']}: exists={item['exists']} is_file={item['is_file']} stale={item['stale']} "
            f"age_days={item['age_days']} future_mtime={item['future_mtime']} "
            f"clock_skew_tolerated={item['clock_skew_tolerated']} reason={item['reason']} path={item['path']}"
        )
    if result["failures"]:
        lines.append("blocked_reason=structured memory file missing or stale")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check structured memory freshness.")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--max-age-days", type=int, default=30)
    parser.add_argument("--format", choices=("human", "json"), default="human")
    args = parser.parse_args()

    result = evaluate(Path(args.project_root).resolve(), args.max_age_days)
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_human(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
