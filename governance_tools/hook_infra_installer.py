"""Opt-in configuration of shared hook infrastructure."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

DEFAULT_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
TOOL = 'runtime_hooks/adapters/shared_tool_hook.py'
LIFE = 'runtime_hooks/adapters/shared_lifecycle_ext.py'
ERROR = 'runtime_hooks/adapters/shared_error_hook.py'
CORE = {e: 'runtime_hooks/adapters/antigravity/' + s + '.py' for e, s in [('SessionStart', 'session_start'), ('PreInvocation', 'pre_invocation'), ('PostInvocation', 'post_invocation'), ('Stop', 'stop')]}
SCRIPTS = (TOOL, LIFE, ERROR, *CORE.values())
LOCATIONS = {'codex': '.codex/hooks.json', 'claude': '.claude/settings.json', 'copilot': '.github/hooks/ai-governance-hook-infra.json', 'vscode': '.github/hooks/ai-governance-vscode-infra.json', 'antigravity': '.agents/hooks.json'}
CAPS = ('antigravity_core', 'tool_hooks', 'destructive_guard', 'lifecycle_ext', 'pre_compact', 'memory_delivery', 'failure_hooks', 'permission_hooks', 'post_compact', 'extended_claude_events')
NOTE = 'Configuration only; live native execution is verified separately.'
CODEX_TRUST_NOTE = 'Codex requires explicit /hooks trust approval before repository hooks execute.'
ANTIGRAVITY_HOOK_NAME = 'ai-governance-hook-infra'


def _ps_quote(arg):
    if not arg or re.search(r'[^A-Za-z0-9._:/\\-]', arg):
        return "'" + arg.replace("'", "''") + "'"
    return arg


def _cmd_quote(arg):
    return arg if re.fullmatch(r'[A-Za-z0-9._:/\\-]+', arg) else '"' + arg.replace('"', r'\"') + '"'


def _path(repo, platform):
    if platform not in LOCATIONS:
        raise ValueError('unknown platform: ' + str(platform))
    return Path(repo) / LOCATIONS[platform]


def _grouped(platform, event):
    return platform in ('claude', 'codex') or (platform == 'antigravity' and event in ('PreToolUse', 'PostToolUse'))


def _load(path, platform):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    if raw.startswith(b'\xef\xbb\xbf'):
        raise ValueError('UTF-8 BOM is not allowed')
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError) as exc:
        raise ValueError('invalid UTF-8 or JSON: ' + str(exc)) from exc
    if not isinstance(data, dict) or (platform != 'antigravity' and not isinstance(data.get('hooks', {}), dict)):
        raise ValueError('hooks must be an object')
    containers = data.values() if platform == 'antigravity' else [data.get('hooks', {})]
    for hooks in containers:
        if not isinstance(hooks, dict):
            raise ValueError('named hook must be an object')
        for event, entries in hooks.items():
            if platform == 'antigravity' and event == 'enabled':
                if type(entries) is not bool:
                    raise ValueError('enabled must be a boolean')
                continue
            if not isinstance(entries, list) or not all(isinstance(x, dict) for x in entries):
                raise ValueError('hooks.' + event + ' must be a list of objects')
            if _grouped(platform, event):
                for group in entries:
                    if not isinstance(group.get('hooks'), list) or not all(isinstance(h, dict) for h in group['hooks']):
                        raise ValueError('hooks.' + event + ' must contain hook groups')
    return data


def _managed(handler, platform):
    scripts = (TOOL, LIFE, ERROR) if platform == 'codex' else SCRIPTS
    return any(script in str(handler.get(key, '')).replace('\\', '/') for script in scripts for key in ('command', 'bash', 'powershell'))


def _remove(data, platform):
    removed = 0
    containers = data.values() if platform == 'antigravity' else [data.get('hooks', {})]
    for hooks in containers:
        removed += _remove_from_hooks(hooks, platform)
    if platform == 'antigravity' and removed and set(data.get(ANTIGRAVITY_HOOK_NAME, {})) <= {'enabled'}:
        data.pop(ANTIGRAVITY_HOOK_NAME, None)
    return removed


def _remove_from_hooks(hooks, platform):
    removed = 0
    for event in list(hooks):
        if platform == 'antigravity' and event == 'enabled':
            continue
        kept = []
        for entry in hooks[event]:
            if _grouped(platform, event):
                handlers = entry['hooks']
                rest = [h for h in handlers if not _managed(h, platform)]
                removed += len(handlers) - len(rest)
                if rest or not handlers:
                    kept.append({**entry, 'hooks': rest})
            elif _managed(entry, platform):
                removed += 1
            else:
                kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return removed


def _command(repo, framework, platform, script, args):
    target = (Path(framework).resolve() / script)
    try:
        rel = target.relative_to(Path(repo).resolve()).as_posix()
    except ValueError:
        rel = None
    path = target.as_posix()
    if platform == 'claude' and rel is not None:
        bash = 'python "$CLAUDE_PROJECT_DIR"/' + shlex.quote(rel)
    elif platform == 'copilot':
        bash = 'python ' + shlex.quote(rel if rel is not None else path)
    else:
        bash = 'python ' + _cmd_quote(path)
    tail = ' '.join(args)
    bash += (' ' + tail) if tail else ''
    if platform == 'copilot':
        ps = 'python ' + _ps_quote(rel if rel is not None else path)
        ps += (' ' + tail) if tail else ''
        return {'type': 'command', 'bash': bash, 'powershell': ps, 'timeoutSec': 10}
    return {'type': 'command', 'command': bash, 'timeout': 10}


def _expected(repo, platform, framework, caps):
    events = []
    if caps['antigravity_core']:
        events.extend((event, script, ['--project-root', _cmd_quote(Path(repo).resolve().as_posix())] if event == 'SessionStart' else []) for event, script in CORE.items())
    if caps['tool_hooks']:
        for name, event in [('PreToolUse', 'pre_tool_use'), ('PostToolUse', 'post_tool_use')]:
            args = ['--platform', platform, '--event', event]
            if event == 'pre_tool_use' and caps['destructive_guard']:
                args.append('--enable-destructive-guard')
            events.append((name, TOOL, args))
    if caps['lifecycle_ext']:
        for name, event in [('SubagentStart', 'subagent_start'), ('SubagentStop', 'subagent_stop')]:
            events.append((name, LIFE, ['--platform', platform, '--event', event]))
        if caps['pre_compact']:
            args = ['--platform', platform, '--event', 'pre_compact']
            if caps['memory_delivery']:
                args.append('--enable-memory-delivery')
            events.append(('PreCompact', LIFE, args))
    if caps['failure_hooks']:
        if platform != 'codex':
            events.append(('PostToolUseFailure', TOOL, ['--platform', platform, '--event', 'post_tool_use_failure']))
        if platform != 'claude':
            name, event = {'codex': ('Interrupt', 'interrupt'), 'copilot': ('ErrorOccurred', 'error_occurred'), 'vscode': ('ErrorOccurred', 'error_occurred')}.get(platform, ('StopFailure', 'stop_failure'))
            events.append((name, ERROR, ['--platform', platform, '--event', event]))
    if caps['permission_hooks']:
        events.append(('PermissionRequest', TOOL, ['--platform', platform, '--event', 'permission_request']))
        if platform == 'claude':
            events.append(('PermissionDenied', TOOL, ['--platform', platform, '--event', 'permission_denied']))
    if caps['post_compact']:
        args = ['--platform', platform, '--event', 'post_compact']
        if caps['memory_delivery']:
            args.append('--enable-memory-delivery')
        events.append(('PostCompact', LIFE, args))
    if caps['extended_claude_events']:
        for name, event in [('TaskCompleted', 'task_completed'), ('TeammateIdle', 'teammate_idle'), ('WorktreeCreate', 'worktree_create'), ('WorktreeRemove', 'worktree_remove'), ('ConfigChange', 'config_change')]:
            events.append((name, LIFE, ['--platform', platform, '--event', event]))
    result = {}
    for name, script, args in events:
        if platform == 'copilot':
            name = name[0].lower() + name[1:]
        handler = _command(repo, framework, platform, script, args)
        if platform == 'codex' and name == 'Interrupt':
            handler['timeout'] = 3
        result[name] = {'matcher': '*', 'hooks': [handler]} if _grouped(platform, name) else handler
    return result


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=path.parent, delete=False) as f:
            tmp = f.name
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write('\n')
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            os.unlink(tmp)


def _entries(data, platform):
    containers = data.items() if platform == 'antigravity' else [(None, data.get('hooks', {}))]
    for name, hooks in containers:
        for event, entries in hooks.items():
            if platform == 'antigravity' and event == 'enabled':
                continue
            for entry in entries:
                handlers = entry['hooks'] if _grouped(platform, event) else [entry]
                for handler in handlers:
                    if _managed(handler, platform):
                        yield name, event, entry, handler


def _validate_caps(platform, caps):
    if caps['antigravity_core'] and platform != 'antigravity':
        return 'antigravity core is only valid for antigravity'
    if caps['destructive_guard'] and not caps['tool_hooks']:
        return 'destructive guard requires tool hooks'
    if caps['lifecycle_ext'] and platform == 'antigravity':
        return 'lifecycle extension is unavailable for antigravity'
    if caps['pre_compact'] and platform == 'vscode':
        return 'VS Code PreCompact does not consume additionalContext'
    if platform == 'copilot' and caps['pre_compact'] and caps['memory_delivery']:
        return 'Copilot preCompact is notification-only and does not consume additionalContext; use sessionStart for context delivery'
    if caps['pre_compact'] and (not caps['lifecycle_ext'] or platform not in ('claude', 'copilot', 'codex')):
        return 'pre compact requires lifecycle extension on claude, copilot, or codex'
    if caps['failure_hooks'] and platform == 'antigravity':
        return 'antigravity encodes failures in PostToolUse and Stop'
    if caps['permission_hooks'] and platform == 'antigravity':
        return 'permission hooks are unavailable for antigravity'
    if caps['post_compact'] and platform == 'claude':
        return 'PostCompact is not yet supported in Claude Code 2.1.x; use SessionStart (compact) for post-compact recovery'
    if caps['post_compact'] and (not caps['lifecycle_ext'] or platform not in ('claude', 'codex')):
        return 'post compact requires lifecycle extension on claude or codex; unavailable on other platforms'
    if caps['extended_claude_events'] and platform != 'claude':
        return 'extended events are only available on claude'
    if caps['memory_delivery'] and not (caps['pre_compact'] or caps['post_compact']):
        return 'memory delivery requires pre compact or post compact'
    return None


def _verify(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT):
    path = _path(repo_root, platform)
    caps = dict.fromkeys(CAPS, False)
    result = {'platform': platform, 'location': str(path), 'state': 'NOT_INSTALLED', 'installed': False, 'capabilities': caps, 'scripts_present': {}, 'note': NOTE}
    if platform == 'codex':
        result['trust_note'] = CODEX_TRUST_NOTE
    try:
        data = _load(path, platform)
    except (OSError, ValueError) as exc:
        result.update(state='UNREADABLE', error=str(exc))
        return result
    found = list(_entries(data, platform))
    if not found:
        if platform == 'antigravity' and data.get(ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is False:
            result['state'] = 'STALE_OR_DUPLICATE'
        return result
    names = set()
    for name, event, group, handler in found:
        command = ' '.join(str(handler.get(k, '')) for k in ('command', 'bash', 'powershell')).replace('\\', '/')
        for script in SCRIPTS:
            if script in command:
                result['scripts_present'][script] = (Path(framework_root) / script).is_file()
        names.add(event.lower())
        if '--enable-destructive-guard' in command:
            caps['destructive_guard'] = True
        if '--enable-memory-delivery' in command:
            caps['memory_delivery'] = True
    caps['antigravity_core'] = bool(names & {'sessionstart', 'preinvocation', 'postinvocation', 'stop'})
    caps['tool_hooks'] = bool(names & {'pretooluse', 'posttooluse'})
    caps['lifecycle_ext'] = bool(names & {'subagentstart', 'subagentstop'})
    caps['pre_compact'] = 'precompact' in names
    caps['post_compact'] = 'postcompact' in names
    caps['failure_hooks'] = bool(names & {'posttoolusefailure', 'stopfailure', 'erroroccurred', 'interrupt'})
    caps['permission_hooks'] = bool(names & {'permissionrequest', 'permissiondenied'})
    caps['extended_claude_events'] = bool(names & {'taskcreated', 'taskcompleted', 'teammateidle', 'worktreecreate', 'worktreeremove', 'instructionsloaded', 'configchange'})
    expected = _expected(repo_root, platform, framework_root, caps)
    actual = found
    correct = len(actual) == len(expected)
    for name, event, group, handler in actual:
        if platform == 'antigravity' and name != ANTIGRAVITY_HOOK_NAME:
            correct = False
        want = expected.get(event)
        if want is None:
            correct = False
        elif _grouped(platform, event):
            if group.get('matcher') != '*' or handler != want['hooks'][0]:
                correct = False
        elif handler != want:
            correct = False
    correct = correct and len({event for _, event, _, _ in actual}) == len(actual)
    correct = correct and all(result['scripts_present'].values())
    correct = correct and _validate_caps(platform, caps) is None
    if platform == 'antigravity':
        correct = correct and data.get(ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is not False
    if platform == 'copilot':
        correct = correct and type(data.get('version')) is int and data['version'] == 1
    result['state'] = 'CORRECTLY_INSTALLED' if correct else 'STALE_OR_DUPLICATE'
    result['installed'] = bool(correct)
    return result


def _install(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, enable_antigravity_core=False, enable_tool_hooks=False, enable_destructive_guard=False, enable_lifecycle_ext=False, enable_pre_compact=False, enable_memory_delivery=False, enable_failure_hooks=False, enable_permission_hooks=False, enable_post_compact=False, enable_extended_claude_events=False, allow_missing_scripts=False):
    path = _path(repo_root, platform)
    caps = dict(zip(CAPS, (enable_antigravity_core, enable_tool_hooks, enable_destructive_guard, enable_lifecycle_ext, enable_pre_compact, enable_memory_delivery, enable_failure_hooks, enable_permission_hooks, enable_post_compact, enable_extended_claude_events)))
    def outcome(**values):
        if platform == 'codex':
            values['trust_note'] = CODEX_TRUST_NOTE
        return values
    reason = _validate_caps(platform, caps)
    if reason:
        return outcome(status='blocked', location=str(path), message=reason)
    if not any(caps.values()):
        try:
            _load(path, platform)
        except (OSError, ValueError) as exc:
            return outcome(status='blocked', location=str(path), message=str(exc))
        return outcome(status='noop', location=str(path))
    expected = _expected(repo_root, platform, framework_root, caps)
    required = {s for s in SCRIPTS if any(s in json.dumps(e).replace('\\\\', '/') for e in expected.values())}
    missing = [s for s in sorted(required) if not (Path(framework_root) / s).is_file()]
    if missing and not allow_missing_scripts:
        return outcome(status='blocked', location=str(path), message='missing adapter scripts: ' + ', '.join(missing))
    try:
        data = _load(path, platform)
        before = json.dumps(data, sort_keys=True)
        _remove(data, platform)
        if platform == 'copilot':
            data.setdefault('version', 1)
        hooks = data.setdefault(ANTIGRAVITY_HOOK_NAME if platform == 'antigravity' else 'hooks', {})
        if platform == 'antigravity' and hooks.get('enabled') is False:
            hooks['enabled'] = True
        for event, entry in expected.items():
            hooks.setdefault(event, []).append(entry)
        if json.dumps(data, sort_keys=True) == before:
            return outcome(status='already_installed', location=str(path))
        _write(path, data)
    except (OSError, ValueError) as exc:
        return outcome(status='blocked', location=str(path), message=str(exc))
    return outcome(status='installed', location=str(path))


def _uninstall(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT):
    path = _path(repo_root, platform)
    try:
        data = _load(path, platform)
        if not _remove(data, platform):
            return {'status': 'not_installed', 'location': str(path)}
        if platform == 'antigravity' and not data:
            path.unlink()
        elif platform in ('copilot', 'vscode') and not data.get('hooks') and set(data) <= ({'hooks', 'version'} if platform == 'copilot' else {'hooks'}):
            path.unlink()
        else:
            _write(path, data)
    except (OSError, ValueError) as exc:
        return {'status': 'blocked', 'location': str(path), 'message': str(exc)}
    return {'status': 'uninstalled', 'location': str(path)}


def _harness(repo, mode=None):
    if mode not in (None, 'copilot', 'local'):
        raise ValueError('unknown VS Code harness: ' + str(mode))
    if mode is None:
        mode = 'copilot' if _path(repo, 'copilot').exists() or not _path(repo, 'vscode').exists() else 'local'
    return 'copilot' if mode == 'copilot' else 'vscode'


def _overlap(repo):
    try:
        a = {event.lower() for _, event, _, _ in _entries(_load(_path(repo, 'copilot'), 'copilot'), 'copilot')}
        b = {event.lower() for _, event, _, _ in _entries(_load(_path(repo, 'vscode'), 'vscode'), 'vscode')}
        return sorted(a & b)
    except (OSError, ValueError):
        return []


def _decorate(result, repo, platform, effective):
    if platform == 'vscode':
        result['platform'] = 'vscode'
        overlap = _overlap(repo)
        result['harness_mode'] = 'dual_overlap_warning' if overlap else ('copilot' if effective == 'copilot' else 'local')
        if overlap:
            result['duplicate_harness_warning'] = 'Managed events in both harness files may fire twice: ' + ', '.join(overlap)
    return result


def verify(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    return _decorate(_verify(repo_root, effective, framework_root), repo_root, platform, effective)


def install(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness='copilot', **options):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    # VS Code does not support compact events even when using the Copilot format.
    if platform == 'vscode' and (options.get('enable_pre_compact') or options.get('enable_post_compact')):
        return _decorate({'status': 'blocked', 'location': str(_path(repo_root, effective)), 'message': 'VS Code PreCompact does not consume additionalContext; compact hooks are unavailable'}, repo_root, platform, effective)
    return _decorate(_install(repo_root, effective, framework_root, **options), repo_root, platform, effective)


def upgrade(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None, **options):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    previous = _verify(repo_root, effective, framework_root)
    if previous['state'] == 'UNREADABLE':
        return _decorate({'status': 'blocked', 'location': previous['location'], 'message': previous['error']}, repo_root, platform, effective)
    if previous['state'] == 'NOT_INSTALLED':
        return _decorate({'status': 'not_installed', 'location': previous['location']}, repo_root, platform, effective)
    flags = {'enable_' + name: value for name, value in previous['capabilities'].items()}
    flags.update(options)
    if not any(flags.get('enable_' + name) for name in CAPS):
        result = _uninstall(repo_root, effective, framework_root)
        result['status'] = 'upgraded' if result['status'] == 'uninstalled' else result['status']
        return _decorate(result, repo_root, platform, effective)
    result = install(repo_root, platform, framework_root, vscode_harness=('copilot' if effective == 'copilot' else 'local'), **flags)
    result['status'] = {'installed': 'upgraded', 'already_installed': 'already_current'}.get(result['status'], result['status'])
    return result


def uninstall(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    return _decorate(_uninstall(repo_root, effective, framework_root), repo_root, platform, effective)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'upgrade', 'verify', 'uninstall'))
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--platform', choices=tuple(LOCATIONS), required=True)
    parser.add_argument('--framework-root', type=Path, default=DEFAULT_FRAMEWORK_ROOT)
    parser.add_argument('--vscode-harness', choices=('copilot', 'local'), default=None)
    for name in CAPS:
        parser.add_argument('--enable-' + name.replace('_', '-'), action='store_true', default=None)
    parser.add_argument('--allow-missing-scripts', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if args.action in ('install', 'upgrade'):
        options = {'enable_' + name: getattr(args, 'enable_' + name) for name in CAPS if getattr(args, 'enable_' + name) is not None}
        if args.action == 'install':
            result = install(args.repo, args.platform, args.framework_root, vscode_harness=args.vscode_harness or 'copilot', allow_missing_scripts=args.allow_missing_scripts, **options)
        else:
            result = upgrade(args.repo, args.platform, args.framework_root, vscode_harness=args.vscode_harness, allow_missing_scripts=args.allow_missing_scripts, **options)
    elif args.action == 'verify':
        result = verify(args.repo, args.platform, args.framework_root, vscode_harness=args.vscode_harness)
    else:
        result = uninstall(args.repo, args.platform, args.framework_root, vscode_harness=args.vscode_harness)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 1 if result.get('status') == 'blocked' or (args.action == 'verify' and not result['installed']) else 0


if __name__ == '__main__':
    sys.exit(main())
