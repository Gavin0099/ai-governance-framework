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
