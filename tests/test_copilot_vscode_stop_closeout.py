"""VS Code Copilot Stop is an execution point for an already prepared closeout (ruling 2026-11-11).

Stop fires at the end of every agent turn. It never prepares a candidate, never releases
ownership on its own and never infers session end. Only when this VS Code session is the R2
owner of a prepared candidate does it run the protected closeout entry, which first checks
the VS Code root-bound identity and that the transcript is the Copilot runtime's own record
of this session in this consumer. Anything else refuses with no state change.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import copilot_session_state as state
from governance_tools import shared_closeout_ownership as own
from runtime_hooks.adapters.copilot.lifecycle import run_lifecycle_event
from tests.test_shared_closeout_ownership import owner, prepare, repo  # noqa: F401 - fixture
from tests.test_prepare_closeout_candidate import COPILOT_GIT_ENV, INPUT
from tests.test_prepare_stop_framework_binding import (  # noqa: F401 - fixtures
    SUBMODULE, _env, consumer_repo, framework_versions,
)

SID = "vscode-stop-a"


@pytest.fixture(autouse=True)
def copilot_home(tmp_path_factory, monkeypatch):
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    home = tmp_path_factory.mktemp("copilot-home")
    monkeypatch.setenv("COPILOT_HOME", str(home))
    return home


def register(sid, client="vscode-agent-host", *, record_id=None):
    directory = state.session_state_dir(sid)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "workspace.yaml").write_text(
        f"id: {record_id or sid}\nclient_name: {client}\n", encoding="utf-8")
    return directory


def transcript(root, sid=SID, *, records=None, cwd=None):
    """The runtime's events.jsonl shape: session.start first, then tool records."""
    where = str(cwd or root)
    rows = records if records is not None else [
        {"type": "session.start", "data": {"sessionId": sid, "context": {"cwd": where, "gitRoot": where}}},
        {"type": "tool.execution_start", "data": {"toolName": "read_file",
                                                   "input": {"sessionId": sid, "cwd": where}}},
        {"type": "tool.execution_complete", "data": {"workingDirectory": where}},
    ]
    path = state.session_state_dir(sid) / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    return path


def start_vscode(root, sid=SID):
    register(sid)
    result = run_lifecycle_event({"session_id": sid, "cwd": str(root), "hook_event_name": "SessionStart"},
                                 event_type="session_start", surface="vscode")
    assert result["ok"] and result["session_envelope_binding"] == "root_bound", result
    return result


def stop(root, sid=SID, transcript_path=None):
    payload = {"session_id": sid, "cwd": str(root), "hook_event_name": "Stop"}
    if transcript_path is not None:
        payload["transcript_path"] = str(transcript_path)
    return run_lifecycle_event(payload, event_type="agent_stop", surface="vscode")


def vscode_end(root, sid=SID, *, surface="auto", camel_case=False, transcript_path=None):
    payload = ({"sessionId": sid, "hookEventName": "sessionEnd"} if camel_case else
               {"session_id": sid, "hook_event_name": "SessionEnd"})
    payload["cwd"] = str(root)
    if transcript_path is not None:
        payload["transcript_path"] = str(transcript_path)
    return run_lifecycle_event(payload, event_type="session_end", surface=surface)


def formal_prepare(root, sid):
    """Execute prepare() from the consumer's registered, clean framework checkout."""
    framework = root / SUBMODULE
    return subprocess.run(
        [sys.executable, "-B", str(framework / "governance_tools/prepare_closeout_candidate.py"),
         "--consumer-root", str(root), "--framework-root", str(framework), "--session-id", sid],
        input=json.dumps(INPUT), cwd=root, env=_env(),
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def runtime_bytes(root):
    base = root / "artifacts"
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in base.rglob("*") if p.is_file()} if base.exists() else {}


# ── ordinary Stop: no state change ──────────────────────────────────────────

def test_stop_without_a_governed_vscode_identity_does_nothing(repo):
    result = stop(repo, "never-started")
    assert result["ok"] and result["status"] == "no_governed_vscode_identity"
    assert runtime_bytes(repo) == {}


def test_ordinary_stop_without_a_prepared_candidate_does_nothing(repo):
    start_vscode(repo)
    before = runtime_bytes(repo)
    for _ in range(3):  # every turn ends with Stop
        result = stop(repo, transcript_path=transcript(repo))
        assert result["ok"] and result["status"] == "no_prepared_candidate"
    assert runtime_bytes(repo) == before


@pytest.mark.parametrize(
    "surface,camel_case,envelope",
    [
        ("vscode", False, "valid"),
        ("auto", False, "valid"),
        ("auto", True, "valid"),
        ("auto", True, "missing"),
        ("auto", True, "invalid"),
    ],
)
def test_unprepared_vscode_end_leaves_no_orphans_and_next_session_prepares_and_releases(
    consumer_repo, monkeypatch, surface, camel_case, envelope,
):
    from runtime_hooks.adapters.copilot import lifecycle

    root = consumer_repo
    monkeypatch.setattr(lifecycle, "resolve_framework_root", lambda _root: root / SUBMODULE)
    register("unprepared-vscode")
    if envelope != "missing":
        payload = ({"sessionId": "unprepared-vscode", "hookEventName": "sessionStart"} if camel_case else
                   {"session_id": "unprepared-vscode", "hook_event_name": "SessionStart"})
        started = run_lifecycle_event({**payload, "cwd": str(root)},
                                      event_type="session_start", surface=surface)
        assert started["ok"] and started["provider"] == "github-copilot-vscode", started
        if envelope == "invalid":
            Path(started["session_envelope_path"]).write_text("{", encoding="utf-8")
    before = runtime_bytes(root)
    ended = vscode_end(root, "unprepared-vscode", surface=surface, camel_case=camel_case)
    assert ended["ok"] and ended["status"] == "no_prepared_candidate", ended
    assert ended["provider"] == "github-copilot-vscode", ended
    assert runtime_bytes(root) == before
    assert not (root / own.AREA / "owner.json").exists()
    for directory in ("candidates", "closeout_candidates", "closeouts"):
        assert not (root / "artifacts/runtime" / directory).exists()

    start_vscode(root, "next-vscode")
    prepared = formal_prepare(root, "next-vscode")
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    assert json.loads(prepared.stdout)["status"] == "PREPARED"
    closed = stop(root, "next-vscode", transcript_path=transcript(root, "next-vscode"))
    assert closed["ok"] and closed["closeout_status"] == "valid", closed
    assert owner(root)["state"] == "RELEASED" and owner(root)["session_id"] == "next-vscode"


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_CONFIG_GLOBAL"])
def test_unprepared_vscode_session_end_rejects_unsafe_git_environment(repo, monkeypatch, name):
    start_vscode(repo)
    before = runtime_bytes(repo)
    monkeypatch.setenv(name, "elsewhere")
    with pytest.raises(ValueError, match="Git environment overrides unsupported"):
        vscode_end(repo)
    assert runtime_bytes(repo) == before


@pytest.mark.parametrize("directory", ["candidates", "closeouts"])
def test_genuine_orphan_legacy_evidence_still_blocks_vscode_preparation(consumer_repo, directory):
    root = consumer_repo
    orphan = root / "artifacts/runtime" / directory / "orphan.json"
    orphan.parent.mkdir(parents=True)
    orphan.write_text(json.dumps({"session_id": "orphan", "closeout_status": "valid"}), encoding="utf-8")
    original = orphan.read_bytes()
    start_vscode(root, "unprepared-vscode")
    before = runtime_bytes(root)
    assert vscode_end(root, "unprepared-vscode")["status"] == "no_prepared_candidate"
    assert runtime_bytes(root) == before

    start_vscode(root, "next-vscode")
    prepared = formal_prepare(root, "next-vscode")
    assert prepared.returncode == 1, prepared.stdout + prepared.stderr
    rejected = json.loads(prepared.stdout)
    assert rejected["status"] == "REJECTED"
    assert "AMBIGUOUS_LEGACY_STATE: active or orphan lifecycle evidence" in rejected["error"]
    assert orphan.read_bytes() == original
    assert not (root / own.AREA / "owner.json").exists()
    assert not (root / "artifacts/runtime/closeout_candidates").exists()


@pytest.mark.parametrize("owner_state", ["other_session", "HOLD", "busy"])
def test_vscode_session_end_preserves_unavailable_or_unprepared_ownership(repo, owner_state):
    prepare(repo, SID, session_start=start_vscode)
    sid = SID
    if owner_state == "other_session":
        sid = "another-vscode"
        start_vscode(repo, sid)
    elif owner_state == "HOLD":
        with own.execution_exclusion(repo) as lease:
            own.begin_closeout(lease, SID)
    before = runtime_bytes(repo)
    if owner_state == "busy":
        with own.execution_exclusion(repo):
            result = vscode_end(repo, sid)
        assert result["ok"] is False and result["status"] == "ownership_unavailable", result
    else:
        result = vscode_end(repo, sid)
        assert result["ok"] and result["status"] == "no_prepared_candidate", result
    assert runtime_bytes(repo) == before
    assert owner(repo)["state"] == ("HOLD" if owner_state == "HOLD" else "OWNED")


@pytest.mark.parametrize("surface,camel_case", [("vscode", False), ("auto", False), ("auto", True)])
def test_prepared_vscode_session_end_uses_protected_closeout(repo, surface, camel_case):
    prepare(repo, SID, session_start=start_vscode)
    result = vscode_end(repo, surface=surface, camel_case=camel_case, transcript_path=transcript(repo))
    assert result["ok"] and result["status"] == "closeout_invoked", result
    assert result["provider"] == "github-copilot-vscode", result
    assert result["closeout_status"] == "valid" and owner(repo)["state"] == "RELEASED"
    before = runtime_bytes(repo)
    again = vscode_end(repo, surface=surface, camel_case=camel_case)
    assert again["ok"] and again["status"] == "no_prepared_candidate", again
    assert again["provider"] == "github-copilot-vscode", again
    assert runtime_bytes(repo) == before


def test_stop_while_another_closeout_holds_the_lock_changes_nothing(repo):
    prepare(repo, SID, session_start=start_vscode)
    path = transcript(repo)
    before = runtime_bytes(repo)
    with own.execution_exclusion(repo):
        result = stop(repo, transcript_path=path)
    assert result["ok"] is False and result["status"] == "ownership_unavailable", result
    assert runtime_bytes(repo) == before and owner(repo)["state"] == "OWNED"


def test_stop_of_another_session_does_not_touch_the_prepared_owner(repo):
    prepare(repo, SID, session_start=start_vscode)
    start_vscode(repo, "vscode-stop-b")
    before = runtime_bytes(repo)
    result = stop(repo, "vscode-stop-b", transcript_path=transcript(repo, "vscode-stop-b"))
    assert result["status"] == "no_prepared_candidate"
    assert runtime_bytes(repo) == before
    assert owner(repo)["state"] == "OWNED" and owner(repo)["session_id"] == SID


def test_stop_is_refused_for_the_copilot_cli_surface(repo):
    with pytest.raises(ValueError, match="VS Code Stop execution point only"):
        run_lifecycle_event({"sessionId": SID, "cwd": str(repo), "hookEventName": "agentStop"},
                            event_type="agent_stop", surface="copilot")


def test_cli_identity_never_reaches_the_closeout(repo):
    register("cli-a", "github/cli")
    run_lifecycle_event({"sessionId": "cli-a", "cwd": str(repo), "hookEventName": "sessionStart"},
                        event_type="session_start", surface="copilot")
    before = runtime_bytes(repo)
    result = stop(repo, "cli-a", transcript_path=transcript(repo, "cli-a"))
    assert result["status"] == "no_governed_vscode_identity"
    assert runtime_bytes(repo) == before


# ── prepared candidate: the protected entry runs and is the only judge ────────

def test_prepared_candidate_with_its_own_transcript_closes_out(repo):
    prepare(repo, SID, session_start=start_vscode)
    result = stop(repo, transcript_path=transcript(repo))
    assert result["status"] == "closeout_invoked", result
    assert result["ok"] is True and result["closeout_exit_code"] == 0, result
    assert result["closeout_status"] == "valid"
    assert owner(repo)["state"] == "RELEASED"
    receipt = json.loads(Path(result["closeout_receipt_artifact"]).read_text(encoding="utf-8"))
    assert receipt["agent_id"] == "copilot" and receipt["trigger_mode"] == "native_hook"
    # Stop after the release is an ordinary Stop again.
    again = stop(repo, transcript_path=transcript(repo))
    assert again["status"] == "no_prepared_candidate"


@pytest.mark.parametrize("damage", [
    "missing_transcript", "other_session_transcript", "foreign_session_record",
    "other_repository", "cli_client", "record_mismatch", "malformed", "empty", "wrong_first_record",
])
def test_bad_transcript_or_runtime_record_refuses_without_state_change(repo, tmp_path, damage):
    prepare(repo, SID, session_start=start_vscode)
    path = transcript(repo)
    if damage == "missing_transcript":
        path = None
    elif damage == "other_session_transcript":
        register("vscode-stop-other")
        path = transcript(repo, "vscode-stop-other")
    elif damage == "foreign_session_record":
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        rows.append({"type": "tool.execution_start", "data": {"input": {"sessionId": "someone-else"}}})
        path = transcript(repo, records=rows)
    elif damage == "other_repository":
        other = tmp_path / "other repo"
        subprocess.run(["git", "init", "--quiet", str(other)], check=True)
        path = transcript(repo, cwd=other.resolve())
    elif damage == "cli_client":
        register(SID, "github/cli")
    elif damage == "record_mismatch":
        register(SID, record_id="someone-else")
    elif damage == "malformed":
        path.write_bytes(path.read_bytes() + b"{not json\n")
    elif damage == "empty":
        path.write_bytes(b"")
    elif damage == "wrong_first_record":
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        path = transcript(repo, records=rows[1:])
    before = runtime_bytes(repo)
    result = stop(repo, transcript_path=path)
    assert result["status"] == "closeout_invoked" and result["ok"] is False, result
    assert result["closeout_error"].startswith("COPILOT_"), result
    assert runtime_bytes(repo) == before
    assert owner(repo)["state"] == "OWNED"


def test_failed_attempt_can_be_retried_once_the_transcript_is_valid(repo):
    prepare(repo, SID, session_start=start_vscode)
    path = transcript(repo, records=[])
    failed = stop(repo, transcript_path=path)
    assert failed["ok"] is False and owner(repo)["state"] == "OWNED"
    retried = stop(repo, transcript_path=transcript(repo))
    assert retried["ok"] is True and retried["closeout_status"] == "valid", retried
    assert owner(repo)["state"] == "RELEASED"


def test_framework_drive_letter_case_does_not_break_the_consumer_match(repo):
    if os.name != "nt":
        pytest.skip("drive-letter case exists on Windows only")
    prepare(repo, SID, session_start=start_vscode)
    text = str(repo)
    flipped = text[0].swapcase() + text[1:]
    result = stop(repo, transcript_path=transcript(repo, cwd=flipped))
    assert result["ok"] is True and result["closeout_status"] == "valid", result


# ── the protected entry refuses Copilot native closeout without the identity ──

def test_entry_refuses_copilot_native_closeout_for_a_legacy_identity(repo):
    import sys
    from runtime_hooks.core import _canonical_closeout as core
    from tests.test_shared_closeout_ownership import FRAMEWORK
    register("cli-b", "github/cli")
    core.write_session_envelope("cli-b", repo, provider="github-copilot")  # legacy 1.0
    before = runtime_bytes(repo)
    done = subprocess.run(
        [sys.executable, str(FRAMEWORK / "governance_tools/session_closeout_entry.py"), "--project-root",
         str(repo), "--format", "json", "--agent-id", "copilot", "--trigger-mode", "native_hook",
         "--session-id", "cli-b"],
        input=json.dumps({"session_id": "cli-b", "transcript_path": str(transcript(repo, "cli-b"))}),
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 1
    assert json.loads(done.stdout)["error"] == "COPILOT_IDENTITY_NOT_ROOT_BOUND"
    assert runtime_bytes(repo) == before


# ── Copilot CLI sessionEnd of a prepared session releases R2 (P1 review on #297) ──

def start_cli(root, sid):
    register(sid, "github/cli")
    result = run_lifecycle_event({"sessionId": sid, "cwd": str(root), "hookEventName": "sessionStart"},
                                 event_type="session_start", surface="copilot")
    assert result["ok"] and result["provider"] == "github-copilot", result
    assert result["session_envelope_binding"] == "root_bound"
    return result


def cli_end(root, sid, **extra):
    return run_lifecycle_event({"sessionId": sid, "cwd": str(root), "hookEventName": "sessionEnd",
                                "reason": "complete", **extra}, event_type="session_end", surface="copilot")


@pytest.mark.parametrize("native_event", ["Stop", "agentStop"])
@pytest.mark.parametrize("surface", ["vscode", "copilot"])
def test_legacy_turn_stop_of_prepared_session_keeps_protected_closeout(
    repo, monkeypatch, native_event, surface,
):
    from runtime_hooks.adapters.copilot import lifecycle

    prepare(repo, SID, session_start=start_vscode if surface == "vscode" else start_cli)
    path = transcript(repo, records=[])
    memory = repo / "memory"

    def memory_bytes():
        return {p.relative_to(repo).as_posix(): p.read_bytes()
                for p in memory.rglob("*") if p.is_file()}

    def unexpected_generic_closeout(*_args, **_kwargs):
        pytest.fail("a prepared legacy Stop must use the protected closeout entry")

    monkeypatch.setattr(lifecycle, "_run_session_end", unexpected_generic_closeout)
    payload = ({"session_id": SID, "hook_event_name": native_event} if surface == "vscode"
               else {"sessionId": SID, "hookEventName": native_event})
    payload.update(cwd=str(repo), transcript_path=str(path))
    before, memory_before = runtime_bytes(repo), memory_bytes()

    failed = run_lifecycle_event(payload, event_type="session_end", surface=surface)
    assert failed["status"] == "closeout_invoked" and failed["ok"] is False, failed
    assert failed["closeout_error"].startswith("COPILOT_"), failed
    assert runtime_bytes(repo) == before and memory_bytes() == memory_before
    assert owner(repo)["state"] == "OWNED"

    transcript(repo)  # The same session can retry once its runtime record is valid.
    result = run_lifecycle_event(payload, event_type="session_end", surface=surface)
    assert result["status"] == "closeout_invoked", result
    assert result["ok"] is True and result["closeout_status"] == "valid", result
    assert owner(repo)["state"] == "RELEASED"
    receipt = json.loads(Path(result["closeout_receipt_artifact"]).read_text(encoding="utf-8"))
    assert receipt["agent_id"] == "copilot" and receipt["trigger_mode"] == "native_hook"

    before, memory_before = runtime_bytes(repo), memory_bytes()
    again = run_lifecycle_event(payload, event_type="session_end", surface=surface)
    assert again["ok"] is True and again["status"] == "turn_stop_ignored", again
    assert runtime_bytes(repo) == before and memory_bytes() == memory_before


def test_cli_a_prepares_ends_and_releases_then_cli_b_takes_over(repo):
    """The reported sequence: start -> prepare -> sessionEnd used to say valid but stay OWNED."""
    first = prepare(repo, "cli-a", session_start=start_cli)
    transcript(repo, "cli-a")  # the runtime's own record; the CLI payload names no transcript
    ended = cli_end(repo, "cli-a")
    assert ended["status"] == "closeout_invoked", ended
    assert ended["ok"] is True and ended["closeout_status"] == "valid", ended
    assert owner(repo)["state"] == "RELEASED" and owner(repo)["session_id"] == "cli-a"
    receipt = json.loads(Path(ended["closeout_receipt_artifact"]).read_text(encoding="utf-8"))
    assert receipt["agent_id"] == "copilot" and receipt["trigger_mode"] == "native_hook"
    second = prepare(repo, "cli-b", session_start=start_cli)  # no OWNER_CONFLICT
    assert second["generation"] == first["generation"] + 1
    assert owner(repo)["state"] == "OWNED" and owner(repo)["session_id"] == "cli-b"
    transcript(repo, "cli-b")
    assert cli_end(repo, "cli-b")["closeout_status"] == "valid"
    assert owner(repo)["state"] == "RELEASED" and owner(repo)["session_id"] == "cli-b"


@pytest.mark.parametrize("entry_mode", ["bridge", "entry"])
def test_copilot_hardening_environment_prepares_and_closes_out_bound_submodule(consumer_repo, entry_mode):
    """Real Git + prepared binding + native entry, including the copied bridge bootstrap."""
    root = consumer_repo
    framework = root / SUBMODULE
    register("cli-env", "github/cli")
    transcript(root, "cli-env")
    # Run the adapter as an installed standalone file, without the framework on
    # sys.path. Discovery must isolate Git even before the shared helper imports.
    bridge = root / ".github/hooks/ai-governance-lifecycle.py"
    bridge.parent.mkdir(parents=True)
    bridge.write_bytes((framework / "runtime_hooks/adapters/copilot/lifecycle.py").read_bytes())
    hook_path = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--git-path", "hooks/ai-governance-framework-root"],
        capture_output=True, text=True, check=True, env=_env(),
    ).stdout.strip()
    config = Path(hook_path)
    if not config.is_absolute():
        config = root / config
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(str(framework), encoding="utf-8")
    injected = {**_env(), **COPILOT_GIT_ENV, "GIT_ASKPASS": "/vscode/git/askpass.sh"}
    payload = {"sessionId": "cli-env", "cwd": str(root), "hookEventName": "sessionStart"}
    started = subprocess.run(
        [sys.executable, "-B", str(bridge), "--event-type", "session_start", "--surface", "copilot"],
        input=json.dumps(payload), cwd=root, env=injected,
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert started.returncode == 0, started.stdout + started.stderr
    assert json.loads(started.stdout)["session_envelope_binding"] == "root_bound"
    # Observe effective environments in descendant interpreters too, including
    # Git readers that rely on process inheritance rather than an explicit env.
    audit_dir = root / "git-environment-audit"
    audit_dir.mkdir()
    audit_log = audit_dir / "children.jsonl"
    (audit_dir / "sitecustomize.py").write_text(r'''
import json, os, subprocess, sys
from pathlib import Path
_run = subprocess.run
def observed_run(command, **kwargs):
    if isinstance(command, (list, tuple)) and str(command[0]).lower() == 'git':
        exposed = sorted(k for k in kwargs.get('env', os.environ) if k.upper().startswith('GIT_'))
        frame = sys._getframe(1)
        while frame and frame.f_code.co_filename == '<string>':
            frame = frame.f_back
        caller = Path(frame.f_code.co_filename).name if frame else ''
        with Path(os.environ['F4_GIT_ENV_AUDIT']).open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(command=command, exposed=exposed, caller=caller)) + '\n')
    return _run(command, **kwargs)
subprocess.run = observed_run
''', encoding="utf-8")
    injected.update(PYTHONPATH=str(audit_dir), F4_GIT_ENV_AUDIT=str(audit_log))
    code = r'''
import json, os, subprocess, sys
from pathlib import Path
root, framework = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(framework))
from governance_tools import prepare_closeout_candidate as preparation
from runtime_hooks.adapters.copilot import lifecycle
real_run = subprocess.run
children = []
def isolated_run(command, **kwargs):
    assert not any(k.upper().startswith('GIT_') for k in kwargs['env']), command
    children.append(command)
    return real_run(command, **kwargs)
subprocess.run = isolated_run
parent = dict(os.environ)
prepared = preparation.prepare(root, framework, 'cli-env', json.loads(sys.argv[3]))
assert prepared['status'] == 'PREPARED'
if sys.argv[4] == 'bridge':
    result = lifecycle.run_lifecycle_event(
        dict(sessionId='cli-env', cwd=str(root), hookEventName='sessionEnd'),
        event_type='session_end', surface='copilot')
    assert result['closeout_exit_code'] == 0, result
else:
    events = Path(os.environ['COPILOT_HOME']) / 'session-state/cli-env/events.jsonl'
    # Also exercise the direct executable hook target, with the original
    # injected environment. It must validate and isolate before invoking helpers.
    completed = real_run(
        [sys.executable, '-B', str(framework / 'governance_tools/session_closeout_entry.py'),
         '--project-root', str(root), '--session-id', 'cli-env', '--agent-id', 'copilot',
         '--trigger-mode', 'native_hook', '--format', 'json'],
        input=json.dumps(dict(session_id='cli-env', transcript_path=str(events))),
        env=parent, capture_output=True, text=True, encoding='utf-8', timeout=120)
    result = json.loads(completed.stdout)
    assert completed.returncode == 0, result
assert result['closeout_status'] == 'valid', result
# The fixture has no ingested test-result artifact: the unchanged strict gate
# may report ok=False even though the executable ran and released R2 correctly.
if sys.argv[4] == 'bridge':
    assert result['ok'], result
assert children and dict(os.environ) == parent
print(json.dumps(result))
'''
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code, str(root), str(framework), json.dumps(INPUT), entry_mode],
        cwd=root, env=injected, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    observations = [json.loads(row) for row in audit_log.read_text(encoding="utf-8").splitlines()]
    assert observations and all(row["exposed"] == [] for row in observations), observations
    # The command-line hardening in this slice covers these entry helpers;
    # downstream closeout and memory readers are still covered by the env check.
    hardened_callers = {"prepare_closeout_candidate.py", "quick_closeout.py", "session_closeout_entry.py",
                        "lifecycle.py", "_bound_session_start.py", "_canonical_closeout.py", "session_end.py"}
    hardened = [row for row in observations if row["caller"] in hardened_callers]
    assert any(row["caller"] == "prepare_closeout_candidate.py" for row in hardened), observations
    assert all("--no-optional-locks" in row["command"] and "core.fsmonitor=false" in row["command"]
               for row in hardened), hardened
    result = json.loads(completed.stdout)
    assert owner(root)["state"] == "RELEASED"
    receipt = json.loads(Path(result["closeout_receipt_artifact"]).read_text(encoding="utf-8"))
    assert receipt["agent_id"] == "copilot" and receipt["trigger_mode"] == "native_hook"
    assert receipt["linked_head_commit"] == subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
        check=True, env=_env(),
    ).stdout.strip()


def test_vscode_askpass_environment_runs_r1_prepare_and_r2(consumer_repo, monkeypatch):
    root = consumer_repo
    monkeypatch.setenv("AI_GOVERNANCE_FRAMEWORK_ROOT", str(root / SUBMODULE))
    register(SID)
    transcript(root)
    for key, value in {**COPILOT_GIT_ENV, "GIT_ASKPASS": "C:/VS Code/git/askpass.sh"}.items():
        monkeypatch.setenv(key, value)
    start_vscode(root)
    framework = root / SUBMODULE
    prepared = subprocess.run(
        [sys.executable, "-B", str(framework / "governance_tools/prepare_closeout_candidate.py"),
         "--consumer-root", str(root), "--framework-root", str(framework), "--session-id", SID],
        input=json.dumps(INPUT), cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    result = vscode_end(root, SID, surface="vscode")
    if result["closeout_status"] != "valid":
        pytest.fail(json.dumps(result, ensure_ascii=False))
    assert owner(root)["state"] == "RELEASED"


@pytest.mark.parametrize("overrides", [
    {"GIT_DIR": "elsewhere"}, {"GIT_WORK_TREE": "elsewhere"}, {"GIT_INDEX_FILE": "elsewhere"},
    {"GIT_CONFIG_GLOBAL": "elsewhere"}, {"GIT_COMMON_DIR": "elsewhere"},
    {"GIT_CONFIG_COUNT": "-1"}, {**COPILOT_GIT_ENV, "GIT_CONFIG_KEY_3": "safe.directory"},
    *({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": value}
      for key, value in (("core.worktree", "elsewhere"), ("core.hooksPath", "elsewhere"),
                         ("core.fsmonitor", "true"), ("core.fsmonitor", "/bin/sh"))),
])
def test_copilot_session_end_rejects_unsafe_git_environment_without_side_effects(repo, monkeypatch, overrides):
    prepare(repo, "cli-env", session_start=start_cli)
    transcript(repo, "cli-env")
    before = runtime_bytes(repo)
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="Git environment overrides unsupported"):
        cli_end(repo, "cli-env")
    completed = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "governance_tools/session_closeout_entry.py"),
         "--project-root", str(repo), "--session-id", "cli-env", "--agent-id", "copilot",
         "--trigger-mode", "native_hook", "--format", "json"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "Git environment overrides unsupported" in json.loads(completed.stdout)["error"]
    assert runtime_bytes(repo) == before and owner(repo)["state"] == "OWNED"


def test_cli_end_with_a_bad_record_never_reports_valid_while_owned(repo, tmp_path):
    prepare(repo, "cli-a", session_start=start_cli)
    other = tmp_path / "other repo"
    subprocess.run(["git", "init", "--quiet", str(other)], check=True)
    transcript(repo, "cli-a", cwd=other.resolve())
    before = runtime_bytes(repo)
    ended = cli_end(repo, "cli-a")
    assert ended["ok"] is False and ended["closeout_status"] != "valid", ended
    assert ended["closeout_error"] == "COPILOT_TRANSCRIPT_REPOSITORY_MISMATCH"
    assert runtime_bytes(repo) == before and owner(repo)["state"] == "OWNED"
    transcript(repo, "cli-a")  # the session can still be closed out once the record is right
    assert cli_end(repo, "cli-a")["closeout_status"] == "valid"
    assert owner(repo)["state"] == "RELEASED"


def test_cli_end_cannot_use_a_vscode_record(repo):
    prepare(repo, "cli-a", session_start=start_cli)
    transcript(repo, "cli-a")
    register("cli-a", "vscode-agent-host")  # record now names another client
    ended = cli_end(repo, "cli-a")
    assert ended["ok"] is False and ended["closeout_error"] == "COPILOT_PROVIDER_MISMATCH"
    assert owner(repo)["state"] == "OWNED"


def test_cli_end_without_a_prepared_candidate_keeps_the_existing_path(repo):
    start_cli(repo, "cli-a")
    ended = cli_end(repo, "cli-a")
    assert ended["status"] == "session_end_invoked", ended
    assert not (repo / own.AREA / "owner.json").exists()


@pytest.mark.parametrize("client", ["github/cli", "unknown-client", None])
def test_shared_cli_session_end_without_a_framework_envelope_keeps_legacy_path(repo, client):
    if client is not None:
        register("cli-a", client)
    ended = run_lifecycle_event(
        {"sessionId": "cli-a", "hookEventName": "sessionEnd", "cwd": str(repo)},
        event_type="session_end", surface="auto",
    )
    assert ended["status"] == "session_end_invoked", ended
    assert ended["provider"] == "github-copilot", ended
    assert not (repo / own.AREA / "owner.json").exists()


def test_cli_end_of_another_sessions_prepared_owner_does_not_release_it(repo):
    prepare(repo, "cli-a", session_start=start_cli)
    start_cli(repo, "cli-b")
    ended = cli_end(repo, "cli-b")
    assert ended["status"] == "session_end_invoked", ended
    assert owner(repo)["state"] == "OWNED" and owner(repo)["session_id"] == "cli-a"


def test_cli_end_while_r2_is_busy_fails_closed(repo):
    prepare(repo, "cli-a", session_start=start_cli)
    transcript(repo, "cli-a")
    before = runtime_bytes(repo)
    with own.execution_exclusion(repo):
        ended = cli_end(repo, "cli-a")
    assert ended["ok"] is False and ended["status"] == "ownership_unavailable", ended
    assert runtime_bytes(repo) == before and owner(repo)["state"] == "OWNED"


# ── unit: client mapping ─────────────────────────────────────────────────────

def test_client_mapping_is_explicit_and_closed():
    assert state.PROVIDER_BY_CLIENT == {"vscode-agent-host": "github-copilot-vscode",
                                        "github/cli": "github-copilot"}
    register("map-vs")
    register("map-cli", "github/cli")
    register("map-quoted", '"github/cli"')
    assert state.provider_for_session("map-vs") == "github-copilot-vscode"
    assert state.provider_for_session("map-cli") == "github-copilot"
    assert state.provider_for_session("map-quoted") == "github-copilot"
    for client in ("", "vscode", "GitHub/CLI", "github/cli-next"):
        register("map-odd", client)
        with pytest.raises(state.CopilotSessionStateError, match="COPILOT_CLIENT_UNKNOWN"):
            state.provider_for_session("map-odd")


@pytest.mark.parametrize("sid", ["../escape", "a/b", "", "x" * 200])
def test_unsafe_session_id_never_reads_outside_the_state_directory(sid):
    with pytest.raises(state.CopilotSessionStateError, match="COPILOT_SESSION_ID_INVALID"):
        state.provider_for_session(sid)


def test_copilot_home_defaults_to_the_user_profile():
    assert state.copilot_home({}) == Path.home() / ".copilot"
    assert state.copilot_home({"COPILOT_HOME": "D:/elsewhere"}) == Path("D:/elsewhere")
