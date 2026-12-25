"""Focused cases for patch inspection and shell tokenization in the role guards."""
import pytest

from governance_tools import pr_release_steps, work_order


@pytest.mark.parametrize(("command", "blocked"), [
    ("cat<<EOF\n; gh pr merge 1\nEOF", False),
    ("cat<<-EOF\n\tgh pr merge 1\n\tEOF\n/path/gh.exe pr ready 1", True),
    ('VAR="x y" /path/gh.exe pr merge 1', True),
    ("cat <<\\EOF\ngh pr merge 1\nEOF", False),
    ('Write-Output @"\nsaid "hello"\ngh pr merge 1\n"@', False),
])
def test_command_positions_and_attached_heredocs(command, blocked):
    assert pr_release_steps._direct_write(command) is blocked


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
