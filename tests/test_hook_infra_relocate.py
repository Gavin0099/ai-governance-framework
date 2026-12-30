import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from governance_tools import hook_infra_installer as h


def _run(args, cwd):
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def literal_paths(tmp_path, monkeypatch):
    monkeypatch.delenv('AGF_LITERAL_PATH', raising=False)
    repo = tmp_path / "繁中 ' worktree $AGF_LITERAL_PATH"
    framework = repo / 'framework'
    for script in (h.TOOL, h.CORE['SessionStart']):
        adapter = framework / script
        adapter.parent.mkdir(parents=True, exist_ok=True)
        adapter.write_text(
            'import json, sys\nfrom pathlib import Path\n'
            'print(json.dumps([Path(__file__).resolve().as_posix(), *sys.argv[1:]]))\n',
            encoding='utf-8',
        )
    return repo, framework


@pytest.mark.parametrize('platform', ['codex', 'vscode'])
def test_absolute_hook_path_is_literal_in_host_shells(platform, literal_paths):
    repo, framework = literal_paths
    handler = h._command(repo, framework, platform, h.TOOL, ['--event', 'pre_tool_use'])
    expected = [(framework / h.TOOL).as_posix(), '--event', 'pre_tool_use']
    python = 'python' if os.name == 'nt' else 'python3'
    assert shlex.split(handler['command']) == [python, *expected]
    if os.name == 'nt':
        if platform == 'codex':
            args = shlex.split(handler['commandWindows'], posix=False)
        else:
            args = ['powershell.exe', '-NoProfile', '-Command', handler['powershell']]
        assert _run(args, repo) == expected
        git = shutil.which('git')
        bash = Path(git).resolve().parents[1] / 'bin/bash.exe' if git else None
        if bash is None or not bash.is_file():
            return
    else:
        bash = Path('/bin/sh')
    assert _run([str(bash), '-c', handler['command']], repo) == expected


def test_antigravity_literal_project_root_is_quoted_or_blocked(literal_paths, monkeypatch):
    repo, framework = literal_paths
    framework = framework.rename(repo.with_name(repo.name + ' external'))
    for script in h.CORE.values():
        path = framework / script
        if not path.exists():
            path.write_text('', encoding='utf-8')
    monkeypatch.setattr(h, 'probe_host', lambda *args, **kwargs: {'version': '1.6.4', 'events': None})
    result = h.install(repo, 'antigravity', framework, enable_antigravity_core=True)
    settings = repo / h.LOCATIONS['antigravity']
    if os.name == 'nt':
        assert result['status'] == 'blocked'
        assert 'shell is unverified' in result['message']
        assert not settings.exists()
    else:
        assert result['status'] == 'installed'
        entry = json.loads(settings.read_bytes())[h.ANTIGRAVITY_HOOK_NAME]['SessionStart'][0]
        expected = [(framework / h.CORE['SessionStart']).as_posix(), '--project-root', repo.as_posix()]
        assert _run(['/bin/sh', '-c', entry['command']], repo) == expected


@pytest.mark.parametrize('working_dir', ['.', 'subdir/nested'])
def test_antigravity_internal_commands_run_after_worktree_move(literal_paths, monkeypatch, working_dir):
    repo, framework = literal_paths
    monkeypatch.delenv('CLAUDE_PROJECT_DIR', raising=False)
    subprocess.run(
        ['git', 'init', '-q', '--separate-git-dir', str(repo.with_name('git metadata')), str(repo)],
        check=True, capture_output=True,
    )
    assert (repo / '.git').is_file()
    for script in h.CORE.values():
        path = framework / script
        if not path.exists():
            path.write_text('', encoding='utf-8')
    monkeypatch.setattr(h, 'probe_host', lambda *args, **kwargs: {'version': '1.6.4', 'events': None})
    result = h.install(repo, 'antigravity', framework, enable_antigravity_core=True)
    assert result['status'] == 'installed', result
    config = repo / h.LOCATIONS['antigravity']
    installed = config.read_bytes()
    hooks = json.loads(installed)[h.ANTIGRAVITY_HOOK_NAME]
    for event in h.CORE:
        assert repo.as_posix() not in hooks[event][0]['command']

    moved = repo.rename(repo.with_name('other worktree'))
    moved_framework = moved / framework.name
    assert h.verify(moved, 'antigravity', moved_framework)['installed']
    assert h.install(moved, 'antigravity', moved_framework,
                     enable_antigravity_core=True)['status'] == 'already_installed'
    assert (moved / h.LOCATIONS['antigravity']).read_bytes() == installed
    command = hooks['SessionStart'][0]['command']
    shell = ['powershell.exe', '-NoProfile', '-Command'] if os.name == 'nt' else ['/bin/sh', '-c']
    cwd = moved / working_dir
    cwd.mkdir(parents=True, exist_ok=True)
    if cwd != moved:
        decoy = cwd / framework.name / h.CORE['SessionStart']
        decoy.parent.mkdir(parents=True)
        decoy.write_text("raise SystemExit('wrong adapter')\n", encoding='utf-8')
    script, flag, root = _run([*shell, command], cwd)
    assert script == (moved_framework / h.CORE['SessionStart']).as_posix()
    assert flag == '--project-root'
    assert Path(root) == moved

    (moved_framework / h.CORE['SessionStart']).unlink()
    result = subprocess.run([*shell, command], cwd=cwd, capture_output=True, timeout=15)
    assert result.returncode == 1
    assert b'NOT_PERSISTED' in result.stderr
    assert not result.stdout


def test_antigravity_portable_hook_ignores_claude_project_dir_and_empty_git_dir(tmp_path, monkeypatch):
    repo = tmp_path / 'repo-a'
    (repo / '.git').mkdir(parents=True)
    (repo / '.git' / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
    framework = repo / 'ai-governance-framework'
    ss = framework / h.CORE['SessionStart']
    ss.parent.mkdir(parents=True, exist_ok=True)
    ss.write_text(
        'import json, sys\nfrom pathlib import Path\n'
        'print(json.dumps([Path(__file__).resolve().as_posix(), *sys.argv[1:]]))\n',
        encoding='utf-8',
    )
    for script in h.CORE.values():
        path = framework / script
        if not path.exists():
            path.write_text('', encoding='utf-8')
    other = tmp_path / 'repo-b'
    (other / '.git').mkdir(parents=True)
    (other / '.git' / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
    other_script = other / 'ai-governance-framework' / h.CORE['SessionStart']
    other_script.parent.mkdir(parents=True)
    other_script.write_text("raise SystemExit('wrong worktree via CLAUDE_PROJECT_DIR')\n", encoding='utf-8')

    monkeypatch.setattr(h, 'probe_host', lambda *args, **kwargs: {'version': '1.6.4', 'events': None})
    assert h.install(repo, 'antigravity', framework, enable_antigravity_core=True)['status'] == 'installed'
    command = json.loads((repo / h.LOCATIONS['antigravity']).read_bytes())[h.ANTIGRAVITY_HOOK_NAME]['SessionStart'][0]['command']
    shell = ['powershell.exe', '-NoProfile', '-Command'] if os.name == 'nt' else ['/bin/sh', '-c']

    # Antigravity must ignore CLAUDE_PROJECT_DIR pointing at another valid worktree.
    env = {**os.environ, 'CLAUDE_PROJECT_DIR': str(other)}
    out = subprocess.run([*shell, command], cwd=repo, env=env, check=True, capture_output=True, text=True, timeout=15)
    script, flag, root = json.loads(out.stdout.splitlines()[-1])
    assert script == (framework / h.CORE['SessionStart']).as_posix()
    assert flag == '--project-root'
    assert Path(root) == repo

    # An empty decoy .git directory (without HEAD) must not be treated as a git repo root.
    decoy = tmp_path / 'decoy'
    (decoy / '.git').mkdir(parents=True)
    decoy_script = decoy / 'ai-governance-framework' / h.CORE['SessionStart']
    decoy_script.parent.mkdir(parents=True)
    decoy_script.write_text("raise SystemExit('decoy executed')\n", encoding='utf-8')
    res = subprocess.run([*shell, command], cwd=decoy, capture_output=True, timeout=15)
    assert res.returncode == 1
    assert b'NOT_PERSISTED' in res.stderr


def test_install_verify_and_uninstall_reject_redirected_hook_config(tmp_path, monkeypatch):
    repo = tmp_path / 'current'
    repo.mkdir()
    sibling = tmp_path / 'sibling'
    sibling.mkdir()
    framework = repo / 'framework'
    adapter = framework / h.TOOL
    adapter.parent.mkdir(parents=True)
    adapter.write_text('', encoding='utf-8')
    root_config = repo / h.LOCATIONS['codex']
    if os.name == 'nt':
        subprocess.run(
            ['cmd.exe', '/d', '/c', 'mklink', '/J', str(root_config.parent), str(sibling)],
            check=True, capture_output=True,
        )
    else:
        root_config.parent.symlink_to(sibling, target_is_directory=True)
    sibling_config = sibling / root_config.name
    original = b'{"hooks":{},"fixture":"sibling"}\n'
    sibling_config.write_bytes(original)
    monkeypatch.setattr(h, 'probe_host', lambda *args, **kwargs: {
        'version': '0.180.0-alpha.5.1', 'events': {'PreToolUse', 'PostToolUse'},
    })

    assert h.install(repo, 'codex', framework, enable_tool_hooks=True)['status'] == 'blocked'
    assert h.verify(repo, 'codex', framework)['state'] == 'UNREADABLE'
    assert h.uninstall(repo, 'codex', framework)['status'] == 'blocked'
    assert sibling_config.read_bytes() == original
