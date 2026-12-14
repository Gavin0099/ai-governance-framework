import json
import subprocess
import sys

import pytest

from tests.test_shared_tool_hook import run


def route(*args):
    result = subprocess.run([sys.executable, "-m", "governance_tools.controlled_codex_route", "--platform", "codex", *args], capture_output=True, text=True)
    return result, json.loads(result.stdout)


@pytest.mark.parametrize("tier,profile,effort", [("T1", "gpt-6-luna", "low"), ("T2", "gpt-6.1-terra", "medium"), ("T3", "gpt-6.2-sol", "xhigh")])
def test_routes(tier, profile, effort):
    result, output = route("--tier", tier, "--dry-run")
    assert result.returncode == 0
    assert output["cli_args"] == ["exec", "-m", profile, "-c", f'model_reasoning_effort="{effort}"']
    assert output["receipt"]["execution_authority"] is False
    assert output["receipt"]["decision_id"] and output["receipt"]["queried_at"]


def test_fallback_and_hold():
    result, output = route("--tier", "T3", "--requested-profile", "gpt-6.3-astra")
    assert result.returncode == 0 and output["router"]["decision"] == "FALLBACK"
    assert output["receipt"]["effective_profile"] == "gpt-6.2-sol"
    result, output = route("--tier", "T3", "--requested-profile", "gpt-6.3-astra", "--strict-profile")
    assert result.returncode != 0 and output["router"]["decision"] == "HOLD"
    assert "cli_args" not in output


def test_direct_calls_denied_even_with_receipt():
    _, output = route("--tier", "T2")
    for command in ("codex exec -m gpt-6.3-astra test", "codex exec -m gpt-6.1-terra --receipt " + json.dumps(output["receipt"])):
        answer = run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": command}})
        assert answer["decision"] == "deny" and "not execution authorization" in answer["reason"]


def test_python_is_opaque():
    answer = run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": "python script.py"}})
    assert answer == {"decision": "allow"}


@pytest.mark.parametrize("command", [
    "cmd /c codex exec test",
    "powershell -Command codex exec test",
    "bash -c 'codex exec test'",
    "env ROUTED=1 codex exec test",
    r"C:\tools\codex.exe exec test",
])
def test_literal_shell_wrappers_are_denied(command):
    answer = run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": command}})
    assert answer["decision"] == "deny"


@pytest.mark.parametrize("command", [
    'bash -c "codex exec test"',
    'sh -lc "codex exec test"',
    'cmd /c "codex exec test"',
    'powershell -Command "codex exec test"',
    '& codex.exe exec test',
])
def test_visible_nested_commands_are_denied(command):
    answer = run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": command}})
    assert answer["decision"] == "deny"


@pytest.mark.parametrize("command", [
    'echo "codex exec -m gpt-6.3-astra"',
    'env echo -S "codex exec test"',
    'env echo --split-string="codex exec test"',
    'git commit -m "block codex exec"',
    'rg "codex exec"',
    'bash -c \'echo "codex exec"\'',
])
def test_quoted_text_is_not_a_command(command):
    answer = run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": command}})
    assert answer == {"decision": "allow"}


@pytest.mark.parametrize("command", [
    'echo "a; codex exec"', 'echo "env codex exec"',
    'git commit -m "foo; env codex exec"', 'echo ";" codex exec',
    'echo env codex exec', "echo '$(codex exec test)'",
    r'echo "\$(codex exec test)"',
    r'echo foo\; codex exec test',
    "echo '`codex exec test`'",
])
def test_argument_text_does_not_create_command_boundary(command):
    assert run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": command}}) == {"decision": "allow"}


@pytest.mark.parametrize("command", [
    'echo ok\ncodex exec test', '(codex exec test)',
    'echo $(codex exec test)', 'echo "$(codex exec test)"',
    '{ codex exec test; }',
    '(echo ok); codex exec test',
    r'echo \"; codex exec test',
    'cmd /c "codex exec test" & echo done',
    'powershell -Command "codex exec test"; echo done',
    'cmd /c codex exec test & echo done',
    "env bash -c 'codex exec test'",
    "FOO=1 bash -c 'codex exec test'",
    "command bash -c 'codex exec test'",
    'exec codex exec test',
    "bash -c 'exec codex exec test'",
    'if true; then codex exec test; fi',
    'echo "$(if codex exec test; then echo ok; fi)"',
    'if codex exec test; then echo ok; fi',
    'echo $(while codex exec test; do break; done)',
    'echo $(if ! codex exec test; then echo ok; fi)',
    '( ! codex exec test )',
    '{ ! codex exec test; }',
    'echo ok\n! codex exec test',
    'echo $(env -i codex exec test)',
    'echo $(env -- codex exec test)',
    'env -- codex exec test',
    'env -i -- codex exec test',
    'command -- codex exec test',
    'echo $(env -i -- codex exec test)',
    'echo $(env --ignore-environment -- codex exec test)',
    'env -u FOO codex exec test',
    "env -u FOO bash -c 'codex exec test'",
    'env --unset FOO -i -- codex exec test',
    'env --unset=FOO --chdir /tmp BAR=1 codex exec test',
    'command -p -- codex exec test',
    'env -S "codex exec test"',
    'env -S codex exec test',
    'env -S"codex exec test"',
    'env -Scodex exec test',
    'env --split-string="codex exec test"',
    'env --split-string=codex exec test',
    'echo $(echo `codex exec test`)',
])
def test_visible_grouped_or_newline_commands_are_denied(command):
    assert run("antigravity", "pre_tool_use", {"toolName": "run_command", "toolArgs": {"command": command}})["decision"] == "deny"
