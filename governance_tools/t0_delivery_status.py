"""Collect pull request and branch CI delivery status."""

import argparse
from collections import Counter
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


PR_FIELDS = ("number,state,isDraft,headRefOid,baseRefName,mergeStateStatus,"
             "mergeCommit,statusCheckRollup,title")
RUN_FIELDS = "databaseId,name,headSha,status,conclusion,createdAt"


def _runner(argv, *, timeout=None):
    return subprocess.run(argv, check=True, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout).stdout


def _pr(data):
    rollup = data.get("statusCheckRollup")
    checks = {}
    passing = isinstance(rollup, list)
    for check in rollup if isinstance(rollup, list) else []:
        if not isinstance(check, dict):
            check = {}
        kind = check.get("__typename")
        if kind == "CheckRun":
            value = check.get("conclusion") or check.get("status")
            good = (check.get("status") == "COMPLETED" and
                    check.get("conclusion") in ("SUCCESS", "SKIPPED", "NEUTRAL"))
        elif kind == "StatusContext":
            value = check.get("state")
            good = value in ("SUCCESS", "SKIPPED", "NEUTRAL")
        else:
            value = None
            good = False
        if not isinstance(value, str) or not value:
            value = "UNKNOWN"
        checks[value] = checks.get(value, 0) + 1
        passing = passing and good
    head = data.get("headRefOid")
    merge_commit = data.get("mergeCommit")
    return {
        "number": data.get("number"), "title": data.get("title"),
        "state": data.get("state"), "draft": data.get("isDraft"),
        "head": head, "head_short": head[:8] if isinstance(head, str) else None,
        "base": data.get("baseRefName"), "merge_state": data.get("mergeStateStatus"),
        "merge_commit": merge_commit.get("oid") if isinstance(merge_commit, dict) else None,
        "checks": checks,
        "ready": bool(data.get("state") == "OPEN" and data.get("isDraft") is False
                      and data.get("mergeStateStatus") == "CLEAN"
                      and isinstance(head, str) and bool(head.strip()) and passing),
    }


def _branch(data, branch):
    result = {"name": branch, "head": None, "runs": [], "green": None}
    if not isinstance(data, list):
        return result
    if not data or any(not isinstance(r, dict) or
                       not isinstance(r.get("createdAt"), str) or
                       not r.get("createdAt") for r in data):
        return result
    # Missing IDs cannot safely break a timestamp tie.
    timestamps = {}
    for run in data:
        timestamps.setdefault(run["createdAt"], []).append(run)
    if any(len(group) > 1 and any(not isinstance(r.get("databaseId"), int)
                                  for r in group)
           for group in timestamps.values()):
        return result
    def order(run):
        rid = run.get("databaseId")
        return (run["createdAt"], rid if isinstance(rid, int) else -1)
    newest = max(data, key=order)
    head = newest.get("headSha")
    if not isinstance(head, str) or not head.strip():
        return result
    result["head"] = head
    latest = {}
    unnamed = []
    for run in data:
        if run.get("headSha") != head:
            continue
        name = run.get("name")
        if not isinstance(name, str) or not name.strip():
            unnamed.append(run)
        elif name not in latest or order(run) > order(latest[name]):
            latest[name] = run
    selected = list(latest.values()) + unnamed
    result["runs"] = [{key: run.get(key) for key in ("name", "status", "conclusion")}
                      for run in selected]
    result["green"] = bool(selected) and not unnamed and all(
        run.get("status") == "completed" and
        run.get("conclusion") in ("success", "skipped", "neutral")
        for run in selected)
    return result


def collect_status(prs, branch="main", repo=None, runner=None):
    runner = _runner if runner is None else runner
    suffix = ["--repo", repo] if repo is not None else []
    result = {"prs": [], "branch": None}
    for number in prs:
        argv = ["gh", "pr", "view", str(number), "--json", PR_FIELDS] + suffix
        try:
            result["prs"].append(_pr(json.loads(runner(argv))))
        except Exception as exc:
            result["prs"].append({"number": number, "error": str(exc)})
    argv = ["gh", "run", "list", "--branch", branch, "--limit", "10",
            "--json", RUN_FIELDS] + suffix
    try:
        result["branch"] = _branch(json.loads(runner(argv)), branch)
    except Exception as exc:
        result["branch"] = {"name": branch, "error": str(exc)}
    return result


def merge_check(pr, expect_head, repo=None, runner=None):
    if not isinstance(expect_head, str) or not re.fullmatch(r"[0-9a-f]{40}", expect_head):
        raise ValueError("expect_head must be a full lowercase SHA")
    runner = _runner if runner is None else runner
    suffix = ["--repo", repo] if repo is not None else []
    entry = _pr(json.loads(runner(
        ["gh", "pr", "view", str(pr), "--json", PR_FIELDS] + suffix)))
    head = entry["head"]
    reasons = []
    if head != expect_head:
        reasons.append("head_mismatch")
    if not entry["ready"]:
        reasons.append("pr_not_ready")

    query = ("query($owner:String!,$name:String!,$number:Int!){"
             "repository(owner:$owner,name:$name){pullRequest(number:$number){"
             "reviewThreads(first:100){pageInfo{hasNextPage} nodes{"
             "isResolved isOutdated comments(first:1){nodes{body path}}}}}}}")
    owner, name = repo.split("/", 1) if repo is not None else ("{owner}", "{repo}")
    argv = ["gh", "api", "graphql", "-f", "query=" + query,
            "-F", "owner=" + owner, "-F", "name=" + name,
            "-F", "number=" + str(pr)]
    blocking = []
    unresolved = 0
    try:
        response = json.loads(runner(argv))
        if not isinstance(response, dict) or response.get("errors"):
            raise ValueError("GraphQL errors")
        threads = response["data"]["repository"]["pullRequest"]["reviewThreads"]
        if threads["pageInfo"]["hasNextPage"] is not False:
            raise ValueError("Incomplete review threads")
        nodes = threads["nodes"]
        if not isinstance(nodes, list):
            raise ValueError("Invalid review threads")
        for thread in nodes:
            if not isinstance(thread, dict) or not isinstance(thread.get("isResolved"), bool):
                raise ValueError("Invalid review thread")
            comments = thread["comments"]["nodes"]
            if not isinstance(comments, list) or not comments or not isinstance(comments[0], dict):
                raise ValueError("Missing review comment")
            body, path = comments[0].get("body"), comments[0].get("path")
            if not isinstance(body, str) or (path is not None and not isinstance(path, str)):
                raise ValueError("Invalid review comment")
            if thread["isResolved"] is True:
                continue
            unresolved += 1
            if re.search(r"\bP[01]\b", body):
                line = next((line.strip() for line in body.splitlines() if line.strip()), "")
                line = re.sub(r"!\[[^]]*\]\([^)]*\)", "", line)
                line = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", line)
                line = re.sub(r"<[^>]*>", "", line)
                line = html.unescape(re.sub(r"[*_`~#]", "", line)).strip()
                blocking.append({"path": path, "title": line[:120]})
    except Exception:
        unresolved = None
        blocking = []
        reasons.append("review_threads_unknown")
    count = len(blocking) if unresolved is not None else None
    if count:
        reasons.append("unresolved_blocking_review")
    return {"number": pr, "expect_head": expect_head, "head": head,
            "head_matches": head == expect_head, "pr": entry,
            "unresolved_threads": unresolved, "unresolved_blocking": count,
            "blocking": blocking, "reasons": reasons, "ready": not reasons}


def _job_summary(jobs):
    if not isinstance(jobs, list):
        raise ValueError("missing workflow jobs")
    outcomes = [(job["name"], job["conclusion"]) for job in jobs]
    if any(not isinstance(v, str) or not v.strip() for pair in outcomes for v in pair):
        raise ValueError("incomplete workflow job")
    counts = Counter(value for _, value in outcomes)
    summary = f"jobs={len(jobs)}" + "".join(
        f" {key}={count}" for key, count in sorted(counts.items()))
    return summary, outcomes


def watch_pr(pr, expect_head, *, repo=None, timeout_seconds=900, interval=30, runner=None):
    """Wait for the observed PR rollup; never infer success from missing checks."""
    start = time.monotonic()
    deadline = start + timeout_seconds
    result = {"head_sha": expect_head, "ci_status": "unknown",
              "required_checks": [], "elapsed_seconds": 0, "poll_count": 0}
    command = ["gh", "pr", "view", str(pr), "--json", "headRefOid,statusCheckRollup"]
    if repo:
        command += ["--repo", repo]
    try:
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            result["poll_count"] += 1
            if runner is None:
                raw = _runner(command, timeout=remaining)
            elif getattr(runner, "supports_timeout", False):
                raw = runner(command, timeout=remaining)
            else:
                raw = runner(command)
            data = json.loads(raw)
            if time.monotonic() >= deadline:
                result["ci_status"] = "timeout"
                break
            head = data.get("headRefOid")
            if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
                raise ValueError("missing or invalid PR head")
            if head != expect_head:
                result["ci_status"] = "head_drifted"
                break
            rollup = data.get("statusCheckRollup")
            if not isinstance(rollup, list):
                raise ValueError("missing check rollup")
            checks = []
            for item in rollup:
                if not isinstance(item, dict):
                    raise ValueError("invalid check")
                kind = item.get("__typename")
                name = item.get("name") if kind == "CheckRun" else item.get("context")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("missing check name")
                if kind == "CheckRun":
                    state, conclusion = item.get("status"), item.get("conclusion")
                    if state == "COMPLETED":
                        status = conclusion
                    elif state in ("QUEUED", "IN_PROGRESS", "PENDING", "WAITING", "REQUESTED"):
                        status = "PENDING"
                    else:
                        status = None
                elif kind == "StatusContext":
                    status = item.get("state")
                else:
                    status = None
                checks.append({"name": name, "status": status or "UNKNOWN"})
            result["required_checks"] = checks
            states = [check["status"] for check in checks]
            if any(s in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STALE", "STARTUP_FAILURE") for s in states):
                result["ci_status"] = "failed"
                break
            if any(s not in ("SUCCESS", "SKIPPED", "NEUTRAL", "PENDING", "EXPECTED") for s in states):
                raise ValueError("unknown check state")
            if checks and all(s in ("SUCCESS", "SKIPPED", "NEUTRAL") for s in states):
                result["ci_status"] = "passed"
                break
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(interval, remaining))
        else:
            result["ci_status"] = "timeout"
    except subprocess.TimeoutExpired:
        result["ci_status"] = "timeout"
    except (OSError, ValueError, TypeError, AttributeError, subprocess.CalledProcessError) as error:
        result["error"] = str(error)
    result["elapsed_seconds"] = round(time.monotonic() - start, 3)
    return result


def watch(repo, run_id, head, log_path, *, deadline_seconds=900, interval=60, runner=None):
    """Watch one bound workflow. Fetch job details only for the terminal attempt."""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", head) or not str(run_id).isdigit():
        raise ValueError("supply the full head SHA and numeric workflow run ID")
    command = ["gh", "run", "view", str(run_id), "--repo", repo]
    deadline = time.monotonic() + deadline_seconds

    def fetch(attempt=None):
        fields = "databaseId,headSha,attempt,status,conclusion"
        argv = command + ["--json", fields + (",jobs" if attempt is not None else "")]
        if attempt is not None:
            argv.extend(["--attempt", str(attempt)])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(argv, 0)
        raw = _runner(argv, timeout=remaining) if runner is None else runner(argv)
        run = json.loads(raw)
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(argv, remaining)
        if str(run["databaseId"]) != str(run_id) or run["headSha"] != head.lower():
            raise ValueError("workflow run or head differs from the requested binding")
        number, status, conclusion = run["attempt"], run["status"], run["conclusion"]
        if type(number) is not int or number < 1 or not isinstance(status, str) or not status:
            raise ValueError("incomplete workflow state")
        if status == "completed" and (not isinstance(conclusion, str) or not conclusion):
            raise ValueError("completed workflow has no conclusion")
        return (number, status, conclusion), run.get("jobs")

    previous = None
    unchanged = 0
    with Path(log_path).open("a", encoding="utf-8") as log:
        def record(message):
            print(f"{time.time():.0f} {repo} {run_id} {head} {message}", file=log, flush=True)

        try:
            while time.monotonic() < deadline:
                state, _ = fetch()
                attempt, status, conclusion = state
                message = f"attempt {attempt} {status} {conclusion or ''}".rstrip()
                if status == "completed":
                    terminal, jobs = fetch(attempt)
                    if terminal != state:
                        raise ValueError("workflow state changed while reading jobs")
                    summary, outcomes = _job_summary(jobs)
                    record(f"{message} {summary} {json.dumps(outcomes)}")
                    print(f"{message} {summary}", flush=True)
                    return 0 if conclusion == "success" else 1
                record(message)
                if state != previous:
                    print(message, flush=True)
                    previous, unchanged = state, 0
                else:
                    unchanged += 1
                    if unchanged == 3:
                        print(f"unchanged for three polls: {message}", flush=True)
                time.sleep(max(0, min(interval, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            pass
        except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
            record(f"observation failed: {error}")
            print(f"observation failed: {error}", file=sys.stderr)
            return 2
        record("deadline expired")
        print("deadline expired", file=sys.stderr)
        return 2


def main(argv=None, runner=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        epilog="Quiet Watch: watch OWNER/REPO RUN_ID FULL_SHA LOG_PATH")
    if argv and argv[0] == "watch":
        parser.prog += " watch"
        parser.add_argument("repo", metavar="OWNER/REPO")
        parser.add_argument("run_id", metavar="RUN_ID")
        parser.add_argument("head", metavar="FULL_SHA")
        parser.add_argument("log_path", metavar="LOG_PATH")
        args = parser.parse_args(argv[1:])
        try:
            return watch(args.repo, args.run_id, args.head, args.log_path, runner=runner)
        except (OSError, ValueError) as error:
            print(f"observation failed: {error}", file=sys.stderr)
            return 2

    parser.add_argument("--repo")
    parser.add_argument("--merge-check", action="store_true")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=900)
    parser.add_argument("--poll-interval-seconds", type=float, default=30)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--expect-head")
    parser.add_argument("--pr", action="append", type=int, default=[])
    parser.add_argument("--branch", default="main")
    parser.add_argument("--format", choices=("json", "human"), default="json")
    args = parser.parse_args(argv)
    if args.watch:
        if (args.merge_check or len(args.pr) != 1 or not args.expect_head or
                not re.fullmatch(r"[0-9a-f]{40}", args.expect_head) or
                not 0 < args.timeout_seconds < float("inf") or
                not 0 < args.poll_interval_seconds < float("inf")):
            parser.error("--watch requires one --pr, a full lowercase --expect-head and positive finite intervals")
    if args.merge_check:
        if (len(args.pr) != 1 or not isinstance(args.expect_head, str) or
                not re.fullmatch(r"[0-9a-f]{40}", args.expect_head)):
            parser.error("--merge-check requires one --pr and a full lowercase --expect-head")
    if args.repo is not None and os.path.isdir(args.repo):
        directory = os.path.abspath(args.repo)
        original_runner = _runner if runner is None else runner

        def directory_runner(command, *, timeout=None):
            previous = os.getcwd()
            try:
                os.chdir(directory)
                if original_runner is _runner:
                    return original_runner(command, timeout=timeout)
                return original_runner(command)
            finally:
                os.chdir(previous)

        directory_runner.supports_timeout = original_runner is _runner
        runner = directory_runner
        args.repo = None
    if args.watch:
        result = watch_pr(args.pr[0], args.expect_head, repo=args.repo,
                          timeout_seconds=args.timeout_seconds,
                          interval=args.poll_interval_seconds, runner=runner)
        if args.json or args.format == "json":
            print(json.dumps(result))
        else:
            print("head_sha={} ci_status={} elapsed_seconds={} poll_count={}".format(
                result["head_sha"], result["ci_status"], result["elapsed_seconds"], result["poll_count"]))
            for check in result["required_checks"]:
                print("  {}: {}".format(check["name"], check["status"]))
            if "error" in result:
                print("  error: {}".format(result["error"]))
        return 0 if result["ci_status"] == "passed" else 1
    if args.merge_check:
        try:
            result = merge_check(args.pr[0], args.expect_head, repo=args.repo, runner=runner)
        except Exception as exc:
            print("#{} ERROR {}".format(args.pr[0], exc))
            return 1
        if args.format == "json":
            print(json.dumps(result))
        elif result["ready"]:
            print("#{} MERGE-READY {}".format(args.pr[0], result["head"][:8]))
        else:
            head = result["head"]
            print("#{} NOT-READY {} reasons={}".format(
                args.pr[0], head[:8] if isinstance(head, str) and head else "-",
                ",".join(result["reasons"])))
            for item in result["blocking"]:
                print("  blocking {}: {}".format(item["path"], item["title"]))
        return 0 if result["ready"] else 3
    result = collect_status(args.pr, branch=args.branch, repo=args.repo, runner=runner)
    if args.format == "json":
        print(json.dumps(result))
    else:
        for pr in result["prs"]:
            if "error" in pr:
                print("#{} ERROR {}".format(pr["number"], pr["error"]))
                continue
            checks = ",".join("{}:{}".format(k, v) for k, v in
                              sorted(pr["checks"].items())) or "-"
            print("#{} {} ready={} {} {} checks={}".format(
                pr["number"], pr["state"], "yes" if pr["ready"] else "no",
                pr["head_short"] or "-", pr["merge_state"], checks))
        branch = result["branch"]
        if "error" in branch:
            print("branch {} ERROR {}".format(branch["name"], branch["error"]))
        else:
            green = branch["green"]
            print("branch {} {} green={}".format(
                branch["name"], (branch["head"] or "-")[:8],
                "unknown" if green is None else "yes" if green else "no"))
    return int("error" in result["branch"] or
               any("error" in pr for pr in result["prs"]))


if __name__ == "__main__":
    raise SystemExit(main())
