"""Revalidate only authorized disposable installer/consumer configuration."""
import hashlib
import json
from pathlib import Path

from governance_tools.manage_agent_closeout import CodexCLIAdapter, CopilotAdapter

framework = Path('D:/fw-cap5-baseline')
dispatch = framework / '.cap5-dispatch'
config = Path('C:/Users/daish/.codex/config.toml')
live = Path('D:/cap5-consumer-20261201/.codex/hooks.json')
digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
before_config = digest(config)
before_live = digest(live)
snapshots = dispatch / 's6-config-snapshots'
snapshots.mkdir(exist_ok=True)
probe = Path('D:/cap5-probe-installer')
adapter = CodexCLIAdapter()
rows = []

def snapshot(label):
    hook = probe / '.codex/hooks.json'
    (snapshots / (label + '.json')).write_bytes(hook.read_bytes())
    data = json.loads(hook.read_text(encoding='utf-8'))['hooks']
    return {event: {'groups': len(groups),
                    'empty_groups': sum(not group.get('hooks') for group in groups)}
            for event, groups in data.items()}

rows.append({'step': 'before', 'state': snapshot('codex-before')})
for cycle in range(1, 4):
    for operation in ('uninstall', 'install'):
        result = (adapter.uninstall(probe) if operation == 'uninstall'
                  else adapter.install(probe, framework))
        label = f'codex-cycle-{cycle}-{operation}'
        rows.append({'step': label, 'result': result, 'state': snapshot(label)})
copilot = dispatch / 'consumers/copilot'
hook = copilot / '.github/hooks/session-end.json'
(snapshots / 'copilot-before.json').write_bytes(hook.read_bytes())
copilot_result = CopilotAdapter().repair(copilot, framework)
(snapshots / 'copilot-after.json').write_bytes(hook.read_bytes())
result = {
    'kind': 'configuration_revalidation_not_native_closeout',
    'framework_base_commit': 'f2ad4a1c73698c781e54fde078001f2e56ff7645',
    'codex_disposable_cycles': rows,
    'codex_live_verify': adapter.verify(live.parents[1], framework),
    'copilot_repair': copilot_result,
    'copilot_verify': CopilotAdapter().verify(copilot, framework),
    'config_sha256_before': before_config, 'config_sha256_after': digest(config),
    'live_hooks_sha256_before': before_live, 'live_hooks_sha256_after': digest(live),
    'live_session_start_group_index': 1,
    'manual_owner_hooks_actions_actual': 1,
    'conditional_additional_owner_hooks_actions_if_live_orphan_removed': 1,
    'existing_orphans_preserved': 'Pre-existing empty groups have no ownership provenance; only groups emptied by removal are dropped.',
}
assert digest(config) == before_config
assert digest(live) == before_live
(dispatch / 's6-config-revalidation.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(result, ensure_ascii=False, indent=2))
