"""AUTO-01c part 2: #551 §§1.1–1.4, 1.9–1.10 and default-old §3.

All external observations are fake T0; real PLAN is read, never edited.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

from governance_tools import orchestrator_status as status, plan_current_state as current
from tests.test_auto01b_admission_scope import scope_plan
from tests.test_auto01b_ready_shadow import (
    CHECK, HEAD, REPO, STATUS, ROLLUP_COUNT_CASES, ROLLUP_CHECK_CASES, check_response, ready, rollup, row,
)
from tests.test_o300_wip import NOW, REQUEST
from tests.test_orchestrator_batch_status import make_packet
from tests.test_plan_current_state import plan


ON = "- 雙佇列：啟用；依據 2026-12-18 Owner 裁決。"
OFF = ON.replace("啟用", "停用")
BASE = "b" * 40
MERGE = "c" * 40
ROOT = Path(__file__).resolve().parents[1]


class T0:
    def __init__(self, count=0):
        self.rows = [row(i, baseRefOid=BASE) for i in range(1, count + 1)]
        self.calls = []
        self.responses = {}
        self.integration = "contains"
        self.dependency = {"number": 99, "state": "open", "merged": False, "merged_at": None,
                           "base": {"repo": {"full_name": REPO}}}

    def __call__(self, args, *, timeout):
        self.calls.append(args)
        endpoint = args[-1]
        cursor = next((arg.removeprefix("cursor=") for arg in args if arg.startswith("cursor=")), None)
        key = (endpoint, cursor) if (endpoint, cursor) in self.responses else endpoint
        if key in self.responses:
            value = self.responses[key]
            if isinstance(value, Exception):
                raise value
            return json.dumps(value)
        if args[1:3] == ["pr", "list"]:
            return json.dumps(self.rows)
        if args[1:3] == ["pr", "view"]:
            return json.dumps(next(r for r in self.rows if r["number"] == int(args[3])))
        if "/pulls/" in endpoint:
            return json.dumps(self.dependency)
        if "/compare/" in endpoint:
            return json.dumps({"base_commit": {"sha": BASE}, "merge_base_commit": {
                "sha": BASE if self.integration == "contains" else "d" * 40},
                "status": "ahead" if self.integration == "contains" else "diverged"})
        if "/git/ref/pull/" in endpoint:
            return json.dumps({"object": {"sha": MERGE}})
        if "/git/commits/" in endpoint:
            return json.dumps({"sha": MERGE, "parents": [{"sha": BASE}, {"sha": HEAD}]})
        if "/protection/required_status_checks" in endpoint:
            return json.dumps({"contexts": ["build"]})
        checks = check_response(endpoint)
        if checks is not None:
            return json.dumps(checks)
        if "/issues/comments/" in endpoint:
            number = endpoint.rsplit("/", 1)[1]
            return json.dumps({"issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
                               "body": f"ACCEPT for HEAD `{HEAD}`"})
        raise AssertionError(f"unexpected T0 query: {args}")


def switch(path, line=ON):
    text = path.read_text(encoding="utf-8")
    text = "\n".join(part for part in text.splitlines() if not part.startswith("- 雙佇列"))
    path.write_text(text + "\n" + line + "\n", encoding="utf-8")


def request(count=0, **changes):
    values = dict(consumers=(), ready=tuple(ready(i) for i in range(1, count + 1)))
    values.update(changes)
    return replace(REQUEST, **values)


def admit(path, fake, req=None):
    return (req or request(len(fake.rows))).admit("O300-new", None, now=NOW, runner=fake, plan=path)


@pytest.fixture
def dispatch_env(scope_plan, monkeypatch):
    originals = current._plan, current.wip_scope, current.wip_mode
    monkeypatch.setattr(current, "_plan", lambda _, now: originals[0](scope_plan, now))
    monkeypatch.setattr(current, "wip_scope", lambda _: originals[1](scope_plan))
    monkeypatch.setattr(current, "wip_mode", lambda _: originals[2](scope_plan))
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW
    monkeypatch.setattr(current, "datetime", Clock)
    return scope_plan


def invoke(packet, req, calls=None):
    calls = [] if calls is None else calls
    def dispatch(*args):
        calls.append(args)
        return {"status": "COMPLETED", "evidence_ref": "fixture"}
    result = status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                            authorize=lambda *_: True, dispatch=dispatch, o300=req)
    return result, calls


@pytest.mark.parametrize("line,mode,allowed", [("", "old", False), (OFF, "old", False), (ON, "dual", True)])
def test_switch_controls_live_but_keeps_shadow(scope_plan, line, mode, allowed):
    switch(scope_plan, line)
    result = admit(scope_plan, T0(2))
    assert result["mode"] == mode and "PLAN.md:" in result["mode_basis"]
    assert result["global"] == 2 and result["allowed"] is allowed
    assert result["shadow"]["active"] == 0 and result["shadow"]["ready"] == 2
    assert result["active"] == (0 if mode == "dual" else 2)


@pytest.mark.parametrize("line", ["- 雙佇列：啟用", ON + "\n" + ON, ON + "\n" + OFF,
                                  ON.replace("2026-12-18", "2026-02-30"),
                                  ON.replace("啟用", "yes"), ON.replace("- ", "  * "),
                                  ON.replace("：", ":")])
def test_invalid_switch_is_unknown_even_with_capacity(scope_plan, line):
    switch(scope_plan, line)
    result = admit(scope_plan, T0())
    assert result["mode"] == "UNKNOWN" and result["active"] == "UNKNOWN" and not result["allowed"]
    assert result["mode_basis"]


def test_unreadable_plan_is_unknown(tmp_path):
    result = admit(tmp_path / "absent", T0())
    assert result["mode"] == result["global"] == "UNKNOWN" and not result["allowed"]


def test_fenced_declaration_does_not_enable(scope_plan):
    switch(scope_plan, "```text\n" + ON + "\n```")
    assert admit(scope_plan, T0(2))["mode"] == "old"


@pytest.mark.parametrize("active,ready_count,allowed", [(0, 0, True), (1, 2, True), (2, 0, False),
                                                       (0, 3, True), (0, 4, False), (1, 4, False), (0, 5, False)])
def test_dual_capacity_boundaries(scope_plan, active, ready_count, allowed):
    switch(scope_plan)
    req = request(ready_count, units=tuple(f"local-{i}" for i in range(active)))
    result = admit(scope_plan, T0(ready_count), req)
    assert result["allowed"] is allowed
    assert result["active"] == active + max(0, ready_count - 4)
    assert result["ready"] == min(ready_count, 4)


@pytest.mark.parametrize("failure", ["review", "ci", "head", "api", "draft"])
def test_false_ready_stays_active_and_return_freezes(scope_plan, failure):
    switch(scope_plan)
    fake = T0(3)
    if failure == "review":
        fake.responses[f"repos/{REPO}/issues/comments/1"] = {"body": "", "issue_url": "wrong"}
    elif failure == "ci":
        fake.responses[f"head={HEAD}"] = rollup([])
    elif failure == "head":
        fake.rows[0]["headRefOid"] = "f" * 40
    elif failure == "draft":
        fake.rows[0]["isDraft"] = True
    else:
        fake.responses[f"repos/{REPO}/issues/comments/1"] = RuntimeError("offline")
    result = admit(scope_plan, fake, request(3, units=("local-1", "local-2")))
    assert not result["allowed"]
    if failure == "api":
        assert result["active"] == "UNKNOWN"
    else:
        assert result["active"] == (5 if failure == "ci" else 3)
        assert result["ready"] == (0 if failure == "ci" else 2)
        assert ready(1)[0] in result["shadow"]["not_ready"]


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("changes", [{"complete_at": None}, {"complete_at": "2026-12-14T02:54:59Z"},
                                     {"units": ("same=a", "same=b")},
                                     {"ready": (ready(1), ready(1))}])
def test_unknown_inventory_and_duplicate_identity(scope_plan, mode, changes):
    switch(scope_plan, ON if mode == "dual" else "")
    result = admit(scope_plan, T0(2), request(2, **changes))
    assert not result["allowed"]
    if "ready" not in changes:
        assert result["global"] == "UNKNOWN"
    else:
        assert result["shadow"]["active"] == "UNKNOWN"


@pytest.mark.parametrize("line", ["", OFF])
def test_rollback_restores_all_old_rules_and_does_not_write(scope_plan, tmp_path, line):
    switch(scope_plan)
    active = make_packet(tmp_path / "active", "old")
    req = request(3, units=(f"old={active}", "parked"),
                  parked=(("parked", "Owner decision", "paused", "2026-12-20T00:00Z"),))
    before = (active.parent / "run-state.md").read_bytes()
    dual = admit(scope_plan, T0(3), req)
    assert dual["allowed"] and dual["active"] == 1
    switch(scope_plan, line)
    old = admit(scope_plan, T0(3), req)
    assert old["mode"] == "old" and old["active"] == old["global"] == 4 and old["ready"] == 0
    assert not old["allowed"]
    finish = replace(req, start=None, finish="old")
    result = finish.admit("old", active.resolve(), now=NOW, runner=T0(3), plan=scope_plan)
    assert result["allowed"] and result["decision"] == "finish"
    assert not replace(req, complete_at=None).admit("O300-new", None, now=NOW, runner=T0(3), plan=scope_plan)["allowed"]
    expired = replace(req, parked=(("parked", "Owner", "paused", "2026-12-01T00:00Z"),))
    assert admit(scope_plan, T0(3), expired)["global"] == "UNKNOWN"
    assert before == (active.parent / "run-state.md").read_bytes()


@pytest.mark.parametrize("integration", ["contains", "merge"])
@pytest.mark.parametrize("mergeable", ["MERGEABLE", "UNKNOWN", "CONFLICTING"])
def test_next_merge_refresh_positive_and_base_drift(scope_plan, integration, mergeable):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = integration
    for item in fake.rows:
        item["mergeStateStatus"] = "BEHIND"
    req = request(2, units=("local",), next_merge=ready(1)[0])
    before = admit(scope_plan, fake, req)
    fake.rows[1]["mergeable"] = mergeable
    fake.calls.clear()
    result = admit(scope_plan, fake, req)
    assert result == before
    assert result["allowed"] and result["active"] == 1 and result["ready"] == 2
    assert result["shadow"]["ready_prs"] == [ready(1)[0], ready(2)[0]]
    comparisons = [args[-1] for args in fake.calls if "/compare/" in args[-1]]
    assert len(comparisons) == 1
    assert not any("pull/2/merge" in args[-1] for args in fake.calls)


@pytest.mark.parametrize("failure", ["conflicting", "unknown", "missing_base", "compare_missing", "missing_ref", "wrong_parents", "ci_missing", "ci_failed", "base_changed"])
def test_next_merge_refresh_failure_returns_only_that_candidate(scope_plan, failure):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    if failure in ("conflicting", "unknown"):
        fake.rows[0]["mergeable"] = failure.upper()
    elif failure == "missing_base":
        fake.rows[0].pop("baseRefOid")
    elif failure == "compare_missing":
        fake.responses[f"repos/{REPO}/compare/{BASE}...{HEAD}"] = {}
    elif failure == "missing_ref":
        fake.responses[f"repos/{REPO}/git/ref/pull/1/merge"] = FileNotFoundError("missing refresh")
    elif failure == "wrong_parents":
        fake.responses[f"repos/{REPO}/git/commits/{MERGE}"] = {"sha": MERGE, "parents": [{"sha": "e" * 40}, {"sha": HEAD}]}
    elif failure.startswith("ci_"):
        contexts = [] if failure == "ci_missing" else [dict(CHECK, conclusion="FAILURE")]
        fake.responses[f"head={MERGE}"] = rollup(contexts, head=MERGE)
    else:
        source = fake
        original = source.__call__
        def changing(args, **kwargs):
            result = original(args, **kwargs)
            if args[1:3] == ["pr", "view"] and args[-1] == "number,state,headRefOid,baseRefOid":
                return json.dumps(dict(source.rows[0], baseRefOid="e" * 40))
            return result
        fake = changing
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0]))
    assert result["active"] == 2 and result["ready"] == 1 and not result["allowed"]
    assert result["shadow"]["ready_prs"] == [ready(2)[0]]


@pytest.mark.parametrize("app", [None, -1])
@pytest.mark.parametrize("contexts,expected", ROLLUP_CHECK_CASES)
def test_next_merge_unbound_required_check_requires_all_sources(scope_plan, app, contexts, expected):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "build", "app_id": app}]}
    # HEAD remains green: only the tested merge commit has these sources.
    fake.responses[f"head={MERGE}"] = rollup(contexts, head=MERGE)
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0]))
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else 1) and result["active"] == (1 if expected else 2)
    assert result["shadow"]["ready_prs"] == ([ready(1)[0], ready(2)[0]] if expected else [ready(2)[0]])
    assert result["shadow"]["not_ready"] == ({} if expected else {ready(1)[0]: "merge-time refresh failed or missing"})
    assert any(args[1:3] == ["api", "graphql"] and args[-1] == f"head={MERGE}" for args in fake.calls)


@pytest.mark.parametrize("total_count,expected", ROLLUP_COUNT_CASES)
def test_next_merge_requires_complete_rollup(scope_plan, total_count, expected):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    endpoint = f"head={MERGE}"
    # HEAD is green; only the tested merge commit has a potentially hidden build status.
    payload = rollup([CHECK] + [dict(STATUS, id=f"optional-{i}", context=f"optional-{i}", isRequired=False)
                                for i in range(30)], head=MERGE)
    connection = payload["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
    if total_count == "missing":
        connection.pop("totalCount")
    else:
        connection["totalCount"] = total_count
    fake.responses[endpoint] = payload
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0]))
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else 1) and result["active"] == (1 if expected else 2)
    assert result["shadow"]["ready_prs"] == ([ready(1)[0], ready(2)[0]] if expected else [ready(2)[0]])
    assert result["shadow"]["not_ready"] == ({} if expected else {ready(1)[0]: "merge-time refresh failed or missing"})
    assert endpoint in [args[-1] for args in fake.calls]


@pytest.mark.parametrize("next_merge", [False, True])
@pytest.mark.parametrize("failure", ["offline", "empty", "null-nodes", "missing-state", "graphql-error"])
def test_rollup_unverifiable_never_readies(scope_plan, next_merge, failure):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    commit = MERGE if next_merge else HEAD
    payload = rollup(head=commit)
    if failure == "offline":
        payload = RuntimeError("offline")
    elif failure == "empty":
        payload = {}
    elif failure == "graphql-error":
        payload["errors"] = [{"message": "partial response"}]
    else:
        connection = payload["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
        connection["nodes"] = None if failure == "null-nodes" else [
            {key: value for key, value in STATUS.items() if key != "state"}]
    fake.responses[f"head={commit}"] = payload
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))
    assert not result["allowed"]
    assert result["ready"] == (1 if next_merge else 0) and result["active"] == (2 if next_merge else 3)
    assert result["shadow"]["not_ready"][ready(1)[0]] == (
        "merge-time refresh failed or missing" if next_merge else "required check set unverifiable")


@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "tested-merge"])
@pytest.mark.parametrize("contexts,ready_expected,merge_expected", [
    pytest.param([dict(CHECK, conclusion="FAILURE"), dict(CHECK, id="workflow-2")], False, False,
                 id="same-app-workflows-failure-success"),
    pytest.param([dict(CHECK, status="IN_PROGRESS", conclusion=None), dict(CHECK, id="workflow-2")], False, False,
                 id="same-app-workflows-pending-success"),
    pytest.param([CHECK, dict(STATUS, state="PENDING")], False, True, id="bound-app-status-pending"),
    pytest.param([STATUS], False, False, id="bound-app-status-only-success"),
    pytest.param([CHECK, dict(STATUS, context="Build", state="PENDING")], False, True, id="mixed-case-pending"),
    pytest.param([dict(STATUS, context="Build")], False, False, id="mixed-case-status-only-success"),
    pytest.param([CHECK, STATUS], True, True, id="all-required-success"),
    pytest.param([CHECK, dict(CHECK, id="advisory", name="optional", isRequired=False, conclusion="FAILURE")], True, True,
                 id="optional-failure"),
    pytest.param([dict(CHECK, name="other")], False, False, id="required-name-absent"),
])
def test_bound_rollup_regressions_at_both_admission_paths(scope_plan, next_merge, contexts, ready_expected, merge_expected):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "build", "app_id": 42}]}
    commit = MERGE if next_merge else HEAD
    fake.responses[f"head={commit}"] = rollup(contexts, head=commit)
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))
    expected = merge_expected if next_merge else ready_expected
    assert result["allowed"] is expected
    rejected_ready = 1 if next_merge else 0
    assert result["ready"] == (2 if expected else rejected_ready)
    assert result["active"] == (1 if expected else 3 - rejected_ready)
    graphql = [args for args in fake.calls if args[1:3] == ["api", "graphql"]]
    assert graphql and all("number=1" in args or "number=2" in args for args in graphql)
    assert any(f"head={commit}" in args and f"merge={str(next_merge).lower()}" in args for args in graphql)
    assert not any("/check-runs" in args[-1] or "/status?" in args[-1] for args in fake.calls)


@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "tested-merge"])
@pytest.mark.parametrize("apps,ready_expected,merge_expected", [
    pytest.param([(42, True)], False, False, id="missing-ruleset-app"),
    pytest.param([(99, True)], False, False, id="missing-protection-app"),
    pytest.param([(42, True), (99, True)], True, True, id="both-apps-mixed-case"),
    pytest.param([(42, True), (99, False)], False, True, id="ready-requires-each-app-marked-required"),
])
def test_required_app_identities_are_checked_individually(scope_plan, next_merge, apps, ready_expected, merge_expected):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "Build", "app_id": 42}]}
    fake.responses[f"repos/{REPO}/rules/branches/main?per_page=100"] = [{
        "type": "required_status_checks",
        "parameters": {"required_status_checks": [{"context": "bUiLd", "integration_id": 99}]}}]
    # A valid HEAD lets --next-merge reach the separate merge-commit check.
    fake.responses[f"head={HEAD}"] = rollup([
        CHECK, dict(CHECK, id="app-99", checkSuite={"app": {"databaseId": 99}})])
    commit = MERGE if next_merge else HEAD
    fake.responses[f"head={commit}"] = rollup([
        dict(CHECK, id=f"app-{app}", name="BUILD", isRequired=is_required,
             checkSuite={"app": {"databaseId": app}}) for app, is_required in apps
    ], head=commit)
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))
    expected = merge_expected if next_merge else ready_expected
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else int(next_merge))
    assert result["active"] == (1 if expected else 3 - int(next_merge))
    assert result["shadow"]["not_ready"] == ({} if expected else {
        ready(i)[0]: "merge-time refresh failed or missing" if next_merge else "checks missing or not passing"
        for i in ([1] if next_merge else [1, 2])})
    assert any(f"head={commit}" in args and f"merge={str(next_merge).lower()}" in args for args in fake.calls)


@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "tested-merge"])
@pytest.mark.parametrize("state", ["FAILURE", "PENDING", "ERROR"])
def test_bound_rollup_ignores_unattributed_status_failures(scope_plan, next_merge, state):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "BUILD", "app_id": 42}]}
    commit = MERGE if next_merge else HEAD
    fake.responses[f"head={commit}"] = rollup([
        dict(CHECK, name="Build"), dict(STATUS, context="bUiLd", state=state, isRequired=False)
    ], head=commit)
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))
    assert result["allowed"] and result["ready"] == 2 and result["active"] == 1
    assert result["shadow"]["not_ready"] == {}


@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "tested-merge"])
@pytest.mark.parametrize("page2", ["success", "pending", "offline", "graphql-error", "no-cursor", "loop",
                                   "empty-page", "truncated", "changed-total", "duplicate", "wrong-commit"])
def test_rollup_pagination_must_finish_before_admission(scope_plan, next_merge, page2):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    commit = MERGE if next_merge else HEAD
    endpoint = f"head={commit}"
    first = rollup(head=commit, totalCount=2, pageInfo={"hasNextPage": True, "endCursor": "page-2"})
    second = rollup([STATUS], head=commit, totalCount=2)
    if page2 == "pending":
        second = rollup([dict(STATUS, state="PENDING")], head=commit, totalCount=2)
    elif page2 == "offline":
        second = RuntimeError("page 2 offline")
    elif page2 == "graphql-error":
        second["errors"] = [{"message": "page 2 partial response"}]
    elif page2 == "no-cursor":
        first = rollup(head=commit, totalCount=2, pageInfo={"hasNextPage": True, "endCursor": None})
    elif page2 == "loop":
        second = rollup([STATUS], head=commit, totalCount=2,
                        pageInfo={"hasNextPage": True, "endCursor": "page-2"})
    elif page2 == "empty-page":
        second = rollup([], head=commit, totalCount=2,
                        pageInfo={"hasNextPage": True, "endCursor": "page-3"})
    elif page2 == "truncated":
        # Even an apparently matching count cannot excuse an unfinished pageInfo.
        second = rollup([STATUS], head=commit, totalCount=2,
                        pageInfo={"hasNextPage": True, "endCursor": "page-3"})
        fake.responses[(endpoint, "page-3")] = RuntimeError("not retrieved")
    elif page2 == "changed-total":
        second = rollup([STATUS], head=commit, totalCount=3)
    elif page2 == "duplicate":
        second = rollup([CHECK], head=commit, totalCount=2)
    elif page2 == "wrong-commit":
        second = rollup([STATUS], head=BASE, totalCount=2)
    fake.responses[endpoint] = first
    fake.responses[(endpoint, "page-2")] = second
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))
    expected = page2 == "success"
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else int(next_merge))
    pages = [args for args in fake.calls if args[1:3] == ["api", "graphql"] and args[-1] == endpoint]
    assert any("cursor=page-2" in args for args in pages) is (page2 != "no-cursor")
    assert len(pages) <= (3 if next_merge else 6)


@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "tested-merge"])
def test_rollup_bound_app_ignores_another_apps_failed_run(scope_plan, next_merge):
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "build", "app_id": 42}]}
    commit = MERGE if next_merge else HEAD
    fake.responses[f"head={commit}"] = rollup([
        CHECK, dict(CHECK, id="app-99", isRequired=False, conclusion="FAILURE", checkSuite={"app": {"databaseId": 99}})
    ], head=commit)
    assert admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))["allowed"]


@pytest.mark.parametrize("contexts,expected", [
    ([dict(CHECK, isRequired=False)], False),
    ([CHECK, dict(STATUS, context="build", isRequired=False, state="FAILURE")], True),
    ([CHECK, dict(STATUS, context="extra-required", state="FAILURE")], False),
])
def test_ready_obeys_github_requiredness(scope_plan, contexts, expected):
    switch(scope_plan)
    fake = T0(2)
    fake.responses[f"head={HEAD}"] = rollup(contexts)
    assert admit(scope_plan, fake, request(2, units=("local",)))["allowed"] is expected


@pytest.mark.parametrize("run_status,conclusion,expected", [
    ("COMPLETED", "SUCCESS", True), ("COMPLETED", "SKIPPED", True), ("COMPLETED", "NEUTRAL", True),
    ("COMPLETED", "FAILURE", False), ("IN_PROGRESS", None, False),
])
def test_bound_required_check_uses_only_bound_app(scope_plan, run_status, conclusion, expected):
    switch(scope_plan)
    fake = T0(1)
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "build", "app_id": 42}]}
    contexts = [dict(CHECK, status=run_status, conclusion=conclusion),
                dict(CHECK, id="other-app", checkSuite={"app": {"databaseId": 99}}, isRequired=False,
                     conclusion="FAILURE" if expected else "SUCCESS")]
    fake.responses[f"head={HEAD}"] = rollup(contexts)
    result = admit(scope_plan, fake, request(1, units=("local",)))
    assert result["allowed"] is expected and result["ready"] == int(expected)
    assert not any("/status" in args[-1] for args in fake.calls)


@pytest.mark.parametrize("advisory", [dict(CHECK, name="advisory", conclusion="FAILURE"),
                                     dict(CHECK, name="advisory", status="IN_PROGRESS", conclusion=None)])
def test_advisory_checks_do_not_veto_ready_or_start(scope_plan, advisory):
    switch(scope_plan)
    fake = T0(2)
    for item in fake.rows:
        item["statusCheckRollup"].append(advisory)
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "build", "app_id": 42}]}
    fake.responses[f"repos/{REPO}/rules/branches/main?per_page=100"] = [{"type": "required_status_checks",
        "parameters": {"required_status_checks": [{"context": "build", "integration_id": 42}]}}]
    fake.responses[f"head={HEAD}"] = rollup([CHECK, dict(advisory, id="advisory", isRequired=False)])
    result = admit(scope_plan, fake, request(2, units=("local",)))
    assert result["allowed"] and result["active"] == 1 and result["ready"] == 2


@pytest.mark.parametrize("failure", ["failed", "pending", "missing", "wrong_app", "empty_set",
                                    "protection_unreadable", "rules_unreadable", "checks_unreadable"])
def test_required_checks_fail_closed_despite_green_rollup(scope_plan, failure):
    switch(scope_plan)
    fake = T0(1)
    protection = f"repos/{REPO}/branches/main/protection/required_status_checks"
    rules = f"repos/{REPO}/rules/branches/main?per_page=100"
    checks = f"head={HEAD}"
    fake.responses[protection] = {"checks": [{"context": "build", "app_id": 42}]}
    if failure in ("failed", "pending", "missing", "wrong_app"):
        check = dict(CHECK)
        if failure == "failed":
            check["conclusion"] = "FAILURE"
        elif failure == "pending":
            check.update(status="IN_PROGRESS", conclusion=None)
        elif failure == "wrong_app":
            check.update(checkSuite={"app": {"databaseId": 99}}, isRequired=False)
        contexts = [] if failure == "missing" else [check]
        fake.responses[checks] = rollup(contexts)
    elif failure == "empty_set":
        fake.responses[protection] = {"checks": []}
    else:
        endpoint = {"protection_unreadable": protection, "rules_unreadable": rules,
                    "checks_unreadable": checks}[failure]
        fake.responses[endpoint] = RuntimeError("unavailable")
    result = admit(scope_plan, fake, request(1, units=("local",)))
    assert not result["allowed"] and result["active"] == 2 and result["ready"] == 0
    assert ready(1)[0] in result["shadow"]["not_ready"]


@pytest.mark.parametrize("next_merge", [False, True])
@pytest.mark.parametrize("rule_count,complete", [(99, True), (100, False)])
def test_branch_rules_full_page_is_unverifiable(scope_plan, next_merge, rule_count, complete):
    # The rules endpoint has no total count: a full page may hide a required
    # rule on page 2, so neither Ready nor the merge-time refresh may pass.
    switch(scope_plan)
    fake = T0(2)
    fake.integration = "merge"
    fake.responses[f"repos/{REPO}/branches/main/protection/required_status_checks"] = {
        "checks": [{"context": "build", "app_id": 42}]}
    filler = [{"type": "deletion", "parameters": {}} for _ in range(rule_count - 1)]
    fake.responses[f"repos/{REPO}/rules/branches/main?per_page=100"] = filler + [
        {"type": "required_status_checks",
         "parameters": {"required_status_checks": [{"context": "build", "integration_id": 42}]}}]
    result = admit(scope_plan, fake, request(2, units=("local",), next_merge=ready(1)[0] if next_merge else None))
    if complete:
        assert result["ready"] == 2 and result["shadow"]["not_ready"] == {}
    else:
        assert result["ready"] == 0 and not result["allowed"]
        assert all(reason == "required check set unverifiable"
                   for reason in result["shadow"]["not_ready"].values())


@pytest.mark.parametrize("change,allowed", [("unknown", True), ("conflicting", True),
                                          ("advisory_failed", True), ("advisory_pending", True),
                                          ("next_conflicting", False), ("required_failed", False)])
def test_ready_semantics_at_actual_dispatch_boundary(dispatch_env, tmp_path, monkeypatch, change, allowed):
    switch(dispatch_env)
    fake = T0(2)
    if change in ("unknown", "conflicting"):
        fake.rows[1]["mergeable"] = change.upper()
    elif change == "next_conflicting":
        fake.rows[0]["mergeable"] = "CONFLICTING"
    elif change == "required_failed":
        fake.responses[f"head={HEAD}"] = rollup([dict(CHECK, conclusion="FAILURE")])
    else:
        advisory = dict(CHECK, name="advisory", conclusion="FAILURE" if change == "advisory_failed" else None,
                        status="COMPLETED" if change == "advisory_failed" else "IN_PROGRESS")
        fake.rows[1]["statusCheckRollup"].append(advisory)
    monkeypatch.setattr(current.t0, "_runner", fake)
    packet = make_packet(tmp_path / "new", "O300-new")
    before = (packet.parent / "run-state.md").read_bytes()
    result, calls = invoke(packet, request(2, units=("local",), next_merge=ready(1)[0]))
    assert result["wip"]["allowed"] is allowed
    assert len(calls) == (2 if allowed else 0)
    if allowed:
        assert result["wip"]["active"] == 1 and result["wip"]["ready"] == 2
    else:
        assert result["status"] == "HOLD" and before == (packet.parent / "run-state.md").read_bytes()


@pytest.mark.parametrize("next_merge", ["bad", f"{REPO}#99"])
def test_unknown_next_merge_never_releases_capacity(scope_plan, next_merge):
    switch(scope_plan)
    result = admit(scope_plan, T0(2), request(2, next_merge=next_merge))
    assert result["active"] == "UNKNOWN" and not result["allowed"]


@pytest.mark.parametrize("mode", [ON, ""])
@pytest.mark.parametrize("dep_state,allowed", [("merged", True), ("ready", False), ("closed", False), ("missing", False), ("wrong_pr", False)])
def test_merged_dependency_at_actual_dispatch_boundary(dispatch_env, tmp_path, monkeypatch, mode, dep_state, allowed):
    switch(dispatch_env, mode)
    fake = T0(1)
    if dep_state == "merged":
        fake.dependency.update(state="closed", merged=True, merged_at="2026-12-14T02:00:00Z")
    elif dep_state == "closed":
        fake.dependency.update(state="closed")
    elif dep_state == "missing":
        fake.responses[f"repos/{REPO}/pulls/99"] = RuntimeError("offline")
    elif dep_state == "wrong_pr":
        fake.dependency.update(number=98, state="closed", merged=True, merged_at="2026-12-14T02:00:00Z")
    monkeypatch.setattr(current.t0, "_runner", fake)
    packet = make_packet(tmp_path / "new", "O300-new")
    packet.write_text(packet.read_text(encoding="utf-8").replace("## identity\n", f"## identity\n- depends_on_merged: {REPO}#99\n"), encoding="utf-8")
    before = (packet.parent / "run-state.md").read_bytes()
    # The depended-on PR is itself fully Ready and still cannot satisfy a merge dependency.
    fake.rows[0]["number"] = 99
    req = request(0, ready=(ready(99),))
    result, calls = invoke(packet, req)
    assert bool(calls) is allowed
    if not allowed:
        assert result["status"] == "HOLD" and before == (packet.parent / "run-state.md").read_bytes()


@pytest.mark.parametrize("field", ["- depends_on_merged:", "  * DEPENDS_ON_MERGED:", "+ `depends_on_merged`:"])
def test_dependency_bullet_forms(tmp_path, field):
    packet = make_packet(tmp_path, "generic")
    document = packet.read_text(encoding="utf-8").replace("## identity\n", f"## identity\n{field} {REPO}#99\n")
    assert status._packet(document)[1]["depends_on_merged"] == f"{REPO}#99"


@pytest.mark.parametrize("declaration", ["- depends_on_merged: bad", f"- depends_on_merged {REPO}#1",
                                       f"- depends_on_merged: {REPO}#0", f"- depends_on_merged: {REPO}#1, other/repo#2",
                                       f"- depends_on_merged: {REPO}#1\n+ DEPENDS_ON_MERGED: {REPO}#2"])
def test_bad_dependency_rejected_without_state_or_dispatch(tmp_path, declaration):
    packet = make_packet(tmp_path, "generic")
    packet.write_text(packet.read_text(encoding="utf-8").replace("## identity\n", "## identity\n" + declaration + "\n"), encoding="utf-8")
    before = (packet.parent / "run-state.md").read_bytes()
    calls = []
    with pytest.raises(ValueError, match="depends_on_merged"):
        invoke(packet, None, calls)
    assert not calls and before == (packet.parent / "run-state.md").read_bytes()


def test_dependency_mentions_and_routing_json_are_not_declarations(tmp_path):
    packet = make_packet(tmp_path, "generic")
    document = packet.read_text(encoding="utf-8").replace("## identity\n", f"## identity\n<!-- depends_on_merged: {REPO}#1 -->\ndepends_on_merged: bad\n- purpose: depends_on_merged\n")
    document = document.replace('"run_state":', '"depends_on_merged": "bad", "run_state":')
    assert "depends_on_merged" not in status._packet(document)[1]


@pytest.mark.parametrize("attempt_status", ["RESERVED", "HOLD"])
def test_restart_unknown_effect_stays_active_and_never_redispatches(dispatch_env, tmp_path, monkeypatch, attempt_status):
    switch(dispatch_env)
    fake = T0(1)
    monkeypatch.setattr(current.t0, "_runner", fake)
    active = make_packet(tmp_path / "active", "active", (("build", attempt_status),))
    # Persisted ledger/receipt remain authoritative after a new Controller invocation.
    receipt = active.parent / ("dispatch-" + f"{1:032x}" + ".json")
    receipt.write_text(json.dumps({"attempt_id": f"{1:032x}", "status": "COMPLETED"}), encoding="utf-8")
    req = request(1, units=(f"active={active}", "local"), links=(("active", ready(1)[0], HEAD),))
    before = {p.name: p.read_bytes() for p in active.parent.iterdir()}
    first = admit(dispatch_env, fake, req)
    second = admit(dispatch_env, T0(1), replace(req))
    assert first == second and first["active"] == 2 and first["ready"] == 0 and not first["allowed"]
    finish = replace(req, start=None, finish="active")
    result, calls = invoke(active, finish)
    assert not calls and result["wip"]["decision"] == "finish"
    assert all((active.parent / name).read_bytes() == value for name, value in before.items())


def test_restart_completed_packet_does_not_admit_or_dispatch_again(dispatch_env, tmp_path, monkeypatch):
    switch(dispatch_env)
    monkeypatch.setattr(current.t0, "_runner", T0())
    packet = make_packet(tmp_path / "new", "O300-new")
    result, calls = invoke(packet, request())
    assert len(calls) == 2 and result["wip"]["allowed"]
    before = (packet.parent / "run-state.md").read_bytes()
    again, calls = invoke(packet, replace(request()))
    assert not calls and not again["wip"]["allowed"] and "already admitted" in again["wip"]["decision"]
    finish = request(start=None, finish="O300-new", units=(f"O300-new={packet}",))
    result, calls = invoke(packet, finish)
    assert not calls and result["wip"]["decision"] == "finish"
    assert before == (packet.parent / "run-state.md").read_bytes()


def test_completed_local_packet_can_be_ready(scope_plan, tmp_path):
    switch(scope_plan)
    active = make_packet(tmp_path / "active", "active", (("build", "COMPLETED"), ("verify", "COMPLETED")))
    req = request(1, units=(f"active={active}",), links=(("active", ready(1)[0], HEAD),))
    result = admit(scope_plan, T0(1), req)
    assert result["ready"] == 1 and result["active"] == 0 and result["allowed"]


def test_concurrent_start_uses_existing_run_state_lock(dispatch_env, tmp_path, monkeypatch):
    switch(dispatch_env)
    monkeypatch.setattr(current.t0, "_runner", T0())
    packet = make_packet(tmp_path / "new", "O300-new")
    reserved, release = Event(), Event()
    calls = []
    def dispatch(*args):
        calls.append(args)
        reserved.set()
        assert release.wait(20)
        return {"status": "COMPLETED", "evidence_ref": "fixture"}
    def start():
        return status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                              authorize=lambda *_: True, dispatch=dispatch, o300=request())
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(start)
        try:
            assert reserved.wait(20)
            second, duplicate_calls = invoke(packet, request())
            assert not duplicate_calls and not second["wip"]["allowed"]
            assert "already admitted" in second["wip"]["decision"]
        finally:
            release.set()
        assert pending.result(timeout=20)["wip"]["allowed"]
    assert len(calls) == 2 and len({call[3] for call in calls}) == 2


def test_fresh_controller_process_reconstructs_admission_and_dispatch(scope_plan, tmp_path):
    switch(scope_plan)
    packet = make_packet(tmp_path / "new", "O300-new")
    script = """
import json, sys
from datetime import datetime
from pathlib import Path
from governance_tools import plan_current_state as current
from tests.test_auto01c_dual_queue import T0, request, invoke, NOW
plan, packet = map(Path, sys.argv[1:3])
read_plan, read_scope, read_mode = current._plan, current.wip_scope, current.wip_mode
current._plan = lambda _, now: read_plan(plan, now)
current.wip_scope = lambda _: read_scope(plan)
current.wip_mode = lambda _: read_mode(plan)
class Clock(datetime):
    @classmethod
    def now(cls, tz):
        return NOW
current.datetime = Clock
current.t0._runner = T0()
req = request() if sys.argv[3] == 'start' else request(start=None, finish='O300-new', units=(f'O300-new={packet}',))
result, calls = invoke(packet, req)
print(json.dumps({'result': result, 'dispatch_count': len(calls)}, sort_keys=True))
"""
    def fresh(action):
        result = subprocess.run([sys.executable, "-c", script, str(scope_plan), str(packet), action],
                                cwd=ROOT, capture_output=True, text=True, check=True, timeout=30)
        return json.loads(result.stdout)
    first = fresh("start")
    assert first["dispatch_count"] == 2 and first["result"]["wip"]["allowed"]
    before = (packet.parent / "run-state.md").read_bytes()
    second, third = fresh("start"), fresh("start")
    assert second == third and second["dispatch_count"] == 0 and not second["result"]["wip"]["allowed"]
    finish = fresh("finish")
    assert finish["dispatch_count"] == 0 and finish["result"]["wip"]["decision"] == "finish"
    assert before == (packet.parent / "run-state.md").read_bytes()


@pytest.mark.parametrize("count", [0, 1, 2, 3])
@pytest.mark.parametrize("shadow_failure", [False, True])
def test_real_plan_default_old_matches_pre_shadow_rules(count, shadow_failure):
    path = ROOT / "PLAN.md"
    before = path.read_bytes()
    instant = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)
    fake = T0(count)
    req = replace(request(count), complete_at=instant.isoformat())
    if shadow_failure and count:
        fake.responses[f"repos/{REPO}/issues/comments/1"] = RuntimeError("shadow offline")
    result = req.admit("O300-new", None, now=instant, runner=fake, plan=path)
    assert result["mode"] == "old" and "default-old" in result["mode_basis"]
    # Frozen old rule: complete inventory = each unmatched open PR; start iff count < 2.
    assert (result["global"], result["reason"], result["allowed"], result["decision"]) == (
        count, "", count < 2, "start" if count < 2 else "no confirmed capacity")
    assert path.read_bytes() == before


def test_cli_reuses_inventory_and_mode_source(scope_plan):
    switch(scope_plan)
    parser = argparse.ArgumentParser()
    current.add_o300_arguments(parser)
    args = parser.parse_args(["--next-merge", ready(1)[0], "--ready", *ready(1)])
    req = current.o300_request(args)
    assert req.next_merge == ready(1)[0] and req.ready == (list(ready(1)),)


def test_snapshot_change_cannot_mix_mode_and_inventory(scope_plan):
    switch(scope_plan)
    fake = T0()
    def runner(args, **kwargs):
        switch(scope_plan, OFF)
        return fake(args, **kwargs)
    result = admit(scope_plan, runner, request())
    assert not result["allowed"] and result["mode"] == result["global"] == "UNKNOWN"
