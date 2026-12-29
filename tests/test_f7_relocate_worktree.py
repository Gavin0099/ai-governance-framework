"""Local F-7 writes are tied to one initialized, authorized Git worktree."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import pytest

from governance_tools import f7_adoption as adoption
from governance_tools import f7_adoption_report as report
from governance_tools.f7_full_update import main
from governance_tools.f7_platforms import capability_catalog, reconcile


FRAMEWORK = 'frameworks/ai-governance-framework'
SETTINGS = '.claude/settings.json'
OFFICIAL = 'https://github.com/Gavin0099/ai-governance-framework.git'
TOOL_ROOT = Path(adoption.__file__).resolve().parent.parent
CLAUDE_SCOPE = ['--authorize', 'claude:tool_hooks']


def git(root, *args):
    command = ['git', '-c', 'core.hooksPath=' + os.devnull,
               '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test', *args]
    return subprocess.run(command, cwd=root, check=True, capture_output=True,
                          text=True, encoding='utf-8', timeout=30).stdout.strip()


@pytest.fixture
def linked(tmp_path, monkeypatch):
    # A real Git repository with only the adapter files required by this test.
    # Stub host discovery and the executing tool's revision independently of Git pin validation.
    for name in list(os.environ):
        if name.startswith('GIT_'):
            monkeypatch.delenv(name)
    repo, tree = tmp_path / 'primary', tmp_path / 'linked 空間'
    source = tmp_path / 'framework'
    source.mkdir()
    git(source, 'init', '-q')
    adapter = source / adoption.infra.TOOL
    adapter.parent.mkdir(parents=True)
    adapter.write_text('# fixture handler\n', encoding='utf-8')
    git(source, 'add', '.')
    git(source, 'commit', '-qm', 'fixture framework')
    pin = git(source, 'rev-parse', 'HEAD')

    repo.mkdir()
    git(repo, 'init', '-q')
    (repo / '.gitmodules').write_text(
        f'[submodule "{FRAMEWORK}"]\npath = {FRAMEWORK}\nurl = {OFFICIAL}\n', encoding='utf-8',
    )
    (repo / '.gitignore').write_text(f'/{SETTINGS}\n', encoding='utf-8')
    git(repo, 'add', '.gitmodules', '.gitignore')
    git(repo, 'update-index', '--add', '--cacheinfo', f'160000,{pin},{FRAMEWORK}')
    git(repo, 'commit', '-qm', 'fixture product')
    git(repo, 'worktree', 'add', '--quiet', '--detach', str(tree))
    git(tree, '-c', 'protocol.file.allow=always', 'clone', '-q', str(source), FRAMEWORK)
    git(tree / FRAMEWORK, 'remote', 'set-url', 'origin', OFFICIAL)

    custom = repo / 'custom hooks'
    custom.mkdir()
    (custom / 'pre-push').write_bytes(b'# existing custom hook\n')
    git(repo, 'config', '--local', 'core.hooksPath', str(custom))
    (repo / '.git/ai-governance-memory-delivery-claude').write_bytes(b'enabled\n')

    real_git = adoption._git

    def trusted_tool_revision(root, *args):
        if root == TOOL_ROOT and args == ('rev-parse', 'HEAD'):
            return pin
        return real_git(root, *args)

    monkeypatch.setattr(adoption, '_git', trusted_tool_revision)
    monkeypatch.setattr(adoption.infra, 'probe_host', lambda *_a, **_kw: {'version': '2.1.335', 'events': None})
    monkeypatch.setattr(report.hook_host_probe, 'probe_hosts', lambda **_kw: {})
    monkeypatch.setattr(report.adoption_doctor, 'diagnose_hooks', lambda *_a, **_kw: {})
    return repo, tree, pin


def invoke(capsys, tree, pin, *options, authority=None):
    code = main(['--repo', str(tree), '--adopt-all', '--target-ref', pin,
                 '--format', 'json', *options], runtime_authority=authority)
    return code, json.loads(capsys.readouterr().out)


def test_linked_product_entry_configures_only_approved_ignored_settings_and_repeats_cleanly(linked, capsys):
    repo, tree, pin = linked
    settings = tree / SETTINGS
    git_dir = adoption.backend._git_dir(tree)
    protected = [repo / '.git/config', repo / '.git/index', git_dir / 'index',
                 repo / 'custom hooks/pre-push', repo / '.git/ai-governance-memory-delivery-claude']
    payloads = [path.read_bytes() for path in protected]

    code, preview = invoke(capsys, tree, pin, *CLAUDE_SCOPE)
    assert code == 0 and preview['status'] == 'preview'
    assert preview['preview']['planned_files'] == [SETTINGS]
    assert not settings.exists() and not preview['write_targets']
    code, absent = invoke(capsys, tree, pin, '--apply')
    assert code == 1 and absent['local_recovery']['status'] == 'authorization_required'
    assert not settings.exists() and not (git_dir / 'agf-adoption.json').exists()

    code, result = invoke(capsys, tree, pin, *CLAUDE_SCOPE, '--apply')
    assert code == 1 and result['status'] == 'partial'
    assert result['local_recovery']['status'] == 'configured'
    assert result['local_recovery']['shared_update'] == 'blocked'
    assert result['changed'] == [SETTINGS]
    assert Path(result['backup']).parent == git_dir
    assert set(json.loads(settings.read_text(encoding='utf-8'))['hooks']) == {'PreToolUse', 'PostToolUse'}
    assert not (git_dir / 'ai-governance-memory-delivery-claude').exists()
    assert not (repo / SETTINGS).exists()

    configured = settings.read_bytes()
    code, repeat = invoke(capsys, tree, pin, *CLAUDE_SCOPE, '--apply')
    assert code == 1 and repeat['local_recovery']['status'] == 'already_configured'
    assert 'backup' not in repeat and not repeat['write_targets']
    assert settings.read_bytes() == configured
    assert [path.read_bytes() for path in protected] == payloads


@pytest.mark.parametrize('tracked', [False, True], ids=['not-ignored', 'tracked'])
def test_linked_preview_and_apply_report_protected_settings_without_a_write(linked, capsys, tracked):
    _, tree, pin = linked
    (tree / '.gitignore').write_text('', encoding='utf-8')
    settings = tree / SETTINGS
    settings.parent.mkdir()
    settings.write_bytes(b'{"userSetting": true}\n')
    if tracked:
        git(tree, 'add', SETTINGS)
        git(tree, 'commit', '-qm', 'portable settings')
    for flags, expected in (([], 'preview'), (['--apply'], 'partial')):
        _, result = invoke(capsys, tree, pin, *CLAUDE_SCOPE, *flags)
        assert result['status'] == expected and result['local_recovery']['protected_files'] == [SETTINGS]
        assert result['preview']['platforms']['claude']['status'] == 'blocked'
        assert not result['write_targets'] and 'backup' not in result
        assert settings.read_bytes() == b'{"userSetting": true}\n'


def test_linked_pin_mismatch_blocks_runtime_recovery(linked, capsys):
    _, tree, pin = linked
    git(tree / FRAMEWORK, 'commit', '--allow-empty', '-qm', 'wrong revision')
    code, result = invoke(capsys, tree, pin, *CLAUDE_SCOPE, '--apply')
    assert code == 1 and 'committed framework pin' in result['error']
    assert not result['write_targets'] and not (tree / SETTINGS).exists()
    code = main(['--repo', str(tree), '--status', '--format', 'json'])
    diagnostic = json.loads(capsys.readouterr().out)
    assert code == 0 and diagnostic['local_pin_matches'] is False


@pytest.mark.parametrize('index_flag', ['--assume-unchanged', '--skip-worktree'])
def test_linked_recovery_blocks_adapter_changes_hidden_from_git_status(linked, capsys, index_flag):
    _, tree, pin = linked
    framework = tree / FRAMEWORK
    adapter = adoption.infra.TOOL
    git(framework, 'update-index', index_flag, '--', adapter)
    (framework / adapter).write_text('# modified fixture handler\n', encoding='utf-8')
    assert git(framework, 'status', '--short', '--untracked-files=no') == ''
    code, result = invoke(capsys, tree, pin, *CLAUDE_SCOPE, '--apply')
    assert code == 1 and 'index flags hide tracked files' in result['error']
    assert not result['write_targets'] and not (tree / SETTINGS).exists()


def test_linked_recovery_rejects_an_untracked_adapter_at_a_managed_path(linked, capsys):
    _, tree, pin = linked
    adapter = tree / FRAMEWORK / adoption.infra.LIFE
    adapter.write_text('# untracked fixture handler\n', encoding='utf-8')
    code, result = invoke(capsys, tree, pin, '--authorize', 'claude:lifecycle_ext', '--apply')
    assert code == 1 and 'tracked, non-redirected regular file' in result['error']
    assert not result['write_targets'] and not (tree / SETTINGS).exists()


def test_linked_approved_preview_rejects_drift_and_preserves_edit(linked, capsys, tmp_path):
    _, tree, pin = linked
    code, preview = invoke(capsys, tree, pin, *CLAUDE_SCOPE)
    assert code == 0
    approved = tmp_path / 'operator-preview.json'
    data = json.dumps(preview).encode('utf-8')
    approved.write_bytes(data)
    settings = tree / SETTINGS
    settings.parent.mkdir()
    settings.write_bytes(b'{"otherWriter": true}\n')
    code, changed = invoke(capsys, tree, pin, '--apply', '--approved-preview', str(approved),
                           '--approved-preview-sha256', sha256(data).hexdigest())
    assert code == 1 and changed['status'] == 'blocked' and 'since approval' in changed['error']
    assert not changed['write_targets'] and 'backup' not in changed
    assert settings.read_bytes() == b'{"otherWriter": true}\n'


def test_linked_live_authorization_revoked_before_write_preserves_settings(linked, capsys):
    _, tree, pin = linked
    checks = []

    def authority(identity, selected, platform, capability):
        if (platform, capability) != ('claude', 'tool_hooks'):
            return False
        assert identity['root'] == str(tree) and selected == pin
        checks.append(identity)
        return len(checks) < 3

    code, result = invoke(capsys, tree, pin, '--apply', authority=authority)
    assert code == 1 and result['local_recovery']['status'] == 'incomplete'
    assert 'authorization changed' in result['configuration']['platforms']['claude']['reason']
    assert result['planned_write_targets'] == {'claude': ['tool_hooks']}
    assert result['write_targets'] == {} and result['changed'] == []
    assert result['report']['inventory']['write_authorized'] == 0
    assert not (tree / SETTINGS).exists()
    assert not (adoption.backend._git_dir(tree) / 'agf-adoption.lock').exists()


def test_linked_repaired_move_requires_a_fresh_preview_and_can_reconcile(linked, capsys, tmp_path):
    repo, tree, pin = linked
    _, preview = invoke(capsys, tree, pin, *CLAUDE_SCOPE)
    approved = tmp_path / 'old-preview.json'
    data = json.dumps(preview).encode('utf-8')
    approved.write_bytes(data)
    moved = tree.with_name('new folder')
    tree.rename(moved)
    git(repo, 'worktree', 'repair', str(moved))
    code, refused = invoke(capsys, moved, pin, '--apply', '--approved-preview', str(approved),
                           '--approved-preview-sha256', sha256(data).hexdigest())
    assert code == 1 and refused['status'] == 'blocked' and 'scope or target changed' in refused['error']
    assert not (moved / SETTINGS).exists()
    code, applied = invoke(capsys, moved, pin, *CLAUDE_SCOPE, '--apply')
    assert code == 1 and applied['local_recovery']['status'] == 'configured'
    assert applied['identity']['root'] == str(moved)
    assert (moved / SETTINGS).is_file() and not tree.exists()


@pytest.mark.skipif(os.name != 'nt', reason='Antigravity Windows shell path restriction')
def test_catalog_classification_does_not_depend_on_executing_checkout_path(tmp_path, monkeypatch):
    expected = capability_catalog()
    monkeypatch.setattr(adoption.infra, 'DEFAULT_FRAMEWORK_ROOT', tmp_path / 'framework$root')
    assert capability_catalog() == expected


@pytest.mark.skipif(os.name != 'nt', reason='Antigravity Windows shell path restriction')
@pytest.mark.parametrize('request_agy', [False, True], ids=['observation', 'request'])
def test_ambiguous_antigravity_shell_path_preserves_independent_claude_install(tmp_path, monkeypatch, request_agy):
    repo = tmp_path / 'product$root'
    framework = repo / 'framework'
    adapter = framework / adoption.infra.TOOL
    adapter.parent.mkdir(parents=True)
    adapter.write_text('# fixture handler\n', encoding='utf-8')
    monkeypatch.setattr(adoption.infra, 'probe_host', lambda *_a, **_kw: {'version': '2.1.335', 'events': None})
    targets = {'claude': ['tool_hooks']}
    if request_agy:
        targets['antigravity'] = ['tool_hooks']
    result = reconcile(repo, framework, targets, apply=True, independent=True)
    assert result['changed_files'] == [SETTINGS]
    assert set(json.loads((repo / SETTINGS).read_text(encoding='utf-8'))['hooks']) == {'PreToolUse', 'PostToolUse'}
    agy = result['platforms']['antigravity']
    assert agy['status'] == ('blocked' if request_agy else 'not_requested')
    assert agy['capabilities']['tool_hooks']['configured'] is None
    assert 'unverified for this literal path' in agy['capabilities']['tool_hooks']['reason']
    assert not (repo / '.agents/hooks.json').exists()
