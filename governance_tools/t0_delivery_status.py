"""Collect pull request and branch CI delivery status."""

import argparse
import json
import subprocess


PR_FIELDS = ("number,state,isDraft,headRefOid,baseRefName,mergeStateStatus,"
             "mergeCommit,statusCheckRollup,title")
RUN_FIELDS = "databaseId,name,headSha,status,conclusion,createdAt"


def _runner(argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout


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


def main(argv=None, runner=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo")
    parser.add_argument("--pr", action="append", type=int, default=[])
    parser.add_argument("--branch", default="main")
    parser.add_argument("--format", choices=("json", "human"), default="json")
    args = parser.parse_args(argv)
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
