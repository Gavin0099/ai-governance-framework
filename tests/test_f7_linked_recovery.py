"""Product-entry recovery instructions for a linked tree without its framework checkout."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


WORKSPACE = Path(__file__).resolve().parents[1]
MODULE = 'frameworks/ai-governance-framework'
PIN = '1' * 40


def _run(args, env, *, cwd=WORKSPACE, check=True):
    return subprocess.run(args, cwd=cwd, env=env, check=check, capture_output=True,
                          text=True, encoding='utf-8', timeout=30)


@pytest.fixture
def linked_product(tmp_path, request):
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull,
           'GIT_OPTIONAL_LOCKS': '0'}
    primary, linked = tmp_path / 'primary product', tmp_path / 'linked product'
    if getattr(request, 'param', True):
        git_dir = tmp_path / 'metadata' / 'consumer.git'
        git_dir.parent.mkdir()
        _run(['git', 'init', '--quiet', '--separate-git-dir', str(git_dir), str(primary)], env)
    else:
        git_dir = primary / '.git'
        _run(['git', 'init', '--quiet', str(primary)], env)

    def git(*args):
        return _run(['git', '-C', str(primary), *args], env).stdout

    (primary / '.gitmodules').write_text(
        f'[submodule "{MODULE}"]\npath = {MODULE}\n'
        'url = https://github.com/Gavin0099/ai-governance-framework.git\n', encoding='utf-8',
    )
    git('add', '.gitmodules')
    git('update-index', '--add', '--cacheinfo', f'160000,{PIN},{MODULE}')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test', 'commit', '--no-verify', '-qm', 'fixture')
    git('worktree', 'add', '--quiet', '--detach', str(linked))
    return primary, linked, git_dir, env


def _register_primary(primary, git_dir, env):
    # With --separate-git-dir, Git only lists this directory as the main entry.
    # Configure the existing reverse binding so discovery can prove the primary.
    _run(['git', 'config', '--file', str(git_dir / 'config'), 'core.worktree', str(primary)], env)


def _snapshot(*roots):
    return [{path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob('*') if path.is_file()}
            for root in roots]


@pytest.mark.parametrize('flags', [['--status'], ['--adopt-all', '--apply', '--init-missing']],
                         ids=['status', 'apply-with-requested-initialization'])
def test_linked_uninitialized_prints_verified_primary_and_executable_readonly_checks(linked_product, flags):
    primary, linked, git_dir, env = linked_product
    _register_primary(primary, git_dir, env)
    before = _snapshot(primary, linked, git_dir)
    run = _run([sys.executable, '-B', '-X', 'utf8', '-m', 'governance_tools.f7_full_update',
                '--repo', str(linked / MODULE), '--format', 'json', *flags], env, check=False)
    assert run.returncode == 1, run.stderr
    result = json.loads(run.stdout)
    assert result['status'] == 'blocked' and result['linked']
    recovery = result['linked_worktree_recovery']
    assert result['main_tree'] == recovery['primary_tree'] == str(primary)
    assert recovery['linked_tree'] == str(linked)
    assert recovery['submodule_path'] == MODULE and not recovery['submodule_initialized']
    assert not result['write_targets']
    for tree, field in ((primary, 'primary_status_command'), (linked, 'linked_status_command')):
        args = recovery[field]
        assert args[args.index('-C') + 1] == str(tree)
        assert args[-4:] == ['submodule', 'status', '--', MODULE]
        assert _run(args, env).stdout.strip() == f'-{PIN} {MODULE}'
    assert _snapshot(primary, linked, git_dir) == before


def test_linked_primary_without_registration_uses_general_readonly_status(linked_product):
    primary, linked, git_dir, env = linked_product
    _register_primary(primary, git_dir, env)
    (primary / '.gitmodules').unlink()  # The selected linked branch still has its registered path.
    before = _snapshot(primary, linked, git_dir)
    run = _run([sys.executable, '-B', '-X', 'utf8', '-m', 'governance_tools.f7_full_update',
                '--repo', str(linked), '--format', 'json', '--status'], env, check=False)
    assert run.returncode == 1, run.stderr
    recovery = json.loads(run.stdout)['linked_worktree_recovery']
    assert recovery['primary_tree'] == str(primary)
    assert recovery['primary_status_command'][-2:] == ['status', '--short']
    assert any(line.strip() == 'D .gitmodules' for line in _run(recovery['primary_status_command'], env).stdout.splitlines())
    assert _snapshot(primary, linked, git_dir) == before


def test_separate_metadata_without_reverse_binding_is_not_mistaken_for_primary(linked_product):
    primary, linked, git_dir, env = linked_product
    before = _snapshot(primary, linked, git_dir)
    run = _run([sys.executable, '-B', '-X', 'utf8', '-m', 'governance_tools.f7_full_update',
                '--repo', str(linked), '--format', 'json', '--status'], env, check=False)
    assert run.returncode == 1, run.stderr
    result = json.loads(run.stdout)
    recovery = result['linked_worktree_recovery']
    assert result['main_tree'] is recovery['primary_tree'] is recovery['primary_status_command'] is None
    assert _run(recovery['linked_status_command'], env).stdout.strip() == f'-{PIN} {MODULE}'
    assert _snapshot(primary, linked, git_dir) == before


@pytest.mark.parametrize('linked_product', [False], indirect=True, ids=['ordinary-main'])
def test_colocated_gitdir_produces_the_registered_primary(linked_product):
    primary, linked, git_dir, env = linked_product
    before = _snapshot(primary, linked, git_dir)
    run = _run([sys.executable, '-B', '-X', 'utf8', '-m', 'governance_tools.f7_full_update',
                '--repo', str(linked), '--format', 'json', '--status'], env, check=False)
    assert run.returncode == 1, run.stderr
    recovery = json.loads(run.stdout)['linked_worktree_recovery']
    assert recovery['primary_tree'] == str(primary)
    assert _run(recovery['primary_status_command'], env).stdout.strip() == f'-{PIN} {MODULE}'
    assert _snapshot(primary, linked, git_dir) == before
