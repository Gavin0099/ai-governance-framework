"""Product entry for F-7. Opt-ins are supplied by the caller, never inferred from a successful install."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import errno
from functools import partial
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import mkdtemp

from governance_tools import external_governance_submodule_updater as backend
from governance_tools import f7_full_update as f7
from governance_tools import hook_installer as hooks
from governance_tools import hook_infra_installer as infra
from governance_tools.f7_hook_safety import hook_conflicts
from governance_tools.f7_platforms import CODEX_TOML_UNAVAILABLE, capability_catalog, reconcile
from governance_tools.pre_push_installation_integrity import effective_hooks_dir

_ERROR = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)
_OFFICIAL = {"https://github.com/gavin0099/ai-governance-framework",
             "git@github.com:gavin0099/ai-governance-framework",
             "ssh://git@github.com/gavin0099/ai-governance-framework"}


def _git(root, *args):
    code, out, err = f7._git(root, list(args))
    if code:
        raise ValueError(err or f"git {args[0]} failed")
    return out


def _registration(repo, path):
    key = _git(repo, "config", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$")
    names = [line.partition(" ")[0][:-5] for line in key.splitlines() if line.partition(" ")[2] == path]
    if len(names) != 1:
        raise ValueError("Ambiguous or missing framework registration")
    declared = _git(repo, "config", "--file", ".gitmodules", "--get", names[0] + ".url")
    return names[0], declared


def _source(repo, path, remote):
    _, declared = _registration(repo, path)
    actual = _git(repo / path, "remote", "get-url", remote)
    for url in (declared, actual):
        if url.casefold().rstrip("/").removesuffix(".git") not in _OFFICIAL:
            raise ValueError("Framework source is not the approved upstream; preserve local settings")
    return declared, actual


def _targets(values):
    result = {}
    for item in values:
        platform, sep, names = item.partition(":")
        caps = set(names.split(","))
        if not sep or platform not in infra.LOCATIONS or not caps <= set(infra.CAPS):
            raise ValueError(f"Unknown platform or capability: {item}")
        result[platform] = sorted(set(result.get(platform, [])) | caps)
    return result


def _stored_selection(entries):
    if not isinstance(entries, dict) or any(
        not isinstance(names, list) or not all(isinstance(n, str) for n in names)
        for names in entries.values()
    ):
        raise ValueError("Invalid saved F-7 target list")
    return _targets(f"{name}:{','.join(caps)}" for name, caps in entries.items())


def _scope(repo, hook_dir):
    from governance_tools.external_tree_inventory_guard import IDENTITY_CONFIG_REL
    paths = {repo / p for p in backend.SUBMODULE_APPLY_MUTATION_ALLOWLIST}
    paths.add(repo / IDENTITY_CONFIG_REL)
    paths.update(repo / p for p, _ in hooks.AGENT_CONTRACT_TARGETS)
    paths.update(repo / p for _, p, _ in hooks.COPILOT_LIFECYCLE_FILES)
    paths.update((repo / hooks.MANAGED_MANIFEST_REL, repo / ".github/copilot-instructions.md",
                  repo / ".gitmodules", repo / ".claude/settings.local.json", repo / ".codex/config.toml"))
    paths.update(hook_dir / name for name in (*hooks.HOOK_NAMES, "ai-governance-framework-root"))
    paths.update(repo / name for name in infra.LOCATIONS.values())
    paths.update(repo / ".git" / f"ai-governance-memory-delivery-{p}" for p in infra.LOCATIONS)
    return sorted(paths)


def _snapshot(repo, paths):
    result = {}
    for path in paths:
        if path.resolve() != path or not path.is_relative_to(repo):
            raise ValueError(f"Managed path is redirected or shared: {path}")
        try:
            result[path.relative_to(repo).as_posix()] = sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            result[path.relative_to(repo).as_posix()] = None
    return result


def _identity(repo, framework, hook_dir):
    return dict(root=str(repo), branch=_git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
                head=_git(repo, "rev-parse", "HEAD"), framework=str(framework),
                revision=_git(framework, "rev-parse", "HEAD"), hooks=str(hook_dir),
                gitlink=_git(repo, "ls-files", "--stage", "--", framework.relative_to(repo).as_posix())
                if framework.is_relative_to(repo) else None)


def _read(path):
    if path.resolve() != path:
        raise ValueError("Redirected receipt or audit input")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


@contextmanager
def _exclusive(folder):
    lock = folder / "agf-adoption.lock"
    try:
        stream = lock.open("xb")
    except FileExistsError as exc:
        raise ValueError("Concurrent or interrupted F-7. Check the active owner and backup before retrying.") from exc
    try:
        with stream:
            stream.write(str(os.getpid()).encode())
        yield
    finally:
        lock.unlink()


def _backup(repo, files, identity, *, git_dir=None):
    # No automatic tree reset. Only the original file bytes are copied here.
    folder = Path(mkdtemp(prefix="agf-before-", dir=git_dir or repo / ".git"))
    for name, digest in files.items():
        if digest:
            data = (repo / name).read_bytes()
            if sha256(data).hexdigest() != digest:
                raise ValueError(f"Changed during backup: {name}")
            target = folder / "original" / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(data)
    (folder / "before.json").write_text(json.dumps(dict(identity=identity, files=files)), encoding="utf-8")
    return folder


def _record(path, data):
    temporary = path.with_suffix(".new")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def _init_missing(repo, path, args):
    """Only the committed gitlink on an explicitly authorized first checkout."""
    backend._require_safe_hook_mutation_authority(repo)
    backend._require_no_initial_staged_files(repo)
    if _git(repo, "status", "--porcelain", "--", ".gitmodules", path):
        raise ValueError("Uncommitted registration or non-empty checkout")
    name, url = _registration(repo, path)
    section = name.removeprefix("submodule.")
    if section != path or any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError("Unexpected submodule identity")
    if url != "https://github.com/Gavin0099/ai-governance-framework.git":
        raise ValueError("Unapproved submodule initialization URL")
    code, local_url, _ = f7._git(repo, ["config", "--get", name + ".url"])
    if code not in (0, 1) or (code == 0 and local_url != url):
        raise ValueError("Submodule URL override conflicts with registration")
    if _git(repo, "ls-remote", "--get-url", url) != url:
        raise ValueError("Submodule URL would be rewritten")
    modules = backend._git_dir(repo) / "modules" / path
    if modules.resolve() != modules or modules.exists() or ((repo / path).exists() and any((repo / path).iterdir())):
        raise ValueError("Existing module data requires review")
    entry = _git(repo, "ls-tree", "HEAD", "--", path)
    if not entry.startswith("160000 commit ") or not entry.endswith("\t" + path):
        raise ValueError("No exact committed framework gitlink")
    if args.target_ref or args.fetch_remote != "origin" or args.fetch_ref != "main":
        raise ValueError("Initial checkout requires the approved main source")
    remote = _git(repo, "ls-remote", url, "refs/heads/main").split()
    tool = Path(__file__).resolve().parent.parent
    if not remote or remote[0] != _git(tool, "rev-parse", "HEAD"):
        raise ValueError("Use the approved current updater for initialization")
    if hook_conflicts(repo, tool):
        raise ValueError("Preserve existing Git hooks before initializing")
    with _exclusive(backend._git_dir(repo)):
        _git(repo, "submodule", "update", "--init", "--checkout", "--", path)
    if _git(repo / path, "rev-parse", "HEAD") != entry.split()[2]:
        raise ValueError("Initial checkout did not reach the declared pin")


def _registered_primary(repo):
    """Verify the registered primary tree, including a separate Git directory."""
    from governance_tools.codex_hook_trust_status import _main_worktree_root

    common = backend._git_common_dir(repo)
    try:
        first = _git(repo, "worktree", "list", "--porcelain", "-z").partition("\0")[0]
    except _ERROR:
        first = ""
    registered = first.removeprefix("worktree ") if first.startswith("worktree ") else None
    for candidate in (registered, _main_worktree_root(repo, common)):
        if candidate is None:
            continue
        try:
            primary = Path(candidate).resolve(strict=True)
            if (Path(_git(primary, "rev-parse", "--show-toplevel")).resolve() == primary
                    and backend._git_dir(primary) == common == backend._git_common_dir(primary)):
                return primary
        except _ERROR:
            continue
    return None


def _linked_status_command(repo, path=None):
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(repo)]
    if path is None:
        return [*command, "status", "--short"]
    return [*command, "submodule", "status", "--", path]


def _format_recovery_command(argv):
    if os.name != "nt":
        return shlex.join(argv)
    return argv[0] + " " + " ".join("'" + arg.replace("'", "''") + "'" for arg in argv[1:])


class _LinkedWorktreeBlocked(ValueError):
    def __init__(self, repo, path=None, *, uninitialized=False):
        primary = _registered_primary(repo)
        current = _linked_status_command(repo, path)
        primary_status = None
        if primary is not None:
            primary_path = path if path in backend._governance_submodule_paths_from_gitmodules(primary) else None
            primary_status = _linked_status_command(primary, primary_path)
        self.recovery = {
            "linked_tree": str(repo), "primary_tree": str(primary) if primary else None,
            "submodule_path": path, "submodule_initialized": None if path is None else not uninitialized,
            "linked_status_command": current, "primary_status_command": primary_status,
        }
        reason = ("The framework submodule is uninitialized in this linked worktree. " if uninitialized else "")
        reason += "Shared Git settings require an approved primary worktree or independent clone."
        if primary_status:
            reason += "\nRead-only primary check: " + _format_recovery_command(primary_status)
        else:
            reason += "\nNo primary worktree could be verified."
        reason += "\nRead-only linked check: " + _format_recovery_command(current)
        super().__init__(reason)


def _locate(args):
    repo = Path(_git(args.repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    paths = backend._governance_submodule_paths_from_gitmodules(repo)
    if len(paths) > 1:
        raise ValueError(f"Ambiguous AGF roots: {paths}")
    if paths:
        path = paths[0]
        if args.submodule_path not in ("ai-governance-framework", path):
            raise ValueError("Requested checkout is not the registered AGF path")
        framework = repo / path
        if framework.resolve() != framework or not framework.is_relative_to(repo) or framework == repo:
            raise ValueError("Framework path is redirected")
        if (not backend._is_initialized_git_checkout(framework)
                and backend._git_dir(repo) != backend._git_common_dir(repo)):
            raise _LinkedWorktreeBlocked(repo, path, uninitialized=True)
        if (not args.status and args.apply and getattr(args, "init_missing", False)
                and not backend._is_initialized_git_checkout(framework)):
            _init_missing(repo, path, args)
        backend._require_initialized_git_checkout(framework)
        return repo, path, framework
    if f7.classify_repo(repo) != "external_contract_repo":
        raise ValueError("Missing registered AGF source or external contract. Inspect .gitmodules before updating.")
    return repo, None, args.framework_root.resolve()


def _active_inputs(repo, framework, paths, hook_dir):
    return _identity(repo, framework, hook_dir), _snapshot(repo, paths)


def _check_base(repo, framework, paths, hook_dir, identity, snapshot, path, args, sources):
    backend._require_safe_hook_mutation_authority(repo)
    if hook_dir != effective_hooks_dir(repo, safe_directory=True):
        raise ValueError("Hook destination changed after preview")
    if _active_inputs(repo, framework, paths, hook_dir) != (identity, snapshot):
        raise ValueError("Worktree changed after preview. Preview again.")
    if path and _source(repo, path, args.fetch_remote) != sources:
        raise ValueError("Remote changed after preview")
    if f7._has_staged_changes(repo):
        raise ValueError("Staged changes are outside this update")
    if path:
        backend._require_clean_nested(framework)
    conflicts = hook_conflicts(repo, framework)
    if conflicts:
        raise ValueError("; ".join(conflicts))


def _select(repo, framework, path, args):
    current = _git(framework, "rev-parse", "HEAD")
    if args.status:
        return current, "local", None
    if path:
        if args.fetch_remote.startswith("-") or args.fetch_ref.startswith("-"):
            raise ValueError("Invalid remote name or ref")
        sources = _source(repo, path, args.fetch_remote)
        target, source = backend._resolve_target_head(
            framework, target_ref=args.target_ref or f"{args.fetch_remote}/{args.fetch_ref}",
            explicit_target=args.target_ref is not None, fetch_remote=args.fetch_remote,
            fetch_ref=args.fetch_ref, dry_run=True)
        if source == "local_tracking_ref_fallback" and args.apply:
            raise ValueError("Offline; cannot confirm latest upstream")
        return target, source, sources
    return current, "external_contract", None


def _matches_base(state, identity, snapshot, selected):
    if identity["revision"] != selected or state.get("identity") != identity or not state.get("base_ok"):
        return False
    # Runtime configuration is independently inspected on every invocation.
    return state.get("base_files") == _base_files(snapshot)


def _base_files(snapshot):
    return {k: v for k, v in snapshot.items() if k not in infra.LOCATIONS.values()
            and not k.startswith(".git/ai-governance-memory-delivery-")}


def _approved_plan(args):
    """The SHA comes from the current operator, never a receipt or the product."""
    path = getattr(args, "approved_preview", None)
    digest = getattr(args, "approved_preview_sha256", None)
    if path is None and digest is None:
        return None
    if not path or not digest or getattr(args, "runtime_authority", None) is not None:
        raise ValueError("Use one approved preview with its independently authorized SHA-256")
    path = path.absolute()
    if path.resolve() != path or not path.is_file():
        raise ValueError("An approved preview must be a regular non-redirected file")
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("Approved preview changed or was revoked")
    from governance_tools.mission_grant import _unique_json
    plan = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_json)
    if (not isinstance(plan, dict) or plan.get("status") != "preview" or plan.get("conflicts") != []
            or plan.get("goal_source") not in ("caller", "controller")
            or not isinstance(plan.get("preview"), dict) or not plan.get("targets")):
        raise ValueError("Expected an authorized F-7 preview, not history or an apply result")
    return plan


def _resolve_grants(args, catalog, identity, selected, plan):
    """Ask only the active controller. An omitted permission cannot be inferred."""
    check = getattr(args, "runtime_authority", None)
    if plan is None and check is None:
        return _targets(args.authorize), _targets(args.disable)
    if args.authorize or args.status or getattr(args, "init_missing", False):
        raise ValueError("Conflicting sources of installation authority")
    disabled = _targets(args.disable)
    if plan is not None:
        if (plan.get("identity") != identity or plan.get("target") != selected
                or plan.get("catalog") != catalog or plan.get("tool_revision") != selected):
            raise ValueError("Approved preview scope or target changed. Preview again.")
        for platform, names in _stored_selection(plan.get("disabled")).items():
            disabled[platform] = sorted(set(disabled.get(platform, [])) | set(names))
        return _stored_selection(plan["targets"]), disabled
    targets = {}
    for platform, definitions in catalog.items():
        for cap, definition in definitions.items():
            if definition["classification"] != "supported" or cap in disabled.get(platform, ()):
                continue
            # This is a live permission check, not a hook from the target checkout.
            allowed = check(dict(identity), selected, platform, cap)
            if type(allowed) is not bool:
                raise ValueError("Expected an explicit boolean from the runtime authority")
            if allowed:
                targets.setdefault(platform, []).append(cap)
    return {k: sorted(v) for k, v in targets.items()}, disabled


def _local_configuration_path(repo, name):
    return (name in infra.LOCATIONS.values() and not _git(repo, "ls-files", "--", name)
            and f7._git(repo, ["check-ignore", "-q", "--", name])[0] == 0)


def _pinned_revision(repo, path, selected):
    return (_git(repo, "ls-files", "--stage", "-z", "--", path) == f"160000 {selected} 0\t{path}\0"
            and _git(repo, "ls-tree", "-z", "HEAD", "--", path) == f"160000 commit {selected}\t{path}\0")


def _linked_local_inputs(repo, path, framework, identity, selected, git_dir, files, args, sources):
    """Prove the linked worktree and each write destination without touching shared Git state."""
    dot_git = repo / ".git"
    reverse = git_dir / "gitdir"
    worktrees = backend._git_common_dir(repo) / "worktrees"
    if (worktrees.resolve() != worktrees or git_dir.parent != worktrees
            or backend._git_dir(repo) != git_dir or not dot_git.is_file() or dot_git.resolve() != dot_git
            or reverse.resolve() != reverse
            or (git_dir / reverse.read_text(encoding="utf-8").strip()).resolve() != dot_git
            or Path(_git(repo, "rev-parse", "--show-toplevel")).resolve() != repo):
        raise ValueError("Cannot verify the linked worktree's private Git directory")
    if (framework.resolve() != framework
            or Path(_git(framework, "rev-parse", "--show-toplevel")).resolve() != framework
            or _identity(repo, framework, effective_hooks_dir(repo, safe_directory=True)) != identity
            or identity["revision"] != selected
            or not _pinned_revision(repo, path, selected)):
        raise ValueError("Linked recovery requires the selected revision at the registered, committed framework pin")
    if f7._has_staged_changes(repo) or _git(repo, "diff", "HEAD", "--name-only", "--", ".gitmodules"):
        raise ValueError("Existing staged changes or framework registration edits are protected")
    entries = _git(framework, "ls-files", "-v", "-z").rstrip("\0").split("\0")
    if any(entry[:1].islower() or entry.startswith("S ") for entry in entries):
        raise ValueError("Framework index flags hide tracked files; use a verifiable framework checkout")
    backend._require_clean_nested(framework)
    tracked = {entry[2:] for entry in entries}
    for script in infra.SCRIPTS:
        adapter = framework / script
        if adapter.resolve() != adapter or (adapter.exists() and (script not in tracked or not adapter.is_file())):
            raise ValueError(f"Framework adapter must be a tracked, non-redirected regular file: {script}")
    if _source(repo, path, args.fetch_remote) != sources:
        raise ValueError("Framework source changed after inspection")
    for name in files:
        if not _local_configuration_path(repo, name):
            raise ValueError(f"Linked recovery may write only ignored, untracked worktree configuration: {name}")
    return _snapshot(repo, [repo / name for name in files])


def _recover_linked(args, out, repo, path, framework, identity, selected, sources, targets,
                    options, preview, approved, recheck_grants):
    if not path or getattr(args, "init_missing", False):
        raise _LinkedWorktreeBlocked(repo, path)
    git_dir = backend._git_dir(repo)
    protected = [name for name in preview["planned_files"] if not _local_configuration_path(repo, name)]
    if protected:
        options = {**options, "protected_paths": protected}
        preview = reconcile(repo, framework, targets, **options)
        out.update(preview=preview, configuration=preview)
    files = preview["planned_files"]

    def current_inputs():
        return _linked_local_inputs(repo, path, framework, identity, selected, git_dir, files, args, sources)

    snapshot = current_inputs()
    fingerprint = sha256(json.dumps([str(git_dir), snapshot], sort_keys=True).encode()).hexdigest()
    out.update(managed_paths=list(snapshot), managed_fingerprint=fingerprint, conflicts=[],
               local_recovery={"status": "preview", "shared_update": "blocked", "pin_verified": True,
                               "protected_files": protected})
    out["planned_write_targets"] = {name: row["write_goals"] for name, row in preview["platforms"].items()
                                    if row["write_goals"]}
    if approved is not None and (approved.get("managed_fingerprint") != fingerprint
                                or approved["preview"].get("fingerprint") != preview["fingerprint"]):
        raise ValueError("Worktree or platform inputs changed since approval. Preview again.")
    if not args.apply:
        out["status"] = "preview"
        return
    out["status"] = "partial"
    out["changed"] = []
    if not targets:
        out["local_recovery"]["status"] = "authorization_required"
        return
    if not files:
        out["local_recovery"]["status"] = "already_configured" if preview["complete"] else "incomplete"
        return

    def guard_write():
        recheck_grants()
        current_inputs()

    def record_authorized_write(platform):
        out["write_targets"][platform] = out["planned_write_targets"][platform]

    with _exclusive(git_dir):
        recheck_grants()
        if current_inputs() != snapshot:
            raise ValueError("Worktree configuration changed after preview. Preview again.")
        out["backup"] = str(_backup(repo, snapshot, identity, git_dir=git_dir))
        result = reconcile(repo, framework, targets, apply=True, before_write=guard_write,
                           expected_fingerprint=preview["fingerprint"], on_write_authorized=record_authorized_write,
                           **options)
        out["configuration"] = result
        out["changed"] = result["changed_files"]
        out["local_recovery"]["status"] = "configured" if result["complete"] else "incomplete"


def _execute(args, out):
    if args.codex_lifecycle:
        raise ValueError("The legacy --codex-lifecycle switch cannot override adoption targets or exclusions")
    from governance_tools.f7_adoption_report import common_catalog
    # The catalog is independent of all observations and the worker profile.
    out["common_targets"] = common_catalog()
    out["catalog"] = capability_catalog()
    approved = _approved_plan(args)
    out["write_targets"] = {}
    # Reject malformed caller choices before any optional initialization.
    _targets(args.authorize)
    _targets(args.disable)
    repo, path, framework = _locate(args)
    hook_dir = effective_hooks_dir(repo, safe_directory=True)
    linked = backend._git_dir(repo) != backend._git_common_dir(repo)
    selected, source, sources = _select(repo, framework, path, args)
    tool = Path(__file__).resolve().parent.parent
    tool_version = _git(tool, "rev-parse", "HEAD")
    # The executing candidate must correspond to the selected upstream, not an
    # older copy imported before fast-forward. A local patch is disclosed by F-7.
    if not args.status and selected != tool_version:
        raise ValueError(f"Run the approved updater at {selected}; executing checkout is {tool_version}")
    state_file = backend._git_dir(repo) / "agf-adoption.json"
    state = _read(state_file)
    identity = _identity(repo, framework, hook_dir)
    targets, disabled = _resolve_grants(args, out["catalog"], identity, selected, approved)
    out["goal_source"] = ("approved_preview" if approved else
                          "controller" if getattr(args, "runtime_authority", None) is not None else
                          "caller" if targets or disabled else "none")

    def recheck_grants():
        fresh = _approved_plan(args)
        if _resolve_grants(args, out["catalog"], identity, selected, fresh) != (targets, disabled):
            raise ValueError("Runtime authorization changed; preview again")

    if state:
        previous = state.get("identity")
        if not isinstance(previous, dict):
            raise ValueError("Missing worktree identity in local F-7 checkpoint")
        stale = [key for key in identity if previous.get(key) != identity[key]]
        old_targets = _stored_selection(state.get("targets", {}))
        old_disabled = _stored_selection(state.get("disabled", {}))
        out["previous_goal"] = {"targets": old_targets, "disabled": old_disabled, "stale": stale}
        if args.status and not args.authorize and not args.disable:
            # Re-check the prior goal locally. Never inherit a previous result,
            # native trust, or a grant to write from this diagnostic.
            targets, disabled = old_targets, old_disabled
            out["goal_source"] = "historical_checkpoint"
    primary = _registered_primary(repo) if linked else repo
    out.update(identity=identity, target=selected, source=source, linked=linked,
               main_tree=str(primary) if primary else None,
               repo_role="submodule_consumer" if path else "external_contract_repo",
               tool_provenance=f7._tool_provenance(),
               tool_revision=tool_version, targets=targets, disabled=disabled)
    options = {"disabled": disabled}
    out["independent_targets"] = bool(
        out["goal_source"] == "controller" or getattr(args, "independent_targets", False)
        or (approved and (approved["goal_source"] == "controller" or approved.get("independent_targets") is True))
    )
    if out["independent_targets"]:
        options["independent"] = True
    if args.status:
        options["allow_plan"] = False
    if getattr(args, "codex_schema", False):
        options["codex_schema"] = True
    preview_options = options
    if path and not linked and not args.status and identity["revision"] != selected:
        # The selected updater already has the target adapters. Bind commands
        # to the consumer path, then verify there after the base fast-forward.
        preview_options = {**options, "adapter_root": tool}
    preview = reconcile(repo, framework, targets, **preview_options)
    out["preview"] = preview
    out["configuration"] = preview
    if args.status:
        out["status"] = "local_only"
        if path:
            out["local_pin_matches"] = (_pinned_revision(repo, path, selected)
                                        and Path(_git(framework, "rev-parse", "--show-toplevel")).resolve() == framework)
        out["f7_summary"] = f7._governance_maturity_stage(repo, framework)
        return
    codex_parser_block = ("codex" in targets
                          and preview["platforms"]["codex"]["reason"] == CODEX_TOML_UNAVAILABLE)
    if codex_parser_block and (not args.apply or set(targets) == {"codex"}):
        out["f7_summary"] = f7._governance_maturity_stage(repo, framework)
        raise ValueError(CODEX_TOML_UNAVAILABLE)
    if linked:
        _recover_linked(args, out, repo, path, framework, identity, selected, sources, targets,
                        options, preview, approved, recheck_grants)
        return
    paths = _scope(repo, hook_dir)
    snapshot = _snapshot(repo, paths)
    out["managed_paths"] = list(snapshot)
    out["managed_fingerprint"] = sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    if approved is not None and (
            approved.get("managed_fingerprint") != out["managed_fingerprint"]
            or approved["preview"].get("fingerprint") != preview["fingerprint"]):
        raise ValueError("Product or platform inputs changed since approval. Preview again.")
    kwargs = dict(repo_root=repo, framework_root=framework if not path else tool,
                  submodule_path=path or args.submodule_path, target_ref=args.target_ref,
                  fetch_remote=args.fetch_remote, fetch_ref=args.fetch_ref)
    base_current = _matches_base(state, identity, snapshot, selected)
    out["base_reused"] = base_current
    if args.apply and not targets:
        out["authorization_note"] = "No optional runtime capabilities authorized; base surfaces only."
    resume_submodule = bool(path and base_current)
    plan = None
    if resume_submodule:
        # A new base preflight would treat the checkpoint's own unstaged
        # gitlink and instruction changes as foreign work.
        out["framework_status"] = state.get("framework_status", f7.NOT_VERIFIED)
        out["f7_summary"] = f7._governance_maturity_stage(repo, framework)
    else:
        plan = f7.run_f7_full_update(**kwargs)
        out["f7"] = asdict(plan)
    base_blocked = plan is not None and (not plan.ok or plan.f7_final_status == f7.BLOCKED)
    out["conflicts"] = hook_conflicts(repo, framework)
    if args.apply and path and not base_blocked and plan is not None:
        if plan.details.get("submodule_backend", {}).get("target_head") != selected:
            raise ValueError("Target changed during preview")
    if path and not base_blocked and not resume_submodule and not _pinned_revision(repo, path, identity["revision"]):
        raise ValueError("The framework checkout must match the committed gitlink or a verified F-7 checkpoint")
    if not args.apply:
        out["status"] = "blocked" if base_blocked else "preview"
        return
    if not path and args.target_ref:
        raise ValueError("External contract updates require the approved framework checkout")
    if out["conflicts"]:
        raise ValueError("; ".join(out["conflicts"]))
    if base_blocked:
        raise ValueError("; ".join(plan.errors) or "F-7 preflight blocked")
    if f7._has_staged_changes(repo):
        raise ValueError("Existing staged work is protected")
    if not base_current:
        managed = [name for name in _base_files(snapshot) if not name.startswith(".git/")]
        if _snapshot(repo, paths) != snapshot:
            raise ValueError("Worktree changed after preview. Preview again.")
        dirty = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", *managed)
        if dirty:
            raise ValueError(f"Preserve existing managed changes before applying: {dirty}")
    with _exclusive(state_file.parent):
        recheck_grants()
        if resume_submodule and _select(repo, framework, path, args)[0] != selected:
            raise ValueError("Target changed during preview")
        _check_base(repo, framework, paths, hook_dir, identity, snapshot, path, args, sources)
        if preview["fingerprint"] != reconcile(repo, framework, targets, **preview_options)["fingerprint"]:
            raise ValueError("Platform inputs changed after preview")
        if _read(state_file) != state:
            raise ValueError("A different F-7 run finished during preview")
        if not base_current or preview["planned_files"]:
            out["backup"] = str(_backup(repo, snapshot, identity))
        if not base_current:
            def guard(precheck):
                recheck_grants()
                _check_base(repo, framework, paths, hook_dir, identity, snapshot, path, args, sources)
                if path and precheck.get("source_revision") != selected:
                    raise ValueError("Target unavailable or changed after preview")
            base = f7.run_f7_full_update(**kwargs, apply=True, expected_target=selected if path else None,
                                         precheck_observer=guard)
            out["f7"] = asdict(base)
            if not base.ok or base.f7_final_status == f7.BLOCKED:
                raise ValueError("; ".join(base.errors) or "Base update blocked; inspect backup")
        after, saved = _active_inputs(repo, framework, paths, hook_dir)
        if after["revision"] != selected:
            raise ValueError("Framework did not reach the selected revision")
        out["after"] = after
        if any(identity[k] != after[k] for k in identity if k != "revision"):
            raise ValueError("Product worktree or index changed during the base update")
        if path and _source(repo, path, args.fetch_remote) != sources:
            raise ValueError("Source changed during base update")
        # A preview can describe the same revision as current while the last
        # apply still has incomplete base stages.
        framework_status = (state.get("framework_status", f7.NOT_VERIFIED) if base_current
                            else out["f7"]["f7_final_status"])
        record = dict(identity=after, base_files=_base_files(saved), base_ok=True,
                      framework_status=framework_status,
                      targets=targets, disabled=disabled)
        # Save the successful base checkpoint before optional writes, so re-entry
        # can inspect the remaining differences without rewriting a dirty lock.
        if record != state and (targets or disabled or not state):
            _record(state_file, record)
        else:
            record = state
        protected = set(infra.LOCATIONS.values()) | {".claude/settings.local.json", ".codex/config.toml"}
        for name in protected | set(preview["planned_files"]):
            if saved[name] != snapshot[name]:
                raise ValueError(f"Concurrent configuration change: {name}. Run a new preview.")
        if _read(state_file) != record:
            raise ValueError("Concurrent checkpoint modification")
        recheck_grants()
        out["write_targets"] = {k: v["write_goals"] for k, v in preview["platforms"].items()
                                if v.get("write_goals")}
        result = reconcile(repo, framework, targets, apply=True, before_write=recheck_grants,
                           expected_fingerprint=preview["fingerprint"], **options)
        out["configuration"] = result
        out["status"] = "configured" if result["complete"] else "incomplete"
        out["changed"] = [key for key, value in _snapshot(repo, paths).items() if snapshot[key] != value]
        if path and identity["revision"] != after["revision"]:
            out["changed"].append(path)
        out["framework_status"] = framework_status
        if out["framework_status"] not in {"completed", "full_update_completed", "already_current", "updated"}:
            out["status"] = "partial"


def run(args):
    # Avoid a stat-cache refresh of either index during inspection.
    previous = os.environ.get("GIT_OPTIONAL_LOCKS")
    try:
        os.environ["GIT_OPTIONAL_LOCKS"] = "0"
        return _run(args)
    finally:
        if previous is None:
            os.environ.pop("GIT_OPTIONAL_LOCKS", None)
        else:
            os.environ["GIT_OPTIONAL_LOCKS"] = previous


def _run(args):
    from governance_tools.f7_adoption_report import build_report
    out = {"status": "blocked"}
    try:
        _execute(args, out)
    except _LinkedWorktreeBlocked as exc:
        out.update(status="blocked", error=str(exc), linked=True,
                   main_tree=exc.recovery["primary_tree"], linked_worktree_recovery=exc.recovery)
    except _ERROR as exc:
        out.update(status="blocked", error=str(exc))
        if "local_recovery" in out:
            out["local_recovery"]["status"] = "blocked"
    if out.get("error") and out.get("backup"):
        out["recovery"] = ("Preserve the listed backup; reconcile unexpected configuration changes before resuming."
                           if "local_recovery" in out else
                           "Preserve the listed backup; reconcile unexpected base changes before resuming.")
    if out.get("linked") and not args.status:
        identity = out.get("identity")
        out["f7_summary"] = (f7._governance_maturity_stage(Path(identity["root"]), Path(identity["framework"]))
                             if identity else {"status": "not_available", "reason": out.get("error")})
        out["final_report_table_required"] = f7._build_final_report_table_required(
            f7._build_final_report_requirement(out["f7_summary"]))
    if "configuration" in out:
        try:
            identity = out.get("after", out["identity"])
            audit = _read(args.dispatch_audit.resolve()) if args.dispatch_audit else None
            projection = {**out["configuration"], "before": out["preview"],
                          "goal_source": out["goal_source"],
                          "repo_role": out["repo_role"], "target_revision": out["target"],
                          "target_root": (Path(__file__).resolve().parent.parent
                                          if out["target"] == out["tool_revision"] else Path(identity["framework"]))}
            out["report"] = build_report(Path(identity["root"]), Path(identity["framework"]),
                                         projection, audit=audit, include_codex_trust=args.status,
                                         query_codex_trust=getattr(args, "codex_hook_trust", False))
            # The inventory always counts targets within its original scope.
            # Historical goals remain visible without becoming current grants.
            out["report"]["inventory"]["goal_source"] = out["goal_source"]
            out["report"]["inventory"]["write_authorized"] = sum(map(len, out["write_targets"].values()))
            missing = [name for name, resource in out["report"]["common_resources"].items()
                       if resource["applicable"] is not False
                       and resource["installed_availability"] == "MISSING_FROM_INSTALLED"]
            out["common_gaps"] = missing
            if out["status"] == "configured" and (missing or not out["report"]["platform_configuration_complete"]):
                out["status"] = "incomplete"
        except (_ERROR + (KeyError,)) as exc:
            out.update(status="blocked", report_error=str(exc))
    return _emit(out, args.format)


def _emit(out, output_format):
    """Render one completed inspection without executing the update again."""
    output = StringIO()
    exit_code = _render(out, output_format, print=partial(print, file=output))
    report = output.getvalue()
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None)
    buffer = getattr(stream, "buffer", None)
    if encoding and buffer is not None:
        try:
            report.encode(encoding)
        except UnicodeEncodeError:
            # A redirected Windows stream can use a legacy code page. Write a
            # complete UTF-8 report without reconfiguring stdout or replaying bytes.
            remaining = memoryview(report.encode("utf-8"))
            stream.flush()
            while remaining:
                written = buffer.write(remaining)
                if written is None or written <= 0:
                    raise BlockingIOError(errno.EAGAIN, "F-7 report output made no progress")
                remaining = remaining[written:]
            stream.flush()
            return exit_code
    stream.write(report)
    return exit_code


def _render(out, output_format, *, print):
    from governance_tools.f7_adoption_report import format_report

    if output_format == "json":
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        labels = {"configured": "核准項已配置，實際生效待查", "partial": "僅部分完成，請核對框架狀態",
                  "blocked": "受阻", "local_only": "本機唯讀查詢，未確認遠端最新版",
                  "preview": "更新預覽", "incomplete": "導入未完成，請核對共用資源及核准配置"}
        print("AGF 本機導入結果", labels[out["status"]], out.get("identity", {}).get("root", ""))
        if out.get("previous_goal", {}).get("stale"):
            print("環境已變更，舊目標僅供對照。授權、載入與生效狀態需重新確認。")
        if "after" in out:
            print("套用後版本", out["after"]["revision"], "未提交，未發布")
        for reason in out.get("conflicts", []):
            print("設定衝突", reason)
        print("檢查起始版本", out.get("identity", {}).get("revision", "未知"), "目標版本", out.get("target", "未知"))
        if out.get("tool_provenance", {}).get("executing_worktree_dirty"):
            print("執行工具含未提交變更，無法以版本號單獨證明功能已發布。")
        if out.get("linked") and "linked_worktree_recovery" not in out:
            print("此樹共用 Git 設定。可在核准的主工作樹或獨立副本操作。主樹", out["main_tree"] or "未能核實")
        if "local_recovery" in out:
            states = {"preview": "唯讀預覽", "authorization_required": "等待本工作樹的現行授權",
                      "already_configured": "核准項設定已符合", "configured": "已補齊核准的本機設定",
                      "incomplete": "仍有設定缺口", "blocked": "無法安全套用"}
            print("目前工作樹", states[out["local_recovery"]["status"]], "；共用更新仍受保護。")
            if out["local_recovery"]["protected_files"]:
                print("受保護的設定路徑，請在核准的主工作樹或獨立副本處理",
                      ", ".join(out["local_recovery"]["protected_files"]))
        if "local_pin_matches" in out:
            print("本機框架版本與已提交及暫存區的 gitlink", "一致" if out["local_pin_matches"] else "不一致")
        if "report" in out:
            print("\n".join(format_report(out["report"])))
        if out.get("status") == "partial" and out.get("framework_status") == "partially_updated":
            print("框架尚有未完成項目。請核對下方版本帳本及導入表。")
        for field in ("error", "report_error", "backup", "recovery", "authorization_note"):
            if field in out:
                print(field, out[field])
        if "f7" in out:
            print(f7.format_human(f7.F7Result(**out["f7"])))
        if "f7_summary" in out:
            print("\n".join(f7._format_governance_maturity_stage(out["f7_summary"])))
        if out.get("final_report_table_required", {}).get("status") == "not_available":
            print("導入表無法取得（human_readable_adoption_summary: NOT REPORTED）")
            print("update_report_complete=false, completion_claim_allowed=false")
        if "identity" in out:
            print("在此產品重查可說「檢查這個 Repo 的 AGF 狀態」。查詢不重新派工。")
    return int(out["status"] in ("blocked", "incomplete", "partial") or bool(out.get("conflicts")))
