import json
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import adoption_doctor, hook_infra_installer, model_select_hooks


FRAMEWORK = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def avoid_repeated_external_cli_queries(monkeypatch):
    monkeypatch.setattr(adoption_doctor, "probe_hosts", lambda **_: {
        name: {"version": None, "events": None, "source": None}
        for name in ("codex", "claude", "copilot", "antigravity", "vscode")
    })


def test_missing_hooks(tmp_path):
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    for platform in ("claude_code", "copilot_cli", "vscode_copilot", "codex", "gemini"):
        assert result["platforms"][platform]["installed"] == "FAIL"
    assert result["platforms"]["antigravity"]["installed"] == "FAIL"


def test_bom_is_unreadable(tmp_path):
    path = tmp_path / model_select_hooks.COPILOT_CONFIG
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xef\xbb\xbf{}")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    copilot = result["platforms"]["copilot_cli"]
    assert copilot["installed"] == "FAIL"
    assert "BOM" in " ".join(copilot["reasons"])


def test_installed_configuration_is_not_runtime_evidence(tmp_path):
    model_select_hooks.install(tmp_path, FRAMEWORK)
    model_select_hooks.install_copilot(tmp_path, FRAMEWORK)
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    for name in ("claude_code", "copilot_cli", "vscode_copilot"):
        platform = result["platforms"][name]
        routing = "UserPromptSubmit" if name == "claude_code" else "userPromptTransformed"
        assert platform["hooks"][routing]["installed"] == "PASS"
        assert platform["installed"] == "FAIL"
        assert all(reason in platform["reasons"] for child in platform["hooks"].values() for reason in child["reasons"])
        assert platform["reasons"] is not platform["hooks"][routing]["reasons"]
        assert all(platform[level] == "UNKNOWN" for level in ("triggered", "executed", "delivered", "effective"))
    assert isinstance(result["measured_elapsed_ms"], float)


@pytest.mark.parametrize(
    ("host_version", "change", "expected"),
    [
        ("2.1.72", None, "PASS"),
        ("2.1.72", "removed_custom_remover", "FAIL"),
        ("2.1.71", None, "FAIL"),
        (None, None, "UNKNOWN"),
        ("2.1.72", "unrelated_tool_matcher", "PASS"),
        (None, "wrong_cleanup_matcher", "FAIL"),
        ("2.1.72", "duplicate_cleanup", "FAIL"),
        ("2.1.72", "disabled_hooks", "FAIL"),
    ],
)
def test_claude_cleanup_reports_actual_installer_configuration(tmp_path, monkeypatch, host_version,
                                                               change, expected):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"hooks": {
        "WorktreeRemove": [{"hooks": [{"type": "command", "command": "echo custom-remover"}]}],
    }}), encoding="utf-8")
    monkeypatch.setattr(hook_infra_installer, "probe_host",
                        lambda *args, **kwargs: {"version": "2.1.72", "events": None})
    result = hook_infra_installer.install(
        tmp_path, "claude", FRAMEWORK, enable_claude_worktree_cleanup=True,
        enable_tool_hooks=change == "unrelated_tool_matcher",
    )
    assert result["status"] == "installed"
    settings = json.loads(path.read_text(encoding="utf-8"))
    configured = settings["hooks"]
    if change == "removed_custom_remover":
        configured["WorktreeRemove"].pop(0)
    elif change == "unrelated_tool_matcher":
        configured["PreToolUse"][0]["matcher"] = "Bash"
    elif change == "wrong_cleanup_matcher":
        configured["PostToolUse"][0]["matcher"] = "Bash"
    elif change == "duplicate_cleanup":
        configured["PostToolUse"].append(configured["PostToolUse"][0])
    elif change == "disabled_hooks":
        settings["disableAllHooks"] = True
    path.write_text(json.dumps(settings), encoding="utf-8")

    report = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK,
                                           detected_versions={"claude": host_version})
    hooks = report["platforms"]["claude_code"]["extended_hooks"]
    for hook in ("WorktreeRemove", "PostToolUse:ExitWorktree"):
        assert hooks[hook]["installed"] == expected
        assert hooks[hook]["triggered"] == hooks[hook]["effective"] == "UNKNOWN"
        assert hooks[hook]["adapter_observation_count"] is None
    assert hooks["PostToolUse"]["installed"] == ("PASS" if change == "unrelated_tool_matcher" else "FAIL")


def test_cli_hooks_json(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "governance_tools.adoption_doctor", "--repo", str(tmp_path),
                           "--framework-root", str(FRAMEWORK), "--hooks", "--json"],
                          cwd=FRAMEWORK, capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)["hook_diagnostics"]
    assert len(result["platforms"]) == 6
    assert isinstance(result["measured_elapsed_ms"], float)


def test_codex_timeout_is_unknown(tmp_path, monkeypatch):
    from governance_tools import codex_hook_trust_status

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("codex", 2)

    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", timeout)
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert result["platforms"]["codex"]["trusted_or_loaded"] == "UNKNOWN"
    assert "unavailable" in " ".join(result["platforms"]["codex"]["reasons"])
    hooks = result["platforms"]["codex"]["hooks"]
    assert set(hooks) == {"SessionStart", "Stop"}
    assert all(hook["trusted_or_loaded"] == "UNKNOWN" for hook in hooks.values())


@pytest.mark.parametrize("malformed", [None, {}, {"hooks": None}, {"hooks": [None]},
                                       {"hooks": [{"event": "Stop"}]},
                                       {"hooks": [{"event": "Stop", "state": [], "reason": "bad"}]}])
def test_malformed_codex_trust_preserves_schema(tmp_path, monkeypatch, malformed):
    from governance_tools import codex_hook_trust_status

    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", lambda *a, **k: malformed)
    codex = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]["codex"]
    assert set(codex["hooks"]) == {"SessionStart", "Stop"}
    assert all(hook["trusted_or_loaded"] == "UNKNOWN" for hook in codex["hooks"].values())
    assert "malformed" in " ".join(codex["reasons"])


@pytest.mark.parametrize("start,stop,expected", [
    ("installed_correctly", "missing", ("PASS", "FAIL")),
    ("not_installed", "standard", ("FAIL", "PASS")),
    ("unexpected", "unexpected", ("UNKNOWN", "UNKNOWN")),
])
def test_codex_child_installation_states(tmp_path, monkeypatch, start, stop, expected):
    from governance_tools import codex_hook_trust_status, manage_agent_closeout

    original = manage_agent_closeout.get_adapter
    class CodexAdapter:
        def verify(self, *args):
            return {"installed": False, "session_start_state": start, "configuration_state": stop}

    monkeypatch.setattr(manage_agent_closeout, "get_adapter", lambda agent: CodexAdapter() if agent == "codex" else original(agent))
    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", lambda *a, **k: {"hooks": []})
    hooks = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]["codex"]["hooks"]
    assert (hooks["SessionStart"]["installed"], hooks["Stop"]["installed"]) == expected


def test_malformed_claude_lifecycle_preserves_all_platforms(tmp_path):
    path = tmp_path / '.claude/settings.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': None}]}}))
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert len(result['platforms']) == 6
    assert result['platforms']['claude_code']['hooks']['SessionStart']['installed'] == 'UNKNOWN'
    assert all('installed' in platform for platform in result['platforms'].values())


def test_claude_lifecycle_events_are_independent(tmp_path, monkeypatch):
    from governance_tools import manage_agent_closeout
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'home')
    adapter = manage_agent_closeout.get_adapter('claude')
    hook = adapter._expected_hooks(tmp_path, FRAMEWORK)['SessionEnd']
    path = tmp_path / '.claude/settings.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'hooks': {'SessionEnd': [{'hooks': [hook]}]}}))
    platform = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)['platforms']['claude_code']
    assert platform['installed'] == 'FAIL'
    assert platform['hooks']['SessionStart']['installed'] == 'FAIL'
    assert platform['hooks']['SessionEnd']['installed'] == 'PASS'
    assert platform['hooks']['PreToolUse']['installed'] == 'FAIL'
    assert platform['hooks']['PostToolBatch']['installed'] == 'FAIL'


def _bound_evidence(root, provider="codex"):
    from runtime_hooks.core._canonical_closeout import write_session_envelope
    from governance_tools.session_closeout_entry import _write_closeout_receipt

    sid = "session-123"
    write_session_envelope(sid, root, provider=provider, started_at="2026-12-03T00:00:00Z", repo_head_before="fixture")
    runtime = root / "artifacts/runtime"
    closeout = runtime / "closeouts" / f"{sid}.json"
    closeout.parent.mkdir(parents=True)
    closeout.write_text(json.dumps({"session_id": sid, "closeout_status": "valid"}), encoding="utf-8")
    completion = runtime / "closeout-completions" / f"{sid}.json"
    completion.parent.mkdir(parents=True)
    completion.write_text(json.dumps({"session_id": sid,
        "required_artifacts": [str(closeout.relative_to(root))],
        "canonical_closeout_sha256": hashlib.sha256(closeout.read_bytes()).hexdigest()}), encoding="utf-8")
    agent_id = {"github-copilot": "copilot_cli", "vscode": "vscode_copilot"}.get(provider, provider)
    receipt = _write_closeout_receipt(root, agent_id=agent_id, trigger_mode="native_hook",
        entrypoint="governance_tools.session_closeout_entry", exit_code=0,
        closeout_artifact_path=str(closeout), memory_eligibility_evaluated=True,
        memory_write_required=False, memory_write_performed=False,
        memory_eligibility_reason="not_required", session_id=sid,
        hook_outcome={"ok": True, "gate_blocked": False, "errors": []})
    return sid, completion, closeout, receipt


@pytest.mark.parametrize("provider,platform,start_event,end_event", [
    ("codex", "codex", "SessionStart", "Stop"),
    ("github-copilot", "copilot_cli", "sessionStart", "sessionEnd"),
    ("vscode", "vscode_copilot", "sessionStart", "Stop"),
])
def test_session_artifacts_prove_the_artifact_chain_without_proving_native_dispatch(tmp_path, provider, platform, start_event, end_event):
    sid, _, _, _ = _bound_evidence(tmp_path, provider)
    hooks = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"][platform]["hooks"]
    assert tuple(hooks[start_event][key] for key in ("triggered", "executed", "delivered", "effective")) == ("UNKNOWN",) * 4
    assert "Session envelope validated" in " ".join(hooks[start_event]["reasons"])
    assert tuple(hooks[end_event][key] for key in ("triggered", "executed", "effective")) == ("UNKNOWN",) * 3
    assert "Bound closeout completion admitted with a receipt labeled native_hook" in " ".join(hooks[end_event]["reasons"])


def test_root_bound_session_envelope_from_direct_writer_is_not_native_evidence(tmp_path, monkeypatch):
    from runtime_hooks.core._canonical_closeout import write_session_envelope

    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    root = tmp_path.resolve()
    subprocess.run(["git", "init", "--quiet", str(root)], check=True, capture_output=True)
    sid = "direct-root-bound-session"
    envelope = write_session_envelope(sid, root, provider="codex", bound_consumer_root=root)
    assert envelope["schema_version"] == "1.1"
    report = adoption_doctor.diagnose_hooks(root, FRAMEWORK, sid)
    start = report["platforms"]["codex"]["hooks"]["SessionStart"]
    assert "Session envelope validated" in " ".join(start["reasons"])
    assert tuple(start[key] for key in ("triggered", "executed", "delivered", "effective")) == ("UNKNOWN",) * 4


def test_simplified_envelope_is_rejected(tmp_path):
    sid, _, _, _ = _bound_evidence(tmp_path)
    path = tmp_path / "artifacts/runtime/sessions" / sid / "session-envelope.json"
    path.write_text(json.dumps({"session_id": sid, "provider": "codex"}), encoding="utf-8")
    start = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"]["codex"]["hooks"]["SessionStart"]
    assert (start["triggered"], start["executed"]) == ("UNKNOWN", "UNKNOWN")
    assert "Session envelope validated" not in " ".join(start["reasons"])


@pytest.mark.parametrize("provider,platform", [("claude", "claude_code"), ("gemini", "gemini")])
def test_checkpoint_closeout_does_not_prove_hook(tmp_path, provider, platform):
    sid, _, _, _ = _bound_evidence(tmp_path, provider)
    hooks = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"][platform]["hooks"]
    assert hooks["SessionStart"]["executed"] == "UNKNOWN"
    assert "Session envelope validated" in " ".join(hooks["SessionStart"]["reasons"])
    assert tuple(hooks["SessionEnd"][key] for key in ("triggered", "executed", "effective")) == ("UNKNOWN",) * 3
    assert "checkpoint-only" in " ".join(hooks["SessionEnd"]["reasons"])


@pytest.mark.parametrize("provider,platform,event", [("codex", "codex", "Stop"),
    ("github-copilot", "copilot_cli", "sessionEnd"), ("vscode", "vscode_copilot", "Stop")])
@pytest.mark.parametrize("field,value", [("trigger_mode", "wrapper"), ("trigger_mode", "manual_fallback"),
    ("agent_id", "wrong-agent")])
def test_receipt_rejects_non_native_or_wrong_agent(tmp_path, provider, platform, event, field, value):
    sid, _, _, receipt = _bound_evidence(tmp_path, provider)
    data = json.loads(receipt.read_text(encoding="utf-8"))
    data[field] = value
    receipt.write_text(json.dumps(data), encoding="utf-8")
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"][platform]["hooks"][event]
    assert end["effective"] == "UNKNOWN"
    assert "Bound closeout completion is not admitted" in " ".join(end["reasons"])


@pytest.mark.parametrize("provider,platform,event", [("github-copilot", "copilot_cli", "sessionEnd"),
    ("vscode", "vscode_copilot", "Stop")])
def test_codex_receipt_does_not_validate_copilot(tmp_path, provider, platform, event):
    sid, _, _, receipt = _bound_evidence(tmp_path, provider)
    data = json.loads(receipt.read_text(encoding="utf-8"))
    data["agent_id"] = "codex"
    receipt.write_text(json.dumps(data), encoding="utf-8")
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"][platform]["hooks"][event]
    assert end["effective"] == "UNKNOWN"
    assert "Bound closeout completion is not admitted" in " ".join(end["reasons"])


def test_receipt_directory_error_does_not_promote(tmp_path, monkeypatch):
    sid, _, _, receipt = _bound_evidence(tmp_path)
    original_glob = Path.glob
    def failing_glob(path, pattern):
        if path == receipt.parent:
            raise OSError("receipt directory unavailable")
        return original_glob(path, pattern)
    monkeypatch.setattr(Path, "glob", failing_glob)
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"]["codex"]["hooks"]["Stop"]
    assert end["effective"] == "UNKNOWN"
    assert "Receipt lookup unavailable" in " ".join(end["reasons"])


def test_receipt_symlink_outside_directory_is_not_admitted(tmp_path):
    sid, _, _, receipt = _bound_evidence(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_bytes(receipt.read_bytes())
    receipt.unlink()
    try:
        receipt.symlink_to(outside)
    except OSError:
        pytest.skip("creating symlinks is not permitted")
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"]["codex"]["hooks"]["Stop"]
    assert end["effective"] == "UNKNOWN"
    assert "Bound closeout completion is not admitted" in " ".join(end["reasons"])


def test_receipt_resolving_outside_directory_is_not_admitted(tmp_path, monkeypatch):
    sid, _, _, receipt = _bound_evidence(tmp_path)
    original_resolve = Path.resolve
    def resolve_outside(path, *args, **kwargs):
        if path == receipt:
            return tmp_path / "outside.json"
        return original_resolve(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", resolve_outside)
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"]["codex"]["hooks"]["Stop"]
    assert end["effective"] == "UNKNOWN"
    assert "Bound closeout completion is not admitted" in " ".join(end["reasons"])


def test_session_id_path_traversal_rejected(tmp_path):
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, '../evil')
    assert 'Invalid session_id' in ' '.join(result['reasons'])
    assert result['platforms']['claude_code']['hooks']['SessionStart']['triggered'] == 'UNKNOWN'
    assert adoption_doctor.build_parser().parse_args(['--session-id', '../evil']).session_id == '../evil'


def test_memory_delivery_detected_in_hook_config(tmp_path, monkeypatch):
    monkeypatch.delenv('AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY', raising=False)
    path = tmp_path / '.github/hooks/example.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'env': {'AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY': '1'}}))
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert result['memory_delivery_enabled'] is True
    assert result['memory_delivery_sources'] == [str(path)]


def test_memory_delivery_detected_as_local_opt_in_without_runtime_claim(tmp_path, monkeypatch):
    from runtime_hooks.core._bound_session_start import MEMORY_DELIVERY_OPT_IN, memory_delivery_opt_in_path

    monkeypatch.delenv('AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY', raising=False)
    subprocess.run(['git', '-C', str(tmp_path), 'init'], check=True, capture_output=True)
    switch = memory_delivery_opt_in_path(tmp_path, 'codex')
    switch.write_bytes(MEMORY_DELIVERY_OPT_IN)
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert result['memory_delivery_enabled'] is True
    assert result['memory_delivery_sources'] == [str(switch)]
    assert result['platforms']['codex']['hooks']['SessionStart']['delivered'] == 'UNKNOWN'


@pytest.mark.parametrize('config', ['.claude/settings.local.json', '.gemini/settings.json'])
def test_memory_delivery_additional_config(tmp_path, monkeypatch, config):
    monkeypatch.delenv('AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY', raising=False)
    path = tmp_path / config
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'env': {'AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY': '1'}}))
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert str(path) in result['memory_delivery_sources']


@pytest.mark.parametrize("extra", [{"asyncRewake": True}, {"args": []}])
def test_claude_only_hook_fields(tmp_path, monkeypatch, extra):
    from governance_tools import manage_agent_closeout

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    for agent in ("claude", "gemini"):
        adapter = manage_agent_closeout.get_adapter(agent)
        path = tmp_path / f".{agent}/settings.json"
        path.parent.mkdir()
        hook = {**adapter._expected_hooks(tmp_path, FRAMEWORK)["SessionStart"], **extra}
        path.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}), encoding="utf-8")

    platforms = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]
    assert platforms["gemini"]["hooks"]["SessionStart"]["installed"] == "PASS"
    assert platforms["claude_code"]["hooks"]["SessionStart"]["installed"] == "FAIL"


def test_session_start_delivery_and_gemini_aggregate(tmp_path):
    platforms = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)['platforms']
    for name in ('claude_code', 'gemini'):
        assert platforms[name]['hooks']['SessionStart']['delivered'] == 'UNKNOWN'
    gemini = platforms['gemini']
    states = [hook['installed'] for hook in gemini['hooks'].values()]
    assert gemini['installed'] == ('FAIL' if 'FAIL' in states else 'PASS' if all(x == 'PASS' for x in states) else 'UNKNOWN')
    assert gemini['reasons'] == [reason for hook in gemini['hooks'].values() for reason in hook['reasons']]


def test_vscode_stop_only_does_not_fail_session_start(tmp_path):
    path = tmp_path / '.github/hooks/ai-governance-vscode.json'
    path.parent.mkdir(parents=True)
    path.write_text((FRAMEWORK / 'governance/copilot-hooks-vscode-template.json').read_text(encoding='utf-8'))
    start = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)['platforms']['vscode_copilot']['hooks']['sessionStart']
    assert start['installed'] == 'UNKNOWN'


@pytest.mark.parametrize("case", ["completion_blocked", "legacy_failed", "missing_marker", "non_hex", "mismatch", "missing_closeout", "missing_receipt", "closeout_invalid", "receipt_blocked", "blocked_and_admitted"])
def test_session_bound_rejects_invalid_evidence(tmp_path, case):
    sid, completion, closeout, receipt = _bound_evidence(tmp_path)
    marker = json.loads(completion.read_text(encoding="utf-8"))
    if case == "completion_blocked": marker["gate_blocked"] = True
    if case == "legacy_failed": marker["status"] = "failed"
    if case == "missing_marker": marker.pop("canonical_closeout_sha256")
    if case == "non_hex": marker["canonical_closeout_sha256"] = "abc123"
    if case == "mismatch": marker["canonical_closeout_sha256"] = "0" * 64
    if case == "missing_closeout": closeout.unlink()
    if case == "missing_receipt": receipt.unlink()
    if case == "closeout_invalid":
        closeout.write_text(json.dumps({"session_id": sid, "closeout_status": "invalid"}), encoding="utf-8")
        marker["canonical_closeout_sha256"] = hashlib.sha256(closeout.read_bytes()).hexdigest()
    if case in ("receipt_blocked", "blocked_and_admitted"):
        data = json.loads(receipt.read_text(encoding="utf-8"))
        data["hook_outcome"]["gate_blocked"] = True
        target = receipt if case == "receipt_blocked" else receipt.parent / "blocked.json"
        target.write_text(json.dumps(data), encoding="utf-8")
    completion.write_text(json.dumps(marker), encoding="utf-8")
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)["platforms"]["codex"]["hooks"]["Stop"]
    assert end["effective"] == "UNKNOWN"
    assert "Bound closeout completion is not admitted" in " ".join(end["reasons"])


@pytest.mark.parametrize("payload,expected,events", [
    ({"ai-governance-hook-infra": {"Stop": [{"command": "python runtime_hooks/adapters/antigravity/stop.py"}]}}, "PASS", ["Stop"]),
    ({"custom": {"enabled": False, "Stop": [{"command": "python shared_tool_hook.py"}]}}, "FAIL", []),
    ({"custom": {"Stop": [{"command": "python unrelated.py"}]}}, "FAIL", []),
])
def test_antigravity_named_hooks(tmp_path, payload, expected, events):
    path = tmp_path / ".agents/hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps(payload), encoding="utf-8")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]["antigravity"]
    assert (result["installed"], result["events"]) == (expected, events)


@pytest.mark.parametrize("data", [b"\xef\xbb\xbf{}", b"{broken"])
def test_antigravity_invalid_json_fails(tmp_path, data):
    path = tmp_path / ".agents/hooks.json"
    path.parent.mkdir()
    path.write_bytes(data)
    assert adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]["antigravity"]["installed"] == "FAIL"


@pytest.mark.parametrize("event,command,reason", [
    ("SessionStart", "python runtime_hooks/adapters/antigravity/session_start.py", "--project-root"),
    ("SessionStart", "python runtime_hooks/adapters/antigravity/session_start.py --project-root wrong", "--project-root"),
    ("PreToolUse", "python runtime_hooks/adapters/shared_tool_hook.py --platform antigravity", "--event"),
    ("PreToolUse", "python runtime_hooks/adapters/shared_tool_hook.py --platform wrong --event pre_tool_use", "--platform"),
])
def test_antigravity_invalid_required_arguments(tmp_path, event, command, reason):
    handlers = [{"command": command}]
    entries = [{"matcher": "*", "hooks": handlers}] if event == "PreToolUse" else handlers
    path = tmp_path / ".agents/hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"governance": {event: entries}}), encoding="utf-8")
    status, message, _ = adoption_doctor._antigravity_installation(tmp_path)
    assert status == "FAIL"
    assert reason in message


@pytest.mark.parametrize("event,entries", [
    ("SessionStart", [{"matcher": "*", "hooks": [{"command": "python example.py"}]}]),
    ("PreToolUse", [{"command": "python example.py"}]),
    ("Stop", {"command": "python example.py"}),
])
def test_antigravity_malformed_event_shape(tmp_path, event, entries):
    path = tmp_path / ".agents/hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"governance": {event: entries}}), encoding="utf-8")
    assert adoption_doctor._antigravity_installation(tmp_path)[0] == "FAIL"


def test_antigravity_quoted_paths_and_valid_flags(tmp_path):
    repo = tmp_path / "repo with spaces"
    path = repo / ".agents/hooks.json"
    path.parent.mkdir(parents=True)
    start = f'python "C:\\framework with spaces\\runtime_hooks\\adapters\\antigravity\\session_start.py" --project-root "{repo}"'
    tool = 'python "C:\\framework with spaces\\runtime_hooks\\adapters\\shared_tool_hook.py" --platform antigravity --event pre_tool_use'
    path.write_text(json.dumps({"governance": {"SessionStart": [{"command": start}], "PreToolUse": [{"matcher": "*", "hooks": [{"command": tool}]}]}}), encoding="utf-8")
    status, _, events = adoption_doctor._antigravity_installation(repo)
    assert status == "PASS"
    assert events == ["SessionStart", "PreToolUse"]


@pytest.mark.parametrize("platform,version,status,compatible", [
    ("codex", "0.170.0", "DETECTED", None), ("claude", "2.0.9", "DETECTED", None),
    ("copilot", "not a version", "UNKNOWN", None), ("vscode", None, "UNKNOWN", None),
    ("antigravity", "1.4.9", "DETECTED", None), ("vscode", "1.140.0", "DETECTED", None),
])
def test_platform_version_compatibility(platform, version, status, compatible):
    result = adoption_doctor.evaluate_platform_version_compatibility(platform, version)
    assert (result["status"], result["compatible"]) == (status, compatible)


def test_diagnose_version_compatibility_injected_and_unprobed(tmp_path):
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, detected_versions={"codex": "0.169.9"})
    assert result["version_compatibility"]["codex"]["status"] == "DETECTED"
    assert result["version_compatibility"]["codex"]["compatible"] is None
    assert result["version_compatibility"]["claude"]["compatible"] is None


def test_hook_observations_excludes_alternative_latency(tmp_path):
    session = tmp_path / "artifacts/runtime/hook-observations/session-123"
    session.mkdir(parents=True)
    base = {"platform": "antigravity", "event": "post_tool_use", "tool_name": "invoke_subagent", "handler_elapsed_ms": 10}
    (session / "tool-events.jsonl").write_text(json.dumps(base) + "\n", encoding="utf-8")
    alternative = {**base, "source": "post_tool_use_alternative", "event": "subagent_tool_observed"}
    rows = [alternative, {**alternative, "tool_name": "send_message", "handler_elapsed_ms": 2},
            {**alternative, "handler_elapsed_ms": 3}, {"handler_elapsed_ms": 4}]
    (session / "subagent-events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    obs = adoption_doctor._hook_observations(tmp_path, "session-123")
    assert obs["total_overhead_ms"] == 19
    assert obs["timed_invocations"] == 4
    assert obs["files"]["subagent-events.jsonl"]["count"] == 4
    assert obs["files"]["subagent-events.jsonl"]["deduped_alternative_count"] == 1
    assert obs["files"]["subagent-events.jsonl"]["excluded_duplicate_ms"] == 10


def test_hook_observation_stats_do_not_promote_closeout(tmp_path):
    session = tmp_path / "artifacts/runtime/hook-observations/session-123"
    session.mkdir(parents=True)
    for name, values in {"tool-events.jsonl": [1, 3], "subagent-events.jsonl": [2, 4], "invocation-events.jsonl": [5, 7]}.items():
        (session / name).write_text("".join(json.dumps({"handler_elapsed_ms": value}) + "\n" for value in values), encoding="utf-8")
    (session / "antigravity-stop.json").write_text(json.dumps({"handler_elapsed_ms": 8}), encoding="utf-8")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, "session-123")
    obs = result["hook_observations"]
    assert obs["session_id"] == "session-123"
    assert obs["files"]["tool-events.jsonl"] == {"count": 2, "total_ms": 4, "avg_ms": 2, "max_ms": 3, "p50_ms": 2, "p95_ms": 2.9}
    assert obs["files"]["subagent-events.jsonl"] == {"count": 2, "total_ms": 6, "avg_ms": 3, "max_ms": 4, "p50_ms": 3, "p95_ms": 3.9, "deduped_alternative_count": 0, "excluded_duplicate_ms": 0}
    assert obs["files"]["invocation-events.jsonl"] == {"count": 2, "total_ms": 12, "avg_ms": 6, "max_ms": 7, "p50_ms": 6, "p95_ms": 6.9}
    assert obs["files"]["antigravity-stop.json"] == {"count": 1, "total_ms": 8, "avg_ms": 8, "max_ms": 8, "p50_ms": 8, "p95_ms": 8}
    assert obs["total_overhead_ms"] == 30
    assert all(platform["effective"] == "UNKNOWN" for platform in result["platforms"].values())
    assert adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["hook_observations"]["session_id"] == "session-123"


def test_observation_resolved_escape_is_refused(tmp_path, monkeypatch):
    root = tmp_path / "artifacts/runtime/hook-observations"
    session = root / "session-123"
    session.mkdir(parents=True)
    path = session / "tool-events.jsonl"
    path.write_text('{"handler_elapsed_ms": 100}', encoding="utf-8")
    original = Path.resolve
    def escaped(self, *args, **kwargs):
        if self == path:
            return tmp_path.parent / "outside.jsonl"
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", escaped)
    obs = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, "session-123")["hook_observations"]
    assert "tool-events.jsonl" not in obs["files"]
    assert obs["total_overhead_ms"] == 0
    assert "escapes" in " ".join(obs["issues"])


def test_new_observation_files_percentiles_and_deduplication(tmp_path):
    session = tmp_path / "artifacts/runtime/hook-observations/session-123"
    session.mkdir(parents=True)
    names = ("permission-events.jsonl", "compact-events.jsonl", "task-events.jsonl",
             "worktree-events.jsonl", "config-events.jsonl", "error-events.jsonl")
    for name in names:
        rows = [{"handler_elapsed_ms": 1}, {"handler_elapsed_ms": 3},
                {"handler_elapsed_ms": 100, "source": "post_tool_use_alternative"}]
        (session / name).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, "session-123")
    obs = result["hook_observations"]
    for name in names:
        assert obs["files"][name] == {"count": 3, "total_ms": 104, "avg_ms": 104 / 3,
                                      "max_ms": 100, "p50_ms": 3, "p95_ms": pytest.approx(90.3)}
    assert obs["total_events"] == 18
    assert obs["total_overhead_ms"] == 624
    assert obs["overall_p50_ms"] == 3
    assert obs["overall_p95_ms"] == 100
    assert obs["note"] == "Telemetry is observational and does not establish formal closeout."
    assert all(platform["effective"] == "UNKNOWN" for platform in result["platforms"].values())


@pytest.mark.parametrize("copilot,local,mode", [
    (True, False, "copilot_harness"), (False, True, "local_harness"),
    (True, True, "dual_overlap_warning"), (False, False, "none"),
])
def test_vscode_harness_modes(tmp_path, copilot, local, mode):
    hooks = tmp_path / ".github/hooks"
    hooks.mkdir(parents=True)
    if copilot:
        (hooks / "ai-governance-hook-infra.json").write_text("{}", encoding="utf-8")
    if local:
        (hooks / "ai-governance-vscode-infra.json").write_text("{}", encoding="utf-8")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["vscode_harness"]
    assert result["mode"] == mode
    assert ("twice" in result["warning"]) if copilot and local else result["warning"] is None
    assert result["evidence_level"] == "config_only"
    assert result["claim_boundary"] == "File presence reflects configuration only; actual runtime harness requires live session evidence."
    assert result["observed_runtime_platforms"] == []


@pytest.mark.parametrize("platform,level", [("copilot", "config_only"), ("vscode", "config_and_observation")])
def test_vscode_harness_runtime_platforms(tmp_path, platform, level):
    session = tmp_path / "artifacts/runtime/hook-observations/session-123"
    session.mkdir(parents=True)
    (session / "tool-events.jsonl").write_text(json.dumps({"platform": platform}) + "\n", encoding="utf-8")
    (session / "subagent-events.jsonl").write_text(json.dumps({"platform": "claude"}) + "\n", encoding="utf-8")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, "session-123")["vscode_harness"]
    assert result["evidence_level"] == level
    assert result["observed_runtime_platforms"] == sorted(["claude", platform])


def test_vscode_harness_other_runtime_platform_does_not_upgrade(tmp_path):
    session = tmp_path / "artifacts/runtime/hook-observations/session-123"
    session.mkdir(parents=True)
    (session / "subagent-events.jsonl").write_text(json.dumps({"platform": "claude"}) + "\n", encoding="utf-8")
    result = adoption_doctor._vscode_harness(tmp_path)
    assert result["evidence_level"] == "config_only"
    assert result["observed_runtime_platforms"] == ["claude"]


@pytest.mark.parametrize("version,status,compatible", [
    ("codex-cli 0.173.0-alpha.4.1", "PRERELEASE_UNVERIFIED", None),
    ("0.169.9-alpha.1", "PRERELEASE_UNVERIFIED", None),
    ("v0.170.0+build.1", "DETECTED", None),
    ("not a version", "UNKNOWN", None),
])
def test_version_with_prefix_and_suffix(version, status, compatible):
    result = adoption_doctor.evaluate_platform_version_compatibility("codex", version)
    assert (result["status"], result["compatible"]) == (status, compatible)


def test_probed_codex_extended_events_keep_config_trust_and_observation_separate(tmp_path, monkeypatch):
    from governance_tools import codex_hook_trust_status

    framework = tmp_path / "framework"
    adapter = framework / "runtime_hooks/adapters/shared_error_hook.py"
    adapter.parent.mkdir(parents=True)
    adapter.touch()
    path = tmp_path / ".codex/hooks.json"
    path.parent.mkdir()
    handler = {"type": "command", "command": f'python "{adapter.as_posix()}" --platform codex --event interrupt'}
    path.write_text(json.dumps({"hooks": {"Interrupt": [{"hooks": [handler]}]}}), encoding="utf-8")
    probe = adoption_doctor.probe_hosts()
    probe["codex"] = {"version": "0.171.0-alpha.13", "events": {"Interrupt"}, "source": "codex"}
    monkeypatch.setattr(adoption_doctor, "probe_hosts", lambda **_: probe)
    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", lambda *_, **__: {"hooks": [
        {"event": "Interrupt", "group_index": 0, "hook_index": 0, "adopted": False,
         "state": "installed_untrusted", "reason": "Trust has not been granted"}
    ]})
    observations = tmp_path / "artifacts/runtime/hook-observations/sample"
    observations.mkdir(parents=True)
    (observations / "error-events.jsonl").write_text(json.dumps({
        "platform": "codex", "event": "interrupt", "handler_elapsed_ms": 7,
        "session_id": "sample", "memory_delivered": True,
    }), encoding="utf-8")
    report = adoption_doctor.diagnose_hooks(tmp_path, framework, "sample")
    assert report["version_compatibility"]["codex"]["native_config_events"] == ["Interrupt"]
    interrupt = report["platforms"]["codex"]["extended_hooks"]["Interrupt"]
    assert interrupt["adapter_observation_count"] == 1
    assert interrupt["installed"] == "PASS"
    assert interrupt["trusted_or_loaded"] == "FAIL"
    assert [interrupt[key] for key in ("triggered", "executed", "delivered", "effective")] == [
        "UNKNOWN", "UNKNOWN", "N/A", "UNKNOWN",
    ]
    assert report["platforms"]["codex"]["extended_hooks"]["PostCompact"]["installed"] == "FAIL"


@pytest.mark.parametrize("python", ["python", "python3"])
def test_extended_installed_requires_actual_adapter_path_and_event_arguments(tmp_path, python):
    framework = tmp_path / "framework"
    tool = framework / "runtime_hooks/adapters/shared_tool_hook.py"
    tool.parent.mkdir(parents=True)
    tool.touch()
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    command = f'{python} "{tool.as_posix()}" --platform claude --event pre_tool_use'
    handler = {"type": "command", "command": command}
    path.write_text(json.dumps({"hooks": {
        "PreToolUse": [{"hooks": [handler]}],
        "PermissionRequest": [{"hooks": [handler]}],
    }}), encoding="utf-8")
    report = adoption_doctor.diagnose_hooks(tmp_path, framework, detected_versions={})
    hooks = report["platforms"]["claude_code"]["extended_hooks"]
    assert hooks["PreToolUse"]["installed"] == "PASS"
    assert hooks["PermissionRequest"]["installed"] == "FAIL"
    assert hooks["PreToolUse"]["triggered"] == "UNKNOWN"


def test_codex_advisory_observer_evidence_does_not_promote_execution(tmp_path, monkeypatch):
    from governance_tools import codex_hook_trust_status, hook_infra_installer

    observer_events = {"PostModelRequest", "SessionEnd"}
    host = {"version": "0.173.0-alpha.4.1", "events": observer_events, "source": "codex"}
    monkeypatch.setattr(hook_infra_installer, "probe_host", lambda *_, **__: host)
    monkeypatch.setattr(adoption_doctor, "probe_hosts", lambda **_: {"codex": host})
    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", lambda *_, **__: {"hooks": [
        {"event": event, "group_index": 0, "hook_index": 0, "adopted": False,
         "state": "installed_not_loaded", "reason": "Hook not loaded"}
        for event in observer_events
    ]})
    assert hook_infra_installer.install(
        tmp_path, "codex", FRAMEWORK, enable_codex_post_model_request=True,
        enable_codex_session_end=True,
    )["status"] == "installed"
    observations = tmp_path / "artifacts/runtime/hook-observations/sample"
    observations.mkdir(parents=True)
    for event, filename in {
        "post_model_request": "model-request-events.jsonl",
        "session_end": "session-lifecycle-events.jsonl",
    }.items():
        (observations / filename).write_text(json.dumps({
            "platform": "codex", "event": event, "session_id": "sample",
        }), encoding="utf-8")
    report = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, "sample")
    codex = report["platforms"]["codex"]
    assert "SessionEnd" not in codex["hooks"]  # Lifecycle closeout status belongs to Stop.
    for event in observer_events:
        row = codex["extended_hooks"][event]
        assert row["installed"] == "PASS" and row["trusted_or_loaded"] == "FAIL"
        assert row["adapter_observation_count"] == 1
        assert [row[key] for key in ("triggered", "executed", "delivered", "effective")] == [
            "UNKNOWN", "UNKNOWN", "N/A", "UNKNOWN",
        ]

    config = tmp_path / ".codex/hooks.json"
    bindings = json.loads(config.read_bytes())
    handler = bindings["hooks"]["SessionEnd"][0]["hooks"][0]
    handler["commandWindows"] = "python alternate.py"
    config.write_text(json.dumps(bindings), encoding="utf-8")
    report = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, "sample")
    assert report["platforms"]["codex"]["extended_hooks"]["SessionEnd"]["installed"] == "FAIL"
