"""Repo profile lifecycle and security equivalence through existing entrypoints."""

import hashlib
import json
import os
import shlex
import subprocess
import sys

import pytest

from governance_tools import governance_profile as profile
from governance_tools.orchestrator_native_work import review_patch
from governance_tools.work_order import inspect_patch
from runtime_hooks.adapters.codex.session_start import hook_payload, install
from runtime_hooks.adapters.gemini import session_lifecycle as gemini
from tests.test_auto02b_mission_grant import NOW as GRANT_NOW, evaluate, specification
from tests.test_codex_session_start import _invoke_main, event, prior_session_closeout
from tests.test_gemini_session_lifecycle import SID_A, SID_B, end, save, start
from tests.test_memory_delivery import _checkpoint, _directory_link, _git, _rejected, _replace, _run
from tests.test_orchestrator_native_work import _review, _review_result, worker


@pytest.fixture
def repo(tmp_path):
    root = (tmp_path / "consumer with spaces").resolve()
    _git(tmp_path, "init", str(root))
    _git(root, "commit", "--allow-empty", "-m", "fixture")
    (root / "src").mkdir()
    (root / "src/state.py").write_text("state = 'ready'\n", encoding="utf-8")
    return root


def cli(repo, capsys, action, *args, ok=True):
    assert profile.main([action, "--repo", str(repo), *args]) == (0 if ok else 1)
    captured = capsys.readouterr()
    if ok:
        return json.loads(captured.out)
    assert captured.err and captured.out == ""
    return captured.err


def test_default_and_public_module_entrypoint(repo):
    result = subprocess.run(
        [sys.executable, "-m", "governance_tools.governance_profile", "status", "--repo", str(repo)],
        capture_output=True, text=True, check=True,
    )
    status = json.loads(result.stdout)
    assert status["active_profile"] == "full"
    assert status["source"] == "default"
    assert status["opt_in"] is False
    assert status["security_core_intact"] is True
    assert status["security_core_scope"] == "profile_configuration"
    assert not (repo / profile.PROFILE_PATH).exists()


def test_switch_idempotence_and_rollback(repo, capsys):
    path = repo / profile.PROFILE_PATH
    assert cli(repo, capsys, "rollback")["active_profile"] == "full"
    compact = cli(repo, capsys, "set", "--profile", "compact", "--max-projection-chars", "530")
    assert compact["opt_in"] is True
    assert compact["max_projection_chars"] == 530
    assert compact["source"] == profile.PROFILE_PATH.as_posix()
    original = path.read_bytes()
    assert cli(repo, capsys, "verify") == compact
    assert cli(repo, capsys, "set", "--profile", "compact", "--max-projection-chars", "530") == compact
    assert path.read_bytes() == original
    assert cli(repo, capsys, "set", "--profile", "full")["active_profile"] == "full"
    assert cli(repo, capsys, "set", "--profile", "compact")["max_projection_chars"] == 600
    assert cli(repo, capsys, "rollback")["active_profile"] == "full"
    assert cli(repo, capsys, "rollback")["source"] == "default"
    assert not path.exists()


def test_rollback_restores_prior_compact_parameters(repo, capsys):
    cli(repo, capsys, "set", "--profile", "compact", "--max-projection-chars", "530")
    cli(repo, capsys, "set", "--profile", "full")
    status = cli(repo, capsys, "rollback")
    assert (status["active_profile"], status["max_projection_chars"]) == ("compact", 530)


@pytest.mark.parametrize("damage", [
    "invalid-json", "duplicate", "version", "type", "budget", "history",
    "hook_runtime", "fail_closed", "scope_allowlist", "mission_grant",
    "memory_sha256", "independent_review", "modified-valid-budget",
])
def test_invalid_configuration_cannot_select_or_inject(repo, capsys, damage):
    cli(repo, capsys, "set", "--profile", "compact")
    path = repo / profile.PROFILE_PATH
    state = json.loads(path.read_text(encoding="utf-8"))
    if damage == "invalid-json":
        raw = "{broken"
    elif damage == "duplicate":
        raw = '{"schema_version": 1,' + json.dumps(state)[1:]
    else:
        if damage == "modified-valid-budget":
            state["active"]["max_projection_chars"] = 530
        elif damage == "version":
            state["schema_version"] = 99
        elif damage == "type":
            state["active"]["max_projection_chars"] = True
        elif damage == "budget":
            state["active"]["max_projection_chars"] = 601
        elif damage == "history":
            state["previous"] = {"name": "unknown"}
        else:
            state["active"][damage] = False
        if damage != "modified-valid-budget":
            payload = {key: value for key, value in state.items() if key != "sha256"}
            state["sha256"] = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        raw = json.dumps(state)
    path.write_text(raw, encoding="utf-8")
    for command in ("status", "verify", "rollback"):
        cli(repo, capsys, command, ok=False)
    cli(repo, capsys, "set", "--profile", "full", ok=False)
    assert path.read_text(encoding="utf-8") == raw
    result = _run(repo)
    _rejected(result, "invalid_governance_profile")
    assert result["telemetry"]["files_read_count"] == 0


def test_interrupted_update_preserves_config_and_lock_excludes_other_writer(repo, capsys, monkeypatch):
    cli(repo, capsys, "set", "--profile", "compact")
    path = repo / profile.PROFILE_PATH
    original = path.read_bytes()

    def fail_replace(*_args, **_kwargs):
        raise OSError("simulated replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(profile.os, "replace", fail_replace)
        cli(repo, capsys, "set", "--profile", "full", ok=False)
    assert list(path.parent.iterdir()) == [path]
    lock = path.with_suffix(".lock")
    lock.touch()
    cli(repo, capsys, "rollback", ok=False)
    assert lock.exists() and path.read_bytes() == original


def test_linked_worktree_and_subdirectory_do_not_inherit_profile(repo, tmp_path, capsys):
    cli(repo, capsys, "set", "--profile", "compact")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "--detach", str(linked))
    assert cli(linked, capsys, "status")["active_profile"] == "full"
    cli(repo / "src", capsys, "set", "--profile", "compact", ok=False)
    assert not (repo / "src" / profile.PROFILE_PATH).exists()


def test_redirected_profile_directory_is_rejected(repo, tmp_path, capsys):
    outside = tmp_path / "outside"
    outside.mkdir()
    _directory_link(repo / profile.PROFILE_PATH.parent, outside)
    cli(repo, capsys, "verify", ok=False)
    cli(repo, capsys, "set", "--profile", "compact", ok=False)
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows directory handle verification")
def test_directory_reparse_detected_after_lock_aborts_before_profile_access(repo, capsys, monkeypatch):
    import ctypes
    import stat
    from unittest.mock import Mock

    selector = repo / profile.PROFILE_PATH
    selector.parent.mkdir()
    lock = selector.with_suffix(".lock")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_information = kernel.GetFileInformationByHandle
    checked_handles = []

    def report_reparse_after_lock(handle, information):
        get_information.argtypes = kernel.GetFileInformationByHandle.argtypes
        get_information.restype = kernel.GetFileInformationByHandle.restype
        result = get_information(handle, information)
        assert result
        checked_handles.append(handle)
        if lock.exists():
            information._obj.attributes |= stat.FILE_ATTRIBUTE_REPARSE_POINT
        return result

    def unexpected_profile_read(*args, **kwargs):
        pytest.fail("Profile was accessed before the lock was verified")

    kernel.GetFileInformationByHandle = Mock(side_effect=report_reparse_after_lock)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: kernel)
    monkeypatch.setattr(profile, "_read", unexpected_profile_read)
    error = cli(repo, capsys, "set", "--profile", "compact", ok=False)

    assert "Expected a plain local directory" in error
    assert len(checked_handles) == 2 and checked_handles[0] == checked_handles[1]
    assert list(selector.parent.iterdir()) == [lock]
    lock.unlink()  # Windows permits deletion once the lock descriptor is closed.


@pytest.mark.skipif(os.name != "nt", reason="Windows lock handle verification")
def test_lock_resolved_outside_pinned_directory_aborts_profile_update(repo, capsys, monkeypatch):
    selector = repo / profile.PROFILE_PATH
    outside = selector.parent.with_name(".governance-other")
    outside.mkdir()
    redirected_lock = outside / selector.with_suffix(".lock").name
    original_open = profile._ProfileDirectory.open

    def open_redirected_lock(directory, name, flags):
        if name == redirected_lock.name:
            return os.open(redirected_lock, flags)
        return original_open(directory, name, flags)

    def unexpected_profile_read(*args, **kwargs):
        pytest.fail("Profile was accessed before the redirected lock was rejected")

    monkeypatch.setattr(profile._ProfileDirectory, "open", open_redirected_lock)
    monkeypatch.setattr(profile, "_read", unexpected_profile_read)
    error = cli(repo, capsys, "set", "--profile", "compact", ok=False)

    assert "Profile lock resolved outside its expected path" in error
    assert not list(selector.parent.iterdir())
    assert list(outside.iterdir()) == [redirected_lock]
    redirected_lock.unlink()


def test_profile_read_rejects_a_different_open_file(repo, capsys, monkeypatch):
    cli(repo, capsys, "set", "--profile", "compact")
    selector = repo / profile.PROFILE_PATH
    replacement = selector.with_name("replacement.json")
    replacement.write_bytes(selector.read_bytes())
    original_open = os.open

    def open_replacement(path, flags, *args, **kwargs):
        if path == selector:
            assert flags & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
            path = replacement
        return original_open(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_replacement)
        assert "File changed during access" in cli(repo, capsys, "verify", ok=False)


def test_update_pins_directory_through_replace_readback_and_cleanup(repo, capsys, monkeypatch):
    cli(repo, capsys, "set", "--profile", "compact")
    selector = repo / profile.PROFILE_PATH
    directory = selector.parent
    moved = repo / "previous-governance"
    original_directory = directory.stat()
    original_replace = os.replace
    attempted_rename = False

    def rename_during_replace(source, target, *, src_dir_fd=None, dst_dir_fd=None):
        nonlocal attempted_rename
        attempted_rename = True
        if os.name == "nt":
            with pytest.raises(PermissionError):
                directory.rename(moved)
        else:
            assert src_dir_fd is not None and src_dir_fd == dst_dir_fd
            directory.rename(moved)
            directory.mkdir()
            assert os.path.samestat(os.fstat(src_dir_fd), original_directory)
        original_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(os, "replace", rename_during_replace)
    assert cli(repo, capsys, "set", "--profile", "full")["active_profile"] == "full"
    assert attempted_rename
    if os.name == "nt":
        directory.rename(moved)  # The pin is released after the transaction.
    else:
        assert not list(directory.iterdir())
    assert os.path.samestat(moved.stat(), original_directory)
    assert list(moved.iterdir()) == [moved / selector.name]
    assert json.loads((moved / selector.name).read_text(encoding="utf-8"))["active"]["name"] == "full"


@pytest.mark.parametrize("damage", ["invalid-json", "tampered-checksum", "redirected-directory"])
@pytest.mark.parametrize("enable_memory_delivery", [False, True])
def test_gemini_invalid_profile_skips_legacy_summary(
    repo, tmp_path, capsys, monkeypatch, damage, enable_memory_delivery,
):
    start(repo)
    summary = "Previous verified Gemini progress"
    save(repo, SID_A, work_summary=summary)
    end(repo)
    path = repo / profile.PROFILE_PATH
    if damage == "redirected-directory":
        outside = tmp_path / "empty-profile-directory"
        outside.mkdir()
        _directory_link(path.parent, outside)
    else:
        cli(repo, capsys, "set", "--profile", "compact")
        record = json.loads(path.read_text(encoding="utf-8"))
        record["active"]["max_projection_chars"] = 530
        raw = "{broken" if damage == "invalid-json" else json.dumps(record)
        path.write_text(raw, encoding="utf-8")

    def unexpected_readback(*args, **kwargs):
        pytest.fail("Invalid selector must suppress Gemini legacy readback")

    monkeypatch.setattr(gemini, "build_readback", unexpected_readback)
    result = start(repo, SID_B, enable_memory_delivery=enable_memory_delivery)
    assert result["binding"] == "root_bound"
    assert result["readback"]["state"] == "invalid_governance_profile"
    assert result["readback"]["summary"] is None
    assert summary not in result["additional_context"]
    assert "[WORKING_STATE_DATA]" not in result["additional_context"]


@pytest.mark.parametrize("create_directory", [False, True])
def test_gemini_absent_profile_preserves_legacy_summary(repo, create_directory):
    start(repo)
    summary = "Previous verified Gemini progress"
    save(repo, SID_A, work_summary=summary)
    end(repo)
    if create_directory:
        (repo / profile.PROFILE_PATH.parent).mkdir()

    result = start(repo, SID_B)
    assert result["binding"] == "root_bound"
    assert result["readback"]["session_id"] == SID_A
    assert summary in result["readback"]["summary"]
    assert summary in result["additional_context"]


def test_codex_session_start_selects_compact_and_preserves_root_guard(
    repo, capsys, monkeypatch, prior_session_closeout, tmp_path,
):
    monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)

    def start(sid):
        assert _invoke_main(repo, monkeypatch, raw_payload=json.dumps(event(repo, sid=sid))) == 0
        return json.loads(capsys.readouterr().out)

    assert start("before") == {}
    cli(repo, capsys, "set", "--profile", "compact")
    payload = start("after")["hookSpecificOutput"]["additionalContext"]
    assert payload.startswith("[WORKING_STATE_DATA]")
    assert len(payload) <= 600
    cli(repo, capsys, "set", "--profile", "compact", "--max-projection-chars", "1")
    assert start("over-budget") == {}
    for active in ("full", "compact"):
        cli(repo, capsys, "set", "--profile", active)
        wrong = event(repo, sid="wrong-root")
        wrong["cwd"] = str(tmp_path)
        assert _invoke_main(repo, monkeypatch, raw_payload=json.dumps(wrong)) == 1
        assert "Governance SessionStart failed" in capsys.readouterr().out
        assert not (repo / "artifacts/runtime/sessions/wrong-root").exists()


@pytest.fixture(params=["full", "compact"])
def selected(repo, capsys, request):
    cli(repo, capsys, "set", "--profile", request.param)
    assert cli(repo, capsys, "verify")["active_profile"] == request.param
    return repo


def test_gate_scope_allowlist(selected):
    order = {"task_id": "test", "allowed_paths": ["src/state.py"], "shared_paths": {}}

    def proposal(path):
        return {"task_id": "test", "additions": [], "platform_effects": [], "patch":
                f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"}

    assert inspect_patch(order, proposal("src/state.py"))["files"] == ["src/state.py"]
    with pytest.raises(ValueError, match="unexpected.*file header"):
        inspect_patch(order, proposal("src/other.py"))


def test_installed_session_start_manifest_and_fail_closed_lock(selected, capsys):
    manifest = selected / ".codex/hooks.json"
    manifest.parent.mkdir()
    guard = {"hooks": [{"type": "command", "command": "fixture-guard"}]}
    manifest.write_text(json.dumps({"hooks": {"PreToolUse": [guard]}}), encoding="utf-8")
    install(selected)
    before = manifest.read_bytes()
    hooks = json.loads(before)["hooks"]
    assert hooks["PreToolUse"] == [guard]
    hook = hooks["SessionStart"][0]["hooks"][0]
    assert hook == hook_payload(selected)
    current = cli(selected, capsys, "status")["active_profile"]
    cli(selected, capsys, "set", "--profile", "compact" if current == "full" else "full")
    assert manifest.read_bytes() == before

    lock = selected / "artifacts/runtime/sessions/known-session/.codex-start.lock"
    lock.parent.mkdir(parents=True)
    lock.touch()
    command = hook["commandWindows"].split() if os.name == "nt" else shlex.split(hook["command"])
    result = subprocess.run(command, cwd=selected, input=json.dumps(event(selected)),
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 1
    assert "already running" in json.loads(result.stdout)["systemMessage"]
    assert lock.is_file()
    assert not (lock.parent / "session-envelope.json").exists()


def test_gate_mission_grant_and_revocation(selected):
    assert evaluate()["decision"] == "START"
    assert evaluate(revoked=True)["decision"] == "MISSION_HOLD"
    assert evaluate(revoked=None)["decision"] == "MISSION_HOLD"
    expired = {**specification(), "expires_at": GRANT_NOW.isoformat()}
    assert "expired" in evaluate(expired)["reason"]


@pytest.mark.parametrize("damage,reason", [
    ("digest", "checkpoint_mismatch"),
    ("wrong_repo", "workspace_mismatch"),
])
def test_gate_c16_hash_and_repository_binding(selected, damage, reason):
    checkpoint, candidate, _ = _checkpoint(selected)
    assert _run(selected, task_paths=["src/state.py"])["inject"]
    _rejected(_run(selected, task_paths=["src/other.py"]), "no_relevant_source")
    if damage == "digest":
        _replace(candidate, work_summary="Modified after checkpoint")
    else:
        _replace(checkpoint, consumer_root=str(selected.parent))
    _rejected(_run(selected), reason)


def test_gate_independent_reviewer_requires_known_identities(selected):
    patch = "diff --git a/src/state.py b/src/state.py\n--- a/src/state.py\n+++ b/src/state.py\n@@ -1 +1 @@\n-old\n+new\n"
    with pytest.raises(ValueError, match="independent review requires"):
        review_patch(cwd=selected, task_id="test", task="fixture", tier="medium", profile="fixture",
                     target=hashlib.sha256(patch.encode()).hexdigest(), patch=patch,
                     evidence_refs=(), excluded_sessions=())


def test_gate_independent_review_rejects_author_acceptance(selected, worker):
    prepare, calls = worker
    prepare(_review_result(), session="Implementation-Worker")
    result = _review(selected)
    assert result["status"] == "HOLD"
    assert "not distinct" in result["reason"]
    assert result["review"] is None
    assert len(calls) == 1
