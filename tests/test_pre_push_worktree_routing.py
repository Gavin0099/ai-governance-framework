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


def invoke(repo, installed, extra_env=None, updates=''):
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
    return subprocess.run([BASH, hook.as_posix()], cwd=repo, env=env, input=updates, capture_output=True, text=True, encoding='utf-8', timeout=30)


IDENTITY_CONFIG = 'governance/external-tree-inventory-guard.json'


def identity_config(repo):
    write(repo / IDENTITY_CONFIG,
        '{"schema":"external-tree-inventory-guard-identities.v1","repository_identities":["@repository-root"]}\n')


@pytest.fixture
def consumer_worktrees(tmp_path):
    """The installing checkout is linked; the pushed branch predates governance."""
    main = tmp_path / 'consumer 主目錄'
    init(main)
    write(main / 'README', 'consumer\n')
    git(main, 'add', 'README')
    git(main, 'commit', '-m', 'before governance')
    owner = tmp_path / 'governance 配置'
    target = tmp_path / 'target 工作樹'
    git(main, 'worktree', 'add', '--detach', str(owner), 'HEAD')
    git(main, 'worktree', 'add', '--detach', str(target), 'HEAD')
    identity_config(owner)
    git(owner, 'add', IDENTITY_CONFIG)
    git(owner, 'commit', '-m', 'committed identity config')
    installed = owner / 'vendor/framework'
    write(installed / 'scripts/lib/python.sh', 'set_python_cmd() { PYTHON_CMD=("$AI_GOVERNANCE_PYTHON"); }\n')
    guard = installed / 'governance_tools/external_tree_inventory_guard.py'
    guard.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / 'governance_tools/external_tree_inventory_guard.py', guard)
    runtime(installed, 0)
    return main, owner, target, installed


def consumer_push(target, installed, repository=None, extra_env=None):
    import json

    if repository is not None:
        write(target / 'inventory.json', '// inventory\n' + json.dumps({
            'repository': repository,
            'entries': [{'path': f'x/{i}', 'oid': f'{i:040x}'} for i in range(120)],
        }))
        git(target, 'add', 'inventory.json')
        git(target, 'commit', '-m', 'inventory')
    tip = git(target, 'rev-parse', 'HEAD')
    return invoke(target, installed, extra_env,
        f'refs/heads/new {tip} refs/heads/new {"0" * 40}\n')


@pytest.mark.parametrize('location', ['owner', 'target'])
def test_consumer_duplicate_identity_config_blocks_with_reason(consumer_worktrees, location):
    _main, owner, target, installed = consumer_worktrees
    source = owner if location == 'owner' else target
    identity_config(source)
    config = source / IDENTITY_CONFIG
    config.write_bytes(config.read_bytes().rstrip()[:-1] + b',"repository_identities":["@repository-root"]}\n')
    git(source, 'add', IDENTITY_CONFIG)
    git(source, 'commit', '-m', 'duplicate identity keys')
    result = consumer_push(target, installed)
    assert result.returncode != 0
    assert 'json_unreadable:DuplicateKey' in result.stderr
    assert 'SMOKE_EXECUTED=' not in result.stdout


def test_consumer_strict_duplicate_inventory_deleted_before_tip_blocks(consumer_worktrees):
    import json

    _main, _owner, target, installed = consumer_worktrees
    text = json.dumps({'repository': 'outside/private-consumer',
                       'entries': [{'path': f'x/{i}', 'oid': f'{i:040x}'} for i in range(120)]})
    write(target / 'inventory.json', text[:-1] + ',"entries":[]}\n')
    git(target, 'add', 'inventory.json')
    git(target, 'commit', '-m', 'duplicate inventory keys')
    git(target, 'rm', 'inventory.json')
    git(target, 'commit', '-m', 'remove inventory')
    result = consumer_push(target, installed)
    assert result.returncode != 0
    assert 'json_unreadable:DuplicateKey' in result.stdout
    assert 'SMOKE_EXECUTED=' not in result.stdout


@pytest.mark.parametrize('repository', [None, 'target', 'outside/private-consumer'])
def test_consumer_missing_config_uses_installing_linked_worktree(consumer_worktrees, repository):
    _main, owner, target, installed = consumer_worktrees
    if repository == 'target':
        repository = target.as_posix()
    result = consumer_push(target, installed, repository)
    assert 'using repository identity config' in result.stderr, result.stderr
    assert owner.name in result.stderr
    assert (result.returncode == 0) == (repository != 'outside/private-consumer'), (result.stdout, result.stderr)
    assert ('status: BLOCKED' in result.stdout) == (repository == 'outside/private-consumer')


@pytest.mark.parametrize('override', [False, True])
def test_consumer_main_config_is_fallback_or_override_only_source(consumer_worktrees, override):
    main, owner, target, installed = consumer_worktrees
    identity_config(main)
    git(main, 'add', IDENTITY_CONFIG)
    git(main, 'commit', '-m', 'main config')
    if not override:
        git(owner, 'rm', IDENTITY_CONFIG)
        git(owner, 'commit', '-m', 'no installing config')
    result = consumer_push(target, installed, extra_env={
        'AI_GOVERNANCE_FRAMEWORK_ROOT': installed.as_posix()} if override else None)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert main.name in result.stderr
    assert owner.name not in result.stderr


def test_consumer_installing_config_precedes_main(consumer_worktrees):
    main, owner, target, installed = consumer_worktrees
    write(main / IDENTITY_CONFIG, '{broken')
    git(main, 'add', IDENTITY_CONFIG)
    git(main, 'commit', '-m', 'bad main config')
    result = consumer_push(target, installed)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert owner.name in result.stderr


@pytest.mark.parametrize('main_config', ['missing', 'invalid'])
def test_consumer_nested_installing_worktree_precedes_main(consumer_worktrees, main_config):
    main, owner, target, installed = consumer_worktrees
    nested = main / '.claude/worktrees/governance 配置'
    nested.parent.mkdir(parents=True)
    git(main, 'worktree', 'move', str(owner), str(nested))
    installed = nested / installed.relative_to(owner)
    if main_config == 'invalid':
        write(main / IDENTITY_CONFIG, '{broken')
        git(main, 'add', IDENTITY_CONFIG)
        git(main, 'commit', '-m', 'bad main config')
    result = consumer_push(target, installed)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f'using repository identity config: {nested.as_posix()}/{IDENTITY_CONFIG}' in result.stderr
    assert f'using repository identity config: {main.as_posix()}/{IDENTITY_CONFIG}' not in result.stderr


def test_consumer_ignores_missing_prunable_worktree(consumer_worktrees, tmp_path):
    main, owner, target, installed = consumer_worktrees
    removed = tmp_path / 'removed worktree'
    git(main, 'worktree', 'add', '--detach', str(removed), 'HEAD')
    shutil.rmtree(removed)
    listing = git(main, 'worktree', 'list', '--porcelain')
    assert f'worktree {removed.as_posix()}\n' in listing
    assert 'prunable ' in listing
    result = consumer_push(target, installed)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert 'using repository identity config' in result.stderr
    assert owner.name in result.stderr


def test_consumer_accepts_clean_autocrlf_source(consumer_worktrees):
    main, owner, target, installed = consumer_worktrees
    git(main, 'config', 'core.autocrlf', 'true')
    config = owner / IDENTITY_CONFIG
    config.unlink()
    git(owner, 'checkout', '--', IDENTITY_CONFIG)
    assert git(owner, 'config', 'core.autocrlf') == 'true'
    assert b'\r\n' in config.read_bytes()
    blob = subprocess.check_output(['git', '-C', str(owner), 'show', f'HEAD:{IDENTITY_CONFIG}'])
    assert b'\r\n' not in blob and blob.endswith(b'\n')
    assert git(owner, 'status', '--porcelain', '--', IDENTITY_CONFIG) == ''
    result = consumer_push(target, installed)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert 'using repository identity config' in result.stderr
    assert owner.name in result.stderr


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-16'])
def test_consumer_clean_filter_cannot_hide_added_identity(consumer_worktrees, encoding):
    _main, owner, target, installed = consumer_worktrees
    config = owner / IDENTITY_CONFIG
    write(owner / '.gitattributes', f'{IDENTITY_CONFIG} filter=hide\n')
    git(owner, 'add', '.gitattributes')
    git(owner, 'commit', '-m', 'filter attribute')
    git(owner, 'config', 'filter.hide.clean', f'git show HEAD:{IDENTITY_CONFIG}')
    changed = config.read_text().replace('"@repository-root"',
        '"@repository-root","outside/private-consumer"')
    config.write_bytes(changed.encode(encoding))
    assert git(owner, 'hash-object', config.as_posix()) == git(owner, 'rev-parse', f'HEAD:{IDENTITY_CONFIG}')
    git(owner, 'add', IDENTITY_CONFIG)
    assert git(owner, 'status', '--porcelain', '--', IDENTITY_CONFIG) == ''
    result = consumer_push(target, installed, 'outside/private-consumer', extra_env={
        'PATH': str(Path(shutil.which('git')).parent),
    })
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert 'bytes differ from HEAD' in result.stderr
    assert 'using repository identity config' not in result.stderr


@pytest.mark.parametrize('ending', [b'\n', b'\n\n\n', b''])
@pytest.mark.parametrize('change', ['crlf', 'nul', 'missing-newline', 'bare-cr'])
def test_consumer_source_byte_comparison_preserves_data(consumer_worktrees, ending, change):
    _main, owner, target, installed = consumer_worktrees
    config = owner / IDENTITY_CONFIG
    canonical = config.read_bytes().rstrip(b'\n') + ending
    config.write_bytes(canonical)
    git(owner, 'add', IDENTITY_CONFIG)
    git(owner, 'commit', '--allow-empty', '-m', 'source line ending fixture')
    changed = canonical.replace(b'\n', b'\r\n')
    if change == 'nul':
        changed = changed.replace(b'"schema"', b'"sch\x00ema"')
    elif change == 'missing-newline':
        changed = changed.rstrip(b'\r\n') if ending else changed + b'\r\n'
    elif change == 'bare-cr':
        changed = changed.replace(b'"schema"', b'"sch\rema"')
    git(owner, 'update-index', '--skip-worktree', IDENTITY_CONFIG)
    config.write_bytes(changed)
    result = consumer_push(target, installed, extra_env={
        'PATH': str(Path(shutil.which('git')).parent),
    })
    assert (result.returncode == 0) == (change == 'crlf'), (result.stdout, result.stderr)
    if change != 'crlf':
        assert 'bytes differ from HEAD' in result.stderr


@pytest.mark.parametrize('flag', ['--assume-unchanged', '--skip-worktree'])
def test_consumer_autocrlf_still_rejects_hidden_source_changes(consumer_worktrees, flag):
    main, owner, target, installed = consumer_worktrees
    git(main, 'config', 'core.autocrlf', 'true')
    config = owner / IDENTITY_CONFIG
    config.unlink()
    git(owner, 'checkout', '--', IDENTITY_CONFIG)
    assert b'\r\n' in config.read_bytes()
    git(owner, 'update-index', flag, IDENTITY_CONFIG)
    config.write_bytes(config.read_bytes().replace(b'\r\n', b' \r\n'))
    assert git(owner, 'status', '--porcelain', '--', IDENTITY_CONFIG) == ''
    result = consumer_push(target, installed)
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert 'bytes differ from HEAD' in result.stderr
    assert 'using repository identity config' not in result.stderr


def test_consumer_locked_detached_installing_worktree_is_usable(consumer_worktrees):
    main, owner, target, installed = consumer_worktrees
    git(main, 'worktree', 'lock', str(owner))
    listing = git(main, 'worktree', 'list', '--porcelain')
    assert 'detached\nlocked' in listing
    result = consumer_push(target, installed)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert 'using repository identity config' in result.stderr
    assert owner.name in result.stderr


@pytest.mark.parametrize('state', ['dirty', 'staged', 'assume_unchanged', 'missing', 'directory',
                                 'invalid', 'symlink', 'head_symlink', 'governance_symlink', 'index_error'])
def test_consumer_rejects_unusable_source_without_trying_main(consumer_worktrees, state):
    main, owner, target, installed = consumer_worktrees
    identity_config(main)
    git(main, 'add', IDENTITY_CONFIG)
    git(main, 'commit', '-m', 'valid main fallback')
    config = owner / IDENTITY_CONFIG
    if state in ('dirty', 'staged', 'assume_unchanged', 'invalid'):
        if state == 'assume_unchanged':
            git(owner, 'update-index', '--assume-unchanged', IDENTITY_CONFIG)
        write(config, '{invalid' if state == 'invalid' else config.read_text() + ' ')
        if state in ('staged', 'invalid'):
            git(owner, 'add', IDENTITY_CONFIG)
        if state == 'invalid':
            git(owner, 'commit', '-m', 'invalid config')
    elif state == 'head_symlink':
        oid = git(owner, 'rev-parse', f'HEAD:{IDENTITY_CONFIG}')
        git(owner, 'update-index', '--cacheinfo', f'120000,{oid},{IDENTITY_CONFIG}')
        git(owner, 'commit', '-m', 'nonregular committed config')
    elif state == 'index_error':
        Path(git(owner, 'rev-parse', '--git-path', 'index')).write_bytes(b'corrupt index')
    elif state == 'governance_symlink':
        outside = owner.parent / 'outside governance'
        (owner / 'governance').rename(outside)
        try:
            (owner / 'governance').symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f'symlink unavailable: {exc}')
    else:
        config.unlink()
        if state == 'directory':
            config.mkdir()
        if state == 'symlink':
            try:
                config.symlink_to(main / IDENTITY_CONFIG)
            except OSError as exc:
                pytest.skip(f'symlink unavailable: {exc}')
    result = consumer_push(target, installed)
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert 'runtime-governance smoke: PASS' not in result.stdout


@pytest.mark.parametrize('tracked', ['head', 'index'])
def test_consumer_target_tracked_then_deleted_cannot_borrow_config(consumer_worktrees, tracked):
    _main, _owner, target, installed = consumer_worktrees
    identity_config(target)
    git(target, 'add', IDENTITY_CONFIG)
    if tracked == 'head':
        git(target, 'commit', '-m', 'target config')
    (target / IDENTITY_CONFIG).unlink()
    result = consumer_push(target, installed)
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert 'using repository identity config' not in result.stderr


def test_consumer_target_index_query_failure_does_not_borrow(consumer_worktrees):
    _main, _owner, target, installed = consumer_worktrees
    Path(git(target, 'rev-parse', '--git-path', 'index')).write_bytes(b'corrupt index')
    result = invoke(target, installed)
    assert result.returncode != 0
    assert 'using repository identity config' not in result.stderr
    assert 'cannot resolve repository identity config' in result.stderr


@pytest.mark.parametrize('state', ['invalid', 'jsonc', 'dangling_symlink', 'governance_symlink'])
def test_consumer_existing_target_config_never_borrows(consumer_worktrees, state):
    _main, _owner, target, installed = consumer_worktrees
    config = target / IDENTITY_CONFIG
    if state in ('invalid', 'jsonc'):
        identity_config(target)
        write(config, '{invalid' if state == 'invalid' else '// config\n' + config.read_text())
    else:
        config.parent.mkdir()
        try:
            if state == 'dangling_symlink':
                config.symlink_to(target / 'absent.json')
            else:
                config.parent.rmdir()
                config.parent.symlink_to(target / 'absent', target_is_directory=True)
        except OSError as exc:
            pytest.skip(f'symlink unavailable: {exc}')
    result = consumer_push(target, installed)
    assert result.returncode != 0
    assert 'using repository identity config' not in result.stderr


@pytest.mark.parametrize('external,override', [(False, False), (True, False), (False, True)])
def test_consumer_no_committed_source_explains_remedy(consumer_worktrees, tmp_path, external, override):
    _main, owner, target, installed = consumer_worktrees
    if external:
        separate = tmp_path / 'external framework'
        shutil.copytree(installed, separate)
        installed = separate
    else:
        git(owner, 'rm', IDENTITY_CONFIG)
        git(owner, 'commit', '-m', 'no source config')
    result = consumer_push(target, installed, extra_env={
        'AI_GOVERNANCE_FRAMEWORK_ROOT': installed.as_posix()} if override else None)
    assert result.returncode != 0
    assert 'commit' in result.stderr and 'main worktree' in result.stderr, result.stderr


def test_consumer_nonlinked_missing_config_keeps_existing_failure(consumer_worktrees):
    main, _owner, _target, installed = consumer_worktrees
    result = consumer_push(main, installed)
    assert result.returncode != 0
    assert 'using repository identity config' not in result.stderr
    assert 'repository identity config is unreadable' in result.stderr


def test_consumer_cross_worktree_queries_clear_git_selectors_on_git_only_path(consumer_worktrees):
    _main, _owner, target, installed = consumer_worktrees
    index = Path(git(target, 'rev-parse', '--git-path', 'index'))
    if not index.is_absolute():
        index = target / index
    result = consumer_push(target, installed, extra_env={
        'GIT_DIR': git(target, 'rev-parse', '--absolute-git-dir'),
        'GIT_INDEX_FILE': str(index), 'PATH': str(Path(shutil.which('git')).parent),
    })
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert 'using repository identity config' in result.stderr


def test_consumer_framework_path_prefix_requires_directory_boundary(consumer_worktrees):
    main, owner, target, installed = consumer_worktrees
    # /owner and /owner-x are registered worktrees, but only /owner-x contains
    # the recorded framework. A raw prefix comparison would pick /owner.
    sibling = owner.with_name(owner.name + '-x')
    git(main, 'worktree', 'add', '--detach', str(sibling), 'HEAD')
    separate = sibling / 'vendor/framework'
    shutil.copytree(installed, separate)
    result = consumer_push(target, separate)
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert 'using repository identity config' not in result.stderr
    assert 'main worktree' in result.stderr


@pytest.mark.parametrize('has_source', [False, True])
def test_consumer_bare_primary_is_not_a_config_source(consumer_worktrees, tmp_path, has_source):
    main, owner, _target, installed = consumer_worktrees
    bare = tmp_path / 'bare.git'
    git(main, 'clone', '--bare', str(owner), str(bare))
    target = tmp_path / 'bare linked'
    git(bare, 'worktree', 'add', '--detach', str(target), git(main, 'rev-parse', 'HEAD'))
    # Even a file planted in the bare directory is not a main worktree source.
    identity_config(bare)
    if has_source:
        source = tmp_path / 'bare installing worktree'
        git(bare, 'worktree', 'add', '--detach', str(source), git(owner, 'rev-parse', 'HEAD'))
        separate = source / 'vendor/framework'
        shutil.copytree(installed, separate)
        installed = separate
    result = consumer_push(target, installed)
    if has_source:
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert 'using repository identity config' in result.stderr
        assert source.name in result.stderr
    else:
        assert result.returncode != 0
        assert 'using repository identity config' not in result.stderr
        assert 'main worktree' in result.stderr


def test_consumer_nested_bare_root_does_not_bind_outer_worktree(consumer_worktrees, tmp_path):
    main, owner, _target, installed = consumer_worktrees
    bare = tmp_path / 'bare.git'
    git(main, 'clone', '--bare', str(owner), str(bare))
    outer = tmp_path / 'outer worktree'
    git(bare, 'worktree', 'add', '--detach', str(outer), 'HEAD')
    nested = outer / '.claude/bare.git'
    nested.parent.mkdir()
    bare.rename(nested)
    git(nested, 'worktree', 'repair', str(outer))
    target = tmp_path / 'bare target'
    git(nested, 'worktree', 'add', '--detach', str(target), git(main, 'rev-parse', 'HEAD'))
    separate = nested / 'vendor/framework'
    shutil.copytree(installed, separate)
    result = consumer_push(target, separate)
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert 'using repository identity config' not in result.stderr
    assert 'main worktree' in result.stderr


def test_consumer_source_head_query_failure_does_not_try_main(consumer_worktrees):
    main, owner, target, installed = consumer_worktrees
    identity_config(main)
    git(main, 'add', IDENTITY_CONFIG)
    git(main, 'commit', '-m', 'valid main fallback')
    Path(git(owner, 'rev-parse', '--git-path', 'HEAD')).write_text('ref: refs/heads/absent\n')
    result = consumer_push(target, installed)
    assert result.returncode != 0
    assert 'using repository identity config' not in result.stderr
    assert 'cannot resolve repository identity config' in result.stderr


@pytest.mark.skipif(os.name != 'nt', reason='Windows path case folding')
def test_consumer_windows_framework_path_comparison_ignores_case(consumer_worktrees):
    _main, owner, target, installed = consumer_worktrees
    result = consumer_push(target, Path(installed.as_posix().swapcase()))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert owner.name in result.stderr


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
