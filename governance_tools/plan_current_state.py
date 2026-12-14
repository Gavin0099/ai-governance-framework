"""Read-only PLAN Current State. Run from the framework root. No admission decision."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from governance_tools import t0_delivery_status as t0
from governance_tools.governance_update_reporting import _markdown_table_cells
from governance_tools.orchestrator_status import UNKNOWN, evaluate_many
from governance_tools.plan_freshness import check_freshness, parse_header_fields
from governance_tools.state_generator import plan_source_lines
from scripts.plan_summary import build_plan_summary


def _plan(path, now):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    source = {"sha256": digest, "queried_at": now.isoformat(), "freshness": "ERROR"}
    try:
        summary = build_plan_summary(path, path.parent)
    except UnicodeDecodeError:
        return {}, [], source, "PLAN invalid UTF-8"
    fresh = check_freshness(path, today=now.date())
    if summary["source"]["sha256"] != digest or path.read_bytes() != raw:
        return {}, [], source, "PLAN changed during query"

    lines, code = plan_source_lines(raw.decode("utf-8"))

    def section(name):
        matches = [s for s in summary["section_index"] if s["heading"] == name]
        if len(matches) != 1:
            return []
        s = matches[0]
        return [lines[i - 1] for i in range(s["line"] + 1, s["end_line"] + 1) if i not in code]

    fields = {}
    indexes = [s["line"] for s in summary["section_index"]
               if s["kind"] == "markdown" and s["heading"] == "Current Capability"]
    source["capability_ref"] = f"PLAN.md:{indexes[0]}" if len(indexes) == 1 else UNKNOWN
    canonical = section("Canonical Planning Surface")
    for line in canonical:
        cells = _markdown_table_cells(line)
        if len(cells) == 2 and cells[0] in ("北極星", "優先序", "模式", "下一步", "權限"):
            key, value = cells
            if key in fields or not value or len(value) > 120:
                return {}, [], source, "invalid Current State row"
            fields[key] = value
    limits = [line[2:] for line in section("M6 驗收與成本") if line.startswith("- Batch 2 ")]
    if len(fields) != 5 or len(limits) != 1 or len(limits[0]) > 160:
        return {}, [], source, "incomplete PLAN Current State or restrictions"
    fields["權限"] += " " + limits[0]
    active = [t["name"].splitlines()[0][:72] for t in summary["open_items"]
              if t["status"] == "in_progress" and " / Current Sprint" in t["section"]]
    header = parse_header_fields("\n".join(canonical))
    if (fresh.last_updated is None or fresh.last_updated.isoformat() != header.get("最後更新")
            or fresh.policy != header.get("Freshness") or fresh.owner != header.get("Owner")):
        return fields, active, source, "missing or conflicting PLAN header"
    if fresh.last_updated > now.date():
        return fields, active, source, "future PLAN date"
    if fresh.status == "FRESH" and fresh.warnings:
        return fields, active, source, "invalid or missing PLAN metadata"
    source["freshness"] = fresh.status
    return fields, active, source, "" if fresh.status == "FRESH" else f"PLAN {fresh.status}"


def _open_prs(runner):
    # One bounded T0 query includes drafts. A saturated page is not a complete count.
    args = ["gh", "pr", "list", "--repo", "Gavin0099/ai-governance-framework",
            "--state", "open", "--limit", "101", "--json",
            "number,state,isDraft,headRefOid,statusCheckRollup"]
    data = json.loads(runner(args, timeout=15))
    if not isinstance(data, list) or len(data) >= 101:
        raise ValueError("incomplete PR list")
    prs = {}
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("invalid PR")
        pr = t0._pr(row)
        n = pr["number"]
        if (type(n) is not int or n <= 0 or n in prs or pr["state"] != "OPEN"
                or not isinstance(pr["draft"], bool) or not isinstance(pr["head"], str)
                or not re.fullmatch("[0-9a-f]{40}", pr["head"])):
            raise ValueError("incomplete or duplicate PR")
        # Report observations only. No readiness verdict from the rollup.
        ci = ",".join(f"{k}:{v}" for k, v in sorted(pr["checks"].items())
                      if re.fullmatch("[A-Z_]+", k)) or UNKNOWN
        if len(ci) > 48:
            ci = "mixed"
        prs[n] = f"#{n} {'Draft' if pr['draft'] else 'Open'} {pr['head_short']} CI={ci}"
    return prs


def build_state(path, packets=(), *, now=None, runner=None):
    now = now or datetime.now(timezone.utc)
    try:
        fields, active, source, problem = _plan(path, now)
    except (OSError, ValueError) as exc:
        fields, active, problem = {}, [], f"PLAN {type(exc).__name__}"
        source = {"sha256": UNKNOWN, "queried_at": now.isoformat(), "freshness": "ERROR"}

    problems = [problem] if problem else []
    try:
        prs = _open_prs(runner or t0._runner)
        count = len(prs)
        active = list(prs.values()) + active
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as exc:
        count = UNKNOWN
        detail = type(exc).__name__
        if isinstance(exc, subprocess.CalledProcessError):
            detail += f" exit={exc.returncode}"
        elif type(exc) is ValueError:
            detail = str(exc)
        problems.append(f"GitHub {detail}")
    for row in evaluate_many(dict.fromkeys(packets))["packets"]:
        if "error" in row:
            problems.append("Task Packet / Run State invalid")
        elif row["status"] != "COMPLETED":
            active.append(f"{row['task_id'][:32]} {row['status']}")

    if problems:
        action = "先重核異常來源，不推定名額或放行。"
    elif count:
        action = "先核對現有 PR。" + fields["下一步"]
    else:
        action = "先核對未開 PR 的候選與授權。" + fields["下一步"]
    # PLAN includes other repositories and unpublished candidates. Do not sum
    # overlapping sprint, packet and GitHub observations or infer free capacity.
    reason = " / ".join(dict.fromkeys(problems)) or "跨庫及未開 PR 候選未完整去重"
    return {
        "north_star": fields.get("北極星", UNKNOWN),
        "priority": fields.get("優先序", UNKNOWN),
        "mode": fields.get("模式", UNKNOWN),
        "active_work": active[:4] + ([f"+{len(active) - 4}"] if len(active) > 4 else []),
        "wip": {"global": UNKNOWN, "open_prs": count, "reason": reason},
        "next_action": action,
        "restrictions": fields.get("權限", UNKNOWN),
        "source": source,
    }


def format_human(state):
    lines = ["Current State"]
    for key, value in state.items():
        if isinstance(value, list):
            value = " / ".join(value) or UNKNOWN
        if isinstance(value, dict):
            value = " ".join(f"{k}={v}" for k, v in value.items())
        label = "WIP" if key == "wip" else key.replace("_", " ").title()
        lines.append(f"{label}: {value}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("human", "json"), default="human")
    parser.add_argument("--task-packet", action="append", type=Path, default=[],
                        help="Include a known packet and linked Run State (repeatable)")
    args = parser.parse_args(argv)
    state = build_state(Path("PLAN.md"), args.task_packet)
    print(json.dumps(state, ensure_ascii=False) if args.format == "json" else format_human(state))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
