"""Separate verified runtime targets while preserving all requested postconditions."""
import subprocess

import pytest

from governance_tools import f7_platforms as platforms
from tests.test_f7_platforms import FRAMEWORK, repo


@pytest.mark.parametrize("host,expected", [
    ("claude", {"memory_delivery", "claude_worktree_cleanup"}),
    ("codex", {"failure_hooks", "lifecycle_ext", "pre_compact", "post_compact",
               "permission_hooks", "memory_delivery"}),
    ("copilot", {"memory_delivery"}),
    ("vscode", {"failure_hooks", "permission_hooks", "memory_delivery"}),
    ("antigravity", set()),
])
def test_full_host_catalog_is_accounted_for_on_isolated_compatible_targets(repo, host, expected):
    # CLI and IDE overlap, so each host gets its own independent checkout.
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    selected = {k for k, row in platforms.capability_catalog()[host].items() if row["supported"]}
    targets = {host: sorted(selected)}
    opts = dict(codex_schema=True, independent=True)
    plan = platforms.reconcile(repo, FRAMEWORK, targets, **opts)
    assert not plan["changed_files"]
    result = platforms.reconcile(repo, FRAMEWORK, targets, apply=True,
                                 expected_fingerprint=plan["fingerprint"], **opts)
    row = result["platforms"][host]
    assert row["status"] == ("partial" if expected else "configured")
    assert set(row["configured"]) == selected - expected
    assert set(row["missing"]) == set(row.get("deferred_targets", {})) == expected
    assert result["complete"] is (not expected)
    assert all(row["capabilities"][cap]["configured"] is True for cap in selected - expected)
    repeat = platforms.reconcile(repo, FRAMEWORK, targets, apply=True, **opts)
    assert not repeat["changed_files"]
    assert repeat["platforms"][host]["configured"] == row["configured"]


def test_same_platform_uncertainty_or_malformed_input_cannot_enable_partial_writes(repo, monkeypatch):
    # A missing adapter is not a supported reason to split. Never silently skip a safety gate.
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    targets = {"claude": ["tool_hooks", "memory_delivery", "claude_worktree_cleanup"]}
    result = platforms.reconcile(repo, repo / "missing-scripts", targets, independent=True, apply=True)
    assert not result["changed_files"]
    assert result["platforms"]["claude"]["status"] == "blocked"
    assert not (repo / ".claude/settings.json").exists()


def test_copilot_overlap_still_holds_both_even_with_separable_prerequisites(repo):
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    targets = {h: ["tool_hooks", "memory_delivery"] for h in ("copilot", "vscode")}
    result = platforms.reconcile(repo, FRAMEWORK, targets, independent=True, apply=True)
    assert not result["changed_files"] and not result["complete"]
    for host in targets:
        assert result["platforms"][host]["status"] == "blocked"
        assert "overlap" in result["platforms"][host]["reason"]
