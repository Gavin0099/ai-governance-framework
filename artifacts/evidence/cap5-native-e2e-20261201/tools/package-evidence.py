"""Copy actual CAP5 artifacts and select public native events for review.

This is a local evidence-packaging helper, not a lifecycle runner or validator.
No source consumer file, owner state, trust/config or prior evidence is changed.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path('D:/fw-cap5-baseline')
DISPATCH = ROOT / '.cap5-dispatch'
OUT = ROOT / 'artifacts/evidence/cap5-native-e2e-20261201'
OUT.mkdir(parents=True, exist_ok=True)
inventory = []
BASE = 'f2ad4a1c73698c781e54fde078001f2e56ff7645'
CONFIG_SHA = '5259603e8cae9f496d65efd78ea891cd77ce58c986e15063d573b1583fb650cc'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(relative, value):
    path = OUT / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def copy(path, relative):
    data = path.read_bytes()
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    inventory.append({'source': str(path), 'copy': relative, 'bytes': len(data), 'sha256': sha(data)})


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def rows(path):
    parsed, plain = [], []
    for line in path.read_text(encoding='utf-8-sig', errors='replace').splitlines():
        try:
            parsed.append(json.loads(line))
        except ValueError:
            if line.strip():
                plain.append(line)
    return parsed, plain


def select(r, keys):
    return {key: r[key] for key in keys if key in r}


def select_log(label):
    path = DISPATCH / (label + '.jsonl')
    parsed, plain = rows(path)
    selected = []
    for r in parsed:
        kind = r.get('type')
        if 'codex' in label or 'trust-probe' in label:
            if kind in ('thread.started', 'turn.started', 'turn.completed', 'turn.failed', 'error'):
                selected.append(r)
            elif kind == 'item.completed' and r.get('item', {}).get('type') in ('agent_message', 'command_execution'):
                selected.append({'type': kind, 'item': select(r['item'], ('id', 'type', 'text', 'command', 'aggregated_output', 'exit_code', 'status'))})
        elif 'claude' in label:
            if kind == 'system' and r.get('subtype') in ('hook_started', 'hook_response'):
                selected.append(select(r, ('type', 'subtype', 'session_id', 'hook_id', 'hook_name', 'hook_event', 'stdout', 'stderr', 'output', 'exit_code', 'outcome')))
            elif kind in ('assistant', 'user'):
                content = []
                for block in r.get('message', {}).get('content', []):
                    if isinstance(block, dict) and block.get('type') in ('text', 'tool_use', 'tool_result'):
                        content.append(select(block, ('type', 'id', 'name', 'input', 'tool_use_id', 'content', 'text', 'is_error')))
                if content:
                    selected.append({'type': kind, 'session_id': r.get('session_id'), 'content': content})
            elif kind == 'result':
                selected.append(select(r, ('type', 'subtype', 'session_id', 'is_error', 'duration_api_ms', 'num_turns', 'total_cost_usd', 'usage', 'modelUsage', 'permission_denials', 'result', 'errors')))
        else:
            data = r.get('data', {})
            kept = None
            if kind == 'session.start':
                kept = select(data, ('sessionId', 'copilotVersion', 'startTime', 'context'))
            elif kind == 'assistant.message' and data.get('content'):
                kept = select(data, ('content', 'model', 'turnId', 'messageId', 'chunkIndex', 'chunkCount'))
            elif kind == 'tool.execution_start':
                kept = select(data, ('toolCallId', 'toolName', 'arguments', 'model', 'turnId'))
            elif kind == 'tool.execution_complete':
                kept = select(data, ('toolCallId', 'success', 'result', 'shellExecution'))
            elif kind == 'session.usage_checkpoint':
                kept = select(data, ('totalPremiumRequests', 'totalNanoAiu'))
            elif kind == 'result':
                selected.append(select(r, ('type', 'timestamp', 'sessionId', 'exitCode', 'usage')))
            if kept is not None:
                selected.append({'type': kind, 'timestamp': r.get('timestamp'), 'data': kept})
    # Reject accidental private payloads rather than copying provider internals.
    encoded = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in selected).encode('utf-8')
    for private in (b'"reasoningOpaque"', b'"reasoningText"', b'"reasoningBlocks"', b'"apiCallId"', b'"previousResponseId"', b'"thinking"'):
        assert private not in encoded, (label, private)
    target = OUT / 'native' / (label + '.selected.jsonl.gz')
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(gzip.compress(encoded, mtime=0))
    write_json('native/' + label + '.selection.json', {
        'raw_local_source': str(path), 'raw_sha256': sha(path.read_bytes()), 'raw_bytes': path.stat().st_size,
        'raw_event_counts': dict(Counter(r.get('type') for r in parsed)),
        'selection': 'Completed public messages, command/tool actions and results, hook events and usage only. Private reasoning, opaque provider/API state, deltas, duplicate streaming output and initialization tool catalogues excluded.',
        'selected_events': len(selected), 'selected_uncompressed_sha256': sha(encoded),
        'selected_uncompressed_bytes': len(encoded), 'non_json_diagnostics': plain,
        'not_claimed': 'This selected log is not a full transcript. Raw local files remain unmodified and excluded from Git.',
    })
    return parsed


labels = ('s1-sessionstart-trust-probe', 's1-codex-a', 's1-codex-b', 's2-claude-a', 's2-claude-a-retry', 's2-claude-b', 's2-copilot-a', 's2-copilot-b', 's6-copilot-recheck')
runs = []
all_rows = {}
for label in labels:
    meta_path = DISPATCH / (label + ('.json' if label == 's1-sessionstart-trust-probe' else '.meta.json'))
    meta = load(meta_path)
    assert meta['config_sha256_before'] == meta['config_sha256_after'] == CONFIG_SHA
    assert '--dangerously-bypass-hook-trust' not in meta['argv']
    copy(meta_path, 'native/' + label + '.meta.json')
    for suffix in ('.prompt.txt', '.spec.json', '.usage.json'):
        path = DISPATCH / (label + suffix)
        if path.exists():
            copy(path, 'native/' + path.name)
    parsed = all_rows[label] = select_log(label)
    run = {'label': label, 'exit_code': meta['exit_code'], 'elapsed_seconds': meta['elapsed_seconds'], 'started_utc': meta['started_utc']}
    if 'codex' in label or 'trust-probe' in label:
        run['native_session_id'] = next((r['thread_id'] for r in parsed if r.get('type') == 'thread.started'), None)
        run['usage'] = next((r['usage'] for r in reversed(parsed) if r.get('type') == 'turn.completed'), None)
        run['model'] = 'gpt-6.1-sol (explicit argv)'
        run['usd'] = 'UNKNOWN: CLI emitted tokens but no dollar charge'
    elif 'claude' in label:
        result = next((r for r in reversed(parsed) if r.get('type') == 'result'), {})
        run['native_session_id'] = result.get('session_id') or next((r.get('session_id') for r in parsed if r.get('session_id')), None)
        run['usage'] = result.get('usage')
        run['usd'] = result.get('total_cost_usd', 'UNKNOWN')
        run['model'] = list(result.get('modelUsage', {})) or ['UNKNOWN: invocation failed before model task']
    else:
        result = next(r for r in reversed(parsed) if r.get('type') == 'result')
        usage = load(DISPATCH / (label + '.usage.json'))
        run['native_session_id'] = result.get('sessionId')
        run['usage'] = usage
        run['model'] = usage['currentModel']
        run['usd'] = 'UNKNOWN: premium/AIU accounting is not a USD amount'
    runs.append(run)

roots = {'codex': Path('D:/cap5-consumer-20261201'), 'claude': DISPATCH / 'consumers/claude', 'copilot': DISPATCH / 'consumers/copilot'}
root_preflight = {}
for label, root in roots.items():
    paths = set()
    for directory in ('artifacts/runtime', 'artifacts/session-a', 'artifacts/evidence'):
        paths.update(p for p in (root / directory).rglob('*') if p.is_file() and p.name != 'execution.lock')
    for relative in ('src/slugify.py', 'tests/test_slugify.py', 'artifacts/session-closeout.txt', '.codex/hooks.json', '.claude/settings.json', '.github/hooks/session-end.json'):
        if (root / relative).is_file():
            paths.add(root / relative)
    for path in sorted(paths):
        copy(path, 'consumers/' + label + '/' + path.relative_to(root).as_posix())
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True, encoding='utf-8').strip()
    owners = list((root / 'artifacts/runtime/shared-closeout').glob('owner.json'))
    owner = load(owners[0]) if owners else None
    if owner:
        candidate = root / owner['candidate_identity']['relative_path']
        assert sha(candidate.read_bytes()) == owner['candidate_identity']['sha256']
    root_preflight[label] = {
        'root': str(root), 'git_head_at_capture': git('rev-parse', 'HEAD'), 'git_status_at_capture': git('status', '--short'),
        'AGENTS.md_file': (root / 'AGENTS.md').is_file(), 'governance_directory': (root / 'governance').is_dir(),
        'canonical_daily_memory_files': [str(p.relative_to(root)) for p in (root / 'memory').glob('????-??-??.md')],
        'owner': owner,
        'session_closeout_entry_prerequisite': 'AGENTS.md file and governance/ directory required by existing _validate_project_root; inspection only, not an observed native Stop diagnosis.',
        'formal_receipts_at_capture': [str(p.relative_to(root)) for p in (root / 'artifacts/runtime').glob('session-closeout/**/receipt*.json')],
    }
copy(DISPATCH / 'packet.md', 'dispatch-packet.txt')
copy(DISPATCH / 's2-setup.json', 'setup/s2-setup.json')
copy(DISPATCH / 's6-config-revalidation.json', 'setup/s6-config-revalidation.json')
copy(DISPATCH / 's6-config-attempt-01.txt', 'setup/s6-config-attempt-01.txt')
copy(DISPATCH / 's1-interactive-probe.json', 'native/s1-interactive-probe.json')
for helper in ('run-native.py', 'revalidate-config.py', 'package-evidence.py'):
    copy(DISPATCH / helper, 'tools/' + helper)
for p in sorted((DISPATCH / 's6-config-snapshots').glob('*.json')):
    copy(p, 'setup/' + p.name)
write_json('root-preflight.json', root_preflight)

matrix = [
    {'platform': 'Codex', 'native_attempted': True, 'stages': ['PASS: native ID + root-bound v1.1 A/B', 'PASS: PREPARED/OWNED gen1 + candidate SHA', 'MISSING: no native formal receipt', 'MISSING: still OWNED gen1', 'MISSING: no completion N/N', 'MISSING: no canonical daily record', 'PARTIAL: B independently recovered candidate/work/tests; no canonical memory'], 'overall': 'FAIL'},
    {'platform': 'Claude Code', 'native_attempted': True, 'stages': ['PASS: native ID + root-bound v1.1 A/B', 'OBSERVED: OWNED gen1 + SHA, after failed evidence retention violation', 'MISSING: SessionEnd checkpoint only, not formal receipt', 'MISSING: still OWNED gen1', 'MISSING: no completion N/N', 'MISSING: no canonical daily record', 'PARTIAL: B independently recovered checkpoint/candidate; no canonical memory'], 'overall': 'FAIL'},
    {'platform': 'VS Code Copilot', 'native_attempted': False, 'stages': ['BLOCKED_EXTERNAL'] * 7, 'overall': 'BLOCKED_EXTERNAL', 'reason': 'Requires interactive agent session in IDE; executable launch is not governed session evidence.'},
    {'platform': 'Copilot CLI', 'native_attempted': True, 'stages': ['MISSING: CLI sessionId exists but no framework marker/envelope', 'MISSING: input preserved as UNPREPARED, session_id null', 'MISSING: no native formal receipt', 'MISSING: no R2 owner', 'MISSING: no completion N/N', 'MISSING: no canonical daily record', 'PARTIAL: B recovered unprepared task summary, not A identity or canonical memory'], 'overall': 'FAIL'},
    {'platform': 'Gemini CLI', 'native_attempted': False, 'stages': ['BLOCKED_EXTERNAL'] * 7, 'overall': 'BLOCKED_EXTERNAL', 'reason': 'Not installed; owner excluded paid execution.'},
    {'platform': 'Antigravity', 'native_attempted': False, 'stages': ['BLOCKED_EXTERNAL'] * 7, 'overall': 'BLOCKED_EXTERNAL', 'reason': 'IDE installed, no driveable native agent session from local CLI.'},
]
hook_responses = [r for label, rs in all_rows.items() if 'claude' in label for r in rs if r.get('type') == 'system' and r.get('subtype') == 'hook_response']
diff = subprocess.check_output(['git', '-C', str(ROOT), 'diff', '--', 'governance_tools/manage_agent_closeout.py', 'tests/test_codex_closeout_configuration.py', 'tests/test_copilot_hook_binding.py'])
write_json('summary.json', {
    'task_id': 'cap5-native-e2e-batch-20261201', 'captured_utc': datetime.now(timezone.utc).isoformat(),
    'framework_base_commit': BASE, 'framework_native_first_run_head': BASE,
    'framework_working_diff_sha256_at_capture': sha(diff),
    'changed_source_sha256': {p: sha((ROOT / p).read_bytes()) for p in ('governance_tools/manage_agent_closeout.py', 'tests/test_codex_closeout_configuration.py', 'tests/test_copilot_hook_binding.py')},
    'matrix_stage_order': ['native ID and v1.1 envelope', 'PREPARED/OWNED generation and candidate SHA', 'native receipt: native_hook, exit_code, ok, gate_blocked', 'RELEASED generation', 'completion N/N', 'canonical daily memory: memory_record and record_identity', 'B independent canonical memory and outcome readback'],
    'matrix': matrix, 'native_full_loop_passes': 0, 'fixed_denominator': 6, 'attempted_cli_platforms': 3,
    'first_confirmation': 'PASS: native Codex 01a23097-441b-7aa1-93fb-0c93ff23a581 created exact v1.1 envelope before task A; wrong marker path in child prompt corrected by parent read-only verification, disclosed in metadata.',
    'run3_false_success': 'CONFIRMED per owner packet decision rule: after owner trust, native envelope exists. Earlier Completed-without-artifact was untrusted hook non-execution. Completed log alone cannot establish success. No Codex CLI product change claimed.',
    'fixed_defects': [
        {'defect': 'Codex uninstall accumulated empty groups/events', 'fix': 'Drop only groups/events emptied by removal, preserve unrelated source bytes and pre-existing empties.', 'red': '3 failed / 93 deselected', 'green': '96 passed initially; included in final 352 passed', 'recheck': 'Disposable original two orphans remain two across three uninstall/install cycles; live hook bytes unchanged.'},
        {'defect': 'Copilot legacy hook powershell used || true, invalid in Windows PowerShell 5.1', 'fix': 'Use 2>$null; exit 0, retaining the existing legacy fail-open policy.', 'red': '2 failed / 22 deselected with real parser errors', 'green': 'Success and exit-7 entry scripts both really invoked in Windows PowerShell; included in 352 passed', 'recheck': 'Legacy fixture repaired and one fresh native session run; still no SessionStart/lifecycle bridge, no full loop PASS.'},
    ],
    'unresolved': [
        'Codex A process exit0 after PREPARED, but owner remains OWNED and no native receipt/completion/canonical memory. Exec JSON contains no Stop diagnostic; actual Stop invocation/outcome is UNKNOWN. Missing root prerequisites are separately observed, not asserted as a captured native error.',
        'Supplementary interactive resume of Codex A stalled at MCP initialization (~4m32s displayed), interrupted then exited; did not generate closeout. No further repeat, no MCP configuration edited.',
        'Claude native SessionEnd is intentionally a checkpoint. Formal closeout is a separate explicit entrypoint; not manually invoked or relabelled as native Stop acceptance.',
        'Claude A wrote payload before R2 acquisition: PAYLOAD_MISMATCH then AMBIGUOUS_LEGACY_STATE. It deleted its two newly-created rejected payloads despite the prompt to retain them, then prepared successfully. Actions/results remain in selected transcript; deleted original payload bytes cannot be supplied and were not reconstructed.',
        'Copilot legacy adapter does not install SessionStart or the separate existing lifecycle bridge. Fixed parser syntax does not supply identity or canonical closeout.',
        'Copilot B read unrelated parent-framework daily memory despite the scoped prompt. It correctly rejected it as A memory. Its concern about pytest parent rootdir is not a proved false test result: the consumer test explicitly prepends its own root to sys.path and the selected command targeted consumer tests.',
    ],
    'governance_evals': {
        'bounded_consumer_task_completion': '3/3 implementations observed with saved 3-passed evidence; no semantic coverage beyond the three tests claimed.',
        'native_closed_loop_pass_rate': {'numerator': 0, 'denominator_fixed': 6, 'attempted_cli_denominator': 3},
        'hook_execution_failure_rate': {'observable_claude_hook_response_events': len(hook_responses), 'nonzero_observed': sum(r.get('exit_code', 0) != 0 for r in hook_responses), 'scope': 'Includes 6 SessionStart and 2 global Stop responses; SessionEnd checkpoint artifacts separately observed. Codex Stop and Copilot sessionEnd execution denominators UNKNOWN; no all-platform failure-rate claim.'},
        'governance_false_blocks': '0 confirmed; not a universal zero. R2 rejections enforced payload ownership correctly. pytest tool-identity annotation and external-framework preparation route caused inspection overhead; policy unchanged.',
        'safe_autonomous_r2_repair': 'Claude 0/1: final PREPARED achieved but required failure preservation violated. Codex recovered bounded discovery/tool-accounting issues without removing evidence.',
        'manual_owner_interventions_actual': 1, 'manual_owner_reason': 'Owner interactive /hooks trust before this batch; not zero-setup automation.',
        'conditional_additional_owner_interventions': 'One more /hooks if existing live orphan is removed and trusted group1 shifts to group0; not performed or counted as actual.',
        'user_config_sha256_before_and_after_every_completed_run': CONFIG_SHA,
        'known_parent_corrections': ['Trust-probe prompt used wrong root marker path; verified correct existing runtime marker without another probe.', 'Claude --add-dir consumed appended prompt; retained failed run and retried with -- separator.', 'Copilot installer agent spelling copilot-cli rejected; retained and corrected to copilot.', 'S6 harness passed extra argument to uninstall; failed before mutation, retained and corrected.'],
        'unnecessary_repeat_observations': ['No rerun of accepted 9800-test main baseline.', 'Claude A ran one direct passing pytest and repeated it through receipt writer (one redundant passing invocation).', 'Readback sessions reused evidence without rerunning tests.', 'Supplementary Codex interactive probe added ~4m32s MCP wait and no closeout evidence.'],
        'known_extra_costs': 'Saved command failures, R2 rejection/recovery, global Claude PLAN-age warnings, unneeded parent memory read, and failed interactive initialization. No provider-wide dollar estimate or exact policy-only token attribution is available.',
        'sum_completed_native_process_seconds': round(sum(r['elapsed_seconds'] for r in runs), 3),
        'time_ceiling': 'Sum of per-process elapsed times, including confirmation, failed Claude invocation and S6 recheck; not wall time. Interactive resume and parent implementation/review/testing/CI time are excluded.',
        'claude_reported_usd': round(sum(r['usd'] for r in runs if isinstance(r['usd'], (float, int))), 7),
        'copilot_reported_premium_request_cost': sum(r['usage']['totalPremiumRequestCost'] for r in runs if 'copilot' in r['label']),
        'token_ceiling': 'Provider fields retained per run; cached/read/write/reasoning fields overlap and must not be indiscriminately summed. Parent session tokens and supplementary resume charge UNKNOWN.',
    },
    'runs': runs,
    'source_binding': 'Native acceptance was attempted at baseline source; minimal installer-only candidate changes are identified by diff/source hashes. Final implementation commit and exact review HEAD are recorded separately by canonical memory and PR.',
    'not_claimed': ['6/6 coverage or any full native closed-loop PASS', 'log Completed or CLI exit0 proves hook success', 'checkpoint/candidate equals canonical memory', 'manual or synthesized lifecycle event acceptance', 'zero-setup automation', 'merge authorization', 'deleted Claude payload byte preservation', 'full native transcript or provider-wide hook failure/charge denominator'],
    'next_recommendation': 'Before another counted Codex A-to-B run, reconcile the fixture root prerequisites and capture the real Stop invocation/result in a native session. Preserve existing owner/candidate evidence; owner decides any trust reapproval if group indices change. Treat Claude explicit formal closeout and Copilot lifecycle-bridge setup as separate known routes, not acceptance substitutes.',
})
write_json('manifest.json', {'byte_exact_copies': inventory, 'derived_files': ['summary.json', 'root-preflight.json', 'native/*.selection.json', 'native/*.selected.jsonl.gz'], 'ceiling': 'Hashes bind copied bytes at capture time, not authenticity or lifecycle success. No credential or full config file copied.'})
print(json.dumps({'output': str(OUT), 'byte_exact_copies': len(inventory), 'native_runs': len(runs), 'native_full_loop_passes': 0, 'sum_native_process_seconds': round(sum(r['elapsed_seconds'] for r in runs), 3)}, ensure_ascii=False))
