"""Antigravity has no event that can release a prepared closeout, so it must never take the closeout lock."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

from tests.test_prepare_closeout_candidate import (  # noqa: F401 - fixtures
    FRAMEWORK, SUBMODULE, _isolate_inherited_git_env, consumer, environment, framework_source, invoke, owner,
    runtime_bytes, script, start,
)

AGY = "agy-conversation-1"
HANDOFF = f"handoff --agent antigravity --session-id {AGY}"


def start_antigravity(root, sid=AGY):
    result = script(root,
        "from pathlib import Path; from runtime_hooks.core._bound_session_start import establish_bound_session; "
        "establish_bound_session(sys.argv[3], Path(sys.argv[2]), sys.argv[2], provider='antigravity', "
        "lock_name='.antigravity-start.lock')", root, sid)
    assert result.returncode == 0, result.stderr


def test_antigravity_preparation_is_refused_without_writes_and_names_the_handoff(consumer):
    start_antigravity(consumer)
    before = runtime_bytes(consumer)
    result = invoke(consumer, sid=AGY)
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["status"] == "REJECTED", report
    assert "Antigravity" in report["error"] and HANDOFF in report["error"], report
    assert runtime_bytes(consumer) == before
    assert not (consumer / "artifacts/runtime/shared-closeout").exists()


@pytest.mark.parametrize("folder", ["plain", "with space"])
def test_the_printed_handoff_command_runs_as_printed_from_the_project(consumer, tmp_path, folder):
    root = tmp_path / "printed" / folder
    shutil.copytree(consumer, root)
    start_antigravity(root)
    (root / "PLAN.md").write_text("# Plan\n", encoding="utf-8")
    (root / "memory").mkdir()
    (root / "memory/01_active_task.md").write_text("# Active Task\n", encoding="utf-8")
    error = json.loads(invoke(root, sid=AGY).stdout)["error"]
    command = error[error.index("python "):]
    assert command.endswith(HANDOFF), error
    # Backslashes are eaten by a POSIX shell; quoting must survive both shells.
    assert "\\" not in command and root.as_posix() in shlex.split(command), command
    # The fixture's framework is a subset; a real checkout has the tool the command names.
    for folder_name in ("governance_tools", "runtime_hooks"):
        shutil.copytree(FRAMEWORK / folder_name, root / SUBMODULE / folder_name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    shell = ["powershell", "-NoProfile", "-Command"] if os.name == "nt" else ["sh", "-c"]
    done = subprocess.run([*shell, command], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60, env=environment())
    assert done.returncode == 0, done.stdout + done.stderr
    assert "manual_handoff" in done.stdout and "NOT_PERSISTED" in done.stdout, done.stdout


def test_a_later_session_on_another_platform_can_still_prepare(consumer):
    """The reported defect: the abandoned lock refused every later session with OWNER_CONFLICT."""
    start_antigravity(consumer)
    invoke(consumer, sid=AGY)
    start(consumer, "session-B")
    result = invoke(consumer, sid="session-B")
    assert result.returncode == 0, result.stdout
    assert owner(consumer)["session_id"] == "session-B" and owner(consumer)["state"] == "OWNED"


def test_antigravity_refusal_leaves_another_sessions_lock_untouched(consumer):
    assert invoke(consumer).returncode == 0
    start_antigravity(consumer)
    before = runtime_bytes(consumer)
    report = json.loads(invoke(consumer, sid=AGY).stdout)
    assert report["status"] == "REJECTED" and HANDOFF in report["error"], report
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("name", ["governance/agent-contract-template.md",
                                  "governance/copilot-instructions-template.md"])
def test_closeout_guidance_tells_antigravity_not_to_prepare(name):
    text = (FRAMEWORK / name).read_text(encoding="utf-8")
    section = text.split("## Formal Closeout on Request (MANDATORY)", 1)[1].split("\n## ", 1)[0]
    bullets = [line for line in section.splitlines() if line.startswith("- **Antigravity")]
    assert len(bullets) == 1
    for term in ("do not prepare", "print-manual --agent antigravity", "NOT_PERSISTED"):
        assert term in bullets[0], term


@pytest.mark.parametrize("name", [".agents/skills/wrap-up/SKILL.md", ".claude/skills/wrap-up/SKILL.md"])
def test_wrap_up_skill_tells_antigravity_not_to_prepare(name):
    text = Path(FRAMEWORK / name).read_text(encoding="utf-8")
    assert "print-manual --agent antigravity" in text
