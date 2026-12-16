import os
from unittest.mock import patch

from governance_tools import memory_authority_guard as guard
from governance_tools import memory_workflow as workflow
from governance_tools import session_end_hook as hook


def test_session_end_shares_scans_and_preserves_surfaces(tmp_path, monkeypatch):
    for name in os.environ:
        if name.startswith("GIT_"):
            monkeypatch.delenv(name, raising=False)
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "2026-05-01.md").write_text(
        "- what changed: fixture\n- commit hash: pending\n", encoding="utf-8"
    )
    policy = {"enabled_codes": ["unbound_memory"], "override_mode": "allow", "error": None}
    with patch.object(workflow, "load_blocking_policy", return_value=policy), \
         patch.object(workflow, "_git_changed_files", return_value=["memory/2026-05-01.md"]), \
         patch.object(guard, "check_missing_canonical_memory", return_value=[]):
        with patch.object(guard, "check_daily_memory", wraps=guard.check_daily_memory) as daily, \
             patch.object(guard, "check_structural_memory", wraps=guard.check_structural_memory) as structural, \
             patch.object(guard, "check_private_memory_cited", wraps=guard.check_private_memory_cited) as private, \
             patch.object(hook, "_run_memory_guard", wraps=guard.run_guard) as observation, \
             patch.object(workflow, "run_guard", wraps=guard.run_guard) as dispatch:
            result = hook.run_session_end_hook(tmp_path)
        assert (daily.call_count, structural.call_count, private.call_count) == (1, 1, 1)
        assert observation.call_count == dispatch.call_count == 1
        assert observation.call_args.kwargs == {"skip_git": True}
        assert dispatch.call_args.kwargs == {
            "skip_git": False, "changed_files": ["memory/2026-05-01.md"],
            "blocking_codes": ["unbound_memory"], "override_mode": "allow",
        }
        expected_authority = hook._collect_memory_authority_surface(tmp_path)
        expected_workflow = hook._collect_memory_workflow_surface(tmp_path)
        assert result["memory_authority"] == expected_authority
        assert result["memory_workflow"] == expected_workflow


def test_guard_does_not_cache_outside_scope(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    with patch.object(guard, "check_daily_memory", wraps=guard.check_daily_memory) as daily, \
         patch.object(guard, "check_structural_memory", wraps=guard.check_structural_memory) as structural, \
         patch.object(guard, "check_private_memory_cited", wraps=guard.check_private_memory_cited) as private:
        guard.run_guard(memory, tmp_path, skip_git=True)
        guard.run_guard(memory, tmp_path, skip_git=True)
    assert (daily.call_count, structural.call_count, private.call_count) == (2, 2, 2)


def test_cached_scans_are_isolated_from_blocking_mutations(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "2026-05-01.md").write_text(
        "- what changed: fixture\n- commit hash: pending\n", encoding="utf-8"
    )
    with guard.shared_authority_scans():
        blocked = guard.run_guard(memory, tmp_path, skip_git=True, blocking_codes=["unbound_memory"])
        report = guard.run_guard(memory, tmp_path, skip_git=True)
    assert any(v.get("enforcement") == "block" for v in blocked["violations"])
    assert all("enforcement" not in v for v in report["violations"])
