"""Handoff Core v1 acceptance probes; fixture retention is not native evidence."""
import hashlib
import json
from pathlib import Path

import pytest

from governance_tools import closeout_handoff as h
from governance_tools import shared_closeout_ownership as r2
from governance_tools import session_end_hook as hook
from tests.test_shared_closeout_ownership import repo, prepare, owner


@pytest.fixture
def queued(repo, monkeypatch):
    # Unit boundary fixture only. Does not qualify real submodule identity.
    monkeypatch.setattr(h, '_framework_identity', lambda root: {
        'relative_path': 'SubModule/framework', 'gitlink_oid': 'a' * 40,
        'checkout_head': 'a' * 40, 'adopted_commit': 'a' * 40,
        'registration_blob': 'b' * 40, 'lock_blob': 'c' * 40})
    prepare(repo)
    records = [
        {'type': 'session_meta', 'payload': {'id': 'session-A'}},
        {'type': 'event_msg', 'timestamp': '2026-09-17T00:00:00Z', 'payload': {
            'type': 'token_count', 'info': {'last_token_usage': {
                'input_tokens': 10, 'output_tokens': 5}}}},
    ]
    data = b'\n'.join(json.dumps(r).encode() for r in records) + b'\n'
    sha = hashlib.sha256(data).hexdigest()
    rel = f'artifacts/runtime/handoff-transcript-fixtures/session-A/{sha}.jsonl'
    path = repo / rel
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    ref = dict(session_id='session-A', immutable_locator=rel, sha256=sha,
               retention_contract='fixture-retained-transcript', retention_version='1.0',
               readable_after_hook=True, source_kind='fixture')
    (path.parent / 'manifest.json').write_bytes(h.canonical_bytes(
        {'consumer_root': str(repo), 'transcript': ref}))
    provider = h.FixtureTranscriptProvider(repo)
    result = h.publish_request(repo, 'session-A', ref, provider)
    return repo, result['request_id'], provider, ref


def consume(queued):
    root, request_id, provider, _ = queued
    return h.consume_exact_request(root, request_id, session_id='session-A', provider=provider)


def test_fixture_happy_path_and_exact_duplicate(queued):
    root, request_id, provider, ref = queued
    slot = r2._closeout_request_slot(root, 'session-A')
    before = slot.read_bytes()
    assert h.publish_request(root, 'session-A', ref, provider)['status'] == 'ALREADY_REQUESTED'
    assert slot.read_bytes() == before
    result = consume(queued)
    assert result['status'] == 'FINALIZED'
    assert result['transcript_ingestion'] == 'VERIFIED'
    assert owner(root)['state'] == 'RELEASED'
    final = slot.parent / 'finalized.json'
    final_bytes = final.read_bytes()
    assert consume(queued)['status'] == 'ALREADY_FINALIZED'
    assert final.read_bytes() == final_bytes
    receipt = json.loads(Path(result['closeout_result']['closeout_receipt_artifact']).read_bytes())
    assert receipt['trigger_mode'] == 'wrapper'
    assert receipt['entrypoint'] == 'governance_tools.closeout_handoff'
    assert 'execution_origin' not in receipt


def test_release_record_crash_must_not_report_finalized_with_owner_hold(queued, monkeypatch):
    root = queued[0]
    publish = r2._publish
    def crash(lease, relative, value, **kwargs):
        if relative == r2.AREA + '/owner.json' and value.get('state') == 'RELEASED':
            raise OSError('crash after release record before owner update')
        return publish(lease, relative, value, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(r2, '_publish', crash)
        with pytest.raises(OSError, match='crash after release record'):
            consume(queued)
    assert owner(root)['state'] == 'HOLD'
    assert (root / r2.AREA / 'releases/1.json').exists()
    result = consume(queued)
    assert result['status'] == 'FINALIZED'
    # Contract requires release-only reconciliation, not a false terminal claim.
    assert owner(root)['state'] == 'RELEASED'


def test_ingestion_failure_cannot_turn_into_success_on_retry(queued, monkeypatch):
    root = queued[0]
    monkeypatch.setattr(hook, '_ingest_transcript_for_closeout', lambda *a, **k: None)
    with pytest.raises(h.HandoffError, match='INGESTION_UNCONFIRMED'):
        consume(queued)
    with pytest.raises(h.HandoffError, match='INGESTION_UNCONFIRMED'):
        consume(queued)
    assert not (r2._closeout_request_slot(root, 'session-A').parent / 'finalized.json').exists()


def try_next(root):
    from tests.test_shared_closeout_ownership import start_session, inputs, sha
    start_session(root, 'session-B')
    ci, _, text = inputs(root, 'session-B')
    with r2.execution_exclusion(root) as lease:
        return r2.acquire_owner(lease, 'session-B', ci, sha(text))


def final_path(root):
    return r2._closeout_request_slot(root, 'session-A').parent / 'finalized.json'


def test_release_recovery_precedes_finalization_and_B_takeover(queued, monkeypatch):
    root = queued[0]
    publish = h._publish
    def pause_final(lease, relative, value, **kwargs):
        if relative.endswith('/finalized.json'):
            assert owner(root)['state'] == 'RELEASED'
            raise OSError('before final publication')
        return publish(lease, relative, value, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(h, '_publish', pause_final)
        with pytest.raises(OSError, match='before final'):
            consume(queued)
    assert owner(root)['state'] == 'RELEASED'
    released = owner(root)
    assert r2.reconcile_release(root, 'session-A', 1, released['receipt_identity'])['status'] == 'ALREADY_RELEASED'
    before = (root / r2.AREA / 'owner.json').read_bytes()
    with pytest.raises(h.HandoffError):
        try_next(root)
    assert (root / r2.AREA / 'owner.json').read_bytes() == before
    # Recovery must not rerun any closeout side effects.
    from governance_tools import session_closeout_entry as entry
    monkeypatch.setattr(entry, 'run', lambda *a, **k: pytest.fail('replayed core'))
    assert consume(queued)['status'] == 'FINALIZED'
    assert try_next(root)['generation'] == 2


@pytest.mark.parametrize('damage', ['missing', 'malformed', 'extra', 'request_id', 'request_sha256',
    'attempt_id', 'attempt_sha256', 'receipt_identity', 'receipt_sha256', 'release_sha256',
    'ingestion_sha256', 'execution_origin', 'schema_version'])
def test_B_rejects_incomplete_or_conflicting_finalization(queued, damage):
    root = queued[0]
    consume(queued)
    path = final_path(root)
    data = json.loads(path.read_bytes())
    if damage == 'missing':
        path.unlink()
    elif damage == 'malformed':
        path.write_bytes(b'{')
    else:
        data[damage] = 'conflict'
        path.write_bytes(h.canonical_bytes(data))
    before = (root / r2.AREA / 'owner.json').read_bytes()
    with pytest.raises((h.HandoffError, r2.OwnershipError)):
        try_next(root)
    assert (root / r2.AREA / 'owner.json').read_bytes() == before


@pytest.mark.parametrize('which', ['request', 'attempt', 'receipt', 'release', 'ingestion'])
@pytest.mark.parametrize('damage', ['missing', 'conflict'])
def test_B_rejects_broken_referenced_proof(queued, which, damage):
    root = queued[0]
    consume(queued)
    area = final_path(root).parent
    paths = {'request': area / 'request.json', 'attempt': next((area / 'attempts').glob('*.json')),
             'receipt': next((root / 'artifacts/runtime/closeout-receipts').glob('*.json')),
             'release': root / r2.AREA / 'releases/1.json',
             'ingestion': next((area / 'ingestion').glob('*.json'))}
    # A missing request is outside the final-request presence gate. Keep the
    # slot present but invalid to model unreadable/partial publication instead.
    if which == 'request' and damage == 'missing':
        paths[which].write_bytes(b'')
    elif damage == 'missing':
        paths[which].unlink()
    else:
        obj = json.loads(paths[which].read_bytes())
        obj['unexpected'] = True
        paths[which].write_bytes(h.canonical_bytes(obj))
    before = (root / r2.AREA / 'owner.json').read_bytes()
    with pytest.raises((ValueError, OSError)):
        try_next(root)
    assert (root / r2.AREA / 'owner.json').read_bytes() == before


def test_A_duplicate_after_B_uses_only_immutable_proof(queued, monkeypatch):
    root, request_id, provider, ref = queued
    consume(queued)
    prepare(root, 'session-B')
    before = (root / r2.TEXT).read_bytes()
    monkeypatch.setattr(r2, '_owner', lambda *a: pytest.fail('read current owner'))
    monkeypatch.setattr(r2, '_payloads', lambda *a: pytest.fail('read shared text'))
    monkeypatch.setattr(h, '_framework_identity', lambda *a: pytest.fail('read live framework'))
    monkeypatch.setattr(provider, 'validate', lambda *a: pytest.fail('read live transcript'))
    assert consume(queued)['status'] == 'ALREADY_FINALIZED'
    assert h.publish_request(root, 'session-A', ref, provider)['status'] == 'ALREADY_FINALIZED'
    assert (root / r2.TEXT).read_bytes() == before
    damaged = json.loads(final_path(root).read_bytes())
    damaged['request_sha256'] = '0' * 64
    final_path(root).write_bytes(h.canonical_bytes(damaged))
    with pytest.raises(h.HandoffError):
        consume(queued)


def test_direct_finalization_rejects_HOLD_even_with_release_record(queued, monkeypatch):
    root = queued[0]
    publish = r2._publish
    def crash(lease, relative, value, **kwargs):
        if relative == r2.AREA + '/owner.json' and value.get('state') == 'RELEASED':
            raise OSError('crash')
        return publish(lease, relative, value, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(r2, '_publish', crash)
        with pytest.raises(OSError):
            consume(queued)
    request = h._read(r2._closeout_request_slot(root, 'session-A'))
    with r2.execution_exclusion(root) as lease:
        with pytest.raises(h.HandoffError, match='OWNER_NOT_RELEASED'):
            h._finalize(lease, request)
    assert not final_path(root).exists()
    with pytest.raises(r2.OwnershipError, match='OWNER_CONFLICT'):
        try_next(root)
    assert consume(queued)['status'] == 'FINALIZED'
    assert owner(root)['state'] == 'RELEASED'


def _crash_process(queued, phase):
    import os
    import subprocess
    import sys
    root, request_id, _, _ = queued
    code = r'''
import json, os, sys
from pathlib import Path
from governance_tools import closeout_handoff as h
from governance_tools import shared_closeout_ownership as r
root=Path(sys.argv[1]); phase=sys.argv[3]
req=h._read(r._closeout_request_slot(root,'session-A'))
h._framework_identity=lambda root: req['binding']['framework']
rpub=r._publish; hpub=h._publish

def rp(lease,relative,value,**kw):
    result=rpub(lease,relative,value,**kw)
    hit=(phase=='begin' and relative.endswith('/owner.json') and value.get('hold_reason')=='closeout_pending'
      or phase=='receipt' and 'closeout-receipts/' in relative
      or phase=='release' and '/releases/' in relative
      or phase=='released' and relative.endswith('/owner.json') and value.get('state')=='RELEASED')
    if hit: os._exit(86)
    return result

def hp(lease,relative,value,**kw):
    result=hpub(lease,relative,value,**kw)
    if (phase=='claim' and '/attempts/' in relative and value.get('receipt_identity') is None
        or phase=='intent' and '/begin-intent/' in relative
        or phase=='bound' and '/attempts/' in relative and value.get('receipt_identity') is not None
        or phase=='tail' and '/receipt-material/' in relative
        or phase=='finalized' and relative.endswith('/finalized.json')): os._exit(86)
    return result
r._publish=rp; h._publish=hp
h.consume_exact_request(root,sys.argv[2],session_id='session-A',provider=h.FixtureTranscriptProvider(root))
'''
    result = subprocess.run([sys.executable, '-B', '-c', code, str(root), request_id, phase],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding='utf-8',
        env={**os.environ, 'PYTHONUTF8':'1', 'PYTHONIOENCODING':'utf-8'}, timeout=40)
    assert result.returncode == 86, result.stdout + result.stderr


def _readiness(queued):
    root, _, provider, _ = queued
    with r2.execution_exclusion(root, create=False) as lease:
        request = h._read(r2._closeout_request_slot(root, 'session-A'))
        return h.validate_recovery_readiness(lease, request, provider)


@pytest.mark.parametrize('phase', ['claim', 'begin', 'tail', 'receipt', 'release', 'released', 'finalized'])
def test_real_process_crash_recovery(queued, phase, monkeypatch):
    root = queued[0]
    _crash_process(queued, phase)
    if phase == 'begin':
        reserved = owner(root)
        assert reserved['state'] == 'HOLD' and reserved['receipt_identity']
        claim, = (final_path(root).parent / 'attempts').glob('*.json')
        before = claim.read_bytes()
        assert h._read(claim)['receipt_identity'] is None
        intent = claim.parent.parent / 'begin-intent' / claim.name
        original_intent = intent.read_bytes()
        assert h._read(intent)['receipt_identity'] == reserved['receipt_identity']
        monkeypatch.setattr(r2, 'mint_receipt_identity', lambda: pytest.fail('minted on resume'))
        assert _readiness(queued) == {'status': 'RECOVERABLE', 'recovery_kind': 'resume_from_begin'}
        assert claim.read_bytes() == before and owner(root) == reserved
        assert not final_path(root).exists()
        assert not (root/'artifacts/runtime/closeout-completions/session-A.json').exists()
        assert not (root/'artifacts/codeburn_closeout_ingest.db').exists()
    if phase == 'finalized':
        prepare(root, 'session-B')
        assert consume(queued)['status'] == 'ALREADY_FINALIZED'
        return
    with pytest.raises((ValueError, OSError)):
        try_next(root)
    result = consume(queued)
    assert result['status'] == 'FINALIZED'
    assert owner(root)['state'] == 'RELEASED'
    if phase == 'begin':
        assert owner(root)['receipt_identity'] == reserved['receipt_identity']
        assert intent.read_bytes() == original_intent
        assert h._read(claim)['receipt_identity'] == reserved['receipt_identity']
        assert h._read(final_path(root))['attempt_id'] == claim.stem
    assert try_next(root)['generation'] == 2
    if phase != 'claim':
        # Recovery does not rerun transcript ingestion.
        import sqlite3
        with sqlite3.connect(root/'artifacts/codeburn_closeout_ingest.db') as db:
            assert db.execute("select count(*) from steps where session_id='session-A'").fetchone()[0] == 1


@pytest.mark.parametrize('blocker', ['ingested', 'invalid-db', 'completion', 'receipt-material',
                                     'ingestion', 'release', 'failed', 'bound'])
def test_begin_retry_refuses_ambiguous_or_bound_claim(queued, monkeypatch, blocker):
    from governance_tools import session_closeout_entry as entry
    from runtime_hooks.core._canonical_closeout import write_closeout_completion_marker
    root, _, _, ref = queued
    _crash_process(queued, 'bound' if blocker == 'bound' else 'begin')
    directory = final_path(root).parent
    claim, = (directory / 'attempts').glob('*.json')
    before = claim.read_bytes()
    assert (h._read(claim)['receipt_identity'] is not None) == (blocker == 'bound')
    if blocker == 'ingested':
        transcript = root / ref['immutable_locator']
        hook._ingest_transcript_for_closeout(root, 'session-A', transcript)
        h._verify_ingestion(root, 'session-A', transcript, 'codex')
    elif blocker == 'invalid-db':
        (root / 'artifacts/codeburn_closeout_ingest.db').write_bytes(b'not a database')
    elif blocker == 'completion':
        write_closeout_completion_marker('session-A', root, [root / r2.TEXT])
    elif blocker in {'receipt-material', 'ingestion', 'release'}:
        path = (root / r2.AREA / 'releases/1.json' if blocker == 'release'
                else directory / blocker / claim.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{}')
    elif blocker == 'failed':
        read_owner = r2._owner
        monkeypatch.setattr(r2, '_owner', lambda lease: dict(read_owner(lease), hold_reason='failed'))
    monkeypatch.setattr(entry, 'run', lambda *a, **kw: pytest.fail('core must not run'))
    reason = 'NO_RECEIPT_OR_CHECKPOINT' if blocker == 'bound' else 'NO_BOUND_ATTEMPT'
    assert _readiness(queued) == {'status': 'EARLY_HOLD_UNKNOWN', 'reason': reason}
    with pytest.raises(h.HandoffError, match='^TRANSCRIPT_INGESTION_UNCONFIRMED$'):
        consume(queued)
    assert claim.read_bytes() == before
    assert owner(root)['state'] == 'HOLD'
    assert not final_path(root).exists()


@pytest.mark.parametrize('case', ['other-entry', 'missing', 'request-digest', 'generation', 'noncanonical'])
def test_resume_requires_exact_begin_intent(queued, monkeypatch, case):
    from governance_tools import session_closeout_entry as entry
    root = queued[0]
    _crash_process(queued, 'intent' if case == 'other-entry' else 'begin')
    directory = final_path(root).parent
    claim, = (directory / 'attempts').glob('*.json')
    intent = directory / 'begin-intent' / claim.name
    record = h._read(intent)
    if case == 'other-entry':
        assert owner(root)['state'] == 'OWNED'
        with r2.execution_exclusion(root) as lease:
            other = r2.begin_closeout(lease, 'session-A', 1)
        assert other['receipt_identity'] != record['receipt_identity']
    elif case == 'missing':
        intent.unlink()
    elif case == 'request-digest':
        intent.write_bytes(h.canonical_bytes(dict(record, request_sha256='0' * 64)))
    elif case == 'generation':
        # True compares equal to generation 1 in Python but has different canonical bytes.
        intent.write_bytes(h.canonical_bytes(dict(record, generation=True)))
    elif case == 'noncanonical':
        intent.write_bytes(intent.read_bytes() + b'\n')
    reserved = owner(root)
    monkeypatch.setattr(entry, 'run', lambda *a, **kw: pytest.fail('replayed the core'))
    assert _readiness(queued) == {'status': 'EARLY_HOLD_UNKNOWN', 'reason': 'NO_BOUND_ATTEMPT'}
    with pytest.raises(h.HandoffError, match='^TRANSCRIPT_INGESTION_UNCONFIRMED$'):
        consume(queued)
    assert owner(root) == reserved
    assert h._read(claim)['receipt_identity'] is None
    assert not final_path(root).exists()


def test_begin_closeout_rejects_malformed_identity_and_mints_by_default(queued):
    root = queued[0]
    prepared = owner(root)
    with r2.execution_exclusion(root) as lease:
        for bad in (42, '', '20260230T000000000000Z_r2_' + 'a' * 32,
                    '20261216T000000000000Z_r2_' + 'A' * 32, r2.mint_receipt_identity()[:-1]):
            with pytest.raises(r2.OwnershipError, match='INVALID_OWNER'):
                r2.begin_closeout(lease, 'session-A', 1, receipt_identity=bad)
            assert owner(root) == prepared
        reserved = r2.begin_closeout(lease, 'session-A', 1)
        assert r2._RECEIPT_ID.fullmatch(reserved['receipt_identity'])
        assert owner(root) == reserved


def test_begin_resume_requires_same_session_and_exact_request(queued):
    root, request_id, provider, _ = queued
    _crash_process(queued, 'begin')
    reserved = owner(root)
    with pytest.raises(h.HandoffError, match='MISSING_PROOF'):
        h.consume_exact_request(root, request_id, session_id='session-B', provider=provider)
    with pytest.raises(h.HandoffError, match='REQUEST_ID_MISMATCH'):
        h.consume_exact_request(root, '0' * 64, session_id='session-A', provider=provider)
    with pytest.raises(r2.OwnershipError, match='OWNER_CONFLICT'):
        try_next(root)
    assert owner(root) == reserved
    assert _readiness(queued)['recovery_kind'] == 'resume_from_begin'


def test_begin_resume_uses_only_last_claim(queued):
    root, _, _, ref = queued
    _crash_process(queued, 'claim')
    _crash_process(queued, 'begin')
    first, last = sorted((final_path(root).parent / 'attempts').glob('*.json'))
    before = first.read_bytes()
    # A database with rows for a different transcript does not block this request.
    other = root / 'other.jsonl'
    other.write_bytes((root / ref['immutable_locator']).read_bytes().replace(b'10', b'20'))
    hook._ingest_transcript_for_closeout(root, 'session-A', other)
    h._verify_ingestion(root, 'session-A', other, 'codex')
    assert _readiness(queued)['recovery_kind'] == 'resume_from_begin'
    assert consume(queued)['status'] == 'FINALIZED'
    assert first.read_bytes() == before
    assert h._read(final_path(root))['attempt_id'] == last.stem


def test_can_resume_from_begin_rejects_any_bound_claim(queued):
    # Defense in depth: consume routes bound claims elsewhere, so pin the guard directly.
    root, _, _, _ = queued
    request = h._read(r2._closeout_request_slot(root, 'session-A'))
    b = request['binding']
    pending = dict(state='HOLD', hold_reason='closeout_pending', receipt_identity='20261216T000000000000Z_r2_' + '0' * 32,
                   session_id=b['session_id'], generation=b['generation'])
    bound = dict(attempt_id=f'{1:032d}', receipt_identity=pending['receipt_identity'])
    unbound = dict(attempt_id=f'{2:032d}', receipt_identity=None)
    # Give the last (unbound) claim a valid intent, so only the bound sibling can refuse.
    intent = h._begin_intent_path(root, request, unbound)
    intent.parent.mkdir(parents=True, exist_ok=True)
    intent.write_bytes(h.canonical_bytes(h._begin_intent_record(request, unbound, pending['receipt_identity'])))
    assert h._can_resume_from_begin(root, request, pending, [(None, unbound)]) is True
    assert h._can_resume_from_begin(root, request, pending, [(None, bound), (None, unbound)]) is False


def test_resume_begun_closeout_only_reads_exact_reservation(queued, monkeypatch):
    root = queued[0]
    with r2.execution_exclusion(root) as lease:
        with pytest.raises(r2.OwnershipError, match='INVALID_OWNER'):
            r2.resume_begun_closeout(lease, 'session-A', 1, None)
        reserved = r2.begin_closeout(lease, 'session-A', 1)
        identity = reserved['receipt_identity']
        monkeypatch.setattr(r2, '_publish', lambda *a, **kw: pytest.fail('republished owner'))
        with pytest.raises(r2.OwnershipError, match='INVALID_OWNER'):
            r2.resume_begun_closeout(lease, 'session-A', 1, identity + 'x')
        with pytest.raises(r2.OwnershipError, match='GENERATION_MISMATCH'):
            r2.resume_begun_closeout(lease, 'session-A', 2, identity)
        with pytest.raises(r2.OwnershipError, match='OWNER_CONFLICT'):
            r2.resume_begun_closeout(lease, 'session-B', 1, identity)
        assert r2.resume_begun_closeout(lease, 'session-A', 1, identity) == reserved
        assert owner(root) == reserved


@pytest.mark.parametrize('operation', ['reprepare-A', 'prepare-B', 'publish', 'consume'])
def test_independent_process_cannot_enter_while_closeout_holds_lease(queued, monkeypatch, operation):
    import os
    import subprocess
    import sys
    from governance_tools import session_closeout_entry as entry
    root = queued[0]
    real = entry.run
    def run(*args, **kwargs):
        # Every public operation must first acquire this same OS exclusion;
        # exercise actual APIs from a second process while core owns it.
        code = r'''
import json,sys
from pathlib import Path
from governance_tools import closeout_handoff as h,shared_closeout_ownership as r
from tests.test_shared_closeout_ownership import prepare
root=Path(sys.argv[1]); op=sys.argv[2]
req=h._read(r._closeout_request_slot(root,'session-A'))
h._framework_identity=lambda root: req['binding']['framework']
try:
 if op=='reprepare-A': prepare(root,'session-A',2)
 elif op=='prepare-B': prepare(root,'session-B')
 elif op=='publish': h.publish_request(root,'session-A',req['binding']['transcript'],h.FixtureTranscriptProvider(root))
 else: h.consume_exact_request(root,req['request_id'],session_id='session-A',provider=h.FixtureTranscriptProvider(root))
except r.OwnershipError as e:
 assert e.code=='R2_BUSY',str(e)
 print('BUSY')
else: raise AssertionError('concurrent operation entered')
'''
        p = subprocess.run([sys.executable,'-B','-c',code,str(root),operation],
            cwd=Path(__file__).resolve().parents[1], capture_output=True,text=True,encoding='utf-8',
            env={**os.environ,'PYTHONUTF8':'1'},timeout=30)
        assert p.returncode == 0 and p.stdout.strip() == 'BUSY', p.stdout+p.stderr
        return real(*args, **kwargs)
    monkeypatch.setattr(entry,'run',run)
    assert consume(queued)['status'] == 'FINALIZED'


@pytest.mark.parametrize('stage', ['before_link', 'after_link'])
def test_publication_failure_preserves_exact_slot_or_partial_temp(queued, monkeypatch, stage):
    # Reuse a prepared fixture, remove only the test's request to exercise its
    # first publication. Production never removes requests or rolls back.
    root, _, provider, ref = queued
    slot = r2._closeout_request_slot(root,'session-A')
    slot.unlink()
    import os
    link = os.link
    def fail(source, target):
        if stage == 'after_link': link(source,target)
        raise OSError('publication interrupted')
    with monkeypatch.context() as m:
        m.setattr(h.os,'link',fail)
        with pytest.raises(OSError,match='interrupted'):
            h.publish_request(root,'session-A',ref,provider)
    assert list(slot.parent.glob('*.tmp'))
    assert slot.exists() == (stage == 'after_link')
    retained = {p.name:p.read_bytes() for p in slot.parent.glob('*.tmp')}
    assert h.publish_request(root,'session-A',ref,provider)['status'] in {'REQUESTED','ALREADY_REQUESTED'}
    assert all((slot.parent/name).read_bytes() == data for name,data in retained.items())
    assert owner(root)['state'] == 'OWNED'


@pytest.mark.parametrize('field,value', [('schema_version','9'),('request_id','0'*64),
    ('generation',True),('session_id','../escape'),('consumer_root','wrong'),
    ('envelope_sha256','no'),('unexpected',1)])
def test_corrupt_request_rejects_before_attempt_or_consumption(queued, field, value):
    root=queued[0]; slot=r2._closeout_request_slot(root,'session-A')
    request=json.loads(slot.read_bytes())
    target=request if field in {'schema_version','request_id'} else request['binding']
    target[field]=value
    slot.write_bytes(h.canonical_bytes(request))
    before=(root/r2.AREA/'owner.json').read_bytes()
    with pytest.raises((ValueError,OSError,TypeError)):
        consume(queued)
    assert (root/r2.AREA/'owner.json').read_bytes()==before
    assert not (slot.parent/'attempts').exists()
    assert not (root/'artifacts/runtime/closeout-completions/session-A.json').exists()


@pytest.mark.parametrize('damage',['manifest_missing','transcript_missing','transcript_changed','wrong_root'])
def test_transcript_provider_rejection_never_consumes(queued, damage):
    root, _, provider, ref=queued
    path=root/ref['immutable_locator']
    if damage=='manifest_missing': (path.parent/'manifest.json').unlink()
    elif damage=='transcript_missing': path.unlink()
    elif damage=='transcript_changed': path.write_bytes(b'changed')
    else: provider.root=root.parent
    with pytest.raises((ValueError,OSError)):
        consume(queued)
    assert owner(root)['state']=='OWNED'
    assert not (root/'artifacts/runtime/closeout-completions/session-A.json').exists()


@pytest.fixture(scope='module')
def handoff_framework_source(tmp_path_factory):
    import subprocess
    import shutil
    import zipfile
    from tests.test_prepare_closeout_candidate import git
    source=tmp_path_factory.mktemp('handoff-source')
    archive=source.parent/(source.name+'.zip')
    framework=Path(__file__).resolve().parents[1]
    with archive.open('wb') as output:
        subprocess.run(['git','archive','--format=zip','HEAD'],cwd=framework,stdout=output,check=True)
    with zipfile.ZipFile(archive) as z: z.extractall(source)
    for relative in ['governance_tools/closeout_handoff.py',
                     'governance_tools/prepare_closeout_candidate.py',
                     'governance_tools/shared_closeout_ownership.py',
                     'governance_tools/native_closeout_publisher.py',
                     'governance_tools/session_closeout_entry.py']:
        shutil.copyfile(framework/relative,source/relative)
    git(source,'init','--quiet')
    git(source,'add','.')
    git(source,'commit','-qm','disposable handoff fixture snapshot')
    return source


def test_real_registered_submodule_handoff_and_dirty_binding_rejection(tmp_path,handoff_framework_source):
    import os
    import subprocess
    import sys
    from tests.test_prepare_closeout_candidate import git, environment, SUBMODULE
    root=tmp_path/'actual submodule consumer';root.mkdir()
    git(root,'init','--quiet')
    git(root,'-c','protocol.file.allow=always','submodule','add','--quiet',str(handoff_framework_source),SUBMODULE)
    (root/'governance').mkdir()
    (root/'AGENTS.md').write_text('# disposable fixture\n',encoding='utf-8')
    (root/'evidence.txt').write_text('fixture',encoding='utf-8')
    (root/'governance/framework.lock.json').write_text(json.dumps({'adopted_commit':git(root/SUBMODULE,'rev-parse','HEAD')}),encoding='utf-8')
    git(root,'add','.');git(root,'commit','-qm','registered disposable consumer')
    code=r'''
import sys,json,hashlib
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from governance_tools import closeout_handoff as h
from governance_tools.prepare_closeout_candidate import prepare
from runtime_hooks.adapters.codex.session_start import run
root=Path(sys.argv[2]);sid='real-submodule'
run(dict(hook_event_name='SessionStart',source='startup',session_id=sid,cwd=str(root)),root)
prepare(root,Path(sys.argv[1]),sid,dict(task_intent='fixture integration',work_summary='Inspected evidence.txt for disposable consumer integration.',
 tools_used=['read'],artifacts_referenced=['evidence.txt'],open_risks=[],checks_run='NONE',
 not_done='NONE',recommended_memory_update='NO_UPDATE'))
data=(json.dumps(dict(type='session_meta',payload=dict(id=sid)))+'\n'+json.dumps(dict(type='event_msg',
 payload=dict(type='token_count',info=dict(last_token_usage=dict(input_tokens=10,output_tokens=5)))))+'\n').encode()
sha=hashlib.sha256(data).hexdigest();rel=f'artifacts/runtime/handoff-transcript-fixtures/{sid}/{sha}.jsonl'
p=root/rel;p.parent.mkdir(parents=True);p.write_bytes(data)
ref=dict(session_id=sid,immutable_locator=rel,sha256=sha,retention_contract='fixture-retained-transcript',
 retention_version='1.0',readable_after_hook=True,source_kind='fixture')
(p.parent/'manifest.json').write_bytes(h.canonical_bytes(dict(consumer_root=str(root),transcript=ref)))
provider=h.FixtureTranscriptProvider(root)
r=h.publish_request(root,sid,ref,provider)
# Dirty adoption metadata rejects consumption before any attempt/core mutation.
lock=root/'governance/framework.lock.json';before=lock.read_bytes();lock.write_bytes(before+b' ')
try:
 h.consume_exact_request(root,r['request_id'],session_id=sid,provider=provider)
except ValueError: pass
else: raise AssertionError('dirty binding accepted')
assert not (root/f'artifacts/runtime/closeout-requests/{sid}/attempts').exists()
lock.write_bytes(before)
result=h.consume_exact_request(root,r['request_id'],session_id=sid,provider=provider)
assert result['status']=='FINALIZED'
assert result['transcript_ingestion']=='VERIFIED'
assert result['closeout_result']['closeout_status']=='valid'
print('SUBMODULE_CORE_PASS')
'''
    result=subprocess.run([sys.executable,'-B','-c',code,str(root/SUBMODULE),str(root)],cwd=root,
        env=environment(),capture_output=True,text=True,encoding='utf-8',timeout=90)
    assert result.returncode==0,result.stdout+result.stderr
    assert result.stdout.rstrip().endswith('SUBMODULE_CORE_PASS')


@pytest.mark.parametrize('change', ['reason','transcript','framework','envelope'])
def test_duplicate_conflict_never_rewrites_request(queued, monkeypatch, change):
    root, _, provider, ref=queued
    slot=r2._closeout_request_slot(root,'session-A');before=slot.read_bytes()
    kwargs={}
    if change=='reason': kwargs['reason']='different'
    elif change=='transcript': ref={**ref,'sha256':'0'*64}
    elif change=='framework': monkeypatch.setattr(h,'_framework_identity',lambda root:{})
    else:
        path=root/'artifacts/runtime/sessions/session-A/session-envelope.json'
        path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises((ValueError,OSError)):
        h.publish_request(root,'session-A',ref,provider,**kwargs)
    assert slot.read_bytes()==before
    assert owner(root)['state']=='OWNED'


def test_missing_ingestion_blocks_initial_finalization_and_next_owner(queued, monkeypatch):
    root=queued[0]
    publish=h._publish
    def stop_before_final(lease,relative,value,**kwargs):
        if relative.endswith('/finalized.json'): raise OSError('stop')
        return publish(lease,relative,value,**kwargs)
    with monkeypatch.context() as m:
        m.setattr(h,'_publish',stop_before_final)
        with pytest.raises(OSError): consume(queued)
    assert owner(root)['state']=='RELEASED'
    next((final_path(root).parent/'ingestion').glob('*.json')).unlink()
    with pytest.raises(h.HandoffError,match='INGESTION_UNCONFIRMED'): consume(queued)
    with pytest.raises(h.HandoffError): try_next(root)
    assert not final_path(root).exists()


# These payloads exercise the native provider contract, not native hook firing.
from tests.test_native_closeout_publisher import ready


def test_native_request_consumption_and_late_duplicate(ready):
    from governance_tools import native_closeout_publisher as publisher
    root, source, payload = ready
    result = publisher.publish(root, payload, deadline_ms=30000)
    request_id = result['request_id']
    provider = h.NativeTranscriptProvider(root)
    result = h.consume_exact_request(root, request_id, session_id='session-A', provider=provider)
    assert result['status'] == 'FINALIZED'
    assert result['fixture_only'] is False
    assert result['transcript_ingestion'] == 'VERIFIED'
    assert owner(root)['state'] == 'RELEASED'
    try_next(root)
    source.unlink()
    assert publisher.publish(root, payload, deadline_ms=30000)['status'] == 'ALREADY_FINALIZED'
    assert owner(root)['session_id'] == 'session-B'


@pytest.mark.parametrize('change', ['version','publisher','ref_version','authority','path','extra'])
def test_native_mixed_version_and_authority_rejected(ready, change):
    from governance_tools import native_closeout_publisher as publisher
    root, _, payload = ready
    publisher.publish(root, payload, deadline_ms=30000)
    req = h._read(r2._closeout_request_slot(root,'session-A'))
    if change == 'version': req['schema_version']='1.0'
    elif change == 'publisher': req['publication']['publisher_version']='core-v1-fixture'
    elif change == 'ref_version': req['binding']['transcript']['schema_version']='1.1'
    elif change == 'authority': req['binding']['transcript']['completeness']='qualified'
    elif change == 'path': req['binding']['transcript']['immutable_locator']='../outside.jsonl'
    else: req['binding']['transcript']['complete']=True
    req['request_id']=h._sha(h.canonical_bytes(req['binding']))
    with pytest.raises(h.HandoffError): h._validate_request(req,root)


def test_native_ingestion_remains_required(ready, monkeypatch):
    from governance_tools import native_closeout_publisher as publisher
    root, _, payload = ready
    result = publisher.publish(root,payload,deadline_ms=30000)
    monkeypatch.setattr(hook,'_ingest_transcript_for_closeout',lambda *a,**k:None)
    with pytest.raises(h.HandoffError,match='INGESTION_UNCONFIRMED'):
        h.consume_exact_request(root,result['request_id'],session_id='session-A',provider=h.NativeTranscriptProvider(root))
    assert owner(root)['state']=='HOLD'
    assert not final_path(root).exists()


def test_native_publisher_registered_submodule_command(tmp_path, handoff_framework_source, record_property):
    import subprocess
    import sys
    import time
    from tests.test_prepare_closeout_candidate import git, environment, SUBMODULE
    root = tmp_path / 'publisher consumer'
    root.mkdir()
    git(root, 'init', '--quiet')
    git(root, '-c', 'protocol.file.allow=always', 'submodule', 'add', '--quiet',
        str(handoff_framework_source), SUBMODULE)
    (root / 'governance').mkdir()
    (root / 'AGENTS.md').write_text('# disposable\n', encoding='utf-8')
    (root / 'evidence.txt').write_text('fixture', encoding='utf-8')
    (root / 'governance/framework.lock.json').write_text(json.dumps({
        'adopted_commit': git(root / SUBMODULE, 'rev-parse', 'HEAD')}), encoding='utf-8')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'disposable registered publisher fixture')
    setup = r'''
import sys,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from governance_tools.prepare_closeout_candidate import prepare
from runtime_hooks.adapters.codex.session_start import run
root=Path(sys.argv[2]);sid='publisher-session'
run(dict(hook_event_name='SessionStart',source='startup',session_id=sid,cwd=str(root)),root)
prepare(root,Path(sys.argv[1]),sid,dict(task_intent='Publisher fixture',
 work_summary='Inspected evidence.txt for publisher integration.',tools_used=['read'],
 artifacts_referenced=['evidence.txt'],open_risks=[],checks_run='NONE',not_done='NONE',
 recommended_memory_update='NO_UPDATE'))
(root/'source.jsonl').write_text(json.dumps(dict(type='session_meta',payload=dict(id=sid,cwd=str(root))))+'\n',encoding='utf-8')
'''
    result = subprocess.run([sys.executable, '-B', '-c', setup, str(root / SUBMODULE), str(root)],
                            cwd=root, env=environment(), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    payload = dict(hook_event_name='SessionEnd', session_id='publisher-session', cwd=str(root),
                   transcript_path=str(root / 'source.jsonl'), reason='other')
    command = [sys.executable, '-B', str(root / SUBMODULE / 'governance_tools/native_closeout_publisher.py'),
               '--consumer-root', str(root), '--deadline-ms', '30000']
    # Functional qualification only. A measured 3000ms attempt returned
    # UNCONFIRMED; this larger explicit test budget is NOT a hook configuration
    # or SessionEnd timeout qualification. Preserve timing as separate evidence.
    # Real registration validation before any request/artifact write.
    lock = root / 'governance/framework.lock.json'
    original = lock.read_bytes()
    lock.write_bytes(original + b' ')
    bad = subprocess.run(command, input=json.dumps(payload), cwd=root, env=environment(),
                         capture_output=True, text=True, timeout=15)
    assert bad.returncode != 0
    assert not (root / h.NATIVE_AREA).exists()
    lock.write_bytes(original)
    started = time.perf_counter()
    result = subprocess.run(command, input=json.dumps(payload), cwd=root, env=environment(),
                            capture_output=True, text=True, timeout=45)
    wall = time.perf_counter() - started
    record_property('publisher_process_wall_seconds', wall)
    record_property('publisher_process_within_three_seconds', wall < 3)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['status'] == 'REQUESTED'
    req = h._read(r2._closeout_request_slot(root, 'publisher-session'))
    assert req['schema_version'] == '1.1'
    assert owner(root)['state'] == 'OWNED'
    assert not (root / 'artifacts/runtime/closeout-completions/publisher-session.json').exists()
    # This fixture measures startup through exit; it is not a native event.

    # Real Git drift checks, in this disposable clone only. Every mutation is
    # restored before the next qualification; no publisher/core files are edited.
    drift = r'''
import sys,json,subprocess
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from governance_tools import closeout_handoff as h
from governance_tools import shared_closeout_ownership as r2
root=Path(sys.argv[2]);fw=Path(sys.argv[1])
def git(where,*args):
 return subprocess.check_output(['git','-C',str(where),*args],text=True).strip()
def rejected(lease,context):
 try:h._check_framework_drift(lease,context)
 except h.HandoffError: return
 raise AssertionError('drift accepted')
with r2.execution_exclusion(root) as lease:
 for path in [root/'.gitmodules',root/'governance/framework.lock.json',
              fw/'governance_tools/native_closeout_publisher.py']:
  before=path.read_bytes()
  with h._qualified_framework(lease) as context:
   try:
    path.write_bytes(before+b'\n# diagnostic drift\n')
    rejected(lease,context)
   finally:path.write_bytes(before)
 with h._qualified_framework(lease) as context:
  path=fw/'untracked_drift.py'
  try:
   path.write_text('diagnostic=True\n')
   rejected(lease,context)
  finally:path.unlink()
 with h._qualified_framework(lease) as context:
  try:
   git(root,'update-index','--chmod=+x','.gitmodules')
   rejected(lease,context)
  finally:git(root,'update-index','--chmod=-x','.gitmodules')
 with h._qualified_framework(lease) as context:
  old=git(fw,'rev-parse','HEAD')
  try:
   git(fw,'-c','core.hooksPath=NUL','-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
       'commit','--allow-empty','-qm','disposable HEAD drift')
   rejected(lease,context)
  finally:git(fw,'checkout','--quiet','--detach',old)
 with h._qualified_framework(lease) as context:h._check_framework_drift(lease,context)
assert not h._QUALIFIED
print('REAL_DRIFT_CASES_PASS')
'''
    checked = subprocess.run([sys.executable, '-B', '-c', drift, str(root / SUBMODULE), str(root)],
                             cwd=root, env=environment(), capture_output=True, text=True, timeout=60)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert checked.stdout.rstrip().endswith('REAL_DRIFT_CASES_PASS')


def test_deferred_native_consumer_still_fully_qualifies(ready, monkeypatch):
    from governance_tools import native_closeout_publisher as publisher
    root, _, payload = ready
    result = publisher.publish(root, payload, deadline_ms=30000)
    calls = []
    def reject(root):
        calls.append(root)
        raise h.HandoffError('DEFERRED_FULL_VALIDATION')
    monkeypatch.setattr(h, '_framework_identity', reject)
    with pytest.raises(h.HandoffError, match='DEFERRED_FULL_VALIDATION'):
        h.consume_exact_request(root, result['request_id'], session_id='session-A',
                                provider=h.NativeTranscriptProvider(root))
    assert calls == [root]
    assert not (r2._closeout_request_slot(root, 'session-A').parent / 'attempts').exists()


def test_qualified_context_cannot_bypass_fixture_validation(ready):
    root = ready[0]
    with r2.execution_exclusion(root) as lease:
        with h._qualified_framework(lease) as context:
            with pytest.raises(h.HandoffError, match='INVALID_QUALIFIED_CONTEXT'):
                h._publish_request_with_lease(lease, 'session-A', {}, h.FixtureTranscriptProvider(root),
                                              qualified_context=context)



def test_native_publication_rejects_actual_worktree_redirect(tmp_path, handoff_framework_source):
    import subprocess
    import sys
    from tests.test_prepare_closeout_candidate import git, environment, SUBMODULE
    root = tmp_path / 'redirect consumer'
    root.mkdir()
    git(root, 'init', '--quiet')
    git(root, '-c', 'protocol.file.allow=always', 'submodule', 'add', '--quiet',
        str(handoff_framework_source), SUBMODULE)
    (root / 'governance').mkdir()
    (root / 'AGENTS.md').write_text('# disposable\n')
    (root / 'evidence.txt').write_text('fixture')
    (root / 'governance/framework.lock.json').write_text(json.dumps({
        'adopted_commit': git(root / SUBMODULE, 'rev-parse', 'HEAD')}))
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'disposable redirect regression')
    other = tmp_path / 'same HEAD clean worktree'
    git(root, 'clone', '--quiet', str(handoff_framework_source), str(other))
    code = r"""
import json,sys,subprocess
from pathlib import Path
fw,root,other=map(Path,sys.argv[1:]);sys.path.insert(0,str(fw))
from governance_tools import native_closeout_publisher as p, closeout_handoff as h, shared_closeout_ownership as r2
from governance_tools.prepare_closeout_candidate import prepare
from runtime_hooks.adapters.codex.session_start import run
sid='redirect-regression'
run(dict(hook_event_name='SessionStart',source='startup',session_id=sid,cwd=str(root)),root)
prepare(root,fw,sid,dict(task_intent='Redirect regression',work_summary='Verify actual worktree binding.',tools_used=['read'],artifacts_referenced=['evidence.txt'],open_risks=[],checks_run='NONE',not_done='NONE',recommended_memory_update='NO_UPDATE'))
source=root/'source.jsonl'
source.write_text(json.dumps(dict(type='session_meta',payload=dict(id=sid,cwd=str(root))))+'\n')
original=p._capture
calls=[]
def redirected(*args):
 ref=original(*args)
 subprocess.run(['git','-C',str(fw),'config','core.worktree',str(other)],check=True)
 path=fw/'governance_tools/native_closeout_publisher.py'
 path.write_bytes(path.read_bytes()+b'\n# source changed after qualification\n')
 calls.append(True)
 return ref
p._capture=redirected
try:
 p.publish(root,dict(hook_event_name='SessionEnd',session_id=sid,cwd=str(root),transcript_path=str(source),reason='other'),deadline_ms=30000)
except h.HandoffError as exc:
 assert str(exc)=='FRAMEWORK_WORKTREE_BINDING_DRIFT',str(exc)
else:raise AssertionError('redirected worktree allowed request publication')
assert calls==[True]
assert not r2._closeout_request_slot(root,sid).exists()
assert list((root/h.NATIVE_AREA).glob('*/refs/*.json'))
assert not h._QUALIFIED
print('REDIRECT_REJECTED_BEFORE_REQUEST')
"""
    result = subprocess.run([sys.executable, '-B', '-c', code, str(root / SUBMODULE),
                             str(root), str(other)], cwd=root, env=environment(),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.rstrip().endswith('REDIRECT_REJECTED_BEFORE_REQUEST')



def _tail_crash(queued, monkeypatch):
    def crash(*args, **kwargs):
        raise OSError('tail before receipt publication')
    with monkeypatch.context() as m:
        m.setattr(r2, 'publish_receipt', crash)
        with pytest.raises(OSError, match='tail before receipt'):
            consume(queued)
    root = queued[0]
    directory = r2._closeout_request_slot(root, 'session-A').parent
    paths = list((directory / 'receipt-material').glob('*.json'))
    assert len(paths) == 1
    assert owner(root)['state'] == 'HOLD'
    return paths[0], h._read(paths[0])


def test_tail_checkpoint_recovery_only_publishes_exact_receipt(queued, monkeypatch):
    from governance_tools import session_closeout_entry as entry
    from runtime_hooks.core import session_end as core
    root = queued[0]
    checkpoint, material = _tail_crash(queued, monkeypatch)
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    calls = []
    def forbidden(*a, **k):
        calls.append('forbidden')
        pytest.fail('tail recovery replayed an effect or rebuilt receipt')
    for module, name in [(entry, 'run'), (entry, '_build_closeout_receipt'),
                         (entry, '_append_trigger_evidence'), (hook, '_ingest_transcript_for_closeout'),
                         (core, 'promote_candidate'), (core, '_append_daily_memory_entry')]:
        monkeypatch.setattr(module, name, forbidden)
    assert consume(queued)['status'] == 'FINALIZED'
    assert calls == []
    assert (root / material['receipt_relative_path']).read_bytes() == r2._bytes(material['receipt'])
    for path, data in before.items():
        if path == root / r2.AREA / 'owner.json':
            continue
        assert path.read_bytes() == data, str(path)
    assert owner(root)['state'] == 'RELEASED'
    assert try_next(root)['generation'] == 2
    # A duplicate must not depend on B's new text/owner, nor rebuild material.
    monkeypatch.setattr(h, '_receipt_material_record', forbidden)
    assert consume(queued)['status'] == 'ALREADY_FINALIZED'


@pytest.mark.parametrize('existing_digest_hold', [False, True])
def test_tail_reconcile_digest_mismatch_recovers_after_restore(queued, monkeypatch, existing_digest_hold):
    root = queued[0]
    checkpoint, material = _tail_crash(queued, monkeypatch)
    canonical = root / 'artifacts/runtime/closeouts/session-A.json'
    receipt = root / material['receipt_relative_path']
    release = root / r2.AREA / 'releases/1.json'
    owner_path = root / r2.AREA / 'owner.json'
    if existing_digest_hold:
        with r2.execution_exclusion(root) as lease:
            r2._publish(lease, r2.AREA + '/owner.json',
                        dict(owner(root), hold_reason='canonical_closeout_digest_mismatch'), replace=True)
    original_owner = owner_path.read_bytes()
    original = canonical.read_bytes()
    original_checkpoint = checkpoint.read_bytes()
    changed = original + b'\n'
    canonical.write_bytes(changed)

    def reconcile():
        return r2.reconcile_release(root, 'session-A', material['generation'], material['receipt_identity'])

    with pytest.raises(r2.OwnershipError):
        reconcile()
    assert owner_path.read_bytes() == original_owner
    assert not receipt.exists()
    assert not release.exists()
    with pytest.raises((h.HandoffError, r2.OwnershipError), match='MISMATCH|digest_mismatch'):
        consume(queued)
    assert owner_path.read_bytes() == original_owner
    assert checkpoint.read_bytes() == original_checkpoint
    assert canonical.read_bytes() == changed
    assert not receipt.exists()
    assert not release.exists()
    assert not final_path(root).exists()

    canonical.write_bytes(original)
    assert consume(queued)['status'] == 'FINALIZED'
    assert reconcile()['status'] == 'ALREADY_RELEASED'
    assert receipt.read_bytes() == r2._bytes(material['receipt'])
    assert checkpoint.read_bytes() == original_checkpoint
    assert canonical.read_bytes() == original
    assert owner(root)['state'] == 'RELEASED'
    assert release.is_file()


@pytest.mark.parametrize('damage', ['missing', 'partial', 'extra', 'request_sha256',
    'attempt_sha256', 'generation', 'ingestion_sha256', 'receipt_identity',
    'text_digest', 'receipt_sha256', 'artifact_proofs', 'daily_claim_proof'])
def test_tail_checkpoint_damage_keeps_hold_and_blocks_B(queued, monkeypatch, damage):
    root = queued[0]
    path, material = _tail_crash(queued, monkeypatch)
    if damage == 'missing':
        path.unlink()
    elif damage == 'partial':
        path.write_bytes(b'{')
    else:
        if damage == 'generation':
            material[damage] += 1
        elif damage in {'artifact_proofs', 'daily_claim_proof'}:
            material[damage] = {}
        else:
            material[damage] = 'conflict'
        path.write_bytes(h.canonical_bytes(material))
    before = (root / r2.AREA / 'owner.json').read_bytes()
    with pytest.raises((ValueError, OSError)):
        consume(queued)
    assert (root / r2.AREA / 'owner.json').read_bytes() == before
    assert not (root / r2._receipt_relative(owner(root))).exists()
    with pytest.raises(ValueError):
        try_next(root)
    assert not final_path(root).exists()


@pytest.mark.parametrize('change', ['append', 'alter', 'remove', 'duplicate'])
def test_tail_daily_claim_is_record_scoped(queued, monkeypatch, change):
    root = queued[0]
    _, material = _tail_crash(queued, monkeypatch)
    proof = material['daily_claim_proof']
    assert proof is not None
    path = root / proof['relative_path']
    data = path.read_bytes()
    if change == 'append':
        path.write_bytes(data + b'\n- memory_type: session-derived\n  what_changed: unrelated\n')
        assert consume(queued)['status'] == 'FINALIZED'
    else:
        if change == 'alter':
            path.write_bytes(data.replace(b'  session_id:', b'  extra_field: changed\n  session_id:', 1))
        elif change == 'remove':
            path.write_bytes(b'# record removed\n')
        else:
            path.write_bytes(data + b'\n' + data)
        with pytest.raises((ValueError, OSError)):
            consume(queued)
        assert owner(root)['state'] == 'HOLD'


def test_tail_checkpoint_publication_failure_does_not_publish_receipt(queued, monkeypatch):
    original = h._publish
    def fail(lease, relative, value, **kw):
        if '/receipt-material/' in relative:
            raise OSError('checkpoint failure')
        return original(lease, relative, value, **kw)
    with monkeypatch.context() as m:
        m.setattr(h, '_publish', fail)
        with pytest.raises(OSError, match='checkpoint failure'):
            consume(queued)
    root = queued[0]
    assert not (root / r2._receipt_relative(owner(root))).exists()
    with pytest.raises(h.HandoffError, match='core replay forbidden'):
        consume(queued)
    assert owner(root)['state'] == 'HOLD'


def test_tail_conflicting_existing_receipt_rejected(queued, monkeypatch):
    root = queued[0]
    _, material = _tail_crash(queued, monkeypatch)
    receipt = dict(material['receipt'], timestamp='2000-01-01T00:00:00Z')
    path = root / material['receipt_relative_path']
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(r2._bytes(receipt))
    with pytest.raises(h.HandoffError, match='CONFLICT'):
        consume(queued)
    assert owner(root)['state'] == 'HOLD'



@pytest.mark.parametrize('legacy', [False, True])
def test_tail_existing_exact_receipt_recovery_compatibility(queued, monkeypatch, legacy):
    root = queued[0]
    path, material = _tail_crash(queued, monkeypatch)
    receipt = root / material['receipt_relative_path']
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_bytes(r2._bytes(material['receipt']))
    if legacy:
        path.unlink()  # Delivered pre-checkpoint attempts have no material file.
    from governance_tools import session_closeout_entry as entry
    monkeypatch.setattr(entry, 'run', lambda *a, **k: pytest.fail('replay'))
    assert consume(queued)['status'] == 'FINALIZED'
    assert receipt.read_bytes() == r2._bytes(material['receipt'])
