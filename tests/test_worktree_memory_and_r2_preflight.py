"""Regression coverage for the worktree memory boundary and R2 preflight."""
import os
from pathlib import Path
import subprocess
import json
import sys

import pytest

from governance_tools import prepare_closeout_candidate as preparation
from governance_tools import memory_record
from governance_tools.memory_record import _ensure_memory_write_path
from memory_pipeline.memory_promoter import promote_candidate
from memory_pipeline.session_snapshot import create_session_snapshot
from runtime_hooks.adapters.copilot import lifecycle
from tests.test_prepare_stop_framework_binding import (  # noqa: F401
    consumer_repo, framework_versions, SUBMODULE, _env,
)


FRAMEWORK = Path(__file__).resolve().parents[1]


def hard_link(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError as exc:
        pytest.skip(f"filesystem cannot create hard links: {exc}")


def test_daily_hard_link_is_rejected_before_write(tmp_path, monkeypatch):
    root = tmp_path / "project"
    source = tmp_path / "other.md"
    source.write_text("unchanged", encoding="utf-8")
    target = root / "memory" / "2026-12-07.md"
    hard_link(source, target)
    monkeypatch.setattr(memory_record, "_current_local_date", lambda: "2026-12-07")
    record = memory_record.build_session_derived_record(
        what_changed="fixture", commit="abc1234", session_id="test", memory_binding="bound",
        test_evidence="fixture", next_step="review")
    with pytest.raises(ValueError, match="memory write path is a hard-linked file") as error:
        memory_record.append_session_derived_entry(project_root=root, record=record)
    assert str(error.value).endswith(str(target))
    assert source.read_text(encoding="utf-8") == target.read_text(encoding="utf-8") == "unchanged"


def test_snapshot_hard_link_is_rejected_before_write(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import memory_pipeline.session_snapshot as snapshot

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 7, tzinfo=timezone.utc)

    monkeypatch.setattr(snapshot, "datetime", FixedDatetime)
    root = tmp_path / "project"
    source = tmp_path / "other.json"
    source.write_text("unchanged", encoding="utf-8")
    target = root / "memory/candidates/session_20261207T000000Z.json"
    hard_link(source, target)
    with pytest.raises(ValueError, match="memory write path is a hard-linked file"):
        create_session_snapshot(root / "memory", "task", "summary", "text", "low", "auto", project_root=root)
    assert source.read_text(encoding="utf-8") == target.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("name", [
    "01_active_task.md", "03_knowledge_base.md", "03_decisions.md", "04_review_log.md",
    "04_validation_log.md", "archive/promotion_manifest.json", "candidates/candidate.json",
])
def test_promoter_hard_link_is_rejected_before_any_write(tmp_path, name):
    root = tmp_path / "project"
    memory = root / "memory"
    candidate = memory / "candidates/candidate.json"
    candidate.parent.mkdir(parents=True)
    payload = json.dumps({"task": "task", "captured_at": "now", "risk": "low",
                          "oversight": "review", "summary": "summary"})
    candidate.write_text(payload, encoding="utf-8")
    target = memory / name
    source = tmp_path / "other.md"
    source.write_text(payload if target == candidate else "unchanged", encoding="utf-8")
    if target == candidate:
        candidate.unlink()
    hard_link(source, target)
    before = {p: p.read_bytes() for p in memory.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="memory write path is a hard-linked file"):
        promote_candidate(memory, candidate, "reviewer", project_root=root)
    assert {p: p.read_bytes() for p in memory.rglob("*") if p.is_file()} == before
    assert source.read_bytes() == before[target]


def test_directory_components_and_single_link_file_allow_daily_write(tmp_path, monkeypatch):
    root = tmp_path / "project"
    target = root / "memory" / "2026-12-07.md"
    target.parent.mkdir(parents=True)
    target.write_text("original\n", encoding="utf-8")
    monkeypatch.setattr(memory_record, "_current_local_date", lambda: "2026-12-07")
    record = memory_record.build_session_derived_record(
        what_changed="fixture", commit="abc1234", session_id="test", memory_binding="bound",
        test_evidence="fixture", next_step="review")
    memory_record.append_session_derived_entry(project_root=root, record=record)
    assert target.read_text(encoding="utf-8").startswith("original\n")
    assert "what_changed: fixture" in target.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def clean_git_environment(monkeypatch):
    for key in os.environ:
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key)


def init_repo(path):
    path.mkdir()
    subprocess.run(["git", "init", "--quiet", str(path)], check=True, capture_output=True)
    return path.resolve()


def link_directory(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)


def test_external_session_end_is_unsupported_without_writes(tmp_path, monkeypatch, framework_versions):
    root = init_repo(tmp_path / "upstream")
    other = tmp_path / "other"
    other.mkdir()
    marker = other / "keep.txt"
    marker.write_text("unchanged")
    link_directory(root / "memory", other)
    framework = framework_versions["repo"].resolve()
    monkeypatch.setattr(preparation, "__file__", str(framework / "governance_tools/prepare_closeout_candidate.py"))
    monkeypatch.setattr(lifecycle, "resolve_framework_root", lambda _: framework)
    result = lifecycle.run_lifecycle_event(
        {"session_id": "external", "cwd": str(root), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert result["status"] == "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK"
    assert result["persistence"] == "NOT PERSISTED" and not result["ok"]
    assert "external framework binding not admitted" in result["reason"]
    assert list(other.iterdir()) == [marker] and marker.read_text() == "unchanged"


def test_redirected_memory_blocks_writer_and_snapshot(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        _ensure_memory_write_path(root, root / "memory" / "2026-12-07.md")
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        create_session_snapshot(root / "memory", "task", "summary", "text", "low", "auto")
    assert list(other.iterdir()) == []


def test_pre_resolved_foreign_memory_root_is_blocked(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other_memory = tmp_path / "other" / "memory"
    other_memory.mkdir(parents=True)
    link_directory(root / "memory", other_memory)
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        create_session_snapshot((root / "memory").resolve(), "task", "summary", "text", "low", "auto",
                                project_root=root)
    assert list(other_memory.iterdir()) == []


def test_snapshot_cli_rejects_resolved_foreign_memory(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other_memory = tmp_path / "other" / "memory"
    other_memory.mkdir(parents=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(FRAMEWORK)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "memory_pipeline.session_snapshot", "--memory-root",
         str(other_memory.resolve()), "--task", "task", "--summary", "summary"],
        cwd=root, env=env, text=True, capture_output=True,
    )
    assert result.returncode != 0
    assert "CROSS_WORKTREE_MEMORY_WRITE_BLOCKED" in result.stderr
    assert list(other_memory.iterdir()) == []


def test_promoter_rejects_redirected_memory_before_any_write(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    candidate = root / "candidate.json"
    candidate.write_text('{"task": "task"}', encoding="utf-8")
    before = candidate.read_bytes()
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        promote_candidate(root / "memory", candidate, "reviewer", project_root=root)
    assert list(other.iterdir()) == []
    assert candidate.read_bytes() == before


def test_preflight_git_disables_fsmonitor(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "repo")
    real_run = subprocess.run
    commands = []

    def record_run(command, **kwargs):
        commands.append(command)
        return real_run(command, **kwargs)

    monkeypatch.setattr(preparation.subprocess, "run", record_run)
    assert preparation._git(root, "status", "--porcelain=v1") == ""
    command = commands[0]
    index = command.index("core.fsmonitor=false")
    assert command[index - 1] == "-c"
    assert index < command.index("status")
    assert "--no-optional-locks" in command


def test_preflight_classifies_self_external_and_error_read_only(tmp_path, monkeypatch, framework_versions):
    root = init_repo(tmp_path / "external")
    before = set(root.iterdir())
    framework = framework_versions["repo"].resolve()
    monkeypatch.setattr(preparation, "__file__", str(framework / "governance_tools/prepare_closeout_candidate.py"))
    self_result = preparation.preflight_r2_consumer_capability(framework, framework)
    assert self_result["status"] == "R2_SUPPORTED", self_result
    assert preparation.preflight_r2_consumer_capability(root, framework)["status"] == "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK"
    assert preparation.preflight_r2_consumer_capability(root / "missing", framework)["status"] == "R2_PREFLIGHT_ERROR"
    assert set(root.iterdir()) == before


def test_preflight_error_does_not_dispatch_session_end(tmp_path, monkeypatch, framework_versions):
    root = init_repo(tmp_path / "consumer")
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    framework = framework_versions["repo"].resolve()
    monkeypatch.setattr(lifecycle, "resolve_framework_root", lambda _: framework)
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": "R2_PREFLIGHT_ERROR", "reason": "validation unavailable"})
    before = set(root.iterdir())
    result = lifecycle.run_lifecycle_event(
        {"session_id": "error", "cwd": str(root), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert not result["ok"] and result["status"] == "R2_PREFLIGHT_ERROR"
    assert result["persistence"] == "NOT PERSISTED"
    assert set(root.iterdir()) == before
    assert list(other.iterdir()) == []


@pytest.mark.parametrize("capability", ["R2_SUPPORTED", "R2_PREFLIGHT_ERROR"])
def test_local_memory_legacy_session_end_ignores_r2_capability(tmp_path, monkeypatch, capability):
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": capability, "reason": "test"})
    calls = []
    monkeypatch.setattr(lifecycle, "_run_session_end",
                        lambda *a, **kw: calls.append((a, kw)) or {"ok": True})
    result = lifecycle.run_lifecycle_event(
        {"session_id": "legacy", "cwd": str(tmp_path), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert result["status"] == "session_end_invoked" and result["ok"]
    assert len(calls) == 1


def test_redirected_memory_blocks_even_supported_legacy_fallback(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": "R2_SUPPORTED"})
    monkeypatch.setattr(lifecycle, "_run_session_end",
                        lambda *_a, **_kw: pytest.fail("redirected memory must not be written"))
    result = lifecycle.run_lifecycle_event(
        {"session_id": "redirected", "cwd": str(root), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert result["status"] == "R2_UNSUPPORTED_REDIRECTED_MEMORY"
    assert not result["ok"] and result["persistence"] == "NOT PERSISTED"
    assert list(other.iterdir()) == []


def test_pinned_consumer_preflight_and_missing_candidate_session_end(consumer_repo):
    root = consumer_repo
    framework = root / SUBMODULE
    code = (
        "import json,sys; from pathlib import Path; "
        "from governance_tools.prepare_closeout_candidate import preflight_r2_consumer_capability; "
        "from runtime_hooks.adapters.copilot.lifecycle import run_lifecycle_event; "
        "root=Path(sys.argv[1]); fw=Path(sys.argv[2]); "
        "print(json.dumps(preflight_r2_consumer_capability(root,fw))); "
        "print(json.dumps(run_lifecycle_event({'session_id':'missing-candidate',"
        "'cwd':str(root),'hook_event_name':'sessionEnd'},event_type='session_end',surface='copilot')))"
    )
    env = _env()
    env["PYTHONPATH"] = str(framework)
    env["AI_GOVERNANCE_FRAMEWORK_ROOT"] = str(framework)
    result = subprocess.run([sys.executable, "-B", "-c", code, str(root), str(framework)],
                            cwd=root, env=env, text=True, encoding="utf-8", capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    preflight, end = (json.loads(line) for line in result.stdout.splitlines())
    assert preflight["status"] == "R2_SUPPORTED"
    assert end["status"] == "session_end_invoked" and not end["ok"]
    assert any("FAIL_CLOSED_CLOSEOUT_MISSING" in p.read_text(encoding="utf-8")
               for p in (root / "memory").glob("????-??-??.md"))


def test_older_framework_without_preflight_preserves_closeout(consumer_repo):
    root = consumer_repo
    framework = root / SUBMODULE
    code = (
        "import json,sys; from pathlib import Path; "
        "from governance_tools import prepare_closeout_candidate as p; "
        "del p.preflight_r2_consumer_capability; "
        "from runtime_hooks.adapters.copilot.lifecycle import run_lifecycle_event; "
        "root=Path(sys.argv[1]); "
        "print(json.dumps(run_lifecycle_event({'session_id':'missing-candidate',"
        "'cwd':str(root),'hook_event_name':'sessionEnd'},event_type='session_end',surface='copilot')))"
    )
    env = _env()
    env["PYTHONPATH"] = str(framework)
    env["AI_GOVERNANCE_FRAMEWORK_ROOT"] = str(framework)
    result = subprocess.run([sys.executable, "-B", "-c", code, str(root)],
                            cwd=root, env=env, text=True, encoding="utf-8", capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    end = json.loads(result.stdout)
    assert end["status"] == "session_end_invoked" and not end["ok"]
    assert any("FAIL_CLOSED_CLOSEOUT_MISSING" in p.read_text(encoding="utf-8")
               for p in (root / "memory").glob("????-??-??.md"))


def test_snapshot_direct_script_in_isolated_mode(tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(FRAMEWORK / "memory_pipeline/session_snapshot.py"),
         "--memory-root", "memory", "--task", "t", "--summary", "s"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "candidate"


@pytest.mark.parametrize("module,method,target", [
    ("linear", "active", "01_active_task.md"),
    ("linear", "log", "03_knowledge_base.md"),
    ("notion", "active", "01_active_task.md"),
    ("notion", "log", "03_knowledge_base.md"),
])
def test_integrator_writes_reject_hard_links(tmp_path, module, method, target):
    from governance_tools.linear_integrator import LinearIntegrator
    from governance_tools.notion_integrator import NotionIntegrator
    root = tmp_path / "project"
    source = tmp_path / "other.md"
    source.write_bytes(b"- [ ] task\n")
    path = root / "memory" / target
    hard_link(source, path)
    integrator = (LinearIntegrator if module == "linear" else NotionIntegrator)(root / "memory", None)
    with pytest.raises(ValueError, match="memory write path is a hard-linked file"):
        if method == "log":
            integrator._log_sync_event("task", "ID", "url")
        elif module == "linear":
            integrator.update_active_task_with_linear_ids({"task": "ID"})
        else:
            integrator.update_active_task_with_notion_ids({"task": "ID"})
    assert source.read_bytes() == path.read_bytes() == b"- [ ] task\n"


@pytest.mark.parametrize("target", ["01_active_task.md", "04_review_log.md", "history", "temp", "relation"])
def test_projection_and_relation_reject_hard_links(tmp_path, target):
    root = tmp_path / "project"
    memory = root / "memory"
    record = memory_record.build_session_derived_record(
        what_changed="fixture", commit="abc1234", session_id="test", memory_binding="bound",
        test_evidence="fixture", next_step="review")
    active = memory / "01_active_task.md"
    if target in ("history", "temp"):
        memory_record.append_projection_with_outcome(project_root=root, record=record,
            surface=memory_record.SURFACE_ACTIVE_TASK_SUMMARY, active_task_summary="previous")
    paths = {"01_active_task.md": active, "04_review_log.md": memory / "04_review_log.md",
             "history": root / memory_record.ACTIVE_TASK_PROJECTION_HISTORY,
             "temp": active.with_name(f"{active.name}.converge-{os.getpid()}.tmp"), "relation": active}
    path = paths[target]
    source = tmp_path / "other.md"
    source.write_bytes(b"unchanged\n")
    hard_link(source, path)
    before_active = active.read_bytes() if active.exists() else None
    successor = {**record, "next_step": "different"}
    successor.pop("record_identity", None)
    with pytest.raises(ValueError, match="memory write path is a hard-linked file"):
        if target == "relation":
            memory_record.append_active_task_supersession_relation_with_outcome(
                project_root=root, predecessor_record_identity="a" * 64,
                predecessor_projection_sha256="b" * 64, successor_record_identity="c" * 64,
                successor_projection_sha256="d" * 64)
        else:
            memory_record.append_projection_with_outcome(project_root=root, record=successor,
                surface=memory_record.SURFACE_REVIEW_LOG if target == "04_review_log.md" else memory_record.SURFACE_ACTIVE_TASK_SUMMARY,
                active_task_summary="next", converge=True)
    assert source.read_bytes() == path.read_bytes() == b"unchanged\n"
    if before_active is not None:
        assert active.read_bytes() == before_active


def test_promoter_direct_script_in_isolated_mode(tmp_path):
    candidate = tmp_path / "memory/candidates/candidate.json"
    candidate.parent.mkdir(parents=True)
    candidate.write_text(json.dumps({"task": "task", "captured_at": "now", "risk": "low",
                                     "oversight": "review", "summary": "summary"}), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(FRAMEWORK / "memory_pipeline/memory_promoter.py"),
         "--memory-root", "memory", "--candidate-file", str(candidate), "--approved-by", "reviewer"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "promoted"
