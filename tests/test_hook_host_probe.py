import json
import os
from pathlib import Path
import subprocess

import pytest

from governance_tools import hook_host_probe as probe


def test_codex_non_path_extension_prefers_highest_version_without_disclosing_path(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(probe.shutil, 'which', lambda _: None)
    monkeypatch.delenv('CODEX_BINARY', raising=False)
    name = 'codex.exe' if os.name == 'nt' else 'codex'
    for version in ('0.9.0', '0.12.0', 'not-a-version'):
        binary = tmp_path / f'.vscode/extensions/openai.chatgpt-{version}/bin/host' / name
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'fixture')
        binary.chmod(0o755)
    expected = tmp_path / f'.vscode/extensions/openai.chatgpt-0.12.0/bin/host/{name}'
    assert probe._binary('codex') == str(expected)
    monkeypatch.setattr(probe, '_run', lambda *args, **kwargs: 'codex 0.180.0')
    assert probe.probe_host('codex') == {'source': name, 'version': '0.180.0', 'events': None}


def test_binary_checks_standard_location_after_path_and_preserves_override(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.delenv('CODEX_BINARY', raising=False)
    monkeypatch.setenv('APPDATA', str(tmp_path))
    binary = tmp_path / ('npm/codex.cmd' if os.name == 'nt' else '.local/bin/codex')
    monkeypatch.setattr(probe.shutil, 'which', lambda name: name if name == str(binary) else None)
    assert probe._binary('codex') == str(binary)
    monkeypatch.setenv('CODEX_BINARY', 'explicit-missing')
    assert probe._binary('codex') is None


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
