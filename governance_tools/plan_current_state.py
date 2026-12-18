"""Read-only PLAN Current State. Run from the framework root. Controller inputs are required for O300 admission."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from governance_tools import t0_delivery_status as t0
from governance_tools.governance_update_reporting import _markdown_table_cells
from governance_tools.orchestrator_status import UNKNOWN, evaluate_many, inspect_inventory, unit_inventory
from governance_tools.plan_freshness import _project_date, check_freshness, parse_header_fields
from governance_tools.state_generator import plan_source_lines
from scripts.plan_summary import build_plan_summary


def _queried_at(now):
    return now.astimezone(timezone.utc).isoformat() if now.utcoffset() is not None else UNKNOWN


def _plan(path, now):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    source = {"sha256": digest, "queried_at": _queried_at(now), "freshness": "ERROR"}
    try:
        summary = build_plan_summary(path, path.parent)
    except UnicodeDecodeError:
        return {}, [], source, "PLAN invalid UTF-8"
    fresh = check_freshness(path, now=now)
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
    # Reuse the signed age so both checks use exactly the same project day.
    if fresh.days_since_update is None:
        return fields, active, source, "invalid PLAN date policy or query time"
    if fresh.days_since_update < 0:
        return fields, active, source, "future PLAN date"
    if fresh.status == "FRESH" and fresh.warnings:
        return fields, active, source, "invalid or missing PLAN metadata"
    source["freshness"] = fresh.status
    return fields, active, source, "" if fresh.status == "FRESH" else f"PLAN {fresh.status}"


FRAMEWORK = "Gavin0099/ai-governance-framework"
WIP_LIMIT = 2


def wip_scope(path):
    """Read the Owner's scope independently of PLAN freshness."""
    error = "missing or invalid WIP scope declaration"
    try:
        raw = path.read_bytes()
        summary = build_plan_summary(path, path.parent)
        if summary["source"]["sha256"] != hashlib.sha256(raw).hexdigest() or path.read_bytes() != raw:
            raise ValueError(error)
        lines, code = plan_source_lines(raw.decode("utf-8"))
        sections = [s for s in summary["section_index"]
                    if s["heading"] == "WIP 條件（Owner 核准，已啟用）"]
        if len(sections) != 1:
            raise ValueError(error)
        section = sections[0]
        declarations = [lines[i - 1] for i in range(section["line"] + 1, section["end_line"] + 1)
                        if i not in code and lines[i - 1].startswith("- 計數範圍：")]
        if len(declarations) != 1:
            raise ValueError(error)
        match = re.fullmatch(r"- 計數範圍：([^；]+)；依據 .+；複查 (\d{4}-\d{2}-\d{2})。", declarations[0])
        if not match:
            raise ValueError(error)
        repos = match.group(1).casefold().split(", ")
        if (any(not re.fullmatch(r"[a-z0-9-]+/[a-z0-9_.-]+", repo) for repo in repos)
                or len(set(repos)) != len(repos)):
            raise ValueError(error)
        return set(repos), date.fromisoformat(match.group(2))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(error) from exc


def _open_prs(runner, repo=FRAMEWORK):
    # One bounded T0 query includes drafts. A saturated page is not a complete count.
    args = ["gh", "pr", "list", "--repo", repo,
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
        prs[n] = pr["head"], f"#{n} {'Draft' if pr['draft'] else 'Open'} {pr['head_short']} CI={ci}"
    return prs


def add_o300_arguments(parser, *, dispatch=True):
    group = parser.add_argument_group("O300 controller observations")
    group.add_argument("--unit", action="append", metavar="ACTIVE_ID[=PACKET]")
    group.add_argument("--consumer", action="append", metavar="OWNER/REPO")
    group.add_argument("--complete-at", help="UTC timestamp attesting complete O300 inventory")
    group.add_argument("--unit-pr", action="append", nargs=3, metavar=("ID", "OWNER/REPO#N", "HEAD"))
    group.add_argument("--owner-park", action="append", nargs=4, metavar=("ID", "DECISION_REF", "REASON", "REVIEW_AT"))
    if dispatch:
        action = group.add_mutually_exclusive_group()
        action.add_argument("--o300-start", metavar="ID")
        action.add_argument("--o300-finish", metavar="ID")
        group.add_argument("--qualified-by", help="Controller's original eligibility evidence reference")


def o300_request(args):
    request = O300(
        units=tuple(args.unit or ()), consumers=tuple(args.consumer or ()), complete_at=args.complete_at,
        links=tuple(args.unit_pr or ()), parked=tuple(args.owner_park or ()),
        start=getattr(args, "o300_start", None), finish=getattr(args, "o300_finish", None),
        qualified_by=getattr(args, "qualified_by", None),
    )
    return request if request != O300() else None


def _known(value):
    return isinstance(value, str) and value.strip().upper() not in {"", UNKNOWN}


@dataclass(frozen=True)
class O300:
    """One trusted controller invocation. No persisted capacity or authorization."""
    units: tuple = ()
    consumers: tuple = ()
    complete_at: str | None = None
    links: tuple = ()
    parked: tuple = ()
    start: str | None = None
    finish: str | None = None
    qualified_by: str | None = None

    def _active(self, now):
        expected = unit_inventory(dict.fromkeys(self.units))
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", key)
               or not _known(key) for key in expected):
            raise ValueError("invalid active ID")
        parked = set()
        for key, ref, reason, review in self.parked:
            if key not in expected or key in parked or not _known(ref) or not _known(reason):
                raise ValueError("missing or conflicting Owner decision")
            if not now < datetime.fromisoformat(review) <= now + timedelta(days=30):
                raise ValueError("Owner parking review due or outside review window")
            parked.add(key)
        return expected, parked

    def _count(self, now, runner, plan, expected, parked, repos):
        if not self.complete_at or not timedelta(0) <= now - datetime.fromisoformat(
                self.complete_at) <= timedelta(minutes=5):
            raise ValueError("missing or stale complete inventory")
        _, sprint, source, problem = _plan(plan, now)
        if problem or source["freshness"] != "FRESH":
            raise ValueError(problem or "PLAN freshness unknown")
        if any(row.split(" ", 1)[0] not in expected for row in sprint):
            raise ValueError("unreconciled active sprint item")
        for key, status, _ in inspect_inventory(expected):
            # Packetless candidates still count. Even a completed worker can
            # be waiting for CI, review or Owner acceptance.
            if expected[key] is not None and status == UNKNOWN:
                raise ValueError("invalid Task Packet or Run State")
        # --consumer names the declared repositories other than the Framework.
        if self.consumers and {repo.casefold() for repo in self.consumers} != repos - {FRAMEWORK.casefold()}:
            raise ValueError("consumer list conflicts with declared WIP scope")
        prs = {}
        # Exactly the Owner-declared repositories, Framework first when declared.
        for repo in [FRAMEWORK] * (FRAMEWORK.casefold() in repos) + sorted(repos - {FRAMEWORK.casefold()}):
            for number, (head, _) in _open_prs(runner, repo).items():
                prs[f"{repo.casefold()}#{number}"] = head
        # Repeated session observations are idempotent. The same approved
        # candidate can have one exact publication per repository.
        linked = {}
        for key, pr, head in self.links:
            pr = pr.casefold()
            repo = pr.partition("#")[0]
            if (key not in expected or not _known(head) or prs.get(pr) != head
                    or linked.setdefault((key, repo), pr) != pr):
                raise ValueError("conflicting or stale candidate/PR link")
        for pr in linked.values():
            if prs.pop(pr, None) is None:
                raise ValueError("PR assigned to multiple candidates")
        # Unclassified PRs count individually, including identical heads.
        return len(expected.keys() - parked) + len(prs)

    def observe(self, *, now=None, runner=None, plan=None):
        now = now or datetime.now(timezone.utc)
        result = {"global": UNKNOWN, "limit": WIP_LIMIT, "reason": ""}
        try:
            plan = plan or Path(__file__).resolve().parents[1] / "PLAN.md"
            repos, review = wip_scope(plan)
            # The review date is a project calendar day, like the PLAN date.
            result.update(scope=sorted(repos), scope_review_due=_project_date(plan, now) > review)
            expected, parked = self._active(now)
            count = self._count(now, runner or t0._runner, plan, expected, parked, repos)
            result["global"] = count
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError,
                KeyError, RecursionError, OverflowError) as exc:
            result["reason"] = str(exc) if type(exc) is ValueError else type(exc).__name__
        return result

    def admit(self, task_id, packet, *, now=None, runner=None, plan=None):
        now = now or datetime.now(timezone.utc)
        result = self.observe(now=now, runner=runner, plan=plan)
        result["allowed"] = False
        try:
            # An unrelated missing source (including an overdue parking
            # decision) must not spread to a separately identified finish.
            expected = unit_inventory(dict.fromkeys(self.units))
            parked = {row[0] for row in self.parked}
            if not _known(self.qualified_by) or not _known(task_id):
                result["decision"] = "missing original eligibility"
            elif self.finish == task_id and self.start is None:
                # Only the exact approved active packet can drain at capacity
                # or during an outage. A label or a matching ID alone cannot.
                path = expected.get(task_id)
                if path and task_id not in parked and Path(path).resolve(strict=True) == packet:
                    result.update(allowed=True, decision="finish")
                else:
                    result["decision"] = "not the active packet"
            elif self.start == task_id and self.finish is None and task_id not in expected:
                if result["global"] != UNKNOWN and result["global"] < WIP_LIMIT:
                    result.update(allowed=True, decision="start")
                else:
                    result["decision"] = "no confirmed capacity"
            else:
                result["decision"] = "action or candidate mismatch"
        except (ValueError, TypeError, OSError, RuntimeError, OverflowError, IndexError):
            result["decision"] = "invalid active inventory"
        return result


def build_state(path, packets=(), *, now=None, runner=None):
    now = now or datetime.now(timezone.utc)
    try:
        fields, active, source, problem = _plan(path, now)
    except (OSError, ValueError) as exc:
        fields, active, problem = {}, [], f"PLAN {type(exc).__name__}"
        source = {"sha256": UNKNOWN, "queried_at": _queried_at(now), "freshness": "ERROR"}

    problems = [problem] if problem else []
    try:
        prs = _open_prs(runner or t0._runner)
        count = len(prs)
        active = [text for _, text in prs.values()] + active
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
    add_o300_arguments(parser, dispatch=False)
    args = parser.parse_args(argv)
    request = o300_request(args)
    if request:
        if args.task_packet:
            parser.error("use --unit ID=PACKET for O300 active work")
        state = {"wip": request.observe(plan=Path("PLAN.md"))}
    else:
        state = build_state(Path("PLAN.md"), args.task_packet)
    print(json.dumps(state, ensure_ascii=False) if args.format == "json" else format_human(state))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
