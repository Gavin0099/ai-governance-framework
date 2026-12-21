"""Slice 2 acceptance: one short read-only view, no inferred WIP capacity."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess

import pytest

from governance_tools import plan_current_state as current


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 14, 3, tzinfo=timezone.utc)
PR = {"number": 12, "state": "OPEN", "isDraft": True, "headRefOid": "b" * 40,
      "statusCheckRollup": [{"__typename": "CheckRun", "status": "IN_PROGRESS"}]}


@pytest.fixture
def plan(tmp_path):
    path = tmp_path / "PLAN.md"
    path.write_text("""# PLAN
## Canonical Planning Surface
> **最後更新**: 2026-12-14
> **Owner**: test
> **Freshness**: Sprint (7d)
| Current State | Value |
|---|---|
| 北極星 | Goal |
| 優先序 | First |
| 模式 | Read only |
| 下一步 | Review |
| 權限 | Owner only. |
~~~
| 模式 | PRIVATE |
~~~
## Current Sprint
- [>] Live
- [ ] Future
- [x] Old
## Active Claim Boundaries
### M6 驗收與成本
- Batch 2 frozen
## Current Capability
| 模式 | PRIVATE |
- [>] PRIVATE
## History
- [>] PRIVATE
""" + "PRIVATE" * 1000, encoding="utf-8")
    return path


@pytest.fixture
def taipei_plan(plan):
    config = plan.parent / ".governance"
    config.mkdir()
    (config / "plan-utc-offset").write_bytes((ROOT / ".governance/plan-utc-offset").read_bytes())
    plan.write_text(plan.read_text(encoding="utf-8").replace("2026-12-14", "2026-12-15"),
                    encoding="utf-8")
    return plan


def query(plan, data=None, days=0, packets=()):
    def runner(argv, *, timeout):
        assert argv[:3] == ["gh", "pr", "list"] and timeout > 0
        assert argv[argv.index("--state") + 1] == "open"
        if isinstance(data, Exception):
            raise data
        return "[]" if data is None else data

    return current.build_state(plan, packets, now=NOW + timedelta(days=days), runner=runner)


def test_live_draft_open_and_empty_inventory_are_not_global_wip(plan):
    empty = query(plan)
    assert empty["wip"]["open_prs"] == 0
    assert empty["wip"]["global"] == "UNKNOWN" and empty["wip"]["reason"]
    assert "未開 PR" in empty["next_action"]
    state = query(plan, json.dumps([PR, dict(PR, number=13, isDraft=False)]))
    assert state["wip"]["open_prs"] == 2
    assert state["wip"]["global"] == "UNKNOWN"
    assert state["active_work"] == ["#12 Draft bbbbbbbb CI=IN_PROGRESS:1",
                                    "#13 Open bbbbbbbb CI=IN_PROGRESS:1", "Live"]
    assert state["next_action"] == "先核對現有 PR。Review"
    assert state["restrictions"] == "Owner only. Batch 2 frozen"
    assert state["source"] == {"sha256": hashlib.sha256(plan.read_bytes()).hexdigest(),
                               "queried_at": NOW.isoformat(), "freshness": "FRESH",
                               "capability_ref": "PLAN.md:23"}


def test_real_plan_is_short_and_contains_limits_not_index_or_history():
    path = ROOT / "PLAN.md"
    lines = path.read_text(encoding="utf-8").splitlines()
    updated, = [re.fullmatch(r"> \*\*最後更新\*\*: (\d{4}-\d{2}-\d{2})", line)[1]
                for line in lines if line.startswith("> **最後更新**:")]
    capability_line, = [n for n, line in enumerate(lines, 1)
                        if re.fullmatch(r"#{2,3} Current Capability", line)]
    # Assess content quality on its declared date, independently of wall time.
    state = current.build_state(path, now=datetime.fromisoformat(updated).replace(tzinfo=timezone.utc),
                                runner=lambda *a, **k: "[]")
    human = current.format_human(state)
    assert state["source"]["freshness"] == "FRESH"
    assert state["source"]["capability_ref"] == f"PLAN.md:{capability_line}"
    assert f"capability_ref=PLAN.md:{capability_line}" in human
    assert "M6" in state["north_star"]
    assert state["priority"] and state["mode"]
    batch_limit, = [line[2:] for line in lines if line.startswith("- Batch 2 原 Codex 上限 ")]
    assert "Owner" in state["restrictions"] and batch_limit in state["restrictions"]
    assert len(human) < 700 and len(json.dumps(state, ensure_ascii=False)) < 850
    for marker in ("Current Capability", "plan-history-", "F30 ", "Authorized R0", "section_index"):
        assert marker not in human and marker not in json.dumps(state)


def test_real_plan_default_observation_follows_declared_queue_mode():
    # This acceptance check intentionally exercises the repository default.
    # The PLAN's declaration and date are inputs, not frozen behavior oracles.
    lines = (ROOT / "PLAN.md").read_text(encoding="utf-8").splitlines()
    updated, = [line.removeprefix("> **最後更新**: ") for line in lines
                if line.startswith("> **最後更新**: ")]
    declarations = [line for line in lines if line.startswith("- 雙佇列：")]
    assert len(declarations) <= 1
    expected = "old"
    if declarations:
        declaration = re.fullmatch(r"- 雙佇列：(啟用|停用)；依據 .+。", declarations[0])
        assert declaration is not None
        expected = "dual" if declaration[1] == "啟用" else "old"
    now = datetime.fromisoformat(updated).replace(hour=12, tzinfo=timezone.utc)
    result = current.O300(complete_at=now.isoformat()).observe(now=now, runner=lambda *a, **k: "[]")
    assert result["mode"] == expected
    assert result["limit"] == {"old": 2, "dual": 4}[expected]



def test_real_plan_records_the_current_owner_queue_decision():
    # Pins the 2026-12-21 Owner decision (dual 4/4/8; grant and passive
    # maintenance off). Changing that decision must update this test in the
    # same step as the PLAN text (#551 section 3).
    plan = ROOT / "PLAN.md"
    assert current.wip_mode(plan)[0] == "dual"
    assert current.mission_grant_mode(plan)[0] == "old"
    assert current.maintenance_mode(plan)[0] == "off"
    lines = plan.read_text(encoding="utf-8").splitlines()
    updated, = [line.removeprefix("> **最後更新**: ") for line in lines
                if line.startswith("> **最後更新**: ")]
    now = datetime.fromisoformat(updated).replace(hour=12, tzinfo=timezone.utc)
    result = current.O300(complete_at=now.isoformat()).observe(now=now, runner=lambda *a, **k: "[]")
    assert (result["mode"], result["limit"]) == ("dual", 4)
    assert (result["shadow"]["ready_limit"], result["shadow"]["total_limit"]) == (4, 8)
    assert result["shadow"]["start_allowed"] is True

@pytest.mark.parametrize("data,reason", [
    (FileNotFoundError(), "FileNotFoundError"), (ConnectionError(), "ConnectionError"),
    (subprocess.TimeoutExpired("gh", 15), "TimeoutExpired"),
    (subprocess.CalledProcessError(4, "gh", output="[]"), "exit=4"),
    ("", "JSONDecodeError"), ("null", "incomplete"), ("{}", "incomplete"),
    ("[null]", "invalid PR"), ("[{}]", "incomplete"),
    (json.dumps([dict(PR, number=True)]), "incomplete"),
    (json.dumps([PR, PR]), "duplicate"),
    (json.dumps([dict(PR, number=i + 1) for i in range(101)]), "incomplete"),
])
def test_failed_or_incomplete_query_never_means_zero(plan, data, reason):
    state = query(plan, data)
    assert state["wip"]["open_prs"] == state["wip"]["global"] == "UNKNOWN"
    assert reason in state["wip"]["reason"]
    assert "不推定" in state["next_action"]


@pytest.mark.parametrize("days,status", [(-1, "ERROR"), (7, "FRESH"), (8, "STALE"), (15, "CRITICAL")])
def test_freshness_boundary(plan, days, status):
    state = query(plan, days=days)
    assert state["source"]["freshness"] == status
    if status != "FRESH":
        assert state["wip"]["global"] == "UNKNOWN" and "PLAN" in state["wip"]["reason"]
        assert "Review" not in state["next_action"]


@pytest.mark.parametrize("taipei,status", [
    ("13T07:30", "ERROR"),   # two days ahead
    ("14T23:59", "ERROR"),   # tomorrow, even one minute before midnight
    ("15T00:00", "FRESH"),
    ("15T07:30", "FRESH"),
    ("15T07:59", "FRESH"),
    ("15T08:00", "FRESH"),
    ("22T23:59", "FRESH"),   # day 7
    ("23T00:00", "STALE"),   # day 8
    ("23T07:30", "STALE"),
    ("29T23:59", "STALE"),   # day 14
    ("30T00:00", "CRITICAL"),
])
def test_taipei_calendar_and_utc_query_timestamp(taipei_plan, taipei, status):
    local = datetime.fromisoformat(f"2026-12-{taipei}:00+08:00")
    utc = local.astimezone(timezone.utc)

    def read(instant):
        return current.build_state(taipei_plan, now=instant, runner=lambda *a, **k: "[]")

    state = read(utc)
    assert state["source"]["freshness"] == status
    assert state["source"]["queried_at"] == utc.isoformat()
    assert read(local) == state
    if status == "ERROR":
        assert state["wip"]["reason"] == "future PLAN date"


@pytest.mark.parametrize("key", ["最後更新", "Freshness", "北極星", "模式", "Batch 2"])
def test_missing_metadata_or_restriction(plan, key):
    plan.write_text(plan.read_text(encoding="utf-8").replace(key, "absent"), encoding="utf-8")
    state = query(plan)
    assert state["source"]["freshness"] == "ERROR"
    assert "不推定" in state["next_action"]


def test_missing_capability_index_does_not_invent_a_reference(plan):
    plan.write_text(plan.read_text(encoding="utf-8").replace("## Current Capability", "## Other"),
                    encoding="utf-8")
    assert query(plan)["source"]["capability_ref"] == "UNKNOWN"


def test_archived_metadata_cannot_refresh_a_stale_header(plan):
    with plan.open("a", encoding="utf-8") as stream:
        stream.write("\n> **最後更新**: 2026-12-30\n")
    state = query(plan, days=16)
    assert state["source"]["freshness"] == "ERROR"
    assert "conflicting" in state["wip"]["reason"]


def test_missing_or_invalid_plan(tmp_path):
    path = tmp_path / "PLAN.md"
    assert query(path)["source"]["sha256"] == "UNKNOWN"
    path.write_bytes(b"\xff")
    assert query(path)["source"]["freshness"] == "ERROR"


def test_linked_run_state_is_read_only_and_missing_state_is_visible(plan):
    packet = plan.parent / "packet.md"
    run = plan.parent / "state.md"
    route = dict(stage="review", role="reviewer", candidates=[], provider="test",
                 tier="T2", budget_remaining=0)
    fence = "```"

    def block(data):
        return f"{fence}json\n{json.dumps(data)}\n{fence}\n"

    packet.write_text("## identity\n- task_id: candidate\n## routing\n" +
                      block(dict(run_state=run.name, routes=[route])), encoding="utf-8")
    assert "Run State" in query(plan, packets=[packet])["wip"]["reason"]
    main = dict(thread_id="main", invocation_id="one", started_at=NOW.isoformat())
    run.write_text("## routing observations\n" + block(dict(
        task_id="candidate", main=main, as_of=NOW.isoformat())), encoding="utf-8")
    before = run.read_bytes()
    assert "candidate HOLD" in query(plan, packets=[packet])["active_work"]
    assert run.read_bytes() == before


def test_cli_same_data_no_sidecar_no_history_or_llm(plan, monkeypatch, capsys):
    monkeypatch.chdir(plan.parent)
    monkeypatch.setattr(current.t0, "_runner", lambda *a, **k: "[]")

    class Clock:
        @staticmethod
        def now(tz):
            assert tz == timezone.utc
            return NOW

    monkeypatch.setattr(current, "datetime", Clock)
    current.main(["--format", "json"])
    state = json.loads(capsys.readouterr().out)
    current.main([])
    text = capsys.readouterr().out.strip()
    assert text == current.format_human(state)
    assert state["source"]["capability_ref"] == "PLAN.md:23" and "PLAN.md:23" in text
    assert state["active_work"] == ["Live"]
    for value in ("Goal", "First", "Read only", "Live", "UNKNOWN", "Review", "frozen", NOW.isoformat()):
        assert value in text
    assert "PRIVATE" not in text and "PRIVATE" not in str(state)
    assert list(plan.parent.iterdir()) == [plan]
