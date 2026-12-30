import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from governance_tools import hook_infra_installer as h
from runtime_hooks.core._bound_session_start import (
    has_memory_delivery_opt_in, memory_delivery_opt_in_path,
)


@pytest.fixture(autouse=True)
def installed_hosts(monkeypatch):
    versions = {'claude': '2.1.55', 'copilot': '1.0.105', 'vscode': '1.146.0',
                'antigravity': '1.5.10', 'codex': '0.171.0-alpha.13'}
    events = {'PreToolUse', 'PostToolUse', 'SubagentStart', 'SubagentStop', 'PreCompact',
              'PostCompact', 'Interrupt', 'PermissionRequest', 'SessionStart'}
    monkeypatch.setattr(h, 'probe_host', lambda name, **_: {'version': versions[name], 'events': events if name == 'codex' else None})
    return versions


@pytest.fixture
def roots(tmp_path):
    repo = tmp_path / "consumer with ' quote"
    framework = tmp_path / "framework with ' quote"
    repo.mkdir()
    for script in h.SCRIPTS:
        path = framework / script
        path.parent.mkdir(parents=True, exist_ok=True)
        if script == h.CORE['SessionStart']:
            path.write_bytes((h.DEFAULT_FRAMEWORK_ROOT / script).read_bytes())
        else:
            path.write_text('', encoding='utf-8')
    core = framework / 'runtime_hooks/core/_bound_session_start.py'
    core.parent.mkdir(parents=True)
    core.write_bytes((h.DEFAULT_FRAMEWORK_ROOT / core.relative_to(framework)).read_bytes())
    return repo, framework


@pytest.mark.parametrize('platform', h.LOCATIONS)
def test_noop(roots, platform):
    repo, framework = roots
    assert h.install(repo, platform, framework)['status'] == 'noop'
    assert list(repo.iterdir()) == []


@pytest.mark.parametrize('platform,flags,reason', [
    ('claude', {'enable_destructive_guard': True}, 'requires tool hooks'),
    ('claude', {'enable_antigravity_core': True}, 'only valid'),
    ('codex', {'enable_antigravity_core': True}, 'only valid'),
    ('claude', {'enable_memory_delivery': True}, 'requires exactly one compatible Framework SessionStart'),
    ('copilot', {'enable_pre_compact': True}, 'requires lifecycle'),
    ('antigravity', {'enable_lifecycle_ext': True}, 'unavailable'),
])
def test_invalid_options(roots, platform, flags, reason):
    repo, framework = roots
    result = h.install(repo, platform, framework, vscode_harness='local', **flags)
    assert result['status'] == 'blocked'
    assert reason in result['message']
    assert list(repo.iterdir()) == []


def test_missing_script_and_offline_generation(roots):
    repo, framework = roots
    (framework / h.TOOL).unlink()
    assert h.install(repo, 'claude', framework, enable_tool_hooks=True)['status'] == 'blocked'
    staged = h.install(repo, 'claude', framework, enable_tool_hooks=True, allow_missing_scripts=True)
    assert staged['status'] == 'configuration_prepared'
    assert staged['configured_events'] == ['PostToolUse', 'PreToolUse']
    assert staged['missing_scripts'] == [h.TOOL]
    assert 'installed_events' not in staged
    result = h.verify(repo, 'claude', framework)
    assert result['state'] == 'STALE_OR_DUPLICATE'
    assert result['scripts_present'][h.TOOL] is False
    assert not result['installed']


@pytest.mark.parametrize('platform,flags', [
    ('claude', dict(enable_tool_hooks=True, enable_destructive_guard=True, enable_lifecycle_ext=True, enable_pre_compact=True)),
    ('codex', dict(enable_tool_hooks=True, enable_destructive_guard=True, enable_lifecycle_ext=True, enable_pre_compact=True)),
    ('copilot', dict(enable_tool_hooks=True, enable_destructive_guard=True, enable_lifecycle_ext=True, enable_pre_compact=True)),
    ('vscode', dict(enable_tool_hooks=True, enable_lifecycle_ext=True)),
    ('antigravity', dict(enable_tool_hooks=True, enable_antigravity_core=True)),
])
def test_lifecycle(roots, platform, flags):
    repo, framework = roots
    assert h.install(repo, platform, framework, vscode_harness='local', **flags)['status'] == 'installed'
    path = repo / h.LOCATIONS[platform]
    raw = path.read_bytes()
    assert not raw.startswith(b'\xef\xbb\xbf')
    config = json.loads(raw)
    assert len(config[h.ANTIGRAVITY_HOOK_NAME] if platform == 'antigravity' else config['hooks']) == {'claude': 5, 'codex': 5, 'copilot': 5, 'vscode': 4, 'antigravity': 6}[platform]
    if platform == 'antigravity':
        hooks = config[h.ANTIGRAVITY_HOOK_NAME]
        assert hooks['SessionStart'][0]['command'].endswith('--project-root "' + repo.resolve().as_posix() + '"')
        assert hooks['PostInvocation'][0]['command'].endswith('runtime_hooks/adapters/antigravity/post_invocation.py"')
    result = h.verify(repo, platform, framework)
    assert result['installed'] and result['state'] == 'CORRECTLY_INSTALLED'
    assert all(result['scripts_present'].values())
    for key, enabled in flags.items():
        assert result['capabilities'][key.removeprefix('enable_')] == enabled
    assert h.install(repo, platform, framework, vscode_harness='local', **flags)['status'] == 'already_installed'
    assert path.read_bytes() == raw
    assert h.uninstall(repo, platform)['status'] == 'uninstalled'
    assert h.verify(repo, platform, framework)['state'] == 'NOT_INSTALLED'
    assert h.uninstall(repo, platform)['status'] == 'not_installed'
    if platform in ('copilot', 'vscode', 'antigravity'):
        assert not path.exists()


@pytest.mark.parametrize('platform', ['claude', 'antigravity'])
def test_preserve_unrelated(roots, platform):
    repo, framework = roots
    path = repo / h.LOCATIONS[platform]
    path.parent.mkdir(parents=True)
    other = {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'echo hello', 'timeout': 7}]}
    original = ({'my-other-hook': {'enabled': False, 'PreToolUse': [other]}} if platform == 'antigravity'
                else {'custom': {'a': 1}, 'hooks': {'PreToolUse': [other]}})
    path.write_text(json.dumps(original), encoding='utf-8')
    assert h.install(repo, platform, framework, vscode_harness='local', enable_tool_hooks=True)['status'] == 'installed'
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert (saved['my-other-hook'] if platform == 'antigravity' else saved['hooks'])['PreToolUse'][0] == other
    assert h.uninstall(repo, platform)['status'] == 'uninstalled'
    assert json.loads(path.read_text(encoding='utf-8')) == original


@pytest.mark.parametrize('platform', h.LOCATIONS)
@pytest.mark.parametrize('raw', [b'\xef\xbb\xbf{}', b'{broken', b'{"hooks": []}', b'{"hooks": {"PreToolUse": [42]}}'])
def test_unreadable_unchanged(roots, platform, raw):
    repo, framework = roots
    path = repo / h.LOCATIONS[platform]
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    result = h.verify(repo, platform, framework)
    assert result['state'] == 'UNREADABLE'
    if raw.startswith(b'\xef\xbb\xbf'):
        assert 'BOM' in result['error']
    assert h.install(repo, platform, framework, vscode_harness='local', enable_tool_hooks=True)['status'] == 'blocked'
    assert h.uninstall(repo, platform)['status'] == 'blocked'
    assert path.read_bytes() == raw


def test_copilot_powershell_quote(roots):
    repo, framework = roots
    assert h.install(repo, 'copilot', framework, enable_tool_hooks=True)['status'] == 'installed'
    config = json.loads((repo / h.LOCATIONS['copilot']).read_text(encoding='utf-8'))
    handler = config['hooks']['preToolUse'][0]
    assert "framework with '' quote" in handler['powershell']
    assert handler['powershell'].startswith("python '")
    assert handler['timeoutSec'] == 10


def test_duplicate_and_wrong_command_are_stale(roots):
    repo, framework = roots
    h.install(repo, 'vscode', framework, vscode_harness='local', enable_tool_hooks=True)
    path = repo / h.LOCATIONS['vscode']
    config = json.loads(path.read_text(encoding='utf-8'))
    config['hooks']['PreToolUse'].append(config['hooks']['PreToolUse'][0])
    path.write_text(json.dumps(config), encoding='utf-8')
    assert h.verify(repo, 'vscode', framework)['state'] == 'STALE_OR_DUPLICATE'
    assert h.install(repo, 'vscode', framework, vscode_harness='local', enable_tool_hooks=True)['status'] == 'installed'
    assert h.verify(repo, 'vscode', framework)['installed']


@pytest.mark.parametrize('version,expected', [('2.1.334', False), ('2.1.335', True), ('2.1.336', True)])
def test_claude_interrupt_installation_requires_native_release(roots, installed_hosts, version, expected):
    repo, framework = roots
    installed_hosts['claude'] = version
    result = h.install(repo, 'claude', framework, enable_failure_hooks=True)
    assert result['status'] == 'installed'
    assert ('Interrupt' in result['installed_events']) is expected
    assert 'StopFailure' in result['installed_events']
    assert h.verify(repo, 'claude', framework)['installed']


def test_cli_round_trip(roots, tmp_path, monkeypatch):
    repo, framework = roots
    # The installer runs in a child process, outside the in-process host fixture.
    if os.name == 'nt':
        claude = tmp_path / 'claude.cmd'
        claude.write_text('@echo off\necho 2.1.55\n', encoding='ascii')
    else:
        claude = tmp_path / 'claude'
        claude.write_text('#!/bin/sh\necho 2.1.55\n', encoding='ascii')
        claude.chmod(0o755)
    monkeypatch.setenv('CLAUDE_BINARY', str(claude))
    base = [sys.executable, '-m', 'governance_tools.hook_infra_installer']
    common = ['--repo', str(repo), '--platform', 'claude', '--framework-root', str(framework), '--json']
    def call(action, extra=()):
        proc = subprocess.run(base + [action] + common + list(extra), text=True, capture_output=True, check=True)
        return json.loads(proc.stdout)
    assert call('install', ['--enable-tool-hooks'])['status'] == 'installed'
    assert call('verify')['installed']
    assert call('uninstall')['status'] == 'uninstalled'


@pytest.mark.parametrize('raw', [
    {'other': []}, {'other': {'enabled': 1}}, {'other': {'Stop': {}}},
    {'other': {'PreToolUse': [{'hooks': [3]}]}},
])
def test_antigravity_invalid_named_hook(roots, raw):
    repo, framework = roots
    path = repo / h.LOCATIONS['antigravity']
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(raw), encoding='utf-8')
    assert h.verify(repo, 'antigravity', framework)['state'] == 'UNREADABLE'
    assert h.install(repo, 'antigravity', framework, enable_tool_hooks=True)['status'] == 'blocked'


def test_antigravity_disabled_wrong_location_and_cleanup(roots):
    repo, framework = roots
    path = repo / h.LOCATIONS['antigravity']
    h.install(repo, 'antigravity', framework, enable_tool_hooks=True)
    config = json.loads(path.read_text(encoding='utf-8'))
    config[h.ANTIGRAVITY_HOOK_NAME]['enabled'] = False
    path.write_text(json.dumps(config), encoding='utf-8')
    assert h.verify(repo, 'antigravity', framework)['state'] == 'STALE_OR_DUPLICATE'
    assert h.install(repo, 'antigravity', framework, enable_tool_hooks=True)['status'] == 'blocked'
    assert json.loads(path.read_text(encoding='utf-8')) == config
    config[h.ANTIGRAVITY_HOOK_NAME]['enabled'] = True
    path.write_text(json.dumps(config), encoding='utf-8')
    config = json.loads(path.read_text(encoding='utf-8'))
    assert config[h.ANTIGRAVITY_HOOK_NAME].get('enabled') is not False
    config['other'] = {'enabled': False, 'PreToolUse': config[h.ANTIGRAVITY_HOOK_NAME].pop('PreToolUse')}
    path.write_text(json.dumps(config), encoding='utf-8')
    assert h.verify(repo, 'antigravity', framework)['state'] == 'STALE_OR_DUPLICATE'
    assert h.uninstall(repo, 'antigravity')['status'] == 'uninstalled'
    assert json.loads(path.read_text(encoding='utf-8')) == {'other': config['other']}


@pytest.mark.parametrize('platform,caps', [
    ('antigravity', {'lifecycle_ext': True}),
    ('claude', {'antigravity_core': True}),
])
def test_verify_rejects_invalid_caps(roots, platform, caps):
    repo, framework = roots
    values = dict.fromkeys(h.CAPS, False)
    values.update(caps)
    hooks = {event: [entry] for event, entry in h._expected(repo, platform, framework, values).items()}
    config = {h.ANTIGRAVITY_HOOK_NAME: hooks} if platform == 'antigravity' else {'hooks': hooks}
    path = repo / h.LOCATIONS[platform]
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(config), encoding='utf-8')
    result = h.verify(repo, platform, framework)
    assert result['state'] == 'STALE_OR_DUPLICATE' and not result['installed']


@pytest.mark.parametrize('version', [None, 2, True])
def test_copilot_version_invalid(roots, version):
    repo, framework = roots
    h.install(repo, 'copilot', framework, enable_tool_hooks=True)
    path = repo / h.LOCATIONS['copilot']
    config = json.loads(path.read_text(encoding='utf-8'))
    if version is None:
        del config['version']
    else:
        config['version'] = version
    path.write_text(json.dumps(config), encoding='utf-8')
    result = h.verify(repo, 'copilot', framework)
    assert result['state'] == 'STALE_OR_DUPLICATE' and not result['installed']


@pytest.mark.parametrize('mutation', ['wrong_command', 'partial'])
def test_wrong_command_or_partial_is_stale(roots, mutation):
    repo, framework = roots
    h.install(repo, 'vscode', framework, vscode_harness='local', enable_tool_hooks=True)
    path = repo / h.LOCATIONS['vscode']
    config = json.loads(path.read_text(encoding='utf-8'))
    if mutation == 'partial':
        del config['hooks']['PostToolUse']
    else:
        config['hooks']['PreToolUse'][0]['command'] += ' --wrong'
    path.write_text(json.dumps(config), encoding='utf-8')
    result = h.verify(repo, 'vscode', framework)
    assert result['state'] == 'STALE_OR_DUPLICATE' and not result['installed']


def test_in_repo_framework_paths(roots):
    repo, _ = roots
    python = 'python' if os.name == 'nt' else 'python3'
    framework = repo / 'framework'
    for script in h.SCRIPTS:
        path = framework / script
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('', encoding='utf-8')
    for platform in ('claude', 'copilot'):
        assert h.install(repo, platform, framework, vscode_harness='local', enable_tool_hooks=True)['status'] == 'installed'
        config = json.loads((repo / h.LOCATIONS[platform]).read_text(encoding='utf-8'))
        handler = config['hooks']['PreToolUse'][0]['hooks'][0] if platform == 'claude' else config['hooks']['preToolUse'][0]
        if platform == 'claude':
            assert handler['command'].startswith(f'{python} "$CLAUDE_PROJECT_DIR"/framework/')
        else:
            assert handler['bash'].startswith(f'{python} framework/')
            assert handler['powershell'].startswith('python framework/')
        assert h.verify(repo, platform, framework)['installed']


def test_cross_platform_quoting(roots):
    repo, framework = roots
    python = 'python' if os.name == 'nt' else 'python3'
    assert h._ps_quote('c#') == "'c#'"
    assert h._ps_quote("space and ' quote") == "'space and '' quote'"
    for platform in ('claude', 'vscode', 'antigravity'):
        handler = h._command(repo, framework, platform, h.TOOL, [])
        assert handler['command'] == f'{python} "' + (framework / h.TOOL).resolve().as_posix() + '"'


@pytest.mark.parametrize(('os_name', 'python'), [('nt', 'python'), ('posix', 'python3')])
def test_portable_hook_commands_use_shell_interpreters(tmp_path, monkeypatch, os_name, python):
    monkeypatch.setattr(h, 'os', SimpleNamespace(name=os_name))
    root = tmp_path.resolve()
    framework = root / 'framework'
    claude = h._command(root, framework, 'claude', h.TOOL, [])
    copilot = h._command(root, framework, 'copilot', h.TOOL, [])
    script = f'framework/{h.TOOL}'
    assert claude['command'] == f'{python} "$CLAUDE_PROJECT_DIR"/{script}'
    assert copilot['bash'] == f'{python} {script}'
    assert copilot['powershell'] == f'python {script}'
    assert h._invokes_script(claude, (h.TOOL,)) and h._invokes_script(copilot, (h.TOOL,))


@pytest.mark.parametrize('field', ['command', 'bash', 'powershell'])
@pytest.mark.parametrize('python', ['python', 'python3'])
def test_python_hook_recognition_requires_the_exact_script(field, python):
    assert h._invokes_script({field: f"{python} '{h.TOOL}'"}, (h.TOOL,))
    assert not h._invokes_script({field: f"{python} '{h.TOOL}.backup'"}, (h.TOOL,))
    assert not h._invokes_script({field: f"echo {python} '{h.TOOL}'"}, (h.TOOL,))


def test_antigravity_disabled_empty_named_hook_is_stale(roots):
    repo, framework = roots
    path = repo / h.LOCATIONS['antigravity']
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({h.ANTIGRAVITY_HOOK_NAME: {'enabled': False}}), encoding='utf-8')
    assert h.verify(repo, 'antigravity', framework)['state'] == 'STALE_OR_DUPLICATE'


@pytest.mark.parametrize('replacement', ['', '--project-root "wrong repo"'])
def test_antigravity_session_start_wrong_project_root_is_stale(roots, replacement):
    repo, framework = roots
    assert h.install(repo, 'antigravity', framework, enable_antigravity_core=True)['status'] == 'installed'
    path = repo / h.LOCATIONS['antigravity']
    config = json.loads(path.read_text(encoding='utf-8'))
    handler = config[h.ANTIGRAVITY_HOOK_NAME]['SessionStart'][0]
    handler['command'] = handler['command'].split(' --project-root', 1)[0] + (' ' + replacement if replacement else '')
    path.write_text(json.dumps(config), encoding='utf-8')
    assert h.verify(repo, 'antigravity', framework)['state'] == 'STALE_OR_DUPLICATE'


def test_antigravity_postinvocation_alone_is_detected_as_incomplete(roots):
    repo, framework = roots
    h.install(repo, 'antigravity', framework, enable_antigravity_core=True)
    path = repo / h.LOCATIONS['antigravity']
    config = json.loads(path.read_text(encoding='utf-8'))
    hooks = config[h.ANTIGRAVITY_HOOK_NAME]
    config[h.ANTIGRAVITY_HOOK_NAME] = {'PostInvocation': hooks['PostInvocation']}
    path.write_text(json.dumps(config), encoding='utf-8')
    result = h.verify(repo, 'antigravity', framework)
    assert result['capabilities']['antigravity_core']
    assert result['state'] == 'STALE_OR_DUPLICATE'


def test_cmd_quote_embedded_double_quote():
    assert h._cmd_quote('path with "quote"') == r'"path with \"quote\""'


def test_codex_model_select_reuses_the_opt_in_pre_tool_hook(roots):
    repo, framework = roots
    option = dict(enable_codex_model_select=True)

    assert h.install(repo, "codex", framework, **option)["status"] == "blocked"
    assert h.install(repo, "claude", framework, enable_tool_hooks=True, **option)["status"] == "blocked"
    assert h.install(repo, "codex", framework, enable_tool_hooks=True, **option)["status"] == "installed"
    config = json.loads((repo / h.LOCATIONS["codex"]).read_text(encoding="utf-8"))["hooks"]
    assert len(config["PreToolUse"]) == 1
    assert "--enable-codex-model-select" in config["PreToolUse"][0]["hooks"][0]["command"]
    assert "--enable-codex-model-select" not in config["PostToolUse"][0]["hooks"][0]["command"]
    assert h.verify(repo, "codex", framework)["capabilities"]["codex_model_select"] is True


def test_codex_preserves_existing_hooks_and_commands(roots):
    repo, framework = roots
    path = repo / '.codex/hooks.json'
    path.parent.mkdir(parents=True)
    custom = lambda command: {'type': 'command', 'command': command, 'timeout': 10}
    original = {
        'custom': {'keep': True},
        'hooks': {event: [{'matcher': '*', 'hooks': [custom('echo ' + event)]}]
                  for event in ('SessionStart', 'UserPromptSubmit', 'Stop', 'SessionEnd', 'PreToolUse')},
    }
    # Core adapter paths are not managed by the Codex installer.
    original['hooks']['Stop'][0]['hooks'].append(custom('python ' + h.CORE['Stop']))
    path.write_text(json.dumps(original), encoding='utf-8')
    flags = dict(enable_tool_hooks=True, enable_destructive_guard=True, enable_lifecycle_ext=True,
                 enable_pre_compact=True)
    result = h.install(repo, 'codex', framework, **flags)
    assert result['status'] == 'installed'
    assert '/hooks' in result['trust_note']
    config = json.loads(path.read_text(encoding='utf-8'))
    for event, groups in original['hooks'].items():
        assert config['hooks'][event][0] == groups[0]
    expected = {
        'PreToolUse': (h.TOOL, 'pre_tool_use', ' --enable-destructive-guard'),
        'PostToolUse': (h.TOOL, 'post_tool_use', ''),
        'SubagentStart': (h.LIFE, 'subagent_start', ''),
        'SubagentStop': (h.LIFE, 'subagent_stop', ''),
        'PreCompact': (h.LIFE, 'pre_compact', ''),
    }
    for event, (script, name, extra) in expected.items():
        python = 'python' if os.name == 'nt' else 'python3'
        group = config['hooks'][event][-1]
        assert group == {'matcher': '*', 'hooks': [{
            'type': 'command',
            'command': f'{python} "' + (framework / script).resolve().as_posix() + '" --platform codex --event ' + name + extra,
            'timeout': 10,
        }]}
    verification = h.verify(repo, 'codex', framework)
    assert verification['installed']
    assert '/hooks' in verification['trust_note']
    saved = path.read_bytes()
    assert h.install(repo, 'codex', framework, **flags)['status'] == 'already_installed'
    assert path.read_bytes() == saved
    assert h.uninstall(repo, 'codex')['status'] == 'uninstalled'
    assert json.loads(path.read_text(encoding='utf-8')) == original


def test_codex_interrupt_timeout_upgrade(roots):
    repo, framework = roots
    flags = dict(enable_tool_hooks=True, enable_failure_hooks=True, enable_permission_hooks=True)
    assert h.install(repo, 'codex', framework, **flags)['status'] == 'installed'
    path = repo / h.LOCATIONS['codex']
    config = json.loads(path.read_text(encoding='utf-8'))
    for event, timeout in [('Interrupt', 3), ('PreToolUse', 10), ('PermissionRequest', 10)]:
        assert config['hooks'][event][0]['hooks'][0]['timeout'] == timeout
    config['hooks']['Interrupt'][0]['hooks'][0]['timeout'] = 10
    path.write_text(json.dumps(config), encoding='utf-8')
    assert h.verify(repo, 'codex', framework)['state'] == 'STALE_OR_DUPLICATE'
    assert h.upgrade(repo, 'codex', framework)['status'] == 'upgraded'
    assert h.verify(repo, 'codex', framework)['state'] == 'CORRECTLY_INSTALLED'
    config = json.loads(path.read_text(encoding='utf-8'))
    assert config['hooks']['Interrupt'][0]['hooks'][0]['timeout'] == 3
    assert config['hooks']['PreToolUse'][0]['hooks'][0]['timeout'] == 10
    assert config['hooks']['PermissionRequest'][0]['hooks'][0]['timeout'] == 10


def test_codex_cli(roots):
    from governance_tools.hook_host_probe import probe_host

    if not probe_host('codex', native_events=True)['events']:
        pytest.skip('No Codex executable with a native hook schema')
    repo, framework = roots
    base = [sys.executable, '-m', 'governance_tools.hook_infra_installer']
    common = ['--repo', str(repo), '--platform', 'codex', '--framework-root', str(framework)]
    proc = subprocess.run(base + ['install'] + common + ['--enable-tool-hooks'],
                          text=True, capture_output=True, check=True)
    assert json.loads(proc.stdout)['status'] == 'installed'


@pytest.mark.parametrize('platform,expected', [
    ('claude', {'PostToolUseFailure', 'PermissionRequest'}),
    ('codex', {'Interrupt', 'PermissionRequest'}),
    ('copilot', {'postToolUseFailure', 'errorOccurred', 'permissionRequest'}),
    ('vscode', {'postToolUseFailure', 'errorOccurred', 'permissionRequest'}),
])
def test_new_failure_permission_hooks(roots, platform, expected):
    repo, framework = roots
    result = h.install(repo, platform, framework, enable_failure_hooks=True, enable_permission_hooks=True)
    assert result['status'] == 'installed'
    path = repo / h.LOCATIONS['copilot' if platform == 'vscode' else platform]
    config = json.loads(path.read_text(encoding='utf-8'))
    assert set(config['hooks']) == expected
    checked = h.verify(repo, platform, framework)
    assert checked['installed']
    assert checked['capabilities']['failure_hooks'] and checked['capabilities']['permission_hooks']
    assert (h.ERROR in checked['scripts_present']) == (platform != 'claude')


def test_post_compact_memory_delivery(roots):
    repo, framework = roots
    platform = 'codex'
    assert h.install(repo, platform, framework, enable_lifecycle_ext=True, enable_post_compact=True, enable_memory_delivery=True)['status'] == 'blocked'
    assert h.install(repo, platform, framework, enable_lifecycle_ext=True, enable_post_compact=True)['status'] == 'installed'
    config = json.loads((repo / h.LOCATIONS[platform]).read_text(encoding='utf-8'))
    cmd = config['hooks']['PostCompact'][0]['hooks'][0]['command']
    assert cmd.endswith('--event post_compact')
    assert h.verify(repo, platform, framework)['installed']
    config['hooks']['PostCompact'][0]['hooks'][0]['command'] += ' --enable-memory-delivery'
    (repo / h.LOCATIONS[platform]).write_text(json.dumps(config), encoding='utf-8')
    assert not h.verify(repo, platform, framework)['installed']
    assert h.upgrade(repo, platform, framework)['status'] == 'blocked'
    assert h.upgrade(repo, platform, framework, enable_memory_delivery=False)['status'] == 'upgraded'
    assert h.verify(repo, platform, framework)['installed']


def test_extended_claude_events(roots):
    repo, framework = roots
    assert h.install(repo, 'claude', framework, enable_extended_claude_events=True)['status'] == 'installed'
    config = json.loads((repo / h.LOCATIONS['claude']).read_text(encoding='utf-8'))
    assert set(config['hooks']) == {'TaskCompleted', 'TeammateIdle', 'ConfigChange'}
    assert '--event config_change' in config['hooks']['ConfigChange'][0]['hooks'][0]['command']
    assert h.verify(repo, 'claude', framework)['installed']


@pytest.mark.parametrize('platform,flags', [
    ('antigravity', {'enable_failure_hooks': True}),
    ('antigravity', {'enable_permission_hooks': True}),
    *[(p, {'enable_lifecycle_ext': True, 'enable_post_compact': True}) for p in ('vscode', 'copilot', 'antigravity')],
    *[(p, {'enable_extended_claude_events': True}) for p in ('vscode', 'copilot', 'codex', 'antigravity')],
    ('claude', {'enable_post_compact': True}),
])
def test_new_invalid_options(roots, platform, flags):
    repo, framework = roots
    result = h.install(repo, platform, framework, **flags)
    assert result['status'] == 'blocked' and result['message']
    assert not list(repo.iterdir())


def test_upgrade_preserves_hooks_and_repairs_stale(roots):
    repo, framework = roots
    assert h.upgrade(repo, 'claude', framework)['status'] == 'not_installed'
    assert h.install(repo, 'claude', framework, enable_tool_hooks=True)['status'] == 'installed'
    path = repo / h.LOCATIONS['claude']
    data = json.loads(path.read_text(encoding='utf-8'))
    other = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo keep'}]}
    data['hooks']['PreToolUse'].insert(0, other)
    data['hooks']['PostToolUse'][0]['hooks'][0]['command'] += ' --stale'
    path.write_text(json.dumps(data), encoding='utf-8')
    assert h.upgrade(repo, 'claude', framework)['status'] == 'upgraded'
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data['hooks']['PreToolUse'][0] == other
    assert '--stale' not in data['hooks']['PostToolUse'][0]['hooks'][0]['command']
    assert h.upgrade(repo, 'claude', framework)['status'] == 'already_current'
    assert h.upgrade(repo, 'claude', framework, enable_failure_hooks=True)['status'] == 'upgraded'
    assert h.verify(repo, 'claude', framework)['capabilities']['failure_hooks']


def test_vscode_harness_modes_and_overlap(roots):
    repo, framework = roots
    assert h.install(repo, 'vscode', framework, enable_tool_hooks=True)['status'] == 'installed'
    copilot = json.loads((repo / h.LOCATIONS['copilot']).read_text(encoding='utf-8'))
    assert copilot['version'] == 1 and 'preToolUse' in copilot['hooks']
    assert '--platform copilot' in copilot['hooks']['preToolUse'][0]['bash']
    assert h.verify(repo, 'vscode', framework)['harness_mode'] == 'copilot'
    result = h.install(repo, 'vscode', framework, vscode_harness='local', enable_tool_hooks=True)
    assert result['status'] == 'blocked' and 'PreToolUse' in result['message']
    assert not (repo / h.LOCATIONS['vscode']).exists()
    assert h.uninstall(repo, 'vscode')['status'] == 'uninstalled'
    assert h.install(repo, 'vscode', framework, vscode_harness='local', enable_tool_hooks=True)['status'] == 'installed'
    local = json.loads((repo / h.LOCATIONS['vscode']).read_text(encoding='utf-8'))
    assert 'PreToolUse' in local['hooks'] and 'command' in local['hooks']['PreToolUse'][0]
    # Existing dual bindings created by older versions are detected without repair.
    (repo / h.LOCATIONS['copilot']).write_text(json.dumps(copilot), encoding='utf-8')
    result = h.verify(repo, 'vscode', framework)
    assert not result['installed']
    assert result['harness_mode'] == 'dual_overlap_warning' and 'pretooluse' in result['duplicate_harness_warning']


@pytest.mark.parametrize('platform,harness,foreign_platform', [
    ('copilot', None, 'vscode'),
    ('vscode', 'copilot', 'vscode'),
    ('vscode', 'local', 'copilot'),
])
def test_third_hook_file_blocks_direct_install_and_verify(roots, platform, harness, foreign_platform):
    repo, framework = roots
    target = repo / h.LOCATIONS['vscode' if harness == 'local' else 'copilot']
    target.parent.mkdir(parents=True)
    foreign_caps = dict.fromkeys(h.CAPS, False)
    foreign_caps['tool_hooks'] = True
    foreign = h._expected(repo, foreign_platform, framework, foreign_caps)
    foreign['preToolUse' if foreign_platform == 'copilot' else 'PreToolUse'] = [
        next(iter(foreign.values())), {'type': 'command', 'command': 'echo keep'},
    ]
    payload = json.dumps({'hooks': {event: value if isinstance(value, list) else [value]
                                    for event, value in foreign.items()}}).encode()
    hidden = target.with_name('.other.json')
    hidden.write_bytes(payload)
    options = {'vscode_harness': harness, 'enable_tool_hooks': True}
    assert h.install(repo, platform, framework, **options)['status'] == 'installed'
    original = target.read_bytes()
    third = target.with_name('other.json')
    third.write_bytes(payload)
    result = h.install(repo, platform, framework, **options)
    assert result['status'] == 'blocked'
    assert 'pretooluse' in result['message'].casefold() and 'posttooluse' in result['message'].casefold()
    verified = h.verify(repo, platform, framework, vscode_harness=harness)
    assert verified['state'] == 'STALE_OR_DUPLICATE' and not verified['installed']
    assert {event.casefold() for event in verified['overlapping_events']} == {'pretooluse', 'posttooluse'}
    assert target.read_bytes() == original and third.read_bytes() == payload and hidden.read_bytes() == payload
    target.unlink()
    assert h.install(repo, platform, framework, **options)['status'] == 'blocked'
    assert not target.exists()


def test_claude_compatible_events_only(roots, installed_hosts):
    repo, framework = roots
    flags = dict(enable_tool_hooks=True, enable_lifecycle_ext=True,
                 enable_pre_compact=True,
                 enable_failure_hooks=True, enable_permission_hooks=True,
                 enable_extended_claude_events=True)
    assert h.install(repo, 'claude', framework, **flags)['status'] == 'installed'
    path = repo / h.LOCATIONS['claude']
    original = path.read_bytes()
    hooks = json.loads(original)['hooks']
    assert not {'StopFailure', 'PermissionDenied', 'TaskCreated', 'InstructionsLoaded', 'PostCompact', 'WorktreeCreate', 'WorktreeRemove'} & hooks.keys()
    result = h.upgrade(repo, 'claude', framework, enable_post_compact=True)
    assert result['status'] == 'blocked'
    assert result['skipped_events']['PostCompact'] == 'UNSUPPORTED: official release floor 2.1.76'
    assert path.read_bytes() == original
    installed_hosts['claude'] = '2.1.76-rc.1'
    assert h.upgrade(repo, 'claude', framework, enable_post_compact=True)['status'] == 'blocked'
    installed_hosts['claude'] = '2.1.89'
    assert h.upgrade(repo, 'claude', framework, enable_post_compact=True)['status'] == 'upgraded'
    hooks = json.loads(path.read_bytes())['hooks']
    assert {'StopFailure', 'PermissionDenied', 'TaskCreated', 'InstructionsLoaded', 'PostCompact'} <= hooks.keys()
    assert {'WorktreeCreate', 'WorktreeRemove'}.isdisjoint(hooks)
    assert h.verify(repo, 'claude', framework)['installed']


def test_copilot_precompact_memory_delivery_is_blocked(roots):
    repo, framework = roots
    result = h.install(repo, 'copilot', framework, enable_lifecycle_ext=True,
                       enable_pre_compact=True, enable_memory_delivery=True)
    assert result['status'] == 'blocked'
    assert 'requires exactly one compatible Framework SessionStart' in result['message']
    assert list(repo.iterdir()) == []
    assert h.install(repo, 'copilot', framework, enable_lifecycle_ext=True,
                     enable_pre_compact=True)['status'] == 'installed'
    config = json.loads((repo / h.LOCATIONS['copilot']).read_text(encoding='utf-8'))
    assert 'preCompact' in config['hooks']
    assert '--enable-memory-delivery' not in json.dumps(config['hooks']['preCompact'])
    assert h.verify(repo, 'copilot', framework)['installed']


@pytest.mark.parametrize('platform,harness', [
    ('codex', None), ('claude', None), ('copilot', None), ('vscode', 'copilot'),
    ('vscode', 'local'), ('antigravity', None),
])
def test_memory_opt_in_preserves_session_start_and_is_worktree_scoped(roots, platform, harness, monkeypatch):
    from governance_tools.hook_installer import COPILOT_LIFECYCLE_FILES
    from governance_tools.manage_agent_closeout import ClaudeAdapter
    from runtime_hooks.adapters.codex.session_start import SESSION_START_MATCHER, hook_payload

    repo, framework = roots
    git = ['git', '-C', str(repo)]
    subprocess.run([*git, 'init'], capture_output=True, check=True)
    # No process-wide or user-level Claude settings belong to this fixture.
    monkeypatch.setattr(Path, 'home', lambda: repo.parent / 'test-home')
    flags = {}
    if platform == 'codex':
        path = repo / h.LOCATIONS[platform]
        identity = 'runtime_hooks/adapters/codex/session_start.py'
        group = {'matcher': SESSION_START_MATCHER, 'hooks': [hook_payload(repo, framework)]}
        config = {'hooks': {'SessionStart': [group], 'Stop': [{'hooks': [{'type': 'command', 'command': 'echo user-owned'}]}]}}
    elif platform == 'claude':
        path = repo / h.LOCATIONS[platform]
        identity = ClaudeAdapter.LIFECYCLE_SCRIPT
        config = {'hooks': {'SessionStart': [{'hooks': [ClaudeAdapter._expected_hooks(repo, framework)['SessionStart']]}]}}
    elif platform in ('copilot', 'vscode'):
        identity, bridge, _ = COPILOT_LIFECYCLE_FILES[0]
        template, registration, _ = COPILOT_LIFECYCLE_FILES[2]
        path = repo / registration
        config = json.loads((h.DEFAULT_FRAMEWORK_ROOT / template).read_text(encoding='utf-8'))
        (framework / template).parent.mkdir(parents=True, exist_ok=True)
        (framework / template).write_text(json.dumps(config), encoding='utf-8')
        (repo / bridge).parent.mkdir(parents=True, exist_ok=True)
        (repo / bridge).write_bytes((h.DEFAULT_FRAMEWORK_ROOT / identity).read_bytes())
    else:
        assert h.install(repo, platform, framework, enable_antigravity_core=True)['status'] == 'installed'
        path = repo / h.LOCATIONS[platform]
        flags['enable_antigravity_core'] = True
    if platform != 'antigravity':
        (framework / identity).parent.mkdir(parents=True, exist_ok=True)
        if platform in ('copilot', 'vscode'):
            (framework / identity).write_bytes((repo / bridge).read_bytes())
        else:
            (framework / identity).write_bytes((h.DEFAULT_FRAMEWORK_ROOT / identity).read_bytes())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config), encoding='utf-8')
    native_before = path.read_bytes()
    assert not has_memory_delivery_opt_in(repo, platform)
    result = h.install(repo, platform, framework, vscode_harness=harness, enable_memory_delivery=True, **flags)
    assert result['status'] == 'installed', result
    assert has_memory_delivery_opt_in(repo, platform)
    assert path.read_bytes() == native_before
    sibling_host = 'vscode' if platform == 'copilot' else 'copilot'
    assert not has_memory_delivery_opt_in(repo, sibling_host)
    verified = h.verify(repo, platform, framework, vscode_harness=harness)
    assert verified['installed'] and verified['capabilities']['memory_delivery'], verified
    assert verified['memory_delivery']['session_start_configured']
    assert h.upgrade(repo, platform, framework, vscode_harness=harness)['status'] == 'already_current'
    assert path.read_bytes() == native_before
    if platform == 'copilot':
        combined = h.install(repo, platform, framework, enable_lifecycle_ext=True,
                             enable_pre_compact=True, enable_memory_delivery=True)
        assert combined['status'] == 'installed', combined
        infra = (repo / h.LOCATIONS['copilot']).read_text(encoding='utf-8')
        assert '--enable-memory-delivery' not in infra
    assert h.upgrade(repo, platform, framework, vscode_harness=harness,
                     enable_memory_delivery=False)['status'] == 'upgraded'
    assert not has_memory_delivery_opt_in(repo, platform)
    assert path.read_bytes() == native_before
    if platform == 'codex':
        config['hooks']['SessionStart'].append(group)
        path.write_text(json.dumps(config), encoding='utf-8')
        conflicting = path.read_bytes()
        assert h.install(repo, platform, framework, enable_memory_delivery=True)['status'] == 'blocked'
        assert path.read_bytes() == conflicting


def test_antigravity_core_and_memory_can_install_together(roots):
    repo, framework = roots
    subprocess.run(['git', '-C', str(repo), 'init'], capture_output=True, check=True)
    result = h.install(repo, 'antigravity', framework, enable_antigravity_core=True, enable_memory_delivery=True)
    assert result['status'] == 'installed', result
    assert has_memory_delivery_opt_in(repo, 'antigravity')
    path = repo / h.LOCATIONS['antigravity']
    config = path.read_bytes()
    assert h.upgrade(repo, 'antigravity', framework, enable_antigravity_core=False)['status'] == 'blocked'
    assert h.install(repo, 'antigravity', framework, enable_tool_hooks=True)['status'] == 'blocked'
    assert path.read_bytes() == config
    assert h.uninstall(repo, 'antigravity', framework)['status'] == 'uninstalled'
    assert not has_memory_delivery_opt_in(repo, 'antigravity')


def test_old_framework_does_not_claim_memory_delivery_opt_in(roots):
    repo, framework = roots
    subprocess.run(['git', '-C', str(repo), 'init'], capture_output=True, check=True)
    (framework / 'runtime_hooks/core/_bound_session_start.py').write_text('# older interface', encoding='utf-8')
    result = h.install(repo, 'antigravity', framework, enable_antigravity_core=True, enable_memory_delivery=True)
    assert result['status'] == 'blocked'
    assert not has_memory_delivery_opt_in(repo, 'antigravity')
    assert not (repo / h.LOCATIONS['antigravity']).exists()


def test_managed_opt_in_does_not_cross_linked_worktrees_or_replace_unknown_file(roots):
    repo, framework = roots
    git = ['git', '-C', str(repo)]
    subprocess.run([*git, 'init'], capture_output=True, check=True)
    subprocess.run([*git, '-c', 'user.name=Tester', '-c', 'user.email=test@example.org',
                    'commit', '--allow-empty', '-m', 'Fixture'], capture_output=True, check=True)
    sibling = repo.parent / 'linked-worktree'
    subprocess.run([*git, 'worktree', 'add', '--detach', str(sibling)], capture_output=True, check=True)
    assert h.install(sibling, 'antigravity', framework, enable_antigravity_core=True,
                     enable_memory_delivery=True)['status'] == 'installed'
    assert has_memory_delivery_opt_in(sibling, 'antigravity')
    assert not has_memory_delivery_opt_in(repo, 'antigravity')
    switch = memory_delivery_opt_in_path(sibling, 'antigravity')
    switch.write_bytes(b'user data')
    assert not has_memory_delivery_opt_in(sibling, 'antigravity')
    assert h.uninstall(sibling, 'antigravity', framework)['status'] == 'blocked'
    assert switch.read_bytes() == b'user data'


@pytest.mark.parametrize('harness,event', [('copilot', 'preCompact'), ('local', 'PreCompact')])
def test_vscode_precompact_can_observe_without_claiming_delivery(roots, harness, event):
    repo, framework = roots
    result = h.install(repo, 'vscode', framework, vscode_harness=harness,
                       enable_lifecycle_ext=True, enable_pre_compact=True)
    assert result['status'] == 'installed'
    assert event in result['installed_events']
    assert h.verify(repo, 'vscode', framework)['installed']


def test_copilot_older_release_omits_unsupported_events(roots, installed_hosts):
    repo, framework = roots
    installed_hosts['copilot'] = '1.0.15'
    result = h.install(repo, 'copilot', framework, enable_failure_hooks=True, enable_permission_hooks=True)
    assert result['status'] == 'installed'
    assert result['installed_events'] == ['errorOccurred', 'postToolUseFailure']
    assert 'permissionRequest' in result['skipped_events']
    assert h.verify(repo, 'copilot', framework)['installed']


@pytest.mark.parametrize('platform,version,expected', [
    ('vscode', '1.142.0', {'preToolUse', 'postToolUse'}),
    ('vscode', '1.143.0-insider.1', {'preToolUse', 'postToolUse'}),
    ('vscode', None, {'preToolUse', 'postToolUse'}),
    ('antigravity', '1.5.3', {'PreToolUse', 'PostToolUse'}),
    ('antigravity', None, {'PreToolUse', 'PostToolUse'}),
    ('copilot', '1.0.14', {'preToolUse', 'postToolUse'}),
    ('copilot', None, {'preToolUse', 'postToolUse'}),
])
def test_unverified_host_preserves_installed_config_and_does_not_stage(roots, installed_hosts, platform, version, expected):
    repo, framework = roots
    assert h.install(repo, platform, framework, enable_tool_hooks=True)['status'] == 'installed'
    location = repo / h.LOCATIONS['copilot' if platform == 'vscode' else platform]
    original = location.read_bytes()
    installed_hosts[platform] = version
    checked = h.verify(repo, platform, framework)
    assert checked['state'] == 'HOST_COMPATIBILITY_UNVERIFIED'
    assert not checked['installed']
    assert set(checked['unverified_events']) == expected
    assert not checked['unsupported_events']
    upgrade = h.upgrade(repo, platform, framework)
    assert upgrade['status'] == 'blocked'
    assert set(upgrade['unverified_events']) == expected
    assert location.read_bytes() == original
    assert h.uninstall(repo, platform)['status'] == 'uninstalled'
    result = h.install(repo, platform, framework, enable_tool_hooks=True, allow_missing_scripts=True)
    assert result['status'] == 'blocked'
    assert not location.exists()


@pytest.mark.parametrize('platform,version', [
    ('vscode', '1.143.0'),
    ('vscode', '2.0.0'),
    ('antigravity', '1.5.4'),
    ('antigravity', '2.0.0'),
    ('copilot', '1.0.15'),
])
def test_documented_baselines_and_later_stable_releases_allow_tool_configuration(roots, installed_hosts, platform, version):
    repo, framework = roots
    installed_hosts[platform] = version
    result = h.install(repo, platform, framework, enable_tool_hooks=True)
    assert result['status'] == 'installed'
    assert not result['unverified_events']
    assert h.verify(repo, platform, framework)['installed']


def test_vscode_native_schema_checks_requested_event_separately_from_version(roots, monkeypatch):
    repo, framework = roots
    monkeypatch.setattr(h, 'probe_host', lambda *_, **__: {
        'version': '1.150.0-insider.1',
        'events': {'PreToolUse', 'PostToolUse', 'SubagentStart', 'SubagentStop'},
    })
    result = h.install(repo, 'vscode', framework, enable_tool_hooks=True,
                       enable_lifecycle_ext=True, enable_pre_compact=True)
    assert result['status'] == 'blocked'
    assert result['skipped_events'] == {'preCompact': 'The installed hook schema does not expose this event.'}
    assert not result['unverified_events']
    assert not list(repo.iterdir())


@pytest.mark.parametrize('host,harness,capability', [
    (host, harness, capability)
    for host, harness, capabilities in (
        ('codex', None, ('tool_hooks', 'lifecycle_ext', 'pre_compact', 'post_compact', 'failure_hooks', 'permission_hooks')),
        ('claude', None, ('tool_hooks', 'lifecycle_ext', 'pre_compact', 'post_compact', 'failure_hooks', 'permission_hooks', 'extended_claude_events')),
        ('copilot', None, ('tool_hooks', 'lifecycle_ext', 'pre_compact', 'failure_hooks', 'permission_hooks')),
        ('vscode', 'copilot', ('tool_hooks', 'lifecycle_ext', 'pre_compact', 'failure_hooks', 'permission_hooks')),
        ('vscode', 'local', ('tool_hooks', 'lifecycle_ext', 'pre_compact')),
        ('antigravity', None, ('tool_hooks', 'antigravity_core')),
    )
    for capability in capabilities
])
def test_each_capability_needs_a_version_or_schema_in_every_harness(roots, monkeypatch, host, harness, capability):
    repo, framework = roots
    monkeypatch.setattr(h, 'probe_host', lambda *_, **__: {'version': None, 'events': None})
    flags = {'enable_' + capability: True}
    if capability in ('pre_compact', 'post_compact'):
        flags['enable_lifecycle_ext'] = True
    result = h.install(repo, host, framework, vscode_harness=harness, **flags)
    assert result['status'] == 'blocked'
    assert result['unverified_events']
    assert not list(repo.iterdir())


@pytest.mark.parametrize('version', ['1.109.3', '1.146.0', '2.0.0'])
def test_vscode_local_stable_builds_include_documented_preview_events(roots, installed_hosts, version):
    repo, framework = roots
    installed_hosts['vscode'] = version
    result = h.install(repo, 'vscode', framework, vscode_harness='local',
                       enable_tool_hooks=True, enable_lifecycle_ext=True, enable_pre_compact=True)
    assert result['status'] == 'installed'
    assert result['installed_events'] == ['PostToolUse', 'PreCompact', 'PreToolUse', 'SubagentStart', 'SubagentStop']
    assert h.verify(repo, 'vscode', framework)['installed']


@pytest.mark.parametrize('version', [None, '1.109.2', '1.109.3-insider.1'])
def test_vscode_local_unverified_version_preserves_existing_settings(roots, installed_hosts, version):
    repo, framework = roots
    opts = dict(enable_tool_hooks=True, enable_lifecycle_ext=True, enable_pre_compact=True)
    assert h.install(repo, 'vscode', framework, vscode_harness='local', **opts)['status'] == 'installed'
    location = repo / h.LOCATIONS['vscode']
    original = location.read_bytes()
    installed_hosts['vscode'] = version
    result = h.verify(repo, 'vscode', framework)
    assert result['state'] == 'HOST_COMPATIBILITY_UNVERIFIED'
    assert set(result['unverified_events']) == {'PreToolUse', 'PostToolUse', 'SubagentStart', 'SubagentStop', 'PreCompact'}
    assert not result['unsupported_events']
    assert h.upgrade(repo, 'vscode', framework)['status'] == 'blocked'
    assert location.read_bytes() == original


def test_vscode_local_native_schema_can_qualify_a_prerelease(roots, monkeypatch):
    repo, framework = roots
    monkeypatch.setattr(h, 'probe_host', lambda *_, **__: {
        'version': '1.109.2-insider.1', 'events': {'PreToolUse', 'PostToolUse'},
    })
    result = h.install(repo, 'vscode', framework, vscode_harness='local', enable_tool_hooks=True)
    assert result['installed_events'] == ['PostToolUse', 'PreToolUse']
    assert h.verify(repo, 'vscode', framework)['installed']


def test_claude_initial_hook_release_is_not_the_timeout_configuration_baseline(roots, installed_hosts):
    repo, framework = roots
    installed_hosts['claude'] = '1.0.38'
    result = h.install(repo, 'claude', framework, enable_tool_hooks=True)
    assert result['status'] == 'blocked'
    assert set(result['unverified_events']) == {'PreToolUse', 'PostToolUse'}
    installed_hosts['claude'] = '1.0.41'
    assert h.install(repo, 'claude', framework, enable_tool_hooks=True)['status'] == 'installed'
    assert h.verify(repo, 'claude', framework)['installed']


def test_no_codex_native_schema_leaves_existing_config_untouched(roots, monkeypatch):
    repo, framework = roots
    assert h.install(repo, 'codex', framework, enable_tool_hooks=True)['status'] == 'installed'
    path = repo / h.LOCATIONS['codex']
    original = path.read_bytes()
    monkeypatch.setattr(h, 'probe_host', lambda *_, **__: {'version': '0.171.0-alpha.13', 'events': None})
    assert h.upgrade(repo, 'codex', framework)['status'] == 'blocked'
    assert not h.verify(repo, 'codex', framework)['installed']
    assert path.read_bytes() == original
    assert h.uninstall(repo, 'codex')['status'] == 'uninstalled'


def test_user_script_references_and_empty_events_survive_install_uninstall(roots):
    repo, framework = roots
    path = repo / h.LOCATIONS['claude']
    path.parent.mkdir()
    hooks = [{'hooks': [{'type': 'command', 'command': 'echo ' + h.TOOL},
                        {'type': 'command', 'command': 'python ' + h.TOOL + '.backup'}]}]
    original = {'hooks': {'PreToolUse': hooks, 'SessionStart': []}, 'extra': False}
    path.write_text(json.dumps(original), encoding='utf-8')
    assert h.install(repo, 'claude', framework, enable_tool_hooks=True)['status'] == 'installed'
    assert h.uninstall(repo, 'claude')['status'] == 'uninstalled'
    assert json.loads(path.read_bytes()) == original


def test_codex_opt_in_observers_preserve_formal_stop(roots, monkeypatch):
    repo, framework = roots
    path = repo / h.LOCATIONS['codex']
    path.parent.mkdir()
    formal_stop = {'hooks': [{'type': 'command', 'command': 'operator-owned-stop'}]}
    path.write_text(json.dumps({'hooks': {'Stop': [formal_stop]}}), encoding='utf-8')
    monkeypatch.setattr(h, 'probe_host', lambda *_a, **_kw: {
        'version': '0.173.0-alpha.4.1', 'events': {'PostModelRequest', 'SessionEnd'}})

    result = h.install(repo, 'codex', framework, enable_codex_post_model_request=True,
                       enable_codex_session_end=True)
    assert result['installed_events'] == ['PostModelRequest', 'SessionEnd']
    hooks = json.loads(path.read_bytes())['hooks']
    assert hooks['Stop'] == [formal_stop]
    assert 'matcher' not in hooks['PostModelRequest'][0]
    assert hooks['SessionEnd'][0]['hooks'][0]['timeout'] == 3
    assert h.verify(repo, 'codex', framework)['installed']
    saved = path.read_bytes()
    assert h.upgrade(repo, 'codex', framework)['status'] == 'already_current'
    assert path.read_bytes() == saved
    assert h.uninstall(repo, 'codex', framework)['status'] == 'uninstalled'
    assert json.loads(path.read_bytes())['hooks'] == {'Stop': [formal_stop]}


@pytest.mark.parametrize('missing_event', ['PostModelRequest', 'SessionEnd'])
def test_codex_requested_observers_require_exact_event_schema(roots, monkeypatch, missing_event):
    repo, framework = roots
    path = repo / h.LOCATIONS['codex']
    path.parent.mkdir()
    previous = b'{"hooks":{"Stop":[]}}'
    path.write_bytes(previous)
    monkeypatch.setattr(h, 'probe_host', lambda *_a, **_kw: {
        'version': '0.173.0-alpha.4.1',
        'events': {'PostModelRequest', 'SessionEnd'} - {missing_event}})
    result = h.install(repo, 'codex', framework, enable_codex_post_model_request=True,
                       enable_codex_session_end=True)
    assert result['status'] == 'blocked'
    assert set(result['skipped_events']) == {missing_event}
    assert path.read_bytes() == previous


def test_codex_observer_keeps_shell_metacharacters_literal(tmp_path, monkeypatch):
    import base64
    import shlex
    from governance_tools import adoption_doctor

    repo = tmp_path / "$H376_REVIEW_LITERAL"
    repo.mkdir()
    framework = Path(__file__).resolve().parents[1]
    observer_events = {"PostModelRequest", "SessionEnd"}
    host = {"version": "0.173.0-alpha.4.1", "events": observer_events, "source": "codex"}
    monkeypatch.setattr(h, "probe_host", lambda *_, **__: host)
    assert h.install(repo, "codex", framework, enable_codex_session_end=True)["status"] == "installed"
    path = repo / h.LOCATIONS["codex"]
    hooks = json.loads(path.read_bytes())["hooks"]
    handler = hooks["SessionEnd"][0]["hooks"][0]
    assert shlex.split(handler["command"])[-1] == repo.resolve().as_posix()
    windows_command = handler["commandWindows"].split()
    decoded = base64.b64decode(windows_command[-1]).decode("utf-16-le")
    assert "'" + repo.resolve().as_posix() + "'" in decoded
    if os.name == "nt":
        event = {"hook_event_name": "SessionEnd", "session_id": "test",
                 "cwd": str(repo.resolve()), "reason": "other"}
        result = subprocess.run(windows_command, cwd=repo, input=json.dumps(event),
                                text=True, capture_output=True, check=False)
        assert result.returncode == 0, result.stderr
        assert (repo / "artifacts/runtime/hook-observations/test/session-lifecycle-events.jsonl").is_file()
    hits, error = adoption_doctor._extended_installation(repo.resolve(), framework, "codex", path, observer_events)
    assert error is None and hits == {"SessionEnd": [(True, 0, 0)]}


@pytest.fixture
def custom_claude_remover(roots):
    repo, _ = roots
    path = repo / h.LOCATIONS['claude']
    path.parent.mkdir()
    data = {'hooks': {'WorktreeCreate': [{'hooks': [{'type': 'command', 'command': './create-worktree'}]}],
                      'WorktreeRemove': [{'hooks': [{'type': 'command', 'command': './remove-worktree'}]}]}}
    path.write_text(json.dumps(data), encoding='utf-8')
    return path, data


def test_claude_cleanup_opt_in_lifecycle(roots, installed_hosts, custom_claude_remover):
    repo, framework = roots
    path, original = custom_claude_remover
    installed_hosts['claude'] = '2.1.72'
    assert h.install(repo, 'claude', framework)['status'] == 'noop'
    result = h.install(repo, 'claude', framework, enable_claude_worktree_cleanup=True)
    assert result['status'] == 'installed'
    config = json.loads((repo / h.LOCATIONS['claude']).read_text(encoding='utf-8'))
    assert config['hooks']['PostToolUse'][0]['matcher'] == 'ExitWorktree'
    assert config['hooks']['WorktreeRemove'][0] == original['hooks']['WorktreeRemove'][0]
    assert len(config['hooks']['WorktreeRemove']) == 2
    assert h.verify(repo, 'claude', framework)['installed']
    assert h.upgrade(repo, 'claude', framework, enable_claude_worktree_cleanup=False)['status'] == 'upgraded'
    assert not h.verify(repo, 'claude', framework)['installed']
    assert json.loads(path.read_bytes()) == original


def test_claude_cleanup_coexists_and_uninstalls(roots, installed_hosts, custom_claude_remover):
    repo, framework = roots
    path, original = custom_claude_remover
    installed_hosts['claude'] = '2.1.72'
    result = h.install(repo, 'claude', framework, enable_tool_hooks=True, enable_claude_worktree_cleanup=True)
    assert result['status'] == 'installed'
    assert h.verify(repo, 'claude', framework)['installed']
    groups = json.loads((repo / h.LOCATIONS['claude']).read_text(encoding='utf-8'))['hooks']['PostToolUse']
    assert {group['matcher'] for group in groups} == {'*', 'ExitWorktree'}
    assert h.uninstall(repo, 'claude', framework)['status'] == 'uninstalled'
    assert not h.verify(repo, 'claude', framework)['installed']
    assert json.loads(path.read_bytes()) == original


def test_claude_cleanup_preserves_git_fallback_without_custom_remover(roots, installed_hosts, custom_claude_remover):
    repo, framework = roots
    path, original = custom_claude_remover
    installed_hosts['claude'] = '2.1.72'
    del original['hooks']['WorktreeRemove']
    path.write_text(json.dumps(original), encoding='utf-8')
    before = path.read_bytes()

    result = h.install(repo, 'claude', framework, enable_claude_worktree_cleanup=True)

    assert result['status'] == 'blocked'
    assert 'custom WorktreeRemove' in result['message']
    assert path.read_bytes() == before


@pytest.mark.parametrize('missing_event', ['WorktreeRemove', 'PostToolUse'])
@pytest.mark.parametrize('preconfigured', [False, True])
def test_claude_cleanup_pair_blocks_without_either_host_event(roots, monkeypatch, missing_event, preconfigured):
    repo, framework = roots
    path = repo / h.LOCATIONS['claude']
    if preconfigured:
        path.parent.mkdir()
        original = b'{"permissions": {"allow": ["Read"]}}\n'
        path.write_bytes(original)
    events = {'PreToolUse', 'WorktreeRemove', 'PostToolUse'} - {missing_event}
    monkeypatch.setattr(h, 'probe_host', lambda *_args, **_kwargs: {'version': '2.1.72', 'events': events})

    result = h.install(repo, 'claude', framework, enable_tool_hooks=True, enable_claude_worktree_cleanup=True)

    assert result['status'] == 'blocked'
    skipped = {'WorktreeRemove', 'PostToolUse:ExitWorktree'}
    if missing_event == 'PostToolUse':
        skipped.add('PostToolUse')
    assert set(result['skipped_events']) == skipped
    if preconfigured:
        assert path.read_bytes() == original
    else:
        assert not path.exists()


@pytest.mark.parametrize('version', ['2.1.49', '2.1.50', '2.1.55', '2.1.71'])
@pytest.mark.parametrize('with_schema', [False, True])
def test_claude_cleanup_requires_exit_worktree_release(roots, monkeypatch, version, with_schema):
    repo, framework = roots
    events = {'WorktreeRemove', 'PostToolUse'} if with_schema else None
    monkeypatch.setattr(h, 'probe_host', lambda *_args, **_kwargs: {'version': version, 'events': events})
    result = h.install(repo, 'claude', framework, enable_claude_worktree_cleanup=True)
    assert result['status'] == 'blocked'
    assert '2.1.72' in result['skipped_events']['WorktreeRemove']
    assert not (repo / h.LOCATIONS['claude']).exists()


@pytest.mark.parametrize('version', ['2.1.72', '2.1.89'])
def test_claude_cleanup_accepts_supported_release(roots, installed_hosts, version, custom_claude_remover):
    repo, framework = roots
    installed_hosts['claude'] = version
    result = h.install(repo, 'claude', framework, enable_claude_worktree_cleanup=True)
    assert result['status'] == 'installed'
    assert 'custom/hook-managed' in result['claude_worktree_cleanup_note']
    assert 'non-recursively after Git deregistration' in result['claude_worktree_cleanup_note']


@pytest.mark.parametrize('missing_event', ['WorktreeRemove', 'PostToolUse'])
def test_claude_cleanup_verify_rejects_half_install(roots, missing_event, installed_hosts, custom_claude_remover):
    repo, framework = roots
    installed_hosts['claude'] = '2.1.72'
    assert h.install(repo, 'claude', framework, enable_claude_worktree_cleanup=True)['status'] == 'installed'
    path = repo / h.LOCATIONS['claude']
    config = json.loads(path.read_bytes())
    del config['hooks'][missing_event]
    path.write_text(json.dumps(config), encoding='utf-8')

    assert not h.verify(repo, 'claude', framework)['installed']


def test_claude_cleanup_verify_rejects_observer_as_only_remover(roots, installed_hosts, custom_claude_remover):
    repo, framework = roots
    path, _ = custom_claude_remover
    installed_hosts['claude'] = '2.1.72'
    assert h.install(repo, 'claude', framework, enable_claude_worktree_cleanup=True)['status'] == 'installed'
    config = json.loads(path.read_bytes())
    config['hooks']['WorktreeRemove'].pop(0)
    path.write_text(json.dumps(config), encoding='utf-8')

    assert not h.verify(repo, 'claude', framework)['installed']
    assert h.upgrade(repo, 'claude', framework)['status'] == 'blocked'
