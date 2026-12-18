"""P5 isolated repos: invoke the actual derived hook and historical scanner."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from governance_tools import pre_push_installation_integrity as p5
from governance_tools.external_governance_submodule_updater import _preexisting_unmanaged_hook_overlaps
from governance_tools.hook_install_validator import validate_hook_install
from governance_tools.hook_installer import install_governance_hooks

ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which('git')
BASH = Path('C:/Program Files/Git/bin/bash.exe') if os.name == 'nt' else Path(shutil.which('bash'))
REPOSITORY = 'https://github.com/Gavin0099/ai-governance-framework.git'


def command(*args, cwd=None):
    return subprocess.check_output([GIT, *args], cwd=cwd, stderr=subprocess.PIPE)


@pytest.fixture
def installation(tmp_path):
    if sys.platform != 'win32':
        pytest.skip('Native 195a204f hook/scanner integration is Windows-only')
    return make_installation(tmp_path)


def make_installation(tmp_path):
    repo=tmp_path/'repo'; repo.mkdir()
    command('init',str(repo)); command('config','user.name','Fixture',cwd=repo)
    command('config','user.email','fixture@example.invalid',cwd=repo)
    command('remote','add','origin',REPOSITORY,cwd=repo)
    config=repo/p5.CONFIG; config.parent.mkdir()
    config.write_bytes(p5.encode(dict(schema='external-tree-inventory-guard-identities.v1',
        repository_identities=[REPOSITORY,'@repository-root'])))
    config_sha=p5.digest(config.read_bytes())
    framework=tmp_path/'framework'; (framework/'governance_tools/profiles').mkdir(parents=True)
    for rel in (p5.VERIFIER,p5.TEMPLATE): shutil.copyfile(ROOT/rel,framework/rel)
    scanner=(ROOT/'governance_tools/profiles/external_tree_inventory_guard_195a204f.py').read_bytes()
    assert p5.digest(scanner)==p5.SCANNER_SHA
    (framework/p5.SCANNER).write_bytes(scanner)
    lib=framework/'scripts/lib';lib.mkdir(parents=True)
    # Native hook Python resolver is preserved; only test env selects executable.
    shutil.copyfile(ROOT/'scripts/lib/python.sh',lib/'python.sh')
    (framework/'scripts/run-runtime-governance.sh').write_text('#!/bin/bash\necho RUNTIME_AFTER_CLOSURE\nexit 0\n')
    hooks=repo/'.git/hooks'
    (hooks/'ai-governance-framework-root').write_text(framework.as_posix()+'\n')
    output=tmp_path/'candidate'
    p5.prepare(repo,framework,REPOSITORY,config_sha,output)
    for name in ('pre-push',p5.RECEIPT):shutil.copyfile(output/name,hooks/name)
    (hooks/'pre-push').chmod(0o755)
    return dict(repo=repo,framework=framework,hook=hooks/'pre-push',receipt=hooks/p5.RECEIPT,
                config=config,config_sha=config_sha,output=output)


def verify(i, repository_id=REPOSITORY):
    return p5.verify(i['repo'],i['framework'],i['hook'],i['receipt'],repository_id,REPOSITORY,i['config_sha'])


def invoke(i, updates=b''):
    env={k:v for k,v in os.environ.items() if not k.startswith(('GIT_','PYTHON'))
         and k not in ('AI_GOVERNANCE_FRAMEWORK_ROOT','AI_GOVERNANCE_PYTHON')}
    env['AI_GOVERNANCE_PYTHON']=Path(sys.executable).as_posix()
    env['PATH']=str(Path(GIT).parent)+os.pathsep+env.get('PATH','')
    return subprocess.run([str(BASH),i['hook'].as_posix()],cwd=i['repo'],env=env,input=updates,
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)


def commit(i, name, value):
    path=i['repo']/name;path.write_text(json.dumps(value))
    command('add',name,cwd=i['repo']);command('commit','-m','fixture',cwd=i['repo'])
    return command('rev-parse','HEAD',cwd=i['repo']).decode().strip()


def update(oid, old='0'*40):
    return f'refs/heads/main {oid} refs/heads/main {old}\n'.encode()


def test_full_profile_and_real_closure_pass(installation):
    i=installation
    assert verify(i)['installer_generation']==p5.GENERATION
    oid=commit(i,'ordinary.json',{'result':'ok'})
    result=invoke(i,update(oid))
    assert result.returncode==0,(result.stdout,result.stderr)
    assert b'P5_INSTALLATION_MATCH' in result.stdout
    assert b'json_blobs=1' in result.stdout
    assert b'RUNTIME_AFTER_CLOSURE' in result.stdout
    assert result.stdout.index(b'P5_INSTALLATION_MATCH') < result.stdout.index(b'scanning pre-push')


@pytest.fixture
def linked_installation(tmp_path, monkeypatch):
    if sys.platform != "win32":
        # The receipt check uses Git paths only. Native scanner execution stays Windows-only.
        monkeypatch.setattr(p5, "require_supported_platform", lambda: None)
    i = make_installation(tmp_path)
    commit(i, "ordinary.json", {"result": "ok"})
    linked = tmp_path / "linked worktree"
    command("worktree", "add", "-b", "linked", str(linked), cwd=i["repo"])
    foreign = tmp_path / "foreign"
    command("init", str(foreign))
    for repo in (linked, foreign):
        config = repo / p5.CONFIG
        config.parent.mkdir()
        shutil.copyfile(i["config"], config)
    candidate = tmp_path / "foreign candidate"
    p5.prepare(foreign, i["framework"], REPOSITORY, i["config_sha"], candidate)
    return {**i, "repo": linked, "foreign_receipt": candidate / p5.RECEIPT}


def test_linked_verification_ignores_inherited_git_dir(linked_installation, monkeypatch):
    i = linked_installation
    git_dir = command("rev-parse", "--absolute-git-dir", cwd=i["repo"]).decode().strip()
    monkeypatch.setenv("GIT_DIR", git_dir)
    assert verify(i)["repo_root"] != str(i["repo"])
    shutil.copyfile(i["foreign_receipt"], i["receipt"])
    with pytest.raises(p5.InstallationMismatch, match="different repository"):
        verify(i)


@pytest.mark.skipif(sys.platform != "win32", reason="Native 195a204f hook/scanner integration is Windows-only")
def test_native_push_from_linked_worktree_checks_receipt(linked_installation, tmp_path):
    i = linked_installation
    remote = tmp_path / "remote.git"
    command("init", "--bare", str(remote))
    env = {key: value for key, value in os.environ.items() if key not in p5.GIT_LOCAL_ENV_VARS}
    env.pop("AI_GOVERNANCE_FRAMEWORK_ROOT", None)
    env["AI_GOVERNANCE_PYTHON"] = Path(sys.executable).as_posix()
    ref = "refs/heads/linked"
    args = [GIT, "push", str(remote), f"HEAD:{ref}"]

    shutil.copyfile(i["foreign_receipt"], i["receipt"])
    rejected = subprocess.run(args, cwd=i["repo"], env=env, capture_output=True, timeout=30)
    assert rejected.returncode != 0, (rejected.stdout, rejected.stderr)
    assert b"receipt belongs to a different repository" in rejected.stdout + rejected.stderr
    assert b"RUNTIME_AFTER_CLOSURE" not in rejected.stdout
    assert command("ls-remote", str(remote), ref, cwd=i["repo"]) == b""

    shutil.copyfile(i["output"] / p5.RECEIPT, i["receipt"])
    accepted = subprocess.run(args, cwd=i["repo"], env=env, capture_output=True, timeout=30)
    assert accepted.returncode == 0, (accepted.stdout, accepted.stderr)
    assert b"P5_INSTALLATION_MATCH" in accepted.stdout
    assert b"RUNTIME_AFTER_CLOSURE" in accepted.stdout
    oid = command("rev-parse", "HEAD", cwd=i["repo"]).strip()
    assert command("ls-remote", str(remote), ref, cwd=i["repo"]) == oid + b"\t" + ref.encode() + b"\n"


@pytest.mark.parametrize('failure',['wrong_scanner','alter_scanner','config','repository','missing','stale','hook','generation','verifier'])
def test_mismatch_stops_before_scanner(installation,failure):
    i=installation
    if failure=='wrong_scanner':
        (i['framework']/p5.SCANNER).write_bytes(b'# Synthetic incompatible scanner generation\nraise SystemExit(2)\n')
    elif failure=='alter_scanner':
        p=i['framework']/p5.SCANNER;p.write_bytes(p.read_bytes()+b'\n')
    elif failure=='config': i['config'].write_bytes(i['config'].read_bytes()+b'\n')
    elif failure=='repository':command('remote','set-url','origin','https://example.invalid/wrong.git',cwd=i['repo'])
    elif failure=='missing':i['receipt'].unlink()
    elif failure in ('stale','generation'):
        receipt=json.loads(i['receipt'].read_bytes())
        receipt['receipt_sha256' if failure=='stale' else 'installer_generation']='0'*64
        i['receipt'].write_bytes(p5.encode(receipt))
    elif failure=='hook':i['hook'].write_bytes(i['hook'].read_bytes()+b'\n# changed\n')
    elif failure=='verifier':
        p=i['framework']/p5.VERIFIER;p.write_bytes(p.read_bytes()+b'\n# changed\n')
    result=invoke(i)
    assert result.returncode!=0
    assert b'INSTALLATION_MISMATCH' in result.stdout+result.stderr
    assert b'scanning pre-push' not in result.stdout
    assert b'RUNTIME_AFTER_CLOSURE' not in result.stdout


def test_wrong_schema_cannot_be_enrolled_even_with_explicit_new_hash(installation):
    i=installation;i['config'].write_bytes(p5.encode({'schema':'wrong','repository_identities':[REPOSITORY,'@repository-root']}))
    with pytest.raises(p5.InstallationMismatch):
        p5.prepare(i['repo'],i['framework'],REPOSITORY,p5.digest(i['config'].read_bytes()),i['output'].parent/'bad')
    assert not (i['output'].parent/'bad').exists()


def test_wrong_config_identity_cannot_be_enrolled(installation):
    i=installation;i['config'].write_bytes(p5.encode({'schema':'external-tree-inventory-guard-identities.v1','repository_identities':['wrong/repo','@repository-root']}))
    with pytest.raises(p5.InstallationMismatch):
        p5.prepare(i['repo'],i['framework'],REPOSITORY,p5.digest(i['config'].read_bytes()),i['output'].parent/'bad')


def test_closure_failure_not_masked_even_if_worktree_cleaned(installation):
    i=installation
    entries=[{'path':f'source/{n}.py','oid':f'{n:040x}'} for n in range(101)]
    commit(i,'inventory.json',{'repository':'other/external','tree':entries})
    # A later commit removes the offending file. Closure must still inspect it.
    command('rm','inventory.json',cwd=i['repo']);command('commit','-m','remove',cwd=i['repo'])
    oid=command('rev-parse','HEAD',cwd=i['repo']).decode().strip()
    result=invoke(i,update(oid))
    assert result.returncode!=0,(result.stdout,result.stderr)
    assert b'P5_INSTALLATION_MATCH' in result.stdout
    assert b'blocked the push' in result.stderr
    assert b'RUNTIME_AFTER_CLOSURE' not in result.stdout


def test_bad_object_range_remains_failure(installation):
    result=invoke(installation,update('1'*40))
    assert result.returncode!=0
    assert b'P5_INSTALLATION_MATCH' in result.stdout
    assert b'RUNTIME_AFTER_CLOSURE' not in result.stdout


def test_prepare_is_explicit_create_once_not_deployment(installation):
    i=installation
    with pytest.raises(FileExistsError):p5.prepare(i['repo'],i['framework'],REPOSITORY,i['config_sha'],i['output'])
    with pytest.raises(p5.InstallationMismatch):p5.prepare(i['repo'],i['framework'],REPOSITORY,i['config_sha'],i['repo']/'.git/hooks/new')
    with pytest.raises(p5.InstallationMismatch):p5.prepare(i['repo'],i['framework'],REPOSITORY,'',i['output'].parent/'bad')


def test_receipt_is_closed_and_repo_placement_bound(installation):
    i=installation;raw=i['receipt'].read_bytes()
    i['receipt'].write_bytes(raw[:-2]+b',"extra":true}\n')
    with pytest.raises(p5.InstallationMismatch):verify(i)


def test_exact_template_retains_whole_original_scan_and_tail():
    original=(ROOT/p5.TEMPLATE).read_bytes()
    derived=p5.render_hook(original,REPOSITORY,'a'*64)
    assert original.split(p5.MARKER,1)[1]==derived.split(p5.MARKER,1)[1]
    assert original.split(p5.MARKER,1)[0]==derived.split(b'# P5 fixed-generation',1)[0]


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_unsupported_platform_rejects_before_any_filesystem_access(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(p5.sys, 'platform', platform)
    monkeypatch.setattr(p5, 'expected', lambda *a: pytest.fail('filesystem read before platform rejection'))
    monkeypatch.setattr(p5, 'read', lambda *a: pytest.fail('receipt read before platform rejection'))
    with pytest.raises(p5.InstallationMismatch, match='unsupported platform'):
        p5.prepare(tmp_path, tmp_path, REPOSITORY, 'a'*64, tmp_path/'candidate')
    with pytest.raises(p5.InstallationMismatch, match='unsupported platform'):
        p5.verify(tmp_path, tmp_path, tmp_path/'hook', tmp_path/'receipt', REPOSITORY, REPOSITORY, 'a'*64)
    assert not (tmp_path/'candidate').exists()


def test_shipped_scanner_exact_identity():
    raw=(ROOT/'governance_tools/profiles/external_tree_inventory_guard_195a204f.py').read_bytes()
    assert len(raw)==27034 and p5.digest(raw)==p5.SCANNER_SHA


@pytest.mark.parametrize('failure', [None, 'scanner', 'config', 'repository', 'receipt', 'hook'])
def test_receipt_identity_without_native_execution(tmp_path, monkeypatch, failure):
    # Pure receipt checks remain portable; this does not qualify a native hook.
    monkeypatch.setattr(p5, 'require_supported_platform', lambda: None)
    repo=tmp_path/'repo'; command('init',str(repo)); hooks=repo/'.git/hooks'
    framework=tmp_path/'framework'; (framework/'governance_tools/profiles').mkdir(parents=True)
    for name in (p5.VERIFIER, p5.TEMPLATE): shutil.copyfile(ROOT/name,framework/name)
    shutil.copyfile(ROOT/'governance_tools/profiles/external_tree_inventory_guard_195a204f.py',framework/p5.SCANNER)
    config=repo/p5.CONFIG; config.parent.mkdir()
    config.write_bytes(p5.encode({'schema':'external-tree-inventory-guard-identities.v1','repository_identities':[REPOSITORY,'@repository-root']}))
    sha=p5.digest(config.read_bytes()); candidate=tmp_path/'candidate'
    p5.prepare(repo,framework,REPOSITORY,sha,candidate)
    for name in ('pre-push',p5.RECEIPT): shutil.copyfile(candidate/name,hooks/name)
    repository=REPOSITORY
    if failure=='scanner': (framework/p5.SCANNER).write_bytes(b'wrong generation')
    elif failure=='config': config.write_bytes(config.read_bytes()+b'\n')
    elif failure=='repository': repository='wrong/repo'
    elif failure=='receipt': (hooks/p5.RECEIPT).unlink()
    elif failure=='hook': (hooks/'pre-push').write_bytes(b'wrong hook')
    args=(repo,framework,hooks/'pre-push',hooks/p5.RECEIPT,repository,REPOSITORY,sha)
    if failure:
        with pytest.raises((p5.InstallationMismatch,OSError)): p5.verify(*args)
    else: assert p5.verify(*args)['scanner_sha256']==p5.SCANNER_SHA


@pytest.mark.parametrize("layout", [
    "ordinary", "relative", "absolute", "linked-worktree", "submodule", "missing-hooks", "custom-hook",
])
def test_install_and_verify_effective_hooks(tmp_path, monkeypatch, layout):
    # These are path/receipt checks. Native P5 execution is covered separately.
    if sys.platform != "win32":
        monkeypatch.setattr(p5, "require_supported_platform", lambda: None)
    repo = primary = tmp_path / "consumer repo"
    command("init", *(["--template="] if layout == "missing-hooks" else []), str(repo))
    if layout in {"linked-worktree", "submodule"}:
        command("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--allow-empty", "-m", "fixture", cwd=primary)
        if layout == "linked-worktree":
            repo = tmp_path / "linked repo"
            command("worktree", "add", "--detach", str(repo), "HEAD", cwd=primary)
        else:
            parent = tmp_path / "superproject"
            command("init", str(parent))
            command("-c", "protocol.file.allow=always", "submodule", "add", str(primary), "child", cwd=parent)
            repo = parent / "child"
        assert (repo / ".git").is_file()
    if layout in {"relative", "custom-hook"}:
        command("config", "core.hooksPath", ".githooks", cwd=repo)
    elif layout == "absolute":
        command("config", "core.hooksPath", (tmp_path / "external hooks").as_posix(), cwd=repo)

    git_path = Path(command("rev-parse", "--git-path", "hooks", cwd=repo).decode().strip())
    hooks = repo / git_path
    assert p5.effective_hooks_dir(repo) == hooks
    push = hooks / "pre-push"
    if layout == "missing-hooks":
        assert not hooks.exists()
    if layout == "custom-hook":
        hooks.mkdir()
        push.write_bytes(b"#!/bin/sh\necho consumer hook\n")
        original = push.read_bytes()
        assert _preexisting_unmanaged_hook_overlaps(repo, ROOT) == [".githooks/pre-push"]

    env = {**os.environ, "AI_GOVERNANCE_PYTHON": Path(sys.executable).as_posix(),
           "PYTHONDONTWRITEBYTECODE": "1"}
    args = [str(BASH), (ROOT / "scripts/install-hooks.sh").as_posix(),
            "--target", repo.as_posix(), "--repository-id", REPOSITORY, "--no-verify"]
    install = subprocess.run(args, cwd=repo, env=env, capture_output=True, timeout=60)
    assert install.returncode == 0, (install.stdout, install.stderr)
    if layout == "custom-hook":
        backup, = hooks.glob("pre-push.bak.*")
        assert backup.read_bytes() == original
    for name in ("pre-commit", "pre-push"):
        assert (hooks / name).read_bytes() == (ROOT / "scripts/hooks" / name).read_bytes().replace(b"\r\n", b"\n")
    validation = validate_hook_install(repo, ROOT)
    assert validation.valid, validation.errors
    assert Path(validation.hook_dir) == hooks
    assert _preexisting_unmanaged_hook_overlaps(repo, ROOT, p5.effective_hooks_dir(repo)) == []

    framework = tmp_path / "fixed-profile"
    (framework / "governance_tools/profiles").mkdir(parents=True)
    for name in (p5.VERIFIER, p5.TEMPLATE):
        shutil.copyfile(ROOT / name, framework / name)
    shutil.copyfile(ROOT / "governance_tools/profiles/external_tree_inventory_guard_195a204f.py",
                    framework / p5.SCANNER)
    config = repo / p5.CONFIG
    config_sha = p5.digest(config.read_bytes())
    enrolled = primary if layout == "linked-worktree" else repo
    if enrolled != repo:
        (enrolled / p5.CONFIG).parent.mkdir()
        shutil.copyfile(config, enrolled / p5.CONFIG)
    candidate = tmp_path / "candidate"
    with pytest.raises(p5.InstallationMismatch, match="prepare cannot write"):
        p5.prepare(repo, framework, REPOSITORY, config_sha, hooks / "candidate")
    assert not (hooks / "candidate").exists()
    prepared = p5.prepare(enrolled, framework, REPOSITORY, config_sha, candidate)
    for name in ("pre-push", p5.RECEIPT):
        shutil.copyfile(candidate / name, hooks / name)
    def verify_placement(root, hook, receipt):
        return p5.verify(root, framework, hook, receipt, REPOSITORY, REPOSITORY, config_sha)

    assert verify_placement(repo, push, hooks / p5.RECEIPT) == prepared
    with pytest.raises(p5.InstallationMismatch, match="placement"):
        verify_placement(repo, candidate / "pre-push", hooks / p5.RECEIPT)
    with pytest.raises(p5.InstallationMismatch, match="placement"):
        verify_placement(repo, push, candidate / p5.RECEIPT)

    unrelated = tmp_path / "unrelated"
    command("init", str(unrelated))
    command("config", "core.hooksPath", hooks.as_posix(), cwd=unrelated)
    (unrelated / p5.CONFIG).parent.mkdir()
    shutil.copyfile(config, unrelated / p5.CONFIG)
    with pytest.raises(p5.InstallationMismatch, match="different repository"):
        verify_placement(unrelated, push, hooks / p5.RECEIPT)


def test_hooks_resolution_fails_closed_when_git_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(OSError, match="cannot resolve Git paths"):
        p5.effective_hooks_dir(tmp_path)


def test_git_local_env_vars_match_git():
    assert p5.GIT_LOCAL_ENV_VARS == set(command("rev-parse", "--local-env-vars").decode().splitlines())


def test_hooks_resolution_rejects_ancestor_checkout(tmp_path):
    command("init", str(tmp_path))
    child = tmp_path / "child"
    (child / ".git/hooks").mkdir(parents=True)
    with pytest.raises(OSError, match="not a Git worktree root"):
        p5.effective_hooks_dir(child)


def test_hook_installers_keep_scoped_safe_directory(tmp_path, monkeypatch):
    repo = tmp_path / "consumer"
    command("init", str(repo))
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty-gitconfig"))

    with pytest.raises(OSError, match="dubious ownership"):
        p5.effective_hooks_dir(repo)
    assert _preexisting_unmanaged_hook_overlaps(repo, ROOT) == []
    result = install_governance_hooks(
        repo, ROOT, include_copilot=False, repository_identities=[REPOSITORY],
    )
    assert result.ok, result.errors
    assert (repo / ".git/hooks/pre-push").is_file()


def test_hooks_resolution_reports_minimum_git_version(tmp_path, monkeypatch):
    monkeypatch.setattr(p5.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 0, f"--path-format=absolute\n{tmp_path.as_posix()}\n.git/hooks\n",
    ))
    with pytest.raises(OSError, match="requires Git ≥ 2.31"):
        p5.effective_hooks_dir(tmp_path)
