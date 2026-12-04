"""Fail-closed, explicitly authorized Claude worktree cleanup on Windows."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

_SESSION = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_HEAD = re.compile(r'[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?\Z')
_RUNTIME = Path('artifacts', 'runtime')


def is_reparse_point(info):
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def safe_path(value, *, missing_ok=False):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError('absolute path required')
    path = Path(os.path.abspath(path))
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if missing_ok and part == path:
                return path
            raise
        if is_reparse_point(info):
            raise ValueError('reparse point')
    if os.path.normcase(str(path.resolve(strict=True))) != os.path.normcase(str(path)):
        raise ValueError('path is not canonical')
    return path


def delete_access(path):
    if os.name != 'nt':
        return -1
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(str(path), 0x10000, 7, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        return ctypes.get_last_error()
    kernel.CloseHandle(handle)
    return 0


def git(root, *args, input_text=None):
    # Inherited Git overrides can redirect the repository, index or worktree.
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith('GIT_')}
    # Windows executable lookup can otherwise select Git from the hook's cwd.
    name = 'git.exe' if os.name == 'nt' else 'git'
    for entry in os.get_exec_path(environment):
        directory = Path(entry)
        executable = directory / name
        if directory.is_absolute() and executable.is_file() and os.access(executable, os.X_OK):
            break
    else:
        raise FileNotFoundError('Git is unavailable on the absolute host PATH')
    return subprocess.run(
        [str(executable), '-C', str(root), *args], check=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, input=input_text, text=True, encoding='utf-8', env=environment,
    ).stdout.strip()


def git_common_dir(root):
    if safe_path(git(root, 'rev-parse', '--show-toplevel')) != root:
        raise ValueError('not the exact Git worktree root')
    return safe_path(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir'))


def is_registered(root, target):
    records = git(root, 'worktree', 'list', '--porcelain', '-z').split('\0\0')
    return any(Path(record.partition('\0')[0][9:]) == target
               for record in records if record.startswith('worktree '))


def directory_identity(path):
    info = safe_path(path).lstat()
    if is_reparse_point(info) or not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ValueError('cannot identify target directory')
    return info.st_dev, info.st_ino


def check_removal_tree(path, *, linked_checkout=False):
    directories = [path]
    while directories:
        directory = directories.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if is_reparse_point(info):
                    raise ValueError('worktree or Git metadata contains a reparse point')
                if linked_checkout and entry.name.rstrip(' .').casefold() == '.git':
                    if directory != path or not stat.S_ISREG(info.st_mode):
                        raise ValueError('worktree contains nested Git metadata')
                if delete_access(entry.path) != 0:
                    raise ValueError('delete access denied within worktree or Git metadata')
                if stat.S_ISDIR(info.st_mode):
                    directories.append(Path(entry.path))


def check_worktree_metadata(git_dir):
    ordinary = {'HEAD', 'ORIG_HEAD', 'index', 'gitdir', 'commondir', 'COMMIT_EDITMSG', 'config.worktree'}
    for entry in git_dir.iterdir():
        if entry.name in ordinary and entry.is_file():
            continue
        if entry.name == 'logs' and entry.is_dir():
            if all(log.name == 'HEAD' and log.is_file() for log in entry.iterdir()):
                continue
        if entry.name == 'refs' and entry.is_dir() and not any(entry.iterdir()):
            continue
        raise ValueError('worktree metadata contains pending or unexpected Git state')


def verify_tracked_contents(target):
    paths, expected_blobs = [], []
    for entry in git(target, 'ls-files', '-v', '--stage', '-z').split('\0'):
        if not entry:
            continue
        details, separator, filename = entry.partition('\t')
        fields = details.split()
        if len(fields) != 4 or fields[0] != 'H':
            raise ValueError('index flags suppress worktree change detection')
        _, mode, blob, stage = fields
        relative = Path(filename)
        if (not separator or not filename or filename.startswith('"') or '\n' in filename or '\r' in filename
                or relative.anchor or '..' in relative.parts
                or mode not in ('100644', '100755') or stage != '0' or not _HEAD.fullmatch(blob)):
            raise ValueError('unsupported Git index entry for worktree cleanup')
        paths.append(filename)
        expected_blobs.append(blob)
    # A fresh, Git-normalized hash catches modifications hidden by the Windows stat cache.
    measured = git(target, 'hash-object', '--stdin-paths',
                   input_text=''.join(path + '\n' for path in paths)).splitlines()
    if measured != expected_blobs:
        raise ValueError('tracked content differs from the index')


def remove_registered_worktree(root, target, common, expected, identity):
    if git_common_dir(target) != common:
        raise ValueError('worktree Git common directory changed')
    if git(target, 'rev-parse', 'HEAD') != expected:
        raise ValueError('worktree HEAD changed')
    git_dir = safe_path(git(target, 'rev-parse', '--absolute-git-dir'))
    if git_dir.parent != common / 'worktrees':
        raise ValueError('not a linked Git worktree')
    if os.path.lexists(target / _RUNTIME):
        raise ValueError('worktree contains runtime artifacts')
    check_removal_tree(target, linked_checkout=True)
    check_removal_tree(git_dir)
    check_worktree_metadata(git_dir)
    # Refuse settings or index flags that can hide local changes from Git status.
    config = dict(item.split('\n', 1) if '\n' in item else (item, '')
                  for item in git(target, 'config', '--null', '--list').split('\0') if item)
    if any(config.get(key, 'false').lower() not in ('false', 'no', 'off', '0')
           for key in ('core.fsmonitor', 'core.ignorestat')):
        raise ValueError('Git configuration can suppress worktree change detection')
    if git(target, 'status', '--porcelain=v1', '--untracked-files=all',
           '--ignored=matching', '--ignore-submodules=none'):
        raise ValueError('worktree is not clean')
    verify_tracked_contents(target)
    if git(target, 'rev-parse', 'HEAD') != expected:
        raise ValueError('worktree HEAD changed')
    if directory_identity(target) != identity:
        raise ValueError('target directory identity changed')
    git(root, 'worktree', 'remove', '--', str(target))


def observation_dir(root, sid):
    parent = root
    for component in (*_RUNTIME.parts, 'hook-observations', sid):
        parent = parent / component
        parent.mkdir(exist_ok=True)
        safe_path(parent)
    return parent


def pending_path(root, sid, target):
    directory = root / _RUNTIME / 'hook-observations' / sid
    if root.is_relative_to(target) or directory.is_relative_to(target):
        raise ValueError('target contains the repository or observation directory')
    digest = hashlib.sha256(os.path.normcase(str(target)).encode('utf-8')).hexdigest()
    return directory / f'worktree-cleanup-pending-{digest}.json'


def observe_removal(root, sid, target):
    pending = pending_path(root, sid, target)
    identity = directory_identity(target)
    error = delete_access(target)
    obj = {'event': 'WorktreeRemove', 'session_id': sid, 'worktree_path': str(target),
           'repo_root': str(root), 'winerror': error, 'st_dev': identity[0], 'st_ino': identity[1]}
    if error != 32:
        return obj
    registered = False
    head = target_common = None
    try:
        common = git_common_dir(root)
        if is_registered(root, target):
            target_common = git_common_dir(target)
            head = git(target, 'rev-parse', 'HEAD')
            registered = (target_common == common and directory_identity(target) == identity)
    except (OSError, ValueError, subprocess.SubprocessError):
        # Keep the Win32 observation even when Git cannot prove ownership.
        pass
    obj.update(is_registered=registered, head=head,
               git_common_dir=str(target_common) if target_common is not None else None,
               result='native_worktree_remove_blocked_winerror_32')
    observation_dir(root, sid)
    # Publish a complete snapshot atomically without replacing the first observation.
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=pending.parent,
                                         delete=False) as stream:
            temp_name = stream.name
            json.dump(obj, stream, ensure_ascii=False)
        try:
            os.link(temp_name, pending)
        except FileExistsError:
            pass
    finally:
        if temp_name is not None:
            os.unlink(temp_name)
    return obj


def cleanup_after_exit(payload, root, sid):
    tool_input = payload.get('tool_input')
    tool_use_id = payload.get('tool_use_id')
    if (payload.get('tool_name') != 'ExitWorktree' or not isinstance(tool_input, dict) or
            tool_input.get('action') != 'remove' or not isinstance(tool_use_id, str) or
            not tool_use_id.strip() or safe_path(payload['cwd']) != root):
        raise ValueError('invalid exit context')
    authfile = safe_path(os.environ.get('H376_WORKTREE_CLEANUP_AUTH_FILE',
                         root / '.governance' / 'authorized-worktree-cleanup.json'))
    auth = json.loads(authfile.read_text(encoding='utf-8'))
    if not isinstance(auth, dict) or auth.get('authorized_by') != 'owner':
        raise ValueError('owner authorization required')
    target = safe_path(auth['target_path'], missing_ok=True)
    if authfile.is_relative_to(target):
        raise ValueError('authorization manifest is inside target worktree')
    if safe_path(auth['repo_root']) != root or auth['session_id'] != sid:
        raise ValueError('authorization mismatch')
    expected = auth['expected_head']
    if not isinstance(expected, str) or not _HEAD.fullmatch(expected):
        raise ValueError('invalid expected head')
    expected = expected.lower()
    pending = pending_path(root, sid, target)
    result = {'event': 'PostToolUse', 'session_id': sid, 'worktree_path': str(target)}
    try:
        target.lstat()
    except FileNotFoundError:
        if auth.get('allow_git_worktree_remove') is True and is_registered(root, target):
            raise ValueError('missing worktree is still registered')
        return dict(result, cleanup_mode='already_removed')

    common = git_common_dir(root)
    snapshot = json.loads(safe_path(pending).read_text(encoding='utf-8'))
    if (not isinstance(snapshot, dict) or snapshot.get('event') != 'WorktreeRemove' or
            snapshot.get('session_id') != sid or Path(snapshot['repo_root']) != root or
            Path(snapshot['worktree_path']) != target or snapshot.get('winerror') != 32 or
            snapshot.get('is_registered') is not True or snapshot.get('head') != expected or
            Path(snapshot['git_common_dir']) != common):
        raise ValueError('pending observation does not prove the authorized worktree')
    identity = snapshot['st_dev'], snapshot['st_ino']
    if any(type(component) is not int for component in identity):
        raise ValueError('invalid pending directory identity')
    try:
        with pending.with_suffix('.lock').open('x', encoding='utf-8') as claim:
            claim.write(tool_use_id)
    except FileExistsError as error:
        raise ValueError('pending observation already claimed') from error
    if directory_identity(target) != identity:
        raise ValueError('target directory identity changed')

    if delete_access(target) != 0:
        raise ValueError('delete access denied')
    before = (git(root, 'rev-parse', 'HEAD'), git(root, 'status', '--porcelain'))
    if is_registered(root, target):
        if auth.get('allow_git_worktree_remove') is not True:
            raise ValueError('worktree still registered')
        remove_registered_worktree(root, target, common, expected, identity)
        mode = 'same_session_post_tool_git_worktree_remove'
    else:
        if list(target.iterdir()):
            raise ValueError('target directory is not empty')
        if directory_identity(target) != identity:
            raise ValueError('target directory identity changed')
        os.rmdir(target)
        mode = 'same_session_post_tool_empty_dir_equivalent'
    if os.path.lexists(target) or (git(root, 'rev-parse', 'HEAD'), git(root, 'status', '--porcelain')) != before:
        raise ValueError('post-cleanup verification failed')
    if is_registered(root, target):
        raise ValueError('still registered')
    return dict(result, cleanup_mode=mode)


def process(payload, root):
    if not isinstance(payload, dict):
        raise ValueError('invalid payload')
    root = safe_path(root)
    sid = payload.get('session_id')
    if not isinstance(sid, str) or not _SESSION.fullmatch(sid):
        raise ValueError('invalid session')
    event = payload.get('hook_event_name')
    if event == 'WorktreeRemove':
        return observe_removal(root, sid, safe_path(payload['worktree_path']))
    if event == 'PostToolUse':
        return cleanup_after_exit(payload, root, sid)
    raise ValueError('invalid event')


def main():
    try:
        payload = json.load(sys.stdin)
        root = os.environ['CLAUDE_PROJECT_DIR']
        process(payload, root)
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return 1


if __name__ == '__main__':
    sys.exit(main())
