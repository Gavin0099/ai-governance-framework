"""Acceptance tests for the three role guards (controller, worker, reviewer).

Written by the controller before the implementation. All GitHub access is a
fake runner and all repositories are temporary; no test reaches a real pull
request, a model, or the framework's own runtime folder.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tests.test_orchestrator_delivery import advance, make_plan, patch as counter_patch, product  # noqa: F401
from tests.test_orchestrator_native_work import PATCH, SESSION, TASK, _request, _review, _review_result, worker  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
HEAD = "a" * 40
OTHER = "b" * 40
REPO = "owner/name"


# --- controller ---------------------------------------------------------------

def steps_tool():
    from governance_tools import pr_release_steps
    return pr_release_steps


def order(*steps, **changes):
    return {"repo": REPO, "pr": 5, "head": HEAD, "steps": list(steps or ("checks", "ready", "merge")),
            "owner_words": "CI 過就合併", "owner_ref": "chat 2026-12-25"} | changes


class GitHub:
    """One pull request; `calls` lists every command, `writes` the changing ones."""

    def __init__(self, *, draft=True, checks=("SUCCESS",), head=HEAD, state="OPEN", threads=(), fail=False,
                 moves=False):
        self.draft, self.checks, self.head, self.state = draft, checks, head, state
        self.threads, self.fail, self.moves = threads, fail, moves
        self.calls, self.writes = [], []

    def __call__(self, argv, **_):
        self.calls.append(list(argv))
        if self.fail:
            raise subprocess.CalledProcessError(1, argv)
        if argv[:3] == ["gh", "pr", "view"]:
            assert argv[3] == "5" and argv[argv.index("--repo") + 1] == REPO
            rollup = None if self.checks is None else [
                {"__typename": "CheckRun", "name": f"c{i}", "status": "COMPLETED", "conclusion": value}
                if value != "PENDING" else
                {"__typename": "CheckRun", "name": f"c{i}", "status": "IN_PROGRESS", "conclusion": ""}
                for i, value in enumerate(self.checks)]
            green = rollup is not None and all(v in ("SUCCESS", "SKIPPED", "NEUTRAL") for v in self.checks)
            return json.dumps({
                "number": 5, "title": "t", "state": self.state, "isDraft": self.draft, "headRefOid": self.head,
                "baseRefName": "main", "mergeCommit": None, "statusCheckRollup": rollup,
                "mergeStateStatus": "DRAFT" if self.draft else ("CLEAN" if green else "BLOCKED")})
        if argv[:3] == ["gh", "api", "graphql"]:
            assert not any("mutation" in part for part in argv)
            nodes = [{"isResolved": False, "isOutdated": False,
                      "comments": {"nodes": [{"body": body, "path": "a.py"}]}} for body in self.threads]
            return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False}, "nodes": nodes}}}}})
        if argv[:3] in (["gh", "pr", "ready"], ["gh", "pr", "merge"]):
            self.writes.append(list(argv))
            if argv[2] == "ready":
                self.draft = False
                if self.moves:
                    self.head = OTHER
            else:
                self.state = "MERGED"
            return ""
        raise AssertionError(f"unexpected command {argv}")


READY = ["gh", "pr", "ready", "5", "--repo", REPO]
MERGE = ["gh", "pr", "merge", "5", "--repo", REPO, "--merge", "--match-head-commit", HEAD]


def test_ready_and_merge_run_in_the_owners_order():
    hub = GitHub()
    plan = steps_tool().plan_step(order(), "ready", runner=hub)
    assert (plan["allowed"], plan["reasons"], plan["argv"]) == (True, [], READY)
    assert hub.writes == []
    hub.draft = False
    plan = steps_tool().plan_step(order(), "merge", runner=hub)
    assert (plan["allowed"], plan["reasons"], plan["argv"]) == (True, [], MERGE)
    assert hub.writes == []


@pytest.mark.parametrize("checks", [("PENDING",), ("SUCCESS", "PENDING"), ("FAILURE",), ("CANCELLED",), (), None])
def test_ready_waits_for_finished_checks_when_the_owner_put_them_first(checks):
    plan = steps_tool().plan_step(order(), "ready", runner=GitHub(checks=checks))
    assert plan["allowed"] is False and plan["argv"] is None
    assert plan["reasons"] == ["checks_not_green"]


def test_checks_that_only_start_after_ready_do_not_block_ready():
    given = order("ready", "checks", "merge")
    assert steps_tool().plan_step(given, "ready", runner=GitHub(checks=("PENDING",)))["allowed"] is True
    held = steps_tool().plan_step(given, "merge", runner=GitHub(draft=False, checks=("PENDING",)))
    assert held["allowed"] is False and "checks_not_green" in held["reasons"]


def test_merge_never_skips_ready_and_never_skips_the_merge_check():
    held = steps_tool().plan_step(order(), "merge", runner=GitHub(draft=True))
    assert held["allowed"] is False and "earlier_step_not_done:ready" in held["reasons"]
    only = steps_tool().plan_step(order("merge"), "merge", runner=GitHub(draft=False, checks=("PENDING",)))
    assert only["allowed"] is False and "merge_check_failed:pr_not_ready" in only["reasons"]
    review = steps_tool().plan_step(order(), "merge", runner=GitHub(draft=False, threads=("**P1** broken",)))
    assert "merge_check_failed:unresolved_blocking_review" in review["reasons"]


@pytest.mark.parametrize("step,hub,reason", [
    ("ready", {"head": OTHER}, "head_mismatch"),
    ("merge", {"head": OTHER, "draft": False}, "head_mismatch"),
    ("ready", {"state": "CLOSED"}, "pr_not_open"),
    ("merge", {"state": "MERGED", "draft": False}, "pr_not_open"),
    ("ready", {"draft": False}, "already_ready"),
    ("ready", {"fail": True}, "state_unknown"),
    ("merge", {"fail": True}, "state_unknown"),
])
def test_wrong_state_is_refused(step, hub, reason):
    hub = GitHub(**hub)
    plan = steps_tool().plan_step(order(), step, runner=hub)
    assert plan["allowed"] is False and plan["argv"] is None and reason in plan["reasons"]
    assert hub.writes == []


def test_an_unlisted_step_is_refused():
    plan = steps_tool().plan_step(order("checks", "ready"), "merge", runner=GitHub(draft=False))
    assert plan["allowed"] is False and "step_not_authorized" in plan["reasons"]


@pytest.mark.parametrize("draft, step", [(True, "ready"), (False, "merge")])
def test_checks_is_not_a_step(draft, step):
    hub = GitHub(draft=draft, checks=("SUCCESS",))
    plan = steps_tool().plan_step(order(), "checks", runner=hub)
    assert plan["allowed"] is False and plan["reasons"] == ["step_not_authorized"]
    assert plan["argv"] is None and plan["observed"] == {}
    assert hub.calls == []
    assert steps_tool().plan_step(order(), step, runner=hub)["allowed"] is True


@pytest.mark.parametrize("change", [
    {"owner_words": " "}, {"owner_ref": ""}, {"head": "a" * 8}, {"head": "A" * 40}, {"pr": 0}, {"pr": True},
    {"pr": "5"}, {"repo": "name"}, {"repo": "--admin/x"}, {"steps": []}, {"steps": ["ready", "ready"]},
    {"steps": ["push"]}, {"steps": "merge"}, {"note": "extra"},
])
def test_an_invalid_order_makes_no_call(change):
    hub = GitHub()
    plan = steps_tool().plan_step(order(**change), "ready", runner=hub)
    assert plan["allowed"] is False and plan["reasons"] == ["invalid_order"] and hub.calls == []
    missing = order()
    del missing["owner_words"]
    assert steps_tool().plan_step(missing, "ready", runner=hub)["reasons"] == ["invalid_order"]


def cli(tmp_path, action, step, hub, given=None):
    path = tmp_path / "order.json"
    path.write_text(json.dumps(given or order(), ensure_ascii=False), encoding="utf-8")
    return steps_tool().main([action, "--order", str(path), "--step", step], runner=hub)


def test_check_changes_nothing_and_run_changes_one_thing(tmp_path, capsys):
    hub = GitHub()
    assert cli(tmp_path, "check", "ready", hub) == 0 and hub.writes == []
    assert json.loads(capsys.readouterr().out)["argv"] == READY
    assert cli(tmp_path, "run", "ready", hub) == 0 and hub.writes == [READY]
    capsys.readouterr()
    assert cli(tmp_path, "run", "merge", hub) == 0 and hub.writes == [READY, MERGE]


def test_run_refuses_without_acting(tmp_path, capsys):
    hub = GitHub(checks=("PENDING",))
    assert cli(tmp_path, "run", "ready", hub) == 3 and hub.writes == []
    assert "checks_not_green" in capsys.readouterr().out
    assert cli(tmp_path, "run", "merge", hub) == 3 and hub.writes == []


def test_a_head_that_moves_during_ready_is_reported(tmp_path, capsys):
    hub = GitHub(moves=True)
    assert cli(tmp_path, "run", "ready", hub) == 3
    assert "head_changed_after_step" in capsys.readouterr().out
    capsys.readouterr()
    assert cli(tmp_path, "run", "merge", hub) == 3 and hub.writes == [READY]


def test_unusable_order_file_is_exit_two(tmp_path):
    hub = GitHub()
    path = tmp_path / "order.json"
    path.write_text("{", encoding="utf-8")
    assert steps_tool().main(["run", "--order", str(path), "--step", "ready"], runner=hub) == 2
    assert steps_tool().main(["run", "--order", str(tmp_path / "none"), "--step", "ready"], runner=hub) == 2
    assert hub.calls == []


def hook(monkeypatch, tool, tool_input, raw=None):
    body = raw if raw is not None else json.dumps(
        {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(body), encoding="utf-8"))
    return steps_tool().main(["guard"])


@pytest.mark.parametrize("tool,command", [
    ("Bash", "gh pr ready 5"),
    ("Bash", "gh pr merge 5 --merge"),
    ("Bash", "gh  pr   merge 5"),
    ("Bash", "cd x && gh pr merge 5"),
    ("Bash", "true; gh pr ready 5"),
    ("Bash", "true\ngh pr merge 5"),
    ("Bash", "echo $(gh pr merge 5)"),
    ("Bash", "GH_TOKEN=x gh pr merge 5"),
    ("Bash", '"/c/Program Files/GitHub CLI/gh.exe" pr merge 5'),
    ("PowerShell", '& "C:\\Program Files\\GitHub CLI\\gh.exe" pr ready 5'),
    ("PowerShell", "gh.exe pr merge 5"),
    ("Bash", "gh api -X PUT repos/o/n/pulls/5/merge"),
    ("Bash", "gh api graphql -f query='mutation{mergePullRequest(input:{}){clientMutationId}}'"),
    ("Bash", "gh api graphql -f query='mutation{markPullRequestReadyForReview(input:{}){x}}'"),
    ("Bash", "gh api graphql -f query='mutation{enablePullRequestAutoMerge(input:{}){x}}'"),
    ("Bash", "if true; then gh pr merge 5; fi"),
    ("Bash", "for i in 5; do gh pr ready $i; done"),
    ("Bash", "{ gh pr merge 5; }"),
    ("Bash", "! gh pr merge 5"),
    ("Bash", "time gh pr merge 5"),
    ("Bash", "env A=b gh pr merge 5"),
    ("Bash", "gh pr --repo o/n merge 5"),
    ("Bash", "gh pr -R o/n ready 5"),
    ("Bash", "gh pr \\\n  merge 5"),
    ("Bash", "gh api graphql \\\n  -f query='mutation{mergePullRequest(input:{}){x}}'"),
    ("PowerShell", "gh pr `\n  merge 5"),
    ("Bash", "echo $'it\\'s'; gh pr merge 5"),
    ("Bash", "HEAD=`git rev-parse HEAD`\ngh pr merge 5"),
    ("Bash", "x=`gh pr merge 5`"),
    ("Bash", "git commit -m \"$(cat <<'EOF'\nfix \"a\"\nEOF\n)\" && gh pr merge 5"),
    ("PowerShell", "cd C:\\repo\\; gh pr merge 5"),
    ("PowerShell", "cd C:\\repo\\\ngh pr merge 5"),
    ("PowerShell", "$out = gh pr merge 5"),
    ("PowerShell", "$out=gh pr merge 5"),
    ("PowerShell", "try { gh pr merge 5 } catch { }"),
    ("PowerShell", "try { git fetch } catch { gh pr ready 5 }"),
    ("PowerShell", "if ($a) { gh pr merge 5 }"),
    ("PowerShell", "& gh pr merge 5"),
    ("Bash", "env -u GH_TOKEN gh pr merge 5 --merge"),
    ("Bash", "cd /x && env -u GH_TOKEN -u GITHUB_TOKEN A=b gh pr ready 5"),
    ("Bash", "env --unset=GH_TOKEN gh pr merge 5"),
    ("Bash", "env -i gh pr merge 5"),
    ("Bash", "gh pr view 5 && timeout 120 gh pr merge 5 --merge"),
    ("Bash", "timeout -k 5 2m env -u GH_TOKEN gh pr merge 5"),
    ("Bash", "timeout --foreground 60s gh pr ready 5"),
    ("Bash", 'echo "open; gh pr merge 5'),
    ("Bash", "echo $((1<<4))\ngh pr merge 5"),
    ("Bash", "(( x = 1 << 4 ))\ngh pr merge 5"),
    ("Bash", 'timeout "$T" gh pr merge 5'),
    ("Bash", "2>/dev/null gh pr merge 5"),
    ("Bash", "> out.txt gh pr ready 5"),
    ("PowerShell", "[string]$out = gh pr merge 5"),
    ("PowerShell", "return gh pr merge 5"),
])
def test_guard_refuses_direct_ready_and_merge(monkeypatch, capsys, tool, command):
    assert hook(monkeypatch, tool, {"command": command}) == 2
    assert "pr_release_steps" in capsys.readouterr().err


@pytest.mark.parametrize("command", [
    "gh pr view 5", "gh pr checks 5", "gh pr create --title x", "gh api repos/o/n/pulls/5",
    "python -m governance_tools.pr_release_steps run --order o.json --step merge",
    'grep -rn "gh pr merge" docs', 'git commit -m "docs: explain gh pr merge 5"',
    'git commit -m "docs: explain\n\ngh pr merge 5\n"',
    "cat > note.md <<'EOF'\ngh pr merge 5\nEOF",
    "cat > note.md <<EOF\ntrue; gh pr ready 5\nEOF\necho done",
    "echo $'it\\'s fine'", "echo don\\'t", 'echo "a \\"b\\" c"', "gh pr view 5 # don't merge",
    "grep -rn then docs; gh pr list", "gh pr edit 5 --title merge",
])
def test_guard_lets_other_commands_and_plain_text_pass(monkeypatch, command):
    assert hook(monkeypatch, "Bash", {"command": command}) == 0


@pytest.mark.parametrize("tool, command", [
    ("Bash", "git commit -m \"$(cat <<'EOF'\nfix: say \"cd x && gh pr merge 5\" here\nEOF\n)\""),
    ("PowerShell", "git commit -m @'\nfix: \"x\"; gh pr merge 5\n'@"),
    ("PowerShell", 'Write-Output "a; gh pr merge 5"'),
    ("PowerShell", '$x = "gh pr merge 5"'),
    ("PowerShell", 'Write-Output "He said `"hi`""; gh pr view 5'),
    ("Bash", 'ls "e:\\\\repo\\\\" 2>&1'),
    ("Bash", 'ls "e:\\repo\\" 2>&1'),
    ("Bash", "timeout 60 gh pr checks 5; env -u GH_TOKEN gh pr view 5"),
])
def test_guard_lets_quoted_text_pass_in_each_shell(monkeypatch, tool, command):
    assert hook(monkeypatch, tool, {"command": command}) == 0


def test_guard_sees_a_command_after_a_heredoc(monkeypatch):
    assert hook(monkeypatch, "Bash", {"command": "cat > n <<'EOF'\ntext\nEOF\ngh pr merge 5"}) == 2


def test_guard_other_tools_and_bad_input(monkeypatch):
    assert hook(monkeypatch, "mcp__ccd_pr__set_auto_merge", {"enabled": True}) == 2
    assert hook(monkeypatch, "mcp__ccd_pr__get_status", {}) == 0
    assert hook(monkeypatch, "Read", {"file_path": "x"}) == 0
    for raw in (b"", b"{", b"[]", b"\xff\xfe", b'{"tool_name":"Bash"}'):
        assert hook(monkeypatch, "", {}, raw=raw) == 2


def other_console():
    env = {key: value for key, value in os.environ.items() if key != "PYTHONUTF8"}
    return env | {"PYTHONIOENCODING": "cp950", "PYTHONDONTWRITEBYTECODE": "1"}


def test_guard_reads_utf8_on_another_console_code_page():
    body = json.dumps({"tool_name": "Bash", "tool_input": {"command": 'git commit -m "首頁再澆一次水 – ✓"'}},
                      ensure_ascii=False).encode("utf-8")
    proc = subprocess.run([sys.executable, "-m", "governance_tools.pr_release_steps", "guard"], input=body, cwd=ROOT,
                          env=other_console(), capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


# --- worker -------------------------------------------------------------------

BASE = "keep one\nbutton label\nshared style\nkeep two\nkeep three\nkeep four\nlast\n"


def work():
    from governance_tools import work_order
    return work_order


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    return path


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def work_data(**changes):
    return {"task_id": "home", "requirement": "Rename the button to Start. Remove the old shared style on the web.",
            "exclusions": ["Android behaviour", "saved data"], "allowed_paths": ["src/web.js", "src/shared.js"],
            "shared_paths": {"src/shared.js": ["Android"]}, "owner_words": "開始修", "owner_ref": "chat",
            "previous": None, "amendments": []} | changes


def follow_up(tmp_path, first, **changes):
    return write(tmp_path / "second.json", work_data(previous={"path": first.name, "sha256": digest(first)}, **changes))


def test_first_order_and_unchanged_rework_order(tmp_path):
    first = write(tmp_path / "first.json", work_data())
    assert work().load_order(first)["exclusions"] == ["Android behaviour", "saved data"]
    second = follow_up(tmp_path, first, requirement="Fix the label.",
                       exclusions=["saved data", "Android behaviour", "titles"], allowed_paths=["src/web.js"],
                       shared_paths={})
    assert work().load_order(second)["requirement"] == "Fix the label."


@pytest.mark.parametrize("changes", [
    {"exclusions": ["saved data"]},
    {"exclusions": ["Android behavior", "saved data"]},
    {"allowed_paths": ["src/web.js", "src/shared.js", "src/other.js"]},
    {"shared_paths": {}},
    {"shared_paths": {"src/shared.js": ["iOS"]}},
    {"exclusions": ["saved data"], "amendments": [
        {"removes_exclusion": "Android behaviour", "owner_words": " ", "owner_ref": "chat"}]},
    {"exclusions": ["saved data"], "amendments": [
        {"removes_exclusion": "Android", "owner_words": "可以改", "owner_ref": "chat"}]},
    {"amendments": [{"removes_exclusion": "saved data", "owner_words": "可以改", "owner_ref": "chat"}]},
])
def test_a_rework_order_cannot_silently_drop_or_widen(tmp_path, changes):
    first = write(tmp_path / "first.json", work_data())
    with pytest.raises(ValueError):
        work().load_order(follow_up(tmp_path, first, **changes))


def test_an_owner_amendment_is_accepted_for_exactly_what_it_names(tmp_path):
    first = write(tmp_path / "first.json", work_data())
    second = follow_up(tmp_path, first, exclusions=["saved data"],
                       allowed_paths=["src/web.js", "src/shared.js", "src/other.js"], amendments=[
        {"removes_exclusion": "Android behaviour", "owner_words": "Android 一起改", "owner_ref": "chat"},
        {"adds_path": "src/other.js", "owner_words": "也改這個檔", "owner_ref": "chat"}])
    assert work().load_order(second)["exclusions"] == ["saved data"]


def test_a_shared_platform_survives_a_path_that_leaves_and_returns(tmp_path):
    def order(name, before, **changes):
        return write(tmp_path / name, work_data(
            previous={"path": before.name, "sha256": digest(before)} if before else None, **changes))
    first = order("one.json", None)
    second = order("two.json", first, allowed_paths=["src/web.js"], shared_paths={})
    back = [{"adds_path": "src/shared.js", "owner_words": "也改這個檔", "owner_ref": "chat"}]
    with pytest.raises(ValueError):
        work().load_order(order("three.json", second, shared_paths={}, amendments=back))
    third = order("four.json", second, amendments=back)
    assert work().load_order(third)["shared_paths"] == {"src/shared.js": ["Android"]}


def test_a_changed_previous_order_is_refused(tmp_path):
    first = write(tmp_path / "first.json", work_data())
    second = follow_up(tmp_path, first)
    write(first, work_data(exclusions=["saved data"]))
    with pytest.raises(ValueError):
        work().load_order(second)


@pytest.mark.parametrize("changes", [
    {"exclusions": []}, {"allowed_paths": []}, {"allowed_paths": ["../x"]}, {"allowed_paths": ["C:/x"]},
    {"owner_words": ""}, {"shared_paths": {"src/none.js": ["iOS"]}}, {"shared_paths": {"src/shared.js": []}},
    {"requirement": " "}, {"extra": 1}, {"exclusions": ["a", "a"]},
    {"amendments": [{"adds_path": "src/web.js", "owner_words": "ok", "owner_ref": "chat"}]},
])
def test_an_unusable_order_is_refused(tmp_path, changes):
    with pytest.raises(ValueError):
        work().load_order(write(tmp_path / "first.json", work_data(**changes)))


def diff(name, *hunks):
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n" + "".join(hunks))


RENAME = "@@ -1,3 +1,3 @@\n keep one\n-button label\n+Start\n shared style\n"
RENAME_AND_DROP = "@@ -1,7 +1,6 @@\n keep one\n-button label\n+Start\n shared style\n keep two\n-keep three\n keep four\n last\n"


def reply(patch, additions=(), platform_effects=(), **changes):
    return {"task_id": "home", "patch": patch, "additions": list(additions),
            "platform_effects": list(platform_effects)} | changes


@pytest.fixture
def web(tmp_path):
    root = tmp_path / "web"
    (root / "src").mkdir(parents=True)
    run = lambda *args: subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "core.autocrlf", "false")
    for name in ("web.js", "shared.js", "other.js"):
        (root / "src" / name).write_bytes(BASE.encode())
    run("add", "-A")
    run("-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm", "base")
    return root


def apply(web, tmp_path, proposal, data=None, **decision):
    given = write(tmp_path / "order.json", data or work_data())
    answer = write(tmp_path / "proposal.json", proposal)
    choice = write(tmp_path / "decision.json", {
        "order_sha256": digest(given), "patch_sha256": hashlib.sha256(proposal["patch"].encode()).hexdigest(),
        "checked_by": "controller", "additions": [], "removals": [], "platforms": []} | decision)
    return work().apply_proposal(web, given, answer, choice)


def unchanged(web):
    return subprocess.run(["git", "status", "--porcelain"], cwd=web, capture_output=True, check=True).stdout == b""


def test_a_requested_web_edit_is_applied(web, tmp_path):
    apply(web, tmp_path, reply(diff("src/web.js", RENAME)))
    assert (web / "src/web.js").read_text().splitlines()[1] == "Start"
    assert (web / "src/shared.js").read_bytes() == BASE.encode()


def test_inspection_lists_every_removal_and_platform():
    seen = work().inspect_patch(work_data(), reply(diff("src/web.js", RENAME_AND_DROP) + diff("src/shared.js", RENAME)))
    assert seen["files"] == ["src/web.js", "src/shared.js"]
    assert [(item["id"], item["path"], item["lines"]) for item in seen["removals"]] == [
        ("src/web.js#1", "src/web.js", ["keep three"])]
    assert seen["platforms"] == ["Android"] and seen["undeclared_platforms"] == ["Android"]
    named = work().inspect_patch(work_data(), reply(diff("src/shared.js", RENAME), platform_effects=["android label"]))
    assert named["platforms"] == ["Android"] and named["undeclared_platforms"] == []


@pytest.mark.parametrize("effect, declared", [
    ("Android版的按鈕也會改變", True), ("會影響android", True), ("(Android)", True),
    ("AndroidX library", False), ("iOS only", False)])
def test_a_platform_named_in_chinese_text_is_declared(effect, declared):
    seen = work().inspect_patch(work_data(), reply(diff("src/shared.js", RENAME), platform_effects=[effect]))
    assert (seen["undeclared_platforms"] == []) is declared


def test_an_empty_context_line_is_accepted_as_git_does(web, tmp_path):
    base = "first\nold\n\nlast\n"
    (web / "src/web.js").write_bytes(base.encode())
    subprocess.run(["git", "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qam", "blank"],
                   cwd=web, check=True, capture_output=True)
    apply(web, tmp_path, reply(diff("src/web.js", "@@ -1,4 +1,4 @@\n first\n-old\n+new\n\n last\n")))
    assert (web / "src/web.js").read_bytes() == b"first\nnew\n\nlast\n"


def test_apply_needs_the_root_of_the_worktree(web, tmp_path):
    (web / "docs").mkdir()
    (web / "docs/web.md").write_bytes(BASE.encode())
    run = ["git", "-c", "user.name=F", "-c", "user.email=f@example.invalid"]
    subprocess.run([*run, "add", "-A"], cwd=web, check=True, capture_output=True)
    subprocess.run([*run, "commit", "-qm", "docs"], cwd=web, check=True, capture_output=True)
    data = work_data(allowed_paths=["src/web.js", "docs/web.md"], shared_paths={})
    both = reply(diff("src/web.js", RENAME) + diff("docs/web.md", RENAME))
    with pytest.raises(ValueError):
        apply(web / "src", tmp_path, both, data)
    assert unchanged(web)
    apply(web, tmp_path, both, data)
    assert (web / "docs/web.md").read_text().splitlines()[1] == "Start"


def test_a_git_timeout_is_a_refusal_that_says_to_check_the_worktree(web, tmp_path, monkeypatch):
    def slow(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("git", 1)
    monkeypatch.setattr(work(), "_apply", slow)
    with pytest.raises(ValueError, match="worktree"):
        apply(web, tmp_path, reply(diff("src/web.js", RENAME)))


def test_an_unrequested_removal_is_refused_until_the_order_supports_it(web, tmp_path):
    proposal = reply(diff("src/web.js", RENAME_AND_DROP))
    for removals in ([], [{"id": "src/web.js#1", "order_quote": "remove keep three"}],
                     [{"id": "src/web.js#1", "order_quote": "the"}], [{"id": "src/web.js#1", "order_quote": " " * 9}],
                     [{"id": "src/web.js#2", "order_quote": "Remove the old shared style"}]):
        with pytest.raises(ValueError):
            apply(web, tmp_path, proposal, removals=removals)
        assert unchanged(web)
    asked = work_data(requirement="Rename the button. Remove the line keep three.")
    apply(web, tmp_path, proposal, asked, removals=[{"id": "src/web.js#1", "order_quote": "Remove the line keep three"}])
    assert "keep three" not in (web / "src/web.js").read_text()


def test_shared_code_needs_the_worker_to_name_the_platform_and_the_order_to_support_it(web, tmp_path):
    silent, named = reply(diff("src/shared.js", RENAME)), reply(diff("src/shared.js", RENAME), platform_effects=["Android"])
    quote = [{"platform": "Android", "order_quote": "Remove the old shared style"}]
    for proposal, platforms in ((silent, []), (silent, quote), (named, []),
                                (named, [{"platform": "Android", "order_quote": "Android may change"}])):
        with pytest.raises(ValueError):
            apply(web, tmp_path, proposal, platforms=platforms)
        assert unchanged(web)
    apply(web, tmp_path, named, platforms=quote)
    assert not unchanged(web)


def test_a_worker_addition_needs_the_owners_words(web, tmp_path):
    proposal = reply(diff("src/web.js", RENAME), additions=["also bold"])
    for additions in ([], [{"item": "also bold", "owner_words": ""}], [{"item": "bold", "owner_words": "可以"}]):
        with pytest.raises(ValueError):
            apply(web, tmp_path, proposal, additions=additions)
        assert unchanged(web)
    apply(web, tmp_path, proposal, additions=[{"item": "also bold", "owner_words": "可以加粗"}])
    assert not unchanged(web)


@pytest.mark.parametrize("proposal,decision", [
    (reply(diff("src/web.js", RENAME)), {"patch_sha256": "0" * 64}),
    (reply(diff("src/web.js", RENAME)), {"order_sha256": "0" * 64}),
    (reply(diff("src/web.js", RENAME)), {"checked_by": ""}),
    (reply(diff("src/web.js", RENAME)), {"surprise": True}),
    (reply(diff("src/other.js", RENAME)), {}),
    (reply(diff("src/web.js", RENAME), task_id="other"), {}),
    ({"task_id": "home", "patch": diff("src/web.js", RENAME)}, {}),
    (reply("not a patch\n"), {}),
])
def test_unbound_or_out_of_scope_proposals_change_nothing(web, tmp_path, proposal, decision):
    with pytest.raises(ValueError):
        apply(web, tmp_path, proposal, **decision)
    assert unchanged(web)


@pytest.mark.parametrize("missing", ["additions", "platform_effects"])
def test_the_worker_must_say_what_it_added(tmp_path, worker, missing):  # noqa: F811
    prepare, _ = worker
    body = {"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []}
    del body[missing]
    prepare(body)
    assert _request(tmp_path)["status"] == "HOLD"


def test_the_worker_result_keeps_its_disclosures(tmp_path, worker):  # noqa: F811
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": ["bold"], "platform_effects": ["Android"]})
    result = _request(tmp_path)
    assert (result["status"], result["patch"]) == ("COMPLETED", PATCH)
    assert (result["additions"], result["platform_effects"]) == (["bold"], ["Android"])
    instructions = calls[0][1].split("\n", 1)[0]
    assert "additions" in instructions and "platform_effects" in instructions
    for bad in ("bold", [""], [1], None):
        prepare({"task_id": TASK, "patch": PATCH, "additions": bad, "platform_effects": []})
        assert _request(tmp_path)["status"] == "HOLD"


def test_the_reviewer_is_told_to_block_unrequested_changes(tmp_path, worker):  # noqa: F811
    prepare, calls = worker
    prepare(_review_result(), session="reviewer")
    assert _review(tmp_path)["status"] == "COMPLETED"
    text = calls[0][1].split("\n", 1)[0]
    assert "P1" in text and "platform" in text and "did not request" in text


@pytest.mark.parametrize("additions", [[], ["also changes the default"]])
def test_the_governed_delivery_does_not_apply_undecided_additions(product, monkeypatch, additions):  # noqa: F811
    from governance_tools import orchestrator_delivery as delivery
    root, candidate, _ = product
    git_exe = shutil.which("git")
    monkeypatch.setattr(delivery, "_sandbox", lambda _c, _g, command=None, *, scratch=None:
                        command if command is not None else [git_exe, "rev-parse", "HEAD"])

    def implement(**_):
        return {"status": "COMPLETED", "session_id": "implementer-1", "reason": None,
                "transport": {"thread_started": {"thread_id": "implementer-1"},
                              "turn_completed": {"type": "turn.completed"}},
                "audit": {"final_profile": "gpt-6.1-terra", "final_effort": "medium", "model_verified": True},
                "patch": counter_patch(1, 2), "additions": additions, "platform_effects": []}

    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", lambda **_: pytest.fail("review started") if additions else {
        "status": "HOLD", "reason": "stop here", "audit": {}, "session_id": None, "transport": None, "review": None})
    result = advance(product, make_plan(product))
    value = (candidate / "counter.txt").read_text(encoding="utf-8").strip()
    if not additions:
        assert value == "2"
        return
    assert value == "1"
    held = next(item for item in result["advance"]["routes"] if item["stage"] == "implement")
    assert held["status"] in ("HOLD", "BLOCKED") and "owner" in json.dumps(result["advance"]).casefold()


def test_propose_writes_only_the_answer_file(web, tmp_path, worker):  # noqa: F811
    prepare, calls = worker
    prepare({"task_id": "home", "patch": diff("src/web.js", RENAME), "additions": [], "platform_effects": []})
    given, out = write(tmp_path / "order.json", work_data()), tmp_path / "proposal.json"
    args = ["propose", "--order", str(given), "--worktree", str(web), "--tier", "T2", "--profile", "gpt-6.1-terra",
            "--exclude-session", "main"]
    assert work().main([*args, "--out", str(out), "--timeout", "900"]) == 0
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body == reply(diff("src/web.js", RENAME)) | {
        "session_id": SESSION, "repairs": None, "inherited_rules": None,
    }
    command, prompt, _, deadline = calls[0]
    assert deadline == 900 and command[command.index("-s") + 1] == "read-only"
    assert "Android behaviour" in prompt and "Rename the button to Start" in prompt
    assert unchanged(web)
    before = out.read_bytes()
    assert work().main([*args, "--out", str(out)]) != 0 and out.read_bytes() == before
    assert work().main([*args, "--out", str(web / "answer.json")]) != 0 and unchanged(web)


def test_repaired_work_order_proposal_requires_the_repaired_hash(web, tmp_path, worker):  # noqa: F811
    path = "src/extra.js"
    header = f"diff --git a/{path} b/{path}\n"
    body = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+const label = 'Start';\n"
    raw = " " + header + body
    repaired = header + "new file mode 100644\n" + body
    prepare, _ = worker
    prepare(reply(raw))
    order_path = write(tmp_path / "order.json", work_data(
        requirement="Create src/extra.js with the new label.", allowed_paths=[path], shared_paths={}))
    proposal_path = tmp_path / "proposal.json"
    assert work().main(["propose", "--order", str(order_path), "--worktree", str(web), "--out", str(proposal_path),
                        "--tier", "T2", "--profile", "gpt-6.1-terra", "--exclude-session", "main"]) == 0
    proposal = json.loads(proposal_path.read_bytes())
    raw_sha = hashlib.sha256(raw.encode()).hexdigest()
    repaired_sha = hashlib.sha256(repaired.encode()).hexdigest()
    assert proposal["patch"] == repaired
    assert proposal["repairs"] == {"raw_sha256": raw_sha, "patch_sha256": repaired_sha, "changes": [
        {"kind": "header_space", "path": path}, {"kind": "new_file_mode", "path": path},
    ]}
    decision_path = tmp_path / "decision.json"
    decision = {"order_sha256": digest(order_path), "patch_sha256": raw_sha, "checked_by": "controller",
                "additions": [], "removals": [], "platforms": []}
    args = ["apply", "--order", str(order_path), "--worktree", str(web), "--proposal", str(proposal_path),
            "--decision", str(decision_path)]
    write(decision_path, decision)
    assert work().main(args) == 3 and unchanged(web)
    write(decision_path, decision | {"patch_sha256": repaired_sha})
    assert work().main(args) == 0
    assert (web / path).read_bytes() == b"const label = 'Start';\n"


def test_work_order_command_line(web, tmp_path, capsys):
    given = write(tmp_path / "order.json", work_data())
    proposal = write(tmp_path / "proposal.json", reply(diff("src/web.js", RENAME_AND_DROP)) | {"session_id": "s"})
    assert work().main(["check", "--order", str(given)]) == 0
    capsys.readouterr()
    assert work().main(["inspect", "--order", str(given), "--proposal", str(proposal)]) == 0
    seen = json.loads(capsys.readouterr().out)
    assert [item["id"] for item in seen["removals"]] == ["src/web.js#1"]
    decision = write(tmp_path / "decision.json", {
        "order_sha256": digest(given), "patch_sha256": hashlib.sha256(
            json.loads(proposal.read_text(encoding="utf-8"))["patch"].encode()).hexdigest(),
        "checked_by": "controller", "additions": [], "removals": [], "platforms": []})
    args = ["apply", "--order", str(given), "--worktree", str(web), "--proposal", str(proposal), "--decision", str(decision)]
    assert work().main(args) == 3 and unchanged(web)
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    assert work().main(["check", "--order", str(tmp_path / "broken.json")]) == 2


# --- reviewer -----------------------------------------------------------------

@pytest.fixture(scope="module")
def framework(tmp_path_factory):
    """A disposable framework, so no test writes a scope into the real one."""
    root = tmp_path_factory.mktemp("fw") / "framework"
    shutil.copytree(ROOT / "governance_tools", root / "governance_tools", ignore=shutil.ignore_patterns("__pycache__"))
    for name in (".agent/roles/reviewer.md", ".agent/roles/orchestrator.md", ".agent/templates/review_report.md",
                 "governance/REVIEW_CRITERIA.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, root / name)
    return root


def sandbox(framework, *args, body=None, env=None):
    return subprocess.run([sys.executable, "-B", str(framework / "governance_tools/review_sandbox.py"), *args],
                          input=body, cwd=framework, env=env, capture_output=True, timeout=60)


def ask(framework, tool, tool_input, env=None):
    body = json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input},
                      ensure_ascii=False).encode("utf-8")
    return sandbox(framework, "guard", body=body, env=env).returncode


@pytest.fixture
def review(framework, tmp_path):
    root = tmp_path / "review"
    (root / "src").mkdir(parents=True)
    (root / "src/a.py").write_text("x = 1\n", encoding="utf-8")
    beside = tmp_path / "review-other"
    beside.mkdir()
    (beside / "secret.txt").write_text("other\n", encoding="utf-8")
    proc = sandbox(framework, "scope", "--root", str(root), "--allow-command",
                   json.dumps(["python", "-m", "pytest", "-q"]), json.dumps(["git", "diff", "HEAD~1"]))
    assert proc.returncode == 0, proc.stderr
    yield root
    sandbox(framework, "scope", "--clear")


def test_reads_inside_the_review_folder_pass(framework, review):
    for tool, given in [
        ("Read", {"file_path": str(review / "src/a.py")}), ("Read", {"file_path": (review / "src/a.py").as_posix()}),
        ("Grep", {"pattern": "x", "path": str(review)}), ("Glob", {"pattern": "**/*.py", "path": str(review)}),
        ("Grep", {"pattern": "\\.\\./x|再澆一次水 ✓", "path": str(review / "src"), "glob": "*.py"}),
        ("Read", {"file_path": str(framework / ".agent/roles/reviewer.md")}),
        ("Read", {"file_path": str(framework / ".agent/templates/review_report.md")}),
        ("Read", {"file_path": str(framework / "governance/REVIEW_CRITERIA.md")}),
    ]:
        assert ask(framework, tool, given, env=other_console()) == 0, (tool, given)


def test_reads_outside_the_review_folder_are_refused(framework, review):
    beside = review.parent / "review-other"
    for tool, given in [
        ("Read", {"file_path": str(beside / "secret.txt")}),
        ("Read", {"file_path": str(review) + "/../review-other/secret.txt"}),
        ("Read", {"file_path": "src/a.py"}), ("Read", {"file_path": ""}), ("Read", {}), ("Read", {"file_path": 7}),
        ("Read", {"file_path": str(framework / ".agent/roles/orchestrator.md")}),
        ("Read", {"file_path": str(framework / "governance_tools/review_sandbox.py")}),
        ("Grep", {"pattern": "x"}), ("Grep", {"pattern": "x", "path": str(review.parent)}),
        ("Grep", {"pattern": "x", "path": str(beside)}), ("Grep", {"pattern": "x", "path": "."}),
        ("Grep", {"pattern": "x", "path": str(review), "glob": "../**"}),
        ("Glob", {"pattern": "**/*"}), ("Glob", {"pattern": "../*", "path": str(review)}),
        ("Glob", {"pattern": "src\\..\\..\\*", "path": str(review)}),
        ("Glob", {"pattern": beside.as_posix() + "/*", "path": str(review)}),
        ("Glob", {"pattern": "/etc/*", "path": str(review)}),
        ("Write", {"file_path": str(review / "n.txt"), "content": "x"}), ("WebFetch", {"url": "https://example.invalid"}),
        ("Agent", {"prompt": "x"}),
    ]:
        assert ask(framework, tool, given) == 2, (tool, given)


def link(target, place):
    try:
        if sys.platform == "win32":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(place), str(target)], check=True, capture_output=True)
        else:
            place.symlink_to(target, target_is_directory=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("links unavailable")


def test_links_cannot_lead_out(framework, review, tmp_path):
    place = review / "node_modules"
    link(review.parent / "review-other", place)
    try:
        assert ask(framework, "Read", {"file_path": str(place / "secret.txt")}) == 2
        assert ask(framework, "Grep", {"pattern": "x", "path": str(place)}) == 2
        assert sandbox(framework, "scope", "--root", str(review)).returncode != 0
    finally:
        os.rmdir(place) if sys.platform == "win32" else place.unlink()


def test_only_the_listed_commands_run(framework, review):
    tool = (framework / "governance_tools/review_sandbox.py").as_posix()
    base = f'python "{tool}" run --repo "{review.as_posix()}" -- '
    beside = f'python "{tool}" run --repo "{(review.parent / "review-other").as_posix()}" -- '
    assert ask(framework, "Bash", {"command": base + "python -m pytest -q"}) == 0
    assert ask(framework, "Bash", {"command": base + "git diff 'HEAD~1'"}) == 0
    for command in (base + "python -m pytest", base + "python -m pytest -q ../x", base + "cat src/a.py",
                    base + "python -c 'print(1)'", beside + "python -m pytest -q", "git diff",
                    f'python "{tool}" scope --clear', f'python "{tool}" scope --root "{review.as_posix()}"',
                    base + "python -m pytest -q; cat x"):
        assert ask(framework, "Bash", {"command": command}) == 2, command


def test_without_a_scope_everything_is_refused(framework, review):
    scope = framework / "artifacts/runtime/review-scope.json"
    assert scope.is_file()
    assert sandbox(framework, "scope", "--clear").returncode == 0 and not scope.exists()
    assert ask(framework, "Read", {"file_path": str(review / "src/a.py")}) == 2
    scope.write_text("{", encoding="utf-8")
    assert ask(framework, "Read", {"file_path": str(review / "src/a.py")}) == 2


def test_unsafe_roots_are_refused(framework, tmp_path):
    sandbox(framework, "scope", "--clear")
    for root in (tmp_path / "none", Path(tmp_path.anchor), framework, framework.parent, framework / "governance"):
        assert sandbox(framework, "scope", "--root", str(root)).returncode != 0, root
    assert not (framework / "artifacts/runtime/review-scope.json").exists()
    good = tmp_path / "good"
    good.mkdir()
    for bad in ("git status", "[]", '["git", 1]', '{"a": 1}'):
        assert sandbox(framework, "scope", "--root", str(good), "--allow-command", bad).returncode != 0, bad
    assert not (framework / "artifacts/runtime/review-scope.json").exists()
    assert sandbox(framework, "scope", "--root", str(good)).returncode == 0
    assert sandbox(framework, "scope", "--clear").returncode == 0


def test_the_reviewer_agent_guards_every_tool_it_has():
    head = (ROOT / ".claude/agents/independent-reviewer.md").read_text(encoding="utf-8").split("---")[1]
    tools = {item.strip() for item in next(
        line for line in head.splitlines() if line.startswith("tools:")).split(":", 1)[1].split(",")}
    assert tools == {"Read", "Grep", "Glob", "Bash"}
    matcher = next(line for line in head.splitlines() if "matcher:" in line).split("matcher:", 1)[1].strip().strip("\"'")
    assert set(matcher.split("|")) == tools
    assert "review_sandbox.py guard" in head
