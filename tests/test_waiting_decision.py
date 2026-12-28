"""Offline acceptance for the Owner-approved waiting-decision classification."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
import subprocess
import sys
from types import ModuleType
from unittest.mock import patch

import pytest

from governance_tools import orchestrator_delivery, orchestrator_dispatch, pr_release_steps
from tests.test_auto01c_dual_queue import OFF, ON, T0, switch
from tests.test_auto01b_admission_scope import declaration, scope_plan
from tests.test_auto01b_ready_shadow import CHECK, HEAD, REPO, ready, rollup, row
from tests.test_o300_wip import CONSUMER, NOW, REQUEST, current
from tests.test_orchestrator_batch_status import make_packet
from tests.test_plan_current_state import plan


WAIT_ON = "- 等待裁決分類：啟用；依據 2026-12-14 Owner 裁決。"
WAIT_OFF = WAIT_ON.replace("啟用", "停用")
CREATED = "2026-12-14T02:00:00Z"
OTHER = CONSUMER.casefold()


def waiting(number, repo=REPO):
    return (f"{repo}#{number}", HEAD, f"https://github.com/{repo}/pull/{number}#issuecomment-{100 + number}")


def comment(number, repo=REPO, **changes):
    return dict({"issue_url": f"https://api.github.com/repos/{repo}/issues/{number}",
                 "body": f"  **DECISION NEEDED for HEAD `{HEAD}`.**  \nA: accept, may miss X. B: reject, delays Y.",
                 "created_at": CREATED}, **changes)


class WaitingT0(T0):
    def __init__(self, count=0):
        super().__init__(count)
        self.pages = {}
        self.views = {}
        self.other_rows = []

    def __call__(self, args, *, timeout):
        endpoint = args[-1]
        if "/issues/comments/" in endpoint and int(endpoint.rsplit("/", 1)[1]) > 100:
            self.calls.append(args)
            if endpoint in self.responses:
                value = self.responses[endpoint]
                if isinstance(value, Exception):
                    raise value
                return json.dumps(value)
            repo = endpoint.split("/issues/")[0].removeprefix("repos/")
            return json.dumps(comment(int(endpoint.rsplit("/", 1)[1]) - 100, repo))
        if "/comments?" in endpoint:
            self.calls.append(args)
            assert args[:2] == ["gh", "api"] and "--paginate" not in args
            path, query = endpoint.split("?")
            assert set(query.split("&")) == {"per_page=100", "since=2026-12-14T01:59:59Z"}
            value = self.pages.get(path, [])
            if isinstance(value, Exception):
                raise value
            return json.dumps(value)
        if args[1:3] == ["pr", "list"] and args[4] == OTHER:
            self.calls.append(args)
            return json.dumps(self.other_rows)
        if args[1:3] == ["pr", "view"] and (args[5], int(args[3])) in self.views:
            self.calls.append(args)
            return json.dumps(self.views[args[5], int(args[3])])
        return super().__call__(args, timeout=timeout)


@pytest.fixture
def dual(scope_plan):
    switch(scope_plan, ON + "\n" + WAIT_ON)
    return scope_plan


def request(*numbers, **changes):
    values = dict(consumers=(), units=tuple(f"work-{n}" for n in numbers),
                  links=tuple((f"work-{n}", *waiting(n)[:2]) for n in numbers),
                  waiting=tuple(waiting(n) for n in numbers))
    return replace(REQUEST, **(values | changes))


def admit(path, fake, req):
    return req.admit("O300-new", None, now=NOW, runner=fake, plan=path)


def counts(result):
    return result["active"], result["ready"], result["waiting"], result["allowed"]


def test_four_active_with_one_verified_waiting_allows_start(dual):
    fake = WaitingT0(4)
    result = admit(dual, fake, request(1))
    assert counts(result) == (3, 0, 1, True)
    assert current._wip_summary(result)["shadow"]["waiting_prs"] == ["#1"]
    assert waiting(1)[2] in result["shadow"]["waiting_prs"].values()
    assert "request states the options and their impact" in result["shadow"]["waiting_controller_attested"]
    assert len([args for args in fake.calls if "/comments?" in args[-1]]) == 1


def test_fenced_waiting_example_leaves_dual_output_off(scope_plan):
    switch(scope_plan, ON + "\n```text\n" + WAIT_ON + "\n```")
    result = admit(scope_plan, WaitingT0(4), request(1))
    assert result["mode"] == "dual" and result["active"] == 4 and not result["allowed"]
    assert "waiting" not in result and result["shadow"]["waiting_reason"]


@pytest.mark.parametrize("mode", ["explicit-off", "absent", "old"])
def test_waiting_flag_when_off_frees_no_capacity(scope_plan, mode):
    switch(scope_plan, {"explicit-off": ON + "\n" + WAIT_OFF, "absent": ON,
                        "old": OFF + "\n" + WAIT_ON}[mode])
    fake = WaitingT0(4)
    result = admit(scope_plan, fake, request(1))
    assert (result["active"], result["ready"], result["allowed"]) == (4, 0, False)
    assert result["shadow"]["waiting_reason"]
    assert [args[1:3] for args in fake.calls] == [["pr", "list"]]


@pytest.fixture(scope="module")
def waiting_base():
    source = subprocess.run(
        ["git", "show", "f68bebbde068d38a6f5aaee29a97dfbe49ec8ba2:governance_tools/plan_current_state.py"],
        capture_output=True, check=True, timeout=15,
    ).stdout
    module = ModuleType("_waiting_decision_base")
    module.__file__ = current.__file__
    with patch.dict(sys.modules, {module.__name__: module}):
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


@pytest.mark.parametrize("switches", [ON, ON + "\n" + WAIT_OFF, OFF + "\n" + WAIT_ON])
@pytest.mark.parametrize("fmt", ["human", "json"])
@pytest.mark.parametrize("details", [False, True])
def test_off_mode_matches_base_bytes_and_ready_query_order(
        scope_plan, waiting_base, switches, fmt, details, monkeypatch, capsys):
    switch(scope_plan, switches)
    monkeypatch.chdir(scope_plan.parent)
    args = ["--format", fmt, "--complete-at", NOW.isoformat(), "--ready", *ready(2),
            "--ready", *ready(1), "--next-merge", ready(1)[0]]
    if details:
        args += ["--maintenance-details"]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    before, after = T0(4), T0(4)
    monkeypatch.setattr(waiting_base, "datetime", Clock)
    monkeypatch.setattr(current, "datetime", Clock)
    monkeypatch.setattr(current.t0, "_runner", before)
    waiting_base.main(args)
    expected = capsys.readouterr().out
    monkeypatch.setattr(current.t0, "_runner", after)
    current.main(args)
    actual = capsys.readouterr().out
    assert actual.encode("utf-8") == expected.encode("utf-8")
    assert after.calls == before.calls


@pytest.mark.parametrize("scenario,expected", [
    ("running-ci", (4, 0, 0, False)), ("failed-ci", (4, 0, 0, False)),
    ("missing-rules-check", (4, 0, 0, False)), ("draft", (4, 0, 0, False)),
    ("changed-live-head", (4, 0, 0, False)), ("other-pr-comment", (4, 0, 0, False)),
    ("missing-request-line", (4, 0, 0, False)), ("unlinked", (4, 0, 0, False)),
    ("url-of-other-pr", (4, 0, 0, False)),
    ("changed-list-head", ("UNKNOWN", "UNKNOWN", "UNKNOWN", False)),
    ("closed-after-list", (4, 0, 0, False)),
    ("view-failure", (4, 0, 0, False)),
    ("checks-failure", (4, 0, 0, False)),
    ("rules-failure", (4, 0, 0, False)),
    ("request-failure", (4, 0, 0, False)),
    ("comment-page-failure", (4, 0, 0, False)),
    ("possibly-truncated-comments", (4, 0, 0, False)),
])
def test_unverified_waiting_never_frees_capacity(dual, scenario, expected):
    fake, req = WaitingT0(4), request(1)
    request_endpoint = f"repos/{REPO}/issues/comments/101"
    page_endpoint = f"repos/{REPO}/issues/1/comments"
    outage = subprocess.CalledProcessError(1, "gh")
    if scenario in ("running-ci", "failed-ci"):
        check = (dict(CHECK, status="IN_PROGRESS", conclusion=None) if scenario == "running-ci"
                 else dict(CHECK, conclusion="FAILURE"))
        fake.responses[f"head={HEAD}"] = rollup([check])
    elif scenario == "draft":
        fake.rows[0]["isDraft"] = True
    elif scenario == "changed-live-head":
        fake.views[REPO, 1] = row(1, headRefOid="b" * 40)
    elif scenario == "changed-list-head":
        fake.rows[0]["headRefOid"] = "b" * 40
    elif scenario == "closed-after-list":
        fake.views[REPO, 1] = row(1, state="CLOSED")
    elif scenario == "other-pr-comment":
        fake.responses[request_endpoint] = comment(2)
    elif scenario == "missing-request-line":
        fake.responses[request_endpoint] = comment(1, body=f"Prose DECISION NEEDED for HEAD {HEAD}")
    elif scenario == "url-of-other-pr":
        req = request(1, waiting=((*waiting(1)[:2], waiting(2)[2]),))
    elif scenario == "unlinked":
        req = request(waiting=(waiting(1),))
    elif scenario == "view-failure":
        fake.responses["number,state,isDraft,headRefOid,baseRefName"] = outage
    elif scenario == "checks-failure":
        fake.responses[f"head={HEAD}"] = outage
    elif scenario in ("missing-rules-check", "rules-failure"):
        fake.responses[f"repos/{REPO}/rules/branches/main?per_page=100"] = (
            outage if scenario == "rules-failure" else [
                {"type": "required_status_checks", "parameters": {
                    "required_status_checks": [{"context": "another-build", "integration_id": 42}]}}])
    elif scenario == "request-failure":
        fake.responses[request_endpoint] = outage
    elif scenario == "comment-page-failure":
        fake.pages[page_endpoint] = outage
    else:
        fake.pages[page_endpoint] = [{"body": "discussion"}] * 100
    result = admit(dual, fake, req)
    assert counts(result) == expected
    assert (result["shadow"]["reason"] if scenario == "changed-list-head"
            else result["shadow"]["not_ready"][waiting(1)[0]])


@pytest.mark.parametrize("status", ["RESERVED", "HOLD", "changed-packet"])
def test_unresolved_run_state_keeps_unit_active(dual, tmp_path, status):
    attempt_status = "COMPLETED" if status == "changed-packet" else status
    packet = make_packet(tmp_path / "work", "work-1", (("build", attempt_status),))
    if status == "changed-packet":
        packet.write_bytes(packet.read_bytes() + b"\n")
    result = admit(dual, WaitingT0(4), request(1, units=(f"work-1={packet}",)))
    assert counts(result) == (4, 0, 0, False)
    assert result["shadow"]["not_ready"][waiting(1)[0]]


def test_answer_returns_waiting_to_active_and_exact_packet_can_finish_at_five(dual, tmp_path):
    packet = make_packet(tmp_path / "work", "work-1")
    req = request(1, units=(f"work-1={packet}",))
    fake = WaitingT0(5)
    assert counts(admit(dual, fake, req)) == (4, 0, 1, False)
    fake.pages[f"repos/{REPO}/issues/1/comments"] = [
        {"body": f"**DECISION ANSWERED for `{waiting(1)[2]}`**"}]
    assert counts(admit(dual, fake, req)) == (5, 0, 0, False)
    finish = replace(req, start=None, finish="work-1")
    assert finish.admit("work-1", packet.resolve(), now=NOW, runner=fake, plan=dual)["allowed"]
    assert not finish.admit("work-1", packet.parent, now=NOW, runner=fake, plan=dual)["allowed"]


@pytest.mark.parametrize("entries,ready_entries", [
    pytest.param((waiting(1),), (ready(1),), id="also-ready"),
    pytest.param((waiting(1), waiting(1)), (), id="declared-twice"),
    pytest.param((waiting(1, OTHER),), (), id="outside-scope"),
    pytest.param((waiting(2),), (), id="not-open"),
    pytest.param(((waiting(1)[0], HEAD, "not-a-url"),), (), id="malformed-reference"),
])
def test_invalid_waiting_declaration_blocks_even_at_low_inventory(dual, entries, ready_entries):
    result = admit(dual, WaitingT0(1), request(1, waiting=entries, ready=ready_entries))
    assert counts(result) == ("UNKNOWN", "UNKNOWN", "UNKNOWN", False)


@pytest.mark.parametrize("error", [ValueError(), RuntimeError()])
def test_query_error_without_a_message_never_frees_a_slot(dual, error):
    fake = WaitingT0(4)
    fake.responses[f"repos/{REPO}/issues/comments/101"] = error
    result = admit(dual, fake, request(1))
    assert counts(result) == (4, 0, 0, False)
    assert "waiting query failed" in result["shadow"]["not_ready"][waiting(1)[0]]


def test_request_url_of_other_pr_does_not_block_a_start_with_free_capacity(dual):
    req = request(1, waiting=((*waiting(1)[:2], waiting(2)[2]),))
    result = admit(dual, WaitingT0(2), req)
    assert counts(result) == (2, 0, 0, True)
    assert result["shadow"]["not_ready"] == {waiting(1)[0]: "request belongs to another PR"}


@pytest.mark.parametrize("pr_count", [2, 4])
def test_one_unit_ready_and_waiting_on_different_prs_is_unknown(dual, pr_count):
    dual.write_text(dual.read_text(encoding="utf-8").replace(
        declaration(current.FRAMEWORK), declaration(current.FRAMEWORK + ", " + CONSUMER)), encoding="utf-8")
    fake = WaitingT0(pr_count)
    fake.other_rows = [row(2)]
    fake.views[OTHER, 2] = row(2)
    other = waiting(2, OTHER)
    req = request(1, links=(("work-1", *waiting(1)[:2]), ("work-1", *other[:2])),
                  ready=(ready(1),), waiting=(other,))
    assert counts(admit(dual, fake, req)) == ("UNKNOWN", "UNKNOWN", "UNKNOWN", False)


@pytest.mark.parametrize("fmt,budget", [("human", 700), ("json", 850)])
def test_full_waiting_pool_summary_fits_the_budget_and_lists_every_pr(
        dual, fmt, budget, monkeypatch, capsys):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    # Real comment IDs have ten digits.
    numbers = (601, 602, 603, 604)
    entries = [(waiting(n)[0], HEAD, waiting(n)[2].partition("#")[0] + f"#issuecomment-{8135777000 + n}")
               for n in numbers]
    fake = WaitingT0()
    # Without an author each PR adds an unrelated maintenance warning.
    fake.rows = [row(n, author={"login": "fixture-owner", "is_bot": False}) for n in numbers]
    for n in numbers:
        fake.views[REPO, n] = row(n)
        fake.responses[f"repos/{REPO}/issues/comments/{8135777000 + n}"] = comment(n)
    monkeypatch.chdir(dual.parent)
    monkeypatch.setattr(current, "datetime", Clock)
    monkeypatch.setattr(current.t0, "_runner", fake)
    args = ["--format", fmt, "--complete-at", NOW.isoformat()]
    for n, entry in zip(numbers, entries):
        args += ["--unit", f"work-{n}", "--unit-pr", f"work-{n}", *entry[:2], "--waiting", *entry]
    current.main(args)
    output = capsys.readouterr().out
    assert len(output) <= budget, output
    assert all(f"#{n}" in output for n in numbers)
    current.main(args + ["--maintenance-details"])
    details = capsys.readouterr().out
    assert all(entry[2] in details for entry in entries)


def test_failed_waiting_query_does_not_block_a_start_with_free_capacity(dual):
    fake = WaitingT0(3)
    fake.responses[f"repos/{REPO}/issues/comments/101"] = subprocess.CalledProcessError(1, "gh")
    assert counts(admit(dual, fake, request(1, 2))) == (2, 0, 1, True)


def test_two_publications_wait_only_together_and_consume_one_slot(dual):
    dual.write_text(dual.read_text(encoding="utf-8").replace(
        declaration(current.FRAMEWORK), declaration(current.FRAMEWORK + ", " + CONSUMER)), encoding="utf-8")
    other = waiting(2, OTHER)
    fake = WaitingT0(4)
    fake.other_rows = [row(2)]
    fake.views[OTHER, 2] = row(2)
    req = request(1, links=(("work-1", *waiting(1)[:2]), ("work-1", *other[:2])))
    assert counts(admit(dual, fake, req)) == (4, 0, 0, False)
    both = replace(req, waiting=(waiting(1), other))
    result = admit(dual, fake, both)
    assert counts(result) == (3, 0, 1, True)
    assert result["shadow"]["waiting_prs"] == {waiting(1)[0]: waiting(1)[2], other[0]: other[2]}
    # Both declared, one unverified: the whole unit stays Active and counts once.
    fake.responses[f"repos/{OTHER}/issues/comments/102"] = subprocess.CalledProcessError(1, "gh")
    assert counts(admit(dual, fake, both)) == (4, 0, 0, False)


@pytest.mark.parametrize("ready_entries,wait,pr_count,expected", [
    ((ready(1), ready(2)), (3,), 6, (3, 2, 1, True)),
    ((ready(1), ready(2)), (3,), 7, (4, 2, 1, False)),
    ((ready(1), ready(2)), (3, 4), 7, (3, 2, 2, False)),
    ((ready(1), ready(2)), (3, 4, 5), 8, (4, 2, 2, False)),
    ((ready(1), ready(2), ready(3), ready(4)), (5,), 8, (4, 4, 0, False)),
])
def test_ready_has_priority_when_waiting_shares_the_four_slot_pool(
        dual, ready_entries, wait, pr_count, expected):
    result = admit(dual, WaitingT0(pr_count), request(*wait, ready=ready_entries))
    assert counts(result) == expected
    if len(wait) > expected[2]:
        assert waiting(wait[-1])[0] in result["shadow"]["not_ready"]


@pytest.mark.parametrize("scenario", ["stale-inventory", "failed-list"])
def test_stale_or_failed_inventory_is_unknown(dual, scenario):
    fake, req = WaitingT0(1), request(1)
    if scenario == "stale-inventory":
        req = replace(req, complete_at=(NOW - timedelta(minutes=5, seconds=1)).isoformat())
    else:
        fake.responses["number,state,isDraft,headRefOid,statusCheckRollup,author,headRefName,baseRefName"] = (
            subprocess.CalledProcessError(1, "gh"))
    result = admit(dual, fake, req)
    assert result["global"] == "UNKNOWN"
    assert counts(result) == ("UNKNOWN", "UNKNOWN", "UNKNOWN", False)


@pytest.mark.parametrize("line", [WAIT_ON + "\n" + WAIT_OFF, WAIT_ON.replace("2026-12-14", "2026-02-30"),
                                  WAIT_ON.replace("：", ":"), "unreadable"])
def test_invalid_waiting_source_blocks_starts_but_allows_exact_finish(scope_plan, tmp_path, line):
    switch(scope_plan, ON + "\n" + line)
    packet = make_packet(tmp_path / "work", "work-1")
    req = request(1, units=(f"work-1={packet}",))
    path = tmp_path / "missing.md" if line == "unreadable" else scope_plan
    assert admit(path, WaitingT0(1), req)["active"] == "UNKNOWN"
    assert not admit(path, WaitingT0(1), req)["allowed"]
    finish = replace(req, start=None, finish="work-1")
    assert finish.admit("work-1", packet.resolve(), now=NOW, runner=WaitingT0(1), plan=path)["allowed"]


def test_parked_waiting_unit_is_counted_only_as_parked(dual):
    req = request(1, parked=(("work-1", "Owner decision", "parked", "2026-12-20T00:00Z"),))
    result = admit(dual, WaitingT0(4), req)
    assert result["global"] == 3
    assert counts(result) == (3, 0, 0, True)


def test_maintenance_exempt_waiting_unit_does_not_free_second_slot(dual):
    from tests.test_auto03a_passive_maintenance import T0 as MaintenanceT0, switch as maintenance_switch

    maintenance_switch(dual)
    fake = MaintenanceT0()
    result = admit(dual, fake, request(547))
    assert result["maintenance"]["exempt_prs"] == [waiting(547)[0]]
    assert counts(result) == (0, 0, 0, True)
    assert result["shadow"]["not_ready"] == {waiting(547)[0]: "maintenance exempt"}


def test_waiting_pr_is_refused_as_next_merge(dual):
    result = admit(dual, WaitingT0(1), request(1, next_merge=waiting(1)[0]))
    assert counts(result) == ("UNKNOWN", "UNKNOWN", "UNKNOWN", False)
    assert "next merge candidate" in result["shadow"]["reason"]


def test_waiting_pr_does_not_bypass_existing_merge_rejection(dual):
    assert counts(admit(dual, WaitingT0(1), request(1))) == (0, 0, 1, True)
    order = {"repo": REPO, "pr": 1, "head": HEAD, "steps": ["merge"],
             "owner_words": "fixture merge order", "owner_ref": "fixture"}

    def runner(args):
        if args[:3] == ["gh", "pr", "view"]:
            return json.dumps(row(1, mergeStateStatus="BLOCKED"))
        assert args[:3] == ["gh", "api", "graphql"]
        return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": False}, "nodes": []}}}}})

    result = pr_release_steps.plan_step(order, "merge", runner=runner)
    assert not result["allowed"] and result["argv"] is None
    assert result["reasons"] == ["merge_check_failed:pr_not_ready"]


@pytest.mark.parametrize("delivery", [False, True], ids=["dispatch", "delivery"])
def test_shared_dispatch_cli_passes_repeatable_waiting_entries(monkeypatch, capsys, delivery):
    def advance(*args, o300, **kwargs):
        return {"entries": o300.waiting}

    target, name = ((orchestrator_delivery, "advance_delivery") if delivery
                    else (orchestrator_dispatch, "advance_codex"))
    monkeypatch.setattr(target, name, advance)
    args = ["--task-packet", "packet.md", "--repo-root", ".", "--approved-packet-sha256", HEAD,
            "--expected-head", HEAD, "--waiting", *waiting(1), "--waiting", *waiting(2)]
    if delivery:
        args += ["--delivery-worktree", "."]
    assert orchestrator_dispatch.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"entries": [list(waiting(1)), list(waiting(2))]}
