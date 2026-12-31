"""After a compaction, tools other than the recovery reads are refused.

Observed 2026-12-24 (#342): the recovery reminder was delivered, yet twice the
session acted before the rules had been read, once in the same batch as the
reads. Expected behaviour: governance/SYSTEM_PROMPT.md 2.2.1. Payload shapes:
https://code.claude.com/docs/en/hooks (PreToolUse, PostToolBatch).
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from governance_tools.manage_agent_closeout import ClaudeAdapter
from runtime_hooks.adapters.claude_code import compact_recovery_guard

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = ROOT / "runtime_hooks/adapters/claude_code"
LIFECYCLE = ADAPTERS / "session_lifecycle.py"
GUARD = ADAPTERS / "compact_recovery_guard.py"
SID = "aaaaaaaa-0000-4000-8000-000000000001"
OTHER = "bbbbbbbb-0000-4000-8000-000000000002"
CLAUDE_LOG = "C:/Users/someone/.claude/projects/x/session.jsonl"
PROMPT = "# SYSTEM_PROMPT\nintro\n### 2.2.1 Context Reset / Compaction Recovery\nreload\n"
FILES = {"governance/SYSTEM_PROMPT.md": PROMPT, "PLAN.md": "# PLAN\nboundary\n",
         "memory/01_active_task.md": "# Active Task\nstate\n"}


def make_repo(path: Path, files=FILES) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    return path.resolve()


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "governed repo")


def hook(script, args, payload, cwd):
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return subprocess.run([sys.executable, "-B", str(script), *args], input=data,
                          cwd=cwd, capture_output=True, timeout=60)


def start(root, source="compact", cwd=None, sid=SID, log=CLAUDE_LOG):
    proc = hook(LIFECYCLE, ["--event", "session_start", "--project-root", str(root)],
                {"hook_event_name": "SessionStart", "source": source, "session_id": sid,
                 "cwd": str(cwd or root), "transcript_path": log}, root)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


def guard(root, payload, sid=SID, cwd=None):
    proc = hook(GUARD, ["--project-root", str(root)],
                {"session_id": sid, "cwd": str(cwd or root), "transcript_path": CLAUDE_LOG, **payload}, root)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def refusal(root, tool, tool_input=None, sid=SID, **extra):
    """The refusal reason, or None when the call goes on to the normal permission flow."""
    out = guard(root, {"hook_event_name": "PreToolUse", "tool_name": tool,
                       "tool_input": tool_input or {}, "tool_use_id": "t", **extra}, sid)
    if not out:
        return None
    decision = out["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    # "allow" would skip the permission prompt; the guard may only refuse.
    assert decision["permissionDecision"] == "deny"
    return decision["permissionDecisionReason"]


def read_call(path, text=None, **tool_input):
    if text is None:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        text = "\n".join(f"{n}\t{line}" for n, line in enumerate(lines, 1))
    return {"tool_name": "Read", "tool_input": {"file_path": str(path), **tool_input},
            "tool_use_id": "r", "tool_response": text}


def finish_batch(root, *calls, sid=SID, **extra):
    return guard(root, {"hook_event_name": "PostToolBatch", "tool_calls": list(calls), **extra}, sid)


def post_read_payload(root, name, content=None):
    path = root / name
    if content is None:
        content = FILES[name]
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": str(path)},
        "tool_response": {"type": "text", "file": {
            "filePath": str(path), "content": content, "startLine": 1,
            "numLines": len(content.splitlines()), "totalLines": len(FILES[name].splitlines()),
        }},
    }


def test_post_tool_use_releases_only_completed_recovery_reads(armed):
    prompt, plan, active_task = FILES
    execute = {"command": "echo hi"}
    for name in FILES:
        assert name in refusal(armed, "Edit")
        assert name in refusal(armed, "Bash", execute)
    state = compact_recovery_guard.state_path(armed, SID)
    assert state.with_suffix(".lock").is_file()
    assert refusal(armed, "Read", {"file_path": str(armed / prompt)}) is None
    guard(armed, post_read_payload(armed, prompt, "# SYSTEM_PROMPT\nintro\n"))
    assert prompt in refusal(armed, "Edit")

    guard(armed, post_read_payload(armed, prompt))
    reason = refusal(armed, "Edit")
    assert prompt not in reason and plan in reason and active_task in reason

    call = post_read_payload(armed, plan)
    call["tool_response"]["file"]["filePath"] = str(armed / active_task)
    guard(armed, call)
    assert plan in refusal(armed, "Edit")

    guard(armed, post_read_payload(armed, plan))
    reason = refusal(armed, "Bash", execute)
    assert plan not in reason and active_task in reason
    guard(armed, post_read_payload(armed, active_task))
    assert not state.exists()
    assert state.with_suffix(".lock").is_file()
    assert refusal(armed, "Edit") is None
    assert refusal(armed, "Bash", execute) is None


def test_pre_tool_use_denies_when_recovery_lock_times_out(armed):
    lock = compact_recovery_guard.state_path(armed, SID).with_suffix(".lock")
    with lock.open("a+b", buffering=0) as stream:
        compact_recovery_guard.lock_state(stream)
        assert "lock" in refusal(armed, "Edit").lower()
        assert refusal(armed, "Read") is None
    assert "PLAN.md" in refusal(armed, "Edit")


def run_pre_tool_use(root, monkeypatch, capsys):
    payload = {"hook_event_name": "PreToolUse", "session_id": SID,
               "transcript_path": CLAUDE_LOG, "tool_name": "Edit"}
    monkeypatch.setattr(sys, "argv", [str(GUARD), "--project-root", str(root)])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(json.dumps(payload).encode())))
    assert compact_recovery_guard.main() is None
    return json.loads(capsys.readouterr().out)["hookSpecificOutput"]


@pytest.mark.parametrize("is_armed", [True, False])
def test_pre_tool_use_denies_redirected_recovery_lock(repo, monkeypatch, capsys, is_armed):
    if is_armed:
        start(repo)
    lock = compact_recovery_guard.state_path(repo, SID).with_suffix(".lock")
    resolve = Path.resolve

    def resolve_lock(path, *args, **kwargs):
        if path == lock:
            return lock.with_name("redirected.lock")
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_lock)
    decision = run_pre_tool_use(repo, monkeypatch, capsys)
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert "redirected" in decision["permissionDecisionReason"].lower()


@pytest.mark.parametrize("error", [OSError, ValueError, RuntimeError, TimeoutError])
def test_pre_tool_use_denies_when_recovery_lock_cannot_open(armed, monkeypatch, capsys, error):
    lock = compact_recovery_guard.state_path(armed, SID).with_suffix(".lock")
    open_path = Path.open

    def refuse_lock_open(path, *args, **kwargs):
        if path == lock:
            raise error("lock unavailable")
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse_lock_open)
    decision = run_pre_tool_use(armed, monkeypatch, capsys)
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert "lock" in decision["permissionDecisionReason"].lower()


def test_overlapping_post_tool_use_hooks_keep_all_completed_reads(armed):
    with ThreadPoolExecutor(max_workers=len(FILES)) as pool:
        pending = [pool.submit(guard, armed, post_read_payload(armed, name)) for name in FILES]
        for result in pending:
            assert result.result() == {}
    assert refusal(armed, "Edit") is None


def recover(root, base=None):
    finish_batch(root, *(read_call((base or root) / name) for name in FILES if ((base or root) / name).exists()))


@pytest.fixture
def armed(repo):
    start(repo, "startup")
    text = start(repo)
    assert "[Context Recovery Required]" in text
    return repo


@pytest.mark.parametrize("source", ["startup", "clear"])
def test_other_starts_refuse_nothing(repo, source):
    start(repo, source)
    assert refusal(repo, "Edit") is None and refusal(repo, "Bash", {"command": "ls"}) is None


@pytest.mark.parametrize("tool,tool_input", [
    ("Edit", {"file_path": "x"}), ("Write", {"file_path": "x"}), ("NotebookEdit", {}), ("Agent", {}),
    ("Workflow", {}), ("PowerShell", {"command": "git status"}), ("Bash", {"command": "echo hi"}),
    ("mcp__ccd_turn__update_plan", {}), ("SomeFutureTool", {}),
])
def test_actions_are_refused_until_the_rules_are_read(armed, tool, tool_input):
    reason = refusal(armed, tool, tool_input)
    for name in FILES:
        assert name in reason
    recover(armed)
    assert refusal(armed, tool, tool_input) is None


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "ToolSearch"])
def test_lookups_stay_available_during_recovery(armed, tool):
    assert refusal(armed, tool) is None


@pytest.mark.parametrize("command", [
    "git status", "git status --short --branch", "git rev-parse HEAD", "git rev-parse --show-toplevel",
    "git branch --show-current", "git worktree list", "git log --oneline -5",
    'git -C "E:/some repo/wt" status --short',
])
def test_worktree_can_be_verified_during_recovery(armed, command):
    assert refusal(armed, "Bash", {"command": command}) is None


@pytest.mark.parametrize("command", [
    "git status; rm -rf x", "git status && touch x", "git status | tee x", "git status > x", "git status\ntouch x",
    "git status $(touch x)", "git status `touch x`", "git status & touch x", "git branch -D main", "git branch new",
    "git log --output=x", "git -c core.fsmonitor=evil status", "git worktree add x", "git commit -m x", "git push",
    'git -C "$(touch x)" status', "GIT_DIR=x git status", "",
])
def test_shell_tricks_are_refused_during_recovery(armed, command):
    assert refusal(armed, "Bash", {"command": command})


def test_background_lookup_is_not_a_way_around(armed):
    assert refusal(armed, "Bash", {"command": "git push", "run_in_background": True})


def test_action_in_the_same_batch_as_the_reads_is_refused(armed):
    """The reads may have finished, but the model has not seen them yet."""
    for name in FILES:
        assert refusal(armed, "Read", {"file_path": str(armed / name)}) is None
        guard(armed, {"hook_event_name": "PostToolUse", "tool_name": "Read", "tool_use_id": "r",
                      "tool_input": {"file_path": str(armed / name)}, "tool_response": {"type": "text"}})
    assert refusal(armed, "Edit")
    recover(armed)
    assert refusal(armed, "Edit") is None


def test_reads_may_be_spread_over_batches_and_only_the_rest_is_named(armed):
    finish_batch(armed, read_call(armed / "governance/SYSTEM_PROMPT.md"))
    reason = refusal(armed, "Edit")
    assert "PLAN.md" in reason and "memory/01_active_task.md" in reason
    assert "governance/SYSTEM_PROMPT.md" not in reason
    finish_batch(armed, read_call(armed / "PLAN.md"), read_call(armed / "memory/01_active_task.md"))
    assert refusal(armed, "Edit") is None


@pytest.mark.parametrize("response", [
    "<tool_use_error>File does not exist.</tool_use_error>", "", None, [], "1\t# SYSTEM_PROMPT\n2\tintro",
    "File content exceeds the limit. Search for ### 2.2.1 instead.\n### 2.2.1 Context Reset"])
def test_a_failed_or_partial_read_of_the_rules_does_not_count(armed, response):
    call = read_call(armed / "governance/SYSTEM_PROMPT.md", text="")
    call["tool_response"] = response
    finish_batch(armed, call, read_call(armed / "PLAN.md"), read_call(armed / "memory/01_active_task.md"))
    reason = refusal(armed, "Edit")
    assert "governance/SYSTEM_PROMPT.md" in reason and "PLAN.md" not in reason


@pytest.mark.parametrize("name", ["PLAN.md", "memory/01_active_task.md"])
@pytest.mark.parametrize("text", [
    "<tool_use_error>refused</tool_use_error>",
    # As seen in real transcripts: errors and warnings may come without that tag.
    "File does not exist. Note: your current working directory is E:/x",
    "<system-reminder>Warning: the file exists but is shorter than the provided offset (900). The file has 3 lines."
    "</system-reminder>"])
def test_a_failed_read_of_the_other_files_does_not_count(armed, name, text):
    calls = [read_call(armed / n) for n in FILES if n != name]
    finish_batch(armed, *calls, read_call(armed / name, text=text))
    assert name in refusal(armed, "Edit")


def test_an_empty_file_is_not_required(tmp_path):
    repo = make_repo(tmp_path / "empty memory", {**FILES, "memory/01_active_task.md": ""})
    start(repo, "startup")
    start(repo)
    reason = refusal(repo, "Edit")
    assert "PLAN.md" in reason and "memory/01_active_task.md" not in reason
    finish_batch(repo, read_call(repo / "PLAN.md"), read_call(repo / "governance/SYSTEM_PROMPT.md"))
    assert refusal(repo, "Edit") is None


def test_content_blocks_are_accepted_as_a_read(armed):
    calls = [read_call(armed / n) for n in FILES]
    for call in calls:
        call["tool_response"] = [{"type": "text", "text": call["tool_response"]}]
    finish_batch(armed, *calls)
    assert refusal(armed, "Edit") is None


def test_files_with_the_same_name_elsewhere_do_not_count(armed, tmp_path):
    recover(armed, make_repo(tmp_path / "unrelated"))
    reason = refusal(armed, "Edit")
    for name in FILES:
        assert name in reason


def test_a_later_compaction_requires_the_reads_again(armed):
    recover(armed)
    assert refusal(armed, "Edit") is None
    start(armed)
    assert refusal(armed, "Edit")


def test_compaction_in_another_worktree_is_guarded_and_can_recover_there(repo, tmp_path):
    start(repo, "startup")
    other = make_repo(tmp_path / "other worktree")
    (other / "src").mkdir()
    assert "[Context Recovery Required]" in start(repo, cwd=other / "src")
    assert refusal(repo, "Edit")
    recover(repo, other)
    assert refusal(repo, "Edit") is None


def test_running_subagents_are_neither_stopped_nor_counted(armed):
    assert refusal(armed, "Edit", agent_id="sub") is None
    finish_batch(armed, *(read_call(armed / n) for n in FILES), agent_id="sub")
    assert refusal(armed, "Edit")


def test_other_sessions_are_unaffected(armed):
    assert refusal(armed, "Edit", sid=OTHER) is None
    finish_batch(armed, *(read_call(armed / n) for n in FILES), sid=OTHER)
    assert refusal(armed, "Edit")


def test_damaged_state_keeps_refusing_and_reading_repairs_it(armed):
    states = [p for p in (armed / "artifacts/runtime/compact-recovery").rglob("*") if p.is_file()]
    assert len(states) == 1
    states[0].write_bytes(b"{broken")
    assert refusal(armed, "Edit")
    recover(armed)
    assert refusal(armed, "Edit") is None


def test_repo_without_plan_or_memory_needs_only_the_framework_rules(tmp_path):
    repo = make_repo(tmp_path / "small", {"README.md": "x\n"})
    start(repo, "startup")
    start(repo)
    reason = refusal(repo, "Edit")
    assert "SYSTEM_PROMPT.md" in reason and "PLAN.md" not in reason
    finish_batch(repo, read_call(ROOT / "governance/SYSTEM_PROMPT.md"))
    assert refusal(repo, "Edit") is None


def test_other_hosts_that_run_claude_hooks_are_not_blocked(repo):
    """Copilot also runs .claude hooks, with other tool names and no PostToolBatch."""
    log = "C:/Users/someone/.copilot/session-state/x/events.jsonl"
    start(repo, "startup", log=log)
    start(repo, log=log)
    assert refusal(repo, "edit") is None


@pytest.mark.parametrize("payload", [b"", b"[]", b"{", b'{"hook_event_name": "PreToolUse"}',
                                     b'{"hook_event_name": "PreToolUse", "session_id": "../../x"}'])
def test_unusable_input_never_blocks_or_writes(repo, payload):
    before = sorted(p for p in repo.rglob("*") if ".git" not in p.parts)
    proc = hook(GUARD, ["--project-root", str(repo)], payload, repo)
    assert proc.returncode != 2 and not proc.stdout.strip()
    assert sorted(p for p in repo.rglob("*") if ".git" not in p.parts) == before


# Installation

@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return ClaudeAdapter()


def settings(repo):
    return json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))


def guard_hooks(data, event):
    return [(g, h) for g in data.get("hooks", {}).get(event, []) for h in g["hooks"]
            if "compact_recovery_guard.py" in json.dumps(h)]


def test_install_adds_one_guard_per_event_and_keeps_user_hooks(adapter, repo):
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [mine]}}))
    assert adapter.install(repo, ROOT)["status"] == "installed"
    assert adapter.install(repo, ROOT)["status"] == "already_installed"
    data = settings(repo)
    assert mine in data["hooks"]["PreToolUse"]
    for event in ("PreToolUse", "PostToolBatch"):
        ((group, entry),) = guard_hooks(data, event)
        assert group.get("matcher") in (None, "", "*") and not entry.get("async")
        assert 0 < entry["timeout"] <= 10
    assert adapter.verify(repo, ROOT)["installed"]
    assert adapter.uninstall(repo)["status"] == "uninstalled"
    assert settings(repo)["hooks"] == {"PreToolUse": [mine]}


def test_the_installed_command_really_refuses_and_recovers(adapter, armed):
    adapter.install(armed, ROOT)
    data = settings(armed)

    def fire(event, payload):
        ((_, entry),) = guard_hooks(data, event)
        command = shlex.split(entry["command"])
        assert "args" not in entry
        assert command[0] == "python"
        proc = subprocess.run([sys.executable, *command[1:]], cwd=armed, capture_output=True, timeout=60,
                              input=json.dumps({"hook_event_name": event, "session_id": SID, "cwd": str(armed),
                                                "transcript_path": CLAUDE_LOG, **payload}).encode())
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    edit = {"tool_name": "Edit", "tool_input": {}, "tool_use_id": "t"}
    assert b"deny" in fire("PreToolUse", edit)
    fire("PostToolBatch", {"tool_calls": [read_call(armed / n) for n in FILES]})
    assert not fire("PreToolUse", edit).strip()


def test_legacy_args_binding_is_stale_and_replaced(adapter, repo):
    assert adapter.install(repo, ROOT)["status"] == "installed"
    data = settings(repo)
    for event in ("PreToolUse", "PostToolBatch"):
        ((_, entry),) = guard_hooks(data, event)
        entry["command"] = "python"
        entry["args"] = ["-I", "-S", (ROOT / adapter.RECOVERY_SCRIPT).as_posix(),
                         "--project-root", repo.resolve().as_posix()]
    (repo / ".claude/settings.json").write_text(json.dumps(data), encoding="utf-8")

    assert adapter.verify(repo, ROOT)["binding_state"] == "STALE_OR_WRONG_BINDING"
    assert adapter.install(repo, ROOT)["status"] == "installed"
    assert adapter.verify(repo, ROOT)["installed"]
    for event in ("PreToolUse", "PostToolBatch"):
        ((_, entry),) = guard_hooks(settings(repo), event)
        assert "args" not in entry
        assert shlex.split(entry["command"])[:3] == ["python", "-I", "-S"]


def test_an_older_install_is_reported_and_upgraded_in_place(adapter, repo):
    adapter.install(repo, ROOT)
    data = settings(repo)
    for event in ("PreToolUse", "PostToolBatch"):
        del data["hooks"][event]
    (repo / ".claude/settings.json").write_text(json.dumps(data))
    before = adapter.verify(repo, ROOT)
    assert before["installed"] is False and before["binding_state"] == "STALE_OR_WRONG_BINDING"
    assert adapter.install(repo, ROOT)["status"] == "installed"
    data = settings(repo)
    for event in ("SessionStart", "SessionEnd", "PreToolUse", "PostToolBatch"):
        assert len([h for g in data["hooks"][event] for h in g["hooks"]]) == 1
    assert adapter.verify(repo, ROOT)["installed"]


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolBatch"])
def test_a_guard_that_runs_in_the_background_is_not_reported_as_installed(adapter, repo, event):
    adapter.install(repo, ROOT)
    data = settings(repo)
    ((_, entry),) = guard_hooks(data, event)
    entry["asyncRewake"] = True  # Claude Code would no longer wait for the decision
    (repo / ".claude/settings.json").write_text(json.dumps(data))
    assert adapter.verify(repo, ROOT)["installed"] is False


def test_a_linked_file_counts_under_its_real_path_too(tmp_path):
    repo = make_repo(tmp_path / "linked")
    real = tmp_path / "shared plan.md"
    real.write_text("# PLAN\n", encoding="utf-8")
    (repo / "PLAN.md").unlink()
    try:
        (repo / "PLAN.md").symlink_to(real)
    except OSError:
        pytest.skip("symbolic links are not available")
    start(repo, "startup")
    start(repo)
    finish_batch(repo, read_call(real), *(read_call(repo / n) for n in FILES if n != "PLAN.md"))
    assert refusal(repo, "Edit") is None


def test_local_rules_without_the_recovery_section_do_not_lock_the_session(tmp_path):
    """An older or own SYSTEM_PROMPT.md cannot show the heading; the framework copy can."""
    repo = make_repo(tmp_path / "old rules", {**FILES, "governance/SYSTEM_PROMPT.md": "# SYSTEM_PROMPT\nold\n"})
    start(repo, "startup")
    start(repo)
    finish_batch(repo, *(read_call(repo / n) for n in FILES))
    reason = refusal(repo, "Edit")
    assert (ROOT / "governance/SYSTEM_PROMPT.md").as_posix() in reason  # tells which file to read
    finish_batch(repo, read_call(ROOT / "governance/SYSTEM_PROMPT.md"))
    assert refusal(repo, "Edit") is None


def test_the_refusal_names_the_framework_rules_when_the_project_has_none(tmp_path):
    repo = make_repo(tmp_path / "no rules", {"PLAN.md": "# PLAN\n"})
    start(repo, "startup")
    start(repo)
    assert (ROOT / "governance/SYSTEM_PROMPT.md").as_posix() in refusal(repo, "Edit")


def test_a_required_file_that_disappears_does_not_lock_the_session(armed):
    finish_batch(armed, *(read_call(armed / n) for n in FILES if n != "PLAN.md"))
    assert "PLAN.md" in refusal(armed, "Edit")
    (armed / "PLAN.md").unlink()  # for example removed before the session was resumed
    assert refusal(armed, "Edit") is None


def test_rules_that_disappear_are_replaced_by_the_framework_copy(armed):
    (armed / "governance/SYSTEM_PROMPT.md").unlink()
    finish_batch(armed, *(read_call(armed / n) for n in FILES if n != "governance/SYSTEM_PROMPT.md"))
    assert (ROOT / "governance/SYSTEM_PROMPT.md").as_posix() in refusal(armed, "Edit")
    finish_batch(armed, read_call(ROOT / "governance/SYSTEM_PROMPT.md"))
    assert refusal(armed, "Edit") is None


def test_a_remaining_file_is_still_required_when_another_disappears(armed):
    (armed / "PLAN.md").unlink()
    reason = refusal(armed, "Edit")
    assert "memory/01_active_task.md" in reason and "PLAN.md" not in reason


@pytest.mark.parametrize("name,text", [("PLAN.md", ""), ("memory/01_active_task.md", ""),
                                       ("governance/SYSTEM_PROMPT.md", "# SYSTEM_PROMPT\nold\n")])
def test_a_required_file_that_can_no_longer_satisfy_the_guard_does_not_lock(armed, name, text):
    (armed / name).write_text(text, encoding="utf-8")
    finish_batch(armed, *(read_call(armed / n) for n in FILES if n != name))
    if name == "governance/SYSTEM_PROMPT.md":
        assert (ROOT / name).as_posix() in refusal(armed, "Edit")
        finish_batch(armed, read_call(ROOT / name))
    assert refusal(armed, "Edit") is None


def test_a_file_that_vanishes_during_the_check_is_not_an_error():
    """An exception here would end the hook, and Claude Code would let the call through."""
    from runtime_hooks.adapters.claude_code import compact_recovery_guard as module

    class Vanishing:
        def is_file(self):
            return True

        def stat(self):
            raise FileNotFoundError("gone")

        def read_text(self, **_):
            raise FileNotFoundError("gone")

    for name in FILES:
        assert module.eligible(Vanishing(), name) is False
