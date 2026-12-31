"""Opt-in configuration of shared hook infrastructure."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from governance_tools.hook_host_probe import parse_version, probe_host, release_support
from runtime_hooks.core._bound_session_start import (
    MEMORY_DELIVERY_OPT_IN, memory_delivery_opt_in_path, read_memory_delivery_opt_in,
)

DEFAULT_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
TOOL = 'runtime_hooks/adapters/shared_tool_hook.py'
LIFE = 'runtime_hooks/adapters/shared_lifecycle_ext.py'
ERROR = 'runtime_hooks/adapters/shared_error_hook.py'
CORE = {e: 'runtime_hooks/adapters/antigravity/' + s + '.py' for e, s in [('SessionStart', 'session_start'), ('PreInvocation', 'pre_invocation'), ('PostInvocation', 'post_invocation'), ('Stop', 'stop')]}
CLAUDE_CLEANUP = 'runtime_hooks/adapters/claude_worktree_cleanup.py'
CLAUDE_CLEANUP_EVENTS = ('WorktreeRemove', 'PostToolUse:ExitWorktree')
CLAUDE_CLEANUP_NOTE = ('WorktreeRemove requires an existing custom/hook-managed remover in project settings; '
                       'default cleanup removes an empty directory non-recursively after Git deregistration. '
                       'An owner manifest with allow_git_worktree_remove=true also authorizes ordinary Git '
                       'removal of the same clean linked worktree after ExitWorktree.')
CODEX_OBSERVER = 'runtime_hooks/adapters/codex/session_observations.py'
SCRIPTS = (TOOL, LIFE, ERROR, *CORE.values(), CODEX_OBSERVER, CLAUDE_CLEANUP)
CODEX_OBSERVATIONS = {'codex_post_model_request': 'PostModelRequest', 'codex_session_end': 'SessionEnd'}
LOCATIONS = {'codex': '.codex/hooks.json', 'claude': '.claude/settings.json', 'copilot': '.github/hooks/ai-governance-hook-infra.json', 'vscode': '.github/hooks/ai-governance-vscode-infra.json', 'antigravity': '.agents/hooks.json'}
CAPS = ('antigravity_core', 'tool_hooks', 'destructive_guard', 'lifecycle_ext', 'pre_compact', 'memory_delivery', 'failure_hooks', 'permission_hooks', 'post_compact', 'extended_claude_events', *CODEX_OBSERVATIONS, 'claude_worktree_cleanup', 'codex_model_select')
NOTE = 'Configuration only; live native execution is verified separately.'
CODEX_TRUST_NOTE = 'Codex requires explicit /hooks trust approval before repository hooks execute.'
ANTIGRAVITY_HOOK_NAME = 'ai-governance-hook-infra'

# Keep filesystem paths out of the shell program. The framework subpath and
# argument data arrive as one hex-encoded argument, while the fixed adapter
# name stays visible to the installer for binding and script availability checks.
_PORTABLE_HOOK_PROGRAM = (
    'import json, os, subprocess, sys; from pathlib import Path; '
    'framework, flags, args, env_hint = json.loads(bytes.fromhex(sys.argv[2])); '
    'hint = os.environ.get(env_hint) if env_hint else None; cwd = Path.cwd(); '
    'candidates = (Path(hint).resolve(),) if hint else (cwd, *cwd.parents); '
    "is_repo = lambda p: (p / '.git' / 'HEAD').is_file() or "
    "((p / '.git').is_file() and 'gitdir:' in (p / '.git').read_text(encoding='utf-8', errors='ignore')); "
    'root = next((p for p in candidates if is_repo(p)), None); '
    'entry = root / framework / sys.argv[1] if root is not None else None; '
    "sys.exit('Governance hook blocked (NOT_PERSISTED): repository root or framework entrypoint not found: ' "
    '+ sys.argv[1]) if entry is None or not entry.is_file() else None; '
    "args = [str(root) if i and arg == '.' and args[i - 1] == '--project-root' else arg "
    'for i, arg in enumerate(args)]; '
    'sys.exit(subprocess.call([sys.executable, *flags, str(entry), *args], cwd=root))'
)
_PORTABLE_HOOK_PREFIX = ['-I', '-S', '-c', _PORTABLE_HOOK_PROGRAM]


def portable_repo_hook_command(python, framework_rel, script, args, *, flags=(), env_hint=''):
    data = json.dumps([framework_rel.as_posix(), flags, args, env_hint]).encode('ascii').hex()
    return f'{python} -I -S -c "{_PORTABLE_HOOK_PROGRAM}" {script} {data}'


def portable_repo_hook_script(tokens):
    if len(tokens) == 7 and tokens[0] in ('python', 'python3') and tokens[1:5] == _PORTABLE_HOOK_PREFIX:
        return tokens[5]
    return ''


# Event introduction is bound to the vendor changelogs, not a platform-wide floor.
# https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md
# https://github.com/github/copilot-cli/blob/main/changelog.md
CLAUDE_RELEASES = {
    'SubagentStop': (1, 0, 41), 'PreCompact': (1, 0, 48),
    'SubagentStart': (2, 0, 43), 'PermissionRequest': (2, 0, 45),
    'TaskCompleted': (2, 1, 33), 'TeammateIdle': (2, 1, 33),
    'ConfigChange': (2, 1, 49), 'WorktreeRemove': (2, 1, 50),
    'InstructionsLoaded': (2, 1, 69),
    'PostCompact': (2, 1, 76), 'StopFailure': (2, 1, 78),
    'TaskCreated': (2, 1, 84), 'PermissionDenied': (2, 1, 89),
    'Interrupt': (2, 1, 335),
}
# Command hooks use a timeout field, introduced in 1.0.41 after the first hook release.
CLAUDE_TOOL_BASELINE = (1, 0, 41)
COPILOT_RELEASES = {
    'subagentStop': (0, 0, 401), 'preCompact': (1, 0, 5),
    'subagentStart': (1, 0, 7), 'postToolUseFailure': (1, 0, 15),
    'permissionRequest': (1, 0, 16),
}
# These are configuration qualification baselines, not claims about when an event
# first existed. Apply native evidence when available and leave earlier hosts unverified.
# https://code.visualstudio.com/updates/v1_143
# https://code.visualstudio.com/docs/agent-customization/hooks#_events-and-payloads
VSCODE_COPILOT_BASELINE = (1, 143, 0)
# Stable 1.109.3 shipped the eight Local events as an opt-in preview.
# https://code.visualstudio.com/updates/v1_109#_agent-hooks-preview
VSCODE_LOCAL_BASELINE = (1, 109, 3)
# The event is documented, and the #376 Windows native fixture observed it at 2.1.55.
# Its introduction release is not documented.
# https://code.claude.com/docs/en/hooks#posttoolusefailure
CLAUDE_TOOL_FAILURE_BASELINE = (2, 1, 55)
# 1.5.4 added cwd to the CLI hook payload. Observation adapters use it to
# bind their records to the active worktree.
# https://antigravity.google/docs/changelog?tab=cli#v1-5-4
ANTIGRAVITY_CLI_BASELINE = (1, 5, 4)
# 1.0.15 established the success-only PostToolUse contract used by this pair.
COPILOT_TOOL_BASELINE = (1, 0, 15)
UNVERIFIED = 'UNVERIFIED: '


class UnverifiedHookPath(ValueError):
    """The host shell cannot be verified for this literal hook path."""


def _event_block(platform, event, host, *, vscode_copilot=False, claude_cleanup=False):
    version = host.get('version')
    events = host.get('events')
    if platform == 'claude' and (event == 'WorktreeCreate' or
                                 (event == 'WorktreeRemove' and not claude_cleanup)):
        return 'Claude uses this hook to manage a custom worktree. The shared adapter only observes.'
    if platform == 'vscode' and event in ('PostToolUseFailure', 'ErrorOccurred', 'PermissionRequest'):
        return 'This event is unavailable in the VS Code Local harness.'
    if platform == 'claude' and claude_cleanup:
        status = release_support(version, (2, 1, 72))
        if status != 'SUPPORTED':
            return (('UNSUPPORTED: ' if status == 'UNSUPPORTED' else UNVERIFIED) +
                    'Claude worktree cleanup requires stable Claude Code 2.1.72 or newer (ExitWorktree).')
    if events is not None and event.casefold() not in {name.casefold() for name in events}:
        return 'The installed hook schema does not expose this event.'
    if platform == 'codex':
        if events is None:
            return UNVERIFIED + 'The installed Codex hook schema could not be read.'
        return None
    if platform == 'antigravity' and release_support(version, ANTIGRAVITY_CLI_BASELINE) != 'SUPPORTED':
        return UNVERIFIED + 'The documented Antigravity CLI hook payload with cwd starts at stable agy 1.5.4.'
    if events is not None:
        return None
    if vscode_copilot and release_support(version, VSCODE_COPILOT_BASELINE) != 'SUPPORTED':
        return UNVERIFIED + 'The documented VS Code Copilot harness baseline is stable VS Code 1.143.0.'
    if platform == 'vscode' and release_support(version, VSCODE_LOCAL_BASELINE) != 'SUPPORTED':
        return UNVERIFIED + 'The documented Local hook preview shipped in stable VS Code 1.109.3.'
    if platform == 'copilot' and not vscode_copilot:
        if event in ('preToolUse', 'postToolUse') and release_support(version, COPILOT_TOOL_BASELINE) != 'SUPPORTED':
            return UNVERIFIED + 'The documented Copilot CLI tool-hook pair uses the stable 1.0.15 success/failure boundary.'
        if event == 'errorOccurred' and release_support(version, COPILOT_TOOL_BASELINE) != 'SUPPORTED':
            return UNVERIFIED + 'The Copilot CLI error hook has no qualified configuration for this host version.'
    if platform == 'claude' and event in ('PreToolUse', 'PostToolUse') and release_support(version, CLAUDE_TOOL_BASELINE) != 'SUPPORTED':
        return UNVERIFIED + 'Claude 1.0.41 introduced the per-command timeout used by the tool-hook configuration.'
    if platform == 'claude' and event == 'PostToolUseFailure' and release_support(version, CLAUDE_TOOL_FAILURE_BASELINE) != 'SUPPORTED':
        return UNVERIFIED + 'The framework qualified Claude PostToolUseFailure on stable 2.1.55.'
    minimum = (CLAUDE_RELEASES.get(event) if platform == 'claude' else
               COPILOT_RELEASES.get(event) if platform == 'copilot' and not vscode_copilot else None)
    if minimum:
        status = release_support(version, minimum)
        floor = 'official release floor ' + '.'.join(map(str, minimum))
        if status == 'UNSUPPORTED':
            return status + ': ' + floor
        if status != 'SUPPORTED':
            return UNVERIFIED + floor
    if parse_version(version) is None:
        return UNVERIFIED + 'No host release or event schema was detected.'
    return None


def _blocked_events(platform, expected, host, *, vscode_copilot=False):
    cleanup = CLAUDE_CLEANUP_EVENTS[1] in expected
    blocked = {}
    for key in expected:
        event = key.partition(':')[0]
        reason = _event_block(platform, event, host, vscode_copilot=vscode_copilot,
                              claude_cleanup=cleanup and key in CLAUDE_CLEANUP_EVENTS)
        if reason:
            blocked[key] = reason
    if cleanup and any(key in blocked for key in CLAUDE_CLEANUP_EVENTS):
        for key in CLAUDE_CLEANUP_EVENTS:
            blocked.setdefault(key, 'The Claude worktree cleanup hooks require both events.')
    return blocked


def _config_key(event, handler):
    if event == 'PostToolUse' and CLAUDE_CLEANUP in str(handler):
        return CLAUDE_CLEANUP_EVENTS[1]
    return event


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


def _local_config_path(repo, platform):
    root = Path(repo).resolve()
    path = _path(root, platform)
    # A junction or symlink can point at another worktree's settings.
    try:
        redirected = path.resolve() != path
    except RuntimeError as exc:
        raise ValueError('Cannot resolve hook configuration within this worktree.') from exc
    if redirected:
        raise ValueError('Hook configuration path is redirected outside its worktree location.')
    return path


def _other_copilot_configs(path, alternate):
    # Include the standard alternate even when absent so F-7 can track its signature.
    candidates = set(path.parent.glob('*.json')) | {path.parent / Path(LOCATIONS[alternate]).name}
    return sorted(other for other in candidates - {path} if not other.name.startswith('.'))


def _copilot_overlap(path, platform, events):
    alternate = 'vscode' if platform == 'copilot' else 'copilot'
    foreign_events = set()
    for other in _other_copilot_configs(path, alternate):
        if other.resolve() != other:
            raise ValueError('Another Copilot hook configuration path is redirected.')
        try:
            mode = other.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise ValueError('Another Copilot hook configuration must be a regular file.')
        data = _load(other, alternate)
        foreign_events.update(event.casefold() for _, event, _, _ in _entries(data, alternate))
    return sorted(event for event in events if event.casefold() in foreign_events)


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
    scripts = (TOOL, LIFE, ERROR, CODEX_OBSERVER) if platform == 'codex' else (TOOL, LIFE, ERROR, *CORE.values(), CLAUDE_CLEANUP)
    return _invokes_script(handler, scripts)


def _invokes_script(handler, scripts):
    for key in ('command', 'bash', 'powershell'):
        command = handler.get(key)
        if not isinstance(command, str):
            continue
        # The managed command starts with Python and invokes an adapter path.
        # References in user commands, arguments or backup filenames are retained.
        normalized = command.replace('\\', '/')
        if key == 'powershell':
            match = re.match(r"^python3? (?:'((?:''|[^'\n])*)'|([^\s]+))(?=\s|$)", normalized)
            if not match:
                continue
            segment = next(part for part in match.groups() if part is not None)
        else:
            try:
                tokens = shlex.split(normalized)
            except ValueError:
                continue
            if len(tokens) < 2 or tokens[0] not in ('python', 'python3'):
                continue
            segment = portable_repo_hook_script(tokens) or tokens[1]
        if any(segment == script or segment.endswith('/' + script) for script in scripts):
            return True
    return False


def _stale_binding(repo, framework, platform, handler):
    """Infer candidate old roots for exact template comparison, without loading old adapters."""
    if platform not in ('codex', 'antigravity', 'vscode') or not framework.is_relative_to(repo):
        return None
    command = handler.get('command')
    if not isinstance(command, str):
        return None
    try:
        python, adapter, *_ = shlex.split(command)
    except ValueError:
        return None
    path = Path(adapter)
    if python not in ('python', 'python3') or not path.is_absolute() or '..' in path.parts:
        return None
    framework_rel = framework.relative_to(repo)
    for script in SCRIPTS:
        suffix = framework_rel / script
        if len(path.parts) <= len(suffix.parts):
            continue
        old_repo = path.parents[len(suffix.parts) - 1]
        if (platform == 'antigravity' or old_repo != repo) and path.relative_to(old_repo) == suffix:
            return old_repo, old_repo / framework_rel
    return None


def _remove(data, platform):
    removed = 0
    containers = ([data.get(ANTIGRAVITY_HOOK_NAME, {})] if platform == 'antigravity'
                  else [data.get('hooks', {})])
    for hooks in containers:
        removed += _remove_from_hooks(hooks, platform)
    if (platform == 'antigravity' and removed and set(data.get(ANTIGRAVITY_HOOK_NAME, {})) <= {'enabled'}
            and data.get(ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is not False):
        data.pop(ANTIGRAVITY_HOOK_NAME, None)
    return removed


def _has_claude_worktree_remover(data):
    # Adding the first WorktreeRemove hook suppresses Claude's Git fallback.
    for group in data.get('hooks', {}).get('WorktreeRemove', []):
        for handler in group['hooks']:
            command = handler.get('command')
            if (handler.get('type') == 'command' and isinstance(command, str) and command.strip()
                    and not handler.get('if') and not handler.get('async') and not handler.get('asyncRewake')
                    and not _managed(handler, 'claude')):
                return True
    return False


def _remove_from_hooks(hooks, platform):
    removed = 0
    for event in list(hooks):
        if (platform == 'antigravity' and event == 'enabled') or not hooks[event]:
            continue
        kept = []
        for entry in hooks[event]:
            if _grouped(platform, event):
                handlers = entry['hooks']
                rest = [h for h in handlers if not _managed(h, platform)]
                removed += len(handlers) - len(rest)
                if rest or not handlers or set(entry) - {'matcher', 'hooks'}:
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


def _command(repo, framework, platform, script, args, *, portable_antigravity=True):
    target = framework / script
    try:
        rel = target.relative_to(repo).as_posix()
    except ValueError:
        rel = None
    python = 'python' if os.name == 'nt' else 'python3'
    if platform == 'antigravity' and portable_antigravity and rel is not None:
        command = portable_repo_hook_command(python, framework.relative_to(repo), script, args)
        return {'type': 'command', 'command': command, 'timeout': 10}
    path = target.as_posix()
    literal_args = [path, *args]
    shell_sensitive = any(re.search(r'[\x24`"\\]', arg) for arg in literal_args)
    windows = {}
    if platform == 'claude' and rel is not None:
        bash = f'{python} "$CLAUDE_PROJECT_DIR"/' + shlex.quote(rel)
    elif platform == 'copilot':
        bash = f'{python} ' + shlex.quote(rel if rel is not None else path)
    else:
        if platform == 'antigravity' and os.name == 'nt' and (
            shell_sensitive or any('%' in arg or '!' in arg for arg in literal_args)
        ):
            raise UnverifiedHookPath('Antigravity Windows hook shell is unverified for this literal path.')
        bash = f'{python} ' + (shlex.quote(path) if shell_sensitive else _cmd_quote(path))
        if shell_sensitive and platform == 'codex':
            from runtime_hooks.adapters.codex.session_start import encode_powershell

            command = '& python ' + ' '.join(map(_ps_quote, literal_args))
            windows['commandWindows'] = encode_powershell(command + '; exit $LASTEXITCODE')
        elif shell_sensitive and platform == 'vscode':
            windows['powershell'] = 'python ' + ' '.join(map(_ps_quote, literal_args))
    quote = shlex.quote if shell_sensitive or platform == 'copilot' else _cmd_quote
    if args:
        bash += ' ' + ' '.join(map(quote, args))
    if platform == 'copilot':
        ps = 'python ' + _ps_quote(rel if rel is not None else path)
        if args:
            ps += ' ' + ' '.join(map(_ps_quote, args))
        return {'type': 'command', 'bash': bash, 'powershell': ps, 'timeoutSec': 10}
    return {'type': 'command', 'command': bash, **windows, 'timeout': 10}


def codex_observer_handler(repo, framework, event, *, resolve_paths=True):
    if resolve_paths:
        repo, framework = Path(repo).resolve(), Path(framework).resolve()
    handler = _command(repo, framework, 'codex', CODEX_OBSERVER,
                       ['--event', event, '--project-root', repo.as_posix()])
    if event == 'SessionEnd':
        handler['timeout'] = 3
    return handler


def _claude_cleanup_entries(repo, framework):
    handler = _command(Path(repo).resolve(), Path(framework).resolve(), 'claude', CLAUDE_CLEANUP, [])
    return {
        CLAUDE_CLEANUP_EVENTS[0]: {'matcher': '*', 'hooks': [handler]},
        CLAUDE_CLEANUP_EVENTS[1]: {'matcher': 'ExitWorktree', 'hooks': [handler]},
    }


def _expected(repo, platform, framework, caps, *, resolve_paths=True, portable_antigravity=True):
    if resolve_paths:
        repo, framework = Path(repo).resolve(), Path(framework).resolve()
    events = []
    if caps['antigravity_core']:
        project_arg = '.' if portable_antigravity and framework.is_relative_to(repo) else repo.as_posix()
        events.extend((event, script, ['--project-root', project_arg] if event == 'SessionStart' else [])
                      for event, script in CORE.items())
    if caps['tool_hooks']:
        for name, event in [('PreToolUse', 'pre_tool_use'), ('PostToolUse', 'post_tool_use')]:
            args = ['--platform', platform, '--event', event]
            if event == 'pre_tool_use' and caps['destructive_guard']:
                args.append('--enable-destructive-guard')
            if event == 'pre_tool_use' and caps['codex_model_select']:
                args.append('--enable-codex-model-select')
            events.append((name, TOOL, args))
    if caps['lifecycle_ext']:
        for name, event in [('SubagentStart', 'subagent_start'), ('SubagentStop', 'subagent_stop')]:
            events.append((name, LIFE, ['--platform', platform, '--event', event]))
        if caps['pre_compact']:
            events.append(('PreCompact', LIFE, ['--platform', platform, '--event', 'pre_compact']))
    if caps['failure_hooks']:
        if platform != 'codex':
            events.append(('PostToolUseFailure', TOOL, ['--platform', platform, '--event', 'post_tool_use_failure']))
        name, event = {'codex': ('Interrupt', 'interrupt'), 'copilot': ('ErrorOccurred', 'error_occurred'), 'vscode': ('ErrorOccurred', 'error_occurred')}.get(platform, ('StopFailure', 'stop_failure'))
        events.append((name, ERROR, ['--platform', platform, '--event', event]))
        if platform == 'claude':
            events.append(('Interrupt', ERROR, ['--platform', 'claude', '--event', 'interrupt']))
    if caps['permission_hooks']:
        events.append(('PermissionRequest', TOOL, ['--platform', platform, '--event', 'permission_request']))
        if platform == 'claude':
            events.append(('PermissionDenied', TOOL, ['--platform', platform, '--event', 'permission_denied']))
    if caps['post_compact']:
        events.append(('PostCompact', LIFE, ['--platform', platform, '--event', 'post_compact']))
    for capability, event in CODEX_OBSERVATIONS.items():
        if caps[capability]:
            events.append((event, CODEX_OBSERVER, []))
    if caps['extended_claude_events']:
        for name, event in [('TaskCreated', 'task_created'), ('TaskCompleted', 'task_completed'), ('TeammateIdle', 'teammate_idle'), ('WorktreeCreate', 'worktree_create'), ('WorktreeRemove', 'worktree_remove'), ('InstructionsLoaded', 'instructions_loaded'), ('ConfigChange', 'config_change')]:
            events.append((name, LIFE, ['--platform', platform, '--event', event]))
    result = {}
    for name, script, args in events:
        if platform == 'copilot':
            name = name[0].lower() + name[1:]
        if script == CODEX_OBSERVER:
            result[name] = {'hooks': [codex_observer_handler(repo, framework, name, resolve_paths=False)]}
            continue
        handler = _command(repo, framework, platform, script, args, portable_antigravity=portable_antigravity)
        if platform == 'codex' and name == 'Interrupt':
            handler['timeout'] = 3
        matcher = '.*' if platform == 'antigravity' else '*'
        result[name] = {'matcher': matcher, 'hooks': [handler]} if _grouped(platform, name) else handler
    if caps['claude_worktree_cleanup']:
        result.update(_claude_cleanup_entries(repo, framework))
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


def verify_claude_worktree_cleanup(repo, framework, host):
    """Report the opt-in pair's own configuration and host compatibility."""
    path = _path(repo, 'claude')
    try:
        if not path.resolve().is_relative_to(Path(repo).resolve()):
            return None
        data = _load(path, 'claude')
    except (OSError, ValueError, RuntimeError):
        return None
    entries = [
        (_config_key(event, handler), group.get('matcher'), handler)
        for _, event, group, handler in _entries(data, 'claude')
        if _invokes_script(handler, (CLAUDE_CLEANUP,))
    ]
    if not entries:
        return None
    expected = _claude_cleanup_entries(repo, framework)
    expected_entries = [(event, group['matcher'], group['hooks'][0]) for event, group in expected.items()]
    if data.get('disableAllHooks') is True:
        return 'FAIL', 'Hooks are disabled in project settings.'
    if len(entries) != len(expected_entries) or not all(entry in entries for entry in expected_entries):
        return 'FAIL', 'The configured cleanup hook pair is missing, invalid, or duplicated.'
    if not (Path(framework) / CLAUDE_CLEANUP).is_file():
        return 'FAIL', 'The cleanup adapter script is missing.'
    if not _has_claude_worktree_remover(data):
        return 'FAIL', 'The synchronous custom WorktreeRemove command is missing.'
    blocked = _blocked_events('claude', expected, host)
    if blocked:
        reasons = list(dict.fromkeys(blocked.values()))
        state = 'UNKNOWN' if any(reason.startswith(UNVERIFIED) for reason in reasons) else 'FAIL'
        return state, ' '.join(reasons)
    return 'PASS', 'Both cleanup hook commands match the installer configuration.'


def _validate_caps(platform, caps):
    if caps['claude_worktree_cleanup'] and platform != 'claude':
        return 'worktree cleanup is only available on claude'
    if caps['antigravity_core'] and platform != 'antigravity':
        return 'antigravity core is only valid for antigravity'
    if caps['destructive_guard'] and not caps['tool_hooks']:
        return 'destructive guard requires tool hooks'
    if caps['codex_model_select'] and (platform != 'codex' or not caps['tool_hooks']):
        return 'Codex Model Select requires Codex tool hooks'
    if caps['lifecycle_ext'] and platform == 'antigravity':
        return 'lifecycle extension is unavailable for antigravity'
    if caps['pre_compact'] and (not caps['lifecycle_ext'] or platform not in ('claude', 'copilot', 'codex', 'vscode')):
        return 'pre compact requires lifecycle extension on claude, copilot, codex, or vscode'
    if caps['failure_hooks'] and platform == 'antigravity':
        return 'antigravity encodes failures in PostToolUse and Stop'
    if caps['permission_hooks'] and platform == 'antigravity':
        return 'permission hooks are unavailable for antigravity'
    if caps['post_compact'] and (not caps['lifecycle_ext'] or platform not in ('claude', 'codex')):
        return 'post compact requires lifecycle extension on claude or codex; unavailable on other platforms'
    if caps['extended_claude_events'] and platform != 'claude':
        return 'extended events are only available on claude'
    if platform != 'codex' and any(caps[capability] for capability in CODEX_OBSERVATIONS):
        return 'model request and session end observations are only available for codex'
    return None


def _memory_start_binding(repo, platform, framework, *, antigravity_core=None):
    """Verify one existing Framework SessionStart without taking ownership of it."""
    root, framework = Path(repo).resolve(), Path(framework).resolve()

    def supports_opt_in(script):
        path = framework / script
        return path.resolve() == path and path.is_file() and b'has_memory_delivery_opt_in' in path.read_bytes()

    if not supports_opt_in('runtime_hooks/core/_bound_session_start.py'):
        return False
    if platform == 'codex':
        from governance_tools.codex_session_start_wiring import (
            ENTRY, INSTALLED_CORRECTLY, assess_session_start_hooks,
        )

        path = _path(root, platform)
        if path.resolve() != path or not supports_opt_in(ENTRY):
            return False
        state, _ = assess_session_start_hooks(_load(path, platform).get('hooks', {}), root, framework)
        return state == INSTALLED_CORRECTLY
    if platform == 'claude':
        from governance_tools.manage_agent_closeout import ClaudeAdapter

        if not supports_opt_in(ClaudeAdapter.LIFECYCLE_SCRIPT):
            return False
        expected = ClaudeAdapter._expected_hooks(root, framework)['SessionStart']['command']
        hooks = []
        for path in (_path(root, platform), root / '.claude/settings.local.json', Path.home() / '.claude/settings.json'):
            if path.is_relative_to(root) and path.resolve() != path:
                return False
            data = _load(path, platform)
            if data.get('disableAllHooks') is True:
                return False
            for group in data.get('hooks', {}).get('SessionStart', []):
                hooks.extend((group, handler) for handler in group['hooks']
                             if ClaudeAdapter._is_governance_hook(handler))
        return len(hooks) == 1 and all(
            handler.get('command') == expected and not handler.get('async') and not handler.get('asyncRewake')
            and not handler.get('if') and not group.get('matcher') for group, handler in hooks
        )
    if platform in ('copilot', 'vscode'):
        from governance_tools.hook_installer import COPILOT_LIFECYCLE_FILES
        from governance_tools.hook_install_validator import _managed_cli_hook_events, _references_copilot_bridge

        source, bridge, _ = COPILOT_LIFECYCLE_FILES[0]
        _, shared, _ = COPILOT_LIFECYCLE_FILES[2]
        bridge, shared = root / bridge, root / shared
        if (bridge.resolve() != bridge or shared.resolve() != shared
                or not supports_opt_in(source) or not bridge.is_file()
                or bridge.read_bytes() != (framework / source).read_bytes()):
            return False
        data = _load(shared, 'copilot')
        if type(data.get('version')) is not int or data['version'] != 1:
            return False
        if not _managed_cli_hook_events(data, framework)['sessionStart']:
            return False
        for path in shared.parent.glob('*.json'):
            if path == shared or path.name.startswith('.'):
                continue
            # Both VS Code and CLI may read additional repository hook files.
            other = _load(path, 'copilot').get('hooks', {})
            if any(event.casefold() == 'sessionstart' and any(_references_copilot_bridge(handler) for handler in handlers)
                   for event, handlers in other.items()):
                return False
        return True
    path = _path(root, platform)
    if path.resolve() != path or not supports_opt_in(CORE['SessionStart']):
        return False
    data = _load(path, platform)
    managed = data.get(ANTIGRAVITY_HOOK_NAME, {})
    if managed.get('enabled') is False:
        return False
    expected = _expected(root, platform, framework, {**dict.fromkeys(CAPS, False), 'antigravity_core': True})['SessionStart']
    candidates = [handler for name, hooks in data.items() if hooks.get('enabled') is not False
                  and not (antigravity_core is not None and name == ANTIGRAVITY_HOOK_NAME)
                  for handler in hooks.get('SessionStart', []) if _invokes_script(handler, (CORE['SessionStart'],))]
    if antigravity_core is True:
        candidates.append(expected)
    return candidates == [expected]


def _memory_start_compatibility(platform, host):
    # VS Code uses the shared Copilot-format start, including when its optional
    # infrastructure events are registered through the Local harness.
    native = 'copilot' if platform == 'vscode' else platform
    event = 'sessionStart' if native == 'copilot' else 'SessionStart'
    return _event_block(native, event, host, vscode_copilot=platform == 'vscode')


def _verify(repo_root, platform, framework_root, host, *, vscode_copilot=False):
    path = _path(repo_root, platform)
    caps = dict.fromkeys(CAPS, False)
    result = {'platform': platform, 'location': str(path), 'state': 'NOT_INSTALLED', 'installed': False, 'capabilities': caps, 'scripts_present': {}, 'note': NOTE, 'detected_version': host.get('version')}
    if platform == 'codex':
        result['trust_note'] = CODEX_TRUST_NOTE
    try:
        local_path = _local_config_path(repo_root, platform)
        data = _load(local_path, platform)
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
        if '--enable-codex-model-select' in command and event.lower() == 'pretooluse':
            caps['codex_model_select'] = True
        if '--enable-memory-delivery' in command and event.casefold() in {'precompact', 'postcompact'}:
            result['invalid_compact_memory_option'] = True
    caps['antigravity_core'] = bool(names & {'sessionstart', 'preinvocation', 'postinvocation', 'stop'})
    caps['tool_hooks'] = any(event.lower() in {'pretooluse', 'posttooluse'} and TOOL in str(handler) for _, event, _, handler in found)
    caps['claude_worktree_cleanup'] = any(CLAUDE_CLEANUP in str(handler) for _, _, _, handler in found)
    caps['lifecycle_ext'] = bool(names & {'subagentstart', 'subagentstop'})
    caps['pre_compact'] = 'precompact' in names
    caps['post_compact'] = 'postcompact' in names
    caps['failure_hooks'] = bool(names & {'posttoolusefailure', 'stopfailure', 'erroroccurred', 'interrupt'})
    caps['permission_hooks'] = bool(names & {'permissionrequest', 'permissiondenied'})
    caps['extended_claude_events'] = any(event.lower() in {'taskcreated', 'taskcompleted', 'teammateidle', 'worktreecreate', 'worktreeremove', 'instructionsloaded', 'configchange'} and LIFE in str(handler) for _, event, _, handler in found)
    caps.update({capability: event.casefold() in names for capability, event in CODEX_OBSERVATIONS.items()})
    try:
        expected = _expected(repo_root, platform, framework_root, caps)
    except ValueError as exc:
        result.update(state='HOST_COMPATIBILITY_UNVERIFIED', error=str(exc))
        return result
    blocked = _blocked_events(platform, expected, host, vscode_copilot=vscode_copilot)
    expected = {event: entry for event, entry in expected.items() if event not in blocked}
    blocked_config = {event: blocked[key] for _, event, _, handler in found
                      if (key := _config_key(event, handler)) in blocked}
    result['unverified_events'] = {event: reason for event, reason in blocked_config.items()
                                   if reason.startswith(UNVERIFIED)}
    result['unsupported_events'] = {event: reason for event, reason in blocked_config.items()
                                    if not reason.startswith(UNVERIFIED)}
    result['configured_events'] = sorted({event for _, event, _, _ in found})
    if platform in ('copilot', 'vscode'):
        try:
            overlap = _copilot_overlap(local_path, platform, result['configured_events'])
        except (OSError, ValueError, RuntimeError) as exc:
            result.update(state='UNREADABLE', error=str(exc))
            return result
        if overlap:
            result.update(state='STALE_OR_DUPLICATE', overlapping_events=overlap)
            return result
    actual = found
    correct = len(actual) == len(expected)
    for name, event, group, handler in actual:
        if platform == 'antigravity' and name != ANTIGRAVITY_HOOK_NAME:
            correct = False
        want = expected.get(_config_key(event, handler))
        if want is None:
            correct = False
        elif _grouped(platform, event):
            if group.get('matcher') != want.get('matcher') or handler != want['hooks'][0]:
                correct = False
        elif handler != want:
            correct = False
    correct = correct and len({_config_key(event, handler) for _, event, _, handler in actual}) == len(actual)
    correct = correct and all(result['scripts_present'].values())
    correct = correct and _validate_caps(platform, caps) is None
    if platform == 'antigravity':
        correct = correct and data.get(ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is not False
    if platform == 'copilot':
        correct = correct and type(data.get('version')) is int and data['version'] == 1
    if platform == 'claude':
        correct = correct and data.get('disableAllHooks') is not True
        if caps['claude_worktree_cleanup']:
            correct = correct and _has_claude_worktree_remover(data)
    if result['unverified_events']:
        result.update(state='HOST_COMPATIBILITY_UNVERIFIED',
                      note='Hook configuration was found. Host compatibility is unverified.')
    else:
        result['state'] = 'CORRECTLY_INSTALLED' if correct else 'STALE_OR_DUPLICATE'
    result['installed'] = bool(correct)
    return result


def _install(repo_root, platform, framework_root, host, *, vscode_copilot=False, enable_antigravity_core=False, enable_tool_hooks=False, enable_destructive_guard=False, enable_lifecycle_ext=False, enable_pre_compact=False, enable_failure_hooks=False, enable_permission_hooks=False, enable_post_compact=False, enable_extended_claude_events=False, enable_codex_post_model_request=False, enable_codex_session_end=False, enable_claude_worktree_cleanup=False, enable_codex_model_select=False, allow_missing_scripts=False):
    path = _path(repo_root, platform)
    caps = dict(zip(CAPS, (enable_antigravity_core, enable_tool_hooks, enable_destructive_guard, enable_lifecycle_ext, enable_pre_compact, False, enable_failure_hooks, enable_permission_hooks, enable_post_compact, enable_extended_claude_events, enable_codex_post_model_request, enable_codex_session_end, enable_claude_worktree_cleanup, enable_codex_model_select)))
    def outcome(**values):
        values['detected_version'] = host.get('version')
        if caps['claude_worktree_cleanup']:
            values['claude_worktree_cleanup_note'] = CLAUDE_CLEANUP_NOTE
        if platform == 'codex':
            values['trust_note'] = CODEX_TRUST_NOTE
        return values
    reason = _validate_caps(platform, caps)
    if reason:
        return outcome(status='blocked', location=str(path), message=reason)
    try:
        path = _local_config_path(repo_root, platform)
    except (OSError, ValueError) as exc:
        return outcome(status='blocked', location=str(path), message=str(exc))
    if not any(caps.values()):
        try:
            _load(path, platform)
        except (OSError, ValueError) as exc:
            return outcome(status='blocked', location=str(path), message=str(exc))
        return outcome(status='noop', location=str(path))
    try:
        expected = _expected(repo_root, platform, framework_root, caps)
    except ValueError as exc:
        return outcome(status='blocked', location=str(path), message=str(exc))
    skipped = _blocked_events(platform, expected, host, vscode_copilot=vscode_copilot)
    unverified = {event: reason for event, reason in skipped.items() if reason.startswith(UNVERIFIED)}
    expected = {event: entry for event, entry in expected.items() if event not in skipped}
    required_events = {'precompact', 'postcompact', *(event.casefold() for event in CODEX_OBSERVATIONS.values())}
    if caps['claude_worktree_cleanup']:
        required_events.update(event.casefold() for event in CLAUDE_CLEANUP_EVENTS)
    if not expected or required_events.intersection(event.casefold() for event in skipped):
        message = ('Host compatibility for the requested events is unverified. Configuration was preserved.'
                   if unverified else 'Requested events are unavailable in this hook host.')
        return outcome(status='blocked', location=str(path), message=message,
                       skipped_events=skipped, unverified_events=unverified)
    required = {s for s in SCRIPTS if any(s in json.dumps(e).replace('\\\\', '/') for e in expected.values())}
    missing = [s for s in sorted(required) if not (Path(framework_root) / s).is_file()]
    if missing and not allow_missing_scripts:
        return outcome(status='blocked', location=str(path), message='missing adapter scripts: ' + ', '.join(missing))
    if missing:
        event_fields = {'configured_events': sorted(expected), 'missing_scripts': missing,
                        'note': 'Configuration only. Adapter scripts are missing.'}
        written_state, unchanged_state = 'configuration_prepared', 'configuration_already_prepared'
    else:
        event_fields = {'installed_events': sorted(expected)}
        written_state, unchanged_state = 'installed', 'already_installed'
    try:
        data = _load(path, platform)
        if any(event in unverified for _, event, _, _ in _entries(data, platform)):
            return outcome(status='blocked', location=str(path),
                           message='An existing event has unverified host compatibility. Configuration was preserved.',
                           skipped_events=skipped, unverified_events=unverified)
        if platform in ('copilot', 'vscode'):
            overlap = _copilot_overlap(path, platform, expected)
            if overlap:
                return outcome(status='blocked', location=str(path), message='Another Copilot hook configuration already binds: ' + ', '.join(overlap))
        if platform == 'copilot' and 'version' in data and (type(data['version']) is not int or data['version'] != 1):
            return outcome(status='blocked', location=str(path), message='Unsupported existing Copilot hook configuration version.')
        if platform == 'claude' and data.get('disableAllHooks') is True:
            return outcome(status='blocked', location=str(path), message='Claude hooks are disabled by existing project settings.')
        if caps['claude_worktree_cleanup'] and not _has_claude_worktree_remover(data):
            return outcome(status='blocked', location=str(path),
                           message='A synchronous custom WorktreeRemove command in project settings is required. '
                                   'Configuration was preserved.')
        if platform == 'antigravity' and data.get(ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is False:
            return outcome(status='blocked', location=str(path), message='The Antigravity hook group is disabled by existing settings.')
        before = json.dumps(data, sort_keys=True)
        _remove(data, platform)
        if platform == 'copilot':
            data.setdefault('version', 1)
        hooks = data.setdefault(ANTIGRAVITY_HOOK_NAME if platform == 'antigravity' else 'hooks', {})
        for event, entry in expected.items():
            hooks.setdefault(event.split(':')[0], []).append(entry)
        if json.dumps(data, sort_keys=True) == before:
            return outcome(status=unchanged_state, location=str(path), skipped_events=skipped,
                           unverified_events=unverified, **event_fields)
        _write(path, data)
    except (OSError, ValueError, RuntimeError) as exc:
        return outcome(status='blocked', location=str(path), message=str(exc))
    return outcome(status=written_state, location=str(path), skipped_events=skipped,
                   unverified_events=unverified, **event_fields)


def _uninstall(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT):
    path = _path(repo_root, platform)
    try:
        path = _local_config_path(repo_root, platform)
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
        a = {event.lower() for _, event, _, _ in _entries(_load(_local_config_path(repo, 'copilot'), 'copilot'), 'copilot')}
        b = {event.lower() for _, event, _, _ in _entries(_load(_local_config_path(repo, 'vscode'), 'vscode'), 'vscode')}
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
            if result.get('installed'):
                result.update(installed=False, state='STALE_OR_DUPLICATE')
    return result


def _memory_option(repo, platform):
    if not (Path(repo) / '.git').exists():
        return None, False
    path = memory_delivery_opt_in_path(Path(repo), platform)
    return path, read_memory_delivery_opt_in(path)


def _verify_with_memory(repo, platform, framework, host, effective):
    vscode_copilot = platform == 'vscode' and effective == 'copilot'
    result = _verify(repo, effective, framework, host, vscode_copilot=vscode_copilot)
    if result['state'] == 'UNREADABLE':
        return result
    try:
        path, enabled = _memory_option(repo, platform)
        if not enabled:
            return result
        configured = _memory_start_binding(repo, platform, framework)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result.update(state='UNREADABLE', installed=False, error=str(exc))
        return result
    result['capabilities']['memory_delivery'] = True
    reason = _memory_start_compatibility(platform, host)
    result['memory_delivery'] = {
        'source': str(path), 'managed_worktree_opt_in': True,
        'session_start_configured': configured, 'host_compatibility_note': reason,
        'note': NOTE,
    }
    if not configured or (reason and not reason.startswith(UNVERIFIED)):
        result.update(state='STALE_OR_DUPLICATE', installed=False)
    elif reason:
        result.update(state='HOST_COMPATIBILITY_UNVERIFIED', installed=False)
    elif result['state'] == 'NOT_INSTALLED':
        result.update(state='CORRECTLY_INSTALLED', installed=True)
    return result


def verify(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    host = probe_host(platform, native_events=platform == 'codex')
    result = _verify_with_memory(repo_root, platform, framework_root, host, effective)
    return _decorate(result, repo_root, platform, effective)


def _install_harness(repo_root, platform, framework_root, host, effective, options):
    def blocked(message):
        return _decorate({'status': 'blocked', 'location': str(_path(repo_root, effective)), 'message': message},
                         repo_root, platform, effective)

    flags = dict(options)
    memory = flags.pop('enable_memory_delivery', None)
    if memory is not None and type(memory) is not bool:
        return blocked('Memory delivery opt-in must be a boolean.')
    vscode_copilot = platform == 'vscode' and effective == 'copilot'
    antigravity_core = None
    if platform == 'antigravity':
        antigravity_core = flags.get('enable_antigravity_core')
        if antigravity_core is None and any(flags.get('enable_' + name) for name in CAPS):
            antigravity_core = False  # A replacement install would remove the managed start.
    try:
        _local_config_path(repo_root, effective)
        path, enabled = (None, False)
        if memory is not None or antigravity_core is not None:
            path, enabled = _memory_option(repo_root, platform)
        if memory is True or (memory is None and enabled):
            if path is None or not _memory_start_binding(
                repo_root, platform, framework_root, antigravity_core=antigravity_core,
            ):
                return blocked('Memory delivery requires exactly one compatible Framework SessionStart in this Git worktree. Existing settings were preserved.')
            reason = _memory_start_compatibility(platform, host)
            if reason:
                return blocked(reason)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return blocked(str(exc))
    result = _install(repo_root, effective, framework_root, host, vscode_copilot=vscode_copilot, **flags)
    if result['status'] in {'blocked', 'configuration_prepared', 'configuration_already_prepared'}:
        return _decorate(result, repo_root, platform, effective)
    try:
        if memory is True and not enabled:
            with path.open('xb') as stream:
                stream.write(MEMORY_DELIVERY_OPT_IN)
            result['status'] = 'installed'
        elif memory is False and enabled:
            path.unlink()
            result['status'] = 'installed'
        elif memory is True and result['status'] == 'noop':
            result['status'] = 'already_installed'
    except OSError as exc:
        result.update(status='blocked', message=f'Memory delivery opt-in update failed: {exc}')
    else:
        if memory is not None:
            result['memory_delivery'] = {'managed_worktree_opt_in': memory,
                                         'source': str(path) if path is not None else None, 'note': NOTE}
    return _decorate(result, repo_root, platform, effective)


def install(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None, **options):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    host = probe_host(platform, native_events=platform == 'codex')
    return _install_harness(repo_root, platform, framework_root, host, effective, options)


def upgrade(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None, **options):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    host = probe_host(platform, native_events=platform == 'codex')
    previous = _verify_with_memory(repo_root, platform, framework_root, host, effective)
    if previous['state'] == 'UNREADABLE':
        return _decorate({'status': 'blocked', 'location': previous['location'], 'message': previous['error']}, repo_root, platform, effective)
    if previous['state'] == 'NOT_INSTALLED' and options.get('enable_memory_delivery') is not True:
        return _decorate({'status': 'not_installed', 'location': previous['location']}, repo_root, platform, effective)
    if previous.get('invalid_compact_memory_option') and 'enable_memory_delivery' not in options:
        return _decorate({'status': 'blocked', 'location': previous['location'],
                          'message': 'An unsupported Compact memory flag exists. Decide whether to enable SessionStart delivery or disable the stale option.'},
                         repo_root, platform, effective)
    flags = {'enable_' + name: value for name, value in previous['capabilities'].items()
             if name != 'memory_delivery' or value}
    flags.update(options)
    if not any(flags.get('enable_' + name) for name in CAPS):
        result = uninstall(repo_root, platform, framework_root, vscode_harness=vscode_harness)
        result['status'] = 'upgraded' if result['status'] == 'uninstalled' else result['status']
        return _decorate(result, repo_root, platform, effective)
    result = _install_harness(repo_root, platform, framework_root, host, effective, flags)
    result['status'] = {'installed': 'upgraded', 'already_installed': 'already_current'}.get(result['status'], result['status'])
    return result


def uninstall(repo_root, platform, framework_root=DEFAULT_FRAMEWORK_ROOT, *, vscode_harness=None):
    effective = _harness(repo_root, vscode_harness) if platform == 'vscode' else platform
    try:
        path, enabled = _memory_option(repo_root, platform)
        result = _uninstall(repo_root, effective, framework_root)
        if enabled and result['status'] != 'blocked':
            path.unlink()
            result['status'] = 'uninstalled'
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result = {'status': 'blocked', 'location': str(_path(repo_root, effective)), 'message': str(exc)}
    return _decorate(result, repo_root, platform, effective)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'upgrade', 'verify', 'uninstall'))
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--platform', choices=tuple(LOCATIONS), required=True)
    parser.add_argument('--framework-root', type=Path, default=DEFAULT_FRAMEWORK_ROOT)
    parser.add_argument('--vscode-harness', choices=('copilot', 'local'), default=None)
    for name in CAPS:
        parser.add_argument('--enable-' + name.replace('_', '-'), action='store_true', default=None)
        parser.add_argument('--disable-' + name.replace('_', '-'), action='store_false', dest='enable_' + name, default=None)
    parser.add_argument('--allow-missing-scripts', action='store_true',
                        help='Prepare configuration when adapters are absent. Host compatibility is still required.')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if args.action in ('install', 'upgrade'):
        options = {'enable_' + name: getattr(args, 'enable_' + name) for name in CAPS if getattr(args, 'enable_' + name) is not None}
        if args.action == 'install':
            result = install(args.repo, args.platform, args.framework_root, vscode_harness=args.vscode_harness, allow_missing_scripts=args.allow_missing_scripts, **options)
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
