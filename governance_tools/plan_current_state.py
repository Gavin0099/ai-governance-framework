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
from urllib.parse import quote

from governance_tools import t0_delivery_status as t0
from governance_tools import passive_maintenance
from governance_tools.governance_update_reporting import _markdown_table_cells
from governance_tools.orchestrator_status import UNKNOWN, evaluate_many, inspect_inventory, unit_inventory, reconcile_report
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
DUAL_ACTIVE_LIMIT = 4
DUAL_READY_LIMIT = 4
DUAL_TOTAL_LIMIT = 8
# Default-old includes the historical Ready shadow in its byte-level contract.
_OLD_SHADOW_LIMITS = (WIP_LIMIT, 4, 6)


def _queue_limits(mode):
    return ((DUAL_ACTIVE_LIMIT, DUAL_READY_LIMIT, DUAL_TOTAL_LIMIT)
            if mode == "dual" else _OLD_SHADOW_LIMITS)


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


def wip_mode(path):
    """Only the single Owner declaration in PLAN can enable the dual queue."""
    error = "missing or invalid dual queue source"
    try:
        raw = path.read_bytes()
        summary = build_plan_summary(path, path.parent)
        if summary["source"]["sha256"] != hashlib.sha256(raw).hexdigest() or path.read_bytes() != raw:
            raise ValueError(error)
        lines, code = plan_source_lines(raw.decode("utf-8"))
        sections = [s for s in summary["section_index"] if s["heading"] == "WIP 條件（Owner 核准，已啟用）"]
        if len(sections) != 1:
            raise ValueError(error)
        section = sections[0]
        declarations = [(i, lines[i - 1]) for i in range(section["line"] + 1, section["end_line"] + 1)
                        if i not in code and re.match(r"\s*(?:[-*+]\s*)?雙佇列", lines[i - 1])]
        if not declarations:
            return "old", f"PLAN.md:{section['line']} no dual queue declaration (default-old)"
        if len(declarations) != 1:
            raise ValueError("duplicate dual queue declaration")
        number, line = declarations[0]
        match = re.fullmatch(r"- 雙佇列：(啟用|停用)；依據 (\d{4}-\d{2}-\d{2}) Owner 裁決。", line)
        if not match:
            raise ValueError("invalid dual queue declaration")
        date.fromisoformat(match[2])
        return ("dual" if match[1] == "啟用" else "old"), f"PLAN.md:{number} {line[2:]}"
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(str(exc) if type(exc) is ValueError else error) from exc


def mission_grant_mode(path):
    """AUTO-02b's Owner switch. Source errors never establish enablement.

    OSError/UnicodeError mean the source could not be read consistently;
    ValueError is reserved for an observed, invalid/ambiguous declaration.
    """
    try:
        raw = path.read_bytes()
        summary = build_plan_summary(path, path.parent)
        if summary["source"]["sha256"] != hashlib.sha256(raw).hexdigest() or path.read_bytes() != raw:
            raise OSError("PLAN changed during grant mode query")
        lines, code = plan_source_lines(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as error:
        raise OSError(f"cannot read consistent Mission grant mode source: {error}") from error
    declarations = [(i, line) for i, line in enumerate(lines, 1)
                    if i not in code and re.match(r"\s*(?:[-*+]\s*)?[`*_]*Mission grant", line, re.IGNORECASE)]
    if not declarations:
        return "old", "PLAN.md no Mission grant declaration (default-old)"
    if len(declarations) != 1:
        raise ValueError("duplicate Mission grant declaration")
    number, line = declarations[0]
    sections = [s for s in summary["section_index"] if s["heading"] == "WIP 條件（Owner 核准，已啟用）"]
    if len(sections) != 1 or not sections[0]["line"] < number <= sections[0]["end_line"]:
        raise ValueError("Mission grant declaration requires one unambiguous WIP section")
    match = re.fullmatch(r"- Mission grant：(啟用|停用)；依據 (\d{4}-\d{2}-\d{2}) Owner 裁決。", line)
    if not match:
        raise ValueError("invalid Mission grant declaration")
    date.fromisoformat(match[2])
    return ("enabled" if match[1] == "啟用" else "old"), f"PLAN.md:{number} {line[2:]}"


def maintenance_mode(path):
    """AUTO-03a is default-off; an invalid declaration never releases capacity."""
    try:
        raw = path.read_bytes()
        summary = build_plan_summary(path, path.parent)
        if summary["source"]["sha256"] != hashlib.sha256(raw).hexdigest() or path.read_bytes() != raw:
            raise ValueError("PLAN changed during maintenance mode query")
        lines, code = plan_source_lines(raw.decode("utf-8"))
        sections = [s for s in summary["section_index"] if s["heading"] == "WIP 條件（Owner 核准，已啟用）"]
        if len(sections) != 1:
            raise ValueError("missing or invalid maintenance mode source")
        section = sections[0]
        declarations = [(i, lines[i - 1]) for i in range(section["line"] + 1, section["end_line"] + 1)
                        if i not in code and re.match(r"\s*(?:[-*+]\s*)?被動維護", lines[i - 1])]
        if not declarations:
            return "off", 1, f"PLAN.md:{section['line']} no maintenance declaration (default-old; shadow cap candidate=1)"
        if len(declarations) != 1:
            raise ValueError("duplicate maintenance declaration")
        number, line = declarations[0]
        match = re.fullmatch(r"- 被動維護：(啟用|停用)；上限 ([1-9][0-9]*)；依據 (\d{4}-\d{2}-\d{2}) Owner 裁決。", line)
        if not match:
            raise ValueError("invalid maintenance declaration")
        date.fromisoformat(match[3])
        return ("on" if match[1] == "啟用" else "off"), int(match[2]), f"PLAN.md:{number} {line[2:]}"
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(str(exc) if type(exc) is ValueError else "invalid maintenance mode source") from exc


def _waiting_enabled(path, raw):
    error = "invalid waiting decision source"
    try:
        summary = build_plan_summary(path, path.parent)
        if summary["source"]["sha256"] != hashlib.sha256(raw).hexdigest() or path.read_bytes() != raw:
            raise ValueError("PLAN changed during waiting decision query")
        lines, code = plan_source_lines(raw.decode("utf-8"))
        sections = [s for s in summary["section_index"]
                    if s["heading"] == "WIP 條件（Owner 核准，已啟用）"]
        if len(sections) != 1:
            raise ValueError(error)
        section = sections[0]
        declarations = [lines[i - 1] for i in range(section["line"] + 1, section["end_line"] + 1)
                        if i not in code and re.match(r"\s*(?:[-*+]\s*)?[\x60*_]*等待裁決分類", lines[i - 1])]
        if not declarations:
            return False
        if len(declarations) != 1:
            raise ValueError("duplicate waiting decision declaration")
        match = re.fullmatch(r"- 等待裁決分類：(啟用|停用)；依據 (\d{4}-\d{2}-\d{2}) Owner 裁決。", declarations[0])
        if not match:
            raise ValueError("invalid waiting decision declaration")
        date.fromisoformat(match[2])
        return match[1] == "啟用"
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(str(exc) if type(exc) is ValueError else error) from exc


def _checks_pass(required, head, repo, runner, number, *, merge=False):
    """Use GitHub's complete exact-commit rollup, without collapsing workflows."""
    if not required:
        return False
    owner, name = repo.split("/")
    query = """query($owner: String!, $name: String!, $head: String!,
                     $number: Int!, $cursor: String, $merge: Boolean!) {
      repository(owner: $owner, name: $name) {
        object(expression: $head) { ... on Commit {
          oid
          statusCheckRollup { contexts(first: 100, after: $cursor) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on CheckRun {
                id name status conclusion
                isRequired(pullRequestNumber: $number) @skip(if: $merge)
                checkSuite { app { databaseId } }
              }
              ... on StatusContext {
                id context state
                isRequired(pullRequestNumber: $number) @skip(if: $merge)
              }
            }
          } }
        } }
      }
    }"""
    contexts, identities, cursors = [], set(), set()
    cursor = total = None
    while True:
        args = ["gh", "api", "graphql", "-f", f"query={query}",
                "-f", f"owner={owner}", "-f", f"name={name}",
                "-F", f"number={number}", "-F", f"merge={str(merge).lower()}"]
        if cursor is not None:
            args += ["-f", f"cursor={cursor}"]
        args += ["-f", f"head={head}"]
        data = json.loads(runner(args, timeout=15))
        if data.get("errors"):
            raise ValueError("rollup query failed")
        commit = data["data"]["repository"]["object"]
        if commit["oid"] != head:
            raise ValueError("rollup commit mismatch")
        connection = commit["statusCheckRollup"]["contexts"]
        count, nodes, page = connection["totalCount"], connection["nodes"], connection["pageInfo"]
        if (type(count) is not int or count < 0 or not isinstance(nodes, list)
                or (total is not None and count != total)
                or type(page["hasNextPage"]) is not bool):
            raise ValueError("invalid or changing rollup pagination")
        total = count
        for node in nodes:
            identity = node["id"]
            kind = node["__typename"]
            context_name = node["name" if kind == "CheckRun" else "context"]
            if (not isinstance(identity, str) or not identity or identity in identities
                    or kind not in ("CheckRun", "StatusContext")
                    or not isinstance(context_name, str) or not context_name
                    or (not merge and type(node["isRequired"]) is not bool)):
                raise ValueError("invalid or duplicate rollup context")
            identities.add(identity)
        contexts.extend(nodes)
        if len(contexts) > total:
            raise ValueError("rollup count mismatch")
        if not page["hasNextPage"]:
            if len(contexts) != total:
                raise ValueError("incomplete rollup")
            break
        cursor = page["endCursor"]
        if not nodes or not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise ValueError("incomplete rollup pagination")
        cursors.add(cursor)

    def context_name(node):
        return node["name" if node["__typename"] == "CheckRun" else "context"].casefold()

    def passes(node):
        if node["__typename"] == "CheckRun":
            return node["status"] == "COMPLETED" and node["conclusion"] in ("SUCCESS", "SKIPPED", "NEUTRAL")
        return node["state"] == "SUCCESS"

    if not merge:
        # Ready only uses required contexts; every one must pass independently
        # of the requirements collected from branch protection and rulesets.
        contexts = [node for node in contexts if node["isRequired"]]
        if not all(passes(node) for node in contexts):
            return False
    # Merge keeps the complete-rollup fallback, without using isRequired.
    # Preserve each required app identity: statuses cannot prove app binding.
    for name, app in required:
        selected = [node for node in contexts if context_name(node) == name.casefold()
                    and (app in (None, -1) or (node["__typename"] == "CheckRun"
                         and (node["checkSuite"]["app"] or {}).get("databaseId") == app))]
        if not selected or not all(passes(node) for node in selected):
            return False
    return True


def _required_checks(row, repo, runner, required_cache):
    base = row.get("baseRefName")
    cache_key = (repo, base) if isinstance(base, str) else (repo, None)
    if cache_key not in required_cache:
        required = set()
        succeeded = 0
        branch = quote(base, safe='') if isinstance(base, str) and base else None
        for source in ("protection", "rules"):
            try:
                if not branch:
                    raise ValueError("missing base")
                endpoint = (f"repos/{repo}/branches/{branch}/protection/required_status_checks"
                            if source == "protection" else f"repos/{repo}/rules/branches/{branch}?per_page=100")
                data = json.loads(runner(["gh", "api", endpoint], timeout=15))
                if source == "protection":
                    checks = data.get("checks")
                    entries = checks if checks is not None else [{"context": c} for c in data["contexts"]]
                else:
                    # The rules list is paginated with no total count:
                    # a full page may hide a required rule on the next
                    # page, so the set is unverifiable.
                    if not isinstance(data, list) or len(data) >= 100:
                        raise ValueError("invalid or possibly truncated rules")
                    entries = [entry for rule in data if rule["type"] == "required_status_checks"
                               for entry in rule["parameters"]["required_status_checks"]]
                if not isinstance(entries, list):
                    raise ValueError("invalid required checks")
                parsed = set()
                for entry in entries:
                    name = entry["context"]
                    app = entry.get("app_id" if source == "protection" else "integration_id")
                    if not isinstance(name, str) or not name or (app is not None and type(app) is not int):
                        raise ValueError("invalid required check")
                    parsed.add((name, app))
                required.update(parsed)
                succeeded += 1
            except Exception:
                pass
        # Both sources must be read: a requirement from an unread
        # source is unknown, so the set is unverifiable.
        required_cache[cache_key] = required if succeeded == 2 else None
    return required_cache[cache_key]


def _check_status(required, head, repo, runner, number):
    if not required:
        return False
    try:
        return _checks_pass(required, head, repo, runner, number)
    except Exception:
        return None


def _publication_entry(key, head, ref, kind):
    match = re.fullmatch(r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)", key)
    url = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)", ref)
    if not match or not url or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError(f"malformed {kind} entry")
    if url[1].casefold() != match[1].casefold() or url[2] != match[2]:
        if kind == "ready":
            raise ValueError("malformed ready entry")
        return key.casefold(), match[1].casefold(), None
    return key.casefold(), match[1].casefold(), url[3]


def _live_publication(repo, number, runner, *, next_merge=False):
    fields = "number,state,isDraft,headRefOid,baseRefName"
    if next_merge:
        fields += ",mergeable,baseRefOid"
    row = json.loads(runner(["gh", "pr", "view", number, "--repo", repo, "--json", fields], timeout=15))
    if not isinstance(row, dict) or row.get("number") != int(number) or row.get("state") != "OPEN" or not isinstance(row.get("isDraft"), bool):
        raise ValueError("invalid PR view response")
    return row


def _issue_comment(repo, comment_id, runner):
    comment = json.loads(runner(["gh", "api", f"repos/{repo}/issues/comments/{comment_id}"], timeout=15))
    if not isinstance(comment, dict) or not isinstance(comment.get("body"), str) or not isinstance(comment.get("issue_url"), str):
        raise ValueError("invalid comment response")
    return comment


def _comment_line_matches(body, marker, value):
    literal = re.escape(value)
    pattern = marker + r" (?:`" + literal + r"`|" + literal + r")\.?"
    return [bool(re.fullmatch(pattern, re.sub(r"^(\*\*|__)(.*)\1$", r"\2", line.strip()).strip()))
            for line in body.splitlines()]


def _has_comment_line(body, marker, value):
    return any(_comment_line_matches(body, marker, value))


def _waiting_blocker(key, head, comment_id, ref, listed, runner, required_cache):
    repo, _, number = key.partition("#")
    row = _live_publication(repo, number, runner)
    # _count already bound the link HEAD to the list HEAD.
    if row.get("headRefOid") != head or listed.get("headRefOid") != head:
        return "HEAD changed between observations"
    if row["isDraft"]:
        return "draft"
    required = _required_checks(row, repo, runner, required_cache)
    passing = _check_status(required, head, repo, runner, number)
    if required is None or passing is None:
        raise ValueError("waiting required checks unverifiable")
    if not passing:
        return "checks missing or not passing"
    comment = _issue_comment(repo, comment_id, runner)
    if comment["issue_url"].casefold() != f"https://api.github.com/repos/{repo}/issues/{number}":
        return "request belongs to another PR"
    marked = _comment_line_matches(comment["body"], "DECISION NEEDED for HEAD", head)
    if not any(marked):
        return "request does not identify HEAD"
    # Whether the text really gives options and impact is the Controller's attestation.
    if not any(not marker and re.search(r"\w", line)
               for marker, line in zip(marked, comment["body"].splitlines())):
        return "request states no options or impact"
    created = comment.get("created_at")
    if not isinstance(created, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", created):
        raise ValueError("waiting request creation time unverifiable")
    # REST's since filter is exclusive. Include answers in the request's second.
    since = (datetime.fromisoformat(created) - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    endpoint = f"repos/{repo}/issues/{number}/comments?since={since}&per_page=100"
    comments = json.loads(runner(["gh", "api", endpoint], timeout=15))
    if (not isinstance(comments, list) or len(comments) >= 100
            or any(not isinstance(item, dict) or not isinstance(item.get("body"), str) for item in comments)):
        raise ValueError("waiting comment page invalid or possibly truncated")
    if any(_has_comment_line(item["body"], "DECISION ANSWERED for", ref) for item in comments):
        return "decision answered"
    return ""


def _refresh_merge(repo, number, row, required, runner):
    """Refresh only the next merge candidate, under the existing merge contract."""
    if row.get("mergeable") != "MERGEABLE":
        raise ValueError("mergeability not confirmed")
    head, base = row.get("headRefOid"), row.get("baseRefOid")
    if not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("missing merge-time base")
    comparison = json.loads(runner(["gh", "api", f"repos/{repo}/compare/{base}...{head}"], timeout=15))
    contains_base = (comparison["base_commit"]["sha"] == base
                     and comparison["merge_base_commit"]["sha"] == base
                     and comparison["status"] in ("ahead", "identical"))
    if not contains_base:
        ref = json.loads(runner(["gh", "api", f"repos/{repo}/git/ref/pull/{number}/merge"], timeout=15))
        tested = ref["object"]["sha"]
        if not isinstance(tested, str) or not re.fullmatch(r"[a-f0-9]{40}", tested):
            raise ValueError("missing tested merge commit")
        commit = json.loads(runner(["gh", "api", f"repos/{repo}/git/commits/{tested}"], timeout=15))
        if (commit["sha"] != tested or [parent["sha"] for parent in commit["parents"]] != [base, head]
                or not _checks_pass(required, tested, repo, runner, number, merge=True)):
            raise ValueError("merge candidate lacks current-base checks")
    refreshed = json.loads(runner(["gh", "pr", "view", number, "--repo", repo, "--json",
                                   "number,state,headRefOid,baseRefOid"], timeout=15))
    if (refreshed.get("number") != int(number) or refreshed.get("state") != "OPEN"
            or refreshed.get("headRefOid") != head or refreshed.get("baseRefOid") != base):
        raise ValueError("merge candidate changed during refresh")


def _open_prs(runner, repo=FRAMEWORK, observations=None):
    # One bounded T0 query includes drafts. A saturated page is not a complete count.
    args = ["gh", "pr", "list", "--repo", repo,
            "--state", "open", "--limit", "101", "--json",
            "number,state,isDraft,headRefOid,statusCheckRollup,author,headRefName,baseRefName"]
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
        if observations is not None:
            observations[n] = row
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
    group.add_argument("--ready", action="append", nargs=3, metavar=("OWNER/REPO#N", "HEAD", "REVIEW_REF"))
    group.add_argument("--waiting", action="append", nargs=3, metavar=("OWNER/REPO#N", "HEAD", "REQUEST_REF"))
    group.add_argument("--next-merge", metavar="OWNER/REPO#N", help="Refresh current-base integration for only this Ready candidate")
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
        ready=tuple(getattr(args, "ready", None) or ()),
        waiting=tuple(getattr(args, "waiting", None) or ()),
        next_merge=getattr(args, "next_merge", None),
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
    ready: tuple = ()
    parked: tuple = ()
    start: str | None = None
    finish: str | None = None
    qualified_by: str | None = None
    next_merge: str | None = None
    waiting: tuple = ()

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

    def _count(self, now, runner, plan, expected, parked, repos, observations=None):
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
            rows = {}
            for number, (head, _) in _open_prs(runner, repo, rows).items():
                key = f"{repo.casefold()}#{number}"
                prs[key] = head
                if observations is not None:
                    observations[key] = rows[number]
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

    def _shadow(self, count, observations, repos, parked, runner, expected, maintenance_exempt=(),
                *, mode="old", waiting_enabled=False):
        active_limit, ready_limit, total_limit = _queue_limits(mode)
        result = {"active": UNKNOWN, "ready": UNKNOWN, "ready_limit": ready_limit,
                  "total_limit": total_limit, "start_allowed": False, "ready_prs": [],
                  "not_ready": {}, "reason": "",
                  "verified": ["head", "draft", "required_checks", "review_binding", "scope"],
                  "controller_attested": ["authorization_scope", "implementation_complete", "side_effects_known", "receipts", "only_owner_merge_remaining"]}
        try:
            candidates = {}
            for key, head, ref in self.ready:
                key, repo, comment_id = _publication_entry(key, head, ref, "ready")
                if key in candidates or repo not in repos or key not in observations:
                    raise ValueError("duplicate, out of scope, or non-open ready PR")
                candidates[key] = head, comment_id
            waiting = {}
            if waiting_enabled:
                for key, head, ref in self.waiting:
                    key, repo, comment_id = _publication_entry(key, head, ref, "waiting")
                    if key in waiting or key in candidates or repo not in repos or key not in observations:
                        raise ValueError("duplicate, also Ready, out of scope, or non-open waiting PR")
                    waiting[key] = head, comment_id, ref
                units = {pr.casefold(): unit for unit, pr, _ in self.links}
                if any(units.get(key) == units.get(other) is not None for key in waiting for other in candidates):
                    raise ValueError("candidate declared both Ready and waiting")
            # A passive publication never consumes a second Ready slot.
            for key in maintenance_exempt:
                candidates.pop(key, None)
            next_merge = self.next_merge.casefold() if isinstance(self.next_merge, str) else self.next_merge
            if next_merge is not None and next_merge not in candidates:
                raise ValueError("next merge candidate must identify a declared Ready PR")
            links = {pr.casefold(): unit for unit, pr, _ in self.links}
            link_heads = {pr.casefold(): head for _, pr, head in self.links}
            unknown_effects = set()
            for unit, path in expected.items():
                if path is not None:
                    report = reconcile_report(path)
                    if report["reserved_count"] or report["held_count"] or report["packet_matches_ledger"] is False:
                        unknown_effects.add(unit)
            qualified = set()
            required_cache = {}
            for key in sorted(candidates):
                head, comment_id = candidates[key]
                repo, _, number = key.partition("#")
                row = _live_publication(repo, number, runner, next_merge=key == next_merge)
                comment = _issue_comment(repo, comment_id, runner)
                required = _required_checks(row, repo, runner, required_cache)
                passing = _check_status(required, head, repo, runner, number)
                # §1.3(4–5): only exact-HEAD required checks gate Ready.
                # Mergeability belongs to the next candidate's merge-time refresh.
                reason = ""
                if (row.get("headRefOid") != head or observations[key].get("headRefOid") != head
                        or (key in link_heads and link_heads[key] != head)):
                    reason = "HEAD changed between observations"
                elif row.get("isDraft"):
                    reason = "draft"
                elif not required or passing is None:
                    reason = "required check set unverifiable"
                elif not passing:
                    reason = "checks missing or not passing"
                elif not comment["issue_url"].casefold().endswith(f"/repos/{repo}/issues/{number}"):
                    reason = "review belongs to another PR"
                # Reviewer identity and independence are attested by the trusted Controller (§1.2).
                elif not _has_comment_line(comment["body"], "ACCEPT for HEAD", head):
                    reason = "review does not accept HEAD"
                unit = links.get(key)
                if not reason and unit in unknown_effects:
                    reason = "Run State has unresolved attempts or changed packet"
                if not reason and key == next_merge:
                    try:
                        _refresh_merge(repo, number, row, required, runner)
                    except Exception:
                        reason = "merge-time refresh failed or missing"
                if reason:
                    result["not_ready"][key] = reason
                elif unit in parked:
                    result["not_ready"][key] = "owner parked"
                else:
                    qualified.add(key)
            groups = {}
            for key in sorted(qualified):
                unit = links.get(key)
                publications = {pr for pr, linked_unit in links.items() if linked_unit == unit} if unit is not None else {key}
                if not publications <= qualified:
                    result["not_ready"][key] = "linked candidate has a non-ready publication"
                else:
                    groups.setdefault(("unit", unit) if unit is not None else ("pr", key), []).append(key)
            result["ready"] = 0
            for keys in groups.values():
                if result["ready"] == ready_limit:
                    for key in keys:
                        result["not_ready"][key] = "ready limit reached"
                else:
                    result["ready_prs"].extend(keys)
                    result["ready"] += 1
            pool = result["ready"]
            if waiting_enabled:
                waiting_count, waiting_prs = self._waiting_slots(
                    waiting, observations, links, parked, maintenance_exempt, unknown_effects,
                    runner, required_cache, ready_limit - pool, result["not_ready"])
                result.update(waiting=waiting_count, waiting_prs=waiting_prs)
                pool += waiting_count
            result["active"] = count - pool
            result["start_allowed"] = (result["active"] < active_limit
                                       and pool < ready_limit
                                       and count + 1 <= total_limit)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError,
                KeyError, RecursionError, OverflowError, IndexError) as exc:
            result.update(active=UNKNOWN, ready=UNKNOWN, start_allowed=False,
                          ready_prs=[], reason=str(exc) or type(exc).__name__)
        return result

    @staticmethod
    def _waiting_slots(candidates, observations, links, parked, exempt, unresolved,
                       runner, required_cache, slots, not_ready):
        publications = {}
        for pr, unit in links.items():
            publications.setdefault(unit, set()).add(pr)
        qualified = {}
        for key, (head, comment_id, ref) in sorted(candidates.items()):
            unit = links.get(key)
            if unit is None:
                reason = "waiting PR has no linked unit"
            elif comment_id is None:
                reason = "request belongs to another PR"
            elif unit in parked:
                reason = "owner parked"
            elif key in exempt:
                reason = "maintenance exempt"
            elif unit in unresolved:
                reason = "Run State has unresolved attempts or changed packet"
            else:
                try:
                    reason = _waiting_blocker(key, head, comment_id, ref, observations[key],
                                              runner, required_cache)
                except Exception as exc:
                    # Unverified entries stay Active, which never frees capacity.
                    reason = str(exc) if type(exc) is ValueError else f"waiting query failed: {type(exc).__name__}"
            if reason:
                not_ready[key] = reason
            else:
                qualified.setdefault(unit, {})[key] = ref
        count, waiting_prs = 0, {}
        for unit, keys in qualified.items():
            if publications[unit] <= keys.keys() and count < slots:
                count += 1
                waiting_prs.update(keys)
            else:
                reason = ("linked candidate has a non-waiting publication"
                          if publications[unit] - keys.keys() else "shared Ready and waiting limit reached")
                not_ready.update(dict.fromkeys(keys, reason))
        return count, waiting_prs

    def observe(self, *, now=None, runner=None, plan=None):
        now = now or datetime.now(timezone.utc)
        result = {"global": UNKNOWN, "limit": WIP_LIMIT, "reason": ""}
        observations = {}
        exempt_count = 0
        plan = plan or Path(__file__).resolve().parents[1] / "PLAN.md"
        source_raw = None
        try:
            source_raw = plan.read_bytes()
            result["mode"], result["mode_basis"] = wip_mode(plan)
        except (OSError, ValueError) as exc:
            result.update(mode=UNKNOWN, mode_basis=str(exc))
        waiting_enabled, waiting_error = False, ""
        if result["mode"] == "dual":
            try:
                waiting_enabled = _waiting_enabled(plan, source_raw)
            except ValueError as exc:
                waiting_error = str(exc)
        try:
            maintenance_mode_value, maintenance_limit, maintenance_basis = maintenance_mode(plan)
        except (OSError, ValueError) as exc:
            maintenance_mode_value, maintenance_limit, maintenance_basis = UNKNOWN, UNKNOWN, str(exc)
        result["maintenance"] = passive_maintenance.shadow(
            {}, runner or t0._runner, maintenance_mode_value, maintenance_limit, maintenance_basis)
        try:
            repos, review = wip_scope(plan)
            # The review date is a project calendar day, like the PLAN date.
            result.update(scope=sorted(repos), scope_review_due=_project_date(plan, now) > review)
            expected, parked = self._active(now)
            count = self._count(now, runner or t0._runner, plan, expected, parked, repos, observations)
            result["global"] = count
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError,
                KeyError, RecursionError, OverflowError) as exc:
            result["reason"] = str(exc) if type(exc) is ValueError else type(exc).__name__
        if result["global"] != UNKNOWN:
            try:
                result["maintenance"] = passive_maintenance.shadow(
                    observations, runner or t0._runner, maintenance_mode_value, maintenance_limit,
                    maintenance_basis, links=self.links, expected=expected, parked=parked)
                exemptions = result["maintenance"]["exempt_prs"]
                links = {pr.casefold(): unit for unit, pr, _ in self.links}
                # A packetless unit can have several passive publications; count
                # the candidate once while the maintenance cap counts every PR.
                exempt_count = len({("unit", links[key]) if key in links else ("pr", key)
                                    for key in exemptions})
            except Exception as exc:
                exempt_count = 0
                result["maintenance"].update(mode=UNKNOWN, mode_basis=type(exc).__name__, exempt_prs=[])
            if not waiting_error:
                try:
                    result["shadow"] = self._shadow(count - exempt_count, observations, repos, parked,
                                                   runner or t0._runner, expected,
                                                   result["maintenance"]["exempt_prs"],
                                                   mode=result["mode"], waiting_enabled=waiting_enabled)
                except Exception as exc:
                    # Ready shadow failures cannot invalidate known maintenance
                    # observations or change the default-old admission verdict.
                    result["shadow"] = self._shadow_unknown(type(exc).__name__, mode=result["mode"])
        if "shadow" not in result:
            result["shadow"] = self._shadow_unknown(waiting_error or result["reason"], mode=result["mode"])
        try:
            if source_raw is not None and plan.read_bytes() != source_raw:
                raise ValueError("PLAN changed during admission")
        except (OSError, ValueError) as exc:
            result.update({"global": UNKNOWN, "mode": UNKNOWN, "reason": str(exc), "mode_basis": str(exc),
                           "shadow": self._shadow_unknown(str(exc))})
            result["maintenance"].update(mode=UNKNOWN, mode_basis=str(exc), exempt_prs=[])
            exempt_count = 0
        old_active = result["global"] - exempt_count if type(result["global"]) is int else UNKNOWN
        result.update(active=old_active if result["mode"] == "old" else result["shadow"]["active"],
                      ready=0 if result["mode"] == "old" else result["shadow"]["ready"])
        if result["mode"] == UNKNOWN or result["maintenance"]["mode"] == UNKNOWN:
            result.update(active=UNKNOWN, ready=UNKNOWN)
        if waiting_enabled or waiting_error or (self.waiting and result["mode"] == UNKNOWN):
            result["waiting"] = result["shadow"].setdefault("waiting", UNKNOWN)
            result["shadow"].setdefault("waiting_prs", {})
            result["shadow"]["waiting_controller_attested"] = [
                "no engineering work remains", "decision is new and necessary",
                "request states the options and their impact",
                "original authorization and budget still valid"]
        elif self.waiting:
            result["shadow"]["waiting_reason"] = (
                "waiting requires dual queue mode" if result["mode"] == "old"
                else "waiting classification disabled in PLAN")
        result["limit"] = _queue_limits(result["mode"])[0]
        return result

    @staticmethod
    def _shadow_unknown(reason, *, mode="old"):
        _, ready_limit, total_limit = _queue_limits(mode)
        return {"active": UNKNOWN, "ready": UNKNOWN, "ready_limit": ready_limit,
                "total_limit": total_limit, "start_allowed": False, "ready_prs": [],
                "not_ready": {}, "reason": reason,
                "verified": ["head", "draft", "required_checks", "review_binding", "scope"],
                "controller_attested": ["authorization_scope", "implementation_complete", "side_effects_known", "receipts", "only_owner_merge_remaining"]}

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
                capacity = result["maintenance"]["mode"] != UNKNOWN and (
                    result["active"] != UNKNOWN and result["active"] < WIP_LIMIT
                    if result["mode"] == "old" else
                    result["mode"] == "dual" and result["shadow"]["start_allowed"])
                if capacity:
                    result.update(allowed=True, decision="start")
                else:
                    result["decision"] = "no confirmed capacity"
            else:
                result["decision"] = "action or candidate mismatch"
        except (ValueError, TypeError, OSError, RuntimeError, OverflowError, IndexError):
            result["decision"] = "invalid active inventory"
        return result


def build_state(path, packets=(), *, now=None, runner=None, maintenance_details=False):
    now = now or datetime.now(timezone.utc)
    try:
        fields, active, source, problem = _plan(path, now)
    except (OSError, ValueError) as exc:
        fields, active, problem = {}, [], f"PLAN {type(exc).__name__}"
        source = {"sha256": UNKNOWN, "queried_at": _queried_at(now), "freshness": "ERROR"}

    problems = [problem] if problem else []
    observations = {}
    try:
        prs = _open_prs(runner or t0._runner, observations=observations)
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
    try:
        mode, limit, basis = maintenance_mode(path)
    except (OSError, ValueError) as exc:
        mode, limit, basis = UNKNOWN, UNKNOWN, str(exc)
    maintenance = passive_maintenance.shadow(
        {f"{FRAMEWORK.casefold()}#{number}": row for number, row in observations.items()},
        runner or t0._runner, mode, limit, basis)
    # This presentation-only view has no complete Controller inventory.
    maintenance["exempt_prs"] = []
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
    state = {
        "north_star": fields.get("北極星", UNKNOWN),
        "priority": fields.get("優先序", UNKNOWN),
        "mode": fields.get("模式", UNKNOWN),
        "active_work": active[:4] + ([f"+{len(active) - 4}"] if len(active) > 4 else []),
        "wip": {"global": UNKNOWN, "open_prs": count, "reason": reason},
        "next_action": action,
        "restrictions": fields.get("權限", UNKNOWN),
        "source": source,
    }
    # Full evidence is opt-in in every mode. Admission keeps its own complete
    # shadow independently of this presentation-only view.
    maintenance_count = sum(row["classification"] == "maintenance" for row in maintenance["prs"].values())
    if maintenance_details:
        state["maintenance"] = maintenance
    elif maintenance_count or mode != "off":
        # Keep the default summary within its shared budget: a bare count is
        # off, '+' is on, '?' is an invalid/duplicate declaration. Full mode
        # names, reasons and PR evidence remain in --maintenance-details.
        suffix = {"off": "", "on": "+", UNKNOWN: "?"}[mode]
        state["wip"]["maint"] = f"{maintenance_count}{suffix}" if suffix else maintenance_count
    return state


def _wip_summary(observation):
    """Project PR lists compactly while retaining admission diagnostics.

    Ready publications/proofs stay in --maintenance-details; not_ready groups
    PRs by reason. Maintenance selections/exemptions/overflow identify successful
    classifications without repeating their proof or CI text. Only overflow's
    routine capacity reason is replaced by its count/list; other capacity and
    UNKNOWN/CI diagnostics, including future fields, remain visible.
    A #number refers to the sole scope repository; multiple scopes retain full
    PR references. Grant evidence belongs to dispatch, not this observation.
    Neither this projection nor its formatting changes the full observation.
    """
    summary = dict(observation)
    scope = observation.get("scope", [])

    def pr_ref(key):
        repo, separator, number = key.partition("#")
        return f"#{number}" if separator and scope == [repo] else key

    shadow = dict(observation["shadow"])
    for key in ("ready_prs", "verified", "controller_attested"):
        shadow.pop(key, None)
    not_ready = {}
    for key, reason in shadow["not_ready"].items():
        not_ready.setdefault(reason, []).append(pr_ref(key))
    shadow["not_ready"] = not_ready
    if "waiting_prs" in shadow:
        # Request URLs do not fit the summary budget; they stay in the details.
        shadow["waiting_prs"] = [pr_ref(key) for key in shadow["waiting_prs"]]
        shadow.pop("waiting_controller_attested", None)
        if not shadow["waiting_prs"]:
            shadow.pop("waiting_prs")
    for key in ("active", "ready", "waiting"):
        if shadow.get(key) == observation.get(key):
            shadow.pop(key, None)
    # This flag describes queue arithmetic, not eligibility or permission.
    shadow["queue_capacity_available"] = shadow.pop("start_allowed")
    maintenance = dict(observation["maintenance"])
    diagnostics = {}
    for key, row in maintenance["prs"].items():
        fields = {field: value for field, value in row.items() if field != "head"}
        if row.get("classification") == "ordinary" and not fields.keys() - {"classification", "reason"}:
            continue
        if row.get("classification") == "maintenance":
            fields.pop("reason", None)
            if fields.get("ci") in {"no_failure_observed", "absent"}:
                fields.pop("ci")
            if (key in maintenance["overflow_prs"] and fields.get("capacity_reason")
                    == "maintenance cap exceeded or unknown; count normally"):
                fields.pop("capacity_reason")
            if fields.keys() == {"classification"}:
                continue
        diagnostics[pr_ref(key)] = fields
    maintenance["prs"] = diagnostics
    for key in ("shadow_exempt_prs", "exempt_prs", "overflow_prs"):
        maintenance[key] = [pr_ref(pr) for pr in maintenance[key]]
    if maintenance["overflow_prs"]:
        maintenance["overflow_count"] = len(maintenance["overflow_prs"])
    if maintenance.get("shadow_exempt_prs") == maintenance.get("exempt_prs"):
        maintenance.pop("shadow_exempt_prs", None)
    summary.update(shadow=shadow, maintenance=maintenance)
    return summary


def format_human(state, *, compact=False):
    lines = ["Current State"]
    maintenance_visible = "maint" in state.get("wip", {}) or "maintenance" in state
    for key, value in state.items():
        if maintenance_visible and key == "source" and isinstance(value, dict):
            digest = value.get("sha256")
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                # The full fingerprint remains in the state/JSON evidence.
                value = dict(value, sha256=digest[:12] + "…")
        if isinstance(value, list):
            value = " / ".join(value) or UNKNOWN
        if isinstance(value, dict):
            value = " ".join(f"{k}={json.dumps(v, ensure_ascii=False, separators=(',', ':')) if compact else v}"
                             for k, v in value.items())
        label = "WIP" if key == "wip" else key.replace("_", " ").title()
        lines.append(f"{label}: {value}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("human", "json"), default="human")
    parser.add_argument("--maintenance-details", action="store_true",
                        help="Include full passive-maintenance observations in any mode")
    parser.add_argument("--task-packet", action="append", type=Path, default=[],
                        help="Include a known packet and linked Run State (repeatable)")
    add_o300_arguments(parser, dispatch=False)
    args = parser.parse_args(argv)
    request = o300_request(args)
    compact = False
    if request:
        if args.task_packet:
            parser.error("use --unit ID=PACKET for O300 active work")
        observation = request.observe(plan=Path("PLAN.md"))
        if observation["mode"] != "old" and not args.maintenance_details:
            # UNKNOWN needs the same diagnostic visibility as enabled dual.
            # Default-old's complete representation is a byte-level contract.
            observation = _wip_summary(observation)
            compact = True
        state = {"wip": observation}
    else:
        state = build_state(Path("PLAN.md"), args.task_packet, maintenance_details=args.maintenance_details)
    print(json.dumps(state, ensure_ascii=False, **({"separators": (",", ":")} if compact else {}))
          if args.format == "json" else format_human(state, compact=compact))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
