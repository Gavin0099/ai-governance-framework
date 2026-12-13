import json
from pathlib import Path
import subprocess

import pytest

from governance_tools import hook_host_probe as probe


@pytest.mark.parametrize(('version', 'expected'), [
    ('Claude Code 2.1.76', 'SUPPORTED'),
    ('v2.1.76+build.1', 'SUPPORTED'),
    ('2.1.75', 'UNSUPPORTED'),
    ('2.1.76-rc.1', 'UNSUPPORTED'),
    ('2.2.0-alpha.13', 'PRERELEASE_UNVERIFIED'),
    ('2.1.76.0', 'UNKNOWN'),
    ('unknown', 'UNKNOWN'),
])
def test_published_floor_requires_a_stable_release(version, expected):
    assert probe.release_support(version, (2, 1, 76)) == expected


def test_codex_preview_reports_only_names_in_its_local_schema(monkeypatch):
    monkeypatch.setattr(probe, '_binary', lambda platform: 'codex')

    def run(binary, *args, cwd):
        if args == ('--version',):
            return 'codex-cli 0.171.0-alpha.13\n'
        assert args == ('app-server', 'generate-json-schema', '--experimental', '--out', cwd)
        schema = Path(cwd) / 'v2/HooksListResponse.json'
        schema.parent.mkdir()
        schema.write_text(json.dumps({'definitions': {'HookEventName': {'enum': ['preToolUse', 'interrupt']}}}),
                          encoding='utf-8')
        return ''

    monkeypatch.setattr(probe, '_run', run)
    assert probe.probe_host('codex', native_events=True) == {
        'source': 'codex', 'version': '0.171.0-alpha.13', 'events': {'PreToolUse', 'Interrupt'},
    }


def test_a_schema_timeout_keeps_the_version_but_no_capability_claim(monkeypatch):
    monkeypatch.setattr(probe, '_binary', lambda platform: 'codex')

    def run(binary, *args, cwd):
        if args == ('--version',):
            return 'codex-cli 0.171.0\n'
        raise subprocess.TimeoutExpired([binary, *args], 3)

    monkeypatch.setattr(probe, '_run', run)
    assert probe.probe_host('codex', native_events=True) == {
        'source': 'codex', 'version': '0.171.0', 'events': None,
    }
