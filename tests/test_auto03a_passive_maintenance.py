"""Offline AUTO-03a acceptance, from the Owner's #499 brief (2026-12-20).

The #547-shaped fixture is synthetic: grouped workflow pin/version changes, not
a claim that the live PR was fetched or reviewed. No runner falls back to gh.
"""
from copy import deepcopy
from dataclasses import replace
import base64
import difflib
import hashlib
import json
from pathlib import Path
import re
import subprocess

import pytest

from governance_tools import passive_maintenance as maintenance, plan_current_state as current
from runtime_hooks.adapters.codex.session_start import PLAN_MAX_CHARS
from tests.test_auto01b_admission_scope import scope_plan
from tests.test_plan_current_state import plan
from tests.test_auto01b_ready_shadow import CHECK, HEAD, REPO, ready, rollup
from tests.test_o300_wip import NOW, REQUEST


ON = "- 被動維護：啟用；上限 1；依據 2026-12-20 Owner 裁決。"
BOT = {"login": "dependabot[bot]", "type": "Bot"}
BEFORE = "      - uses: actions/checkout@" + "c" * 40 + " # v4.2.2"
AFTER = "      - uses: actions/checkout@" + "d" * 40 + " # v6.0.1"
BASE = "b" * 40
WORKFLOW = ("name: checks\non: pull_request\npermissions: read-all\njobs:\n"
            "  build:\n    runs-on: ubuntu-latest\n    steps:\n" + BEFORE + "\n"
            "        with:\n          fetch-depth: 0\n      - run: echo checked\n")


def patch(before, after):
    return "".join(list(difflib.unified_diff(before.splitlines(keepends=True),
                                          after.splitlines(keepends=True)))[2:]).rstrip("\n")


PATCH = patch(WORKFLOW, WORKFLOW.replace(BEFORE, AFTER))


def bot_commit(sha=HEAD):
    return {"sha": sha, "author": deepcopy(BOT), "committer": deepcopy(BOT),
            "commit": {"verification": {"verified": True}}}


def content(text):
    raw = text.encode("utf-8")
    return {"type": "file", "encoding": "base64", "size": len(raw),
            "content": base64.b64encode(raw).decode("ascii")}


def switch(path, declaration=ON):
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n" + declaration + "\n", encoding="utf-8")


class T0:
    def __init__(self, count=1):
        self.rows, self.meta, self.files, self.commits = [], {}, {}, {}
        self.overrides, self.calls = {}, []
        self.contents = {}
        self.ci = rollup()
        self.final_change = None
        self.reads = {}
        for number in range(547, 547 + count):
            branch = "dependabot/github_actions/github-actions-" + "e" * 16
            self.rows.append({"number": number, "state": "OPEN", "isDraft": False,
                              "headRefOid": HEAD, "baseRefName": "main", "headRefName": branch,
                              "author": {"login": "app/dependabot", "is_bot": True},
                              "statusCheckRollup": [CHECK]})
            self.meta[number] = {"number": number, "state": "open", "user": deepcopy(BOT),
                                 "head": {"sha": HEAD, "ref": branch},
                                 "base": {"ref": "main", "sha": "b" * 40,
                                          "repo": {"full_name": REPO}},
                                 "changed_files": 2, "commits": 1, "additions": 2, "deletions": 2}
            self.files[number] = [{"filename": f".github/workflows/{name}.yml", "status": "modified",
                                   "additions": 1, "deletions": 1, "patch": PATCH}
                                  for name in ("governance", "test")]
            self.commits[number] = [bot_commit()]

    def workflow(self, before, after, number=547, index=0):
        file = self.files[number][index]
        file.update(patch=patch(before, after))
        file["additions"] = sum(line.startswith("+") for line in file["patch"].splitlines())
        file["deletions"] = sum(line.startswith("-") for line in file["patch"].splitlines())
        self.meta[number]["additions"] = sum(f["additions"] for f in self.files[number])
        self.meta[number]["deletions"] = sum(f["deletions"] for f in self.files[number])
        for ref, text in ((BASE, before), (HEAD, after)):
            self.contents[(file["filename"], ref)] = content(text)

    def __call__(self, args, *, timeout):
        self.calls.append(args)
        assert timeout == 15
        endpoint = args[-1]
        cursor = next((arg for arg in args if arg.startswith("cursor=")), None)
        if (endpoint, cursor) in self.overrides:
            value = self.overrides[(endpoint, cursor)]
        elif endpoint in self.overrides:
            value = self.overrides[endpoint]
        elif args[1:3] == ["pr", "list"]:
            value = self.rows
        elif args[1:3] == ["pr", "view"]:
            value = next(row for row in self.rows if row["number"] == int(args[3]))
        elif endpoint.startswith("head="):
            value = self.ci
        elif "/compare/" in endpoint:
            value = {"merge_base_commit": {"sha": BASE}}
        elif "/contents/" in endpoint:
            name, ref = endpoint.split("/contents/", 1)[1].split("?ref=")
            value = self.contents.get((name, ref), content(
                WORKFLOW if ref == BASE else WORKFLOW.replace(BEFORE, AFTER)))
        elif "/protection/required_status_checks" in endpoint:
            value = {"contexts": ["build"]}
        elif "/rules/branches/" in endpoint:
            value = []
        elif "/issues/comments/" in endpoint:
            n = endpoint.rsplit("/", 1)[1]
            value = {"body": f"ACCEPT for HEAD `{HEAD}`", "issue_url": f"https://api.github.com/repos/{REPO}/issues/{n}"}
        elif "/pulls/" in endpoint:
            rest = endpoint.split("/pulls/")[1]
            n = int(rest.split("/")[0])
            if "/files?" in rest:
                value = self.files[n]
            elif "/commits?" in rest:
                value = self.commits[n]
            else:
                self.reads[n] = self.reads.get(n, 0) + 1
                value = deepcopy(self.meta[n])
                if self.reads[n] > 1 and self.final_change:
                    value.update(self.final_change)
        else:
            raise AssertionError(f"Unexpected fixture query: {args}")
        if isinstance(value, Exception):
            raise value
        return json.dumps(value)


def observe(path, fake, **changes):
    req = replace(REQUEST, consumers=(), **changes)
    return req.admit("O300-new", None, now=NOW, runner=fake, plan=path)


def verdict(fake):
    return maintenance.classify(REPO, 547, fake.rows[0], fake)


def test_547_shaped_group_is_maintenance_without_enabling(scope_plan):
    fake = T0(2)
    result = observe(scope_plan, fake)
    shadow = result["maintenance"]
    assert shadow["mode"] == "off" and "default-old" in shadow["mode_basis"]
    assert all(pr["classification"] == "maintenance" for pr in shadow["prs"].values())
    assert shadow["shadow_exempt_prs"] == [f"{REPO}#547"] and shadow["exempt_prs"] == []
    assert shadow["overflow_prs"] == [f"{REPO}#548"]
    # Frozen old-rule expected values: two waiting open PRs fill both slots.
    assert (result["global"], result["active"], result["ready"], result["allowed"]) == (2, 2, 0, False)
    assert result["decision"] == "no confirmed capacity"


@pytest.mark.parametrize("field,value", [
    ("author", {"login": "Gavin0099", "is_bot": False}),
    ("author", {"login": "app/dependabot", "is_bot": False}),
    ("author", {"login": "other-bot", "is_bot": True}),
    ("headRefName", "feature/looks-like-maintenance"),
    ("headRefName", "dependabot/npm_and_yarn/group"),
    ("baseRefName", "release"),
])
def test_identity_negatives_including_spoofed_branch(field, value):
    fake = T0()
    fake.rows[0][field] = value
    result = verdict(fake)
    assert result["classification"] == "ordinary" and result["reason"]
    assert not fake.calls  # Known disqualification needs no speculative queries.


def test_human_appended_commit_stays_counted(scope_plan):
    switch(scope_plan)
    fake = T0()
    fake.meta[547]["commits"] = 2
    fake.commits[547] = [bot_commit("f" * 40),
                         dict(bot_commit(), author={"login": "Gavin0099", "type": "User"})]
    result = observe(scope_plan, fake)
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] == "ordinary"
    assert result["active"] == 1 and not result["maintenance"]["exempt_prs"]


@pytest.mark.parametrize("before,after", [
    ("        with: old", "        with: new"),
    ("        run: echo old", "        run: echo new"),
    ("    permissions: read-all", "    permissions: write-all"),
    ("on: pull_request", "on: push"),
    (BEFORE, AFTER.replace("actions/checkout", "attacker/checkout")),
    (BEFORE, AFTER.replace("d" * 40, "d" * 39)),
    (BEFORE, AFTER.replace("d" * 40, "main")),
    (BEFORE, AFTER.replace("      -", "        -")),
    (BEFORE.replace("- uses", "-uses"), AFTER),
    (BEFORE, AFTER.replace("v6.0.1", "v4.2.2")),
])
def test_non_pin_changes_are_ordinary(before, after):
    fake = T0()
    fake.files[547][0]["patch"] = f"@@ -1 +1 @@\n-{before}\n+{after}"
    assert verdict(fake)["classification"] == "ordinary"


def test_added_step_is_not_a_replacement():
    fake = T0()
    fake.files[547][0].update(patch="@@ -0,0 +1 @@\n+" + AFTER, additions=1, deletions=0)
    fake.meta[547]["deletions"] = 1
    assert verdict(fake)["classification"] == "ordinary"


@pytest.mark.parametrize("name,status", [("README.md", "modified"),
                                         (".github/workflows/new.yml", "added"),
                                         (".github/workflows/test.yaml", "modified")])
def test_only_existing_yml_workflows(name, status):
    fake = T0()
    fake.files[547][0].update(filename=name, status=status)
    assert verdict(fake)["classification"] == "ordinary"


@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_ignorable_formatting_keeps_true_maintenance(quote):
    fake = T0()
    formatted = f"      - uses :  {quote}actions/checkout@{'d' * 40}{quote}   #v6.0.1   "
    fake.workflow(WORKFLOW, WORKFLOW.replace(BEFORE, formatted))
    fake.files[547][0]["patch"] = fake.files[547][0]["patch"].replace("\n", "\r\n")
    assert verdict(fake)["classification"] == "maintenance"


@pytest.mark.parametrize("quote", ["'", '"'])
def test_quoted_uses_key_preserves_same_action(quote):
    fake = T0()
    after = AFTER.replace("uses:", f"{quote}uses{quote}:")
    fake.workflow(WORKFLOW, WORKFLOW.replace(BEFORE, after))
    assert verdict(fake)["classification"] == "maintenance"


@pytest.mark.parametrize("before_missing,after_missing,expected", [
    (True, True, "maintenance"), (True, False, "ordinary"), (False, True, "ordinary")])
def test_unchanged_missing_final_newline_is_harmless(before_missing, after_missing, expected):
    marker = "\n\\ No newline at end of file"
    fake = T0()
    fake.files[547][0]["patch"] = (f"@@ -1 +1 @@\n-{BEFORE}" + (marker if before_missing else "")
                                    + f"\n+{AFTER}" + (marker if after_missing else ""))
    assert verdict(fake)["classification"] == expected


@pytest.mark.parametrize("failure", ["files", "diff", "diff-count", "commits", "api", "ci", "identity", "head", "base", "final-head", "final-base"])
def test_incomplete_or_failed_sources_are_unknown_and_counted(scope_plan, failure):
    switch(scope_plan)
    fake = T0(2)
    if failure == "files":
        fake.files[547].pop()
    elif failure == "diff":
        fake.files[547][0]["patch"] = PATCH.rsplit("\n", 1)[0]
    elif failure == "diff-count":
        fake.files[547][0]["additions"] = 2
    elif failure == "commits":
        fake.meta[547]["commits"] = 2
    elif failure == "api":
        fake.overrides[f"repos/{REPO}/pulls/547/files?per_page=100&page=1"] = subprocess.TimeoutExpired("fixture", 15)
    elif failure == "ci":
        fake.ci = rollup(totalCount=2)
    elif failure == "identity":
        del fake.rows[0]["author"]["is_bot"]
    elif failure == "head":
        fake.meta[547]["head"]["sha"] = "f" * 40
    elif failure == "base":
        fake.meta[547]["base"]["ref"] = "release"
    elif failure == "final-head":
        fake.final_change = {"head": {"sha": "f" * 40, "ref": fake.rows[0]["headRefName"]}}
    else:
        fake.final_change = {"base": {**fake.meta[547]["base"], "sha": "f" * 40}}
    result = observe(scope_plan, fake)
    pr = result["maintenance"]["prs"][f"{REPO}#547"]
    assert pr["classification"] == "UNKNOWN" and pr["reason"]
    assert f"{REPO}#547" not in result["maintenance"]["exempt_prs"]
    assert result["active"] >= 1  # #547 never frees a slot, regardless of #548.


def test_ci_failure_returns_to_general_candidate(scope_plan):
    switch(scope_plan)
    fake = T0()
    fake.ci = rollup([dict(CHECK, conclusion="FAILURE", isRequired=False)])
    result = observe(scope_plan, fake)
    assert result["active"] == 1
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] == "ordinary"


@pytest.mark.parametrize("limit,active,allowed", [(1, 2, False), (2, 1, True)])
def test_enabled_cap_counts_overflow_normally(scope_plan, limit, active, allowed):
    switch(scope_plan, ON.replace("上限 1", f"上限 {limit}"))
    fake = T0(2)
    result = observe(scope_plan, fake, units=("local-development",))
    assert result["global"] == 3 and result["active"] == active and result["allowed"] is allowed
    assert len(result["maintenance"]["exempt_prs"]) == limit


@pytest.mark.parametrize("declaration", ["- 被動維護：啟用", ON + "\n" + ON,
                                       ON + "\n" + ON.replace("啟用", "停用"),
                                       ON.replace("2026-12-20", "2026-02-30"),
                                       ON.replace("上限 1", "上限 0"), ON.replace("上限 1", "上限 -1"),
                                       ON.replace("：", ":"), ON.replace("- ", "  * ")])
def test_bad_or_duplicate_declaration_never_relaxes(scope_plan, declaration):
    switch(scope_plan, declaration)
    result = observe(scope_plan, T0(2))
    assert result["maintenance"]["mode"] == "UNKNOWN"
    assert result["global"] == 2 and not result["maintenance"]["exempt_prs"]
    assert result["active"] == "UNKNOWN" and not result["allowed"]


@pytest.mark.parametrize("declaration", ["", ON.replace("啟用", "停用"), "```text\n" + ON + "\n```"])
def test_absence_explicit_off_and_fenced_example_keep_old_live_count(scope_plan, declaration):
    switch(scope_plan, declaration)
    result = observe(scope_plan, T0(2), ready=(ready(547), ready(548)))
    assert result["maintenance"]["mode"] == "off"
    assert (result["global"], result["active"], result["ready"], result["allowed"]) == (2, 2, 0, False)
    assert result["shadow"]["ready"] == 2


def test_dual_queue_never_double_subtracts_maintenance(scope_plan):
    switch(scope_plan, ON + "\n- 雙佇列：啟用；依據 2026-12-18 Owner 裁決。")
    result = observe(scope_plan, T0(2), ready=(ready(547), ready(548)))
    assert (result["global"], result["active"], result["ready"]) == (2, 0, 1)
    assert result["shadow"]["ready_prs"] == [f"{REPO}#548"]


def test_unknown_maintenance_switch_holds_even_when_dual_has_room(scope_plan):
    switch(scope_plan, "- 被動維護：啟用\n- 雙佇列：啟用；依據 2026-12-18 Owner 裁決。")
    result = observe(scope_plan, T0())
    assert result["active"] == "UNKNOWN" and not result["allowed"]


def test_linked_packet_does_not_relabel_unpublished_development():
    fake = T0()
    key = f"{REPO}#547"
    result = maintenance.shadow({key: fake.rows[0]}, fake, "on", 1, "fixture",
                                links=(("development", key, HEAD),), expected={"development": "packet.md"})
    assert result["prs"][key]["classification"] == "maintenance"
    assert result["exempt_prs"] == [] and result["prs"][key]["capacity_reason"]


@pytest.mark.parametrize("declaration", ["", ON, "- 被動維護：啟用"])
def test_presentation_reports_shadow_without_inferring_global_capacity(scope_plan, declaration):
    switch(scope_plan, declaration)
    before = scope_plan.read_bytes()
    result = current.build_state(scope_plan, now=NOW, runner=T0(), maintenance_details=True)
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] == "maintenance"
    assert result["wip"]["global"] == "UNKNOWN" and not result["maintenance"]["exempt_prs"]
    assert scope_plan.read_bytes() == before


@pytest.mark.parametrize("inventory", ["empty", "human", "missing-author", "ordinary-bot"])
def test_default_presentation_omits_inactive_maintenance_without_candidates(scope_plan, inventory):
    fake = T0(0 if inventory == "empty" else 1)
    if inventory == "human":
        fake.rows[0]["author"] = {"login": "Gavin0099", "is_bot": False}
    elif inventory == "missing-author":
        del fake.rows[0]["author"]
    elif inventory == "ordinary-bot":
        fake.rows[0]["headRefName"] = "dependabot/npm_and_yarn/group"
    before = scope_plan.read_bytes()
    state = current.build_state(scope_plan, now=NOW, runner=fake)
    assert set(state) == {"north_star", "priority", "mode", "active_work", "wip",
                          "next_action", "restrictions", "source"}
    assert "Maintenance:" not in current.format_human(state)
    assert '"maintenance"' not in json.dumps(state)
    assert state["wip"]["global"] == "UNKNOWN"
    assert len(fake.calls) == 1 and fake.calls[0][1:3] == ["pr", "list"]
    assert scope_plan.read_bytes() == before


@pytest.mark.parametrize("declaration,marker", [(ON, "0+"), ("- 被動維護：啟用", "0?"),
                                               (ON + "\n" + ON, "0?")])
def test_presentation_keeps_enabled_or_invalid_mode_without_candidates(scope_plan, declaration, marker):
    switch(scope_plan, declaration)
    state = current.build_state(scope_plan, now=NOW, runner=T0(0))
    assert state["wip"]["maint"] == marker
    assert "maintenance" not in state
    assert state["wip"]["global"] == "UNKNOWN"


def test_complete_files_and_commits_paginate_instead_of_false_ordinary():
    fake = T0()
    fake.meta[547].update(changed_files=101, commits=101, additions=101, deletions=101)
    files = [dict(fake.files[547][0], filename=f".github/workflows/check-{i}.yml") for i in range(101)]
    commits = [bot_commit(f"{i:040x}") for i in range(100)] + [bot_commit()]
    for kind, rows in (("files", files), ("commits", commits)):
        fake.overrides[f"repos/{REPO}/pulls/547/{kind}?per_page=100&page=1"] = rows[:100]
        fake.overrides[f"repos/{REPO}/pulls/547/{kind}?per_page=100&page=2"] = rows[100:]
    assert verdict(fake)["classification"] == "maintenance"
    fake.overrides[f"repos/{REPO}/pulls/547/files?per_page=100&page=2"] = []
    assert verdict(fake)["classification"] == "UNKNOWN"


@pytest.mark.parametrize("failure", [False, True])
def test_complete_ci_pagination_checks_later_page(failure):
    fake = T0()
    first = rollup(totalCount=2, pageInfo={"hasNextPage": True, "endCursor": "next"})
    later = dict(CHECK, id="run-2", conclusion="FAILURE" if failure else "SUCCESS")
    fake.overrides[(f"head={HEAD}", None)] = first
    fake.overrides[(f"head={HEAD}", "cursor=next")] = rollup([later], totalCount=2)
    assert verdict(fake)["classification"] == ("ordinary" if failure else "maintenance")


def test_missing_patch_and_unlinked_commit_identity_are_unknown():
    fake = T0()
    del fake.files[547][0]["patch"]
    assert verdict(fake)["classification"] == "UNKNOWN"
    fake = T0()
    fake.commits[547][0]["author"] = None
    assert verdict(fake)["classification"] == "UNKNOWN"


def test_unrelated_repository_metadata_does_not_invalidate_passive_pr():
    fake = T0()
    fake.meta[547]["head"]["repo"] = {"full_name": REPO, "pushed_at": "old"}
    fake.meta[547]["base"]["repo"]["updated_at"] = "old"
    fake.final_change = {
        "head": {**fake.meta[547]["head"], "repo": {"full_name": REPO, "pushed_at": "new"}},
        "base": {**fake.meta[547]["base"], "repo": {"full_name": REPO, "updated_at": "new"}},
    }
    assert verdict(fake)["classification"] == "maintenance"


@pytest.mark.parametrize("line", ["", ON])
def test_ready_shadow_failure_does_not_invalidate_old_admission(scope_plan, line):
    switch(scope_plan, line)
    fake = T0()
    # In enabled mode the bot is already exempt; use an invalid Ready reference
    # to exercise the same independent shadow failure path.
    result = observe(scope_plan, fake, ready=((f"{REPO}#547", HEAD, "invalid"),))
    assert result["shadow"]["active"] == "UNKNOWN"
    assert result["active"] == (0 if line else 1) and result["allowed"]
    assert result["maintenance"]["mode"] == ("on" if line else "off")


def test_rollback_restores_count_and_finish_remains_available(scope_plan, tmp_path):
    from tests.test_orchestrator_batch_status import make_packet
    switch(scope_plan)
    fake = T0(2)
    assert observe(scope_plan, fake)["active"] == 1
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(ON, ""), encoding="utf-8")
    old = observe(scope_plan, fake)
    assert old["active"] == 2 and not old["allowed"]
    packet = make_packet(tmp_path / "active", "existing")
    before = (packet.parent / "run-state.md").read_bytes()
    req = replace(REQUEST, consumers=(), start=None, finish="existing", units=(f"existing={packet}",))
    result = req.admit("existing", packet.resolve(), now=NOW, runner=fake, plan=scope_plan)
    assert result["allowed"] and result["decision"] == "finish"
    assert (packet.parent / "run-state.md").read_bytes() == before


def test_malformed_links_fail_closed_without_observation_crash(scope_plan):
    result = observe(scope_plan, T0(), links=(("bad-shape",),))
    assert result["global"] == "UNKNOWN" and not result["allowed"]


@pytest.mark.parametrize("limit,active,allowed", [(1, 2, False), (2, 1, True)])
def test_packetless_group_uses_pr_cap_and_releases_one_candidate(scope_plan, limit, active, allowed):
    switch(scope_plan, ON.replace("上限 1", f"上限 {limit}"))
    scope_plan.write_text(scope_plan.read_text(encoding="utf-8").replace(
        f"- 計數範圍：{current.FRAMEWORK}；", f"- 計數範圍：{current.FRAMEWORK}, other/repo；"), encoding="utf-8")
    fake = T0(2)
    fake.meta[548]["base"]["repo"]["full_name"] = "other/repo"
    def runner(args, *, timeout):
        if args[1:3] == ["pr", "list"]:
            repo = args[args.index("--repo") + 1].casefold()
            return json.dumps([fake.rows[0] if repo == REPO else fake.rows[1]])
        return fake(args, timeout=timeout)
    req = replace(REQUEST, consumers=("other/repo",), units=("passive", "local-development"),
                  links=(("passive", f"{REPO}#547", HEAD), ("passive", "other/repo#548", HEAD)))
    result = req.admit("O300-new", None, now=NOW, runner=runner, plan=scope_plan)
    assert result["global"] == 2 and result["active"] == active and result["allowed"] is allowed
    assert len(result["maintenance"]["exempt_prs"]) == (2 if limit == 2 else 0)


@pytest.mark.parametrize("defect", ["human-committer-unsigned", "human-committer", "human-author",
                                    "other-bot-committer", "missing-committer", "missing-author",
                                    "unsigned", "missing-verification", "missing-verified",
                                    "null-verification", "string-verified"])
def test_review_commit_provenance_never_releases_capacity(scope_plan, defect):
    switch(scope_plan)
    fake = T0(2)
    fake.rows[1]["author"] = {"login": "human", "is_bot": False}
    commit = fake.commits[547][0]
    if defect.startswith("human-committer"):
        commit["committer"] = {"login": "human", "type": "User"}
        if defect.endswith("unsigned"):
            commit["commit"]["verification"]["verified"] = False
    elif defect == "human-author":
        commit["author"] = {"login": "human", "type": "User"}
    elif defect == "other-bot-committer":
        commit["committer"] = {"login": "other[bot]", "type": "Bot"}
    elif defect.startswith("missing-") and defect.split("missing-")[1] in ("committer", "author"):
        del commit[defect.split("missing-")[1]]
    elif defect == "missing-verification":
        del commit["commit"]["verification"]
    elif defect == "missing-verified":
        del commit["commit"]["verification"]["verified"]
    elif defect == "null-verification":
        commit["commit"]["verification"] = None
    else:
        commit["commit"]["verification"]["verified"] = "true" if defect == "string-verified" else False
    result = observe(scope_plan, fake)
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] != "maintenance"
    assert (result["active"], result["allowed"]) == (2, False)
    assert not result["maintenance"]["exempt_prs"]


def test_review_every_commit_needs_verified_app_committer():
    fake = T0()
    fake.meta[547]["commits"] = 2
    fake.commits[547].insert(0, bot_commit("f" * 40))
    fake.commits[547][0]["commit"]["verification"]["verified"] = False
    assert verdict(fake)["classification"] != "maintenance"


@pytest.mark.parametrize("defect", ["run-heredoc", "dash-spacing"])
def test_review_yaml_reproductions_keep_two_prs_active(scope_plan, defect):
    switch(scope_plan)
    fake = T0(2)
    fake.rows[1]["author"] = {"login": "human", "is_bot": False}
    if defect == "run-heredoc":
        before = ("on: pull_request\njobs:\n  build:\n    runs-on: ubuntu-latest\n"
                  "    steps:\n      - run: |\n          cat <<'EOF'\n"
                  + BEFORE.replace("      - ", "          ") + "\n          EOF\n")
        after = before.replace("c" * 40 + " # v4.2.2", "d" * 40 + " # v6.0.1")
    else:
        before, after = WORKFLOW, WORKFLOW.replace(BEFORE, AFTER.replace("- uses", "-  uses"))
    fake.workflow(before, after)
    result = observe(scope_plan, fake)
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] != "maintenance"
    assert (result["active"], result["allowed"]) == (2, False)


@pytest.mark.parametrize("ref", [BASE, HEAD], ids=["base", "head"])
@pytest.mark.parametrize("defect", ["unreadable", "oversize", "truncated", "size-mismatch",
                                    "invalid-base64", "missing-content", "wrong-encoding", "bad-yaml"])
def test_review_full_workflow_sources_fail_closed(ref, defect):
    fake = T0()
    endpoint = f"repos/{REPO}/contents/.github/workflows/governance.yml?ref={ref}"
    value = content(WORKFLOW if ref == BASE else WORKFLOW.replace(BEFORE, AFTER))
    if defect == "unreadable":
        value = subprocess.TimeoutExpired("fixture", 15)
    elif defect == "oversize":
        value["size"] = 1_000_001
    elif defect == "truncated":
        value["truncated"] = True
    elif defect == "size-mismatch":
        value["size"] += 1
    elif defect == "invalid-base64":
        value["content"] = "!not-base64!"
    elif defect == "missing-content":
        del value["content"]
    elif defect == "wrong-encoding":
        value["encoding"] = "none"
    else:
        value = content("jobs: [unterminated")
    fake.overrides[endpoint] = value
    result = verdict(fake)
    assert result["classification"] != "maintenance" and result["reason"]


def test_review_real_action_pin_uses_full_content_at_exact_refs():
    fake = T0()
    assert verdict(fake)["classification"] == "maintenance"
    endpoints = [call[-1] for call in fake.calls if "/contents/" in call[-1]]
    assert set(endpoints) == {
        f"repos/{REPO}/contents/.github/workflows/{name}.yml?ref={ref}"
        for name in ("governance", "test") for ref in (BASE, HEAD)}


@pytest.mark.parametrize("field", ["run", "with", "permissions", "on", "steps", "order"])
def test_review_full_yaml_structure_cannot_be_hidden_by_pin_patch(field):
    fake = T0()
    after = WORKFLOW.replace(BEFORE, AFTER)
    # Model inconsistent/incomplete patch evidence: the full ref must win.
    if field == "run":
        after = after.replace("echo checked", "echo changed")
    elif field == "with":
        after = after.replace("fetch-depth: 0", "fetch-depth: 1")
    elif field == "permissions":
        after = after.replace("read-all", "write-all")
    elif field == "on":
        after = after.replace("pull_request", "push")
    elif field == "steps":
        after += "      - run: echo added\n"
    else:
        after = after.replace("    steps:\n", "    steps:\n      - run: echo checked\n").rsplit("      - run: echo checked\n", 1)[0]
    fake.contents[(fake.files[547][0]["filename"], HEAD)] = content(after)
    assert verdict(fake)["classification"] != "maintenance"


@pytest.mark.parametrize("ref", [BASE, HEAD], ids=["base", "head"])
def test_review_reusable_workflows_are_explicitly_counted(ref):
    fake = T0()
    text = WORKFLOW if ref == BASE else WORKFLOW.replace(BEFORE, AFTER)
    text += "  reusable:\n    uses: owner/repo/.github/workflows/check.yml@" + "e" * 40 + "\n"
    fake.contents[(fake.files[547][0]["filename"], ref)] = content(text)
    assert verdict(fake)["classification"] != "maintenance"


def test_review_multi_job_multi_workflow_still_releases_capacity(scope_plan):
    switch(scope_plan)
    fake = T0(2)
    fake.rows[1]["author"] = {"login": "human", "is_bot": False}
    before = WORKFLOW + WORKFLOW[WORKFLOW.index("  build:"):].replace("  build:", "  lint:")
    after = before.replace(BEFORE, AFTER)
    for index in (0, 1):
        fake.workflow(before, after, index=index)
    result = observe(scope_plan, fake)
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] == "maintenance"
    assert (result["active"], result["allowed"]) == (1, True)


def test_review_single_maintenance_pr_default_summary_stays_short(fd7_plan):
    state = current.build_state(fd7_plan, now=NOW, runner=T0())
    assert len(current.format_human(state)) < 700
    assert len(json.dumps(state, ensure_ascii=False)) < 850
    assert "maintenance" not in state or not isinstance(state["maintenance"], dict)
    assert state["wip"]["global"] == "UNKNOWN"


def test_review_summary_details_are_explicit_and_read_only(scope_plan, monkeypatch, capsys):
    monkeypatch.chdir(scope_plan.parent)
    monkeypatch.setattr(current.t0, "_runner", T0())
    original = scope_plan.read_bytes()
    current.main(["--format", "json", "--maintenance-details"])
    detailed = json.loads(capsys.readouterr().out)
    assert detailed["maintenance"]["prs"][f"{REPO}#547"]["classification"] == "maintenance"
    assert not detailed["maintenance"]["exempt_prs"]
    assert scope_plan.read_bytes() == original


@pytest.mark.parametrize("defect", ["duplicate-jobs", "duplicate-steps", "anchor", "alias",
                                    "merge-key", "multiple-documents", "empty-second-document"])
def test_rereview_ambiguous_yaml_never_releases_capacity(scope_plan, defect):
    switch(scope_plan)
    fake = T0(2)
    fake.rows[1]["author"] = {"login": "human", "is_bot": False}
    fake.ci = rollup([])  # Absent CI cannot rescue ambiguous workflow evidence.
    heredoc = ("      - run: |\n          cat <<'EOF'\n"
               + BEFORE.replace("      - ", "          ") + "\n          EOF\n")
    if defect == "duplicate-jobs":
        before = ("jobs:\n  hidden:\n    runs-on: ubuntu-latest\n    steps:\n"
                  + heredoc + WORKFLOW)
    elif defect == "duplicate-steps":
        before = WORKFLOW.replace("    steps:\n", "    steps:\n" + heredoc + "    steps:\n")
    elif defect == "anchor":
        before = WORKFLOW.replace("  build:\n", "  build: &build\n")
    elif defect == "alias":
        before = (WORKFLOW.replace("run: echo checked", "run: &command echo checked")
                  + "      - run: *command\n")
    elif defect == "merge-key":
        before = WORKFLOW.replace("runs-on: ubuntu-latest", "<<: {runs-on: ubuntu-latest}")
    else:
        before = WORKFLOW + "---\n" + (WORKFLOW if defect == "multiple-documents" else "")
    fake.workflow(before, before.replace("c" * 40 + " # v4.2.2", "d" * 40 + " # v6.0.1"))
    result = observe(scope_plan, fake)
    pr = result["maintenance"]["prs"][f"{REPO}#547"]
    assert pr["classification"] != "maintenance" and pr["reason"]
    assert result["maintenance"]["exempt_prs"] == []
    assert (result["active"], result["allowed"]) == (2, False)


@pytest.mark.parametrize("branch_changes_run", [False, True], ids=["pin-only", "branch-run-change"])
def test_rereview_workflow_comparison_uses_merge_base(scope_plan, branch_changes_run):
    switch(scope_plan)
    fake = T0(2)
    fake.rows[1]["author"] = {"login": "human", "is_bot": False}
    tip = "f" * 40
    fake.meta[547]["base"]["sha"] = tip
    # Main and the PR independently reach the same run text. Comparing against
    # tip would both reject the pin-only branch and hide the branch's run change.
    for file in fake.files[547]:
        fake.contents[(file["filename"], tip)] = content(WORKFLOW.replace("echo checked", "echo main"))
        if branch_changes_run:
            fake.contents[(file["filename"], HEAD)] = content(
                WORKFLOW.replace(BEFORE, AFTER).replace("echo checked", "echo main"))
    result = observe(scope_plan, fake)
    pr = result["maintenance"]["prs"][f"{REPO}#547"]
    assert pr["classification"] == ("ordinary" if branch_changes_run else "maintenance")
    assert (result["active"], result["allowed"]) == ((2, False) if branch_changes_run else (1, True))
    assert [call[-1] for call in fake.calls if "/compare/" in call[-1]] == [
        f"repos/{REPO}/compare/{tip}...{HEAD}"]
    assert not any(call[-1].endswith(f"?ref={tip}") for call in fake.calls)


@pytest.mark.parametrize("response", [subprocess.TimeoutExpired("fixture", 15), {},
                                     {"merge_base_commit": None},
                                     {"merge_base_commit": {"sha": "main"}},
                                     {"merge_base_commit": {"sha": None}}],
                         ids=["unavailable", "missing", "null", "mutable-ref", "invalid-sha"])
def test_rereview_missing_merge_base_never_releases_capacity(scope_plan, response):
    switch(scope_plan)
    fake = T0(2)
    fake.rows[1]["author"] = {"login": "human", "is_bot": False}
    fake.overrides[f"repos/{REPO}/compare/{BASE}...{HEAD}"] = response
    result = observe(scope_plan, fake)
    assert result["maintenance"]["prs"][f"{REPO}#547"]["classification"] != "maintenance"
    assert not result["maintenance"]["exempt_prs"]
    assert (result["active"], result["allowed"]) == (2, False)


@pytest.mark.parametrize("declaration,mode", [
    ("", "off"), (ON, "on"), ("- 被動維護：啟用", "UNKNOWN"), (ON + "\n" + ON, "UNKNOWN")],
    ids=["disabled", "enabled", "malformed", "duplicate"])
def test_rereview_all_summary_modes_stay_compact(fd7_plan, tmp_path, monkeypatch, capsys, declaration, mode):
    path = fd7_plan
    # Preserve the frozen input's size; edit only the temporary WIP section.
    text = path.read_text(encoding="utf-8")
    heading = "### WIP 條件（Owner 核准，已啟用）\n"
    path.write_text(text.replace(heading, heading + declaration + "\n"), encoding="utf-8")
    original = path.read_bytes()

    class FixedDateTime(current.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(day=21)

    monkeypatch.setattr(current, "datetime", FixedDateTime)
    monkeypatch.chdir(path.parent)
    fake = T0()
    monkeypatch.setattr(current.t0, "_runner", fake)
    marker = {"on": "1+", "UNKNOWN": "1?"}.get(mode)
    for fmt, budget in (("human", 700), ("json", 850)):
        fake.calls.clear()
        current.main(["--format", fmt])
        compact = capsys.readouterr().out
        assert fake.calls[0][1:3] == ["pr", "list"]
        assert len(fake.calls) == (1 if mode == "off" else 11)
        assert len(compact) <= budget
        if fmt == "human":
            if marker is None:
                assert "maint=" not in compact
            else:
                assert f"maint={marker}" in compact
            assert "Maintenance:" not in compact
        assert "verified Dependabot" not in compact and "shadow_exempt_prs" not in compact
        if fmt == "json":
            state = json.loads(compact)
            if marker is None:
                assert "maint" not in state["wip"]
            else:
                assert state["wip"]["maint"] == marker
            assert "maintenance" not in state
            assert len(state["source"]["sha256"]) == 64
    fake.calls.clear()
    current.main(["--format", "json", "--maintenance-details"])
    detailed = json.loads(capsys.readouterr().out)
    assert fake.calls[0][1:3] == ["pr", "list"]
    assert len(fake.calls) == 11
    assert detailed["maintenance"]["mode"] == mode
    assert detailed["maintenance"]["prs"][f"{REPO}#547"]["classification"] == "maintenance"
    assert detailed["maintenance"]["exempt_prs"] == []
    current.main(["--format", "human", "--maintenance-details"])
    assert "verified Dependabot" in capsys.readouterr().out
    assert path.read_bytes() == original


@pytest.fixture
def fd7_summary():
    # Frozen outputs and lengths from the pre-maintenance implementation, not
    # expectations reconstructed with the current summary algorithm.
    path = Path(__file__).parent / "fixtures" / "plan_current_state_fd7e6d01.json"
    return json.loads(path.read_text(encoding="utf-8"))


def frozen_summary_plan(path, monkeypatch, declaration=""):
    raw = path.read_bytes()
    if declaration:
        text = raw.decode("utf-8").replace("\r\n", "\n")
        heading = "### WIP 條件（Owner 核准，已啟用）\n"
        assert text.count(heading) == 1
        raw = text.replace(heading, heading + declaration + "\n").encode("utf-8")
    path.write_bytes(raw)

    class FixedDateTime(current.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(day=21)

    monkeypatch.setattr(current, "datetime", FixedDateTime)
    monkeypatch.chdir(path.parent)
    return path


def test_disabled_summary_with_four_candidates_fits_startup(fd7_plan, monkeypatch, capsys):
    path = frozen_summary_plan(fd7_plan, monkeypatch)
    text, count = re.subn(
        r"(?m)^(\| (?:北極星|優先序|模式|下一步|權限) \| )[^\n]+",
        lambda match: match[1] + "x" * 77 + " |",
        path.read_text(encoding="utf-8"),
    )
    assert count == 5
    path.write_text(text, encoding="utf-8")
    fake = T0(4)
    for row in fake.rows:
        row["statusCheckRollup"] = [
            dict(CHECK, conclusion="ACTION_REQUIRED"),
            {"__typename": "StatusContext", "state": "EXPECTED"},
        ]
    monkeypatch.setattr(current.t0, "_runner", fake)

    current.main([])
    snapshot = capsys.readouterr().out.strip()
    assert snapshot.startswith("Current State\n")
    assert snapshot.count("CI=ACTION_REQUIRED:1,EXPECTED:1") == 4
    assert len(fake.calls) == 1 and fake.calls[0][1:3] == ["pr", "list"]
    assert len(snapshot) <= PLAN_MAX_CHARS


def test_disabled_summary_with_two_candidates_fits_human_budget(fd7_plan, monkeypatch, capsys):
    frozen_summary_plan(fd7_plan, monkeypatch)
    fake = T0(2)
    monkeypatch.setattr(current.t0, "_runner", fake)

    current.main([])
    output = capsys.readouterr().out
    assert output.count("CI=SUCCESS:1") == 2
    assert len(fake.calls) == 1 and fake.calls[0][1:3] == ["pr", "list"]
    assert len(output) <= 700


@pytest.mark.parametrize("count", range(5))
@pytest.mark.parametrize("fmt", ["human", "json"])
def test_f4_disabled_without_candidates_matches_fd7e6d01_except_human_digest(
        fd7_plan, monkeypatch, capsys, fd7_summary, count, fmt):
    path = frozen_summary_plan(fd7_plan, monkeypatch)
    original = path.read_bytes()
    fake = T0(count)
    for row in fake.rows:
        row["author"] = {"login": "human", "is_bot": False}
    monkeypatch.setattr(current.t0, "_runner", fake)
    current.main(["--format", fmt])
    actual = capsys.readouterr().out.encode("utf-8")
    digest = hashlib.sha256(original).hexdigest()
    if fmt == "human":
        digest = digest[:12] + "…"
    expected = fd7_summary["disabled_outputs"][count][fmt].replace(
        "<PLAN_SHA256>", digest).encode("utf-8")
    assert actual == expected
    assert path.read_bytes() == original


@pytest.mark.parametrize("mode,declaration", [
    ("disabled", ""), ("enabled", ON), ("malformed", "- 被動維護：啟用"),
    ("duplicate", ON + "\n" + ON)])
@pytest.mark.parametrize("count", range(5))
@pytest.mark.parametrize("fmt,budget", [("human", 700), ("json", 850)])
@pytest.mark.parametrize("candidates", [False, True], ids=["ordinary", "maintenance"])
def test_f4_summary_budget_matches_fd7e6d01(
        fd7_plan, monkeypatch, capsys, fd7_summary, mode, declaration, count, fmt, budget, candidates):
    path = frozen_summary_plan(fd7_plan, monkeypatch, declaration)
    original = path.read_bytes()
    fake = T0(count)
    if not candidates:
        for row in fake.rows:
            row["author"] = {"login": "human", "is_bot": False}
    monkeypatch.setattr(current.t0, "_runner", fake)
    current.main(["--format", fmt])
    output = capsys.readouterr().out
    # The old human output already exceeds 700 for 2..4 PRs; old JSON exceeds
    # 850 for 4 PRs. Those rows are explicitly outside this repair's budget.
    previous_length = fd7_summary["lengths"][mode][count][fmt]
    if previous_length <= budget:
        assert len(output) <= budget, (previous_length, len(output), budget)
    assert "verified Dependabot" not in output and "shadow_exempt_prs" not in output
    if fmt == "json":
        state = json.loads(output)
        assert state["wip"]["global"] == "UNKNOWN"
        assert len(state["source"]["sha256"]) == 64
    assert path.read_bytes() == original
