"""Reconcile F-7's authorized platform targets against repo-local configuration."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

from governance_tools import hook_infra_installer as infra


_REQUIRES = {
    'destructive_guard': ('tool_hooks',),
    'codex_model_select': ('tool_hooks',),
    'pre_compact': ('lifecycle_ext',),
    'post_compact': ('lifecycle_ext',),
}
_READ_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)
CODEX_TOML_UNAVAILABLE = (
    'Cannot safely inspect .codex/config.toml without tomllib or tomli. '
    'Install tomli or use Python 3.11+.'
)


def _load_toml_parser():
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            return None
    return tomllib


_tomllib = _load_toml_parser()


def _flags(enabled):
    return {cap: cap in enabled for cap in infra.CAPS}


def capability_catalog() -> dict:
    """Return installer capability declarations, before inspecting any installation."""
    catalog = {}
    # Classify command templates with a literal-safe placeholder. Actual host
    # paths are validated separately during inspection and reconciliation.
    root = Path('C:/') if os.name == 'nt' else Path('/')
    for platform in infra.LOCATIONS:
        catalog[platform] = {}
        for cap in infra.CAPS:
            requires = _REQUIRES.get(cap, ())
            reason = infra._validate_caps(platform, _flags((cap, *requires)))
            classification = 'unsupported' if reason else 'supported'
            if reason is None and cap != 'memory_delivery':
                before = infra._expected(root, platform, root, _flags(requires))
                after = infra._expected(root, platform, root, _flags((cap, *requires)))
                if before == after:
                    reason = 'The installer declares no configuration binding for this capability.'
                    classification = 'unclassified'
            catalog[platform][cap] = {
                'supported': reason is None, 'requires': list(requires), 'reason': reason,
                'classification': classification,
            }
    return catalog


def _signature(repo, rel):
    path = repo / rel
    if path.resolve() != path:
        raise ValueError(f'Redirected platform configuration: {rel}')
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise ValueError(f'Platform configuration must be a regular file: {rel}')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _unique_json_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'Duplicate JSON key in hook settings: {key}')
        data[key] = value
    return data


def _config(repo, rel, platform, inputs):
    path = repo / rel
    inputs[rel] = signature = _signature(repo, rel)
    if signature is not None:
        json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_json_pairs)
    return infra._load(path, platform)


def _requirements(repo, platform, framework, cap, expected):
    dependencies = _REQUIRES.get(cap, ())
    before = infra._expected(repo, platform, framework, _flags(dependencies))
    after = infra._expected(repo, platform, framework, _flags((*dependencies, cap)))
    return {event: expected[event] for event in after if after[event] != before.get(event)}


def _matches(platform, event, entry, handler, expected, *, legacy_python=False):
    if expected is None:
        return False
    if infra._grouped(platform, event):
        if entry.get('matcher') != expected.get('matcher'):
            return False
        expected = expected['hooks'][0]
    if legacy_python:
        expected = {
            key: 'python ' + value.removeprefix('python3 ')
            if key in ('command', 'bash') and isinstance(value, str) and value.startswith('python3 ') else value
            for key, value in expected.items()
        }
    return handler == expected


def _codex_disabled(repo, inputs):
    config = '.codex/config.toml'
    inputs[config] = _signature(repo, config)
    if inputs[config] is None:
        return None
    if _tomllib is None:
        raise ValueError(CODEX_TOML_UNAVAILABLE)
    features = _tomllib.loads((repo / config).read_text(encoding='utf-8')).get('features', {})
    if not isinstance(features, dict):
        raise ValueError('Codex features must be a table.')
    for key in ('hooks', 'codex_hooks'):
        if key in features and type(features[key]) is not bool:
            raise ValueError(f'Codex feature {key} must be a boolean.')
    if any(features.get(key) is False for key in ('hooks', 'codex_hooks')):
        return 'Codex hooks are disabled in .codex/config.toml.'
    return None


def _install_options(enabled):
    return {f'enable_{cap}': True for cap in enabled}


def _other_copilot_events(repo, path, platform, inputs):
    alternate = 'vscode' if platform == 'copilot' else 'copilot'
    events = set()
    for other in infra._other_copilot_configs(path, alternate):
        data = _config(repo, other.relative_to(repo).as_posix(), alternate, inputs)
        events.update(event.casefold() for _, event, _, _ in infra._entries(data, alternate))
    return events


def claude_load_risk(row, version):
    # Native CLI 2.1.55 returned success with no SessionStart envelope for
    # the batch guard. No inference about other versions or blanket removal.
    if version == '2.1.55' and row.get('claude_batch_present'):
        return ('Claude Code 2.1.55 含 PostToolBatch 時可能無法載入整組 Hook。'
                '保留保護設定，請在相容版本驗證原生 SessionStart 收據。')
    return None


def _has_batch(data, local):
    return any('PostToolBatch' in config.get('hooks', {}) for config in (data, local))


def _inspect(repo, framework, platform, row, inputs, *, codex_schema, adapter_root):
    path = infra._path(repo, platform)
    data = _config(repo, row['location'], platform, inputs)
    requested = set(row['requested'])
    if platform == 'claude':
        local = _config(repo, '.claude/settings.local.json', platform, inputs)
        row['claude_batch_present'] = _has_batch(data, local)
        if data.get('disableAllHooks') is True or local.get('disableAllHooks') is True:
            return 'disabled', 'Claude hooks are disabled in repository settings.', None
        if any(infra._entries(local, platform)):
            return 'blocked', 'Managed hooks are also defined in .claude/settings.local.json.', None
    if platform == 'antigravity' and data.get(infra.ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is False:
        return 'disabled', 'The Antigravity managed hook group is disabled.', None
    if platform == 'copilot' and 'version' in data and (type(data['version']) is not int or data['version'] != 1):
        return 'blocked', 'Unsupported existing Copilot hook configuration version.', None

    # The explicit option permits only the CLI's static schema export. The
    # default does not invoke the app-server command or contact a session.
    native_events = platform == 'codex' and codex_schema
    host = infra.probe_host(platform, native_events=native_events)
    row['host_version'] = host.get('version')
    row['host_events'] = None if host.get('events') is None else sorted(host['events'])
    if platform == 'codex':
        row['static_schema_export'] = native_events
    previous = infra._verify_with_memory(repo, platform, framework, host, platform)
    row['verifier_state'] = previous['state']
    if previous['state'] == 'UNREADABLE':
        return 'blocked', previous['error'], None
    if previous.get('invalid_compact_memory_option'):
        return 'blocked', 'An unsupported Compact memory option needs an explicit migration.', None

    observed = {cap for cap, enabled in previous['capabilities'].items() if enabled}
    row['observed'] = sorted(observed)
    previous_memory = previous.get('memory_delivery', {})
    row['memory_session_start_configured'] = previous_memory.get('session_start_configured', False)
    if previous_memory.get('source'):
        source = Path(previous_memory['source'])
        if source.is_relative_to(repo):
            rel = source.relative_to(repo).as_posix()
            inputs[rel] = _signature(repo, rel)
    combined = observed | requested
    requires = {dependency for cap in requested for dependency in _REQUIRES.get(cap, ())}
    if requires & set(row['disabled']):
        return 'disabled', 'A required capability is explicitly disabled.', None
    reason = infra._validate_caps(platform, _flags(combined))
    if reason:
        return 'blocked', reason, None
    old_expected = infra._expected(repo, platform, framework, _flags(observed))
    expected = infra._expected(repo, platform, framework, _flags(combined))
    capability_events = {cap: _requirements(repo, platform, framework, cap, expected) for cap in requested}
    all_events = {event: entry for events in capability_events.values() for event, entry in events.items()}
    event_blocks = infra._blocked_events(platform, all_events, host)
    unsupported = {event: reason for event, reason in event_blocks.items() if not reason.startswith(infra.UNVERIFIED)}
    row['events'] = sorted(all_events)
    row['unsupported_events'] = unsupported
    row['event_gaps'] = {event: reason for event, reason in event_blocks.items() if event not in unsupported}
    wanted = {event: entry for event, entry in all_events.items() if event not in unsupported}
    deferred = {}
    for cap, events in capability_events.items():
        if events and events.keys() <= unsupported.keys():
            row['event_gaps'][cap] = 'No requested events are supported on this host.'
            if cap != 'destructive_guard':
                deferred[cap] = row['event_gaps'][cap]

    found = {}
    previous_root = None
    for name, event, entry, handler in infra._entries(data, platform):
        key = infra._config_key(event, handler)
        if (platform == 'antigravity' and name != infra.ANTIGRAVITY_HOOK_NAME) or key in found:
            return 'blocked', f'A managed-looking hook is duplicated or in an unexpected source: {event}.', None
        if not (_matches(platform, event, entry, handler, old_expected.get(key))
                or _matches(platform, event, entry, handler, old_expected.get(key), legacy_python=True)):
            roots = infra._stale_binding(repo, framework, platform, handler) if key in wanted else None
            if roots is None or (previous_root is not None and roots[0] != previous_root):
                return 'blocked', f'Existing hook differs from the installer-owned definition: {event}.', None
            old_repo, old_framework = roots
            old_definition = infra._expected(
                old_repo, platform, old_framework, _flags(observed), resolve_paths=False,
                portable_antigravity=False,
            ).get(key)
            if not (_matches(platform, event, entry, handler, old_definition)
                    or _matches(platform, event, entry, handler, old_definition, legacy_python=True)):
                return 'blocked', f'Existing hook differs from the installer-owned definition: {event}.', None
            previous_root = old_repo
        found[key] = (event, entry, handler)
    row['observed_events'] = sorted(found)
    for dependency in requires - requested:
        dependency_events = _requirements(repo, platform, framework, dependency, old_expected)
        unavailable = infra._blocked_events(platform, dependency_events, host)
        if not dependency_events or unavailable or not dependency_events.keys() <= found.keys():
            return 'blocked', f'Required capability {dependency} is incomplete and is outside the requested targets.', None

    if platform in ('copilot', 'vscode'):
        foreign_events = _other_copilot_events(repo, path, platform, inputs)
        overlap = sorted(event for event in wanted if event.casefold() in foreign_events)
        if overlap:
            return 'blocked', 'Another Copilot hook configuration already binds: ' + ', '.join(overlap), None

    for event, definition in wanted.items():
        scripts = [script for script in infra.SCRIPTS if script in json.dumps(definition).replace('\\\\', '/')]
        missing = [script for script in scripts if not (adapter_root / script).is_file()]
        if missing:
            row['event_gaps'][event] = 'Missing adapter scripts: ' + ', '.join(missing)
    if combined & {'claude_worktree_cleanup'} and not infra._has_claude_worktree_remover(data):
        if 'claude_worktree_cleanup' in requested and not row['event_gaps'].keys() & set(infra.CLAUDE_CLEANUP_EVENTS):
            deferred['claude_worktree_cleanup'] = 'A synchronous custom WorktreeRemove command is required.'
        for event in infra.CLAUDE_CLEANUP_EVENTS:
            row['event_gaps'].setdefault(event, 'A synchronous custom WorktreeRemove command is required.')

    memory_ready = False
    memory_rel = None
    if 'memory_delivery' in requested:
        memory_path, memory_enabled = infra._memory_option(repo, platform)
        if memory_path is not None and memory_path.is_relative_to(repo):
            memory_rel = memory_path.relative_to(repo).as_posix()
            inputs[memory_rel] = _signature(repo, memory_rel)
        future_core = True if platform == 'antigravity' and 'antigravity_core' in requested else None
        memory_reason = infra._memory_start_compatibility(platform, host)
        if memory_rel is None:
            memory_reason = 'Memory delivery requires independent, repository-local Git metadata.'
        elif memory_reason and not memory_enabled and not memory_reason.startswith(infra.UNVERIFIED):
            deferred['memory_delivery'] = memory_reason
        elif not memory_reason and not infra._memory_start_binding(repo, platform, framework, antigravity_core=future_core):
            memory_reason = 'Memory delivery requires exactly one compatible Framework SessionStart.'
            if not memory_enabled:
                deferred['memory_delivery'] = memory_reason
        if memory_reason:
            row['event_gaps']['memory_delivery'] = memory_reason
        memory_ready = bool(memory_enabled and not memory_reason and infra._memory_start_binding(repo, platform, framework))

    current_events = {
        event for event in wanted if event in found and event not in row['event_gaps']
        and _matches(platform, *found[event], wanted[event])
    }
    for cap, events in capability_events.items():
        applicable = events.keys() - unsupported.keys()
        configured = memory_ready if cap == 'memory_delivery' else bool(applicable) and applicable <= current_events
        if configured:
            row['configured'].append(cap)
    row['configured'].sort()
    row['missing'] = sorted(requested - set(row['configured']))
    row['missing_events'] = sorted(wanted.keys() - current_events)
    if row['event_gaps']:
        # Only these local prerequisites and confirmed unsupported events are
        # separable. Never retry through a conflict, malformed file, uncertain
        # host, missing adapter, or an existing managed capability.
        gaps = row['event_gaps']
        known = set(deferred)
        if 'claude_worktree_cleanup' in deferred:
            known.update(infra.CLAUDE_CLEANUP_EVENTS)
        if (deferred and gaps.keys() <= known and not (observed & deferred.keys())
                and not any(value.startswith(infra.UNVERIFIED) for value in gaps.values())):
            row['separable_gaps'] = deferred
        return 'blocked', 'One or more requested events cannot be safely configured.', None
    if not row['missing']:
        row['action'] = 'verify'
        return 'configured', 'All requested capabilities match repository configuration.', None

    pending = wanted.keys() - current_events
    row['action'] = 'supplement' if found else 'install'
    row['planned_files'] = sorted(
        ([row['location']] if pending else []) +
        ([memory_rel] if 'memory_delivery' in row['missing'] else [])
    )
    if not found:
        return 'missing', 'Requested platform configuration is missing.', (
            host, _install_options(row['missing']), None,
        )

    updated = deepcopy(data)
    hook_key = infra.ANTIGRAVITY_HOOK_NAME if platform == 'antigravity' else 'hooks'
    hooks = updated.setdefault(hook_key, {})
    for key in sorted(pending):
        event = key.partition(':')[0]
        if key not in found:
            hooks.setdefault(event, []).append(wanted[key])
            continue
        _, entry, handler = found[key]
        index = data[hook_key][event].index(entry)
        if infra._grouped(platform, event):
            hooks[event][index]['hooks'][entry['hooks'].index(handler)] = wanted[key]['hooks'][0]
        else:
            hooks[event][index] = wanted[key]
    memory_options = {'enable_memory_delivery': True} if 'memory_delivery' in row['missing'] else {}
    return 'missing', 'Requested platform configuration has gaps.', (host, memory_options, updated if pending else None)


def _applicable_events(row):
    return set(row['events']) - row['unsupported_events'].keys()


def _observe(repo, framework, platform, row, catalog, *, codex_disabled=None, codex_error=None):
    """Assess on-disk bindings without turning observations into authorization."""
    capabilities = row['capabilities'] = {
        cap: dict(classification=decl['classification'], status='unknown' if decl['supported'] else decl['classification'],
                  configured=None, requested=cap in row['requested'], eligible=cap in row['eligible'],
                  reason=decl['reason'] or 'Platform configuration could not be verified.',
                  expected_events=[], observed_events=[], host_status='unknown')
        for cap, decl in catalog.items()
    }
    capabilities['memory_delivery']['opt_in'] = None
    host = {'version': row.get('host_version'), 'events': row.get('host_events')}
    if codex_error:
        for entry in capabilities.values():
            if entry['classification'] == 'supported':
                entry.update(status='blocked', reason=codex_error)
        return
    try:
        inputs = {}
        data = _config(repo, row['location'], platform, inputs)
        local = _config(repo, '.claude/settings.local.json', platform, inputs) if platform == 'claude' else {}
        if platform == 'claude':
            row['claude_batch_present'] = _has_batch(data, local)
        disabled = codex_disabled if platform == 'codex' else _project_disabled(platform, data, local)
        if platform == 'copilot' and 'version' in data and (type(data['version']) is not int or data['version'] != 1):
            raise ValueError('Unsupported existing Copilot hook configuration version.')
        foreign = _other_copilot_events(repo, repo / row['location'], platform, inputs) if platform in ('copilot', 'vscode') else set()
        previous = infra._verify(repo, platform, framework, host)
        if previous['state'] == 'UNREADABLE':
            raise ValueError(previous['error'])
    except _READ_ERRORS as exc:
        for entry in capabilities.values():
            if entry['classification'] == 'supported':
                entry['reason'] = str(exc)
        return

    found = {}
    for group, event, entry, handler in infra._entries(data, platform):
        key = infra._config_key(event, handler)
        found.setdefault(key, []).append((group, event, entry, handler))
    local_events = {infra._config_key(event, handler) for _, event, _, handler in infra._entries(local, platform)}
    observed = {cap for cap, enabled in previous['capabilities'].items() if enabled}
    for cap, entry in capabilities.items():
        if entry['classification'] != 'supported':
            continue
        opt_out = disabled or ('Capability explicitly disabled in this selection.' if cap in row['disabled'] else None)
        if cap == 'memory_delivery':
            _observe_memory(repo, framework, platform, host, entry)
        else:
            deps = _REQUIRES.get(cap, ())
            try:
                expected = infra._expected(repo, platform, framework, _flags(observed | {cap, *deps}))
                requirements = _requirements(repo, platform, framework, cap, expected)
                # Keep each prerequisite distinct if this capability has no host event of its own.
                groups = [set(requirements)]
                for dep in deps:
                    dependency = _requirements(repo, platform, framework, dep, expected)
                    groups.append(set(dependency))
                    requirements.update(dependency)
            except infra.UnverifiedHookPath as exc:
                entry.update(status='disabled' if opt_out else 'unknown', reason=opt_out or str(exc))
                continue
            unavailable = infra._blocked_events(platform, requirements, host)
            unsupported = {event for event, reason in unavailable.items() if not reason.startswith(infra.UNVERIFIED)}
            applicable = requirements.keys() - unsupported
            if any(group and group <= unsupported for group in groups):
                applicable = set()
            entry['expected_events'] = sorted(requirements)
            entry['observed_events'] = sorted(requirements.keys() & (found.keys() | local_events))
            entry['host_status'] = ('unsupported' if not applicable else 'unknown' if set(unavailable) - unsupported
                                    else 'supported')
            matched = set()
            conflicts = applicable & local_events
            for event in applicable & found.keys():
                hits = found[event]
                group, name, definition, handler = hits[0]
                if (len(hits) > 1 or name.casefold() in foreign
                        or (platform == 'antigravity' and group != infra.ANTIGRAVITY_HOOK_NAME)):
                    conflicts.add(event)
                elif _matches(platform, name, definition, handler, requirements[event]):
                    matched.add(event)
                elif cap in observed:
                    conflicts.add(event)
            if conflicts:
                entry.update(status='conflict', configured=False,
                             reason='Conflicting managed definition: ' + ', '.join(sorted(conflicts)))
            elif not applicable:
                entry.update(status='unsupported', reason='No declared events apply to this host.')
            elif applicable <= matched:
                entry.update(status='configured', configured=True, reason='Exact repository hook definitions found.')
            elif matched:
                entry.update(status='partial', configured=False,
                             reason='Missing exact definitions: ' + ', '.join(sorted(applicable - matched)))
            else:
                entry.update(status='missing', configured=False, reason='No matching repository hook definitions found.')
        if opt_out:
            entry.update(status='disabled', reason=opt_out)


def _project_disabled(platform, data, local):
    if platform == 'claude':
        if data.get('disableAllHooks') is True or local.get('disableAllHooks') is True:
            return 'Claude hooks are disabled in repository settings.'
    if platform == 'antigravity' and data.get(infra.ANTIGRAVITY_HOOK_NAME, {}).get('enabled') is False:
        return 'The Antigravity managed hook group is disabled.'
    return None


def _observe_memory(repo, framework, platform, host, entry):
    entry['expected_events'] = ['SessionStart']
    compatibility = infra._memory_start_compatibility(platform, host)
    entry['host_status'] = ('supported' if compatibility is None else 'unknown'
                            if compatibility.startswith(infra.UNVERIFIED) else 'unsupported')
    try:
        path, enabled = infra._memory_option(repo, platform)
        entry['opt_in'] = enabled if path is not None else None
        if path is None:
            entry['reason'] = 'The selected tree has no verified worktree-local settings path.'
        elif enabled and infra._memory_start_binding(repo, platform, framework):
            entry.update(status='configured', configured=True, observed_events=['SessionStart'],
                         reason='Worktree-local opt-in and exact SessionStart binding found.')
        elif enabled:
            entry.update(status='partial', configured=False, reason='Enabled opt-in lacks a compatible SessionStart binding.')
        else:
            entry.update(status='missing', configured=False, reason='No worktree-local opt-in found.')
    except _READ_ERRORS as exc:
        entry.update(status='unknown', configured=None, reason=str(exc))


def _inspect_selection(repo, framework, platform, row, inputs, *, codex_schema, independent, adapter_root):
    original = deepcopy(row)
    status, reason, change = _inspect(
        repo, framework, platform, row, inputs, codex_schema=codex_schema, adapter_root=adapter_root,
    )
    gaps = row.pop('separable_gaps', {})
    if not independent or not gaps:
        return status, reason, change
    remaining = sorted(set(original['requested']) - gaps.keys())
    if not remaining or any(gaps.keys() & set(_REQUIRES.get(cap, ())) for cap in remaining):
        return status, reason, change
    # Build a new plan from scratch. The combined plan is never written.
    original.update(requested=remaining, missing=remaining.copy())
    prior = dict(inputs)
    result = _inspect(
        repo, framework, platform, original, inputs, codex_schema=codex_schema, adapter_root=adapter_root,
    )
    if (inputs != prior or original['host_version'] != row['host_version']
            or original['host_events'] != row['host_events']):
        raise ValueError('Platform inputs changed during independent planning.')
    if result[0] not in ('missing', 'configured'):
        return status, reason, change
    original.update(deferred_targets=gaps, event_gaps=row['event_gaps'],
                    deferred_unsupported_events=row['unsupported_events'])
    row.clear()
    row.update(original)
    return result


def _inventory(repo, framework, targets, disabled, *, codex_schema, allow_plan, independent=False,
               protected_paths=(), adapter_root=None):
    adapter_root = framework if adapter_root is None else adapter_root
    catalog = capability_catalog()
    rows, inputs, pending = {}, {}, {}
    codex_disabled = codex_error = None
    try:
        codex_disabled = _codex_disabled(repo, inputs)
    except _READ_ERRORS as exc:
        codex_error = str(exc)
    for platform in sorted(catalog.keys() | targets.keys() | disabled.keys()):
        requested = sorted(set(targets.get(platform, ())))
        disabled_caps = sorted(set(disabled.get(platform, ())))
        disabled_selection = {cap for cap in requested if cap in disabled_caps
                              or set(_REQUIRES.get(cap, ())) & set(disabled_caps)}
        selected = sorted(set(requested) - disabled_selection)
        row = rows[platform] = {
            'requested': selected, 'configured': [], 'missing': list(selected), 'disabled': disabled_caps,
            'observed': [], 'observed_events': [], 'status': 'not_requested',
            'reason': 'No authorized targets for this platform.',
            'action': 'none', 'location': infra.LOCATIONS.get(platform), 'verifier_state': None,
            'events': [], 'missing_events': [], 'event_gaps': {}, 'unsupported_events': {},
            'planned_files': [], 'host_version': None, 'host_events': None, 'static_schema_export': False,
            'memory_session_start_configured': False,
            'eligible': [], 'write_goals': [], 'excluded_targets': sorted(disabled_selection),
        }
        if platform not in catalog or (set(requested) | set(disabled_caps)) - set(infra.CAPS):
            row.update(status='blocked', reason='Unknown platform or capability in the target inventory.')
        elif platform == 'codex' and codex_error:
            row.update(status='blocked', reason=codex_error)
        elif platform == 'codex' and codex_disabled:
            row.update(status='disabled', reason=codex_disabled)
        elif disabled_selection and not selected:
            row.update(status='disabled', reason='A requested capability is explicitly disabled.')
        elif selected:
            blocked = [f"{cap}: {catalog[platform][cap]['reason']}" for cap in selected
                       if not catalog[platform][cap]['supported']]
            if blocked:
                row.update(status='blocked', reason='; '.join(blocked))
            else:
                try:
                    row['status'], row['reason'], change = _inspect_selection(
                        repo, framework, platform, row, inputs, codex_schema=codex_schema,
                        independent=independent, adapter_root=adapter_root,
                    )
                except _READ_ERRORS as exc:
                    row.update(status='blocked', reason=str(exc))
                else:
                    risk = claude_load_risk(row, row['host_version'])
                    if risk and row['status'] in ('missing', 'configured'):
                        row.update(status='blocked', reason=risk, action='none', planned_files=[])
                        change = None
                    protected = sorted(set(row['planned_files']) & set(protected_paths))
                    if protected:
                        row.update(status='blocked', action='none', planned_files=[],
                                   reason='Linked recovery protects tracked or non-local settings: ' + ', '.join(protected))
                        change = None
                    if allow_plan and row['status'] in ('missing', 'configured'):
                        row['eligible'] = row['requested']
                    if change is not None and allow_plan:
                        row['write_goals'] = row['missing']
                        pending[platform] = change
                    elif change is not None:
                        row.update(action='none', planned_files=[])
        row['requested'] = requested
        deferred = row.get('deferred_targets', {})
        row['missing'] = sorted(set(row['missing']) | disabled_selection | deferred.keys())
        row['eligible_status'] = row['status']
        if deferred and row['status'] != 'blocked':
            row.update(status='partial', reason='Independent targets only. ' + '; '.join(
                f'{cap}: {deferred[cap]}' for cap in sorted(deferred)))
        if disabled_selection and row['status'] in ('configured', 'missing'):
            row['status'] = 'disabled'
            row['reason'] += ' Explicitly disabled targets were excluded.'
    overlaps = {event.casefold() for event in _applicable_events(rows['copilot'])} & {
        event.casefold() for event in _applicable_events(rows['vscode'])
    }
    if overlaps:
        for platform in ('copilot', 'vscode'):
            rows[platform].update(status='blocked', reason='Copilot CLI and VS Code Local targets overlap.',
                                  action='none', planned_files=[], write_goals=[], eligible=[], eligible_status='blocked')
            pending.pop(platform, None)
    fingerprint = hashlib.sha256(json.dumps([rows, inputs], sort_keys=True).encode()).hexdigest()
    for platform, row in rows.items():
        if platform in catalog:
            options = dict(codex_disabled=codex_disabled, codex_error=codex_error) if platform == 'codex' else {}
            _observe(repo, framework, platform, row, catalog[platform], **options)
            for cap, reason in row.get('deferred_targets', {}).items():
                row['capabilities'][cap].update(reason=reason, eligible=False)
    return rows, inputs, pending, fingerprint


def _readback_result(plan, checked):
    """Keep plan coverage and carried-forward options as postconditions."""
    checked['action'] = plan['action']
    if plan['status'] == 'blocked':
        checked.update(status='blocked', reason=plan['reason'])
    elif checked['eligible_status'] == 'configured':
        deferred = plan.get('deferred_targets', {})
        selected = set(plan['requested']) - set(plan['excluded_targets']) - deferred.keys()
        expected_options = set(plan['observed']) | selected
        expected_events = _applicable_events(plan) | set(plan['observed_events'])
        if (checked.get('deferred_targets', {}) != deferred or set(checked['configured']) != selected
                or set(checked['observed']) != expected_options
                or set(checked['observed_events']) != expected_events
                or _applicable_events(checked) != _applicable_events(plan)
                or (plan['memory_session_start_configured'] and not checked['memory_session_start_configured'])):
            checked.update(status='blocked', reason='Readback differs from the planned targets or preserved options.')
    return checked


def reconcile(
    repo_root: Path, framework_root: Path, targets: dict[str, list[str]], *,
    apply: bool = False, disabled: dict[str, list[str]] | None = None, codex_schema: bool = False,
    allow_plan: bool = True, expected_fingerprint: str | None = None, independent: bool = False,
    before_write=None, protected_paths=(), on_write_authorized=None, adapter_root: Path | None = None,
) -> dict:
    """Plan against target adapters while keeping command paths bound to this worktree."""
    repo, framework = repo_root.resolve(), framework_root.resolve()
    if apply and adapter_root is not None:
        raise ValueError('Apply requires adapters in the installed framework checkout.')
    targets = {platform: list(caps) for platform, caps in targets.items()}
    disabled = {platform: list(caps) for platform, caps in (disabled or {}).items()}
    inventory_options = {'codex_schema': codex_schema, 'allow_plan': allow_plan,
                         'independent': independent, 'protected_paths': protected_paths,
                         'adapter_root': adapter_root}
    rows, inputs, pending, fingerprint = _inventory(repo, framework, targets, disabled, **inventory_options)
    # A freshly inspected plan cannot supersede an already approved one.
    if apply and expected_fingerprint is not None and fingerprint != expected_fingerprint:
        raise ValueError('Platform inputs changed after preview. No runtime writes. Preview again.')
    planned_files = sorted({path for row in rows.values() for path in row['planned_files']})
    changed_files = set()

    def guard_write(platform):
        if before_write is not None:
            before_write()
        # Recheck *after* a potentially blocking approval lookup. It cannot
        # authorize replacement of a file edited since the plan was built.
        if any(_signature(repo, rel) != signature for rel, signature in inputs.items()):
            raise ValueError('Platform configuration changed after inspection. Preview again.')
        if on_write_authorized is not None:
            on_write_authorized(platform)

    for platform, (host, options, updated) in pending.items() if apply else ():
        location = rows[platform]['location']
        try:
            if updated is not None:
                guard_write(platform)
                infra._write(repo / location, updated)
                changed_files.add(location)
            config_options = {name: enabled for name, enabled in options.items() if name != 'enable_memory_delivery'}
            if config_options:
                guard_write(platform)
                outcome = infra._install_harness(repo, platform, framework, host, platform, config_options)
                if outcome['status'] == 'blocked':
                    raise ValueError(outcome['message'])
                if outcome['status'] == 'installed':
                    changed_files.add(location)
            if options.get('enable_memory_delivery'):
                # Advance only our just-written configuration. The independent
                # opt-in file must still match its pre-install signature.
                if location in changed_files:
                    inputs[location] = _signature(repo, location)
                guard_write(platform)
                outcome = infra._install_harness(repo, platform, framework, host, platform,
                                                {'enable_memory_delivery': True})
                if outcome['status'] == 'blocked':
                    raise ValueError(outcome['message'])
            for rel in rows[platform]['planned_files']:
                signature = _signature(repo, rel)
                if signature != inputs[rel]:
                    changed_files.add(rel)
                    inputs[rel] = signature
        except _READ_ERRORS as exc:
            rows[platform].update(status='blocked', reason=str(exc))
    if apply:
        readback_targets = {platform: targets[platform] for platform, row in rows.items()
                            if platform in pending or row['eligible_status'] == 'configured'}
        if readback_targets:
            checked, _, _, _ = _inventory(repo, framework, readback_targets, disabled, **inventory_options)
            for platform in readback_targets:
                rows[platform] = _readback_result(rows[platform], checked[platform])
    return {
        'complete': any(row['requested'] for row in rows.values()) and all(
            row['status'] in {'configured', 'not_requested'}
            or (platform == 'codex' and not row['requested'] and row['status'] in {'disabled', 'blocked'})
            for platform, row in rows.items()
        ),
        'platforms': rows, 'planned_files': planned_files, 'changed_files': sorted(changed_files),
        'fingerprint': fingerprint,
    }
