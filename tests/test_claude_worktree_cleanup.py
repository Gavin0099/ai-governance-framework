from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import stat
import subprocess
from threading import Event
from types import SimpleNamespace

import pytest

from runtime_hooks.adapters import claude_worktree_cleanup as c


def git(root, *args):
    return subprocess.run(
        ['git', '-C', str(root), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def case(tmp_path, monkeypatch):
    root = tmp_path / 'repo'
    root.mkdir()
    git(root, 'init')
    git(root, 'config', 'user.email', 'test@example.com')
    git(root, 'config', 'user.name', 'Test')
    (root / 'file').write_text('test', encoding='utf-8')
    (root / '.gitignore').write_text('*.ignored\n', encoding='utf-8')
    git(root, 'add', 'file', '.gitignore')
    git(root, 'commit', '-m', 'initial')
    target = tmp_path / 'linked worktree'
    git(root, 'worktree', 'add', '--detach', str(target))

    auth = tmp_path / 'auth.json'
    manifest = {'authorized_by': 'owner', 'repo_root': str(root), 'target_path': str(target),
                'session_id': 'session', 'expected_head': git(root, 'rev-parse', 'HEAD')}
    auth.write_text(json.dumps(manifest), encoding='utf-8')
    monkeypatch.setenv('H376_WORKTREE_CLEANUP_AUTH_FILE', str(auth))
    monkeypatch.setattr(c, 'delete_access', lambda _: 0)
    payload = {'hook_event_name': 'PostToolUse', 'session_id': 'session', 'cwd': str(root),
               'tool_name': 'ExitWorktree', 'tool_input': {'action': 'remove'},
               'tool_use_id': 'exit-1'}
    return root, target, auth, manifest, payload


def remove_event(target):
    return {'hook_event_name': 'WorktreeRemove', 'session_id': 'session',
            'worktree_path': str(target)}


def observe(case, monkeypatch):
    root, target, *_ = case
    with monkeypatch.context() as patch:
        patch.setattr(c, 'delete_access', lambda _: 32)
        return c.process(remove_event(target), root)


def pending_file(root):
    directory = root / 'artifacts/runtime/hook-observations/session'
    pending, = directory.glob('worktree-cleanup-pending-*.json')
    return pending


def authorize_git_removal(auth, manifest):
    auth.write_text(json.dumps({**manifest, 'allow_git_worktree_remove': True}), encoding='utf-8')


def deregister_as_empty(root, target):
    for name in ('.git', '.gitignore', 'file'):
        (target / name).unlink()
    git(root, 'worktree', 'prune', '--expire=now')
    assert git(root, 'worktree', 'list', '--porcelain').count('worktree ') == 1


def test_worktree_remove_records_winerror_without_deleting_or_blocking(case, monkeypatch):
    root, target, _, manifest, _ = case
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(root))
    monkeypatch.setattr(c, 'delete_access', lambda _: 32)
    monkeypatch.setattr(c.sys, 'stdin', io.StringIO(json.dumps(remove_event(target))))

    assert c.main() == 0
    identity = target.lstat()
    snapshot = json.loads(pending_file(root).read_text(encoding='utf-8'))
    assert snapshot == {
        'event': 'WorktreeRemove', 'session_id': 'session', 'repo_root': str(root),
        'worktree_path': str(target), 'winerror': 32, 'is_registered': True,
        'head': manifest['expected_head'], 'git_common_dir': str(root / '.git'),
        'st_dev': identity.st_dev, 'st_ino': identity.st_ino,
        'result': 'native_worktree_remove_blocked_winerror_32',
    }
    assert (target / 'file').read_text(encoding='utf-8') == 'test'
    assert not pending_file(root).with_suffix('.lock').exists()


def test_worktree_remove_with_unavailable_git_proof_stays_observe_only(case, monkeypatch):
    root, target, _, _, payload = case

    def fail_git_proof(_):
        raise subprocess.CalledProcessError(1, 'git rev-parse')

    with monkeypatch.context() as patch:
        patch.setattr(c, 'git_common_dir', fail_git_proof)
        patch.setattr(c, 'delete_access', lambda _: 32)
        patch.setenv('CLAUDE_PROJECT_DIR', str(root))
        patch.setattr(c.sys, 'stdin', io.StringIO(json.dumps(remove_event(target))))
        assert c.main() == 0

    snapshot = json.loads(pending_file(root).read_text(encoding='utf-8'))
    assert snapshot['winerror'] == 32 and snapshot['is_registered'] is False
    with pytest.raises(ValueError, match='does not prove the authorized worktree'):
        c.process(payload, root)
    assert target.is_dir()


def test_worktree_remove_without_sharing_violation_does_not_arm_cleanup(case):
    root, target, *_ = case
    assert c.process(remove_event(target), root)['winerror'] == 0
    assert not (root / 'artifacts').exists()
    assert target.is_dir()


def test_repeated_observation_cannot_overwrite_pending_identity(case, monkeypatch):
    root, target, *_ = case
    observe(case, monkeypatch)
    pending = pending_file(root)
    first_snapshot = pending.read_bytes()
    deregister_as_empty(root, target)
    assert not observe(case, monkeypatch)['is_registered']
    assert pending.read_bytes() == first_snapshot


def test_registered_worktree_is_rejected_without_deletion(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    with pytest.raises(ValueError, match='still registered'):
        c.process(payload, root)
    assert (target / 'file').read_text(encoding='utf-8') == 'test'
    assert c.is_registered(root, target)


def test_authorized_clean_worktree_is_removed_by_git_after_exit(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    run_git = c.git
    commands = []

    def record_git(repo, *args, **kwargs):
        if args[:2] == ('worktree', 'remove'):
            commands.append((repo, args))
        return run_git(repo, *args, **kwargs)

    monkeypatch.setattr(c, 'git', record_git)
    assert c.process(payload, root)['cleanup_mode'] == 'same_session_post_tool_git_worktree_remove'
    assert commands == [(root, ('worktree', 'remove', '--', str(target)))]
    assert not target.exists()
    assert not c.is_registered(root, target)
    assert git(root, 'rev-parse', 'HEAD') == manifest['expected_head']
    assert (root / 'file').read_text(encoding='utf-8') == 'test'


@pytest.mark.parametrize('value', [False, 1, 'true'])
def test_git_removal_requires_explicit_boolean_permission(case, monkeypatch, value):
    root, target, auth, manifest, payload = case
    auth.write_text(json.dumps({**manifest, 'allow_git_worktree_remove': value}), encoding='utf-8')
    observe(case, monkeypatch)
    with pytest.raises(ValueError, match='still registered'):
        c.process(payload, root)
    assert target.is_dir() and c.is_registered(root, target)


def test_git_removal_failure_does_not_fall_back_or_retry(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    run_git = c.git
    commands = []

    def fail_git_remove(repo, *args, **kwargs):
        if args[:2] == ('worktree', 'remove'):
            commands.append(args)
            raise subprocess.CalledProcessError(1, args)
        return run_git(repo, *args, **kwargs)

    monkeypatch.setattr(c, 'git', fail_git_remove)
    with pytest.raises(subprocess.CalledProcessError):
        c.process(payload, root)
    with pytest.raises(ValueError, match='already claimed'):
        c.process(payload, root)
    assert commands == [('worktree', 'remove', '--', str(target))]
    assert target.is_dir() and c.is_registered(root, target)


def test_git_environment_cannot_redirect_worktree_verification(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    monkeypatch.setenv('GIT_DIR', str(root / 'missing-git-directory'))

    assert c.process(payload, root)['cleanup_mode'] == 'same_session_post_tool_empty_dir_equivalent'
    assert not target.exists()


def test_empty_deregistered_worktree_is_removed_with_prior_git_proof(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)

    assert c.process(payload, root)['cleanup_mode'] == 'same_session_post_tool_empty_dir_equivalent'
    assert not target.exists()


def test_already_removed_worktree_is_a_noop(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    git(root, 'worktree', 'remove', str(target))

    assert c.process(payload, root)['cleanup_mode'] == 'already_removed'
    assert not pending_file(root).with_suffix('.lock').exists()


def test_missing_directory_with_a_live_registration_is_not_a_success(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    moved = target.with_name('moved worktree')
    target.rename(moved)
    with pytest.raises(ValueError, match='missing worktree is still registered'):
        c.process(payload, root)
    assert c.is_registered(root, target)
    assert (moved / 'file').read_text(encoding='utf-8') == 'test'


@pytest.mark.parametrize('invalid', [
    {'tool_name': 'EnterWorktree'},
    {'tool_input': {'action': 'keep'}},
    {'tool_input': {}},
    {'tool_input': 'remove'},
    {'tool_input': None},
    {'tool_use_id': ''},
    {'tool_use_id': '  '},
    {'tool_use_id': None},
    {'tool_use_id': 1},
])
def test_exit_requires_exact_tool_remove_action_and_use_id(case, monkeypatch, invalid):
    root, target, _, _, payload = case
    observe(case, monkeypatch)

    with pytest.raises(ValueError, match='invalid exit context'):
        c.process(dict(payload, **invalid), root)
    assert target.exists()
    assert not pending_file(root).with_suffix('.lock').exists()


@pytest.mark.parametrize('field,value', [
    ('authorized_by', 'agent'), ('authorized_by', None),
    ('repo_root', None), ('target_path', None), ('session_id', 'other'),
    ('session_id', None), ('expected_head', 'a' * 40), ('expected_head', None),
])
def test_deregistered_worktree_requires_all_manifest_fields(case, monkeypatch, field, value):
    root, target, auth, manifest, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    if value is None:
        del manifest[field]
    else:
        manifest[field] = value
    auth.write_text(json.dumps(manifest), encoding='utf-8')

    with pytest.raises((KeyError, ValueError)):
        c.process(payload, root)
    assert target.is_dir()


def test_missing_manifest_rejects_cleanup(case, monkeypatch):
    root, target, auth, _, payload = case
    observe(case, monkeypatch)
    auth.unlink()
    with pytest.raises(FileNotFoundError):
        c.process(payload, root)
    assert target.is_dir()


def test_manifest_inside_target_rejected_before_git_status(case, monkeypatch):
    root, target, _, manifest, payload = case
    observe(case, monkeypatch)
    auth = target / 'self.ignored'
    auth.write_text(json.dumps(manifest), encoding='utf-8')
    monkeypatch.setenv('H376_WORKTREE_CLEANUP_AUTH_FILE', str(auth))

    with pytest.raises(ValueError, match='manifest is inside target'):
        c.process(payload, root)
    assert auth.is_file()
    assert not pending_file(root).with_suffix('.lock').exists()


def test_deregistered_path_never_registered_at_observation_is_preserved(case, monkeypatch):
    root, target, _, _, payload = case
    deregister_as_empty(root, target)
    observe(case, monkeypatch)

    with pytest.raises(ValueError, match='does not prove the authorized worktree'):
        c.process(payload, root)
    assert target.is_dir()


@pytest.mark.parametrize('field,value', [('git_common_dir', 'other'), ('repo_root', 'other'),
                                         ('session_id', 'other'), ('head', 'f' * 40)])
def test_deregistered_worktree_requires_matching_pre_removal_snapshot(case, monkeypatch, field, value):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    pending = pending_file(root)
    snapshot = json.loads(pending.read_text(encoding='utf-8'))
    snapshot[field] = value
    pending.write_text(json.dumps(snapshot), encoding='utf-8')

    with pytest.raises(ValueError, match='does not prove the authorized worktree'):
        c.process(payload, root)
    assert target.is_dir()


def test_deregistered_directory_requires_prior_observation(case):
    root, target, _, _, payload = case
    deregister_as_empty(root, target)
    with pytest.raises(FileNotFoundError):
        c.process(payload, root)
    assert target.is_dir()


def test_deregistered_nonempty_directory_is_preserved(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    kept = target / 'keep'
    kept.write_text('keep', encoding='utf-8')

    with pytest.raises(ValueError, match='not empty'):
        c.process(payload, root)
    assert kept.is_file()


def test_directory_swap_rejected_even_after_deregistration(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    original = target.rename(target.with_name('original'))
    target.mkdir()

    with pytest.raises(ValueError, match='identity changed'):
        c.process(payload, root)
    assert original.is_dir()
    assert target.is_dir()
    assert pending_file(root).with_suffix('.lock').is_file()


def test_claim_is_single_use_across_concurrent_invocations(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    first_claimed = Event()
    release_first = Event()

    def pause_after_claim(_):
        first_claimed.set()
        assert release_first.wait(10)
        return 0

    monkeypatch.setattr(c, 'delete_access', pause_after_claim)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(c.process, payload, root)
        try:
            assert first_claimed.wait(10)
            second = workers.submit(c.process, dict(payload, tool_use_id='exit-2'), root)
            with pytest.raises(ValueError, match='already claimed'):
                second.result(timeout=10)
            assert target.is_dir()
        finally:
            release_first.set()
        assert first.result(timeout=10)['cleanup_mode'] == 'same_session_post_tool_empty_dir_equivalent'
    assert not target.exists()
    assert pending_file(root).with_suffix('.lock').read_text(encoding='utf-8') == 'exit-1'


def test_delete_access_failed_claim_cannot_be_retried(case, monkeypatch):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    with monkeypatch.context() as patch:
        patch.setattr(c, 'delete_access', lambda _: 32)
        with pytest.raises(ValueError, match='delete access'):
            c.process(payload, root)
    with pytest.raises(ValueError, match='already claimed'):
        c.process(payload, root)
    assert target.is_dir()


def test_registered_worktree_head_changes_after_observation(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    git(target, 'commit', '--allow-empty', '-m', 'changed head')
    with pytest.raises(ValueError, match='worktree HEAD changed'):
        c.process(payload, root)
    assert target.is_dir()


@pytest.mark.parametrize('name', ['file', 'untracked', 'cache.ignored'])
def test_registered_worktree_with_modified_untracked_or_ignored_file_is_preserved(case, monkeypatch, name):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    (target / name).write_text('keep', encoding='utf-8')
    with pytest.raises(ValueError, match='worktree is not clean'):
        c.process(payload, root)
    assert (target / name).read_text(encoding='utf-8') == 'keep'


@pytest.mark.parametrize('name', ['sessions/active.json', 'cache.ignored'])
def test_runtime_file_blocks_cleanup(case, monkeypatch, name):
    root, target, auth, manifest, payload = case
    runtime_file = target / 'artifacts/runtime' / name
    runtime_file.parent.mkdir(parents=True)
    runtime_file.write_text('keep', encoding='utf-8')
    if name.startswith('sessions'):
        git(target, 'add', str(runtime_file))
        git(target, 'commit', '-m', 'tracked runtime file')
        manifest['expected_head'] = git(target, 'rev-parse', 'HEAD')
        assert git(target, 'status', '--porcelain', '--ignored=matching', '--untracked-files=all') == ''
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)

    with pytest.raises(ValueError, match='runtime artifacts'):
        c.process(payload, root)
    assert runtime_file.read_text(encoding='utf-8') == 'keep'


@pytest.mark.parametrize('flag', ['--assume-unchanged', '--skip-worktree'])
def test_index_flags_that_hide_changes_preserve_worktree(case, monkeypatch, flag):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    git(target, 'update-index', flag, 'file')
    (target / 'file').write_text('keep', encoding='utf-8')
    assert not git(target, 'status', '--porcelain')
    with pytest.raises(ValueError, match='index flags suppress'):
        c.process(payload, root)
    assert (target / 'file').read_text(encoding='utf-8') == 'keep'


def test_nested_git_metadata_is_preserved_even_when_status_is_clean(case, monkeypatch):
    root, target, auth, manifest, payload = case
    nested = target / 'tracked-subdirectory'
    nested.mkdir()
    (nested / 'tracked').write_text('tracked', encoding='utf-8')
    git(target, 'add', 'tracked-subdirectory/tracked')
    git(target, 'commit', '-m', 'track a nested directory')
    manifest['expected_head'] = git(target, 'rev-parse', 'HEAD')
    authorize_git_removal(auth, manifest)
    git(nested, 'init')
    assert not git(target, 'status', '--porcelain', '--ignored=matching', '--untracked-files=all')
    observe(case, monkeypatch)
    run_git = c.git

    def prevent_remove(repo, *args, **kwargs):
        assert args[:2] != ('worktree', 'remove')
        return run_git(repo, *args, **kwargs)

    monkeypatch.setattr(c, 'git', prevent_remove)
    with pytest.raises(ValueError, match='nested Git metadata'):
        c.process(payload, root)
    assert (nested / '.git' / 'HEAD').is_file()
    assert c.is_registered(root, target)


def test_fresh_blob_check_rejects_edit_hidden_from_git_status(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    tracked = target / 'file'
    times = tracked.stat()
    tracked.write_text('keep', encoding='utf-8')
    os.utime(tracked, ns=(times.st_atime_ns, times.st_mtime_ns))
    run_git = c.git

    def simulate_clean_cache(repo, *args, **kwargs):
        assert args[:2] != ('worktree', 'remove')
        if repo == target and args[0] == 'status':
            return ''
        return run_git(repo, *args, **kwargs)

    monkeypatch.setattr(c, 'git', simulate_clean_cache)
    with pytest.raises(ValueError, match='tracked content differs from the index'):
        c.process(payload, root)
    assert tracked.read_text(encoding='utf-8') == 'keep'
    assert c.is_registered(root, target)


def test_locked_descendant_preserves_git_registration(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    monkeypatch.setattr(c, 'delete_access', lambda path: 32 if Path(path) == target / 'file' else 0)
    with pytest.raises(ValueError, match='delete access denied within'):
        c.process(payload, root)
    assert (target / 'file').is_file()
    assert c.is_registered(root, target)


def test_pending_cherry_pick_metadata_preserves_worktree(case, monkeypatch):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    git_dir = Path(git(target, 'rev-parse', '--absolute-git-dir'))
    cherry_pick = git_dir / 'CHERRY_PICK_HEAD'
    cherry_pick.write_text(manifest['expected_head'] + '\n', encoding='utf-8')
    assert not git(target, 'status', '--porcelain')
    with pytest.raises(ValueError, match='pending or unexpected Git state'):
        c.process(payload, root)
    assert cherry_pick.is_file()
    assert c.is_registered(root, target)


@pytest.mark.parametrize('location', ['target', 'descendant_dir', 'descendant_file'])
def test_reparse_attribute_rejected(case, monkeypatch, location):
    root, target, _, _, payload = case
    observe(case, monkeypatch)
    deregister_as_empty(root, target)
    guarded = target
    if location != 'target':
        guarded = target / 'nested' / 'entry'
        guarded.parent.mkdir()
        if location == 'descendant_dir':
            guarded.mkdir()
        else:
            guarded.touch()

    lstat = Path.lstat

    def fake_lstat(path):
        info = lstat(path)
        if path == guarded:
            return SimpleNamespace(st_mode=info.st_mode,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'lstat', fake_lstat)
        with pytest.raises(ValueError, match='reparse point|not empty'):
            c.process(payload, root)
    assert guarded.exists()


@pytest.mark.skipif(os.name != 'nt', reason='requires Windows junctions')
def test_descendant_junction_preserves_external_files(case, monkeypatch, tmp_path):
    root, target, auth, manifest, payload = case
    authorize_git_removal(auth, manifest)
    observe(case, monkeypatch)
    outside = tmp_path / 'outside'
    outside.mkdir()
    protected = outside / 'protected'
    protected.write_text('keep', encoding='utf-8')
    junction = target / 'junction'
    subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(junction), str(outside)],
                   check=True, capture_output=True)

    with pytest.raises(ValueError, match='reparse point'):
        c.process(payload, root)
    assert protected.read_text(encoding='utf-8') == 'keep'
    assert junction.exists()
