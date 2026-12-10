"""O300-S9b/S9c spec: one integration batch PR instead of N exact-HEAD round trips.

Observed (2026-12-10, T0 count over this controller session): 7 PRs merged with 6
owner merge messages; 4 of them only re-authorized a HEAD that changed because main
requires branches to be up to date (strict) and each merge made the next PR BEHIND
(#480, #481, #483, #486). No owner judgement changed in those round trips.

Within the existing exact-HEAD contract the fix is one batch branch whose HEAD is a
verified chain of clean merges of already-reviewed PR heads onto main: the owner
authorizes that one HEAD, CI runs once. Nothing here pushes, opens PRs or merges.

governance_tools/t0_batch_integration.py, Python 3.9+ stdlib, git >= 2.38 plumbing only:

``build(repo, base, members, branch) -> dict``
    * repo: path of any git checkout; its working tree, index and HEAD are never
      touched (git merge-tree --write-tree, git commit-tree, git update-ref only).
    * base: a revision; resolved to a full SHA. members: sequence of (pr:int,
      sha:str); every sha must be a full 40-char lowercase hex commit present in the
      repo, no duplicates, at least one member; otherwise ValueError.
    * branch must not already exist (refs/heads/<branch>), else ValueError.
    * For each member in order: tree = merge-tree --write-tree <current> <sha>; a
      conflict stops the build: status "CONFLICT", conflict {"pr","sha"}, head None,
      and no branch is created. Otherwise commit-tree with parents <current>, <sha>
      and message "Merge PR #<pr> (<sha>)"; current = that commit.
    * On success refs/heads/<branch> = current, status "BUILT".
    * Result keys: status, base, head, branch, members ([{"pr","sha","merge"}] for
      merged members), conflict.

``verify(repo, base, head, members) -> dict``
    * Walks first parents from head. VERIFIED only when there are exactly
      len(members) commits before reaching base, each has exactly two parents, the
      i-th merge (oldest first) has members[i].sha as second parent, the walk ends at
      base exactly, and each merge's tree equals the merge-tree --write-tree result of
      its two parents (no content beyond a clean merge).
    * Otherwise status "MISMATCH" with reasons (non-empty list of short strings).
    * Result keys: status, base, head, reasons.

CLI: ``build|verify --repo DIR --base REV --member PR=SHA ... [--branch NAME]
[--head SHA]``; prints JSON; exit 0 BUILT/VERIFIED, 3 CONFLICT/MISMATCH, 2 usage or
ValueError.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from governance_tools import t0_batch_integration as bi


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    git(r, "config", "core.autocrlf", "false")
    (r / "a.txt").write_text("a\n", encoding="utf-8")
    (r / "b.txt").write_text("b\n", encoding="utf-8")
    git(r, "add", "."); git(r, "commit", "-qm", "base")
    return r


def branch_commit(repo, name, path, text, start="main"):
    git(repo, "checkout", "-q", "-b", name, start)
    (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", path); git(repo, "commit", "-qm", name)
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return sha


def state(repo):
    return git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"), git(repo, "symbolic-ref", "HEAD")


def test_build_two_clean_members_then_verify(repo):
    a = branch_commit(repo, "pa", "a.txt", "a2\n")
    b = branch_commit(repo, "pb", "b.txt", "b2\n")
    base = git(repo, "rev-parse", "main")
    before = state(repo)
    result = bi.build(repo, "main", [(1, a), (2, b)], "batch")
    assert state(repo) == before  # working tree, index and HEAD untouched
    assert result["status"] == "BUILT" and result["base"] == base and result["conflict"] is None
    assert git(repo, "rev-parse", "refs/heads/batch") == result["head"]
    assert [m["pr"] for m in result["members"]] == [1, 2]
    assert git(repo, "log", "-1", "--format=%P", result["head"]).split() == [result["members"][0]["merge"], b]
    assert git(repo, "log", "-1", "--format=%s", result["head"]) == f"Merge PR #2 ({b})"
    assert git(repo, "show", f"{result['head']}:a.txt") == "a2" and git(repo, "show", f"{result['head']}:b.txt") == "b2"
    check = bi.verify(repo, base, result["head"], [(1, a), (2, b)])
    assert check == {"status": "VERIFIED", "base": base, "head": result["head"], "reasons": []}


def test_conflict_stops_without_creating_the_branch(repo):
    a = branch_commit(repo, "pa", "a.txt", "left\n")
    c = branch_commit(repo, "pc", "a.txt", "right\n")
    result = bi.build(repo, "main", [(1, a), (3, c)], "batch")
    assert result["status"] == "CONFLICT" and result["head"] is None
    assert result["conflict"] == {"pr": 3, "sha": c}
    assert git(repo, "branch", "--list", "batch") == ""


@pytest.mark.parametrize("bad", ["abc", "A" * 40, "0" * 40])
def test_invalid_or_missing_member_sha_is_rejected(repo, bad):
    with pytest.raises(ValueError):
        bi.build(repo, "main", [(1, bad)], "batch")


def test_duplicate_or_empty_members_and_existing_branch_are_rejected(repo):
    a = branch_commit(repo, "pa", "a.txt", "a2\n")
    for members in ([], [(1, a), (2, a)], [(1, a), (1, a)]):
        with pytest.raises(ValueError):
            bi.build(repo, "main", members, "batch")
    with pytest.raises(ValueError):
        bi.build(repo, "main", [(1, a)], "pa")


def _built(repo):
    a = branch_commit(repo, "pa", "a.txt", "a2\n")
    b = branch_commit(repo, "pb", "b.txt", "b2\n")
    base = git(repo, "rev-parse", "main")
    return base, a, b, bi.build(repo, "main", [(1, a), (2, b)], "batch")["head"]


def test_verify_rejects_wrong_order_missing_or_extra_member(repo):
    base, a, b, head = _built(repo)
    for members in ([(2, b), (1, a)], [(1, a)], [(1, a), (2, b), (3, a)]):
        result = bi.verify(repo, base, head, members)
        assert result["status"] == "MISMATCH" and result["reasons"], members


def test_verify_rejects_a_different_base(repo):
    base, a, b, head = _built(repo)
    other = branch_commit(repo, "px", "b.txt", "x\n")
    assert bi.verify(repo, other, head, [(1, a), (2, b)])["status"] == "MISMATCH"


def test_verify_rejects_content_added_inside_a_merge(repo):
    base, a, b, head = _built(repo)
    # Re-create the last merge with an extra file: same parents, different tree.
    git(repo, "checkout", "-q", "--detach", head)
    (repo / "extra.txt").write_text("smuggled\n", encoding="utf-8")
    git(repo, "add", "extra.txt")
    tree = git(repo, "write-tree")
    first = git(repo, "rev-parse", f"{head}^1")
    forged = git(repo, "commit-tree", tree, "-p", first, "-p", b, "-m", f"Merge PR #2 ({b})")
    git(repo, "checkout", "-q", "main")
    result = bi.verify(repo, base, forged, [(1, a), (2, b)])
    assert result["status"] == "MISMATCH" and result["reasons"]


def test_verify_rejects_a_non_merge_commit_on_top(repo):
    base, a, b, head = _built(repo)
    tree = git(repo, "rev-parse", f"{head}^{{tree}}")
    extra = git(repo, "commit-tree", tree, "-p", head, "-m", "sneaky")
    assert bi.verify(repo, base, extra, [(1, a), (2, b)])["status"] == "MISMATCH"


def test_cli_build_and_verify_exit_codes(repo, capsys):
    a = branch_commit(repo, "pa", "a.txt", "a2\n")
    assert bi.main(["build", "--repo", str(repo), "--base", "main", "--member", f"1={a}", "--branch", "batch"]) == 0
    built = json.loads(capsys.readouterr().out)
    assert built["status"] == "BUILT"
    assert bi.main(["verify", "--repo", str(repo), "--base", built["base"], "--head", built["head"],
                    "--member", f"1={a}"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "VERIFIED"
    assert bi.main(["verify", "--repo", str(repo), "--base", built["base"], "--head", a,
                    "--member", f"1={a}"]) == 3
    capsys.readouterr()
    assert bi.main(["build", "--repo", str(repo), "--base", "main", "--member", "1=nothex",
                    "--branch", "b2"]) == 2


# Codex review P2 on #487: a member equal to the current chain tip (e.g. a PR head that
# already became the base by fast-forward) makes commit-tree drop the duplicate parent,
# so build reported BUILT for a single-parent commit that verify rejects.
def test_member_equal_to_the_base_is_rejected_before_any_branch_exists(repo):
    base = git(repo, "rev-parse", "main")
    with pytest.raises(ValueError):
        bi.build(repo, "main", [(1, base)], "batch")
    assert git(repo, "branch", "--list", "batch") == ""


def test_every_built_batch_verifies(repo):
    a = branch_commit(repo, "pa", "a.txt", "a2\n")
    base = git(repo, "rev-parse", "main")
    result = bi.build(repo, "main", [(1, a)], "batch")
    assert bi.verify(repo, base, result["head"], [(1, a)])["status"] == "VERIFIED"


# Codex review P1 (run 3): git replacement refs must not affect verification. A
# replace ref can make a forged head look like a valid batch merge.
def test_replacement_refs_cannot_make_a_forged_head_verify(repo):
    base, a, b, head = _built(repo)
    tree = git(repo, "rev-parse", f"{head}^{{tree}}")
    forged = git(repo, "commit-tree", tree, "-p", base, "-m", "not a batch")
    git(repo, "replace", forged, head)
    assert bi.verify(repo, base, forged, [(1, a), (2, b)])["status"] == "MISMATCH"


def test_replacement_refs_cannot_hide_a_member_conflict(repo):
    a = branch_commit(repo, "pa", "a.txt", "left\n")
    c = branch_commit(repo, "pc", "a.txt", "right\n")
    clean = branch_commit(repo, "pd", "b.txt", "b2\n")
    git(repo, "replace", c, clean)
    result = bi.build(repo, "main", [(1, a), (3, c)], "batch")
    assert result["status"] == "CONFLICT"
