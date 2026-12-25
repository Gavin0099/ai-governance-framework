"""An independent reviewer must be unable to write outside its scratch directory.

Observed 2026-12-24: a reviewer told not to write into a product copy did so
through a shared node_modules link. The prompt was the only control.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "governance_tools/review_sandbox.py"
AGENT = ROOT / ".claude/agents/independent-reviewer.md"
RUN = f'python "{TOOL.as_posix()}" run --repo "E:/x y" -- '


@pytest.fixture
def isolated_codex_home(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


@pytest.fixture
def review_scope(tmp_path):
    framework = tmp_path / "framework"
    tool = framework / "governance_tools" / TOOL.name
    tool.parent.mkdir(parents=True)
    shutil.copy2(TOOL, tool)
    root = tmp_path / "x y"
    root.mkdir()
    allowed = [
        ["git", "log", "-1"], ["git", "log"], ["npx", "vitest", "run", "src/a b.test.ts"],
        ["python", "-c", "import os; print(1 > 0 | 2)"],
        ["python", "-c", "x = 1\nprint(x)"], ["node", "-e", "console.log(1 && 2)"],
    ]
    proc = subprocess.run([sys.executable, "-B", str(tool), "scope", "--root", str(root),
                           "--allow-command", *(json.dumps(cmd) for cmd in allowed)],
                          cwd=framework, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return tool, root


def guard(review_scope, command, tool="Bash", raw=None):
    script, root = review_scope
    command = command.replace(TOOL.as_posix(), script.as_posix()).replace("E:/x y", root.as_posix())
    body = raw if raw is not None else json.dumps(
        {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}).encode()
    return subprocess.run([sys.executable, "-B", str(script), "guard"], input=body, cwd=script.parents[1],
                          capture_output=True, timeout=60)


@pytest.mark.parametrize("command", [
    RUN + "git log -1",
    RUN + "npx vitest run 'src/a b.test.ts'",
    RUN + "python -c 'import os; print(1 > 0 | 2)'",
    RUN + "python -c 'x = 1\nprint(x)'",
    RUN + 'node -e "console.log(1 && 2)"',
])
def test_guard_allows_one_sandboxed_command(review_scope, command):
    proc = guard(review_scope, command)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("command", [
    "git status", "echo x > file", "", "   ",
    f'python "{TOOL.as_posix()}" guard',
    RUN + "git log; rm -rf x", RUN + "git log && touch x", RUN + "git log & touch x",
    RUN + "git log | tee x", RUN + "git log > x", RUN + "git log 2>x", RUN + "cat < x",
    RUN + "git log\ntouch x", RUN + "git log\r\ntouch x",
    RUN + "echo $(touch x)", RUN + 'echo "$(touch x)"', RUN + "echo `touch x`", RUN + 'echo "`touch x`"',
    RUN + "cat <(touch x)", RUN + "echo $'\\'' ; touch x '", RUN + "echo 'unterminated",
    RUN + "echo a #'\ntouch x #'",
    "PATH=/evil " + RUN + "git log",
    "bash -c '" + RUN.replace("'", "") + "git log'",
    'python "/tmp/governance_tools/review_sandbox.py" run --repo x -- git log',
    # Bash resolves a relative path in its own directory, which may be another checkout.
    'python governance_tools/review_sandbox.py run --repo x -- git log',
    'python ./governance_tools/review_sandbox.py run --repo x -- git log',
    "python -c 1 " + RUN + "git log",
    f'python "{TOOL.as_posix()}" run --repo x --scratch E:/product -- git log',
])
def test_guard_blocks_everything_else(review_scope, command):
    proc = guard(review_scope, command)
    assert proc.returncode == 2, (command, proc.stdout, proc.stderr)  # 2 is the only blocking exit code
    assert proc.stderr.strip()
    assert b"Repository and command must match the review scope" not in proc.stderr


@pytest.mark.parametrize("raw", [b"", b"[]", b"{", b"\xff\xfe", b'{"tool_name":"Bash"}',
                                 b'{"tool_name":"Bash","tool_input":{"command":7}}'])
def test_guard_blocks_malformed_input(review_scope, raw):
    assert guard(review_scope, "", raw=raw).returncode == 2


@pytest.mark.parametrize("tool", ["PowerShell", "Write", "Edit"])
def test_guard_blocks_other_tools(review_scope, tool):
    assert guard(review_scope, RUN + "git log", tool=tool).returncode == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Store install")
def test_store_installed_codex_is_found_without_path(tmp_path, monkeypatch):
    # The Store app is not on PATH, so a reviewer would otherwise always be refused.
    sys.path.insert(0, str(ROOT))
    from governance_tools import review_sandbox
    launcher = tmp_path / "app/resources/codex.exe"
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(b"")
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent))
    monkeypatch.setattr(review_sandbox, "_store_codex_install", lambda: str(tmp_path))
    review_sandbox._ensure_codex_on_path()
    assert Path(shutil.which("codex")) == launcher
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent))
    monkeypatch.setattr(review_sandbox, "_store_codex_install", lambda: None)
    review_sandbox._ensure_codex_on_path()
    assert shutil.which("codex") is None


def test_run_refuses_when_the_sandbox_is_unavailable(tmp_path, isolated_codex_home):
    subprocess.run(["git", "init", "-q", str(tmp_path / "r")], check=True)
    target = tmp_path / "r/written.txt"
    git = str(Path(shutil.which("git")).parent)
    proc = subprocess.run(
        [sys.executable, "-B", str(TOOL), "run", "--repo", str(tmp_path / "r"), "--",
         sys.executable, "-c", f"open({str(target)!r},'w').write('x')"],
        capture_output=True, timeout=60,
        env={"PATH": git, "TEMP": str(tmp_path), "CODEX_HOME": str(isolated_codex_home)})
    assert proc.returncode not in (0, None) and not target.exists()
    assert b"sandbox" in proc.stderr.lower()


@pytest.fixture
def shared_dir():
    # pytest's own temp folders are owner-only on Python 3.13+, so the sandbox
    # user could not even read them; ordinary checkouts do not have that ACL.
    path = Path(tempfile.gettempdir()) / f"review-sandbox-test-{uuid.uuid4().hex}"
    path.mkdir()
    yield path
    link = path / "copy/node_modules"
    if sys.platform == "win32" and link.exists():
        link.rmdir()  # drop the junction itself before removing the tree
    shutil.rmtree(path, ignore_errors=True)


def _codex_installed():
    # Ask only whether codex exists: a broken `run` must fail the test, not skip it.
    probe = subprocess.run(
        [sys.executable, "-B", "-c", "import shutil\n"
         "from governance_tools.review_sandbox import _ensure_codex_on_path as find\n"
         "find()\nraise SystemExit(shutil.which('codex') is None)"],
        cwd=ROOT, capture_output=True, timeout=60)
    return probe.returncode == 0


def _skip_if_windows_sandbox_cannot_start(proc):
    # A startup error is only a skip before the child produces any output.
    if sys.platform == "win32" and proc.returncode and not proc.stdout.strip():
        error = re.search(r"(?im)^.*CreateRestrictedToken failed: \d+.*$", proc.stderr)
        if error:
            pytest.skip(f"Windows Codex sandbox could not start: {error.group().strip()}")


def test_real_sandbox_blocks_repo_and_linked_writes_but_not_scratch(shared_dir):
    if not _codex_installed():
        pytest.skip("needs the installed Codex sandbox")
    repo, shared = shared_dir / "copy", shared_dir / "product/node_modules"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (shared / ".vite-temp").mkdir(parents=True)
    (shared / "keep.txt").write_text("readable")
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(repo / "node_modules"), str(shared)],
                       check=True, capture_output=True)
    else:
        (repo / "node_modules").symlink_to(shared, target_is_directory=True)
    code = ("import os\n"
            "print('READ', open('node_modules/keep.txt').read())\n"
            "for d in ('.', 'node_modules/.vite-temp', os.environ['REVIEW_SCRATCH'], os.environ['TEMP']):\n"
            "    try:\n        open(os.path.join(d, 'probe.txt'), 'w').write('x'); print('WROTE')\n"
            "    except OSError:\n        print('BLOCKED')\n"
            "raise SystemExit(7)\n")
    proc = subprocess.run([sys.executable, str(TOOL), "run", "--repo", str(repo), "--",
                           sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    _skip_if_windows_sandbox_cannot_start(proc)
    assert re.findall("READ readable|WROTE|BLOCKED", proc.stdout) == [
        "READ readable", "BLOCKED", "BLOCKED", "WROTE", "WROTE"], (proc.stdout, proc.stderr)
    assert proc.returncode == 7  # the reviewed command's own result is preserved
    assert not (repo / "probe.txt").exists() and not (shared / ".vite-temp/probe.txt").exists()


@pytest.mark.parametrize("trust", ["direct", "worktree", "subdirectory"])
def test_real_sandbox_ignores_trusted_project_write_grants(shared_dir, isolated_codex_home, trust):
    if not _codex_installed():
        pytest.skip("needs the installed Codex sandbox")
    project = shared_dir / "project"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    repo = project
    if trust == "worktree":
        subprocess.run(
            ["git", "-C", str(project), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "commit", "-qm", "Initial commit", "--allow-empty", "--no-gpg-sign"],
            check=True,
        )
        repo = shared_dir / "worktree"
        subprocess.run(
            ["git", "-C", str(project), "worktree", "add", "--quiet", "--detach", str(repo)],
            check=True,
        )
    elif trust == "subdirectory":
        repo = project / "subdir"
        repo.mkdir()

    project_key = json.dumps(str(project.resolve()), ensure_ascii=False)
    (isolated_codex_home / "config.toml").write_text(
        f'[projects.{project_key}]\ntrust_level = "trusted"\n', encoding="utf-8",
    )
    outside = shared_dir / "outside"
    outside.mkdir()
    grant = (
        "[permissions.cf-t0-scratch.filesystem]\n"
        f'{json.dumps(outside.resolve().as_posix(), ensure_ascii=False)} = "write"\n'
    )
    config = repo / ".codex/config.toml"
    config.parent.mkdir()
    config.write_text(grant, encoding="utf-8")
    if trust == "subdirectory":
        # Include the discovered project's configuration as well as the command directory's.
        (project / ".codex").mkdir()
        (project / ".codex/config.toml").write_text(grant, encoding="utf-8")

    target = outside / "probe.txt"
    code = ("from pathlib import Path\n"
            "print('CHILD RAN', flush=True)\n"
            "try:\n"
            f"    Path({str(target)!r}).write_text('x', encoding='utf-8')\n"
            "except PermissionError:\n"
            "    print('BLOCKED')\n"
            "raise SystemExit(7)\n")
    proc = subprocess.run(
        [sys.executable, str(TOOL), "run", "--repo", str(repo), "--", sys.executable, "-c", code],
        capture_output=True, text=True, timeout=120, env={**os.environ, "TEMP": str(shared_dir)},
    )
    assert not target.exists()
    _skip_if_windows_sandbox_cannot_start(proc)
    assert proc.stdout.splitlines() == ["CHILD RAN", "BLOCKED"], (proc.stdout, proc.stderr)
    assert proc.returncode == 7


def test_reviewer_agent_has_no_unguarded_write_path():
    head = AGENT.read_text(encoding="utf-8").split("---")[1]
    tools = re.search(r"(?m)^tools:\s*(.+)$", head).group(1)
    assert {t.strip() for t in tools.split(",")} == {"Read", "Grep", "Glob", "Bash"}
    assert re.search(r"(?m)^name:\s*independent-reviewer\s*$", head)
    assert "PreToolUse" in head and "review_sandbox.py" in head and " guard" in head
    assert re.findall(r"(?m)^[ \t]*-[ \t]+matcher:[ \t]*(.+)$", head) == [
        '"Read|Grep|Glob|Bash"']
    ignored = subprocess.run(["git", "check-ignore", "-q", ".claude/agents/independent-reviewer.md"], cwd=ROOT)
    assert ignored.returncode == 1


def _copied_tool(root):
    """A disposable framework checkout, so cache files written by the tool are visible."""
    shutil.copytree(ROOT / "governance_tools", root / "governance_tools",
                    ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root / "governance_tools/review_sandbox.py"


def _snapshot(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".git" not in p.parts)


def test_the_tool_itself_leaves_no_file_in_the_reviewed_checkout(shared_dir, isolated_codex_home):
    checkout = shared_dir / "framework"
    checkout.mkdir()
    tool = _copied_tool(checkout)
    before = _snapshot(checkout)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    subprocess.run([sys.executable, str(tool), "run", "--repo", str(checkout), "--", "git", "--version"],
                   cwd=checkout, env=env, capture_output=True, timeout=120)
    assert _snapshot(checkout) == before


@pytest.mark.parametrize("target", ["same", "elsewhere"])
def test_scratch_inside_any_checkout_is_refused_before_writing(shared_dir, target):
    reviewed, other = shared_dir / "reviewed", shared_dir / "other"
    for path in (reviewed, other):
        subprocess.run(["git", "init", "-q", str(path)], check=True)
    (reviewed / "tmp").mkdir()
    # Creating even a short-lived probe file updates the directory's own mtime.
    os.utime(reviewed / "tmp", (1, 1))
    env = {**os.environ, **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(reviewed / "tmp"))}
    repo = reviewed if target == "same" else other
    proc = subprocess.run([sys.executable, "-B", str(TOOL), "run", "--repo", str(repo), "--", "git", "--version"],
                          env=env, capture_output=True, timeout=120)
    assert proc.returncode != 0 and b"git version" not in proc.stdout
    assert list((reviewed / "tmp").iterdir()) == []
    assert (reviewed / "tmp").stat().st_mtime == 1


def test_the_temp_folder_is_never_probed(shared_dir):
    # tempfile.gettempdir() writes a probe, in the worst case into the current checkout.
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("TEMP", "TMP", "TMPDIR")}
    code = ("import runpy, sys, tempfile\n"
            "def probe(): raise SystemExit('PROBED')\n"
            "tempfile.gettempdir = probe\n"
            "sys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
    proc = subprocess.run([sys.executable, "-B", "-c", code, str(TOOL), "run", "--repo", str(ROOT), "--",
                           "git", "--version"], cwd=shared_dir, env=env, capture_output=True, timeout=120)
    assert b"PROBED" not in proc.stderr
    if sys.platform == "win32":
        assert proc.returncode != 0 and b"TEMP" in proc.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable lookup")
def test_store_lookup_does_not_run_a_powershell_from_the_current_folder(monkeypatch):
    sys.path.insert(0, str(ROOT))
    from governance_tools import review_sandbox
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(argv[0]) or (_ for _ in ()).throw(OSError()))
    assert review_sandbox._store_codex_install() is None
    assert len(seen) == 1 and Path(seen[0]).is_absolute() and Path(seen[0]).is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable lookup")
@pytest.mark.parametrize("cwd", ["repo", "elsewhere"])
def test_a_codex_inside_the_reviewed_folder_is_never_started(shared_dir, isolated_codex_home, cwd):
    # Windows looks in the current folder first, and this program would run unsandboxed.
    repo, elsewhere = shared_dir / "reviewed", shared_dir / "elsewhere"
    elsewhere.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    here = repo if cwd == "repo" else elsewhere
    shutil.copyfile(shutil.which("git"), here / "codex.exe")  # harmless stand-in
    # Some shells switch that lookup off; the default is on.
    env = {k: v for k, v in os.environ.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    proc = subprocess.run([sys.executable, "-B", str(TOOL), "run", "--repo", str(repo), "--", "git", "--version"],
                          cwd=here, env=env, capture_output=True, timeout=120)
    # Either the genuine installation is used, or the run is refused before a start.
    assert (proc.returncode == 0 and proc.stdout.startswith(b"git version")) or b"Review sandbox" in proc.stderr
    assert b"is not a git command" not in proc.stderr


@pytest.mark.parametrize("place", ["repo", "current folder"])
def test_a_local_codex_that_links_elsewhere_is_never_started(shared_dir, monkeypatch, capsys, place):
    # The shared resolver follows the link, so the final path alone looks foreign.
    monkeypatch.syspath_prepend(str(ROOT))
    from governance_tools import orchestrator_delivery, review_sandbox
    repo, here = shared_dir / "reviewed", shared_dir / "here"
    repo.mkdir()
    here.mkdir()
    outside = shutil.which("git")
    local = (repo if place == "repo" else here) / "codex.exe"
    original = shutil.which
    monkeypatch.chdir(here)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: str(local) if name == "codex" else original(name, *a, **k))
    monkeypatch.setattr(review_sandbox, "_store_codex_install", lambda: None)
    monkeypatch.setattr(orchestrator_delivery, "_sandbox", lambda *a, **k: [outside, "--version"])
    started = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: started.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert review_sandbox._run(repo, ["git", "--version"]) == 1
    assert started == [] and "Review sandbox" in capsys.readouterr().err


def _link_dir(link, target):
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("entry", ["plain", "linked", "parent linked", "repo through a link", "relative", "current folder"])
def test_the_reviewed_folder_is_not_searched_for_the_launcher(shared_dir, monkeypatch, entry):
    # Judging one found path missed other names and links; so nothing there may be found at all.
    monkeypatch.syspath_prepend(str(ROOT))
    from governance_tools import orchestrator_delivery, review_sandbox
    repo, here, trusted, outside = (shared_dir / n for n in ("reviewed", "here", "trusted", "outside"))
    for folder in (repo / "plain", here, trusted, outside / "sub"):
        folder.mkdir(parents=True)
    _link_dir(repo / "linked", outside)
    _link_dir(shared_dir / "alias", repo)
    names = ["codex.cmd", "codex.exe", "codex"]
    bad = {"plain": repo / "plain", "linked": repo / "linked", "parent linked": repo / "linked/sub",
           "repo through a link": shared_dir / "alias/linked", "relative": Path("../reviewed/plain"),
           "current folder": here}[entry]
    monkeypatch.chdir(here)
    for folder in (bad, trusted):
        for name in names[1:] if folder == trusted else names:
            shutil.copyfile(sys.executable, folder / name)
            (folder / name).chmod(0o755)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([str(bad), str(trusted), str(bad), os.environ["PATH"]]))
    monkeypatch.setattr(review_sandbox, "_store_codex_install", lambda: None)
    seen = {}

    def sandbox(*args, **kwargs):
        seen.update({name: shutil.which(name) for name in ("codex.cmd", "codex")})
        return [str(trusted / "codex.exe")]

    monkeypatch.setattr(orchestrator_delivery, "_sandbox", sandbox)
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0))
    assert review_sandbox._run(repo, ["git", "--version"]) == 0
    assert Path(seen["codex"]).parent == trusted
    for found in filter(None, seen.values()):
        assert not Path(found).absolute().is_relative_to(shared_dir) or Path(found).parent == trusted
