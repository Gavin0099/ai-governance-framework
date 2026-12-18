"""P5 fixed local compatibility profile, not the canonical hook installer.

prepare writes a candidate hook/receipt to a NEW directory, never installs them.
An owner must explicitly supply the repository identity and adopted config hash.
verify runs before the unchanged 195a204f object-closure invocation. Receipts
detect accidental deployment drift; they are not signatures or OS trust roots.
Existing shell/Python/Git resolution and downstream governance are unchanged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

GENERATION = '195a204f3e7e7d6055bc2293e0fe011c64285946'
SCHEMA = 'p5-pre-push-installation.v1'
TEMPLATE_SHA = '42db229b0461e5bdb6bdb09da4fc0ea49a073fd63a6639a22d2888372429a807'
SCANNER_SHA = 'f80b2ae95728b1468697de02c89cf7267fdde3c16d1705b7464160012dfabcb8'
SCANNER = 'governance_tools/external_tree_inventory_guard.py'
CONFIG = 'governance/external-tree-inventory-guard.json'
VERIFIER = 'governance_tools/pre_push_installation_integrity.py'
TEMPLATE = 'governance_tools/profiles/pre_push_195a204f.sh'
RECEIPT = 'p5-pre-push-receipt.json'
MARKER = b'if [ ! -f "$RUNTIME_SCRIPT" ]; then\n'

# Mirrors `git rev-parse --local-env-vars`. Hook processes may inherit these
# from the pushing checkout, even when inspecting a different checkout via -C.
GIT_LOCAL_ENV_VARS = frozenset({
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
})


class InstallationMismatch(ValueError):
    pass


def _git_paths(repo_root: Path, *args: str, safe_directory: bool = False) -> list[Path]:
    repo_root = repo_root.resolve()
    command = ["git"]
    if safe_directory:
        command.extend(("-c", f"safe.directory={repo_root.as_posix()}"))
    command.extend(("-C", str(repo_root), "rev-parse", "--path-format=absolute", "--show-toplevel", *args))
    env = {key: value for key, value in os.environ.items() if key not in GIT_LOCAL_ENV_VARS}
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
    except subprocess.CalledProcessError as exc:
        raise OSError(f"cannot resolve Git paths for {repo_root}: {exc.stderr.strip() or exc}") from exc
    except (OSError, UnicodeError) as exc:
        raise OSError(f"cannot resolve Git paths for {repo_root}: {exc}") from exc
    paths = [Path(line) for line in result.stdout.splitlines()]
    if not paths or any(not path.is_absolute() for path in paths):
        raise OSError(f"Git did not return absolute paths for {repo_root}; requires Git ≥ 2.31")
    if paths[0].resolve() != repo_root:
        raise OSError(f"not a Git worktree root: {repo_root} (Git found {paths[0]})")
    return paths[1:]


def effective_hooks_dir(repo_root: Path, *, safe_directory: bool = False) -> Path:
    """Return the hook directory Git will use, even before it exists.

    Keep this resolver in the stdlib-only verifier so the fixed profile's
    verifier digest also covers its placement check.
    """
    paths = _git_paths(repo_root, "--git-path", "hooks", safe_directory=safe_directory)
    if len(paths) != 1:
        raise OSError(f"Git did not return a single hooks path for {repo_root}")
    return paths[0]


def _git_metadata_dirs(repo_root: Path) -> tuple[Path, Path]:
    paths = _git_paths(repo_root, "--absolute-git-dir", "--git-common-dir")
    if len(paths) != 2:
        raise OSError(f"Git did not return the Git and common directories for {repo_root}")
    return canonical(paths[0]), canonical(paths[1])


def require_supported_platform():
    # Only the Windows local installation was qualified. In particular the
    # frozen scanner's Git object framing is not compatible with Linux Git 2.43.
    if sys.platform != 'win32':
        raise InstallationMismatch('unsupported platform: fixed profile requires Windows')


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)+'\n').encode()


def unique(pairs):
    value = {}
    for k, v in pairs:
        if k in value:
            raise InstallationMismatch('duplicate JSON key')
        value[k] = v
    return value


def parse(raw):
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError, TypeError) as exc:
        raise InstallationMismatch('invalid JSON') from exc
    if type(value) is not dict:
        raise InstallationMismatch('JSON object required')
    return value


def canonical(path: Path) -> Path:
    absolute = path.absolute()
    if absolute.resolve(strict=True) != absolute:
        raise InstallationMismatch('path alias or substitution')
    for part in (absolute, *absolute.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise InstallationMismatch('linked installation path')
    return absolute


def read(path: Path) -> bytes:
    path = canonical(path)
    if not path.is_file():
        raise InstallationMismatch('regular file required')
    return path.read_bytes()


def validate_adoption(repository_id: str, config_sha256: str):
    if (not repository_id or repository_id.strip() != repository_id
            or not re.fullmatch(r'[A-Za-z0-9@:/._+\-]+', repository_id)
            or not re.fullmatch(r'[0-9a-f]{64}', config_sha256)):
        raise InstallationMismatch('explicit repository identity and adopted config digest required')


def render_hook(template: bytes, repository_id: str, config_sha256: str) -> bytes:
    validate_adoption(repository_id, config_sha256)
    if digest(template) != TEMPLATE_SHA or template.count(MARKER) != 1:
        raise InstallationMismatch('unsupported hook generation')
    # Quoted literals are adoption inputs, not selectors inherited from the env.
    preflight = '''# P5 fixed-generation installation check. Do not consume push stdin here.
P5_VERIFIER="$FRAMEWORK_ROOT/governance_tools/pre_push_installation_integrity.py"
if ! P5_REPOSITORY_ID="$(git -C "$TARGET_REPO_ROOT" config --get remote.origin.url)"; then
    governance_error "INSTALLATION_MISMATCH: repository origin unavailable"
    exit 1
fi
if ! "${PYTHON_CMD[@]}" -I -B "$P5_VERIFIER" verify \\
    --repo-root "$TARGET_REPO_ROOT" --framework-root "$FRAMEWORK_ROOT" \\
    --hook "$HOOK_DIR/pre-push" --receipt "$HOOK_DIR/p5-pre-push-receipt.json" \\
    --repository-id "$P5_REPOSITORY_ID" \\
    --expected-repository-id REPOSITORY_LITERAL --adopted-config-sha256 CONFIG_LITERAL; then
    governance_error "INSTALLATION_MISMATCH: fixed local profile rejected before closure scan"
    exit 1
fi

'''.replace('REPOSITORY_LITERAL', shlex.quote(repository_id)).replace('CONFIG_LITERAL', shlex.quote(config_sha256))
    return template.replace(MARKER, preflight.encode()+MARKER, 1)


def expected(repo_root: Path, framework_root: Path, repository_id: str, config_sha256: str):
    validate_adoption(repository_id, config_sha256)
    repo_root, framework_root = canonical(repo_root), canonical(framework_root)
    git_entry = canonical(repo_root/'.git')
    if not (git_entry.is_dir() or git_entry.is_file()):
        raise InstallationMismatch('repository .git directory or gitfile required')
    config = read(repo_root/CONFIG)
    if digest(config) != config_sha256:
        raise InstallationMismatch('adopted identity config changed')
    value = parse(config)
    if (set(value) != {'schema', 'repository_identities'}
            or value['schema'] != 'external-tree-inventory-guard-identities.v1'
            or type(value['repository_identities']) is not list
            or any(type(v) is not str or not v.strip() for v in value['repository_identities'])
            or repository_id not in value['repository_identities']
            or '@repository-root' not in value['repository_identities']):
        raise InstallationMismatch('repository identity/config schema mismatch')
    scanner = read(framework_root/SCANNER)
    if len(scanner) != 27034 or digest(scanner) != SCANNER_SHA:
        raise InstallationMismatch('scanner generation mismatch')
    template = read(framework_root/TEMPLATE)
    hook = render_hook(template, repository_id, config_sha256)
    verifier = read(framework_root/VERIFIER)
    # Prevent generating a receipt for an arbitrary unrelated verifier.
    if verifier != read(Path(__file__)):
        raise InstallationMismatch('verifier deployment mismatch')
    receipt = dict(schema_version=SCHEMA, installer_generation=GENERATION,
        repository_id=repository_id, repo_root=str(repo_root), framework_root=str(framework_root),
        hook_sha256=digest(hook), scanner_sha256=SCANNER_SHA,
        identity_config_sha256=config_sha256, template_sha256=TEMPLATE_SHA,
        verifier_sha256=digest(verifier), authority='EXPLICIT_LOCAL_PROFILE_ONLY')
    receipt['receipt_sha256'] = digest(encode(receipt))
    return hook, receipt


def prepare(repo_root: Path, framework_root: Path, repository_id: str,
            adopted_config_sha256: str, output: Path):
    """Explicit preparation, no auto-discovery/adoption, no live hook writes."""
    require_supported_platform()
    hook, receipt = expected(repo_root, framework_root, repository_id, adopted_config_sha256)
    output = output.absolute()
    canonical(output.parent)
    # Protect both the active hooks and Git metadata reached through a gitfile.
    metadata_dirs = _git_metadata_dirs(repo_root)
    hooks_dir = effective_hooks_dir(repo_root).resolve()
    if any(output.is_relative_to(path) for path in (*metadata_dirs, hooks_dir)):
        raise InstallationMismatch('prepare cannot write into target Git metadata or hooks directory')
    output.mkdir(exist_ok=False)
    (output/'pre-push').write_bytes(hook)
    (output/RECEIPT).write_bytes(encode(receipt))
    return receipt


def verify(repo_root: Path, framework_root: Path, hook: Path, receipt: Path,
           repository_id: str, expected_repository_id: str, adopted_config_sha256: str):
    require_supported_platform()
    if repository_id != expected_repository_id:
        raise InstallationMismatch('wrong repository identity')
    # Read receipt first. Absence must stop rather than enroll the current state.
    value = parse(read(receipt))
    hooks_dir = effective_hooks_dir(repo_root)
    if (canonical(hook) != hooks_dir/'pre-push'
            or canonical(receipt) != hooks_dir/RECEIPT):
        raise InstallationMismatch('unexpected installed hook/receipt placement')
    wanted_hook, wanted_receipt = expected(repo_root, framework_root, expected_repository_id, adopted_config_sha256)
    enrolled_root = value.get('repo_root')
    if type(enrolled_root) is str and enrolled_root != wanted_receipt['repo_root']:
        # A receipt shared by linked worktrees must still enroll a checkout of
        # this repository that uses this exact hook directory.
        enrolled = canonical(Path(enrolled_root))
        if (_git_metadata_dirs(enrolled)[1] != _git_metadata_dirs(repo_root)[1]
                or effective_hooks_dir(enrolled) != hooks_dir):
            raise InstallationMismatch('receipt belongs to a different repository or hook directory')
        wanted_hook, wanted_receipt = expected(
            enrolled, framework_root, expected_repository_id, adopted_config_sha256,
        )
    if value != wanted_receipt:
        raise InstallationMismatch('missing, stale or mismatched receipt identity')
    if read(hook) != wanted_hook:
        raise InstallationMismatch('installed hook changed')
    return wanted_receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for mode in ('prepare', 'verify'):
        p = commands.add_parser(mode)
        p.add_argument('--repo-root', type=Path, required=True)
        p.add_argument('--framework-root', type=Path, required=True)
        p.add_argument('--repository-id', required=True)
        p.add_argument('--adopted-config-sha256', required=True)
        if mode == 'prepare':
            p.add_argument('--output', type=Path, required=True)
        else:
            p.add_argument('--expected-repository-id', required=True)
            p.add_argument('--hook', type=Path, required=True)
            p.add_argument('--receipt', type=Path, required=True)
    args = vars(parser.parse_args(argv)); mode = args.pop('command')
    try:
        result = prepare(**args) if mode == 'prepare' else verify(**args)
    except (InstallationMismatch, OSError) as exc:
        print(json.dumps(dict(result='INSTALLATION_MISMATCH', reason=str(exc))))
        return 1
    print(json.dumps(dict(result='P5_PROFILE_PREPARED' if mode=='prepare' else 'P5_INSTALLATION_MATCH',
                         receipt_sha256=result['receipt_sha256'])))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
