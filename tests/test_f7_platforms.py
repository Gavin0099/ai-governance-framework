from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from governance_tools import f7_platforms as platform_targets
from governance_tools import hook_infra_installer as installer


FRAMEWORK = Path(__file__).resolve().parents[1]
CLAUDE_FAILURE_EVENTS = {'PostToolUseFailure', 'StopFailure', 'Interrupt'}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / 'product'
    root.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'home')
    versions = {'claude': '2.1.335', 'copilot': '1.0.16', 'vscode': '1.143.0',
                'antigravity': '1.5.4', 'codex': '0.180.0'}
    schemas = {'codex': ['PreToolUse', 'PostToolUse', 'PostModelRequest', 'SessionEnd']}

    def probe(platform, *, native_events):
        return {'version': versions[platform], 'events': schemas.get(platform)}

    monkeypatch.setattr(installer, 'probe_host', probe)
    return root


def _config(repo, platform, data):
    path = repo / installer.LOCATIONS[platform]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True), encoding='utf-8')
    return path


@pytest.mark.parametrize(('contents', 'preview_status', 'applied_status'), [
    ('[features]\nhooks = true\n', 'missing', 'configured'),
    ('[features]\nhooks = false\n', 'disabled', 'disabled'),
    ('[features]\ncodex_hooks = false\n', 'disabled', 'disabled'),
    ('[features]\nhooks = "false"\n', 'blocked', 'blocked'),
    ('[features\nhooks = true\n', 'blocked', 'blocked'),
])
def test_codex_toml_feature_flags_control_preview_and_apply(repo, contents, preview_status, applied_status):
    if platform_targets._tomllib is None:
        pytest.skip('Requires either tomllib or tomli')
    path = repo / '.codex/config.toml'
    path.parent.mkdir()
    path.write_text(contents, encoding='utf-8')
    targets = {'codex': ['tool_hooks']}
    preview = platform_targets.reconcile(repo, FRAMEWORK, targets, codex_schema=True)
    result = platform_targets.reconcile(repo, FRAMEWORK, targets, codex_schema=True, apply=True)
    assert preview['platforms']['codex']['status'] == preview_status
    assert result['platforms']['codex']['status'] == applied_status
    assert result['complete'] is (applied_status == 'configured')
    assert (path.parent / 'hooks.json').exists() is result['complete']
    assert path.read_text(encoding='utf-8') == contents


def test_adoption_upgrades_exact_legacy_python_hooks_on_posix(repo, monkeypatch):
    targets = {'claude': ['tool_hooks']}
    monkeypatch.setattr(installer, 'os', SimpleNamespace(**{**vars(os), 'name': 'nt'}))
    first = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)
    assert first['complete']
    path = repo / '.claude/settings.json'
    assert 'python ' in path.read_text(encoding='utf-8')
    monkeypatch.setattr(installer, 'os', SimpleNamespace(**{**vars(os), 'name': 'posix'}))
    upgraded = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)
    assert upgraded['complete'] and upgraded['changed_files'] == ['.claude/settings.json']
    assert 'python3 ' in path.read_text(encoding='utf-8')
    assert platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)['changed_files'] == []


@pytest.mark.parametrize('existing', [False, True], ids=['empty-repo', 'unmanaged-settings'])
def test_blank_settings_report_real_targets_and_install_only_requested(repo, existing):
    path = repo / '.claude/settings.json'
    custom = {'permissions': {'defaultMode': 'default'}}
    if existing:
        _config(repo, 'claude', custom)
    baseline = path.read_bytes() if existing else None
    targets = {'claude': ['failure_hooks']}
    preview = platform_targets.reconcile(repo, FRAMEWORK, targets)
    row = preview['platforms']['claude']
    assert not preview['complete']
    assert set(preview['platforms']) == {'claude', 'codex', 'copilot', 'antigravity', 'vscode'}
    assert row['requested'] == row['missing'] == ['failure_hooks']
    assert row['configured'] == [] and row['action'] == 'install'
    assert preview['planned_files'] == ['.claude/settings.json']
    assert preview['changed_files'] == []
    assert (path.read_bytes() if path.exists() else None) == baseline
    result = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)
    installed = json.loads(path.read_bytes())
    assert result['complete'] and result['changed_files'] == ['.claude/settings.json']
    assert result['fingerprint'] == preview['fingerprint']
    assert result['platforms']['claude']['configured'] == ['failure_hooks']
    assert set(installed['hooks']) == CLAUDE_FAILURE_EVENTS
    if existing:
        assert installed['permissions'] == custom['permissions']
    assert not (repo / '.codex').exists()


def test_upgrade_not_installed_does_not_satisfy_targets(repo):
    assert installer.upgrade(repo, 'claude', FRAMEWORK, enable_failure_hooks=True)['status'] == 'not_installed'
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True)
    row = result['platforms']['claude']
    assert row['action'] == 'install' and row['missing'] == []
    assert row['verifier_state'] == 'CORRECTLY_INSTALLED'
    assert set(json.loads((repo / '.claude/settings.json').read_bytes())['hooks']) == CLAUDE_FAILURE_EVENTS


@pytest.mark.parametrize('partial_failure', [False, True], ids=['success-only', 'one-failure-event'])
def test_existing_success_hooks_get_precise_failure_addition_and_reentry(repo, partial_failure):
    assert installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True,
                             enable_failure_hooks=partial_failure)['status'] == 'installed'
    path = repo / '.claude/settings.json'
    baseline = json.loads(path.read_bytes())
    if partial_failure:
        baseline['hooks'].pop('StopFailure')
        baseline['hooks'].pop('Interrupt')
    custom = {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'echo user-owned'}]}
    baseline['hooks']['PreToolUse'].append(custom)
    _config(repo, 'claude', baseline)
    if not partial_failure:
        assert installer.verify(repo, 'claude', FRAMEWORK)['state'] == 'CORRECTLY_INSTALLED'
    targets = {'claude': ['tool_hooks', 'failure_hooks']}
    preview = platform_targets.reconcile(repo, FRAMEWORK, targets)
    assert not preview['complete']
    row = preview['platforms']['claude']
    assert row['configured'] == ['tool_hooks'] and row['missing'] == ['failure_hooks']
    result = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)
    assert result['complete']
    assert result['platforms']['claude']['action'] == 'supplement'
    installed = json.loads(path.read_bytes())
    for event, definitions in baseline['hooks'].items():
        assert installed['hooks'][event] == definitions
    assert set(installed['hooks']) == CLAUDE_FAILURE_EVENTS | {'PreToolUse', 'PostToolUse'}
    assert all(len(entries) == (2 if event == 'PreToolUse' else 1)
               for event, entries in installed['hooks'].items())
    snapshot = path.read_bytes()
    repeated = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)
    assert repeated['complete'] and repeated['changed_files'] == repeated['planned_files'] == []
    assert repeated['platforms']['claude']['action'] == 'verify'
    assert path.read_bytes() == snapshot


@pytest.mark.parametrize('raw,reason', [
    (b'{"disableAllHooks": true}', 'disabled'),
    (b'{"hooks": {}, "hooks": {}}', 'Duplicate JSON key'),
    (b'{"hooks": }', 'Expecting value'),
    (b'\xef\xbb\xbf{}', 'BOM'),
])
def test_disabled_or_unreadable_settings_are_preserved(repo, raw, reason):
    path = _config(repo, 'claude', {})
    path.write_bytes(raw)
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True)
    assert not result['complete'] and result['changed_files'] == []
    assert reason in result['platforms']['claude']['reason']
    assert result['platforms']['claude']['missing'] == ['failure_hooks']
    assert path.read_bytes() == raw


def test_disabled_and_unknown_targets_never_write(repo):
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']},
                                        disabled={'claude': ['failure_hooks']}, apply=True)
    assert not result['complete'] and result['platforms']['claude']['status'] == 'disabled'
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['made_up'], 'other': ['tool_hooks']}, apply=True)
    assert not result['complete'] and result['platforms']['claude']['status'] == 'blocked'
    assert result['platforms']['other']['status'] == 'blocked'
    assert not list(repo.iterdir())


def test_conflicting_existing_command_stays_in_place(repo):
    assert installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True)['status'] == 'installed'
    path = repo / '.claude/settings.json'
    before = json.loads(path.read_bytes())
    before['hooks']['PostToolUse'][0]['hooks'][0]['command'] += ' --unknown-customization'
    _config(repo, 'claude', before)
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True)
    assert not result['complete'] and result['changed_files'] == []
    assert 'installer-owned definition' in result['platforms']['claude']['reason']
    assert json.loads(path.read_bytes()) == before


@pytest.mark.parametrize('platform,caps,events', [
    ('copilot', ['failure_hooks'], {'postToolUseFailure', 'errorOccurred'}),
    ('vscode', ['tool_hooks'], {'PreToolUse', 'PostToolUse'}),
    ('codex', ['codex_post_model_request'], {'PostModelRequest'}),
    ('antigravity', ['antigravity_core'], {'SessionStart', 'PreInvocation', 'PostInvocation', 'Stop'}),
])
def test_each_platform_uses_its_own_event_shape(repo, platform, caps, events):
    result = platform_targets.reconcile(repo, FRAMEWORK, {platform: caps}, apply=True)
    assert result['complete'], result
    config = json.loads((repo / installer.LOCATIONS[platform]).read_bytes())
    hook_key = 'ai-governance-hook-infra' if platform == 'antigravity' else 'hooks'
    assert set(config[hook_key]) == events
    assert result['platforms'][platform]['configured'] == caps


@pytest.mark.parametrize('moved', [False, True])
def test_antigravity_reconciles_existing_absolute_project_hooks(repo, moved):
    framework = repo / 'ai-governance-framework'
    for script in installer.CORE.values():
        adapter = framework / script
        adapter.parent.mkdir(parents=True, exist_ok=True)
        adapter.write_text('', encoding='utf-8')
    python = 'python' if os.name == 'nt' else 'python3'
    hooks = {}
    for event, script in installer.CORE.items():
        command = f'{python} {installer._cmd_quote((framework / script).as_posix())}'
        if event == 'SessionStart':
            command += f' --project-root {installer._cmd_quote(repo.as_posix())}'
        hooks[event] = [{'type': 'command', 'command': command, 'timeout': 10}]
    _config(repo, 'antigravity', {installer.ANTIGRAVITY_HOOK_NAME: hooks})
    if moved:
        repo = repo.rename(repo.with_name('other worktree'))
        framework = repo / framework.name

    result = platform_targets.reconcile(repo, framework, {'antigravity': ['antigravity_core']}, apply=True)

    assert result['complete'], result
    assert result['changed_files'] == ['.agents/hooks.json']
    assert installer.verify(repo, 'antigravity', framework)['installed']


def test_copilot_and_local_vscode_overlap_blocks_both(repo):
    targets = {'vscode': ['tool_hooks'], 'copilot': ['tool_hooks']}
    result = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True)
    assert not result['complete'] and result['changed_files'] == []
    for platform in targets:
        assert result['platforms'][platform]['status'] == 'blocked'
    assert not list(repo.iterdir())


def test_missing_codex_schema_does_not_start_app_server_or_write(repo, monkeypatch):
    def probe(platform, *, native_events):
        assert platform == 'codex' and not native_events
        return {'events': None, 'version': '0.180.0'}

    monkeypatch.setattr(installer, 'probe_host', probe)
    result = platform_targets.reconcile(repo, FRAMEWORK, {'codex': ['tool_hooks']}, apply=True)
    assert not result['complete'] and result['planned_files'] == result['changed_files'] == []
    assert set(result['platforms']['codex']['event_gaps']) == {'PreToolUse', 'PostToolUse'}
    assert not list(repo.iterdir())


@pytest.mark.parametrize('exports_schema', [True, False])
def test_explicit_codex_static_schema_probe_keeps_missing_schema_read_only(repo, monkeypatch, exports_schema):
    calls = []

    def probe(platform, *, native_events):
        calls.append((platform, native_events))
        events = ['PreToolUse', 'PostToolUse'] if native_events and exports_schema else None
        return {'version': '0.180.0', 'events': events}

    monkeypatch.setattr(installer, 'probe_host', probe)
    targets = {'codex': ['tool_hooks']}
    path = repo / '.codex/hooks.json'
    preview = platform_targets.reconcile(repo, FRAMEWORK, targets, codex_schema=True)
    assert not path.exists() and preview['changed_files'] == []
    result = platform_targets.reconcile(repo, FRAMEWORK, targets, apply=True, codex_schema=True)
    assert all(call == ('codex', True) for call in calls)
    assert len(calls) == (3 if exports_schema else 2)
    assert result['complete'] is exports_schema
    assert result['platforms']['codex']['static_schema_export']
    if exports_schema:
        assert result['changed_files'] == ['.codex/hooks.json']
        assert set(json.loads(path.read_bytes())['hooks']) == {'PreToolUse', 'PostToolUse'}
    else:
        assert result['planned_files'] == result['changed_files'] == []
        assert not path.exists()


def test_readback_does_not_accept_a_smaller_codex_schema_than_the_plan(repo, monkeypatch):
    schemas = iter((['PreToolUse', 'PostToolUse'], ['PreToolUse']))

    def probe(platform, *, native_events):
        assert platform == 'codex' and native_events
        return {'version': '0.180.0', 'events': next(schemas)}

    monkeypatch.setattr(installer, 'probe_host', probe)
    result = platform_targets.reconcile(repo, FRAMEWORK, {'codex': ['tool_hooks']}, apply=True, codex_schema=True)
    row = result['platforms']['codex']
    assert not result['complete'] and row['status'] == 'blocked'
    assert 'Readback differs' in row['reason']
    assert result['changed_files'] == ['.codex/hooks.json']


def test_current_claude_release_installs_only_supported_failure_events(repo, monkeypatch):
    monkeypatch.setattr(installer, 'probe_host', lambda *_args, **_kw: {'version': '2.1.55', 'events': None})
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True)
    row = result['platforms']['claude']
    assert result['complete'] and row['configured'] == ['failure_hooks']
    assert set(row['unsupported_events']) == {'StopFailure', 'Interrupt'}
    assert set(json.loads((repo / '.claude/settings.json').read_bytes())['hooks']) == {'PostToolUseFailure'}


@pytest.mark.parametrize('platform', ['claude', 'antigravity', 'copilot'])
def test_existing_guard_added_without_replacing_other_config(repo, platform):
    assert installer.install(repo, platform, FRAMEWORK, enable_tool_hooks=True)['status'] == 'installed'
    path = repo / installer.LOCATIONS[platform]
    baseline = json.loads(path.read_bytes())
    event = 'preToolUse' if platform == 'copilot' else 'PreToolUse'
    key = installer.ANTIGRAVITY_HOOK_NAME if platform == 'antigravity' else 'hooks'
    initial_post = baseline[key]['postToolUse' if platform == 'copilot' else 'PostToolUse']
    result = platform_targets.reconcile(repo, FRAMEWORK, {platform: ['destructive_guard']}, apply=True)
    config = json.loads(path.read_bytes())
    assert result['complete']
    assert len(config[key][event]) == 1
    assert '--enable-destructive-guard' in json.dumps(config[key][event])
    assert config[key]['postToolUse' if platform == 'copilot' else 'PostToolUse'] == initial_post


def test_dependency_is_not_reenabled_against_explicit_disable(repo):
    assert installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True)['status'] == 'installed'
    path = repo / '.claude/settings.json'
    baseline = path.read_bytes()
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['destructive_guard']},
                                        disabled={'claude': ['tool_hooks']}, apply=True)
    assert not result['complete'] and result['platforms']['claude']['status'] == 'disabled'
    assert path.read_bytes() == baseline


def test_explicit_memory_opt_in_reuses_installer_and_stays_local(repo):
    subprocess.run(['git', 'init', '--quiet', str(repo)], check=True, capture_output=True)
    caps = {'antigravity': ['antigravity_core', 'memory_delivery']}
    expected_files = ['.agents/hooks.json', '.git/ai-governance-memory-delivery-antigravity']
    preview = platform_targets.reconcile(repo, FRAMEWORK, caps)
    assert preview['planned_files'] == expected_files
    assert not any((repo / path).exists() for path in expected_files)
    result = platform_targets.reconcile(repo, FRAMEWORK, caps, apply=True)
    assert result['complete'] and result['changed_files'] == expected_files
    config = (repo / expected_files[0]).read_bytes()
    mark = (repo / expected_files[1]).read_bytes()
    assert b'SessionStart' in config and mark == installer.MEMORY_DELIVERY_OPT_IN
    again = platform_targets.reconcile(repo, FRAMEWORK, caps, apply=True)
    assert again['complete'] and again['changed_files'] == []
    assert (repo / expected_files[0]).read_bytes() == config
    assert (repo / expected_files[1]).read_bytes() == mark
    change = platform_targets.reconcile(repo, FRAMEWORK, {'antigravity': ['tool_hooks']}, apply=True)
    assert change['complete'] and change['changed_files'] == [expected_files[0]]
    assert (repo / expected_files[1]).read_bytes() == mark
    assert b'SessionStart' in (repo / expected_files[0]).read_bytes()


def test_capability_catalog_keeps_unsupported_and_dependency_rows():
    catalog = platform_targets.capability_catalog()
    assert all(set(caps) == set(installer.CAPS) for caps in catalog.values())
    assert not catalog['antigravity']['failure_hooks']['supported']
    assert catalog['codex']['codex_model_select']['requires'] == ['tool_hooks']
    assert catalog['claude']['failure_hooks']['supported']


def test_future_unclassified_capability_cannot_authorize_a_write(repo, monkeypatch):
    monkeypatch.setattr(installer, 'CAPS', (*installer.CAPS, 'future_capability'))
    entry = platform_targets.capability_catalog()['claude']['future_capability']
    assert entry['classification'] == 'unclassified' and not entry['supported']
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['future_capability']}, apply=True)
    assert not result['complete'] and result['platforms']['claude']['status'] == 'blocked'
    assert not list(repo.iterdir())


def test_concurrent_configuration_change_invalidates_the_write_plan(repo, monkeypatch):
    path = _config(repo, 'claude', {'hooks': {}})
    replacement = b'{"permissions":{"defaultMode":"default"}}'

    def probe(*_args, **_kw):
        path.write_bytes(replacement)
        return {'version': '2.1.335', 'events': None}

    monkeypatch.setattr(installer, 'probe_host', probe)
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True)
    assert not result['complete'] and result['changed_files'] == []
    assert 'changed after inspection' in result['platforms']['claude']['reason']
    assert path.read_bytes() == replacement


def test_late_memory_failure_keeps_completed_hook_write_visible(repo, monkeypatch):
    subprocess.run(['git', 'init', '--quiet', str(repo)], check=True, capture_output=True)
    actual_install = installer._install_harness

    def fail_memory(*args):
        if args[-1].get('enable_memory_delivery'):
            return {'status': 'blocked', 'message': 'Cannot write the memory switch.'}
        return actual_install(*args)

    monkeypatch.setattr(installer, '_install_harness', fail_memory)
    result = platform_targets.reconcile(
        repo, FRAMEWORK, {'antigravity': ['antigravity_core', 'memory_delivery']}, apply=True,
    )
    assert not result['complete'] and result['changed_files'] == ['.agents/hooks.json']
    assert result['platforms']['antigravity']['reason'] == 'Cannot write the memory switch.'
    path = repo / '.agents/hooks.json'
    native = path.read_bytes()
    assert json.loads(native)['ai-governance-hook-infra']
    memory = repo / '.git/ai-governance-memory-delivery-antigravity'
    assert not memory.exists()
    monkeypatch.setattr(installer, '_install_harness', actual_install)
    retry = platform_targets.reconcile(
        repo, FRAMEWORK, {'antigravity': ['antigravity_core', 'memory_delivery']}, apply=True,
    )
    assert retry['complete'] and retry['changed_files'] == ['.git/ai-governance-memory-delivery-antigravity']
    assert path.read_bytes() == native and memory.read_bytes() == installer.MEMORY_DELIVERY_OPT_IN


def test_readback_rejects_dropped_previously_enabled_option(repo, monkeypatch):
    assert installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True)['status'] == 'installed'
    actual_write = installer._write

    def drop_existing_event(path, data):
        data['hooks'].pop('PostToolUse')
        actual_write(path, data)

    monkeypatch.setattr(installer, '_write', drop_existing_event)
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True)
    row = result['platforms']['claude']
    assert not result['complete'] and row['status'] == 'blocked'
    assert row['configured'] == ['failure_hooks'] and 'Readback differs' in row['reason']
    assert result['changed_files'] == ['.claude/settings.json']


def test_no_grants_observes_exact_hooks_and_memory_without_probing_or_writing(repo, monkeypatch):
    subprocess.run(['git', 'init', '--quiet', str(repo)], check=True, capture_output=True)
    assert installer.install(repo, 'antigravity', FRAMEWORK, enable_antigravity_core=True,
                             enable_memory_delivery=True)['status'] == 'installed'
    assert installer.install(repo, 'codex', FRAMEWORK, enable_tool_hooks=True)['status'] == 'installed'
    paths = [repo / '.agents/hooks.json', repo / '.codex/hooks.json',
             repo / '.git/ai-governance-memory-delivery-antigravity']
    before = [path.read_bytes() for path in paths]

    def forbidden_probe(*_args, **_kw):
        pytest.fail('No host probe is required for grant-free configuration inspection')

    monkeypatch.setattr(installer, 'probe_host', forbidden_probe)
    report = platform_targets.reconcile(repo, FRAMEWORK, {}, apply=True)
    assert not report['complete'] and report['planned_files'] == report['changed_files'] == []
    assert all(not (row['requested'] or row['eligible'] or row['write_goals']) for row in report['platforms'].values())
    codex = report['platforms']['codex']['capabilities']['tool_hooks']
    assert codex['configured'] and codex['host_status'] == 'unknown'
    assert codex['observed_events'] == ['PostToolUse', 'PreToolUse']
    agy = report['platforms']['antigravity']['capabilities']
    assert agy['memory_delivery']['opt_in'] and agy['memory_delivery']['configured']
    assert agy['memory_delivery']['observed_events'] == ['SessionStart']
    assert agy['failure_hooks']['classification'] == 'unsupported'
    assert [path.read_bytes() for path in paths] == before


def test_subset_grant_keeps_untargeted_capabilities_visible_without_writing(repo):
    assert installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True)['status'] == 'installed'
    baseline = (repo / '.claude/settings.json').read_bytes()
    result = platform_targets.reconcile(repo, FRAMEWORK, {'antigravity': ['antigravity_core']}, apply=True,
                                        disabled={'antigravity': ['memory_delivery']})
    assert result['complete'] and result['changed_files'] == ['.agents/hooks.json']
    assert result['platforms']['claude']['capabilities']['tool_hooks']['configured']
    assert result['platforms']['antigravity']['capabilities']['memory_delivery']['status'] == 'disabled'
    assert (repo / '.claude/settings.json').read_bytes() == baseline


def test_historical_diagnostic_goal_never_creates_eligible_write(repo):
    result = platform_targets.reconcile(repo, FRAMEWORK, {'claude': ['failure_hooks']}, apply=True, allow_plan=False)
    row = result['platforms']['claude']
    assert row['requested'] == row['missing'] == ['failure_hooks']
    assert row['eligible'] == row['write_goals'] == []
    assert not row['capabilities']['failure_hooks']['eligible'] and row['action'] == 'none'
    assert result['planned_files'] == result['changed_files'] == []
    assert not list(repo.iterdir())


def test_disabled_requested_capability_does_not_stop_independent_granted_selection(repo):
    targets = {'claude': ['tool_hooks', 'failure_hooks']}
    disabled = {'claude': ['tool_hooks']}
    preview = platform_targets.reconcile(repo, FRAMEWORK, targets, disabled=disabled)
    assert preview['platforms']['claude']['write_goals'] == ['failure_hooks']
    result = platform_targets.reconcile(repo, FRAMEWORK, targets, disabled=disabled, apply=True)
    row = result['platforms']['claude']
    assert not result['complete'] and row['excluded_targets'] == ['tool_hooks']
    assert row['eligible'] == row['configured'] == ['failure_hooks'] and row['eligible_status'] == 'configured'
    assert row['capabilities']['tool_hooks']['status'] == 'disabled'
    assert set(json.loads((repo / '.claude/settings.json').read_bytes())['hooks']) == CLAUDE_FAILURE_EVENTS


def test_unclassified_and_unreadable_statuses_are_separate_without_grants(repo, monkeypatch):
    monkeypatch.setattr(installer, 'CAPS', (*installer.CAPS, 'future_capability'))
    path = _config(repo, 'claude', {})
    path.write_bytes(b'{invalid')
    report = platform_targets.reconcile(repo, FRAMEWORK, {})
    rows = report['platforms']['claude']['capabilities']
    assert rows['tool_hooks']['status'] == 'unknown' and rows['tool_hooks']['configured'] is None
    assert rows['future_capability']['classification'] == rows['future_capability']['status'] == 'unclassified'
    assert path.read_bytes() == b'{invalid'


def test_diagnostic_reports_partial_and_disabled_independently(repo):
    installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True)
    path = repo / '.claude/settings.json'
    data = json.loads(path.read_bytes())
    data['hooks'].pop('PostToolUse')
    _config(repo, 'claude', data)
    report = platform_targets.reconcile(repo, FRAMEWORK, {})
    cap = report['platforms']['claude']['capabilities']['tool_hooks']
    assert cap['status'] == 'partial' and not cap['configured']
    assert cap['observed_events'] == ['PreToolUse']
    data['disableAllHooks'] = True
    _config(repo, 'claude', data)
    report = platform_targets.reconcile(repo, FRAMEWORK, {})
    assert report['platforms']['claude']['capabilities']['tool_hooks']['status'] == 'disabled'


def test_edit_during_authority_lookup_is_preserved(repo):
    installer.install(repo, 'claude', FRAMEWORK, enable_tool_hooks=True)
    path = repo / installer.LOCATIONS['claude']
    user_edit = json.dumps({**json.loads(path.read_bytes()), 'custom': True}).encode()
    goals = {'claude': ['tool_hooks', 'failure_hooks']}
    plan = platform_targets.reconcile(repo, FRAMEWORK, goals)
    result = platform_targets.reconcile(
        repo, FRAMEWORK, goals, apply=True, expected_fingerprint=plan['fingerprint'],
        before_write=lambda: path.write_bytes(user_edit),
    )
    assert not result['complete'] and not result['changed_files']
    assert result['platforms']['claude']['status'] == 'blocked'
    assert path.read_bytes() == user_edit


def test_parent_lifecycle_hooks_do_not_prove_unsupported_post_compact(repo, monkeypatch):
    monkeypatch.setattr(installer, 'probe_host', lambda *a, **kw: {'version': '2.1.55', 'events': None})
    goals = {'claude': ['lifecycle_ext', 'post_compact']}
    result = platform_targets.reconcile(repo, FRAMEWORK, goals, independent=True, apply=True)
    row = result['platforms']['claude']
    assert row['configured'] == ['lifecycle_ext'] and row['missing'] == ['post_compact']
    detail = row['capabilities']['post_compact']
    assert detail['status'] == detail['host_status'] == 'unsupported'
    assert detail['configured'] is not True and 'PostCompact' not in detail['observed_events']


@pytest.mark.parametrize('version,scope,blocked', [
    ('2.1.55', 'project', True), ('2.1.55', 'local', True),
    ('2.1.55', 'absent', False), ('2.1.335', 'project', False),
])
def test_claude_known_load_conflict_preserves_batch_guard(repo, monkeypatch, version, scope, blocked):
    from governance_tools.manage_agent_closeout import ClaudeAdapter
    from governance_tools import f7_adoption_report as reporting

    monkeypatch.setattr(installer, 'probe_host', lambda *a, **kw: {'version': version, 'events': None})
    expected = ClaudeAdapter._expected_hooks(repo, FRAMEWORK)
    config = repo / '.claude' / ('settings.local.json' if scope == 'local' else 'settings.json')
    config.parent.mkdir(exist_ok=True)
    if scope != 'absent':
        config.write_text(json.dumps({'hooks': {'PostToolBatch': [{'hooks': [expected['PostToolBatch']]}]}}))
    before = config.read_bytes() if config.exists() else None
    for goals in ({}, {'claude': ['tool_hooks']}):
        observed = platform_targets.reconcile(repo, FRAMEWORK, goals, apply=bool(goals), independent=True)
        raw = observed['platforms']['claude']
        row = reporting._host_row(raw, {}, {'version': version}, {}, {}, {})
        assert bool(row.get('native_load_risk')) is blocked
        if not goals:
            assert not observed['changed_files'] and not row['authorized']
        elif blocked:
            assert raw['status'] == 'blocked' and not observed['complete']
            assert not raw['write_goals'] and not observed['changed_files']
            assert config.read_bytes() == before and 'PostToolBatch' in row['native_load_risk']
        else:
            assert observed['complete']
