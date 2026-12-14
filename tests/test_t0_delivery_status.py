"""Tests for governance_tools/t0_delivery_status.py (work unit W09).

SPEC (implementer: follow this; tests are the contract)
======================================================
Purpose: answer routine delivery-status questions (PR state, checks, branch CI)
in ONE call instead of many ``gh pr view`` / ``gh pr checks`` / ``gh run list``.

CLI::

    python -m governance_tools.t0_delivery_status
        [--repo OWNER/NAME] [--pr N ...] [--branch B] [--format json|human]

Default branch is ``main``; default format is ``json``. ``--pr`` is repeatable.

Public API (names fixed by these tests):

* ``collect_status(prs, branch="main", repo=None, runner=None) -> dict``
* ``main(argv=None, runner=None) -> int``  (prints to stdout; returns exit code;
  ``runner`` is forwarded to ``collect_status`` so tests need no network)

``runner(argv: list[str]) -> str`` returns stdout. Default runner runs ``gh``
via subprocess with check=True.

Result shape of ``collect_status``::

    {"prs": [<pr entry>, ...],            # same order as ``prs`` argument
     "branch": {"name": B, "head": <full sha or None>,
                "runs": [{"name","status","conclusion"}, ...], "green": bool|None}}

gh calls (total = len(prs) + 1), argv exactly (``--repo R`` appended at the END
of argv only when repo is given):

* per PR: ["gh","pr","view",str(N),"--json",
  "number,state,isDraft,headRefOid,baseRefName,mergeStateStatus,mergeCommit,statusCheckRollup,title"]
* branch: ["gh","run","list","--branch",B,"--limit","10","--json",
  "databaseId,name,headSha,status,conclusion,createdAt"]

PR entry keys: number, title, state, draft, head (full SHA), head_short (first 8),
base, merge_state, merge_commit (oid string or None), checks (dict mapping
conclusion-or-status -> count; CheckRun uses ``conclusion`` falling back to
``status``; StatusContext uses ``state``), ready (bool).
ready = state=="OPEN" and not draft and merge_state=="CLEAN" and a non-empty
head SHA (an unknown head is never ready) and
statusCheckRollup is a list (missing or null -> unknown -> not ready) and every
check value is one of SUCCESS/SKIPPED/NEUTRAL (an allowlist: any other value,
e.g. FAILURE, PENDING, or a completed CheckRun with a null conclusion that falls
back to status COMPLETED, makes ready False). An empty list is allowed.
Missing/unknown JSON fields -> None (never guessed). A check with no usable
key is counted under "UNKNOWN" and makes ready False.

Branch: take the newest headSha (by createdAt, ties by databaseId) among the
listed runs; keep only runs for that SHA; per workflow name keep the latest run
(by createdAt). green = all kept runs completed with conclusion in
{success, skipped, neutral}; no runs -> head None, runs [], green None. If the
newest run has no headSha the head is unknown: head None and green None (runs
without a headSha are never grouped as one commit). Any run missing createdAt
makes the order unknown: green None.

Errors: runner exception for one PR -> entry {"number": N, "error": str(exc)};
other PRs still processed. ``main`` returns 1 if any PR entry has an error (or
the branch query fails: branch entry gets {"name": B, "error": msg}), else 0.

Human format, one line per PR::

    #476 OPEN ready=yes 8761fd5c CLEAN checks=SKIPPED:1,SUCCESS:11

(checks sorted by key; ``checks=-`` when empty; ready=yes/no; errored PR:
``#N ERROR <message>``) and one branch line starting with ``branch <name>``
containing the 8-char head, and ``green=yes|no|unknown``.
"""
import json

import pytest

SHA = "8761fd5c3418813e92cb38a69bd7bbe0591135cb"
MC = "06fa85e08811b68f673a6f05a6232d7cba94301e"
MAIN_SHA = "f8e920c2a851f2227e1652ee4c315f8a99abf2ee"
OLD_SHA = "b755eea9da7a011725551b0294fbf4e67325eb34"
PR_FIELDS = ("number,state,isDraft,headRefOid,baseRefName,mergeStateStatus,"
             "mergeCommit,statusCheckRollup,title")
RUN_FIELDS = "databaseId,name,headSha,status,conclusion,createdAt"


def _mod():
    from governance_tools import t0_delivery_status as m
    return m


def cr(name, conclusion="SUCCESS", status="COMPLETED"):
    return {"__typename": "CheckRun", "name": name, "status": status,
            "conclusion": conclusion, "workflowName": "Governance Check",
            "startedAt": "2026-12-09T12:55:52Z",
            "completedAt": "2026-12-09T12:56:00Z",
            "detailsUrl": "https://github.com/o/r/actions/runs/1/job/2"}


def sc(state, context="ci/legacy"):
    return {"__typename": "StatusContext", "context": context, "state": state,
            "targetUrl": "https://example.invalid/x"}


def pr_json(number=476, state="OPEN", draft=False, merge="CLEAN", checks=None,
            sha=SHA, mc=None, title="feat: thing", base="main"):
    return {"number": number, "state": state, "isDraft": draft,
            "headRefOid": sha, "baseRefName": base, "mergeStateStatus": merge,
            "mergeCommit": mc, "statusCheckRollup": checks if checks is not None
            else [cr("Full Test Suite")], "title": title}


def run_json(rid, sha, name="Governance Check", status="completed",
             conclusion="success", created="2026-12-09T15:30:58Z"):
    return {"databaseId": rid, "headSha": sha, "name": name, "status": status,
            "conclusion": conclusion, "createdAt": created}


class Fake:
    def __init__(self, prs=None, runs=None, errors=None):
        self.prs = prs or {}
        self.runs = runs if runs is not None else []
        self.errors = errors or {}
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[:3] == ["gh", "pr", "view"]:
            n = int(argv[3])
            if n in self.errors:
                raise RuntimeError(self.errors[n])
            return json.dumps(self.prs[n])
        if argv[:3] == ["gh", "run", "list"]:
            if "run" in self.errors:
                raise RuntimeError(self.errors["run"])
            return json.dumps(self.runs)
        raise AssertionError("unexpected argv %r" % (argv,))


def collect(fake, prs, **kw):
    return _mod().collect_status(prs, runner=fake, **kw)


def test_call_count_and_exact_argv():
    fake = Fake({476: pr_json(476), 477: pr_json(477)}, [run_json(1, MAIN_SHA)])
    collect(fake, [476, 477])
    assert len(fake.calls) == 3
    assert fake.calls[0] == ["gh", "pr", "view", "476", "--json", PR_FIELDS]
    assert fake.calls[1] == ["gh", "pr", "view", "477", "--json", PR_FIELDS]
    assert fake.calls[2] == ["gh", "run", "list", "--branch", "main",
                             "--limit", "10", "--json", RUN_FIELDS]


def test_no_prs_only_branch_call_and_custom_branch():
    fake = Fake(runs=[run_json(1, MAIN_SHA)])
    out = collect(fake, [], branch="release")
    assert len(fake.calls) == 1
    assert fake.calls[0][3:5] == ["--branch", "release"] or \
        fake.calls[0][4] == "release"
    assert out["prs"] == []
    assert out["branch"]["name"] == "release"


def test_repo_flag_propagates_to_every_call():
    fake = Fake({1: pr_json(1)}, [run_json(1, MAIN_SHA)])
    collect(fake, [1], repo="Gavin0099/ai-governance-framework")
    assert len(fake.calls) == 2
    for argv in fake.calls:
        assert argv[-2:] == ["--repo", "Gavin0099/ai-governance-framework"]
    assert fake.calls[0][:6] == ["gh", "pr", "view", "1", "--json", PR_FIELDS]


def test_no_repo_flag_by_default():
    fake = Fake({1: pr_json(1)}, [])
    collect(fake, [1])
    assert all("--repo" not in argv for argv in fake.calls)


def test_ready_true_and_summary_fields():
    checks = [cr("a"), cr("b"), cr("c", "SKIPPED")]
    fake = Fake({476: pr_json(checks=checks)}, [])
    e = collect(fake, [476])["prs"][0]
    assert e["number"] == 476 and e["title"] == "feat: thing"
    assert e["state"] == "OPEN" and e["draft"] is False
    assert e["head"] == SHA and e["head_short"] == "8761fd5c"
    assert e["base"] == "main" and e["merge_state"] == "CLEAN"
    assert e["merge_commit"] is None
    assert e["checks"] == {"SUCCESS": 2, "SKIPPED": 1}
    assert e["ready"] is True


def test_not_ready_when_draft():
    e = collect(Fake({1: pr_json(1, draft=True)}, []), [1])["prs"][0]
    assert e["draft"] is True and e["ready"] is False


def test_not_ready_when_behind():
    e = collect(Fake({1: pr_json(1, merge="BEHIND")}, []), [1])["prs"][0]
    assert e["merge_state"] == "BEHIND" and e["ready"] is False


@pytest.mark.parametrize("bad", ["FAILURE", "CANCELLED", "TIMED_OUT",
                                 "ACTION_REQUIRED"])
def test_not_ready_when_check_failing(bad):
    checks = [cr("ok"), cr("bad", bad)]
    e = collect(Fake({1: pr_json(1, checks=checks)}, []), [1])["prs"][0]
    assert e["checks"][bad] == 1 and e["ready"] is False


def test_not_ready_when_check_pending_uses_status_fallback():
    pending = cr("slow", conclusion=None, status="IN_PROGRESS")
    queued = cr("q", conclusion="", status="QUEUED")
    e = collect(Fake({1: pr_json(1, checks=[cr("ok"), pending, queued])}, []),
                [1])["prs"][0]
    assert e["checks"] == {"SUCCESS": 1, "IN_PROGRESS": 1, "QUEUED": 1}
    assert e["ready"] is False


def test_neutral_is_fine():
    e = collect(Fake({1: pr_json(1, checks=[cr("n", "NEUTRAL")])}, []),
                [1])["prs"][0]
    assert e["ready"] is True


def test_status_context_state_counted_and_gates_ready():
    ok = collect(Fake({1: pr_json(1, checks=[sc("SUCCESS")])}, []), [1])
    assert ok["prs"][0]["checks"] == {"SUCCESS": 1}
    assert ok["prs"][0]["ready"] is True
    for state in ("PENDING", "ERROR", "FAILURE", "EXPECTED"):
        e = collect(Fake({1: pr_json(1, checks=[cr("ok"), sc(state)])}, []),
                    [1])["prs"][0]
        assert e["checks"][state] == 1 and e["ready"] is False, state


def test_merged_pr_fields():
    pj = pr_json(476, state="MERGED", merge="UNKNOWN", mc={"oid": MC})
    e = collect(Fake({476: pj}, []), [476])["prs"][0]
    assert e["state"] == "MERGED"
    assert e["merge_commit"] == MC
    assert e["merge_state"] == "UNKNOWN"
    assert e["ready"] is False


def test_branch_uses_newest_head_and_ignores_older_shas():
    runs = [
        run_json(10, OLD_SHA, created="2026-12-09T15:12:31Z"),
        run_json(11, MAIN_SHA, name="Governance Check",
                 created="2026-12-09T15:30:58Z"),
        run_json(12, OLD_SHA, name="Other", conclusion="failure",
                 created="2026-12-09T15:12:40Z"),
        run_json(13, MAIN_SHA, name="Other", created="2026-12-09T15:31:00Z",
                 conclusion="skipped"),
    ]
    b = collect(Fake({}, runs), [])["branch"]
    assert b["head"] == MAIN_SHA
    names = sorted(r["name"] for r in b["runs"])
    assert names == ["Governance Check", "Other"]
    assert all(set(r) >= {"name", "status", "conclusion"} for r in b["runs"])
    assert b["green"] is True  # old failing run on other SHA is ignored


def test_branch_latest_run_per_workflow_wins():
    runs = [
        run_json(1, MAIN_SHA, conclusion="failure",
                 created="2026-12-09T15:00:00Z"),
        run_json(2, MAIN_SHA, conclusion="success",
                 created="2026-12-09T15:10:00Z"),
    ]
    b = collect(Fake({}, runs), [])["branch"]
    assert len(b["runs"]) == 1 and b["runs"][0]["conclusion"] == "success"
    assert b["green"] is True


def test_branch_not_green_when_running_or_failed():
    running = [run_json(1, MAIN_SHA, status="in_progress", conclusion=None)]
    assert collect(Fake({}, running), [])["branch"]["green"] is False
    failed = [run_json(1, MAIN_SHA, conclusion="failure")]
    assert collect(Fake({}, failed), [])["branch"]["green"] is False


def test_branch_with_no_runs():
    b = collect(Fake({}, []), [])["branch"]
    assert b["head"] is None and b["runs"] == [] and b["green"] is None


def test_per_pr_error_isolated_and_exit_code(capsys):
    fake = Fake({477: pr_json(477)}, [run_json(1, MAIN_SHA)],
                errors={476: "gh: Could not resolve to a PullRequest"})
    out = collect(fake, [476, 477])
    assert out["prs"][0] == {"number": 476,
                             "error": "gh: Could not resolve to a PullRequest"}
    assert out["prs"][1]["number"] == 477 and out["prs"][1]["ready"] is True
    assert len(fake.calls) == 3  # branch still queried
    rc = _mod().main(["--pr", "476", "--pr", "477"], runner=fake)
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["prs"][0]["error"]


def test_main_exit_zero_and_json_default(capsys):
    fake = Fake({476: pr_json(476)}, [run_json(1, MAIN_SHA)])
    rc = _mod().main(["--pr", "476"], runner=fake)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["prs"][0]["number"] == 476
    assert data["branch"]["name"] == "main"
    assert len(fake.calls) == 2


def test_main_passes_repo_and_branch_flags():
    fake = Fake({5: pr_json(5)}, [])
    _mod().main(["--repo", "o/r", "--pr", "5", "--branch", "dev",
                 "--format", "json"], runner=fake)
    assert fake.calls[0][-2:] == ["--repo", "o/r"]
    assert "dev" in fake.calls[1] and fake.calls[1][-2:] == ["--repo", "o/r"]


def test_human_format_pr_line_and_branch_line(capsys):
    checks = [cr("n%d" % i) for i in range(11)] + [cr("s", "SKIPPED")]
    fake = Fake({476: pr_json(476, checks=checks)},
                [run_json(1, MAIN_SHA)])
    rc = _mod().main(["--pr", "476", "--format", "human"], runner=fake)
    assert rc == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == ("#476 OPEN ready=yes 8761fd5c CLEAN "
                        "checks=SKIPPED:1,SUCCESS:11")
    assert len(lines) == 2
    assert lines[1].startswith("branch main")
    assert "f8e920c2" in lines[1] and "green=yes" in lines[1]


def test_human_format_not_ready_and_error_lines(capsys):
    fake = Fake({1: pr_json(1, draft=True, checks=[])}, [],
                errors={2: "boom"})
    rc = _mod().main(["--pr", "1", "--pr", "2", "--format", "human"],
                     runner=fake)
    assert rc == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "#1 OPEN ready=no 8761fd5c CLEAN checks=-"
    assert lines[1] == "#2 ERROR boom"
    assert "green=unknown" in lines[2]


def test_missing_fields_map_to_none():
    e = collect(Fake({9: {"number": 9}}, []), [9])["prs"][0]
    for key in ("title", "state", "draft", "head", "head_short", "base",
                "merge_state", "merge_commit"):
        assert e[key] is None, key
    assert e["number"] == 9
    assert e["checks"] == {}
    assert e["ready"] is False


def test_unknown_check_shape_counted_unknown_not_ready():
    e = collect(Fake({1: pr_json(1, checks=[{"__typename": "Weird"}])}, []),
                [1])["prs"][0]
    assert e["checks"] == {"UNKNOWN": 1} and e["ready"] is False


def test_branch_run_missing_fields_are_none():
    runs = [{"databaseId": 1, "headSha": MAIN_SHA, "name": "W",
             "createdAt": "2026-12-09T15:30:58Z"}]
    b = collect(Fake({}, runs), [])["branch"]
    assert b["runs"][0]["status"] is None
    assert b["runs"][0]["conclusion"] is None
    assert b["green"] is False


# Added after the W09 independent review (2026-12-10): unknown data must never
# produce a positive status.
def test_completed_checkrun_without_conclusion_is_not_ready():
    e = collect(Fake({1: pr_json(1, checks=[cr("Full Test Suite", conclusion=None)])}, []),
                [1])["prs"][0]
    assert e["checks"] == {"COMPLETED": 1}
    assert e["ready"] is False


@pytest.mark.parametrize("rollup", [None, "missing"])
def test_missing_or_null_rollup_is_not_ready(rollup):
    data = pr_json(1)
    if rollup == "missing":
        del data["statusCheckRollup"]
    else:
        data["statusCheckRollup"] = None
    e = collect(Fake({1: data}, []), [1])["prs"][0]
    assert e["ready"] is False


def test_empty_rollup_list_is_allowed():
    e = collect(Fake({1: pr_json(1, checks=[])}, []), [1])["prs"][0]
    assert e["checks"] == {} and e["ready"] is True


def test_newest_run_without_head_sha_gives_unknown_branch_state():
    runs = [{"databaseId": 2, "name": "A", "status": "completed", "conclusion": "success",
             "createdAt": "2026-12-09T16:00:00Z"},
            {"databaseId": 1, "name": "B", "status": "completed", "conclusion": "success",
             "createdAt": "2026-12-09T15:00:00Z"}]
    b = collect(Fake({}, runs), [])["branch"]
    assert b["head"] is None and b["green"] is None


# Added after the W09 run-3 independent review (2026-12-10).
@pytest.mark.parametrize("status", ["IN_PROGRESS", "QUEUED", "PENDING", None])
def test_checkrun_not_completed_is_not_ready_even_with_success_conclusion(status):
    e = collect(Fake({1: pr_json(1, checks=[cr("Full Test Suite", conclusion="SUCCESS", status=status)])}, []),
                [1])["prs"][0]
    assert e["ready"] is False


def test_unnamed_runs_are_not_collapsed_into_one_workflow():
    runs = [run_json(2, MAIN_SHA, name=None, created="2026-12-09T16:00:00Z"),
            run_json(1, MAIN_SHA, name=None, conclusion="failure", created="2026-12-09T15:00:00Z")]
    b = collect(Fake({}, runs), [])["branch"]
    assert b["green"] is not True


# Added after the W09 run-4 independent review (2026-12-10).
@pytest.mark.parametrize("missing", ["createdAt", "databaseId_and_createdAt"])
def test_run_without_ordering_fields_makes_branch_state_unknown(missing):
    bad = run_json(2, MAIN_SHA, conclusion="failure", created="2026-12-09T16:00:00Z")
    del bad["createdAt"]
    if missing == "databaseId_and_createdAt":
        del bad["databaseId"]
    runs = [bad, run_json(1, MAIN_SHA, created="2026-12-09T15:00:00Z")]
    b = collect(Fake({}, runs), [])["branch"]
    assert b["green"] is None


# Pinned after the W09 run-5 review questioned it: fail closed on an unknown head.
def test_missing_head_is_not_ready():
    data = pr_json(1, checks=[])
    data["headRefOid"] = None
    e = collect(Fake({1: data}, []), [1])["prs"][0]
    assert e["ready"] is False


def test_pr_watch_pending_then_success(monkeypatch, capsys):
    m = _mod()
    monkeypatch.setattr(m.time, "sleep", lambda _: None)
    responses = iter([pr_json(1, checks=[cr("CI", status="IN_PROGRESS")]),
                      pr_json(1, checks=[cr("CI")])])
    rc = m.main(["--pr", "1", "--expect-head", SHA, "--watch", "--json"],
                runner=lambda _: json.dumps(next(responses)))
    result = json.loads(capsys.readouterr().out)
    assert rc == 0 and result["ci_status"] == "passed"
    assert result["head_sha"] == SHA and result["poll_count"] == 2
    assert result["required_checks"] == [{"name": "CI", "status": "SUCCESS"}]


def test_pr_watch_failure(capsys):
    m = _mod()
    rc = m.main(["--pr", "1", "--expect-head", SHA, "--watch"],
                runner=lambda _: json.dumps(pr_json(1, checks=[cr("CI", "FAILURE")])))
    result = json.loads(capsys.readouterr().out)
    assert rc != 0 and result["ci_status"] == "failed" and result["poll_count"] == 1
    assert result["required_checks"][0]["status"] == "FAILURE"


def test_pr_watch_head_drift(monkeypatch, capsys):
    m = _mod()
    monkeypatch.setattr(m.time, "sleep", lambda _: None)
    changed = pr_json(1, checks=[cr("CI")])
    changed["headRefOid"] = OLD_SHA
    responses = iter([pr_json(1, checks=[cr("CI", status="IN_PROGRESS")]), changed])
    rc = m.main(["--pr", "1", "--expect-head", SHA, "--watch"],
                runner=lambda _: json.dumps(next(responses)))
    result = json.loads(capsys.readouterr().out)
    assert rc != 0 and result["ci_status"] == "head_drifted" and result["poll_count"] == 2


def test_pr_watch_timeout_preserves_pending(monkeypatch, capsys):
    m = _mod()
    clock = [0.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(m.time, "sleep", lambda duration: clock.__setitem__(0, clock[0] + duration))
    rc = m.main(["--pr", "1", "--expect-head", SHA, "--watch",
                 "--timeout-seconds", "2", "--poll-interval-seconds", "1"],
                runner=lambda _: json.dumps(pr_json(1, checks=[cr("CI", status="IN_PROGRESS")])))
    result = json.loads(capsys.readouterr().out)
    assert rc != 0 and result["ci_status"] == "timeout" and result["poll_count"] == 2
    assert result["required_checks"] == [{"name": "CI", "status": "PENDING"}]


def test_pr_watch_query_error_is_unknown(capsys):
    m = _mod()
    def offline(_):
        raise OSError("offline")
    rc = m.main(["--pr", "1", "--expect-head", SHA, "--watch"], runner=offline)
    result = json.loads(capsys.readouterr().out)
    assert rc != 0 and result["ci_status"] == "unknown" and result["poll_count"] == 1


def test_pr_watch_missing_rollup_is_unknown(capsys):
    data = pr_json(1)
    del data["statusCheckRollup"]
    rc = _mod().main(["--pr", "1", "--expect-head", SHA, "--watch"],
                     runner=lambda _: json.dumps(data))
    assert rc != 0 and json.loads(capsys.readouterr().out)["ci_status"] == "unknown"
