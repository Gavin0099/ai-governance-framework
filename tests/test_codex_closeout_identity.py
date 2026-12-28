"""Concurrent-session regression through the real closeout entry and core."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.test_shared_closeout_ownership import (
    inputs, owner, prepare, repo as protected_repo, sha, start_session,
)
from governance_tools import shared_closeout_ownership as ownership
from governance_tools.test_result_ingestor import ingest_test_results

from runtime_hooks.adapters.codex.session_start import run as start
from runtime_hooks.core._canonical_closeout import (
    read_session_envelope, write_candidate, write_session_envelope,
)
from governance_tools.session_end_hook import run_session_end_hook

ENTRY = Path(__file__).resolve().parents[1] / 'governance_tools/session_closeout_entry.py'


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'concurrent repo'
    subprocess.run(['git', 'init', str(root)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(root), '-c', 'user.name=Fixture', '-c',
                    'user.email=fixture@example.test', 'commit', '--allow-empty', '-m', 'fixture'],
                   check=True, capture_output=True)
    (root / 'AGENTS.md').write_text('# fixture governance root\n')
    (root / 'governance').mkdir()
    (root / 'evidence.txt').write_text('isolated evidence')
    for sid in ('session-A', 'session-B'):
        start({'hook_event_name':'SessionStart', 'source':'startup', 'session_id':sid, 'cwd':str(root)}, root)
    select_content(root, 'session-B')
    return root


def select_content(root, sid):
    write_candidate(sid, root, {'task_intent':sid+' task', 'work_summary':'Inspected evidence.txt for '+sid,
        'tools_used':['inspect'], 'artifacts_referenced':['evidence.txt'], 'open_risks':[]})
    (root / 'artifacts/session-closeout.txt').write_text(
        f'TASK_INTENT: {sid} task\nWORK_COMPLETED: Inspected evidence.txt for {sid}\n'
        'FILES_TOUCHED: evidence.txt\nCHECKS_RUN: NONE\nOPEN_RISKS: NONE\n'
        'NOT_DONE: NONE\nRECOMMENDED_MEMORY_UPDATE: NO_UPDATE\n')


def snapshot(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
            for sub in ('artifacts','memory') for p in (root/sub).rglob('*') if p.is_file()}


def invoke(root, payload, *extra):
    return subprocess.run([sys.executable, str(ENTRY), '--project-root', str(root), '--agent-id',
        'codex', '--format', 'json', '--no-ledger-write', *extra], input=payload,
        capture_output=True, text=True, encoding='utf-8',
        env={**os.environ, 'PYTHONIOENCODING':'utf-8'}, timeout=45)


@pytest.mark.parametrize('payload', ['', '{broken', '{}', '[]', '{"session_id":null}',
                                     '{"session_id":" "}', '{"session_id":"../session-B"}',
                                     '{"session_id":"COM1"}'])
def test_missing_or_invalid_codex_identity_cannot_consume_B(repo, payload):
    before = snapshot(repo)
    result = invoke(repo, payload)
    assert result.returncode == 1
    assert json.loads(result.stdout)['ok'] is False
    assert snapshot(repo) == before


def test_legacy_core_fallback_cannot_consume_B(repo):
    before = snapshot(repo)
    with pytest.raises(ValueError, match='shared fallback is ambiguous'):
        run_session_end_hook(repo, hook_session_id=None, ledger_write_allowed=False)
    assert snapshot(repo) == before


@pytest.mark.parametrize('manual', [False, True])
def test_explicit_A_ignores_B_pointer_and_links_receipt_to_HEAD(protected_repo, manual):
    repo = protected_repo
    prepare(repo, 'session-A')
    start({'hook_event_name':'SessionStart', 'source':'startup', 'session_id':'session-B', 'cwd':str(repo)}, repo)
    write_candidate('session-B', repo, {'task_intent':'B', 'work_summary':'B',
        'tools_used':[], 'artifacts_referenced':[], 'open_risks':[]})
    # The pointer still selects B; explicit A must be the only consumed session.
    result = invoke(repo, '' if manual else '{"session_id":"session-A"}',
                    *(['--session-id', 'session-A'] if manual else []))
    assert result.returncode == 0, result.stderr + result.stdout
    data = json.loads(result.stdout)
    assert data['session_id'] == 'session-A'
    assert data['closeout_status'] == 'valid'
    assert (repo/'artifacts/runtime/closeout-completions/session-A.json').exists()
    assert not (repo/'artifacts/runtime/closeout-completions/session-B.json').exists()
    receipt = json.loads(Path(data['closeout_receipt_artifact']).read_text(encoding='utf-8'))
    head = subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
    assert receipt['linked_head_commit'] == head


def test_conflicting_explicit_identity_is_rejected_without_writes(repo):
    before = snapshot(repo)
    result = invoke(repo, '{"session_id":"session-A"}', '--session-id', 'session-B')
    assert result.returncode == 1
    assert 'conflicts' in json.loads(result.stdout)['error']
    assert snapshot(repo) == before


def test_non_codex_fallback_remains_compatible(repo):
    write_session_envelope('legacy-session', repo, provider='test')
    select_content(repo, 'legacy-session')
    result = run_session_end_hook(repo, ledger_write_allowed=False)
    assert result['session_id'] == 'legacy-session'
    assert result['closeout_status'] == 'valid'


def test_manual_codex_command_requires_explicit_identity(tmp_path):
    from governance_tools.manage_agent_closeout import _manual_closeout_cmd
    assert '--session-id <SESSION_ID>' in _manual_closeout_cmd(tmp_path, 'codex')
    assert '--session-id' not in _manual_closeout_cmd(tmp_path, 'claude')


def test_unprepared_codex_smoke_is_not_R2_activation(repo):
    result = subprocess.run([
        sys.executable, '-m', 'governance_tools.manage_agent_closeout',
        '--project-root', str(repo), '--format', 'json', 'smoke', '--agent', 'codex',
    ], capture_output=True, text=True, encoding='utf-8',
        env={**os.environ, 'PYTHONIOENCODING':'utf-8',
             'AI_GOVERNANCE_FRAMEWORK_ROOT':str(ENTRY.parent.parent)}, timeout=45)
    # The legacy smoke authors no R2 ownership; deployment requires a separate
    # preparation/activation slice. It must not silently bypass protected main.
    assert result.returncode != 0, result.stdout
    assert not (repo/'artifacts/runtime/shared-closeout/owner.json').exists()
    assert not (repo/'artifacts/runtime/closeout-completions/session-A.json').exists()
    assert not (repo/'artifacts/runtime/closeout-completions/session-B.json').exists()
CALENDAR_CHECK = (
    'External tester ran python -B -m pytest -q test_calendar.py --junitxml test-results/calendar.xml '
    '-p no:cacheprovider; 7 passed'
)


def prepare_with_tool_inventory(root, sid, version, tools_used, *, test_report=False):
    candidate, raw, text = inputs(root, sid, version)
    fields = {**json.loads(raw), 'tools_used': tools_used}
    if test_report:
        fields['artifacts_referenced'].append('test-results/calendar.xml')
        fields['work_summary'] = 'Inspected evidence.txt and the external tester report calendar.xml.'
        text = text.replace(
            f'WORK_COMPLETED: Inspected evidence.txt for {sid}'.encode(),
            f"WORK_COMPLETED: {fields['work_summary']}".encode(),
        ).replace(
            b'FILES_TOUCHED: evidence.txt',
            b'FILES_TOUCHED: evidence.txt, test-results/calendar.xml',
        )
        text = text.replace(b'CHECKS_RUN: NONE', f'CHECKS_RUN: {CALENDAR_CHECK}'.encode())
    raw = json.dumps(fields).encode()
    candidate['sha256'] = sha(raw)
    with ownership.execution_exclusion(root) as lease:
        generation = ownership.acquire_owner(lease, sid, candidate, sha(text))['generation']
        path = root / candidate['relative_path']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        (root / ownership.TEXT).write_bytes(text)
        ownership.confirm_prepared(lease, sid, generation)
    return path


def record_pytest_report(root):
    (root / 'test_calendar.py').write_text(
        'from datetime import date\n'
        'import pytest\n'
        '@pytest.mark.parametrize("value, expected", [("2021-01-01", 53), '
        '("2019-12-30", 1), ("2020-01-01", 1), ("2020-12-31", 53), ("2026-11-30", 49)])\n'
        'def test_boundary(value, expected):\n'
        '    assert date.fromisoformat(value).isocalendar().week == expected\n'
        'def test_invalid_input():\n'
        '    with pytest.raises(ValueError):\n'
        '        date.fromisoformat("invalid")\n'
        'def test_failure_path():\n'
        '    with pytest.raises(ValueError):\n'
        '        date.fromisoformat("2021-02-29")\n',
        encoding='utf-8',
    )
    junit = root / 'test-results/calendar.xml'
    result = subprocess.run(
        [sys.executable, '-B', '-m', 'pytest', '-q', 'test_calendar.py',
         '--junitxml', str(junit), '-p', 'no:cacheprovider'],
        cwd=root, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    normalized = ingest_test_results(junit, 'junit-xml')
    assert normalized['summary']['passed'] == 7
    latest = root / 'artifacts/runtime/test-results/latest.json'
    latest.parent.mkdir(parents=True)
    latest.write_text(json.dumps(normalized), encoding='utf-8')


def test_direct_wrapper_keeps_external_results_for_same_session_correction(protected_repo):
    root, sid = protected_repo, 'session-A'
    start_session(root, sid)
    record_pytest_report(root)
    original = prepare_with_tool_inventory(root, sid, 1, ['PyTest'], test_report=True)
    report = root / 'test-results/calendar.xml'
    frozen = original.read_bytes(), report.read_bytes()
    command = '', '--session-id', sid, '--trigger-mode', 'wrapper'
    before = snapshot(root)

    # A test report does not establish a tool call by the controller.
    rejected = invoke(root, *command)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert 'CODEX_STOP_TOOL_EVIDENCE_MISSING' in json.loads(rejected.stdout)['error']
    assert snapshot(root) == before
    assert owner(root)['state'] == 'OWNED' and owner(root)['receipt_identity'] is None

    corrected = prepare_with_tool_inventory(root, sid, 2, [], test_report=True)
    assert corrected != original and owner(root)['generation'] == 2
    assert CALENDAR_CHECK in (root / ownership.TEXT).read_text(encoding='utf-8')
    result = invoke(root, *command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert owner(root)['state'] == 'RELEASED'
    assert (original.read_bytes(), report.read_bytes()) == frozen
    canonical = json.loads((root / f'artifacts/runtime/closeouts/{sid}.json').read_bytes())
    assert canonical['closeout_status'] == 'valid'
    assert canonical['evidence_summary']['tools_used'] == []
    assert 'test-results/calendar.xml' in canonical['evidence_summary']['artifacts_referenced']
    assert (root / f'artifacts/runtime/closeout-completions/{sid}.json').is_file()
    receipt = json.loads((root / ownership._receipt_relative(owner(root))).read_bytes())
    assert receipt['session_id'] == sid and receipt['trigger_mode'] == 'wrapper'
    assert receipt['hook_outcome']['gate_blocked'] is False

    released = snapshot(root)
    replay = invoke(root, *command)
    assert replay.returncode == 1 and 'CONSUMED_SESSION' in replay.stdout
    assert snapshot(root) == released


def test_native_stop_rejects_unsupported_tool_claim_before_reservation(protected_repo):
    root = protected_repo
    sid = 'session-A'
    start_session(root, sid)
    record_pytest_report(root)
    original = prepare_with_tool_inventory(root, sid, 1, ['read', 'Pytest', 'lint'], test_report=True)
    stop_payload = dict(hook_event_name='Stop', session_id=sid, cwd=str(root), stop_hook_active=False)
    native_stop = json.dumps(stop_payload), '--trigger-mode', 'native_hook'
    before = snapshot(root)

    result = invoke(root, *native_stop)

    assert result.returncode == 1, result.stdout
    assert snapshot(root) == before, result.stdout
    assert owner(root)['state'] == 'OWNED'
    assert owner(root)['receipt_identity'] is None
    error = json.loads(result.stdout)['error']
    assert 'CODEX_STOP_TOOL_EVIDENCE_MISSING' in error
    assert 'lint, pytest' in error
    assert 'CHECKS_RUN' in error

    successor = prepare_with_tool_inventory(root, sid, 2, ['read', 'exec_command'], test_report=True)
    assert owner(root)['generation'] == 2
    assert original.is_file() and successor.is_file()
    assert CALENDAR_CHECK in (root / ownership.TEXT).read_text(encoding='utf-8')
    result = invoke(root, *native_stop)
    assert result.returncode == 0, result.stdout + result.stderr
    assert owner(root)['state'] == 'RELEASED'
    assert result.stdout == ''
    canonical = root / 'artifacts/runtime/closeouts/session-A.json'
    canonical_data = json.loads(canonical.read_bytes())
    assert canonical_data['closeout_status'] == 'valid'
    assert 'test-results/calendar.xml' in canonical_data['evidence_summary']['artifacts_referenced']
    receipt_path = root / ownership._receipt_relative(owner(root))
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt['hook_outcome']['gate_blocked'] is False
    assert receipt['daily_memory_write_status'] == 'written'
    assert receipt['daily_memory_record_identity']
    assert receipt['linked_head_commit'] == subprocess.check_output(
        ['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True,
    ).strip()

    released = snapshot(root)
    repeat = invoke(root, *native_stop)
    assert repeat.returncode == 0, repeat.stdout + repeat.stderr
    assert snapshot(root) == released

    payload = dict(hook_event_name='SessionStart', source='startup', session_id='session-B', cwd=str(root))
    incoming = subprocess.run(
        [sys.executable, '-B', '-m', 'runtime_hooks.adapters.codex.session_start',
         '--project-root', str(root), '--enable-memory-delivery', '--memory-delivery-max-chars', '1200'],
        cwd=ENTRY.parent.parent, input=json.dumps(payload),
        capture_output=True, text=True, encoding='utf-8', timeout=45,
    )
    assert incoming.returncode == 0, incoming.stdout + incoming.stderr
    start_receipt = json.loads(incoming.stderr)
    assert start_receipt['session_id'] == 'session-B'
    assert start_receipt['memory_delivery']['source'] == 'canonical_closeout'
    context = json.loads(incoming.stdout)['hookSpecificOutput']['additionalContext']
    assert sha(canonical.read_bytes()) in context


@pytest.mark.parametrize('variant', ['candidate', 'text', 'provider', 'other', 'unprepared'])
def test_native_stop_preserves_bindings_before_tool_claims(protected_repo, variant):
    root = protected_repo
    sid = 'session-A'
    start_session(root, sid)
    if variant != 'unprepared':
        candidate = prepare_with_tool_inventory(root, sid, 1, ['pytest'])
    if variant == 'candidate':
        candidate.write_bytes(candidate.read_bytes() + b' ')
    elif variant == 'text':
        text = root / ownership.TEXT
        text.write_bytes(text.read_bytes() + b' ')
    elif variant == 'provider':
        envelope = read_session_envelope(sid, root)
        binding = {**envelope['repo_binding'], 'source': 'vscode_session_start'}
        Path(envelope['artifact_path']).write_text(
            json.dumps({**envelope, 'provider': 'github-copilot-vscode', 'repo_binding': binding}),
            encoding='utf-8',
        )
    elif variant == 'other':
        sid = 'session-B'
        start_session(root, sid)
    elif variant == 'unprepared':
        with ownership.execution_exclusion(root):
            pass
    before = snapshot(root)

    payload = dict(hook_event_name='Stop', session_id=sid, cwd=str(root), stop_hook_active=False)
    result = invoke(root, json.dumps(payload), '--trigger-mode', 'native_hook')

    assert snapshot(root) == before
    if variant in {'other', 'unprepared'}:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode == 1
        error = json.loads(result.stdout)['error']
        assert ('CODEX_IDENTITY_NOT_ROOT_BOUND' if variant == 'provider' else 'PAYLOAD_MISMATCH') in error


def test_read_only_continuation_is_bound_to_the_run_state_controller(repo):
    from unittest.mock import Mock

    from governance_tools.codex_stop_controller import ActiveCheck, StopController
    from tests.test_orchestrator_packet import _compile, _route

    root = repo.resolve()
    (root / 'memory').mkdir(exist_ok=True)
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    packet = _compile((root, head), [_route('head', 'tester', 'verify_git_head', 'T0')],
                      allowed_profiles=(), controller_thread_id='session-A')
    path = Path(packet['task_packet'])
    admission = Mock()
    admission.admit.return_value = {'allowed': True, 'decision': 'finish'}
    inventory = {'stats': ActiveCheck(path, packet['packet_sha256'], head, admission)}
    before = snapshot(root)
    other = StopController(root, 'session-B', root / 'request', inventory, lambda: True)
    assert other.next_check() is None
    admission.admit.assert_not_called()
    controller = StopController(root, 'session-A', root / 'request', inventory, lambda: True)
    assert controller.next_check() == 'stats'
    admission.admit.assert_called_once_with('stats', path)
    assert snapshot(root) == before


@pytest.mark.parametrize("boundary", ["reservation", "execution"])
def test_active_check_rechecks_expiry_at_reservation_and_execution(repo, monkeypatch, boundary):
    from unittest.mock import Mock

    from governance_tools import codex_stop_controller as stop, orchestrator_dispatch as dispatch
    from tests.test_orchestrator_packet import _compile, _route

    root = repo.resolve()
    (root / "memory").mkdir(exist_ok=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    packet = _compile((root, head), [_route("head", "tester", "verify_git_head", "T0")],
                      allowed_profiles=(), controller_thread_id="session-A")
    path = Path(packet["task_packet"])
    admission = Mock()
    admission.admit.return_value = {"allowed": True, "decision": "finish"}
    inventory = {"stats": stop.ActiveCheck(path, packet["packet_sha256"], head, admission)}
    controller = stop.StopController(root, "session-A", root / "request", inventory,
                                     lambda: True, expires_at=2)
    now = 1
    launches = []
    invoke = dispatch.dispatch_task
    monkeypatch.setattr(stop, "time", lambda: now)

    def run(command, *_args, **_kwargs):
        nonlocal now
        launches.append(command)
        if boundary == "reservation":
            now = 2
        return subprocess.CompletedProcess(command, 0, head + "\n", "")

    def dispatch_task(*args, **kwargs):
        nonlocal now
        if launches and boundary == "execution":
            now = 2
        return invoke(*args, **kwargs)

    monkeypatch.setattr(dispatch, "_run_bounded_codex", run)
    monkeypatch.setattr(dispatch, "dispatch_task", dispatch_task)
    assert controller.stop({"hook_event_name": "Stop", "cwd": str(root), "session_id": "session-A",
                            "turn_id": "turn", "stop_hook_active": False})["decision"] == "block"
    result = controller.resume({"type": "item.completed", "item": {"type": "hook_prompt"}})
    assert len(launches) == 1
    attempts = result["advance"]["attempts"]
    assert [row["status"] for row in attempts] == ([] if boundary == "reservation" else ["HOLD"])
    assert not controller.request.with_name("request-0.done").exists()
