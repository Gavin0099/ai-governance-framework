"""O300-S1/S3 spec: one T0 call answers "may this exact HEAD be merged now?".

Observed (2026-12-10, T0 count over the Batch 1 controller transcript): 812 git/gh
state queries (201 ``gh pr view``, 64 ``gh pr checks``, 42 ``gh run list``) in
2,318 model calls at a median of about 216K cache-read tokens each. Around every
merge the controller re-ran pr view / checks / head lookups by hand. It still
missed an unresolved Codex review P1 on #483 because none of those calls reads
review threads; an outside review caught it before the merge request.

Specified behaviour (governance_tools/t0_delivery_status.py; existing
collect_status / main behaviour without --merge-check is unchanged)

``merge_check(pr, expect_head, repo=None, runner=None) -> dict``
    * ``expect_head`` must be a full 40-char lowercase hex SHA, else ValueError.
    * Exactly two runner calls, in order:
        1. the same ``gh pr view`` argv collect_status uses for that PR
           (``--repo R`` appended at the end only when repo is given);
        2. ``["gh", "api", "graphql", "-f", "query=<Q>", "-F", "owner=<o>",
           "-F", "name=<n>", "-F", "number=<pr>"]`` where <o>/<n> come from
           repo "o/n", or are the literal gh placeholders ``{owner}`` and
           ``{repo}`` when repo is None. <Q> reads
           pullRequest.reviewThreads(first: 100) with pageInfo.hasNextPage and,
           per thread, isResolved, isOutdated and the first comment's body/path.
    * Result keys: number, expect_head, head, head_matches, pr (the collect_status
      PR entry), unresolved_threads, unresolved_blocking, blocking, reasons, ready.
    * A thread is unresolved when isResolved is not True (outdated threads count).
      It is blocking when its first comment body matches ``![P0 Badge]``,
      ``![P1 Badge]`` or a standalone word ``P0``/``P1``.
      ``blocking`` lists ``{"path": ..., "title": <first non-empty line of the
      body with markdown/HTML stripped, at most 120 chars>}``.
    * reasons, in this order, each at most once:
        "head_mismatch"              PR head != expect_head (or head unknown)
        "pr_not_ready"               the collect_status entry has ready False
        "review_threads_unknown"     graphql call failed, malformed, or
                                     hasNextPage is true (counts -> None)
        "unresolved_blocking_review" unresolved_blocking > 0
      ready = no reasons. A pr view failure raises (the caller reports it).

CLI ``--merge-check``: requires exactly one ``--pr`` and ``--expect-head SHA``
(usage error, exit 2, otherwise). json format prints the dict; human prints
``#N MERGE-READY <head8>`` or ``#N NOT-READY <head8|-> reasons=a,b`` followed by
one ``  blocking <path>: <title>`` line per blocking thread. Exit 0 when ready,
3 when not ready, 1 when pr view fails.

``--repo``: when the value is an existing directory, the CLI runs gh from that
directory without ``--repo`` (observed: ``--repo .`` made every call fail).
"""
from __future__ import annotations

import json

import pytest

from governance_tools import t0_delivery_status as t0

SHA = "f1c473d937f1eea8050e0d69042b6cb7dab7900c"
OTHER = "aeaaee249fd24332396b9e48f5232b08dd5f0d06"
P1_BODY = ("**<sub><sub>![P1 Badge](https://img.shields.io/badge/P1-orange?style=flat)</sub></sub>"
           "  Exclude rejecting verdicts from evidence-accounting retries**\n\nWhen a reviewer ...")
P2_BODY = "**<sub><sub>![P2 Badge](https://img.shields.io/badge/P2-yellow?style=flat)</sub></sub>  Minor**"


def _pr(head=SHA, state="OPEN", merge="CLEAN", checks=None):
    return {"number": 483, "state": state, "isDraft": False, "headRefOid": head,
            "baseRefName": "main", "mergeStateStatus": merge, "mergeCommit": None, "title": "t",
            "statusCheckRollup": checks if checks is not None else [
                {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]}


def _thread(body, resolved=False, outdated=False, path="governance_tools/orchestrator_delivery.py"):
    return {"isResolved": resolved, "isOutdated": outdated,
            "comments": {"nodes": [{"body": body, "path": path}]}}


def _threads(*nodes, more=False):
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": more}, "nodes": list(nodes)}}}}}


class Fake:
    def __init__(self, pr, threads):
        self.outputs = [pr, threads]
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        out = self.outputs[len(self.calls) - 1]
        if isinstance(out, Exception):
            raise out
        return out if isinstance(out, str) else json.dumps(out)


def test_clean_pr_without_threads_is_ready_with_exactly_two_calls():
    fake = Fake(_pr(), _threads())
    result = t0.merge_check(483, SHA, repo="o/r", runner=fake)
    assert result["ready"] is True and result["reasons"] == []
    assert result["head_matches"] is True and result["unresolved_threads"] == 0
    assert len(fake.calls) == 2
    assert fake.calls[0] == ["gh", "pr", "view", "483", "--json", t0.PR_FIELDS, "--repo", "o/r"]
    graphql = fake.calls[1]
    assert graphql[:3] == ["gh", "api", "graphql"]
    assert "owner=o" in graphql and "name=r" in graphql and "number=483" in graphql
    query = next(a for a in graphql if a.startswith("query="))
    for word in ("reviewThreads", "isResolved", "isOutdated", "hasNextPage"):
        assert word in query


def test_without_repo_graphql_uses_gh_placeholders():
    fake = Fake(_pr(), _threads())
    t0.merge_check(483, SHA, runner=fake)
    assert "--repo" not in fake.calls[0]
    assert "owner={owner}" in fake.calls[1] and "name={repo}" in fake.calls[1]


def test_unresolved_p1_blocks_even_when_outdated():
    # The #483 case: the P1 thread was replied to but never resolved.
    fake = Fake(_pr(), _threads(_thread(P1_BODY, outdated=True)))
    result = t0.merge_check(483, SHA, runner=fake)
    assert result["ready"] is False and result["reasons"] == ["unresolved_blocking_review"]
    assert result["unresolved_blocking"] == 1
    assert result["blocking"] == [{"path": "governance_tools/orchestrator_delivery.py",
                                   "title": "Exclude rejecting verdicts from evidence-accounting retries"}]


def test_resolved_p1_and_unresolved_p2_do_not_block():
    fake = Fake(_pr(), _threads(_thread(P1_BODY, resolved=True), _thread(P2_BODY)))
    result = t0.merge_check(483, SHA, runner=fake)
    assert result["ready"] is True
    assert result["unresolved_threads"] == 1 and result["unresolved_blocking"] == 0


@pytest.mark.parametrize("body", ["P0: data loss here", "this is a P1 regression", "![P0 Badge](x) boom"])
def test_plain_p0_p1_words_block(body):
    result = t0.merge_check(483, SHA, runner=Fake(_pr(), _threads(_thread(body))))
    assert result["reasons"] == ["unresolved_blocking_review"]


@pytest.mark.parametrize("body", ["see P10 notes", "HTTP1 is fine", "XP1 thing"])
def test_lookalike_words_do_not_block(body):
    result = t0.merge_check(483, SHA, runner=Fake(_pr(), _threads(_thread(body))))
    assert result["ready"] is True


def test_head_mismatch_is_not_ready():
    result = t0.merge_check(483, SHA, runner=Fake(_pr(head=OTHER), _threads()))
    assert result["ready"] is False and result["reasons"] == ["head_mismatch"]
    assert result["head"] == OTHER and result["head_matches"] is False


def test_pr_not_ready_and_reasons_keep_order():
    fake = Fake(_pr(head=OTHER, merge="BEHIND"), _threads(_thread(P1_BODY)))
    result = t0.merge_check(483, SHA, runner=fake)
    assert result["reasons"] == ["head_mismatch", "pr_not_ready", "unresolved_blocking_review"]


@pytest.mark.parametrize("threads", [RuntimeError("graphql down"), "not json", {"data": None},
                                     _threads(more=True), {"data": {"repository": {"pullRequest": {}}}}])
def test_unknown_review_threads_are_never_ready(threads):
    result = t0.merge_check(483, SHA, runner=Fake(_pr(), threads))
    assert result["ready"] is False and "review_threads_unknown" in result["reasons"]
    assert result["unresolved_threads"] is None and result["unresolved_blocking"] is None


def test_pr_view_failure_raises():
    with pytest.raises(Exception):
        t0.merge_check(483, SHA, runner=Fake(RuntimeError("no pr"), _threads()))


@pytest.mark.parametrize("bad", ["f1c473d9", SHA.upper(), SHA + "0", "", None])
def test_expect_head_must_be_full_lowercase_sha(bad):
    with pytest.raises(ValueError):
        t0.merge_check(483, bad, runner=Fake(_pr(), _threads()))


def test_cli_human_ready(capsys):
    code = t0.main(["--merge-check", "--pr", "483", "--expect-head", SHA, "--format", "human"],
                   runner=Fake(_pr(), _threads()))
    assert code == 0 and capsys.readouterr().out.strip() == "#483 MERGE-READY f1c473d9"


def test_cli_human_not_ready_lists_blocking(capsys):
    code = t0.main(["--merge-check", "--pr", "483", "--expect-head", SHA, "--format", "human"],
                   runner=Fake(_pr(), _threads(_thread(P1_BODY))))
    lines = capsys.readouterr().out.strip().splitlines()
    assert code == 3
    assert lines[0] == "#483 NOT-READY f1c473d9 reasons=unresolved_blocking_review"
    assert lines[1] == ("  blocking governance_tools/orchestrator_delivery.py: "
                        "Exclude rejecting verdicts from evidence-accounting retries")


def test_cli_json_and_pr_view_error_exit(capsys):
    assert t0.main(["--merge-check", "--pr", "483", "--expect-head", SHA],
                   runner=Fake(_pr(), _threads())) == 0
    assert json.loads(capsys.readouterr().out)["ready"] is True
    assert t0.main(["--merge-check", "--pr", "483", "--expect-head", SHA],
                   runner=Fake(RuntimeError("x"), _threads())) == 1


@pytest.mark.parametrize("argv", [["--merge-check", "--pr", "483"],
                                  ["--merge-check", "--expect-head", SHA],
                                  ["--merge-check", "--pr", "1", "--pr", "2", "--expect-head", SHA]])
def test_cli_merge_check_usage_errors(argv):
    with pytest.raises(SystemExit) as exc:
        t0.main(argv, runner=Fake(_pr(), _threads()))
    assert exc.value.code == 2


def test_cli_repo_directory_runs_gh_there_without_repo_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path.parent)
    seen = []

    def runner(argv):
        seen.append((list(argv), __import__("os").getcwd()))
        return json.dumps(_pr() if len(seen) == 1 else _threads())
    assert t0.main(["--merge-check", "--repo", str(tmp_path), "--pr", "483",
                    "--expect-head", SHA], runner=runner) == 0
    for argv, cwd in seen:
        assert "--repo" not in argv
        assert __import__("os").path.samefile(cwd, tmp_path)


def test_cli_without_merge_check_is_unchanged(capsys):
    calls = []

    def runner(argv):
        calls.append(argv)
        return json.dumps(_pr()) if argv[1] == "pr" else "[]"
    assert t0.main(["--pr", "483"], runner=runner) == 0
    assert len(calls) == 2 and all(a[1] != "api" for a in calls)


# Codex review P1 (run 1): a GraphQL response carrying "errors" is a partial or failed
# query, even when it also carries parseable reviewThreads data.
def test_graphql_errors_make_review_threads_unknown():
    partial = _threads()
    partial["errors"] = [{"message": "Resource limits exceeded"}]
    result = t0.merge_check(483, SHA, runner=Fake(_pr(), partial))
    assert result["ready"] is False and "review_threads_unknown" in result["reasons"]
    assert result["unresolved_threads"] is None
