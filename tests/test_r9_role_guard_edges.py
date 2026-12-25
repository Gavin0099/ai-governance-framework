"""Focused cases for patch inspection and shell tokenization in the role guards."""
import pytest

from governance_tools import pr_release_steps, work_order


@pytest.mark.parametrize(("shell", "command", "blocked"), [
    ("Bash", "cat<<EOF\n; gh pr merge 1\nEOF", False),
    ("Bash", "cat<<-EOF\n\tgh pr merge 1\n\tEOF\n/path/gh.exe pr ready 1", True),
    ("Bash", 'VAR="x y" /path/gh.exe pr merge 1', True),
    ("Bash", "cat <<\\EOF\ngh pr merge 1\nEOF", False),
    ("PowerShell", 'Write-Output @"\nsaid "hello"\ngh pr merge 1\n"@', False),
])
def test_command_positions_and_attached_heredocs(shell, command, blocked):
    assert pr_release_steps._direct_write(command, shell) is blocked


@pytest.mark.parametrize(("command", "blocked"), [
    ("env - A=b gh pr merge 1", True),
    ("timeout -s TERM --foreground --preserve-status --kill-after=5s 2m gh pr merge 1", True),
    ("timeout --signal=INT 0.5s gh pr ready 1", True),
    ("timeout -s TERM --preserve-status 2m gh pr view 1", False),
])
def test_wrapper_options(command, blocked):
    assert pr_release_steps._direct_write(command, "Bash") is blocked


@pytest.mark.parametrize("shell", ["Bash", "PowerShell"])
@pytest.mark.parametrize(("command", "blocked"), [
    ('echo "unfinished', False),
    ('echo "gh pr view 1', False),
    ('echo "gh pr --repo o/r ready 1', True),
    ('echo "gh.exe api repos/o/r/pulls/1/merge', True),
])
def test_unparseable_command_falls_back_to_pr_write_text(shell, command, blocked):
    assert pr_release_steps._direct_write(command, shell) is blocked


def test_inspection_refuses_forged_file_headers():
    patch = ("diff --git a/web.js b/web.js\n--- a/web.js\n+++ b/other.js\n"
             "@@ -1 +1 @@\n-old\n+new\n")
    order = {"task_id": "web", "allowed_paths": ["web.js"], "shared_paths": {}}
    proposal = {"task_id": "web", "patch": patch, "additions": [], "platform_effects": []}
    with pytest.raises(ValueError, match="file headers"):
        work_order.inspect_patch(order, proposal)


def test_inspection_numbers_removals_across_hunks():
    patch = ("diff --git a/web.js b/web.js\n--- a/web.js\n+++ b/web.js\n"
             "@@ -1,3 +1,2 @@\n-old\n-also old\n+replacement\n \n"
             "@@ -10 +7,0 @@\n-last old\n")
    order = {"task_id": "web", "allowed_paths": ["web.js"], "shared_paths": {}}
    proposal = {"task_id": "web", "patch": patch, "additions": [], "platform_effects": []}
    assert work_order.inspect_patch(order, proposal)["removals"] == [
        {"id": "web.js#1", "path": "web.js", "lines": ["old", "also old"]},
        {"id": "web.js#2", "path": "web.js", "lines": ["last old"]},
    ]
