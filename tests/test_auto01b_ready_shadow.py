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
CHECK = {"__typename": "CheckRun", "id": "run-1", "name": "build", "status": "COMPLETED",
         "conclusion": "SUCCESS", "isRequired": True, "checkSuite": {"app": {"databaseId": 42}}}
STATUS = {"__typename": "StatusContext", "id": "status-1", "context": "build", "state": "SUCCESS", "isRequired": True}


ROLLUP_CHECK_CASES = [
    pytest.param([CHECK, dict(STATUS, state=state)], False, id=f"run-success-status-{state}")
    for state in ("FAILURE", "PENDING", "ERROR")
] + [
    pytest.param([dict(CHECK, conclusion="FAILURE"), STATUS], False,
                 id="run-failure-status-success"),
    pytest.param([dict(CHECK, status="IN_PROGRESS", conclusion=None), STATUS], False,
                 id="run-pending-status-success"),
    pytest.param([CHECK, STATUS], True, id="both-success"),
    pytest.param([CHECK], True, id="run-only-success"),
    pytest.param([STATUS], True, id="status-only-success"),
    pytest.param([], False, id="no-sources"),
    pytest.param([CHECK, dict(CHECK, id="run-2", checkSuite={"app": {"databaseId": 99}}, conclusion="FAILURE")], False,
                 id="different-apps-mixed"),
    # Historical REST rows are absent: GitHub supplies the latest rollup sources.
    pytest.param([dict(CHECK, id="rerun-2")], True,
                 id="latest-run-success"),
    pytest.param([dict(CHECK, id="rerun-2", conclusion="FAILURE")], False,
                 id="latest-run-failure"),
    pytest.param([CHECK, dict(STATUS, id="status-2")], True,
                 id="latest-status-success"),
    pytest.param([CHECK, dict(STATUS, id="status-2", state="FAILURE")], False,
                 id="latest-status-failure"),
    pytest.param([dict(CHECK, conclusion="FAILURE"), dict(CHECK, id="run-2")], False,
                 id="different-workflows-same-app-failure-then-success"),
    pytest.param([dict(CHECK, status="IN_PROGRESS", conclusion=None), dict(CHECK, id="run-2")], False,
                 id="different-workflows-same-app-pending-then-success"),
    pytest.param([CHECK, dict(STATUS, context="Build", state="PENDING")], False, id="mixed-case-pending-status"),
    pytest.param([dict(STATUS, context="Build")], True, id="mixed-case-success-status"),
    pytest.param([dict(STATUS, context="Build", state="PENDING")], False, id="mixed-case-status-only-pending"),
    pytest.param([CHECK, dict(CHECK, id="advisory", name="optional", isRequired=False, conclusion="FAILURE")], True,
                 id="optional-failure"),
    pytest.param([CHECK, dict(STATUS, id="advisory", context="optional", isRequired=False, state="PENDING")], True,
                 id="optional-pending"),
    pytest.param([dict(CHECK, name="optional", isRequired=False)], False, id="required-name-absent"),
] + [
    pytest.param([dict(CHECK, conclusion=conclusion), STATUS], True,
                 id=f"run-{conclusion}-status-success")
    for conclusion in ("SKIPPED", "NEUTRAL")
]


ROLLUP_COUNT_CASES = [
    pytest.param(32, False, id="truncated"),
    pytest.param(31, True, id="complete"),
    pytest.param(30, False, id="overfull"),
    pytest.param(-1, False, id="negative-total"),
    pytest.param("missing", False, id="missing-total"),
    pytest.param(None, False, id="null-total"),
    pytest.param("31", False, id="string-total"),
    pytest.param(31.0, False, id="float-total"),
    pytest.param(True, False, id="bool-total"),
]


def rollup(nodes=None, *, head=HEAD, **connection):
    nodes = [CHECK] if nodes is None else nodes
    return {"data": {"repository": {"object": {"oid": head, "statusCheckRollup": {"contexts": {
        "nodes": nodes, "totalCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, **connection
    }}}}}}


def check_response(endpoint):
    if "/rules/branches/" in endpoint:
        return []
    if endpoint.startswith("head="):
        return rollup(head=endpoint.removeprefix("head="))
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
    # The exact-commit GraphQL connection still proves the required build succeeded.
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
    assert calls == [["gh", "pr", "list", "--repo", current.FRAMEWORK, "--state", "open", "--limit", "101", "--json", "number,state,isDraft,headRefOid,statusCheckRollup,author,headRefName,baseRefName"]]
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
        if mode == "missing" and args[1:3] == ["api", "graphql"]:
            return json.dumps(rollup([]))
        if mode in ("failed", "pending") and args[1:3] == ["api", "graphql"]:
            check = dict(CHECK, conclusion="FAILURE" if mode == "failed" else None,
                         status="COMPLETED" if mode == "failed" else "IN_PROGRESS")
            return json.dumps(rollup([check]))
        if check_response(args[-1]) is not None:
            return json.dumps(check_response(args[-1]))
        return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1", "body": f"ACCEPT for HEAD {HEAD}"})
    shadow = replace(REQUEST, consumers=(), ready=(ready(1),)).observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == (1 if mode == "checks_format" else 0)
    if mode == "api_failure":
        assert shadow["not_ready"][ready(1)[0]] == "required check set unverifiable"


@pytest.mark.parametrize("app", [None, -1])
@pytest.mark.parametrize("contexts,expected", ROLLUP_CHECK_CASES)
def test_unbound_required_check_requires_all_sources(scope_plan, app, contexts, expected):
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            return json.dumps([row(1)])
        if args[1:3] == ["pr", "view"]:
            return json.dumps(row(1))
        endpoint = args[-1]
        if "/protection/required_status_checks" in endpoint:
            return json.dumps({"checks": [{"context": "build", "app_id": app}]})
        if args[1:3] == ["api", "graphql"]:
            return json.dumps(rollup(contexts))
        checks = check_response(endpoint)
        if checks is not None:
            return json.dumps(checks)
        return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
                           "body": f"ACCEPT for HEAD {HEAD}"})
    shadow = replace(REQUEST, consumers=(), ready=(ready(1),)).observe(now=NOW, runner=runner, plan=scope_plan)["shadow"]
    assert shadow["ready"] == int(expected) and shadow["active"] == int(not expected)
    assert shadow["ready_prs"] == ([ready(1)[0]] if expected else [])
    assert shadow["not_ready"] == ({} if expected else {ready(1)[0]: "checks missing or not passing"})


@pytest.mark.parametrize("total_count,expected", ROLLUP_COUNT_CASES)
def test_ready_requires_complete_rollup(scope_plan, total_count, expected, monkeypatch):
    payload = rollup([CHECK] + [dict(STATUS, id=f"optional-{i}", context=f"optional-{i}", isRequired=False)
                                for i in range(30)])
    connection = payload["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
    if total_count == "missing":
        connection.pop("totalCount")
    else:
        connection["totalCount"] = total_count
    original = check_response
    calls = []
    def response(endpoint):
        if endpoint.startswith("head="):
            calls.append(endpoint)
            return payload
        return original(endpoint)
    monkeypatch.setattr("tests.test_auto01b_ready_shadow.check_response", response)
    shadow = run(scope_plan, [row(1)], [ready(1)])["shadow"]
    assert set(calls) == {f"head={HEAD}"}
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
        if args[1:3] == ["api", "graphql"]:
            # Requiredness comes from GitHub, including app binding.
            return json.dumps(rollup([dict(CHECK, isRequired=mode != "wrong_app")],
                                     totalCount=2 if mode == "truncated" else 1))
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
