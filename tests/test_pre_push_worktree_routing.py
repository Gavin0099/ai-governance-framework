"""Actual hook execution with isolated Git worktrees and observable smoke stubs."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASH = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else shutil.which('bash')


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.PIPE).decode().strip()


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8', newline='\n')


def init(repo):
    repo.mkdir()
    git(repo, 'init')
    git(repo, 'config', 'user.name', 'Fixture')
    git(repo, 'config', 'user.email', 'fixture@example.invalid')


def runtime(repo, code):
    write(repo / 'scripts/run-runtime-governance.sh', f'#!/bin/bash\necho "SMOKE_EXECUTED=$PWD"\nexit {code}\n')


@pytest.fixture
def framework(tmp_path):
    main = tmp_path / 'framework main'
    init(main)
    write(main / 'scripts/lib/python.sh', 'set_python_cmd() { PYTHON_CMD=("$AI_GOVERNANCE_PYTHON"); }\n')
    write(main / 'governance_tools/external_tree_inventory_guard.py', 'import os,sys\nprint("GUARD_EXECUTED")\nsys.exit(int(os.environ.get("FIXTURE_GUARD_EXIT", "0")))\n')
    runtime(main, 0)
    git(main, 'add', '.')
    git(main, 'commit', '-m', 'fixture')
    linked = tmp_path / 'candidate linked'
    git(main, 'worktree', 'add', '--detach', str(linked), 'HEAD')
    return main, linked


def invoke(repo, installed, extra_env=None):
    hook_dir = Path(git(repo, 'rev-parse', '--git-path', 'hooks'))
    if not hook_dir.is_absolute():
        hook_dir = repo / hook_dir
    hook_dir.mkdir(parents=True, exist_ok=True)
    hook = hook_dir / 'pre-push'
    shutil.copyfile(ROOT / 'scripts/hooks/pre-push', hook)
    write(hook_dir / 'ai-governance-framework-root', installed.as_posix() + '\n')
    env = {k:v for k,v in os.environ.items() if not k.startswith(('GIT_', 'AI_GOVERNANCE_'))}
    env.update(AI_GOVERNANCE_PYTHON=sys.executable)
    # A path both bash and Python resolve, for the consumer smoke log.
    env['TMPDIR'] = Path(tempfile.gettempdir()).as_posix()
    env.update(extra_env or {})
    return subprocess.run([BASH, hook.as_posix()], cwd=repo, env=env, input='', capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize('main_exit,candidate_exit', [(1,0), (0,7)])
def test_linked_framework_smokes_candidate_not_main(framework, main_exit, candidate_exit):
    main, linked = framework
    runtime(main, main_exit)
    runtime(linked, candidate_exit)
    result = invoke(linked, main)
    assert (result.returncode == 0) == (candidate_exit == 0), (result.stdout, result.stderr)
    assert 'SMOKE_EXECUTED=' in result.stdout
    assert 'candidate linked' in result.stdout.split('SMOKE_EXECUTED=')[1]
    assert 'SMOKE_EXECUTED=' + main.as_posix() not in result.stdout


def test_missing_candidate_script_does_not_fall_back_to_passing_main(framework):
    main, linked = framework
    (linked / 'scripts/run-runtime-governance.sh').unlink()
    result = invoke(linked, main)
    assert result.returncode != 0
    assert 'missing selected self-smoke script' in result.stderr
    assert 'SMOKE_EXECUTED=' not in result.stdout


@pytest.mark.parametrize('git_env', [False, True])
def test_separate_consumer_keeps_installed_framework_even_with_git_environment(framework, tmp_path, git_env):
    main, _ = framework
    consumer = tmp_path / 'consumer'
    init(consumer)
    runtime(consumer, 9)  # Similar-looking consumer files are not repository identity.
    runtime(main, 0)
    env = {'GIT_DIR': str(consumer / '.git'), 'GIT_WORK_TREE': str(consumer)} if git_env else {}
    result = invoke(consumer, main, env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert 'framework main' in result.stdout.split('runtime-governance smoke: PASS')[1]
    # MSYS bash reports the temp directory as /tmp; the file name is stable.
    log = Path(tempfile.gettempdir()) / result.stdout.split('log=')[1].split(')')[0].rsplit('/', 1)[1]
    assert 'framework main' in log.read_text(encoding='utf-8').split('SMOKE_EXECUTED=')[1]


def test_plain_framework_directory_inside_consumer_is_not_framework_worktree(tmp_path):
    consumer = tmp_path / 'consumer'
    init(consumer)
    installed = consumer / 'vendor/framework'
    write(installed / 'scripts/lib/python.sh', 'set_python_cmd() { PYTHON_CMD=("$AI_GOVERNANCE_PYTHON"); }\n')
    write(installed / 'governance_tools/external_tree_inventory_guard.py', 'pass\n')
    runtime(installed, 0)
    runtime(consumer, 9)
    result = invoke(consumer, installed)
    assert result.returncode == 0, result.stderr
    assert 'vendor/framework' in result.stdout.split('runtime-governance smoke: PASS')[1]
    # GLA-02 (#554): a consumer push keeps the smoke transcript out of the console.
    assert 'SMOKE_EXECUTED=' not in result.stdout
    # MSYS bash reports the temp directory as /tmp; the file name is stable.
    log = Path(tempfile.gettempdir()) / result.stdout.split('log=')[1].split(')')[0].rsplit('/', 1)[1]
    assert 'vendor/framework' in log.read_text(encoding='utf-8').split('SMOKE_EXECUTED=')[1]
    assert len(result.stdout.splitlines()) <= 20, result.stdout


def test_consumer_smoke_failure_still_blocks_and_prints_the_log(tmp_path):
    consumer = tmp_path / 'consumer'
    init(consumer)
    installed = consumer / 'vendor/framework'
    write(installed / 'scripts/lib/python.sh', 'set_python_cmd() { PYTHON_CMD=("$AI_GOVERNANCE_PYTHON"); }\n')
    write(installed / 'governance_tools/external_tree_inventory_guard.py', 'pass\n')
    runtime(installed, 5)
    result = invoke(consumer, installed)
    assert result.returncode != 0
    assert 'runtime-governance smoke: FAIL' in result.stdout
    assert 'framework_root=' in result.stdout
    assert 'vendor/framework' in result.stdout.split('SMOKE_EXECUTED=')[1]
    assert 'runtime-governance enforcement failed' in result.stdout


def test_scanner_failure_still_blocks_before_smoke(framework):
    main, linked = framework
    result = invoke(linked, main, {'FIXTURE_GUARD_EXIT':'4'})
    assert result.returncode != 0
    assert 'SMOKE_EXECUTED=' not in result.stdout
    assert 'external tree inventory guard blocked' in result.stderr


def test_main_framework_smokes_itself(framework):
    main, _ = framework
    result = invoke(main, main)
    assert result.returncode == 0, result.stderr
    assert 'framework main' in result.stdout.split('SMOKE_EXECUTED=')[1]


def _install_real_pre_push(repo: Path) -> None:
    hook_dir = Path(git(repo, 'rev-parse', '--git-path', 'hooks'))
    if not hook_dir.is_absolute():
        hook_dir = repo / hook_dir
    hook_dir.mkdir(parents=True, exist_ok=True)
    hook = hook_dir / 'pre-push'
    shutil.copyfile(ROOT / 'scripts/hooks/pre-push', hook)
    hook.chmod(hook.stat().st_mode | 0o755)
    write(hook_dir / 'ai-governance-framework-root', ROOT.as_posix() + '\n')


def _real_git_push_fixture(tmp_path: Path):
    remote = tmp_path / 'remote.git'
    subprocess.check_call(['git', 'init', '--bare', str(remote)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    consumer = tmp_path / 'consumer'
    init(consumer)
    write(consumer / 'hello.txt', 'hello\n')
    write(
        consumer / 'governance/external-tree-inventory-guard.json',
        '{"schema": "external-tree-inventory-guard-identities.v1", "repository_identities": ["@repository-root"]}\n',
    )
    git(consumer, 'add', '.')
    git(consumer, 'commit', '-m', 'init')
    git(consumer, 'remote', 'add', 'origin', str(remote))
    _install_real_pre_push(consumer)
    return consumer, remote


def test_real_git_push_hook_passes_smoke_in_main_and_worktree(tmp_path):
    """Real git push injects GIT_EXEC_PATH/GIT_PREFIX (+ GIT_DIR in worktrees)."""
    consumer, _ = _real_git_push_fixture(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'AI_GOVERNANCE_'))}
    env['AI_GOVERNANCE_PYTHON'] = sys.executable

    res_main = subprocess.run(
        ['git', '-C', str(consumer), 'push', 'origin', 'HEAD:refs/heads/main-push'],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res_main.returncode == 0, (res_main.stdout, res_main.stderr)

    wt = tmp_path / 'consumer-wt'
    git(consumer, 'worktree', 'add', '-b', 'wt-push', str(wt))
    res_wt = subprocess.run(
        ['git', '-C', str(wt), 'push', 'origin', 'HEAD:refs/heads/wt-push'],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res_wt.returncode == 0, (res_wt.stdout, res_wt.stderr)


@pytest.mark.parametrize(
    'malicious_env,expected_var',
    [
        ({'GIT_CONFIG_PARAMETERS': "'core.fsmonitor=echo pwned'"}, 'GIT_CONFIG_PARAMETERS'),
        (
            {
                'GIT_CONFIG_COUNT': '1',
                'GIT_CONFIG_KEY_0': 'core.fsmonitor',
                'GIT_CONFIG_VALUE_0': 'true',
            },
            'GIT_CONFIG_COUNT',
        ),
    ],
)
def test_real_git_push_hook_still_rejects_malicious_git_overrides(tmp_path, malicious_env, expected_var):
    """Clearing hook-injected GIT_DIR/GIT_EXEC_PATH/GIT_PREFIX must not weaken #413."""
    consumer, _ = _real_git_push_fixture(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'AI_GOVERNANCE_'))}
    env['AI_GOVERNANCE_PYTHON'] = sys.executable
    env.update(malicious_env)

    res = subprocess.run(
        ['git', '-C', str(consumer), 'push', 'origin', 'HEAD:refs/heads/blocked-push'],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode != 0, (res.stdout, res.stderr)
    combined = res.stdout + '\n' + res.stderr
    assert 'Git environment overrides unsupported' in combined
    assert expected_var in combined
