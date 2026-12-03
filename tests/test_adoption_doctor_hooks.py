import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import adoption_doctor, model_select_hooks


FRAMEWORK = Path(__file__).resolve().parents[1]


def test_missing_hooks(tmp_path):
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    for platform in ("claude_code", "copilot_cli", "vscode_copilot", "codex", "gemini"):
        assert result["platforms"][platform]["installed"] == "FAIL"
    assert result["platforms"]["antigravity"]["installed"] == "UNKNOWN"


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


@pytest.mark.parametrize('blocked, effective', [(False, 'PASS'), (True, 'UNKNOWN')])
def test_session_bound_evidence(tmp_path, blocked, effective):
    sid = 'session-123'
    envelope = tmp_path / 'artifacts/runtime/sessions' / sid / 'session-envelope.json'
    completion = tmp_path / 'artifacts/runtime/closeout-completions' / (sid + '.json')
    envelope.parent.mkdir(parents=True)
    completion.parent.mkdir(parents=True)
    envelope.write_text(json.dumps({'session_id': sid, 'provider': 'claude'}))
    completion.write_text(json.dumps({'session_id': sid, 'completed_at': '2026-12-03T00:00:00Z', 'required_artifacts': ['artifacts/runtime/closeouts/session-123.json'], 'canonical_closeout_sha256': 'abc123'}))
    closeout = tmp_path / 'artifacts/runtime/closeouts' / (sid + '.json')
    closeout.parent.mkdir(parents=True)
    closeout.write_text(json.dumps({'session_id': sid, 'closeout_status': 'valid', 'gate_blocked': blocked}))
    platform = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)['platforms']['claude_code']
    start, end = platform['hooks']['SessionStart'], platform['hooks']['SessionEnd']
    assert (start['triggered'], start['executed'], start['delivered'], start['effective']) == ('PASS', 'PASS', 'UNKNOWN', 'UNKNOWN')
    assert (end['triggered'], end['executed'], end['effective']) == ((effective,) * 3)
    assert str(envelope) in ' '.join(start['reasons'])
    assert str(completion) in ' '.join(end['reasons'])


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


@pytest.mark.parametrize('config', ['.claude/settings.local.json', '.gemini/settings.json'])
def test_memory_delivery_additional_config(tmp_path, monkeypatch, config):
    monkeypatch.delenv('AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY', raising=False)
    path = tmp_path / config
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'env': {'AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY': '1'}}))
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert str(path) in result['memory_delivery_sources']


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


@pytest.mark.parametrize('case', ['completion_blocked', 'legacy_failed', 'missing_marker', 'closeout_invalid', 'receipt_blocked'])
def test_session_bound_rejects_invalid_evidence(tmp_path, case):
    sid = 'session-123'
    runtime = tmp_path / 'artifacts/runtime'
    envelope = runtime / 'sessions' / sid / 'session-envelope.json'
    completion = runtime / 'closeout-completions' / (sid + '.json')
    closeout = runtime / 'closeouts' / (sid + '.json')
    for path in (envelope, completion, closeout):
        path.parent.mkdir(parents=True, exist_ok=True)
    envelope.write_text(json.dumps({'session_id': sid, 'provider': 'claude'}))
    marker = {'session_id': sid, 'canonical_closeout_sha256': 'abc'}
    record = {'session_id': sid, 'closeout_status': 'valid'}
    if case == 'completion_blocked': marker['gate_blocked'] = True
    if case == 'legacy_failed': marker['status'] = 'failed'
    if case == 'missing_marker': marker.pop('canonical_closeout_sha256')
    if case == 'closeout_invalid': record['closeout_status'] = 'invalid'
    if case == 'receipt_blocked':
        receipt = runtime / 'closeout-receipts/closeout_receipt_test.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({'session_id': sid, 'hook_outcome': {'gate_blocked': True}}))
    completion.write_text(json.dumps(marker))
    closeout.write_text(json.dumps(record))
    end = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK, sid)['platforms']['claude_code']['hooks']['SessionEnd']
    assert end['effective'] == 'UNKNOWN'
