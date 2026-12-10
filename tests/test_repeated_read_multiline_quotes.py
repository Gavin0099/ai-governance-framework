"""O300-S2 spec: multi-line quoted strings must not become fake file reads.

Observed (2026-12-10, T0 run of repeated_read_report on the Batch 1 controller
transcript, 2,318 model calls): the top of the report listed "python", "utf8"
and "git" as repeatedly read files. Cause: _shell_lines splits a Bash command
into physical lines before tokenizing, so a quoted argument spanning lines
(``python -X utf8 -c "<newline>import json ...<newline>"``) leaves the first
line with an unbalanced quote; shlex raises, and the whitespace-split fallback
turns ``head -c 600 workspace.yaml; echo; python -X utf8 -c`` into one segment
whose operands are all counted as reads by ``head``.

Specified behaviour
    * A physical line that ends inside an open single or double quote continues
      onto the following lines until that quote closes; the joined text is one
      logical shell line. Text inside the quoted span is never scanned as
      commands, redirections or heredoc starts.
    * A logical line that still cannot be tokenized (quote never closes, or
      shlex fails) yields no events. Never fall back to a whitespace split.
    * Everything else is unchanged (heredoc bodies, segment splitting,
      redirections, the existing per-command rules).
"""
from __future__ import annotations

from governance_tools.repeated_read_report import _bash_events
from tests.test_repeated_read_report import _bash, _run

OBSERVED = (
    'cd /c/Users/x/session && ls -la && head -c 600 workspace.yaml; echo; python -X utf8 -c "\n'
    "import json,collections\n"
    "ev=[json.loads(l) for l in open('events.jsonl',encoding='utf-8') if l.strip()]\n"
    "print('last',ev[-1]['timestamp'])\n"
    '"; date -u'
)


def _reads(command):
    return [value for kind, value in _bash_events(command) if kind == "read"]


def test_observed_command_reads_only_the_real_file():
    assert _reads(OBSERVED) == ["workspace.yaml"]


def test_observed_command_in_a_transcript_has_no_fake_paths(tmp_path):
    result = _run(tmp_path, [_bash(OBSERVED), _bash(OBSERVED)])
    assert set(result["paths"]) == {"workspace.yaml"}
    for fake in ("python", "utf8", "-c", "echo;", "workspace.yaml;"):
        assert fake not in result["paths"]


def test_command_after_a_closed_multiline_quote_is_still_parsed():
    command = 'python -c "\nprint(1)\n"; cat after.txt'
    assert _reads(command) == ["after.txt"]


def test_quoted_body_lines_are_not_commands():
    command = "python -c '\ncat secret.txt\nhead -n 3 other.txt\n'"
    assert _reads(command) == []


def test_heredoc_marker_inside_a_multiline_quote_is_not_a_heredoc():
    command = 'python -c "\nx = 1 << 2\n"\ncat real.txt'
    assert _reads(command) == ["real.txt"]


def test_unclosed_quote_yields_no_guessed_reads():
    assert _reads('head -c 10 a.txt; python -c "\nprint(1)\n') == []


def test_single_line_commands_are_unchanged():
    assert _reads("cat a.txt b.txt") == ["a.txt", "b.txt"]
    assert _reads('cat "with space.txt"') == ["with space.txt"]
    assert _reads("head -n 5 x.py | grep foo") == ["x.py"]


# Codex review P1 (run 1): inside double quotes a backslash escapes the quote, so an
# escaped quote does not close the argument and the next lines are still quoted.
def test_escaped_double_quote_keeps_the_argument_open():
    assert _reads('echo "foo \\"\ncat secret.txt\n"') == []
    assert _reads('echo "a \\" b"\ncat real.txt') == ["real.txt"]


def test_backslash_is_literal_inside_single_quotes():
    assert _reads("echo 'C:\\path\\'\ncat real.txt") == ["real.txt"]


# Independent review P2: quotes inside an unquoted shell comment do not open a span; a
# word starting with "#" outside quotes ends the scanned part of that physical line.
def test_apostrophe_in_a_comment_line_does_not_swallow_later_reads():
    assert _reads("cat a.txt\n# don't touch\ncat b.txt\ncat c.txt") == ["a.txt", "b.txt", "c.txt"]


def test_apostrophe_in_a_trailing_comment_does_not_swallow_later_reads():
    assert _reads("cat a.txt\ncat b.txt # it's\ncat c.txt") == ["a.txt", "b.txt", "c.txt"]


def test_hash_inside_a_word_or_quote_is_not_a_comment():
    assert _reads('cat a#b.txt; python -c "\n# not a comment, it\'s code\n"; cat c.txt') == ["a#b.txt", "c.txt"]
