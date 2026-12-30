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
    assert next(probe._binary_candidates('codex')) == (str(expected), 'vscode_extension')
    monkeypatch.setattr(probe, '_run', lambda *args, **kwargs: 'codex 0.180.0')
    result = probe.probe_host('codex')
    assert (result['source'], result['version'], result['events']) == (name, '0.180.0', None)
    assert result['entrypoints'] == [
        {'id': 'openai.chatgpt-0.12.0:1', 'source': name, 'source_kind': 'vscode_extension',
         'version': '0.180.0', 'executed': True},
        {'id': 'openai.chatgpt-0.9.0:2', 'source': name, 'source_kind': 'vscode_extension',
         'version': '0.9.0', 'executed': False},
    ]


def test_binary_checks_standard_location_after_path_and_preserves_override(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.delenv('CODEX_BINARY', raising=False)
    monkeypatch.setenv('APPDATA', str(tmp_path))
    binary = tmp_path / ('npm/codex.cmd' if os.name == 'nt' else '.local/bin/codex')
    monkeypatch.setattr(probe.shutil, 'which', lambda name: name if name == str(binary) else None)
    assert next(probe._binary_candidates('codex')) == (str(binary), 'known_dir')
    monkeypatch.setenv('CODEX_BINARY', 'explicit-missing')
    monkeypatch.setattr(probe, '_run', lambda *args, **kwargs: pytest.fail('missing override must not fall back'))
    assert probe.probe_host('codex') == {
        'source': None, 'version': None, 'events': None,
        'entrypoints': [{'id': 'known_dir:1', 'source': binary.name, 'source_kind': 'known_dir',
                         'version': None, 'executed': False}],
    }


@pytest.mark.parametrize('platform,layout,cli_version,extension_version', [
    ('claude', 'anthropic.claude-code-{version}/resources/native-binary', '2.1.201', '2.1.55'),
    ('codex', 'openai.chatgpt-{version}/bin/host', '0.180.0', '0.171.0'),
])
def test_only_primary_path_binary_runs_with_secondary_path_and_extension(
        tmp_path, monkeypatch, platform, layout, cli_version, extension_version):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.delenv(platform.upper() + '_BINARY', raising=False)
    name = platform + ('.exe' if os.name == 'nt' else '')
    known_directory = 'npm' if os.name == 'nt' else '.local/bin'
    monkeypatch.setenv('APPDATA', str(tmp_path))
    cli = tmp_path / known_directory / name
    secondary_cli = tmp_path / 'another-path-directory' / name
    monkeypatch.setattr(probe.os, 'get_exec_path', lambda: [str(secondary_cli.parent)])
    extension = tmp_path / '.vscode/extensions' / layout.format(version=extension_version) / name
    extension.parent.mkdir(parents=True)
    extension.write_bytes(b'fixture')
    extension.chmod(0o755)
    # PATH and the standard directory find the same CLI, which appears once.
    binaries = {name: str(cli), str(cli): str(cli), str(secondary_cli): str(secondary_cli)}
    monkeypatch.setattr(probe.shutil, 'which', binaries.get)
    calls = []

    def run(binary, *args, cwd):
        calls.append((binary, args))
        return cli_version

    monkeypatch.setattr(probe, '_run', run)

    assert probe.probe_host(platform) == {
        'source': name, 'version': cli_version, 'events': None,
        'entrypoints': [
            {'id': 'path:1', 'source': name, 'source_kind': 'path', 'version': cli_version, 'executed': True},
            {'id': 'path:2', 'source': name, 'source_kind': 'path', 'version': None, 'executed': False},
            {'id': f'{extension.parents[2].name}:3', 'source': name, 'source_kind': 'vscode_extension',
             'version': extension_version, 'executed': False},
        ],
    }
    assert calls == [(str(cli), ('--version',))]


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
    monkeypatch.setattr(probe, '_binary_candidates', lambda platform: iter([('codex', 'path')]))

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
        'entrypoints': [{'id': 'path:1', 'source': 'codex', 'source_kind': 'path',
                         'version': '0.171.0-alpha.13', 'executed': True}],
    }


def test_a_schema_timeout_keeps_the_version_but_no_capability_claim(monkeypatch):
    monkeypatch.setattr(probe, '_binary_candidates', lambda platform: iter([('codex', 'path')]))

    def run(binary, *args, cwd):
        if args == ('--version',):
            return 'codex-cli 0.171.0\n'
        raise subprocess.TimeoutExpired([binary, *args], 3)

    monkeypatch.setattr(probe, '_run', run)
    assert probe.probe_host('codex', native_events=True) == {
        'source': 'codex', 'version': '0.171.0', 'events': None,
        'entrypoints': [{'id': 'path:1', 'source': 'codex', 'source_kind': 'path',
                         'version': '0.171.0', 'executed': True}],
    }
