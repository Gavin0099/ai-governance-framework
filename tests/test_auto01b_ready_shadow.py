"""Shadow queue behavior, based on the Owner's AUTO-01b acceptance criteria."""
from dataclasses import replace
import json
import subprocess

import pytest

from governance_tools import plan_current_state as current
from tests.test_auto01b_admission_scope import scope_plan, declaration
from tests.test_o300_wip import NOW, PR, REQUEST, CONSUMER
from tests.test_plan_current_state import plan

REPO = current.FRAMEWORK.casefold()
HEAD = "a" * 40
CHECK = {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}
RUN = {"id": 1, "name": "build", "status": "completed", "conclusion": "success", "app": {"id": 42}}


UNBOUND_CHECK_CASES = [
    pytest.param([RUN], [{"context": "build", "state": state}], False, id=f"run-success-status-{state}")
    for state in ("failure", "pending", "error")
] + [
    pytest.param([dict(RUN, conclusion="failure")], [{"context": "build", "state": "success"}], False,
                 id="run-failure-status-success"),
    pytest.param([dict(RUN, status="in_progress", conclusion=None)], [{"context": "build", "state": "success"}], False,
                 id="run-pending-status-success"),
    pytest.param([RUN], [{"context": "build", "state": "success"}], True, id="both-success"),
    pytest.param([RUN], [], True, id="run-only-success"),
    pytest.param([], [{"context": "build", "state": "success"}], True, id="status-only-success"),
    pytest.param([], [], False, id="no-sources"),
    pytest.param([RUN, dict(RUN, id=2, app={"id": 99}, conclusion="failure")], [], False,
                 id="different-apps-mixed"),
    pytest.param([dict(RUN, id=2), dict(RUN, conclusion="failure")], [], True,
                 id="latest-run-success"),
    pytest.param([RUN, dict(RUN, id=2, conclusion="failure")], [], False,
                 id="latest-run-failure"),
    pytest.param([RUN], [{"context": "build", "state": "success"}, {"context": "build", "state": "failure"}], True,
                 id="latest-status-success"),
    pytest.param([RUN], [{"context": "build", "state": "failure"}, {"context": "build", "state": "success"}], False,
                 id="latest-status-failure"),
] + [
    pytest.param([dict(RUN, conclusion=conclusion)], [{"context": "build", "state": "success"}], True,
                 id=f"run-{conclusion}-status-success")
    for conclusion in ("skipped", "neutral")
]


STATUS_COUNT_CASES = [
    pytest.param(31, False, id="truncated"),
    pytest.param(30, True, id="complete"),
    pytest.param("missing", False, id="missing-total"),
    pytest.param(None, False, id="null-total"),
    pytest.param("30", False, id="string-total"),
    pytest.param(30.0, False, id="float-total"),
    pytest.param(True, False, id="bool-total"),
]


def check_response(endpoint):
    if "/rules/branches/" in endpoint:
        return []
    if "/check-runs?" in endpoint:
        return {"total_count": 1, "check_runs": [RUN]}
    if endpoint.endswith("/status?per_page=100"):
        return {"total_count": 0, "statuses": []}
    return None


def ready(number):
    return (f"{REPO}#{number}", HEAD, f"https://github.com/{REPO}/pull/{number}#issuecomment-{number}")


def run(path, rows, entries, comments=None, **changes):
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps(rows)
        if args[1:3] == ["pr", "view"]:
            return json.dumps(next(item for item in rows if item["number"] == int(args[3])))
        if "/protection/required_status_checks" in args[-1]:
            return json.dumps({"contexts": ["build"]})
        if check_response(args[-1]) is not None:
            return json.dumps(check_response(args[-1]))
        number = int(args[-1].split("/")[-1])
        value = (comments or {}).get(number, {"issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
                                               "body": f"ACCEPT for HEAD `{HEAD}`"})
        if isinstance(value, Exception):
            raise value
        return json.dumps(value)
    request = replace(REQUEST, consumers=(), ready=tuple(entries), **changes)
    return request.admit("O300-new", None, now=NOW, runner=runner, plan=path)


def row(number, **changes):
    return dict(PR, number=number, baseRefName="main", mergeable="MERGEABLE", statusCheckRollup=[CHECK], **changes)


def test_default_old_and_restart(scope_plan):
    args = (scope_plan, [row(1), row(2)], [ready(1), ready(2)])
    result = run(*args)
    assert result == run(*args)
    assert result["global"] == 2 and not result["allowed"]
    assert result["shadow"]["active"] == 0 and result["shadow"]["ready"] == 2
    assert result["shadow"]["start_allowed"]


@pytest.mark.parametrize("changes", [{"headRefOid": "b" * 40}, {"isDraft": True}])
def test_not_ready(scope_plan, changes):
    item = row(1)
    item.update(changes)
    shadow = run(scope_plan, [item], [ready(1)])["shadow"]
    assert shadow["active"] == 1 and shadow["ready"] == 0 and shadow["not_ready"]


@pytest.mark.parametrize("mergeable", ["UNKNOWN", "CONFLICTING"])
def test_non_next_merge_readiness_does_not_require_mergeability(scope_plan, mergeable):
    item = row(1)
    item["mergeable"] = mergeable
    result = run(scope_plan, [item], [ready(1)])
    assert result["shadow"]["active"] == 0 and result["shadow"]["ready"] == 1
    assert not result["shadow"]["not_ready"]


@pytest.mark.parametrize("rollup", [[], None, [dict(CHECK, conclusion="FAILURE")],
                                   [dict(CHECK, status="IN_PROGRESS", conclusion=None)]])
def test_exact_head_required_checks_are_authoritative_over_rollup(scope_plan, rollup):
    item = row(1)
    item["statusCheckRollup"] = rollup
    # The exact-commit check-runs API still proves the required build succeeded.
    shadow = run(scope_plan, [item], [ready(1)])["shadow"]
    assert shadow["active"] == 0 and shadow["ready"] == 1 and not shadow["not_ready"]


@pytest.mark.parametrize("body,issue", [
    ("", 1), (f"ACCEPT for HEAD {HEAD}", 2), (f"ACCEPT for HEAD {'b' * 40}", 1),
    (f"ACCEPT_WITH_FIXES for HEAD {HEAD}", 1),
    (f"ACCEPT for HEAD {HEAD} CHANGES_REQUESTED", 1),
    (f"NOT ACCEPT for HEAD {HEAD}", 1), (f"Prose ACCEPT for HEAD {HEAD}", 1),
    (f"ACCEPT for HEAD {HEAD} is rejected", 1), (f"ACCEPT for HEAD `{HEAD}", 1),
])
def test_invalid_review(scope_plan, body, issue):
    comment = {"issue_url": f"https://api.github.com/repos/{REPO}/issues/{issue}", "body": body}
    shadow = run(scope_plan, [row(1)], [ready(1)], {1: comment})["shadow"]
    assert shadow["active"] == 1 and shadow["not_ready"]


@pytest.mark.parametrize("body", [f"**ACCEPT for HEAD `{HEAD}`**", f"ACCEPT for HEAD {HEAD}."])
def test_complete_verdict(scope_plan, body):
    comment = {"issue_url": f"https://api.github.com/repos/{REPO}/issues/1", "body": body}
    assert run(scope_plan, [row(1)], [ready(1)], {1: comment})["shadow"]["ready"] == 1


def test_base_drift_and_limits(scope_plan):
    items = [row(i) for i in range(1, 6)]
    items[0]["mergeStateStatus"] = "BEHIND"
    shadow = run(scope_plan, items, [ready(i) for i in range(1, 6)])["shadow"]
    assert shadow["ready"] == 4 and shadow["active"] == 1 and not shadow["start_allowed"]
    assert ready(5)[0] in shadow["not_ready"]
    shadow = run(scope_plan, items[:4], [ready(1)])["shadow"]
    assert shadow["active"] == 3 and not shadow["start_allowed"]


@pytest.mark.parametrize("entries,comments", [
    ([ready(1), ready(1)], {}), ([('bad', HEAD, 'bad')], {}),
    ([("other/repo#1", HEAD, "https://github.com/other/repo/pull/1#issuecomment-1")], {}),
    ([ready(1)], {1: subprocess.CalledProcessError(1, 'gh')}),
])
def test_unknown_is_shadow_only(scope_plan, entries, comments):
    result = run(scope_plan, [row(1)], entries, comments)
    assert result["global"] == 1 and result["allowed"]
    assert result["shadow"]["active"] == "UNKNOWN" and not result["shadow"]["start_allowed"]


def test_linked_and_parked(scope_plan):
    link = ("work", f"{REPO}#1", HEAD)
    result = run(scope_plan, [row(1)], [ready(1)], units=("work",), links=(link,))
    assert result["global"] == 1 and result["shadow"]["ready"] == 1 and result["shadow"]["active"] == 0
    result = run(scope_plan, [row(1)], [ready(1)], units=("work",), links=(link,),
                 parked=(("work", "Owner decision", "waiting", "2026-12-20T00:00Z"),))
    assert result["global"] == 0 and result["shadow"]["ready"] == 0 and result["shadow"]["active"] == 0


@pytest.mark.parametrize("failure", ["view", "comment"])
def test_shadow_exception_cannot_change_admission_or_live_calls(scope_plan, failure):
    calls = []
    def runner(args, *, timeout):
        calls.append(args)
        if args[1:3] == ["pr", "list"]:
            return json.dumps([row(1)])
        if failure == "view" or args[1] == "api":
            raise RuntimeError("shadow failure")
        return json.dumps(row(1))
    baseline = replace(REQUEST, consumers=()).admit("O300-new", None, now=NOW, runner=runner, plan=scope_plan)
    assert calls == [["gh", "pr", "list", "--repo", current.FRAMEWORK, "--state", "open", "--limit", "101", "--json", "number,state,isDraft,headRefOid,statusCheckRollup"]]
    result = replace(REQUEST, consumers=(), ready=(ready(1),)).admit("O300-new", None, now=NOW, runner=runner, plan=scope_plan)
    assert (result["global"], result["reason"], result["allowed"], result["decision"]) == (baseline["global"], baseline["reason"], baseline["allowed"], baseline["decision"])
    assert result["shadow"]["active"] == "UNKNOWN"


@pytest.mark.parametrize("mode", ["missing", "failed", "pending", "api_failure", "checks_format"])
def test_required_checks(scope_plan, mode):
    item = row(1)
    if mode == "missing":
        item["statusCheckRollup"] = [dict(CHECK, name="optional")]
    if mode == "pending":
        item["statusCheckRollup"] = [dict(CHECK, status="IN_PROGRESS")]
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps([item])
        if args[1:3] == ["pr", "view"]:
            return json.dumps(item)
        if "/protection/required_status_checks" in args[-1]:
            if mode == "api_failure":
                raise RuntimeError("unavailable")
            return json.dumps({"checks": [{"context": "build"}]} if mode == "checks_format" else {"contexts": ["build"]})
        if mode == "missing" and "/check-runs?" in args[-1]:
            return json.dumps({"total_count": 0, "check_runs": []})
        if mode in ("failed", "pending") and "/check-runs?" in args[-1]:
            run = dict(RUN, conclusion="failure" if mode == "failed" else None,
                       status="completed" if mode == "failed" else "in_progress")
            return json.dumps({"total_count": 1, "check_runs": [run]})
        if check_response(args[-1]) is not None:
            return json.dumps(check_response(args[-1]))
        return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1", "body": f"ACCEPT for HEAD {HEAD}"})
    shadow = replace(REQUEST, consumers=(), ready=(ready(1),)).observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == (1 if mode == "checks_format" else 0)
    if mode == "api_failure":
        assert shadow["not_ready"][ready(1)[0]] == "required check set unverifiable"


@pytest.mark.parametrize("app", [None, -1])
@pytest.mark.parametrize("runs,statuses,expected", UNBOUND_CHECK_CASES)
def test_unbound_required_check_requires_all_sources(scope_plan, app, runs, statuses, expected):
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps([row(1)])
        if args[1:3] == ["pr", "view"]:
            return json.dumps(row(1))
        endpoint = args[-1]
        if "/protection/required_status_checks" in endpoint:
            return json.dumps({"checks": [{"context": "build", "app_id": app}]})
        if "/check-runs?" in endpoint:
            return json.dumps({"total_count": len(runs), "check_runs": runs})
        if endpoint.endswith("/status?per_page=100"):
            # Combined statuses are newest first; an older state must not win.
            return json.dumps({"total_count": len(statuses), "statuses": statuses})
        checks = check_response(endpoint)
        if checks is not None:
            return json.dumps(checks)
        return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
                           "body": f"ACCEPT for HEAD {HEAD}"})
    shadow = replace(REQUEST, consumers=(), ready=(ready(1),)).observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == int(expected) and shadow["active"] == int(not expected)
    assert shadow["ready_prs"] == ([ready(1)[0]] if expected else [])
    assert shadow["not_ready"] == ({} if expected else {ready(1)[0]: "checks missing or not passing"})


@pytest.mark.parametrize("total_count,expected", STATUS_COUNT_CASES)
def test_ready_requires_complete_combined_statuses(scope_plan, total_count, expected, monkeypatch):
    # A required pending build status on page 2 must veto the green check run.
    payload = {"statuses": [{"context": f"optional-{i}", "state": "success"} for i in range(30)]}
    if total_count != "missing":
        payload["total_count"] = total_count
    original = check_response
    calls = []
    def response(endpoint):
        if "/status" in endpoint:
            calls.append(endpoint)
            return payload
        return original(endpoint)
    monkeypatch.setattr("tests.test_auto01b_ready_shadow.check_response", response)
    shadow = run(scope_plan, [row(1)], [ready(1)])["shadow"]
    assert set(calls) == {f"repos/{REPO}/commits/{HEAD}/status?per_page=100"}
    assert shadow["ready"] == int(expected) and shadow["active"] == int(not expected)
    assert shadow["ready_prs"] == ([ready(1)[0]] if expected else [])
    assert shadow["not_ready"] == ({} if expected else {ready(1)[0]: "required check set unverifiable"})


def test_incomplete_inventory_with_ready_is_unknown(scope_plan):
    result = run(scope_plan, [row(1)], [ready(1)], complete_at=None)
    assert result["global"] == result["shadow"]["active"] == "UNKNOWN"


def test_linked_publications_all_required(scope_plan):
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(declaration(current.FRAMEWORK), declaration(current.FRAMEWORK + ", " + CONSUMER)), encoding="utf-8")
    other = CONSUMER.casefold()
    links = (("work", REPO + "#1", HEAD), ("work", other + "#2", HEAD))
    entries = (ready(1), (other + "#2", HEAD, f"https://github.com/{other}/pull/2#issuecomment-2"))
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps([row(1 if args[4].casefold() == REPO else 2)])
        if args[1:3] == ["pr", "view"]:
            return json.dumps(row(int(args[3])))
        if "/protection/required_status_checks" in args[-1]:
            return json.dumps({"contexts": ["build"]})
        if check_response(args[-1]) is not None:
            return json.dumps(check_response(args[-1]))
        parts = args[-1].split("/")
        return json.dumps({"issue_url": f"https://api.github.com/repos/{parts[1]}/{parts[2]}/issues/{parts[-1]}", "body": f"ACCEPT for HEAD {HEAD}"})
    request = replace(REQUEST, units=("work",), links=links, ready=entries[:1])
    shadow = request.observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == 0 and shadow["active"] == 1
    assert shadow["not_ready"][entries[0][0]] == "linked candidate has a non-ready publication"
    shadow = replace(request, ready=entries).observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == 1 and shadow["active"] == 0 and len(shadow["ready_prs"]) == 2


@pytest.mark.parametrize("mode,expected", [("wrong_app", 0), ("rules_only", 0), ("protection_missing", 0), ("rules_fail", 0), ("both_fail", 0), ("truncated", 0), ("bound", 1)])
def test_bound_required_checks(scope_plan, mode, expected):
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps([row(1)])
        if args[1:3] == ["pr", "view"]:
            return json.dumps(row(1))
        endpoint = args[-1]
        if "/protection/required_status_checks" in endpoint:
            if mode in ("protection_missing", "both_fail"):
                raise subprocess.CalledProcessError(1, "gh")
            return json.dumps({"checks": [{"context": "build", "app_id": 99 if mode == "wrong_app" else 42}]})
        if "/rules/branches/" in endpoint:
            if mode in ("rules_fail", "both_fail"):
                raise subprocess.CalledProcessError(1, "gh")
            name = "other" if mode == "rules_only" else "build"
            return json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": name, "integration_id": 42}]}}])
        if "/check-runs?" in endpoint:
            return json.dumps({"total_count": 2 if mode == "truncated" else 1, "check_runs": [RUN]})
        return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1", "body": f"ACCEPT for HEAD {HEAD}"})
    shadow = replace(REQUEST, consumers=(), ready=(ready(1),)).observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == expected
    if mode in ("protection_missing", "rules_fail", "both_fail", "truncated"):
        assert shadow["not_ready"][ready(1)[0]] == "required check set unverifiable"


def test_head_changed_between_list_and_view(scope_plan):
    new_head = "b" * 40
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps([row(1)])
        if args[1:3] == ["pr", "view"]:
            item = row(1)
            item["headRefOid"] = new_head
            return json.dumps(item)
        if "/protection/required_status_checks" in args[-1]:
            return json.dumps({"contexts": ["build"]})
        if check_response(args[-1]) is not None:
            return json.dumps(check_response(args[-1]))
        return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1", "body": f"ACCEPT for HEAD {new_head}"})
    entry = (ready(1)[0], new_head, ready(1)[2])
    request = replace(REQUEST, consumers=(), units=("work",), links=(("work", ready(1)[0], HEAD),), ready=(entry,))
    result = request.observe(now=NOW, runner=runner, plan=scope_plan)
    assert result["global"] == 1 and result["shadow"]["ready"] == 0
    assert result["shadow"]["not_ready"][entry[0]] == "HEAD changed between observations"
