"""AUTO-01c part 2: #551 §§1.1–1.4, 1.9–1.10 and default-old §3.

All external observations are fake T0; old-rule input is a frozen PLAN copy.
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
from types import ModuleType
from unittest.mock import patch

import pytest

from governance_tools import (
    model_select_dispatch, orchestrator_dispatch, orchestrator_status as status,
    plan_current_state as current,
)
from tests.test_auto01b_admission_scope import scope_plan
from tests.test_auto01b_ready_shadow import (
    CHECK, HEAD, REPO, STATUS, ROLLUP_COUNT_CASES, ROLLUP_CHECK_CASES, check_response, ready, rollup, row,
)
from tests.test_o300_wip import NOW, REQUEST
from tests.test_orchestrator_batch_status import make_packet
from tests.test_orchestrator_dispatch import _git, _packet, _route, worktree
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
def dispatch_env(scope_plan, monkeypatch, plan_policy):
    plan_policy(scope_plan)
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW
    monkeypatch.setattr(current, "datetime", Clock)
    return scope_plan


def invoke(packet, req, calls=None, *, mission_context=None, authorize=lambda *_: True):
    calls = [] if calls is None else calls
    def dispatch(*args):
        calls.append(args)
        return {"status": "COMPLETED", "evidence_ref": "fixture"}
    result = status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                            authorize=authorize, dispatch=dispatch, o300=req, mission_context=mission_context)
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


@pytest.mark.parametrize("active,ready_count,allowed", [
    (0, 0, True), (1, 0, True), (2, 0, True), (3, 0, True), (4, 0, False),
    (3, 2, True), (2, 3, True), (3, 3, True), (0, 4, False), (3, 4, False),
    (4, 4, False), (5, 3, False), (6, 3, False), (0, 5, False),
])
def test_dual_capacity_boundaries(dispatch_env, tmp_path, monkeypatch, active, ready_count, allowed):
    switch(dispatch_env)
    req = request(ready_count, units=tuple(f"local-{i}" for i in range(active)))
    monkeypatch.setattr(current.t0, "_runner", T0(ready_count))
    packet = make_packet(tmp_path / "new", "O300-new")
    if allowed:
        response, calls = invoke(packet, req)
        assert len(calls) == 2
    else:
        response = assert_blocked(packet, req)
    result = response["wip"]
    assert result["allowed"] is allowed
    assert result["active"] == active + max(0, ready_count - 4)
    assert result["ready"] == min(ready_count, 4)
    assert result["limit"] == 4
    assert (result["shadow"]["ready_limit"], result["shadow"]["total_limit"]) == (4, 8)


def assert_blocked(packet, req, **kwargs):
    """A rejected start never persists a reservation, even transiently."""
    before = {p.relative_to(packet.parent): p.read_bytes() for p in packet.parent.rglob("*") if p.is_file()}
    with patch.object(status, "_save_advance_state", wraps=status._save_advance_state) as save:
        result, calls = invoke(packet, req, **kwargs)
    assert not calls
    if "advance" in result:
        assert {r["status"] for r in result["advance"]["routes"]} <= {"HOLD", "WAITING", "BLOCKED"}
        assert any(r["status"] == "HOLD" for r in result["advance"]["routes"])
    else:
        assert result["status"] == "HOLD"
    assert not result.get("advance", {}).get("attempts", [])
    save.assert_not_called()
    after = {p.relative_to(packet.parent): p.read_bytes() for p in packet.parent.rglob("*") if p.is_file()}
    assert all(after[name] == raw for name, raw in before.items())
    # The pre-existing per-Packet mutex leaves an empty sidecar after route or
    # grant checks. It is not a reservation or an admission/budget ledger.
    assert set(after) - set(before) <= {Path("run-state.md.advance.lock")}
    if Path("run-state.md.advance.lock") in after:
        assert after[Path("run-state.md.advance.lock")] == b""
    return result


@pytest.mark.parametrize("active", [2, 3], ids=["third", "fourth"])
def test_wip4_discriminating_start(dispatch_env, tmp_path, monkeypatch, active):
    # These two cases MUST fail with the unchanged main cap2 implementation.
    switch(dispatch_env)
    monkeypatch.setattr(current.t0, "_runner", T0())
    packet = make_packet(tmp_path / "new", "O300-new")
    req = request(units=tuple(f"active-{i}" for i in range(active)))
    result, calls = invoke(packet, req)
    assert result["wip"]["allowed"] and result["wip"]["active"] == active
    assert len(calls) == 2 and len(result["advance"]["attempts"]) == 2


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
    result = admit(scope_plan, fake, request(3, units=("local-1", "local-2", "local-3")))
    assert not result["allowed"]
    if failure == "api":
        assert result["active"] == "UNKNOWN"
    else:
        assert result["active"] == (6 if failure == "ci" else 4)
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0]))
    assert result["active"] == 4 and result["ready"] == 1 and not result["allowed"]
    assert result["shadow"]["ready_prs"] == [ready(2)[0]]


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("binding", ["base-parent", "head-parent", "commit-identity",
                                     "parent-order", "parent-count"])
def test_next_merge_rejects_one_unbound_integration_field(scope_plan, mode, binding):
    switch(scope_plan, ON if mode == "dual" else "")
    fake = T0(2)
    fake.integration = "merge"
    req = request(2, next_merge=ready(1)[0])
    assert admit(scope_plan, fake, req)["shadow"]["ready_prs"] == [ready(1)[0], ready(2)[0]]
    commit = {"sha": MERGE, "parents": [{"sha": BASE}, {"sha": HEAD}]}
    if binding == "base-parent":
        commit["parents"][0]["sha"] = "e" * 40
    elif binding == "head-parent":
        # Current base, old HEAD, same merge ref, green exact-merge checks.
        commit["parents"][1]["sha"] = "e" * 40
    elif binding == "commit-identity":
        commit["sha"] = "e" * 40
    elif binding == "parent-order":
        commit["parents"].reverse()
    else:
        commit["parents"].append({"sha": "e" * 40})
    fake.responses[f"repos/{REPO}/git/commits/{MERGE}"] = commit
    fake.calls.clear()
    result = admit(scope_plan, fake, req)
    assert result["mode"] == mode
    assert result["shadow"]["ready_prs"] == [ready(2)[0]]
    assert (result["shadow"]["active"], result["shadow"]["ready"]) == (1, 1)
    assert result["shadow"]["not_ready"] == {ready(1)[0]: "merge-time refresh failed or missing"}
    assert f"repos/{REPO}/git/commits/{MERGE}" in [args[-1] for args in fake.calls]


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("integration", ["contains", "merge"])
@pytest.mark.parametrize("field", ["headRefOid", "baseRefOid"], ids=["head", "base"])
def test_next_merge_rejects_one_version_change_during_refresh(scope_plan, mode, integration, field):
    switch(scope_plan, ON if mode == "dual" else "")
    source = T0(2)
    source.integration = integration
    req = request(2, next_merge=ready(1)[0])
    assert admit(scope_plan, source, req)["shadow"]["ready_prs"] == [ready(1)[0], ready(2)[0]]
    before = dict(source.rows[0])
    source.calls.clear()
    evidence = f"head={MERGE}" if integration == "merge" else f"repos/{REPO}/compare/{BASE}...{HEAD}"
    changes = []

    def changing(args, **kwargs):
        result = source(args, **kwargs)
        if args[-1] == evidence:
            # Read valid evidence first, then move just one version before the
            # final PR view; all initial observations and evidence stay bound.
            source.rows[0][field] = "e" * 40
            changes.append(field)
        return result

    result = admit(scope_plan, changing, req)
    assert changes == [field]
    assert source.rows[0] == dict(before, **{field: "e" * 40})
    assert result["shadow"]["ready_prs"] == [ready(2)[0]]
    assert (result["shadow"]["active"], result["shadow"]["ready"]) == (1, 1)
    assert result["shadow"]["not_ready"] == {ready(1)[0]: "merge-time refresh failed or missing"}
    endpoints = [args[-1] for args in source.calls]
    assert endpoints.index(evidence) < endpoints.index("number,state,headRefOid,baseRefOid")


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("field", ["base_commit", "merge_base_commit", "status"])
def test_next_merge_requires_each_contains_base_binding(scope_plan, mode, field):
    switch(scope_plan, ON if mode == "dual" else "")
    fake = T0(2)
    # No alternate integration evidence exists, even for the positive control.
    ref = f"repos/{REPO}/git/ref/pull/1/merge"
    fake.responses[ref] = FileNotFoundError("no tested merge ref")
    req = request(2, next_merge=ready(1)[0])
    assert admit(scope_plan, fake, req)["shadow"]["ready_prs"] == [ready(1)[0], ready(2)[0]]
    assert ref not in [args[-1] for args in fake.calls]
    comparison = {"base_commit": {"sha": BASE}, "merge_base_commit": {"sha": BASE}, "status": "ahead"}
    comparison[field] = "diverged" if field == "status" else {"sha": "e" * 40}
    fake.responses[f"repos/{REPO}/compare/{BASE}...{HEAD}"] = comparison
    fake.calls.clear()
    result = admit(scope_plan, fake, req)
    assert result["shadow"]["ready_prs"] == [ready(2)[0]]
    assert (result["shadow"]["active"], result["shadow"]["ready"]) == (1, 1)
    assert result["shadow"]["not_ready"] == {ready(1)[0]: "merge-time refresh failed or missing"}
    assert ref in [args[-1] for args in fake.calls]


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "tested-merge"])
def test_green_checks_must_identify_the_requested_commit(scope_plan, mode, next_merge):
    switch(scope_plan, ON if mode == "dual" else "")
    fake = T0(1)
    fake.integration = "merge"
    key = ready(1)[0]
    req = request(1, next_merge=key if next_merge else None)
    assert admit(scope_plan, fake, req)["shadow"]["ready_prs"] == [key]
    tested = MERGE if next_merge else HEAD
    # Only the returned commit identity changes; contexts remain green.
    fake.responses[f"head={tested}"] = rollup(head="e" * 40)
    fake.calls.clear()
    result = admit(scope_plan, fake, req)
    assert (result["shadow"]["active"], result["shadow"]["ready"]) == (1, 0)
    assert not result["shadow"]["ready_prs"]
    assert result["shadow"]["not_ready"] == {key: (
        "merge-time refresh failed or missing" if next_merge else "required check set unverifiable")}
    assert f"head={tested}" in [args[-1] for args in fake.calls]


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("next_merge", [False, True], ids=["ready", "next-merge"])
@pytest.mark.parametrize("observation", ["list", "view"])
def test_ready_requires_each_head_observation_binding(scope_plan, mode, next_merge, observation):
    switch(scope_plan, ON if mode == "dual" else "")
    source = T0(1)
    key = ready(1)[0]
    req = request(1, next_merge=key if next_merge else None)
    assert admit(scope_plan, source, req)["shadow"]["ready_prs"] == [key]
    source.calls.clear()
    changes = []

    def changing(args, **kwargs):
        result = source(args, **kwargs)
        if (args[1:3] == ["pr", observation]
                and args[-1] != "number,state,headRefOid,baseRefOid"):
            payload = json.loads(result)
            row = payload[0] if observation == "list" else payload
            row["headRefOid"] = "e" * 40
            changes.append(observation)
            return json.dumps(payload)
        return result

    result = admit(scope_plan, changing, req)
    assert changes == [observation]
    assert source.rows[0]["headRefOid"] == HEAD
    assert (result["shadow"]["active"], result["shadow"]["ready"]) == (1, 0)
    assert not result["shadow"]["ready_prs"]
    assert result["shadow"]["not_ready"] == {key: "HEAD changed between observations"}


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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0]))
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else 1) and result["active"] == (3 if expected else 4)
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0]))
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else 1) and result["active"] == (3 if expected else 4)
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0] if next_merge else None))
    assert not result["allowed"]
    assert result["ready"] == (1 if next_merge else 0) and result["active"] == (4 if next_merge else 5)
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0] if next_merge else None))
    expected = merge_expected if next_merge else ready_expected
    assert result["allowed"] is expected
    rejected_ready = 1 if next_merge else 0
    assert result["ready"] == (2 if expected else rejected_ready)
    assert result["active"] == (3 if expected else 5 - rejected_ready)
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0] if next_merge else None))
    expected = merge_expected if next_merge else ready_expected
    assert result["allowed"] is expected
    assert result["ready"] == (2 if expected else int(next_merge))
    assert result["active"] == (3 if expected else 5 - int(next_merge))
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0] if next_merge else None))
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
    assert admit(scope_plan, fake, request(2, units=("local-1", "local-2", "local-3")))["allowed"] is expected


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
    result = admit(scope_plan, fake, request(1, units=("local-1", "local-2", "local-3")))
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
    result = admit(scope_plan, fake, request(1, units=("local-1", "local-2", "local-3")))
    assert not result["allowed"] and result["active"] == 4 and result["ready"] == 0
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
    result = admit(scope_plan, fake, request(2, units=("local-1", "local-2"), next_merge=ready(1)[0] if next_merge else None))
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
    result, calls = invoke(packet, request(2, units=("local-1", "local-2", "local-3"), next_merge=ready(1)[0]))
    assert result["wip"]["allowed"] is allowed
    assert len(calls) == (2 if allowed else 0)
    if allowed:
        assert result["wip"]["active"] == 3 and result["wip"]["ready"] == 2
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
    req = request(1, units=(f"active={active}", "local-1", "local-2", "local-3"), links=(("active", ready(1)[0], HEAD),))
    before = {p.name: p.read_bytes() for p in active.parent.iterdir()}
    first = admit(dispatch_env, fake, req)
    second = admit(dispatch_env, T0(1), replace(req))
    assert first == second and first["active"] == 4 and first["ready"] == 0 and not first["allowed"]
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
observe, read_scope = current.O300.observe, current.wip_scope
current.O300.observe = lambda self, **kwargs: observe(self, **dict(kwargs, plan=plan))
current.wip_scope = lambda _: read_scope(plan)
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
def test_frozen_plan_default_old_matches_pre_shadow_rules(fd7_plan, count, shadow_failure):
    path = fd7_plan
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


@pytest.mark.parametrize("failure", ["inventory", "stale", "duplicate", "head-link", "query", "truncated",
                                     "review", "head", "draft", "checks", "next-refresh", "shadow",
                                     "mode", "maintenance-mode", "eligibility", "authority"])
def test_wip4_rejected_start_has_no_effects(dispatch_env, tmp_path, monkeypatch, failure):
    switch(dispatch_env)
    fake = T0(1)
    req = request(1, units=("local-1", "local-2", "local-3"))
    if failure == "inventory":
        req = replace(req, complete_at=None)
    elif failure == "stale":
        req = replace(req, complete_at="2026-12-14T02:54:59Z")
    elif failure == "duplicate":
        req = replace(req, units=("same=a", "same=b"))
    elif failure == "head-link":
        req = replace(req, links=(("local-1", ready(1)[0], "f" * 40),))
    elif failure in {"query", "truncated"}:
        original = fake
        def failed_list(args, **kwargs):
            if args[1:3] == ["pr", "list"]:
                if failure == "query":
                    raise subprocess.TimeoutExpired("gh", 15)
                return json.dumps([row(i) for i in range(1, 102)])
            return original(args, **kwargs)
        fake = failed_list
    elif failure == "review":
        fake.responses[f"repos/{REPO}/issues/comments/1"] = {"body": "wrong HEAD", "issue_url": "wrong"}
    elif failure == "head":
        fake.rows[0]["headRefOid"] = "f" * 40
    elif failure == "draft":
        fake.rows[0]["isDraft"] = True
    elif failure == "checks":
        fake.responses[f"head={HEAD}"] = rollup([dict(CHECK, conclusion="FAILURE")])
    elif failure == "shadow":
        monkeypatch.setattr(current.O300, "_shadow", lambda *a, **k: {}["offline"])
    elif failure == "next-refresh":
        req = replace(req, next_merge=ready(1)[0])
        fake.rows[0]["mergeable"] = "CONFLICTING"
    elif failure == "mode":
        switch(dispatch_env, ON + " invalid")
    elif failure == "maintenance-mode":
        from tests.test_auto03a_passive_maintenance import switch as maintenance_switch
        maintenance_switch(dispatch_env, "- 被動維護：啟用")
    elif failure == "eligibility":
        req = replace(req, qualified_by=None)
    packet = make_packet(tmp_path / "new", "O300-new")
    monkeypatch.setattr(current.t0, "_runner", fake)
    result = assert_blocked(packet, req, authorize=lambda *_: failure != "authority")
    if failure in {"inventory", "stale", "duplicate", "head-link", "query", "truncated", "shadow"}:
        assert result["wip"]["shadow"]["active"] == "UNKNOWN"
    if failure in {"review", "head", "draft", "checks", "next-refresh"}:
        assert (result["wip"]["active"], result["wip"]["ready"]) == (4, 0)
    assert result["wip"]["limit"] == (2 if failure == "mode" else 4)
    assert result["wip"]["shadow"]["total_limit"] == (6 if failure == "mode" else 8)


def test_wip4_active_to_ready_releases_exactly_one_slot(dispatch_env, tmp_path, monkeypatch):
    switch(dispatch_env)
    monkeypatch.setattr(current.t0, "_runner", T0(1))
    units = ("active-1", "active-2", "active-3", "active-4")
    req = request(units=units, links=(("active-1", ready(1)[0], HEAD),))
    packet = make_packet(tmp_path / "replacement", "O300-new")
    assert_blocked(packet, req)
    # Same publication now has full exact-HEAD Ready evidence.
    req = replace(req, ready=(ready(1),))
    result, calls = invoke(packet, req)
    assert len(calls) == 2 and (result["wip"]["active"], result["wip"]["ready"]) == (3, 1)
    probe = make_packet(tmp_path / "fifth-active", "next")
    req = replace(req, start="next", units=units + (f"O300-new={packet}",))
    blocked = assert_blocked(probe, req)
    assert (blocked["wip"]["active"], blocked["wip"]["ready"]) == (4, 1)


def mission_packets(tmp_path, identifiers):
    """Reuse AUTO-02b's complete grant and real Packet/Run State fixtures."""
    from tests import test_auto02b_mission_grant as mission
    spec = mission.specification()
    spec["mission_budget"] = mission.budget(32)
    spec["slices"] = []
    for identifier in identifiers:
        item = mission.slice_spec(identifier)
        item["repository"] = current.FRAMEWORK
        spec["slices"].append(item)
    payload = mission.encode(spec)
    packets = []
    for identifier in identifiers:
        path = mission.packet(tmp_path / identifier, mission.reference(payload, identifier))
        path.write_text(path.read_text(encoding="utf-8").replace("task_id: generic", f"task_id: {identifier}")
                        .replace("target_repository: owner/repo", f"target_repository: {current.FRAMEWORK}"), encoding="utf-8")
        state_path = path.parent / "run-state.md"
        state_path.write_text(state_path.read_text(encoding="utf-8").replace('"task_id": "generic"',
                             f'"task_id": "{identifier}"'), encoding="utf-8")
        packets.append(path)
    return mission, payload, packets


# AUTO-04a: frozen oracle 4a114b5bfc460b3b, revised final case table.
# These helpers extend the existing Packet/T0 fixtures; all policy inputs are
# temporary PLANs bound by dispatch_env/plan_policy (also in fresh processes).
def _auto04_enable(path, mode):
    switch(path, ON if mode == "dual" else "")
    path.write_text(path.read_text(encoding="utf-8")
                    + "\n- Mission grant：啟用；依據 2026-12-21 Owner 裁決。\n", encoding="utf-8")


def _auto04_facts(mission, payload, identifiers, *, committed=0):
    facts = mission.facts(payload)
    facts.update(slice_usage={name: mission.usage(committed if name == "pending" else 0)
                              for name in identifiers},
                 mission_usage=mission.usage(committed),
                 conditions_satisfied={name: True for name in identifiers})
    return facts


def _auto04_state(packet):
    return status._json_block(status._section(packet.parent / "run-state.md", "routing observations"))


def _auto04_files(packet):
    return {p.relative_to(packet.parent): p.read_bytes()
            for p in packet.parent.rglob("*") if p.is_file()}


def _auto04_seed(packet, attempts):
    from tests.test_orchestrator_batch_status import _attempt
    state = _auto04_state(packet)
    state["advance"] = {"packet_sha256": hashlib.sha256(packet.read_bytes()).hexdigest(),
                        "main": dict(state["main"]), "authority": None,
                        "attempts": [_attempt(stage, outcome, i + 1)
                                     for i, (stage, outcome) in enumerate(attempts)]}
    (packet.parent / "run-state.md").write_text(
        "## routing observations\n\n```json\n" + json.dumps(state) + "\n```\n", encoding="utf-8")


def _auto04_advance(packet, req, facts, *, stages, fake=None, after_dispatch=None):
    """Observe real durable reservations, local output and reachable commands.

    K28 observes the T0 command adapter AND subprocess.run used by reachable
    production command paths. There is no REST/GraphQL executor in this fixture;
    mutations routed through gh api are rejected here too. This proves absence
    of merge mutations in this fixture, not a complete merge executor policy.
    """
    fake = T0() if fake is None else fake
    before = _auto04_files(packet)
    prior = {a["attempt_id"] for a in _auto04_state(packet).get("advance", {}).get("attempts", [])}
    reservations, calls, writes, merges = set(), [], [], []
    save = status._save_advance_state

    def boundary(args):
        words = [str(arg) for arg in args] if not isinstance(args, str) else args.split()
        text = " ".join(words)
        mutation = ("mergePullRequest" in text or
                    any(words[i:i + 2] == ["pr", "merge"] for i in range(len(words))) or
                    ("/merge" in text and any(verb in words for verb in ("PUT", "POST", "PATCH"))))
        if mutation:
            merges.append(words)
            raise AssertionError(f"K28 unexpected merge mutation: {words}")

    def query(args, **kwargs):
        boundary(args)
        return fake(args, **kwargs)

    def external(args, *unused, **kwargs):
        boundary(args)
        raise AssertionError(f"unexpected external command outside fake T0: {args}")

    def persisted(path, *args):
        save(path, *args)
        # Count unique IDs read back from disk, never writer invocations.
        reservations.update(a["attempt_id"] for a in _auto04_state(packet)["advance"]["attempts"]
                            if a["status"] == "RESERVED" and a["attempt_id"] not in prior)

    def dispatch(task_id, route, profile, attempt_id):
        calls.append((task_id, route["stage"], route["role"], attempt_id))
        assert attempt_id not in prior
        assert any(a["attempt_id"] == attempt_id and a["status"] == "RESERVED"
                   for a in _auto04_state(packet)["advance"]["attempts"])
        output = packet.parent / route["write_paths"][0]
        output.parent.mkdir(exist_ok=True)
        output.write_text(task_id, encoding="utf-8")
        writes.append(route["stage"])
        if after_dispatch is not None:
            after_dispatch()
        return {"status": "COMPLETED", "evidence_ref": str(output)}

    with patch.object(current.t0, "_runner", query), patch.object(subprocess, "run", external), \
            patch.object(status, "_save_advance_state", persisted):
        result = status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                                authorize=lambda *_: True, dispatch=dispatch, o300=req,
                                mission_context=lambda: facts)
    assert merges == [], "K28: merge reached an external boundary"
    assert len(calls) == len(stages) and sorted(c[1] for c in calls) == sorted(stages)
    assert len(reservations) == len(stages)
    assert reservations == {c[3] for c in calls}
    assert len({c[3] for c in calls}) == len(calls)
    assert sorted(writes) == sorted(stages)
    task_id, routing = status._packet(packet.read_text(encoding="utf-8"))
    assert all(c[0] == task_id and c[2] == "worker" for c in calls)
    after = _auto04_files(packet)
    for name, raw in before.items():
        if name != Path("run-state.md"):
            assert after[name] == raw
    outputs = {Path(r["write_paths"][0]) for r in routing["routes"] if r["stage"] in stages}
    assert set(after) - set(before) <= outputs | {Path("run-state.md.advance.lock")}
    assert all(after[name].decode("utf-8") == task_id for name in outputs)
    assert (after[Path("run-state.md")] != before[Path("run-state.md")]) is bool(stages)
    attempts = _auto04_state(packet).get("advance", {}).get("attempts", [])
    added = [a for a in attempts if a["attempt_id"] not in prior]
    assert len(added) == len(stages) and all(a["status"] == "COMPLETED" for a in added)
    if "advance" in result:
        assert result["advance"]["attempts"] == attempts
    if not prior and stages:
        assert status.reconcile_report(packet)["reserved_count"] == 0
    return result, {"reservations": sorted(reservations), "dispatches": calls,
                    "writes": sorted(writes), "merge_mutations": merges}


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("ready_count", [2, 0], ids=["K01-owner-unavailable", "K02-spare-capacity"])
def test_auto04_k01_k02_owner_wait_keeps_independent_work_live(dispatch_env, tmp_path, monkeypatch, mode, ready_count):
    _auto04_enable(dispatch_env, mode)
    monkeypatch.setattr(status, "datetime", current.datetime)
    mission, payload, (work, architecture) = mission_packets(tmp_path, ["work", "architecture"])
    mission.rewrite_routes(architecture, lambda routes: routes[0].update(operation="new_architecture"))
    facts = _auto04_facts(mission, payload, ["work", "architecture"])
    # The architecture candidate is already in inventory: conservatively Active.
    req = request(ready_count, start="work", units=(f"architecture={architecture}",))
    snapshot = _auto04_files(architecture)
    stages = ("build", "check") if mode == "dual" or not ready_count else ()
    result, _ = _auto04_advance(work, req, facts, stages=stages, fake=T0(ready_count))
    assert result["wip"]["mode"] == mode
    assert (result["wip"]["active"], result["wip"]["ready"]) == (
        (1, ready_count) if mode == "dual" else (1 + ready_count, 0))
    assert result["wip"]["allowed"] is bool(stages)
    assert _auto04_files(architecture) == snapshot
    # Exact architecture finish isolates grant refusal from the old WIP cap.
    held, _ = _auto04_advance(architecture, replace(req, start=None, finish="architecture"),
                             facts, stages=(), fake=T0(ready_count))
    assert held["wip"]["allowed"] and held["wip"]["decision"] == "finish"
    assert {r["status"] for r in held["advance"]["routes"]} == {"HOLD"}
    assert not held["mission_grant"]["shadow"]["merge_authorized"]


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("failure", ["new_architecture", "conditions", "merge"])
def test_auto04_k13_grant_holds_selected_cohort_before_dispatch(dispatch_env, tmp_path, monkeypatch, mode, failure):
    _auto04_enable(dispatch_env, mode)
    monkeypatch.setattr(status, "datetime", current.datetime)
    mission, payload, (packet,) = mission_packets(tmp_path, ["work"])
    facts = _auto04_facts(mission, payload, ["work"])
    if failure == "conditions":
        facts["conditions_satisfied"]["work"] = False
    else:
        mission.rewrite_routes(packet, lambda routes: routes[0].update(operation=failure))
    result, _ = _auto04_advance(packet, request(start="work"), facts, stages=())
    assert result["wip"]["allowed"] and result["wip"]["active"] == 0
    assert result["mission_grant"]["mode"] == "enabled"
    outcomes = result["mission_grant"]["shadow"]["slices"][0]["requests"]
    assert len(outcomes) == 2 and {r["decision"] for r in outcomes} == {"LOCAL_HOLD"}
    assert any(("conditions" if failure == "conditions" else "never covered") in r["reason"] for r in outcomes)
    assert {r["status"] for r in result["advance"]["routes"]} == {"HOLD"}


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("receipt", [False, True], ids=["without-receipt", "with-receipt"])
@pytest.mark.parametrize("sibling", [False, True], ids=["serial", "independent-sibling"])
def test_auto04_k15_fresh_process_preserves_unresolved_effect_and_progress(
        dispatch_env, tmp_path, mode, receipt, sibling):
    _auto04_enable(dispatch_env, mode)
    mission, payload, (pending, fresh) = mission_packets(tmp_path, ["pending", "fresh"])
    if not sibling:
        mission.rewrite_routes(pending, lambda routes: routes[1].update(
            depends_on=[{"stage": "build", "role": "worker"}]))
    _auto04_seed(pending, [("build", "RESERVED")])
    original = _auto04_state(pending)["advance"]["attempts"][0]
    if receipt:
        (pending.parent / f"dispatch-{original['attempt_id']}.json").write_text(
            json.dumps({"attempt_id": original["attempt_id"], "status": "COMPLETED"}), encoding="utf-8")
    # Grant bytes travel separately from the approved Packet, just as after restart.
    grant_file = tmp_path / "grant.md"
    grant_file.write_bytes(payload)
    script = """
import json, sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from governance_tools import plan_current_state as current, orchestrator_status as status
from tests import test_auto02b_mission_grant as mission
from tests.test_auto01c_dual_queue import (NOW, T0, request, _auto04_advance,
    _auto04_facts, _auto04_files, _auto04_state)
plan, pending, fresh, grant_file = map(Path, sys.argv[1:5])
sibling = sys.argv[5] == 'True'
observe = current.O300.observe
scope, mode = current.wip_scope, current.mission_grant_mode
current.O300.observe = lambda self, **kw: observe(self, **dict(kw, plan=plan))
current.wip_scope = lambda _: scope(plan)
current.mission_grant_mode = lambda _: mode(plan)
class Clock(datetime):
    @classmethod
    def now(cls, tz):
        return NOW
current.datetime = status.datetime = Clock
payload = grant_file.read_bytes()
# Four tokens cover the unresolved invocation, never inferred as zero from a receipt.
facts = _auto04_facts(mission, payload, ['pending', 'fresh'], committed=4)
assert facts['mission_usage']['used'] == facts['slice_usage']['pending']['used'] == 4
req = request(start=None, finish='pending', units=(f'pending={pending}',))
before = _auto04_files(pending)
reconcile = status.reconcile_report(pending)
assert _auto04_files(pending) == before
assert reconcile['reserved_count'] == 1 and reconcile['held_count'] == 0
result, effects = _auto04_advance(pending, req, facts, stages=('check',) if sibling else ())
facts = _auto04_facts(mission, payload, ['pending', 'fresh'], committed=8 if sibling else 4)
again_before = _auto04_files(pending)
again, replay = _auto04_advance(pending, req, facts, stages=())
after = status.reconcile_report(pending)
assert _auto04_files(pending) == again_before
assert after['reserved_count'] == 1 and after['liveness'] == 'UNKNOWN'
assert _auto04_state(pending)['advance']['attempts'][0]['status'] == 'RESERVED'
assert after['reserved'][0]['receipt']['state'] == reconcile['reserved'][0]['receipt']['state']
unchanged = _auto04_files(pending)
from dataclasses import replace
new, new_effects = _auto04_advance(fresh, replace(req, start='fresh', finish=None), facts,
                                   stages=('build', 'check'))
assert _auto04_files(pending) == unchanged
assert new['wip']['allowed'] and new['wip']['active'] == 1 and new['wip']['ready'] == 0
print(json.dumps({'result': result, 'effects': effects, 'reconcile': after, 'fresh': new_effects}))
"""
    before = _auto04_files(pending)
    process = subprocess.run([sys.executable, "-c", script, str(dispatch_env), str(pending), str(fresh),
                              str(grant_file), str(sibling)], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert process.returncode == 0, process.stdout + process.stderr
    report = json.loads(process.stdout)
    assert report["reconcile"]["reserved_count"] == 1
    assert _auto04_state(pending)["advance"]["attempts"][0] == original
    assert len(report["effects"]["reservations"]) == int(sibling)
    assert len(report["fresh"]["reservations"]) == 2
    if not sibling:
        assert all(_auto04_files(pending)[name] == raw for name, raw in before.items())


@pytest.mark.parametrize("mode", ["old", "dual"])
def test_auto04_k11_k15_unknown_inventory_blocks_start_but_allows_exact_finish(
        dispatch_env, tmp_path, monkeypatch, mode):
    _auto04_enable(dispatch_env, mode)
    monkeypatch.setattr(status, "datetime", current.datetime)
    mission, payload, (fresh, admitted) = mission_packets(tmp_path, ["fresh", "admitted"])
    mission.rewrite_routes(admitted, lambda routes: routes.append(dict(routes[0], stage="prior", write_paths=["out/prior"])))
    _auto04_seed(admitted, [("prior", "COMPLETED")])
    facts = _auto04_facts(mission, payload, ["fresh", "admitted"])
    facts["mission_usage"] = facts["slice_usage"]["admitted"] = mission.usage(4)
    req = request(start="fresh", complete_at=None, units=(f"admitted={admitted}",))
    before = _auto04_files(admitted)
    held, _ = _auto04_advance(fresh, req, facts, stages=())
    assert held["wip"]["global"] == "UNKNOWN" and not held["wip"]["allowed"]
    assert _auto04_files(admitted) == before
    finished, _ = _auto04_advance(admitted, replace(req, start=None, finish="admitted"),
                                 facts, stages=("build", "check"))
    assert finished["wip"]["global"] == "UNKNOWN" and finished["wip"]["decision"] == "finish"
    assert len(finished["advance"]["attempts"]) == 3


@pytest.mark.parametrize("mode,inventory", [("old", "full"), ("dual", "full"),
    ("dual", "returned"), ("dual", "disabled")])
@pytest.mark.parametrize("validity", ["valid", "expired", "revoked"])
def test_auto04_k20_exact_finish_keeps_current_grant_required(
        dispatch_env, tmp_path, monkeypatch, mode, inventory, validity):
    _auto04_enable(dispatch_env, mode)
    monkeypatch.setattr(status, "datetime", current.datetime)
    mission, payload, (packet,) = mission_packets(tmp_path, ["work"])
    mission.rewrite_routes(packet, lambda routes: routes.append(dict(routes[0], stage="prior", write_paths=["out/prior"])))
    _auto04_seed(packet, [("prior", "COMPLETED")])
    units = (f"work={packet}",) + tuple(f"other-{i}" for i in range(1, 4 if mode == "dual" else 2))
    fake = T0(4 if inventory in {"returned", "disabled"} else 0)
    if fake.rows:
        fake.rows[0]["headRefOid"] = "f" * 40
    if inventory == "disabled":
        switch(dispatch_env, OFF)  # Must leave Mission grant enabled.
    req = request(len(fake.rows), start=None, finish="work", units=units)
    facts = _auto04_facts(mission, payload, ["work"])
    facts["mission_usage"] = facts["slice_usage"]["work"] = mission.usage(4)
    if validity == "expired":
        class Expired(datetime):
            @classmethod
            def now(cls, tz):
                return datetime(2099, 1, 1, tzinfo=timezone.utc)
        monkeypatch.setattr(status, "datetime", Expired)
    elif validity == "revoked":
        facts["revoked"] = True
    result, _ = _auto04_advance(packet, req, facts,
                               stages=("build", "check") if validity == "valid" else (), fake=fake)
    wip = result["wip"]
    assert wip["allowed"] and wip["decision"] == "finish"
    assert (wip["mode"], wip["active"], wip["ready"]) == (
        ("old", 8, 0) if inventory == "disabled" else
        ("dual", 5, 3) if inventory == "returned" else
        ("dual", 4, 0) if mode == "dual" else ("old", 2, 0))
    assert wip["active"] >= wip["limit"]
    assert result["mission_grant"]["mode"] == "enabled"
    if validity != "valid":
        assert validity in result["mission_grant"]["shadow"]["reason"]
        assert len(result["advance"]["attempts"]) == 1


@pytest.mark.parametrize("maintenance_enabled", [False, True])
def test_wip4_four_independent_granted_candidates_then_fifth(dispatch_env, tmp_path, monkeypatch, maintenance_enabled):
    switch(dispatch_env)
    dispatch_env.write_text(dispatch_env.read_text(encoding="utf-8")
                            + "\n- Mission grant：啟用；依據 2026-12-21 Owner 裁決。\n", encoding="utf-8")
    if maintenance_enabled:
        from tests import test_auto03a_passive_maintenance as maintenance
        maintenance.switch(dispatch_env)
        fake = maintenance.T0()
    else:
        fake = T0()
    monkeypatch.setattr(current.t0, "_runner", fake)
    mission, payload, all_packets = mission_packets(tmp_path, [f"work-{i}" for i in range(1, 6)] + ["held"])
    packets, held = all_packets[:5], all_packets[5]
    shared_used, units, seen_attempts, observed_usage = 0, [], set(), []

    def facts():
        result = mission.facts(payload)
        result.update(mission_usage=mission.usage(shared_used),
                      slice_usage={**{p.parent.name: mission.usage() for p in packets}, "held": None},
                      conditions_satisfied={p.parent.name: True for p in all_packets})
        observed_usage.append(shared_used)
        return result

    local_hold = assert_blocked(held, request(start="held"), mission_context=facts)
    assert local_hold["mission_grant"]["shadow"]["decision"] == "STOP"
    assert local_hold["mission_grant"]["shadow"]["slices"][0]["decision"] == "LOCAL_HOLD"
    for index, packet in enumerate(packets):
        identifier = packet.parent.name
        req = request(start=identifier, units=tuple(units))
        if index == 4:
            blocked = assert_blocked(packet, req, mission_context=facts)
            assert (blocked["wip"]["active"], blocked["wip"]["limit"]) == (4, 4)
            continue
        calls = []

        def dispatch(task_id, route, profile, attempt_id):
            state = status._json_block(status._section(packet.parent / "run-state.md", "routing observations"))
            assert any(a["attempt_id"] == attempt_id and a["status"] == "RESERVED" for a in state["advance"]["attempts"])
            output = packet.parent / route["write_paths"][0]
            output.parent.mkdir(exist_ok=True)
            output.write_text(task_id, encoding="utf-8")
            calls.append(attempt_id)
            return {"status": "COMPLETED", "evidence_ref": str(output)}

        result = status.advance(packet, approved_packet_sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                                authorize=lambda *_: True, dispatch=dispatch, o300=req, mission_context=facts)
        assert result["wip"]["allowed"] and result["wip"]["active"] == index
        assert result["wip"]["global"] == index + maintenance_enabled
        assert result["mission_grant"]["mode"] == "enabled"
        assert {r["status"] for r in result["advance"]["routes"]} == {"COMPLETED"}
        assert len(calls) == 2
        assert not seen_attempts.intersection(calls)
        seen_attempts.update(calls)
        assert {p.read_text(encoding="utf-8") for p in (packet.parent / "out").iterdir()} == {identifier}
        assert len(result["advance"]["attempts"]) == 2  # Per-Run-State workers remain two.
        # Trusted Controller refreshes its existing inventory and budget record
        # after settled usage, before admitting the next independent candidate.
        units.append(f"{identifier}={packet}")
        shared_used += 8
    assert shared_used == 32 and len(seen_attempts) == 8
    assert {0, 8, 16, 24} <= set(observed_usage)
    assert len({p.resolve() for p in packets}) == len({p.parent for p in packets}) == 5


@pytest.mark.parametrize("failure", ["revoked", "expired", "global-hold", "mission-unknown", "mission-short", "slice-unknown"])
def test_wip4_capacity_never_overrides_grant(dispatch_env, tmp_path, monkeypatch, failure):
    switch(dispatch_env)
    dispatch_env.write_text(dispatch_env.read_text(encoding="utf-8")
                            + "\n- Mission grant：啟用；依據 2026-12-21 Owner 裁決。\n", encoding="utf-8")
    monkeypatch.setattr(current.t0, "_runner", T0())
    mission, payload, (packet,) = mission_packets(tmp_path, ["work"])
    if failure == "expired":
        spec = mission.specification()
        spec["slices"][0].update(slice_id="work", repository=current.FRAMEWORK)
        spec["expires_at"] = "2026-12-13T00:00:00Z"
        new_payload = mission.encode(spec)
        packet.write_text(packet.read_text(encoding="utf-8").replace(mission.reference(payload, "work"),
                          mission.reference(new_payload, "work")), encoding="utf-8")
        payload = new_payload
    facts = mission.facts(payload)
    facts.update(slice_usage={"work": mission.usage()}, conditions_satisfied={"work": True})
    if failure == "revoked":
        facts["revoked"] = True
    elif failure == "global-hold":
        facts["global_hold"] = True
    elif failure == "mission-unknown":
        facts["mission_usage"] = None
    elif failure == "mission-short":
        facts["mission_usage"] = mission.usage(31)
    elif failure == "slice-unknown":
        facts["slice_usage"]["work"] = None
    result = assert_blocked(packet, request(start="work", units=("one", "two", "three")),
                            mission_context=lambda: facts)
    assert result["wip"]["allowed"] and result["wip"]["active"] == 3
    assert result["mission_grant"]["shadow"]["decision"] != "START"


@pytest.mark.parametrize("enabled,qualified,active,allowed", [
    (True, True, 3, True), (True, True, 4, False),
    (False, True, 3, False), (True, False, 3, False),
])
def test_wip4_maintenance_uses_effective_capacity(dispatch_env, tmp_path, monkeypatch, enabled, qualified, active, allowed):
    from tests import test_auto03a_passive_maintenance as maintenance
    switch(dispatch_env)
    if enabled:
        maintenance.switch(dispatch_env)
    fake = maintenance.T0()
    if not qualified:
        fake.overrides[f"repos/{REPO}/pulls/547/files?per_page=100&page=1"] = RuntimeError("offline")
    monkeypatch.setattr(current.t0, "_runner", fake)
    packet = make_packet(tmp_path / "new", "O300-new")
    req = request(units=tuple(f"local-{i}" for i in range(active)), ready=(ready(547),) if enabled and qualified else ())
    if allowed:
        result, calls = invoke(packet, req)
        assert len(calls) == 2
    else:
        result = assert_blocked(packet, req)
    wip = result["wip"]
    assert wip["global"] == active + 1 and wip["allowed"] is allowed
    assert wip["active"] == active + (not (enabled and qualified))
    assert wip["ready"] == 0  # Never subtract maintenance AND Ready.
    assert bool(wip["maintenance"]["exempt_prs"]) is (enabled and qualified)


@pytest.mark.parametrize("declaration", [ON, OFF, ""], ids=["return", "disable", "remove"])
def test_wip4_return_and_disable_drain_exact_packets(dispatch_env, tmp_path, monkeypatch, declaration):
    switch(dispatch_env)
    fake = T0(4)
    monkeypatch.setattr(current.t0, "_runner", fake)
    packets = [make_packet(tmp_path / f"active-{i}", f"active-{i}") for i in range(4)]
    units = [f"active-{i}={p}" for i, p in enumerate(packets)]
    probe = make_packet(tmp_path / "probe", "O300-new")
    req = request(4, units=tuple(units))
    snapshots = {p: (p.parent / "run-state.md").read_bytes() for p in packets}
    original = req.observe(now=NOW, runner=fake, plan=dispatch_env)
    assert (original["active"], original["ready"]) == (4, 4)
    # HEAD drift returns one Ready to Active: 5/3, total still 8.
    fake.rows[0]["headRefOid"] = "f" * 40
    returned = assert_blocked(probe, req)["wip"]
    assert (returned["active"], returned["ready"]) == (5, 3)
    switch(dispatch_env, declaration)
    after = assert_blocked(probe, req)["wip"]
    old = declaration != ON
    assert (after["limit"], after["active"], after["ready"]) == ((2, 8, 0) if old else (4, 5, 3))
    assert all((p.parent / "run-state.md").read_bytes() == raw for p, raw in snapshots.items())
    for index, packet in enumerate(packets):
        identifier = f"active-{index}"
        finish = replace(req, units=tuple(units), start=None, finish=identifier)
        result, calls = invoke(packet, finish)
        assert result["wip"]["decision"] == "finish" and len(calls) == 2
        # Fixture models confirmed delivery/Owner merge, then Controller removes
        # only that candidate. Finishing worker routes alone does not free WIP.
        units.remove(f"{identifier}={packet}")
        req = replace(req, units=tuple(units))
        observed = req.observe(now=NOW, runner=fake, plan=dispatch_env)
        assert observed["global"] == 7 - index
        if old:
            assert observed["active"] >= 2
            assert_blocked(probe, req)
    fake.rows = []  # Confirmed merges in the synthetic Controller observation.
    result, calls = invoke(probe, replace(req, ready=()))
    assert len(calls) == 2 and result["wip"]["limit"] == (2 if old else 4)


@pytest.mark.parametrize("count", range(6))
@pytest.mark.parametrize("maintenance_count", range(3))
@pytest.mark.parametrize("maintenance_enabled", [False, True], ids=["maintenance-off", "maintenance-on"])
@pytest.mark.parametrize("ready_candidates", [False, True])
@pytest.mark.parametrize("fmt,budget", [("human", 700), ("json", 850)])
def test_wip4_dual_cli_summary_and_full_evidence(
        scope_plan, monkeypatch, capsys, count, maintenance_count, maintenance_enabled, ready_candidates, fmt, budget):
    from tests import test_auto03a_passive_maintenance as maintenance
    switch(scope_plan)
    if maintenance_enabled:
        maintenance.switch(scope_plan)
    monkeypatch.chdir(scope_plan.parent)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(current, "datetime", Clock)
    ordinary = T0(count)
    # Normal PRs have a known non-bot identity. Missing identity is UNKNOWN,
    # a separate warning case, not an excuse to waive the normal budget.
    for pr in ordinary.rows:
        pr["author"] = {"login": "fixture-owner", "is_bot": False}
    fake = maintenance.T0(maintenance_count)
    fake.rows.extend(ordinary.rows)
    monkeypatch.setattr(current.t0, "_runner", fake)
    argv = ["--format", fmt, "--unit", "local", "--complete-at", NOW.isoformat()]
    for number in range(1, count + 1) if ready_candidates else ():
        argv += ["--ready", *ready(number)]
    current.main(argv)
    output = capsys.readouterr().out
    assert len(output) <= budget, (fmt, len(output), output)
    assert "author is not the Dependabot App" not in output
    assert "missing author identity" not in output
    assert "verified Dependabot commits" not in output
    assert "no_failure_observed" not in output
    assert "maintenance cap exceeded or unknown; count normally" not in output
    assert "controller_attested" not in output and "ready_prs" not in output
    for number in range(547, 547 + maintenance_count):
        assert f"#{number}" in output
    if ready_candidates and count > 4:
        # Even the single Ready-cap warning still fits the frozen budget.
        assert "ready limit reached" in output
    if fmt == "json":
        observation = json.loads(output)["wip"]
        assert observation["limit"] == 4
        assert (observation["shadow"]["ready_limit"], observation["shadow"]["total_limit"]) == (4, 8)
        assert observation["active"] == (
            1 + (max(0, count - 4) if ready_candidates else count)
            + maintenance_count - (maintenance_enabled and maintenance_count > 0))
        assert observation["maintenance"]["prs"] == {}
        assert observation["maintenance"]["exempt_prs"] == (
            ["#547"] if maintenance_enabled and maintenance_count else [])
        assert observation["maintenance"]["overflow_prs"] == (["#548"] if maintenance_count == 2 else [])
        if maintenance_count == 2:
            assert observation["maintenance"]["overflow_count"] == 1
    current.main(argv + ["--maintenance-details"])
    full = capsys.readouterr().out
    assert len(output) < len(full)
    assert "controller_attested" in full and "shadow_exempt_prs" in full
    if count:
        assert "author is not the Dependabot App" in full
    if maintenance_count:
        assert "verified Dependabot commits" in full and "no_failure_observed" in full
    if fmt == "json":
        observation = json.loads(full)["wip"]
        assert len(observation["shadow"]["ready_prs"]) == (
            0 if not ready_candidates else min(count, 4))


@pytest.fixture
def diagnostic_cli(scope_plan, monkeypatch, capsys):
    switch(scope_plan)
    monkeypatch.chdir(scope_plan.parent)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(current, "datetime", Clock)

    def capture(req, fake, fmt="json", *, module=current, details=False):
        if module is not current:
            # The base predates later fields. They must be at their defaults here.
            added = req.__dataclass_fields__.keys() - module.O300.__dataclass_fields__.keys()
            assert not any(getattr(req, name) for name in added)
            req = module.O300(**{name: getattr(req, name) for name in module.O300.__dataclass_fields__})
        monkeypatch.setattr(module, "datetime", Clock)
        monkeypatch.setattr(module, "o300_request", lambda args: req)
        monkeypatch.setattr(module.t0, "_runner", fake)
        module.main(["--format", fmt] + (["--maintenance-details"] if details else []))
        return capsys.readouterr().out

    return capture


@pytest.mark.parametrize("fmt", ["human", "json"])
@pytest.mark.parametrize("case,reason", [
    ("maintenance-mode", "invalid maintenance declaration"),
    ("mode", "invalid dual queue declaration"),
    ("scope", "missing or invalid WIP scope declaration"),
    ("inventory", "missing or stale complete inventory"),
    ("ready", "draft"),
    ("ready-head", "HEAD changed between observations"),
    ("ready-unverifiable", "required check set unverifiable"),
    ("ready-checks", "checks missing or not passing"),
    ("ready-other-pr", "review belongs to another PR"),
    ("ready-review", "review does not accept HEAD"),
    ("ready-merge", "merge-time refresh failed or missing"),
    ("shadow", "RuntimeError"),
    ("ordinary-unknown", "missing author identity"),
    ("maintenance-pr", "maintenance files unavailable"),
    ("maintenance-cap", "overflow_prs"),
    ("maintenance-ci", "CI failed; general candidate requiring attention"),
    ("maintenance-linked", "linked development Packet or Owner-parked unit remains counted by existing rules"),
])
def test_dual_summary_preserves_admission_diagnostics(
        scope_plan, tmp_path, diagnostic_cli, monkeypatch, fmt, case, reason):
    from tests import test_auto03a_passive_maintenance as maintenance
    req, fake = request(), T0()
    if case == "maintenance-mode":
        maintenance.switch(scope_plan, "- 被動維護：啟用")
    elif case == "mode":
        switch(scope_plan, "- 雙佇列：啟用")
    elif case == "scope":
        scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
            "- 計數範圍：", "- 缺少範圍："), encoding="utf-8")
    elif case == "inventory":
        req = replace(req, complete_at=None)
    elif case.startswith("ready"):
        req, fake = request(1), T0(1)
        fake.rows[0]["author"] = {"login": "fixture-owner", "is_bot": False}
        if case == "ready":
            fake.rows[0]["isDraft"] = True
        elif case == "ready-head":
            fake.rows[0]["headRefOid"] = "f" * 40
        elif case == "ready-unverifiable":
            fake.responses[f"head={HEAD}"] = RuntimeError("rollup unavailable")
        elif case == "ready-checks":
            fake.responses[f"head={HEAD}"] = rollup([dict(CHECK, conclusion="FAILURE")])
        elif case == "ready-merge":
            req = replace(req, next_merge=ready(1)[0])
            fake.rows[0]["mergeable"] = "CONFLICTING"
        else:
            fake.responses[f"repos/{REPO}/issues/comments/1"] = {
                "issue_url": f"https://api.github.com/repos/{REPO}/issues/{2 if case == 'ready-other-pr' else 1}",
                "body": f"ACCEPT for HEAD `{HEAD}`" if case == "ready-other-pr" else "review pending"}
    elif case == "shadow":
        def failed_shadow(*args, **kwargs):
            raise RuntimeError("shadow unavailable")
        monkeypatch.setattr(current.O300, "_shadow", failed_shadow)
    elif case == "ordinary-unknown":
        fake = T0(1)
    else:
        maintenance.switch(scope_plan)
        fake = maintenance.T0(2 if case == "maintenance-cap" else 1)
        if case == "maintenance-pr":
            fake.overrides[f"repos/{REPO}/pulls/547/files?per_page=100&page=1"] = RuntimeError(reason)
        elif case == "maintenance-ci":
            fake.ci = rollup([dict(CHECK, conclusion="FAILURE")])
        elif case == "maintenance-linked":
            packet = make_packet(tmp_path / "development", "development")
            req = replace(req, units=(f"development={packet}",), links=(("development", f"{REPO}#547", HEAD),))

    actual = req.admit("O300-new", None, now=NOW, runner=fake, plan=scope_plan)
    output = diagnostic_cli(req, fake, fmt)
    assert reason in output
    assert len(output) <= (700 if fmt == "human" else 850), (case, fmt, len(output), output)
    # Capacity alone is never labelled as the permission to start work.
    assert "start_allowed" not in output
    assert "queue_capacity_available" in output
    if fmt == "json":
        observed = json.loads(output)["wip"]
        assert observed["shadow"]["queue_capacity_available"] == actual["shadow"]["start_allowed"]
        assert observed["mode"] == actual["mode"]
        assert observed["active"] == actual["active"]
        assert observed["maintenance"]["mode_basis"] == actual["maintenance"]["mode_basis"]
        if case.startswith("ready"):
            assert observed["shadow"]["not_ready"] == {reason: ["#1"]}
        elif case in {"maintenance-pr", "ordinary-unknown"}:
            number = 547 if case == "maintenance-pr" else 1
            assert observed["maintenance"]["prs"][f"#{number}"]["classification"] == "UNKNOWN"
        elif case == "maintenance-ci":
            assert observed["maintenance"]["prs"]["#547"]["ci"] == "failed"
        elif case == "maintenance-cap":
            assert observed["maintenance"]["overflow_prs"] == ["#548"]
            assert observed["maintenance"]["overflow_count"] == 1
        elif case == "maintenance-linked":
            assert observed["maintenance"]["prs"]["#547"]["capacity_reason"] == reason
            assert observed["maintenance"]["exempt_prs"] == []
    if case in {"maintenance-mode", "mode", "scope", "inventory", "shadow"}:
        assert not actual["allowed"]
    else:
        # An ineligible Ready/maintenance PR remains counted, but spare
        # capacity can still admit a separate eligible candidate.
        assert actual["allowed"]


@pytest.mark.parametrize("fmt", ["human", "json"])
def test_dual_summary_distinguishes_scope_review_due(scope_plan, diagnostic_cli, fmt):
    req, fake = request(), T0()
    not_due = diagnostic_cli(req, fake, fmt)
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
        "複查 2026-12-28", "複查 2026-12-13"), encoding="utf-8")
    due = diagnostic_cli(req, fake, fmt)
    assert due != not_due
    assert max(len(not_due), len(due)) <= (700 if fmt == "human" else 850)
    assert "scope_review_due" in due and REPO in due
    if fmt == "json":
        assert json.loads(not_due)["wip"]["scope_review_due"] is False
        assert json.loads(due)["wip"]["scope_review_due"] is True
    # This is an advisory warning; it must not invent an admission block.
    assert req.admit("O300-new", None, now=NOW, runner=fake, plan=scope_plan)["allowed"]


@pytest.mark.parametrize("fmt,budget", [("human", 700), ("json", 850)])
def test_dual_summary_multiple_warnings_fit_after_success_evidence_is_compacted(
        scope_plan, diagnostic_cli, fmt, budget):
    from tests import test_auto03a_passive_maintenance as maintenance
    maintenance.switch(scope_plan)
    fake = maintenance.T0(3)
    fake.overrides[f"repos/{REPO}/pulls/547/files?per_page=100&page=1"] = RuntimeError(
        "maintenance files unavailable")
    fake.overrides[f"repos/{REPO}/pulls/548/commits?per_page=100&page=1"] = RuntimeError(
        "maintenance commits unavailable")
    req = request()
    for pr in T0(2).rows:
        # These known non-bot rows must not add maintenance summary noise.
        fake.rows.append(dict(pr, author={"login": "fixture-owner", "is_bot": False}))
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
        "複查 2026-12-28", "複查 2026-12-13"), encoding="utf-8")
    output = diagnostic_cli(req, fake, fmt)
    # Formerly an oversized exception; neither these warnings nor the third
    # PR's successful maintenance proof now justify exceeding the budget.
    assert len(output) <= budget
    assert "scope_review_due" in output and "maintenance files unavailable" in output
    assert "maintenance commits unavailable" in output
    assert "verified Dependabot commits" not in output
    assert "#549" in output
    assert "author is not the Dependabot App" not in output
    actual = req.admit("O300-new", None, now=NOW, runner=fake, plan=scope_plan)
    assert actual["maintenance"]["exempt_prs"] == [f"{REPO}#549"]
    if fmt == "json":
        observed = json.loads(output)["wip"]
        assert observed["scope_review_due"] is True
        assert set(observed["maintenance"]["prs"]) == {
            "#547", "#548"}


@pytest.mark.parametrize("fmt,budget", [("human", 700), ("json", 850)])
def test_dual_summary_five_ready_blockers_share_one_reason(
        diagnostic_cli, fmt, budget):
    fake = T0(5)
    for pr in fake.rows:
        pr["author"] = {"login": "fixture-owner", "is_bot": False}
    fake.responses[f"head={HEAD}"] = rollup([dict(CHECK, conclusion="FAILURE")])
    output = diagnostic_cli(request(5), fake, fmt)
    reason = "checks missing or not passing"
    assert len(output) <= budget
    assert output.count(reason) == 1
    for number in range(1, 6):
        assert f"#{number}" in output
    if fmt == "json":
        assert json.loads(output)["wip"]["shadow"]["not_ready"] == {
            reason: [f"#{number}" for number in range(1, 6)]}
    full = diagnostic_cli(request(5), fake, fmt, details=True)
    assert full.count(reason) == 5


@pytest.mark.parametrize("fmt,budget", [("human", 700), ("json", 850)])
def test_dual_summary_five_independent_query_failures_exceed_budget_without_losing_reasons(
        scope_plan, diagnostic_cli, fmt, budget):
    from tests import test_auto03a_passive_maintenance as maintenance
    maintenance.switch(scope_plan)
    fake = maintenance.T0(5)
    reasons = {}
    for number in range(547, 552):
        # Five independently failed API queries with source-specific details
        # cannot all fit 700/850. Preserve every reason; this explicit exception
        # does not loosen the normal or single-warning budgets above.
        reason = f"maintenance files unavailable for PR #{number}: HTTP 503 Service Unavailable; retry-after=60"
        fake.overrides[f"repos/{REPO}/pulls/{number}/files?per_page=100&page=1"] = RuntimeError(reason)
        reasons[f"#{number}"] = reason
    output = diagnostic_cli(request(), fake, fmt)
    assert len(output) > budget
    for reason in reasons.values():
        assert reason in output
    if fmt == "json":
        observed = json.loads(output)["wip"]["maintenance"]["prs"]
        assert {key: row["reason"] for key, row in observed.items()} == reasons
        assert all(row["classification"] == "UNKNOWN" for row in observed.values())


def test_dual_summary_multiple_repositories_keep_pr_identity_and_all_diagnostics():
    # A shared PR number across repositories must never become ambiguous.
    other = "other/repository"
    first, second = f"{REPO}#547", f"{other}#547"
    observation = {
        "scope": [REPO, other], "active": 2, "ready": 0,
        "shadow": {"active": 2, "ready": 0, "ready_prs": [], "start_allowed": False,
                   "not_ready": {first: "draft", second: "draft"}},
        "maintenance": {"prs": {
            first: {"classification": "maintenance", "reason": "successful proof", "ci": "absent",
                    "head": HEAD, "warning": "new warning"},
            second: {"classification": "UNKNOWN", "reason": "query failed", "head": HEAD}},
            "exempt_prs": [], "shadow_exempt_prs": [first], "overflow_prs": []}}
    before = json.dumps(observation, sort_keys=True)
    summary = current._wip_summary(observation)
    assert summary["shadow"]["not_ready"] == {"draft": [first, second]}
    assert summary["maintenance"]["shadow_exempt_prs"] == [first]
    assert summary["maintenance"]["prs"] == {
        first: {"classification": "maintenance", "warning": "new warning"},
        second: {"classification": "UNKNOWN", "reason": "query failed"}}
    assert json.dumps(observation, sort_keys=True) == before


@pytest.mark.parametrize("fmt", ["human", "json"])
@pytest.mark.parametrize("case,capacity,allowed,decision", [
    ("start", True, True, "start"),
    ("eligibility", True, False, "missing original eligibility"),
    ("finish", False, True, "finish"),
])
def test_dual_summary_preserves_actual_decision_separately_from_capacity(
        scope_plan, tmp_path, diagnostic_cli, monkeypatch, fmt, case, capacity, allowed, decision):
    req, fake = request(), T0()
    task_id, packet = "O300-new", None
    if case == "eligibility":
        req = replace(req, qualified_by=None)
    elif case == "finish":
        task_id = "active"
        packet = make_packet(tmp_path / "active", task_id).resolve()
        req = replace(req, units=(f"{task_id}={packet}",), start=None, finish=task_id, complete_at=None)
    actual = req.admit(task_id, packet, now=NOW, runner=fake, plan=scope_plan)
    assert actual["shadow"]["start_allowed"] is capacity
    assert actual["allowed"] is allowed and actual["decision"] == decision
    before = json.dumps(actual, sort_keys=True)
    monkeypatch.setattr(current.O300, "observe", lambda self, **kwargs: actual)
    output = diagnostic_cli(req, fake, fmt)
    assert "start_allowed" not in output
    assert "queue_capacity_available" in output and decision in output
    if fmt == "json":
        observed = json.loads(output)["wip"]
        assert observed["shadow"]["queue_capacity_available"] is capacity
        assert observed["allowed"] is allowed and observed["decision"] == decision
    else:
        assert f"allowed={str(allowed).lower()}" in output
    # Summary projection must never mutate the complete decision/evidence.
    assert json.dumps(actual, sort_keys=True) == before


def test_dual_summary_retains_new_diagnostic_fields(scope_plan, diagnostic_cli, monkeypatch):
    original = current.O300.observe

    def with_diagnostics(self, **kwargs):
        observed = original(self, **kwargs)
        observed["inventory_warning"] = {"reason": "inventory diagnostic", "state": "UNKNOWN"}
        observed["shadow"]["warning"] = "Ready diagnostic"
        observed["maintenance"]["reason"] = "maintenance diagnostic"
        observed["maintenance"]["prs"] = {"example#1": {
            "classification": "UNKNOWN", "reason": "classification diagnostic",
            "capacity_reason": "capacity diagnostic", "warning": "PR diagnostic", "head": HEAD},
            "example#2": {"classification": "ordinary", "reason": "author is not the Dependabot App",
                          "warning": "ordinary PR diagnostic", "head": HEAD}}
        return observed

    monkeypatch.setattr(current.O300, "observe", with_diagnostics)
    observed = json.loads(diagnostic_cli(request(), T0()))["wip"]
    assert observed["inventory_warning"] == {"reason": "inventory diagnostic", "state": "UNKNOWN"}
    assert observed["shadow"]["warning"] == "Ready diagnostic"
    assert observed["maintenance"]["reason"] == "maintenance diagnostic"
    assert observed["maintenance"]["prs"]["example#1"]["warning"] == "PR diagnostic"
    assert observed["maintenance"]["prs"]["example#2"]["warning"] == "ordinary PR diagnostic"


@pytest.fixture(scope="module")
def pre_dual_summary():
    # Execute the actual local baseline bytes, never a reconstructed oracle.
    source = subprocess.run(["git", "show", "50260760:governance_tools/plan_current_state.py"],
                            cwd=ROOT, capture_output=True, check=True, timeout=15).stdout
    module = ModuleType("_plan_current_state_50260760")
    module.__file__ = str(ROOT / "governance_tools" / "plan_current_state.py")
    with patch.dict(sys.modules, {module.__name__: module}):
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


@pytest.mark.parametrize("fmt", ["human", "json"])
@pytest.mark.parametrize("details", [False, True])
@pytest.mark.parametrize("case", ["default", "inventory-unknown", "ready", "maintenance-unknown",
                                  "maintenance-off", "maintenance-on", "maintenance-overflow", "mixed"])
def test_default_old_cli_bytes_match_50260760(
        scope_plan, diagnostic_cli, pre_dual_summary, fmt, details, case):
    switch(scope_plan, "")
    req, fake = request(), T0()
    if case == "inventory-unknown":
        req = replace(req, complete_at=None)
    elif case == "ready":
        req, fake = request(1), T0(1)
    elif case == "maintenance-unknown":
        from tests.test_auto03a_passive_maintenance import switch as maintenance_switch
        maintenance_switch(scope_plan, "- 被動維護：啟用")
    elif case.startswith("maintenance-") or case == "mixed":
        from tests import test_auto03a_passive_maintenance as maintenance
        fake = maintenance.T0(2 if case == "maintenance-overflow" else 1)
        if case != "maintenance-off":
            maintenance.switch(scope_plan)
        if case == "mixed":
            ordinary = T0(5)
            for pr in ordinary.rows:
                pr["author"] = {"login": "fixture-owner", "is_bot": False}
            fake.rows.extend(ordinary.rows)
            req = request(5)
    expected = diagnostic_cli(req, fake, fmt, module=pre_dual_summary, details=details)
    actual = diagnostic_cli(req, fake, fmt, details=details)
    assert actual.encode("utf-8") == expected.encode("utf-8")


# FV-A1 oracle, fixed before implementation from AUTO-01a §§1.3–1.4 and
# SOLO_OWNER_MERGE_AUTHORITY_CONTRACT.md (reviewed head/current-base predicates):
# COMPLETED belongs to the dispatched HEAD. It cannot qualify another HEAD.
# Base-only advance keeps Ready until the next candidate's integration refresh;
# a failed refresh returns it to Active. Fresh exact-version evidence can restore
# Ready. The Controller's other attestations and actual merge remain outside this
# offline test's claim. Never change this oracle to accommodate a failing test.
def _fva1_completed_lookup(worktree, monkeypatch, *, head_advances=0, base_advance=False):
    repo, base = worktree
    identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
    _git(repo, *identity, "commit", "--allow-empty", "-m", "FV-A1 candidate")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/heads/fva1-base", base)
    old_merge = _git(repo, *identity, "commit-tree", f"{head}^{{tree}}",
                     "-p", base, "-p", head, "-m", "FV-A1 old integration evidence")
    packet, digest = _packet(repo, [_route("lookup", "read_git_head", native=True)])
    fake = T0(1)
    fake.rows[0].update(headRefOid=head, baseRefOid=base)
    key, _, ref = ready(1)
    review_endpoint = f"repos/{REPO}/issues/comments/1"
    fake.responses[review_endpoint] = {
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
        "body": f"ACCEPT for HEAD `{head}`",
    }
    fake.responses[f"repos/{REPO}/compare/{base}...{head}"] = {
        "base_commit": {"sha": base}, "merge_base_commit": {"sha": base}, "status": "ahead",
    }
    fake.responses[f"repos/{REPO}/git/ref/pull/1/merge"] = {"object": {"sha": old_merge}}
    fake.responses[f"repos/{REPO}/git/commits/{old_merge}"] = {
        "sha": old_merge, "parents": [{"sha": base}, {"sha": head}],
    }
    req = request(units=(f"cfi-fixture={packet}",), links=(("cfi-fixture", key, head),),
                  ready=((key, head, ref),), start=None, finish="cfi-fixture")
    monkeypatch.setattr(current.t0, "_runner", fake)
    # dispatch_env redirects every policy read to the existing temporary PLAN.
    before = req.observe(runner=fake)
    assert before["shadow"]["ready_prs"] == [key]
    launches = []

    def native_lookup(route, prompt, *, cwd, deterministic_cmd, **kwargs):
        launches.append(route)
        assert cwd == str(repo) and kwargs["timeout"] == 120
        assert _git(repo, "rev-parse", "HEAD") == head
        assert status.reconcile_report(packet)["reserved_count"] == 1
        # A previously Ready candidate is also withheld while work is in flight.
        running = req.observe(runner=fake)["shadow"]
        assert running["ready"] == 0
        assert running["not_ready"][key] == "Run State has unresolved attempts or changed packet"
        observed = _git(repo, "rev-parse", "HEAD")
        for number in range(head_advances):
            _git(repo, *identity, "commit", "--allow-empty", "-m", f"FV-A1 HEAD advance {number + 1}")
        if base_advance:
            advanced_base = _git(repo, *identity, "commit-tree", f"{base}^{{tree}}",
                                 "-p", base, "-m", "FV-A1 base advance during lookup")
            _git(repo, "update-ref", "refs/heads/fva1-base", advanced_base, base)
            fake.rows[0]["baseRefOid"] = advanced_base
        fake.rows[0]["headRefOid"] = _git(repo, "rev-parse", "HEAD")
        # The real read was at X; movement happens before the executor returns,
        # hence before dispatch receipt creation and Run State completion write.
        records = [
            {"type": "item.completed", "item": {"type": "command_execution",
             "command": "git rev-parse --verify HEAD", "exit_code": 0, "aggregated_output": observed}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": observed}},
        ]
        return {"rc": 0, "stdout": "\n".join(map(json.dumps, records)), "effective_model": "gpt-6-luna"}

    monkeypatch.setattr(model_select_dispatch, "_live_executor", native_lookup)
    monkeypatch.setattr(orchestrator_dispatch, "_codex_sandbox_command",
                        lambda root, git: [git, "rev-parse", "--verify", "HEAD"])
    completed = orchestrator_dispatch.advance_codex(
        packet, repo_root=repo, approved_packet_sha256=digest, expected_head=head,
        approved_profiles=("gpt-6-luna",), o300=req,
    )
    assert len(launches) == 1
    assert [entry["status"] for entry in completed["advance"]["routes"]] == ["COMPLETED"]
    persisted = json.loads((packet.parent / "run-state.md").read_text(encoding="utf-8").split("```json\n")[1].split("```")[0])
    assert persisted["advance"]["authority"]["head"] == head
    assert persisted["advance"]["attempts"] == completed["advance"]["attempts"]
    receipt = json.loads((repo / completed["advance"]["attempts"][0]["evidence_ref"]).read_text(encoding="utf-8"))
    assert receipt["expected_head"] == head
    assert receipt["preflight"]["status"] == receipt["codex_sandbox_preflight"]["status"] == "COMPLETED"
    assert receipt["dispatch"]["status"] == "COMPLETED"
    assert status.reconcile_report(packet)["reserved_count"] == 0
    current_head, current_base = fake.rows[0]["headRefOid"], fake.rows[0]["baseRefOid"]
    assert _git(repo, "rev-list", "--count", f"{head}..{current_head}") == str(head_advances)
    assert current_base == _git(repo, "rev-parse", "fva1-base")
    assert (current_base != base) is base_advance
    fake.responses[f"repos/{REPO}/compare/{current_base}...{current_head}"] = {
        "base_commit": {"sha": current_base},
        "merge_base_commit": {"sha": base},
        "status": "diverged" if base_advance else "ahead",
    }
    req = replace(req, links=(("cfi-fixture", key, current_head),))
    return repo, packet, digest, head, req, fake


def _fva1_fresh_merge(repo, fake):
    head, base = fake.rows[0]["headRefOid"], fake.rows[0]["baseRefOid"]
    merge = _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit-tree", f"{head}^{{tree}}", "-p", base, "-p", head,
                 "-m", "FV-A1 refreshed integration")
    fake.responses[f"repos/{REPO}/git/ref/pull/1/merge"] = {"object": {"sha": merge}}
    fake.responses[f"repos/{REPO}/git/commits/{merge}"] = {
        "sha": merge, "parents": [{"sha": base}, {"sha": head}],
    }
    return merge


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("head_advances", [0, 1, 2], ids=["unchanged-positive", "X-to-Y", "X-to-Y-to-Z"])
def test_fva1_inflight_head_advance_cannot_rebind_completed_result(
        dispatch_env, worktree, monkeypatch, mode, head_advances):
    switch(dispatch_env, ON if mode == "dual" else "")
    repo, packet, digest, head, req, fake = _fva1_completed_lookup(
        worktree, monkeypatch, head_advances=head_advances,
    )
    key, _, ref = ready(1)
    current_head = _git(repo, "rev-parse", "HEAD")
    state_before = (packet.parent / "run-state.md").read_bytes()
    for next_merge in (None, key):
        result = replace(req, next_merge=next_merge).observe(runner=fake)
        assert result["global"] == 1
        if head_advances:
            assert current_head != head
            assert result["shadow"]["ready"] == 0 and result["shadow"]["active"] == 1
            assert result["shadow"]["not_ready"] == {key: "HEAD changed between observations"}
            # Relabelling the Ready entry as Y does not relabel X's review.
            relabelled = replace(req, ready=((key, current_head, ref),), next_merge=next_merge).observe(runner=fake)
            assert relabelled["shadow"]["ready"] == 0
            assert relabelled["shadow"]["not_ready"] == {key: "review does not accept HEAD"}
        else:
            assert current_head == head
            assert result["shadow"]["ready_prs"] == [key]
            assert result["shadow"]["active"] == 0
            assert (result["active"], result["ready"]) == ((0, 1) if mode == "dual" else (1, 0))
    if head_advances:
        # Even a fresh preflight for Y cannot reuse X's durable Run State.
        with pytest.raises(ValueError, match="different dispatch authority"):
            orchestrator_dispatch.advance_codex(
                packet, repo_root=repo, approved_packet_sha256=digest, expected_head=current_head,
                approved_profiles=("gpt-6-luna",), o300=req,
            )
    assert (packet.parent / "run-state.md").read_bytes() == state_before
    assert len(list(packet.parent.glob("dispatch-*.json"))) == 1


@pytest.mark.parametrize("mode", ["old", "dual"])
def test_fva1_inflight_base_only_advance_preserves_ready_but_rejects_old_integration(
        dispatch_env, worktree, monkeypatch, mode):
    switch(dispatch_env, ON if mode == "dual" else "")
    repo, packet, _, head, req, fake = _fva1_completed_lookup(worktree, monkeypatch, base_advance=True)
    key = ready(1)[0]
    assert _git(repo, "rev-parse", "HEAD") == head
    before = {p.name: p.read_bytes() for p in packet.parent.iterdir() if p.is_file()}
    fake.calls.clear()
    queued = req.observe(runner=fake)
    assert queued["shadow"]["ready_prs"] == [key]
    assert not any("/compare/" in args[-1] for args in fake.calls)
    merging = replace(req, next_merge=key).observe(runner=fake)
    assert merging["shadow"]["ready"] == 0 and merging["shadow"]["active"] == 1
    assert merging["shadow"]["not_ready"] == {key: "merge-time refresh failed or missing"}
    merge = _fva1_fresh_merge(repo, fake)
    fake.responses[f"head={merge}"] = rollup([], head=merge)
    assert replace(req, next_merge=key).observe(runner=fake)["shadow"]["ready"] == 0
    fake.responses[f"head={merge}"] = rollup(head=merge)
    restored = replace(req, next_merge=key).observe(runner=fake)
    assert restored["shadow"]["ready_prs"] == [key]
    assert not restored["shadow"]["not_ready"]
    # No replacement review is needed when only the base moved.
    assert fake.responses[f"repos/{REPO}/issues/comments/1"]["body"] == f"ACCEPT for HEAD `{head}`"
    assert before == {p.name: p.read_bytes() for p in packet.parent.iterdir() if p.is_file()}


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("head_advances", [1, 2], ids=["one-advance", "two-advances"])
@pytest.mark.parametrize("base_advance", [False, True], ids=["same-base", "new-base"])
def test_fva1_ready_returns_active_then_requires_fresh_head_and_base_evidence(
        dispatch_env, worktree, monkeypatch, mode, head_advances, base_advance):
    switch(dispatch_env, ON if mode == "dual" else "")
    repo, packet, _, _, req, fake = _fva1_completed_lookup(
        worktree, monkeypatch, head_advances=head_advances, base_advance=base_advance,
    )
    key, _, ref = ready(1)
    current_head = fake.rows[0]["headRefOid"]
    before = {p.name: p.read_bytes() for p in packet.parent.iterdir() if p.is_file()}
    # Returning Ready work freezes new starts at the applicable Active limit.
    limit = 4 if mode == "dual" else 2
    req = replace(req, start="O300-new", finish=None,
                  units=(*req.units, *(f"local-{i}" for i in range(limit - 1))))
    invalidated = req.admit("O300-new", None, runner=fake)
    assert invalidated["shadow"]["ready"] == 0 and invalidated["shadow"]["active"] == limit
    assert not invalidated["allowed"]
    assert invalidated["shadow"]["not_ready"] == {key: "HEAD changed between observations"}
    req = replace(req, ready=((key, current_head, ref),))
    assert req.observe(runner=fake)["shadow"]["not_ready"] == {key: "review does not accept HEAD"}
    fake.responses[f"repos/{REPO}/issues/comments/1"]["body"] = f"ACCEPT for HEAD `{current_head}`"
    fake.responses[f"head={current_head}"] = rollup([], head=current_head)
    assert req.observe(runner=fake)["shadow"]["not_ready"] == {key: "checks missing or not passing"}
    fake.responses[f"head={current_head}"] = rollup(head=current_head)
    assert req.observe(runner=fake)["shadow"]["ready_prs"] == [key]
    req = replace(req, next_merge=key)
    if base_advance:
        stale = req.admit("O300-new", None, runner=fake)
        assert stale["shadow"]["not_ready"] == {key: "merge-time refresh failed or missing"}
        assert stale["shadow"]["active"] == limit and not stale["allowed"]
        merge = _fva1_fresh_merge(repo, fake)
        fake.responses[f"head={merge}"] = rollup([], head=merge)
        assert req.observe(runner=fake)["shadow"]["ready"] == 0
        fake.responses[f"head={merge}"] = rollup(head=merge)
    restored = req.admit("O300-new", None, runner=fake)
    assert restored["shadow"]["ready_prs"] == [key] and not restored["shadow"]["not_ready"]
    assert restored["shadow"]["active"] == limit - 1
    assert restored["allowed"] is (mode == "dual")
    assert before == {p.name: p.read_bytes() for p in packet.parent.iterdir() if p.is_file()}
