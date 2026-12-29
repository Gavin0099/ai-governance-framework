from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from governance_tools.framework_versioning import current_framework_release
from governance_tools.hook_installer import HOOK_NAMES, _framework_root_config_value
from governance_tools.hook_install_validator import _vscode_hook_config_safe
from governance_tools.composed_hook import (
    CompositionError, atomic_write_hook, declared_fragment, expected_hook, normalized,
)
from governance_tools.governance_maturity_summary import (
    build_governance_maturity_summary,
    summary_to_dict as governance_maturity_summary_to_dict,
)
from governance_tools.governance_update_reporting import (
    build_ai_governance_update_result as _build_ai_governance_update_result,
    build_final_report_requirement as _build_final_report_requirement,
    build_final_report_table_required as _build_final_report_table_required,
    format_ai_governance_update_result as _format_ai_governance_update_result,
    format_final_report_requirement as _format_final_report_requirement,
    format_governance_maturity_stage as _format_governance_maturity_stage,
    print_console_safe as _print_console_safe,
)
from governance_tools.pre_push_installation_integrity import effective_hooks_dir
from governance_tools.protected_base_sync import (
    BASELINE_RELATIVE_PATH as PROTECTED_BASELINE_RELATIVE_PATH,
    BLOCKING_STATUSES as PROTECTED_SYNC_BLOCKING_STATUSES,
    UNPROTECTED_STATUS as PROTECTED_UNPROTECTED_STATUS,
    format_protected_hash_sync,
    inspect_pending_journal as inspect_protected_sync_journal,
    preflight_protected_agents_base,
    protected_sync_hold_message,
    sync_protected_agents_base,
)
from governance_tools.update_receipt import (
    RECEIPT_RELATIVE_PATH,
    skipped_update_receipt,
    write_update_receipt,
)


DEFAULT_SUBMODULE_PATH = "ai-governance-framework"
KNOWN_SUBMODULE_PATHS = (DEFAULT_SUBMODULE_PATH, ".ai-governance-framework")
FRESH_TARGET_SOURCES = {"fresh_remote_ls_remote", "fresh_remote_fetch_head"}
GOVERNANCE_SUBMODULE_URL_NAMES = ("ai-governance-framework",)
FRAMEWORK_LOCK_RELATIVE_PATH = Path("governance") / "framework.lock.json"
SUBMODULE_APPLY_MUTATION_ALLOWLIST = (
    ".gitignore",
    "AGENTS.base.md",
    "AGENTS.md",
    RECEIPT_RELATIVE_PATH,
    FRAMEWORK_LOCK_RELATIVE_PATH.as_posix(),
    # F-J: the controlled AGENTS.base.md replacement rewrites exactly one line
    # (sha256.AGENTS.base.md) of this file; see protected_base_sync.
    PROTECTED_BASELINE_RELATIVE_PATH,
)


def _fresh_upstream_verified(target_source: str) -> bool:
    return target_source in FRESH_TARGET_SOURCES


def _target_claim_boundary(target_source: str) -> str:
    if _fresh_upstream_verified(target_source):
        return "fresh upstream target verified; already_current/updated claims are allowed"
    if target_source == "local_tracking_ref_fallback":
        return (
            "target resolved from local tracking fallback; upstream freshness was not "
            "verified, so already_current/updated must not be claimed"
        )
    if target_source == "explicit_target_ref":
        return (
            "target resolved from explicit ref without upstream fetch; latest-framework "
            "freshness was not verified"
        )
    return "target freshness was not verified"


def _framework_pointer_status(
    *,
    candidate_status: str,
    target_source: str,
) -> str:
    if candidate_status in {"already_current", "updated"} and not _fresh_upstream_verified(
        target_source
    ):
        return "not_verified"
    return candidate_status


@dataclass
class CommandResult:
    command: list[str]
    returncode: int
    stdout: str
    stderr: str


@dataclass
class UpdateResult:
    ok: bool
    mode: str
    update_mode: str
    fast_forward: bool | None
    repo: str
    submodule_path: str
    before_head: str
    target_head: str
    after_head: str
    staged_files: list[str]
    committed: bool
    commit_hash: str | None
    message: str
    errors: list[str]
    full_update_stage_report: dict[str, Any]
    final_report_requirement: dict[str, Any] = field(default_factory=dict)
    final_report_table_required: dict[str, Any] = field(default_factory=dict)
    ai_governance_update_result: dict[str, Any] = field(default_factory=dict)
    target_source: str = "not_reported"
    update_receipt: dict[str, Any] = field(
        default_factory=lambda: skipped_update_receipt("not an apply path")
    )

    def __post_init__(self) -> None:
        if not self.final_report_requirement:
            self.final_report_requirement = _build_final_report_requirement(
                self.full_update_stage_report.get("governance_maturity_summary")
            )
        if not self.final_report_table_required:
            self.final_report_table_required = _build_final_report_table_required(
                self.final_report_requirement
            )
        if not self.ai_governance_update_result:
            self.ai_governance_update_result = _build_ai_governance_update_result(
                framework_update_status=_framework_update_status_for_envelope(self),
                framework_update_source="updater",
                governance_maturity_summary=self.full_update_stage_report.get(
                    "governance_maturity_summary"
                ),
                final_report_requirement=self.final_report_requirement,
                evidence_refs=[
                    {"field": "mode", "value": self.mode},
                    {"field": "update_mode", "value": self.update_mode},
                    {"field": "target_source", "value": self.target_source},
                    {
                        "field": "full_update_stage_report.final_status",
                        "value": self.full_update_stage_report.get("final_status"),
                    },
                ],
            )
        self.ai_governance_update_result["operation_execution"] = (
            _operation_execution_for_envelope(self)
        )


def _operation_execution_for_envelope(result: UpdateResult) -> dict[str, Any]:
    execution_status = "passed" if result.ok else "failed"
    framework_update_applied = bool(
        result.mode == "apply"
        and result.before_head
        and result.after_head
        and result.before_head != result.after_head
    )
    governance_mutation_observed = bool(
        result.mode == "apply"
        and (
            result.update_receipt.get("status") == "written"
            or result.staged_files
            or result.committed
        )
    )
    if result.mode == "dry_run" and result.ok:
        meaning = "dry-run checks passed; no update was applied"
    elif result.mode == "dry_run":
        meaning = "dry-run checks failed; no update was applied"
    elif result.ok and framework_update_applied:
        meaning = "apply completed and updated the framework checkout"
    elif result.ok and result.update_mode == "already_current":
        meaning = "apply completed; the framework checkout was already current"
    elif framework_update_applied and governance_mutation_observed:
        meaning = (
            "apply failed after framework and governance mutations were observed; "
            "inspect and reconcile the working tree"
        )
    elif framework_update_applied:
        meaning = (
            "apply failed after the framework checkout changed; inspect and reconcile "
            "the working tree"
        )
    elif governance_mutation_observed:
        meaning = (
            "apply failed after governance mutations were observed; inspect and "
            "reconcile the working tree"
        )
    else:
        meaning = "apply did not complete; inspect the working tree before retrying"
    return {
        "status": execution_status,
        "mode": result.mode,
        "framework_update_applied": framework_update_applied,
        "meaning": meaning,
    }


def _framework_update_status_for_envelope(result: UpdateResult) -> str:
    if not result.ok:
        return "blocked"
    if result.mode == "dry_run":
        if (
            result.before_head
            and result.target_head
            and result.before_head != result.target_head
            and _fresh_upstream_verified(result.target_source)
        ):
            return "update_available"
        pointer = result.full_update_stage_report.get("framework_pointer")
        return str(pointer or "not_verified")
    if result.update_mode == "already_current":
        return "already_current"
    if result.update_mode in {"fast_forward", "detached_target_checkout"}:
        return "updated"
    if result.update_mode == "failed":
        return "blocked"
    return "not_verified"


class SubmoduleUpdateError(RuntimeError):
    pass


def _run_git(
    repo: Path,
    args: Sequence[str],
    *,
    check: bool = True,
    input_text: str | None = None,
    preserve_stdout: bool = False,
) -> CommandResult:
    command = ["git", "-C", str(repo), *args]
    env = _git_env(repo)
    completed = subprocess.run(
        command,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        input=input_text,
        env=env,
        check=False,
    )
    result = CommandResult(
        command=command,
        returncode=completed.returncode,
        stdout=(
            completed.stdout or ""
            if preserve_stdout
            else (completed.stdout or "").strip()
        ),
        stderr=(completed.stderr or "").strip(),
    )
    if check and result.returncode != 0:
        detail = result.stderr or result.stdout or f"exit {result.returncode}"
        raise SubmoduleUpdateError(f"{' '.join(command)} failed: {detail}")
    return result


def _git_env(repo: Path | None = None) -> dict[str, str]:
    env = os.environ.copy()
    git_path = shutil.which("git")
    if not git_path:
        return env

    git_exe = Path(git_path)
    candidates = [
        git_exe.parent.parent / "usr" / "bin",
        git_exe.parent.parent / "mingw64" / "bin",
    ]
    existing = [str(path) for path in candidates if path.exists()]
    if existing:
        env["PATH"] = os.pathsep.join([*existing, env.get("PATH", "")])
    if repo is not None:
        _add_safe_directory(env, repo)
    return env


def _add_safe_directory(env: dict[str, str], repo: Path) -> None:
    try:
        safe_path = str(repo.resolve()).replace("\\", "/")
    except OSError:
        safe_path = str(repo).replace("\\", "/")
    try:
        count = int(env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        count = 0
    env[f"GIT_CONFIG_KEY_{count}"] = "safe.directory"
    env[f"GIT_CONFIG_VALUE_{count}"] = safe_path
    env["GIT_CONFIG_COUNT"] = str(count + 1)


def _require_clean_nested(submodule_repo: Path) -> None:
    # Only block on tracked-file changes; untracked files in the submodule
    # checkout (e.g. runtime artifacts, DB files) should not prevent a pointer
    # update since they won't be staged or committed by the updater.
    status = _run_git(submodule_repo, ["status", "--short", "--untracked-files=no"]).stdout
    if status:
        raise SubmoduleUpdateError(
            f"nested submodule checkout has tracked-file changes: {submodule_repo}"
        )


def _require_no_initial_staged_files(repo: Path) -> None:
    staged = _run_git(repo, ["diff", "--cached", "--name-only"]).stdout
    if staged:
        raise SubmoduleUpdateError(
            "consuming repo has pre-existing staged files; refusing to mix scopes"
        )


def _has_registered_submodule(repo: Path, submodule_path: str) -> bool:
    result = _run_git(
        repo,
        ["submodule", "status", "--", submodule_path],
        check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def _require_registered_submodule(repo: Path, submodule_path: str) -> None:
    result = _run_git(
        repo,
        ["submodule", "status", "--", submodule_path],
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise SubmoduleUpdateError(
            f"submodule not registered or not initialized: {submodule_path}"
        )


def _governance_submodule_paths_from_gitmodules(repo: Path) -> list[str]:
    gitmodules = repo / ".gitmodules"
    if not gitmodules.exists():
        return []

    result = _run_git(
        repo,
        [
            "config",
            "--file",
            ".gitmodules",
            "--get-regexp",
            r"^submodule\..*\.(path|url)$",
        ],
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return []

    entries: dict[str, dict[str, str]] = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition(" ")
        if not key or not value:
            continue
        prefix, _, field = key.rpartition(".")
        if field not in {"path", "url"}:
            continue
        entries.setdefault(prefix, {})[field] = value.strip()

    paths: list[str] = []
    for entry in entries.values():
        path = entry.get("path")
        url = entry.get("url")
        if path and url and _looks_like_governance_framework_url(url):
            paths.append(path)
    return paths


def _looks_like_governance_framework_url(url: str) -> bool:
    normalized = url.rstrip("/").replace("\\", "/").lower()
    name = normalized.rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name in GOVERNANCE_SUBMODULE_URL_NAMES


def _resolve_submodule_path(repo: Path, requested_path: str) -> str:
    if _has_registered_submodule(repo, requested_path):
        return requested_path

    # The CLI default is also the common legacy path. If it is absent, try the
    # known governance submodule spellings, then discover repo-specific paths
    # from .gitmodules by framework URL. The path is consumer-controlled; the
    # framework identity should come from the registered submodule URL.
    if requested_path == DEFAULT_SUBMODULE_PATH:
        for candidate in KNOWN_SUBMODULE_PATHS:
            if candidate == requested_path:
                continue
            if _has_registered_submodule(repo, candidate):
                return candidate
        for candidate in _governance_submodule_paths_from_gitmodules(repo):
            if candidate == requested_path:
                continue
            if _has_registered_submodule(repo, candidate):
                return candidate

    raise SubmoduleUpdateError(
        f"submodule not registered or not initialized: {requested_path}"
    )


def _is_initialized_git_checkout(repo: Path) -> bool:
    result = _run_git(repo, ["rev-parse", "--show-toplevel"], check=False)
    if result.returncode != 0 or not result.stdout:
        return False
    try:
        return Path(result.stdout).resolve() == repo.resolve()
    except OSError:
        return False


def _require_initialized_git_checkout(submodule_repo: Path) -> None:
    if not _is_initialized_git_checkout(submodule_repo):
        raise SubmoduleUpdateError(
            f"submodule path is not an initialized git checkout: {submodule_repo}"
        )


def _resolve_head(repo: Path, ref: str) -> str:
    return _run_git(repo, ["rev-parse", ref]).stdout


def _resolve_target_head(
    submodule_repo: Path,
    *,
    target_ref: str,
    explicit_target: bool,
    fetch_remote: str,
    fetch_ref: str,
    dry_run: bool,
) -> tuple[str, str]:
    if explicit_target or not fetch_ref:
        # An explicit ref selects the version; fetch defaults must not replace it.
        # Resolve to a commit once, including annotated tags, before any mutation.
        target_head = _run_git(
            submodule_repo,
            ["rev-parse", "--verify", "--end-of-options", f"{target_ref}^{{commit}}"],
        ).stdout
        return target_head, "explicit_target_ref"

    if dry_run:
        fetch_result = _run_git(
            submodule_repo,
            ["ls-remote", fetch_remote, fetch_ref],
            check=False,
        )
        if fetch_result.returncode == 0 and fetch_result.stdout:
            return fetch_result.stdout.split()[0], "fresh_remote_ls_remote"

        local_ref = _run_git(submodule_repo, ["rev-parse", target_ref], check=False)
        if local_ref.returncode == 0 and local_ref.stdout:
            return local_ref.stdout, "local_tracking_ref_fallback"

        detail = fetch_result.stderr or fetch_result.stdout or f"exit {fetch_result.returncode}"
        raise SubmoduleUpdateError(
            f"target ref not found via fresh remote or local tracking: "
            f"{fetch_remote}/{fetch_ref}, {target_ref}: {detail}"
        )

    _run_git(submodule_repo, ["fetch", fetch_remote, fetch_ref])
    return _resolve_head(submodule_repo, "FETCH_HEAD"), "fresh_remote_fetch_head"


def _dry_run_fast_forward_status(submodule_repo: Path, before_head: str, target_head: str) -> bool | None:
    target_object = _run_git(
        submodule_repo,
        ["cat-file", "-e", f"{target_head}^{{commit}}"],
        check=False,
    )
    if target_object.returncode != 0:
        return None
    return (
        _run_git(
            submodule_repo,
            ["merge-base", "--is-ancestor", before_head, target_head],
            check=False,
        ).returncode
        == 0
    )


def _nul_records(output: str, *, scope: str) -> list[str]:
    if not output:
        return []
    if not output.endswith("\0"):
        raise SubmoduleUpdateError(f"unterminated NUL-delimited Git output for {scope}")
    records = output[:-1].split("\0")
    if any(record == "" for record in records):
        raise SubmoduleUpdateError(f"empty NUL-delimited Git record for {scope}")
    return records


def _staged_files(repo: Path) -> list[str]:
    output = _run_git(
        repo,
        ["diff", "--cached", "--name-only", "-z"],
        preserve_stdout=True,
    ).stdout
    return _nul_records(output, scope="staged files")


@dataclass(frozen=True)
class DirtyPathSnapshot:
    statuses: tuple[str, ...]
    fingerprint: str


def _hook_report_path(repo: Path, path: Path) -> str:
    path = Path(os.path.normpath(path))
    return (path.relative_to(repo) if path.is_relative_to(repo) else path).as_posix()


def _submodule_apply_mutation_allowlist(
    submodule_path: str, repo: Path, hook_dir: Path,
) -> frozenset[str]:
    normalized_submodule = submodule_path.replace("\\", "/").rstrip("/")
    hook_paths = (
        _hook_report_path(repo, hook_dir / name)
        for name in (*HOOK_NAMES, "ai-governance-framework-root")
    )
    return frozenset((*SUBMODULE_APPLY_MUTATION_ALLOWLIST, normalized_submodule, *hook_paths))


def _parse_name_status(output: str, *, scope: str) -> list[tuple[str, str]]:
    records = _nul_records(output, scope=f"parent dirty status {scope}")
    if len(records) % 2:
        raise SubmoduleUpdateError(
            f"cannot parse parent dirty status entry for {scope}: odd NUL record count"
        )
    entries: list[tuple[str, str]] = []
    for index in range(0, len(records), 2):
        status = records[index]
        path = records[index + 1].replace("\\", "/")
        entries.append((f"{scope}:{status}", path))
    return entries


def _tracked_gitlinks(repo: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    output = _run_git(
        repo,
        ["-c", "core.quotepath=false", "ls-files", "--stage", "-z"],
        preserve_stdout=True,
    ).stdout
    for raw in _nul_records(output, scope="tracked gitlinks"):
        if "\t" not in raw:
            raise SubmoduleUpdateError(
                f"cannot parse tracked gitlink entry: {raw!r}"
            )
        metadata, path = raw.split("\t", 1)
        fields = metadata.split()
        if len(fields) < 3:
            raise SubmoduleUpdateError(
                f"cannot parse tracked gitlink metadata: {metadata!r}"
            )
        if len(fields) >= 3 and fields[0] == "160000" and fields[2] == "0":
            entries.append((path.replace("\\", "/"), fields[1]))
    return entries


def _parent_dirty_status(repo: Path) -> dict[str, tuple[str, ...]]:
    statuses: dict[str, set[str]] = {}

    def add(scope_status: str, path: str) -> None:
        normalized = path.replace("\\", "/")
        statuses.setdefault(normalized, set()).add(scope_status)

    for scope, args in (
        (
            "index",
            [
                "-c",
                "core.quotepath=false",
                "diff",
                "--cached",
                "--name-status",
                "--no-renames",
                "-z",
            ],
        ),
        (
            "worktree",
            [
                "-c",
                "core.quotepath=false",
                "diff",
                "--name-status",
                "--no-renames",
                "-z",
            ],
        ),
    ):
        for scope_status, path in _parse_name_status(
            _run_git(repo, args, preserve_stdout=True).stdout,
            scope=scope,
        ):
            add(scope_status, path)

    # Parent diff does not reliably report submodules whose gitlink is unchanged
    # but whose nested checkout contains only untracked dirt. Enumerate every
    # tracked gitlink so non-governance sibling submodules remain inside the
    # path/status/content boundary.
    for path, index_head in _tracked_gitlinks(repo):
        nested = repo / path
        if not _is_initialized_git_checkout(nested):
            continue
        nested_head = _resolve_head(nested, "HEAD")
        nested_status = _run_git(
            nested,
            ["status", "--porcelain=v1", "--untracked-files=all"],
        ).stdout
        if nested_head != index_head or nested_status:
            add("worktree:M", path)

    untracked = _run_git(
        repo,
        [
            "-c",
            "core.quotepath=false",
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
        ],
        preserve_stdout=True,
    ).stdout
    for path in _nul_records(untracked, scope="parent untracked files"):
        add("untracked:??", path)

    return {path: tuple(sorted(values)) for path, values in statuses.items()}


def _gitlink_matches_index(repo: Path, path: str) -> bool:
    entry = _run_git(repo, ["ls-files", "--stage", "--", path]).stdout
    if not entry:
        return False
    metadata = entry.splitlines()[0].split("\t", 1)[0].split()
    if len(metadata) < 3 or metadata[0] != "160000":
        return False
    nested = repo / path
    if not _is_initialized_git_checkout(nested):
        return False
    return _resolve_head(nested, "HEAD") == metadata[1]


def _is_allowlisted_nested_dirt_only(
    repo: Path,
    path: str,
    statuses: tuple[str, ...],
) -> bool:
    return statuses == ("worktree:M",) and _gitlink_matches_index(repo, path)


def _hash_file(path: Path, digest: Any) -> None:
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)


def _fingerprint_nested_git_checkout(path: Path) -> str:
    digest = hashlib.sha256()
    head = _run_git(path, ["rev-parse", "HEAD"])
    diff = _run_git(path, ["diff", "--binary", "--no-ext-diff", "HEAD"])
    digest.update(f"head:{head.stdout}\n".encode("utf-8"))
    digest.update(diff.stdout.encode("utf-8", errors="surrogatepass"))

    untracked = _run_git(
        path,
        [
            "-c",
            "core.quotepath=false",
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
        ],
        preserve_stdout=True,
    ).stdout
    for relative in sorted(
        _nul_records(untracked, scope=f"nested untracked files in {path}")
    ):
        candidate = path / relative
        digest.update(f"untracked:{relative}\0".encode("utf-8"))
        digest.update(_fingerprint_path(candidate).encode("ascii"))
    return f"git:{digest.hexdigest()}"


def _fingerprint_directory(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        for root, directories, files in os.walk(path, topdown=True, followlinks=False):
            root_path = Path(root)
            kept_directories: list[str] = []
            for name in sorted(directories):
                candidate = root_path / name
                if name == ".git":
                    continue
                relative = candidate.relative_to(path).as_posix()
                if candidate.is_symlink():
                    digest.update(f"symlink-dir:{relative}\0".encode("utf-8"))
                    digest.update(os.readlink(candidate).encode("utf-8", errors="surrogatepass"))
                else:
                    kept_directories.append(name)
            directories[:] = kept_directories
            for name in sorted(files):
                candidate = root_path / name
                relative = candidate.relative_to(path).as_posix()
                digest.update(f"file:{relative}\0".encode("utf-8"))
                digest.update(_fingerprint_path(candidate).encode("ascii"))
    except OSError as exc:
        raise SubmoduleUpdateError(f"cannot fingerprint dirty directory {path}: {exc}") from exc
    return f"dir:{digest.hexdigest()}"


def _fingerprint_path(path: Path) -> str:
    try:
        if path.is_symlink():
            target = os.readlink(path)
            mode = path.lstat().st_mode
            payload = f"symlink:{mode}:{target}".encode("utf-8", errors="surrogatepass")
            return hashlib.sha256(payload).hexdigest()
        if not path.exists():
            return "missing"
        if path.is_dir():
            if (path / ".git").exists():
                return _fingerprint_nested_git_checkout(path)
            return _fingerprint_directory(path)
        digest = hashlib.sha256()
        digest.update(f"file-mode:{path.stat().st_mode}\0".encode("ascii"))
        _hash_file(path, digest)
        return f"file:{digest.hexdigest()}"
    except OSError as exc:
        raise SubmoduleUpdateError(f"cannot fingerprint dirty path {path}: {exc}") from exc


def _capture_parent_dirty_snapshot(
    repo: Path,
    *,
    allowlist: frozenset[str],
) -> tuple[list[str], dict[str, DirtyPathSnapshot]]:
    statuses = _parent_dirty_status(repo)
    overlapping = sorted(
        path
        for path, path_statuses in statuses.items()
        if path in allowlist
        and not _is_allowlisted_nested_dirt_only(repo, path, path_statuses)
    )
    outside: dict[str, DirtyPathSnapshot] = {}
    for path, path_statuses in statuses.items():
        if path in allowlist:
            continue
        outside[path] = DirtyPathSnapshot(
            statuses=path_statuses,
            fingerprint=_fingerprint_path(repo / path),
        )
    return overlapping, outside


def _require_clean_apply_overlap(overlapping: list[str]) -> None:
    if overlapping:
        raise SubmoduleUpdateError(
            "consuming repo has pre-existing dirty files overlapping the F-7 "
            f"apply allowlist; refusing to overwrite unknown governance work: {overlapping}"
        )


def _ignored_untracked_paths(repo: Path) -> frozenset[str]:
    result = _run_git(
        repo,
        [
            "-c",
            "core.quotepath=false",
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "-z",
        ],
        preserve_stdout=True,
    )
    return frozenset(
        _nul_records(result.stdout, scope="ignored untracked files")
    )


def _managed_gitignore_matches(repo: Path, paths: Sequence[str]) -> frozenset[str]:
    if not paths:
        return frozenset()

    from governance_tools.adopt_governance import (
        _GITIGNORE_HYGIENE_BODY,
        _GITIGNORE_HYGIENE_END,
        _GITIGNORE_HYGIENE_START,
        _gitignore_hygiene_block,
    )

    gitignore = repo / ".gitignore"
    if not gitignore.exists():
        return frozenset()
    lines = _read_text(gitignore).splitlines()
    if (
        lines.count(_GITIGNORE_HYGIENE_START) != 1
        or lines.count(_GITIGNORE_HYGIENE_END) != 1
    ):
        return frozenset()
    start_index = lines.index(_GITIGNORE_HYGIENE_START)
    end_index = lines.index(_GITIGNORE_HYGIENE_END)
    canonical_block_lines = _gitignore_hygiene_block().splitlines()
    if lines[start_index : end_index + 1] != canonical_block_lines:
        return frozenset()
    canonical_patterns = {
        line
        for line in _GITIGNORE_HYGIENE_BODY.splitlines()
        if line and not line.startswith("#")
    }

    result = _run_git(
        repo,
        ["check-ignore", "-v", "-z", "--stdin", "--no-index"],
        check=False,
        input_text="".join(f"{path}\0" for path in paths),
        preserve_stdout=True,
    )
    if result.returncode not in {0, 1}:
        detail = result.stderr or result.stdout or f"exit {result.returncode}"
        raise SubmoduleUpdateError(f"cannot inspect ignore authority: {detail}")

    fields = _nul_records(result.stdout, scope="ignore authority output")
    if len(fields) % 4 != 0:
        raise SubmoduleUpdateError("cannot parse NUL-delimited ignore authority output")

    root_gitignore = gitignore.resolve()
    matched: set[str] = set()
    for offset in range(0, len(fields), 4):
        source, line_number_text, pattern, path = fields[offset : offset + 4]
        try:
            line_number = int(line_number_text)
        except ValueError as exc:
            raise SubmoduleUpdateError(
                f"invalid ignore authority line number for {path}: {line_number_text}"
            ) from exc
        source_path = Path(source)
        if not source_path.is_absolute():
            source_path = repo / source_path
        if source_path.resolve() != root_gitignore:
            continue
        line_index = line_number - 1
        if not (start_index < line_index < end_index):
            continue
        if lines[line_index] != pattern or pattern not in canonical_patterns:
            continue
        matched.add(path)
    return frozenset(matched)


def _freeze_allowed_ignored_transitions(
    repo: Path,
    *,
    dirty_before: dict[str, DirtyPathSnapshot],
    ignored_before: frozenset[str],
) -> frozenset[str]:
    ignored_after_hygiene = _ignored_untracked_paths(repo)
    candidates = sorted(
        path
        for path in ignored_after_hygiene - ignored_before
        if path in dirty_before
        and dirty_before[path].statuses == ("untracked:??",)
        and _fingerprint_path(repo / path) == dirty_before[path].fingerprint
    )
    managed_matches = _managed_gitignore_matches(repo, candidates)
    return frozenset(path for path in candidates if path in managed_matches)


def _verify_parent_dirty_snapshot_unchanged(
    repo: Path,
    *,
    allowlist: frozenset[str],
    before: dict[str, DirtyPathSnapshot],
    ignored_before: frozenset[str],
    allowed_ignored_transitions: frozenset[str],
) -> None:
    _overlapping, after = _capture_parent_dirty_snapshot(repo, allowlist=allowlist)
    ignored_after = _ignored_untracked_paths(repo)
    new_ignored_paths = ignored_after - ignored_before - allowed_ignored_transitions
    if before == after and not new_ignored_paths:
        return

    changed_paths = set(new_ignored_paths)
    for path in sorted(set(before) | set(after)):
        before_path = before.get(path)
        after_path = after.get(path)
        if before_path == after_path:
            continue
        if (
            path in allowed_ignored_transitions
            and before_path is not None
            and before_path.statuses == ("untracked:??",)
            and after_path is None
            and _fingerprint_path(repo / path) == before_path.fingerprint
        ):
            continue
        changed_paths.add(path)
    if not changed_paths:
        return
    raise SubmoduleUpdateError(
        "parent dirty snapshot changed outside the F-7 apply allowlist; "
        f"refusing successful completion: {sorted(changed_paths)}"
    )


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write_text_if_changed(path: Path, text: str) -> bool:
    if path.exists() and _read_text(path) == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def _write_bytes_if_changed(path: Path, payload: bytes) -> bool:
    if path.exists() and path.read_bytes() == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return True


def _sync_existing_framework_lock(
    repo: Path, framework_root: Path, framework_head: str
) -> dict[str, Any]:
    """Advance an existing consumer lock without creating a new lock surface."""
    path = repo / FRAMEWORK_LOCK_RELATIVE_PATH
    if not path.is_file():
        return {"status": "not_present", "changed_files": [], "errors": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        return {
            "status": "invalid",
            "changed_files": [],
            "errors": [f"invalid framework lock JSON: {path}: {exc}"],
        }
    if not isinstance(payload, dict):
        return {
            "status": "invalid",
            "changed_files": [],
            "errors": [f"framework lock must be a JSON object: {path}"],
        }
    adopted = {"adopted_commit": framework_head}
    try:
        release = current_framework_release(framework_root)
    except UnicodeError:
        release = None  # A legacy checkout can lack readable release metadata.
    if release is not None:
        adopted["adopted_release"] = release
    if all(str(payload.get(key, "")).strip() == value for key, value in adopted.items()):
        return {"status": "verified", "changed_files": [], "errors": []}

    payload.update(adopted)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    _write_text_if_changed(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return {
        "status": "updated",
        "changed_files": [str(FRAMEWORK_LOCK_RELATIVE_PATH)],
        "errors": [],
    }


def _extract_agents_update_section(source_agents: Path) -> str | None:
    text = _read_text(source_agents)
    start_marker = "## AI Governance Update Intent Rule"
    end_marker = "## Repo-Specific Risk Levels"
    start = text.find(start_marker)
    end = text.find(end_marker)
    if start == -1 or end == -1 or end <= start:
        return None
    return text[start:end].strip() + "\n"


def _find_agents_update_end(text: str, start: int) -> int | None:
    exact_end = text.find("## Repo-Specific Risk Levels", start)
    if exact_end != -1:
        return exact_end

    custom_risk_heading = re.search(
        r"(?mi)^##\s+.*\bRisk Levels\b.*$", text[start:]
    )
    if custom_risk_heading is None:
        if not re.search(r"(?mi)^##\s+.*\bRisk Levels\b.*$", text[:start]):
            return None
        for heading in re.finditer(r"(?mi)^##\s+.*$", text):
            if heading.start() > start:
                return heading.start()
        return len(text)
    return start + custom_risk_heading.start()


# The `##` sections the framework writes between the update-intent heading and the
# risk-levels heading: these two in every released baseline, plus whatever the
# source section names. The refresh replaces only these. Any other `##` section a
# consumer keeps in that range is its own; replacing the whole range deleted one
# (`## Product State Authority Rule`, lecroy-vse-toolkit, 2026-11-16) under a
# successful status.
FRAMEWORK_UPDATE_RANGE_HEADINGS = frozenset(
    {"AI Governance Update Intent Rule", "AI Governance Memory Workflow Router"}
)
# One prefix for kept-section notes; F-7 forwards warnings carrying it.
AGENTS_CONSUMER_SECTION_WARNING_PREFIX = "agents-consumer-section:"
_LEVEL2_HEADING = re.compile(r"##[ \t]+(?P<title>.*?)(?:[ \t]+#+)?[ \t]*$")
_GOVERNANCE_KEY = re.compile(r"<!--\s*governance:key=(?P<key>[^\s>]+)\s*-->")


def _level2_headings(text: str) -> list[tuple[int, str]]:
    """Offset and title of each `## ` heading outside fenced code blocks.

    A fenced example inside the framework section may begin a line with `## `;
    counting it as a heading would split that section and keep a fragment of it.
    """
    headings: list[tuple[int, str]] = []
    fence: str | None = None
    offset = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        stripped = body.lstrip(" ")
        if len(body) - len(stripped) <= 3 and stripped[:3] in ("```", "~~~"):
            if fence is None:
                fence = stripped[:3]
            elif stripped.startswith(fence):
                fence = None
        elif fence is None:
            match = _LEVEL2_HEADING.match(body)
            if match:
                headings.append((offset, match.group("title")))
        offset += len(line)
    return headings


def _split_agents_update_range(
    block: str, framework_titles: frozenset[str]
) -> list[tuple[int, str | None, str, bool]]:
    """Split the refreshed range into (offset, title, text, framework_owned) sections.

    Text before the first `##` heading belongs to the heading the range starts at,
    so it counts as framework text.
    """
    headings = _level2_headings(block)
    bounds = [offset for offset, _title in headings] + [len(block)]
    sections: list[tuple[int, str | None, str, bool]] = []
    if bounds[0] > 0:
        sections.append((0, None, block[: bounds[0]], True))
    for (offset, title), next_offset in zip(headings, bounds[1:]):
        sections.append((offset, title, block[offset:next_offset], title in framework_titles))
    return sections


def _consumer_section_note(line: int, title: str, text: str) -> str:
    key = _GOVERNANCE_KEY.search(text)
    label = f"`## {title}`" + (f" (governance:key={key.group('key')})" if key else "")
    return (
        f"{AGENTS_CONSUMER_SECTION_WARNING_PREFIX} AGENTS.md line {line} {label} sits in the "
        "framework-refreshed range (Update Intent -> Risk Levels) but is not a framework "
        "section; the refresh kept it, after the framework sections. Moving it below the "
        "Risk Levels heading takes it out of that range."
    )


MEMORY_WORKFLOW_MARKER = "<!-- governance:key=memory_workflow -->"
_ROUTER_HEADING = "## AI Governance Memory Workflow Router"


def _normalize_router_block(block: str) -> str:
    return re.sub(r"\s+", " ", block).strip()


# The router's memory-writer line before the knowledge-base candidate rule (F1).
# Consumers installed earlier carry it verbatim; a Codex agent read it as
# forbidding any knowledge-base write.
LEGACY_MEMORY_WRITER_ROUTER_LINE = (
    "- Use the canonical memory writer for session-derived memory; do not edit "
    "memory records as ordinary markdown."
)
MEMORY_WRITER_ROUTER_LINE = (
    "- Use the canonical memory writer (`memory_record`) for session-derived records "
    "(daily, review log, active-task summary); do not hand-edit them. A root-caused "
    "bug-fix gotcha may be written directly to `memory/03_knowledge_base.md` (or the "
    "adopted alias) only as a `CANDIDATE / UNREVIEWED` entry with root cause, fix, fix "
    "commit and test evidence, paired with a canonical daily record for the same fix "
    "commit; it never claims promotion or `Approved by`."
)
_LEGACY_MEMORY_WRITER_LINE_PATTERN = re.compile(
    r"(?m)^" + re.escape(LEGACY_MEMORY_WRITER_ROUTER_LINE) + r"[ \t]*(?=\r?\n|\Z)"
)
# One prefix for every router-line diagnostic; F-7 forwards warnings carrying it.
MEMORY_WORKFLOW_ROUTER_WARNING_PREFIX = "memory-workflow-router:"


def replace_legacy_memory_writer_router_line(text: str) -> str:
    """Swap the exact legacy router line for the current one; touch nothing else.

    Only a whole line equal to the legacy text (trailing spaces/tabs allowed) is
    replaced, so a consumer that reworded the line keeps its wording, and its line
    ending is preserved. Exception: the updater refresh replaces the framework's own
    `##` sections between Update Intent and Risk Levels wholesale, so an edited line
    inside one of them is overwritten; that refresh reports it (report-only) instead of
    keeping it. Consumer `##` sections in that range are kept, lines and all.
    Idempotent: the current line never matches the legacy pattern.
    """
    return _LEGACY_MEMORY_WRITER_LINE_PATTERN.sub(lambda _m: MEMORY_WRITER_ROUTER_LINE, text)


def memory_writer_router_line_diagnostics(
    text: str, *, first_line: int = 1, overwritten: bool = False
) -> list[str]:
    """Report-only: name memory-writer router lines that are neither framework text.

    A line that starts like the router's memory-writer bullet but equals neither
    the legacy nor the current text may carry a consumer edit, so it is left in
    place. This never changes a status or blocks; it only says what was left.
    With ``overwritten``, the lines are named as replaced by a wholesale section
    refresh instead; ``first_line`` is the AGENTS.md line number of ``text``'s first line.
    """
    prefix = "- Use the canonical memory writer"
    outcome = (
        "overwritten by the wholesale framework section refresh (Update Intent -> Risk "
        "Levels); recover it from version control if it was a consumer edit."
        if overwritten
        else "left untouched (consumer-owned or unclear ownership). Compare it "
        "with the framework router text by hand."
    )
    return [
        f"{MEMORY_WORKFLOW_ROUTER_WARNING_PREFIX} AGENTS.md line {number} is an edited "
        f"memory-writer router line; {outcome}"
        for number, line in enumerate(text.splitlines(), start=first_line)
        if line.lstrip().startswith(prefix)
        and line.rstrip(" \t") not in (MEMORY_WRITER_ROUTER_LINE, LEGACY_MEMORY_WRITER_ROUTER_LINE)
    ]


def _memory_workflow_router_section() -> str:
    return (
        "## AI Governance Memory Workflow Router\n\n"
        "<!-- governance:key=memory_workflow -->\n"
        "- Before claiming completion for any change touching `memory/**`, run "
        "`python -m governance_tools.memory_workflow --check --repo .`.\n"
        "- For memory completion claims, run "
        "`python -m governance_tools.memory_workflow --check --repo . --run-guard` "
        "and report blockers before claiming DONE.\n"
        f"{MEMORY_WRITER_ROUTER_LINE}\n"
        "- Canonical writer signal: `governance_tools.memory_record` / "
        "`memory_record.py`.\n"
    )


def _collapse_duplicate_memory_workflow_routers(text: str) -> tuple[str, bool]:
    """Keep exactly one router, and report when that cannot be decided safely.

    `_refresh_repo_local_instructions` replaces everything from the update-intent
    heading to the next `##` heading with the baseline section — and that section
    carries a router of its own. When a consumer's existing router *is* the next
    `##` heading, the injected copy lands immediately before the surviving one and
    the file ends with two. The guard below then finds a marker and correctly does
    nothing, so the pair persisted and grew by one on every apply.

    Blocks are compared to each other, not to `_memory_workflow_router_section()`.
    The copy in `baselines/repo-min/AGENTS.md` puts its blank line after the
    marker and the generated one puts it before, so nothing in a real consumer
    file ever equals that string — an earlier version of this function compared
    against it and silently collapsed nothing.

    Copies that differ only in whitespace are collapsed. One that differs in
    content may hold a consumer edit, so it is left in place and reported.

    Returns the text and whether unresolved duplicate markers remain.
    """
    lines = text.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        if line.strip() != _ROUTER_HEADING:
            continue
        # The block is its own heading, marker and bullets — not everything up to
        # the next `##`. The last router in a file is followed by the agent
        # contract block, which carries no `##` heading, so a heading-to-heading
        # span swallowed it and no two copies ever compared equal.
        end = index + 1
        while end < len(lines):
            stripped = lines[end].strip()
            if stripped and stripped != MEMORY_WORKFLOW_MARKER and not stripped.startswith("- "):
                break
            end += 1
        spans.append((index, end))

    if len(spans) > 1:
        kept = _normalize_router_block("".join(lines[spans[0][0] : spans[0][1]]))
        dropped: set[int] = set()
        for start, end in spans[1:]:
            if _normalize_router_block("".join(lines[start:end])) == kept:
                dropped.update(range(start, end))
        if dropped:
            text = "".join(line for i, line in enumerate(lines) if i not in dropped)
            text = re.sub(r"\n{3,}", "\n\n", text)
    return text, text.count(MEMORY_WORKFLOW_MARKER) > 1


def _ensure_memory_workflow_router(repo: Path) -> dict[str, Any]:
    agents = repo / "AGENTS.md"
    if not agents.exists():
        return {
            "status": "missing",
            "changed_files": [],
            "errors": [f"missing AGENTS.md: {agents}"],
        }
    current = _read_text(agents)
    # Before collapsing: a legacy router outside the refreshed section must read
    # the same as the fresh copy the section refresh just injected.
    updated, duplicate_markers = _collapse_duplicate_memory_workflow_routers(
        replace_legacy_memory_writer_router_line(current)
    )
    if MEMORY_WORKFLOW_MARKER not in updated:
        updated = updated.rstrip() + "\n\n" + _memory_workflow_router_section()
    changed = _write_text_if_changed(agents, updated)
    errors: list[str] = []
    if duplicate_markers:
        # Two router blocks that are not byte-identical are not ours to merge:
        # one of them may carry a consumer edit. Say so rather than pick.
        errors.append(
            "AGENTS.md carries more than one memory workflow router and they are not "
            "identical; review them by hand before claiming the surface is current"
        )
    return {
        "status": "blocked" if errors else "updated" if changed else "verified",
        "changed_files": ["AGENTS.md"] if changed else [],
        "errors": errors,
        # Report-only; never feeds status.
        "warnings": memory_writer_router_line_diagnostics(updated),
    }


def _refresh_repo_local_instructions(
    repo: Path,
    submodule_repo: Path,
    framework_commit: str | None = None,
    previous_commit: str | None = None,
) -> dict[str, Any]:
    source_agents = submodule_repo / "baselines" / "repo-min" / "AGENTS.md"
    target_agents = repo / "AGENTS.md"
    changed: list[str] = []
    errors: list[str] = []
    section_warnings: list[str] = []
    agents_before = _read_text(target_agents) if target_agents.exists() else None

    # F-J: the protected AGENTS.base.md is replaced only through the controlled
    # step that keeps sha256.AGENTS.base.md in .governance/baseline.yaml in step
    # (or HOLDs, leaving both files untouched).
    protected_sync = sync_protected_agents_base(
        repo,
        submodule_repo,
        framework_commit=framework_commit,
        previous_commit=previous_commit,
    )
    changed.extend(protected_sync["changed_files"])
    errors.extend(protected_sync["errors"])
    if protected_sync["status"] in PROTECTED_SYNC_BLOCKING_STATUSES:
        # A-3: a protected HOLD stops the refresh here; AGENTS.md is not rewritten
        # beside a BASE/hash pair that was left at the previous version.
        return {
            "status": "blocked",
            "changed_files": changed,
            "errors": errors,
            "memory_workflow_router": {"changed_files": [], "errors": [], "warnings": []},
            "warnings": [],
            "protected_hash_sync": protected_sync,
        }

    if not source_agents.exists():
        errors.append("missing source baselines/repo-min/AGENTS.md")
    else:
        source_text = _read_text(source_agents)
        section = _extract_agents_update_section(source_agents)
        if not target_agents.exists():
            if _write_text_if_changed(target_agents, source_text):
                changed.append("AGENTS.md")
        elif section is None:
            errors.append("missing AI Governance update section in source AGENTS.md")
        else:
            current = _read_text(target_agents)
            start_marker = "## AI Governance Update Intent Rule"
            start = current.find(start_marker)
            end = _find_agents_update_end(current, start) if start != -1 else None
            if start != -1 and end is not None and end > start:
                block = current[start:end]
                first_line = current.count("\n", 0, start) + 1
                framework_titles = FRAMEWORK_UPDATE_RANGE_HEADINGS | {
                    title for _offset, title in _level2_headings(section)
                }
                kept: list[str] = []
                for offset, title, text, owned in _split_agents_update_range(
                    block, framework_titles
                ):
                    line = first_line + block.count("\n", 0, offset)
                    if owned:
                        # Report-only: the replacement drops an edited router line inside it.
                        section_warnings.extend(
                            memory_writer_router_line_diagnostics(
                                text, first_line=line, overwritten=True
                            )
                        )
                    else:
                        # Kept whole, in order, after the framework sections.
                        kept.append(text.rstrip("\n") + "\n\n")
                        section_warnings.append(_consumer_section_note(line, str(title), text))
                updated = current[:start] + section + "\n" + "".join(kept) + current[end:]
            elif section.strip() in current:
                updated = current
            elif start != -1:
                errors.append(
                    "cannot safely refresh existing AI Governance update section: "
                    "missing a Risk Levels heading"
                )
                updated = current
            else:
                suffix = "" if current.endswith("\n") else "\n"
                updated = current + suffix + "\n" + section
            if _write_text_if_changed(target_agents, updated):
                changed.append("AGENTS.md")

    router_report = _ensure_memory_workflow_router(repo)
    for changed_file in router_report["changed_files"]:
        if changed_file not in changed:
            changed.append(changed_file)
    errors.extend(router_report["errors"])

    # The section refresh writes a copy of the router, and the step above removes
    # it again. Both writes are real, and the net effect on the file is nothing —
    # so reporting AGENTS.md as changed would claim an update that did not happen.
    if "AGENTS.md" in changed:
        agents_after = _read_text(target_agents) if target_agents.exists() else None
        if agents_after == agents_before:
            changed.remove("AGENTS.md")

    if errors:
        status = "blocked"
    elif changed:
        status = "updated"
    else:
        status = "already_current"
    return {
        "status": status,
        "changed_files": changed,
        "errors": errors,
        "memory_workflow_router": router_report,
        "warnings": section_warnings + list(router_report["warnings"]),
        "protected_hash_sync": protected_sync,
    }


def _check_memory_writer_coverage(repo: Path) -> str:
    agents = repo / "AGENTS.md"
    if not agents.exists():
        return "missing"
    text = _read_text(agents)
    if (
        "governance:key=memory_workflow" in text
        and "memory_workflow" in text
        and ("governance_tools.memory_record" in text or "memory_record.py" in text)
    ):
        return "verified"
    return "missing"


def _check_repo_local_instruction_coverage(repo: Path) -> str:
    if not (repo / "AGENTS.base.md").is_file() or not (repo / "AGENTS.md").is_file():
        return "missing"
    if _check_memory_writer_coverage(repo) == "verified":
        return "verified"
    return "missing"


def _git_common_dir(repo: Path) -> Path:
    result = _run_git(repo, ["rev-parse", "--git-common-dir"], check=False)
    if result.returncode != 0 or not result.stdout:
        return repo / ".git"
    common = Path(result.stdout)
    if not common.is_absolute():
        common = repo / common
    return common.resolve()


def _committed_gitlink(repo: Path, submodule_path: str) -> str | None:
    """The framework commit recorded in the parent's HEAD, or None."""
    result = _run_git(repo, ["rev-parse", f"HEAD:{submodule_path}"], check=False)
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout


def _git_dir(repo: Path) -> Path:
    result = _run_git(repo, ["rev-parse", "--git-dir"], check=False)
    if result.returncode != 0 or not result.stdout:
        return repo / ".git"
    git_dir = Path(result.stdout)
    if not git_dir.is_absolute():
        git_dir = repo / git_dir
    return git_dir.resolve()


def _require_safe_hook_mutation_authority(repo: Path) -> None:
    if _git_dir(repo) != _git_common_dir(repo):
        raise SubmoduleUpdateError(
            "F-7 apply from a linked worktree is blocked because managed hooks and "
            "ai-governance-framework-root are shared through the common Git directory; "
            "run apply from the primary worktree to avoid cross-worktree config drift"
        )


def _preexisting_unmanaged_hook_overlaps(
    repo: Path,
    submodule_repo: Path,
    hook_dir: Path | None = None,
) -> list[str]:
    if hook_dir is None:
        hook_dir = effective_hooks_dir(repo, safe_directory=True)
    source_hook_dir = submodule_repo / "scripts" / "hooks"
    overlapping: list[str] = []
    try:
        fragment = declared_fragment(repo)
    except (CompositionError, OSError) as exc:
        raise SubmoduleUpdateError(str(exc)) from exc

    for hook_name in HOOK_NAMES:
        target = hook_dir / hook_name
        try:
            target_stat = target.lstat()
        except FileNotFoundError:
            if hook_name == "pre-push" and fragment is not None:
                overlapping.append(_hook_report_path(repo, target))
            continue
        except OSError as exc:
            raise SubmoduleUpdateError(
                f"cannot inspect pre-existing hook {target}: {exc}"
            ) from exc
        if not stat.S_ISREG(target_stat.st_mode):
            overlapping.append(_hook_report_path(repo, target))
            continue
        source = source_hook_dir / hook_name
        try:
            if source.is_file() and hook_name == "pre-push" and fragment is not None:
                source_matches = normalized(target.read_bytes()) == expected_hook(repo, hook_name, source.read_bytes())
            else:
                source_matches = source.is_file() and target.read_bytes() == source.read_bytes()
        except CompositionError as exc:
            raise SubmoduleUpdateError(str(exc)) from exc
        except OSError as exc:
            raise SubmoduleUpdateError(
                f"cannot inspect pre-existing hook {target}: {exc}"
            ) from exc
        if not source_matches:
            overlapping.append(_hook_report_path(repo, target))

    config = hook_dir / "ai-governance-framework-root"
    try:
        config_stat = config.lstat()
    except FileNotFoundError:
        config_stat = None
    except OSError as exc:
        raise SubmoduleUpdateError(
            f"cannot inspect pre-existing hook config {config}: {exc}"
        ) from exc
    if config_stat is not None:
        if not stat.S_ISREG(config_stat.st_mode):
            overlapping.append(_hook_report_path(repo, config))
            return sorted(overlapping)
        try:
            config_text = config.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise SubmoduleUpdateError(
                f"cannot inspect pre-existing hook config {config}: {exc}"
            ) from exc
        if not _framework_root_config_matches(config_text, submodule_repo):
            overlapping.append(_hook_report_path(repo, config))

    return sorted(overlapping)


def _framework_root_config_matches(text: str, submodule_repo: Path) -> bool:
    """Compare the recorded framework root as a path, not as a string.

    Two writers produce this file. The hook installer writes `Path.as_posix()` on
    Windows; this module wrote `str(Path)`, which is backslashes there. The two
    forms never compare equal, so once the installer had touched the file this
    guard read it as consumer-edited content and refused to proceed — and hand-
    correcting it did not help, because the next run wrote the other form back.

    The question the guard is asking is whether this file still points at our
    submodule. That survives a change of separator, so ask it about paths.
    """
    recorded = text.strip()
    if not recorded:
        return False
    try:
        candidate = Path(recorded)
    except (OSError, ValueError):
        return False
    if candidate == submodule_repo:
        return True
    try:
        return candidate.resolve() == submodule_repo.resolve()
    except (OSError, ValueError, RuntimeError):
        return False


def _ensure_hook_advisory(
    repo: Path, submodule_repo: Path, hook_dir: Path | None = None,
) -> dict[str, Any]:
    if hook_dir is None:
        hook_dir = effective_hooks_dir(repo, safe_directory=True)
    source_hook_dir = submodule_repo / "scripts" / "hooks"
    changed: list[str] = []
    errors: list[str] = []

    if not hook_dir.is_dir():
        return {
            "status": "missing",
            "changed_files": [],
            "errors": [f"missing git hooks directory: {hook_dir}"],
        }
    if not source_hook_dir.is_dir():
        return {
            "status": "missing",
            "changed_files": [],
            "errors": [f"missing framework hooks source: {source_hook_dir}"],
        }

    try:
        fragment = declared_fragment(repo)
        payloads = {}
        for name in ("pre-commit", "pre-push"):
            source = source_hook_dir / name
            if source.is_file():
                payloads[name] = expected_hook(repo, name, source.read_bytes())
            elif fragment is not None:
                return {"status": "missing", "changed_files": [], "errors": [f"missing source hook: {source}"]}
    except (CompositionError, OSError) as exc:
        return {"status": "missing", "changed_files": [], "errors": [str(exc)]}

    for hook_name in ("pre-commit", "pre-push"):
        source = source_hook_dir / hook_name
        target = hook_dir / hook_name
        if not source.is_file():
            errors.append(f"missing source hook: {source}")
            continue
        try:
            if atomic_write_hook(target, payloads[hook_name]):
                changed.append(str(target))
        except OSError as exc:
            errors.append(f"could not install complete hook {target}: {exc}")
            break

    config = hook_dir / "ai-governance-framework-root"
    if _write_text_if_changed(config, f"{_framework_root_config_value(submodule_repo)}\n"):
        changed.append(str(config))

    if errors:
        status = "missing"
    elif _check_hook_validator_enforcement(hook_dir) == "verified":
        status = "updated" if changed else "verified"
    else:
        status = "missing"
    return {"status": status, "changed_files": changed, "errors": errors}


def _check_hook_validator_enforcement(hook_dir: Path) -> str:
    candidate = hook_dir / "pre-commit"
    if candidate.is_file():
        text = candidate.read_text(encoding="utf-8", errors="replace")
        if "MEMORY_WORKFLOW_TOOL" in text and "memory_workflow" in text:
            return "verified"
    return "missing"


def _report_hook_validator_enforcement(repo: Path, hook_dir: Path | None = None) -> str:
    """Dry-run view of the hook stage, including Copilot hook safety.

    A framework bridge still registered in the VS Code hook config (the legacy
    `Stop -> session_end` wiring) is not migrated, so the hook stage cannot be
    reported as verified. The apply path leaves this to F-7, which retires that
    wiring after the pointer moves and then verifies it with the target validator.
    """
    if not _vscode_hook_config_safe(repo / ".github" / "hooks" / "ai-governance-vscode.json"):
        return "missing"
    if hook_dir is None:
        hook_dir = effective_hooks_dir(repo, safe_directory=True)
    return _check_hook_validator_enforcement(hook_dir)


def _check_existing_memory_normalization(repo: Path) -> str:
    memory_dir = repo / "memory"
    if not memory_dir.exists():
        return "not_applicable"
    if not any(memory_dir.glob("*.md")):
        return "not_applicable"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "governance_tools.memory_authority_guard",
            "--memory-root",
            str(memory_dir.resolve()),
            "--project-root",
            str(repo),
            "--format",
            "json",
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=Path(__file__).resolve().parent.parent,
        check=False,
    )
    if completed.returncode != 0:
        return "not_verified"
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError:
        return "not_verified"
    active = payload.get("active_non_canonical_writer")
    if not isinstance(active, dict):
        return "not_verified"
    active_count = active.get("count")
    if not isinstance(active_count, int) or isinstance(active_count, bool) or active_count < 0:
        return "not_verified"
    if active_count > 0:
        return "needed"
    # The guard's report-only ok=True means only that the guard executed; it is
    # not an authority-clean signal. A zero active-window count satisfies this
    # F-7 stage without claiming that historical warning debt was normalized.
    return "completed"


def _check_gitignore_hygiene(repo: Path) -> str:
    """Read-only: is the managed artifact/pyc ignore block present (dry-run)."""
    from governance_tools.adopt_governance import _GITIGNORE_HYGIENE_START

    gitignore = repo / ".gitignore"
    if gitignore.exists() and _GITIGNORE_HYGIENE_START in _read_text(gitignore):
        return "verified"
    return "missing"


def _ensure_gitignore_hygiene(repo: Path) -> dict[str, Any]:
    """Ensure the managed artifact/pyc ignore block in the consumer .gitignore.

    Reuses the canonical block from adopt_governance (single source of truth, so
    the adopt/refresh path and this updater path never drift). Non-destructive
    and append-only: never edits or reorders existing lines, and does nothing if
    the block is already present. Returns the updater's layer shape.
    """
    from governance_tools.adopt_governance import (
        _GITIGNORE_HYGIENE_START,
        _gitignore_hygiene_block,
    )

    gitignore = repo / ".gitignore"
    existing = _read_text(gitignore) if gitignore.exists() else ""
    if _GITIGNORE_HYGIENE_START in existing:
        return {"status": "verified", "changed_files": [], "errors": []}

    block = _gitignore_hygiene_block()
    if existing == "":
        new_text = block
    else:
        separator = "" if existing.endswith("\n") else "\n"
        new_text = existing + separator + "\n" + block
    changed = _write_text_if_changed(gitignore, new_text)
    return {
        "status": "updated" if changed else "verified",
        "changed_files": [".gitignore"] if changed else [],
        "errors": [],
    }


# Protected-hash outcomes that may stand behind a completed update.
PROTECTED_SYNC_COMPLETE_STATUSES = frozenset(
    {"synced", "verified", "not_applicable", PROTECTED_UNPROTECTED_STATUS}
)


def _final_full_update_status(report: dict[str, Any]) -> str:
    framework = report["framework_pointer"]
    repo_local = report["repo_local_instruction"]
    memory = report["memory_writer_coverage"]
    hook = report["hook_validator_enforcement"]
    normalization = report["existing_memory_normalization"]
    if "blocked" in {framework, repo_local, memory, hook, normalization}:
        return "blocked"
    if report.get("protected_hash_sync") in PROTECTED_SYNC_BLOCKING_STATUSES:
        return "blocked"
    if framework == "not_present":
        return "not_submodule_consumer"
    if "not_verified" in {framework, repo_local, memory, hook, normalization}:
        return "not_verified"
    if "missing" in {repo_local, memory, hook} or normalization == "needed":
        return "partially_updated"
    details = report.get("details")
    framework_lock = details.get("framework_lock") if isinstance(details, dict) else None
    if isinstance(framework_lock, dict) and framework_lock.get("status") == "invalid":
        return "partially_updated"
    lock_consistency = _lock_consistency_value(report)
    if lock_consistency not in {None, "consistent", "not_applicable"}:
        return "partially_updated"
    completed_values = {"updated", "already_current", "verified", "completed", "not_applicable"}
    if {framework, repo_local, memory, hook, normalization} <= completed_values:
        # A-2: completion needs positive protected-hash evidence. An unverified
        # or merely "ready" protected file is not a completed update.
        if report.get("protected_hash_sync") not in PROTECTED_SYNC_COMPLETE_STATUSES:
            return "not_verified"
        if framework == "already_current" and repo_local == "already_current":
            return "already_current"
        return "full_update_completed"
    return "partially_updated"


def _lock_consistency_value(report: dict[str, Any]) -> str | None:
    summary = report.get("governance_maturity_summary")
    if not isinstance(summary, dict):
        return None
    lock_consistency = summary.get("lock_consistency")
    if not isinstance(lock_consistency, dict):
        return None
    value = lock_consistency.get("value")
    return str(value) if value is not None else None


def _build_full_update_stage_report(
    *,
    framework_pointer: str,
    target_source: str = "not_reported",
    repo_local_instruction: str = "not_verified",
    memory_writer_coverage: str = "not_verified",
    hook_validator_enforcement: str = "not_verified",
    existing_memory_normalization: str = "not_verified",
    gitignore_hygiene: str = "not_verified",
    protected_hash_sync: str = "not_verified",
    governance_maturity_summary: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "framework_pointer": framework_pointer,
        "repo_local_instruction": repo_local_instruction,
        "memory_writer_coverage": memory_writer_coverage,
        "hook_validator_enforcement": hook_validator_enforcement,
        "existing_memory_normalization": existing_memory_normalization,
        # Advisory hygiene: reported for visibility but intentionally NOT folded
        # into final_status, which keeps its established 5-layer semantics.
        "gitignore_hygiene": gitignore_hygiene,
        # F-J: its own item, never folded into a generic success. A blocking
        # value (hold/failed_restored/incomplete) forces final_status=blocked.
        "protected_hash_sync": protected_hash_sync,
        "target_source": target_source,
        "target_fresh_upstream_verified": _fresh_upstream_verified(target_source),
        "target_claim_boundary": _target_claim_boundary(target_source),
        "governance_maturity_summary": governance_maturity_summary
        or {
            "report_only": True,
            "status": "not_run",
            "reason": "governance maturity summary was not attached by this update path",
            "claim_boundary": "summary unavailable; no maturity claim is supported",
        },
        "details": details or {},
    }
    report["final_status"] = _final_full_update_status(report)
    report["final_status_scope"] = "full_update_completion"
    return report


def _governance_maturity_stage(repo: Path, framework_root: Path | None) -> dict[str, Any]:
    try:
        summary = build_governance_maturity_summary(repo, framework_root=framework_root)
    except Exception as exc:
        return {
            "report_only": True,
            "status": "not_available",
            "reason": f"{type(exc).__name__}: {exc}",
            "claim_boundary": "summary unavailable; no maturity claim is supported",
        }
    return governance_maturity_summary_to_dict(summary)


def _refresh_stage_report_after_commit(
    report: dict[str, Any],
    *,
    repo: Path,
    framework_root: Path,
) -> None:
    """Report the committed state, rather than the intentionally dirty pre-commit state."""
    report["governance_maturity_summary"] = _governance_maturity_stage(repo, framework_root)
    report["final_status"] = _final_full_update_status(report)


def _require_exact_git_toplevel(repo: Path) -> None:
    """Reject interior paths without guessing or changing the intended target."""
    requested = repo.resolve()
    result = _run_git(
        requested, ["rev-parse", "--show-toplevel"], check=False, preserve_stdout=True
    )
    if result.returncode != 0 or not result.stdout:
        raise SubmoduleUpdateError(
            f"--repo must be an exact Git top-level: requested={requested}; "
            f"Git could not resolve a work-tree root: {result.stderr}"
        )
    actual = Path(result.stdout.removesuffix("\n")).resolve()
    if requested != actual:
        raise SubmoduleUpdateError(
            f"--repo must be an exact Git top-level: requested={requested}; "
            f"actual_git_root={actual}; refusing to auto-correct the target"
        )


def _protected_sync_blocking_errors(report: dict[str, Any] | None) -> list[str]:
    if not report or report.get("status") not in PROTECTED_SYNC_BLOCKING_STATUSES:
        return []
    return list(report.get("errors") or [f"protected-hash sync {report.get('status')}"])


def _protected_hold_before_other_writes(
    *,
    repo: Path,
    submodule_repo: Path,
    submodule_path: str,
    update_mode: str,
    fast_forward: bool | None,
    before_head: str,
    target_head: str,
    after_head: str,
    target_source: str,
    target_resolution: dict[str, Any],
    candidate_status: str,
    instruction_report: dict[str, Any],
    apply_allowlist: frozenset[str],
    parent_dirty_before: dict[str, DirtyPathSnapshot] | None,
    ignored_untracked_before: frozenset[str],
) -> UpdateResult | None:
    """A-3: a protected HOLD found by the step itself stops before hooks,
    .gitignore and framework.lock.json are written."""
    protected_sync_report = instruction_report["protected_hash_sync"]
    errors = _protected_sync_blocking_errors(protected_sync_report)
    if not errors:
        return None
    stage_report = _build_full_update_stage_report(
        framework_pointer=_framework_pointer_status(
            candidate_status=candidate_status,
            target_source=target_source,
        ),
        target_source=target_source,
        repo_local_instruction=instruction_report["status"],
        protected_hash_sync=protected_sync_report["status"],
        governance_maturity_summary=_governance_maturity_stage(repo, submodule_repo),
        details={
            "repo_local_instruction": instruction_report,
            "protected_hash_sync": protected_sync_report,
            "target_resolution": target_resolution,
        },
    )
    return _protected_sync_hold_result(
        repo=repo,
        submodule_path=submodule_path,
        update_mode=update_mode,
        fast_forward=fast_forward,
        before_head=before_head,
        target_head=target_head,
        after_head=after_head,
        errors=errors,
        protected_sync_report=protected_sync_report,
        full_update_stage_report=stage_report,
        target_source=target_source,
        # The receipt records a completed update; a HOLD is not one.
        update_receipt=skipped_update_receipt(
            "protected-hash sync "
            f"{protected_sync_report['status']}: F-7 update not complete; "
            "no update receipt written"
        ),
        apply_allowlist=apply_allowlist,
        parent_dirty_before=parent_dirty_before,
        ignored_untracked_before=ignored_untracked_before,
        allowed_ignored_transitions=frozenset(),
    )


def _protected_sync_hold_result(
    *,
    repo: Path,
    submodule_path: str,
    update_mode: str,
    fast_forward: bool | None,
    before_head: str,
    target_head: str,
    after_head: str,
    errors: list[str],
    protected_sync_report: dict[str, Any],
    full_update_stage_report: dict[str, Any],
    target_source: str,
    update_receipt: dict[str, Any],
    apply_allowlist: frozenset[str],
    parent_dirty_before: dict[str, DirtyPathSnapshot] | None,
    ignored_untracked_before: frozenset[str],
    allowed_ignored_transitions: frozenset[str],
) -> UpdateResult:
    """F-J HOLD: AGENTS.base.md and baseline.yaml untouched, nothing staged."""
    boundary_errors = list(errors)
    if parent_dirty_before is not None:
        try:
            _verify_parent_dirty_snapshot_unchanged(
                repo,
                allowlist=apply_allowlist,
                before=parent_dirty_before,
                ignored_before=ignored_untracked_before,
                allowed_ignored_transitions=allowed_ignored_transitions,
            )
        except (SubmoduleUpdateError, OSError) as exc:
            boundary_errors.append(str(exc))
    full_update_stage_report["final_status"] = _final_full_update_status(
        full_update_stage_report
    )
    message = protected_sync_hold_message(protected_sync_report)
    if after_head and before_head and after_head != before_head:
        # Only an I/O failure inside the step gets here after the checkout
        # moved; the preflight stops every deterministic HOLD before it.
        message += (
            f" The framework checkout was moved to {after_head} and not moved back; "
            f"framework.lock.json, hooks and .gitignore were not written. Run "
            f"`git submodule update -- {submodule_path}` to return the checkout to "
            f"{before_head}."
        )
    return UpdateResult(
        ok=False,
        mode="apply",
        update_mode=update_mode,
        fast_forward=fast_forward,
        repo=str(repo),
        submodule_path=submodule_path,
        before_head=before_head,
        target_head=target_head,
        after_head=after_head,
        staged_files=[],
        committed=False,
        commit_hash=None,
        message=message,
        errors=boundary_errors,
        full_update_stage_report=full_update_stage_report,
        target_source=target_source,
        update_receipt=update_receipt,
    )


def update_governance_submodule(
    *,
    repo: Path,
    submodule_path: str = DEFAULT_SUBMODULE_PATH,
    target_ref: str | None = None,
    fetch_remote: str = "origin",
    fetch_ref: str = "main",
    dry_run: bool = True,
    stage: bool = False,
    commit: bool = False,
    allow_detached_target_checkout: bool = False,
    expected_target: str | None = None,
    commit_message: str = "chore(governance): update ai governance submodule",
) -> UpdateResult:
    repo = repo.resolve()
    explicit_target = target_ref is not None
    if target_ref is None:
        target_ref = f"{fetch_remote}/{fetch_ref}" if fetch_ref else "origin/main"
    submodule_repo = (repo / submodule_path).resolve()
    errors: list[str] = []
    before_head = ""
    target_head = ""
    after_head = ""
    target_source = "not_resolved"
    target_resolution: dict[str, Any] = {}
    staged: list[str] = []
    committed = False
    commit_hash: str | None = None
    apply_allowlist: frozenset[str] = frozenset()
    apply_overlap: list[str] = []
    parent_dirty_before: dict[str, DirtyPathSnapshot] | None = None
    ignored_untracked_before: frozenset[str] = frozenset()
    allowed_ignored_transitions: frozenset[str] = frozenset()
    protected_sync_report: dict[str, Any] | None = None
    apply_warning: str | None = None
    update_receipt = skipped_update_receipt(
        "dry_run failed before receipt boundary"
        if dry_run
        else "apply failed before receipt boundary"
    )

    try:
        _require_exact_git_toplevel(repo)
        submodule_path = _resolve_submodule_path(repo, submodule_path)
        submodule_repo = (repo / submodule_path).resolve()
        _require_initialized_git_checkout(submodule_repo)
        _require_no_initial_staged_files(repo)
        _require_clean_nested(submodule_repo)
        hook_dir = effective_hooks_dir(repo, safe_directory=True)
        if not dry_run:
            # F-J: an interrupted protected-hash sync is reported as such (and
            # fails closed) before the generic dirty-overlap refusal hides it.
            pending_sync = inspect_protected_sync_journal(repo, _git_dir(repo))
            if pending_sync is not None:
                protected_sync_report = pending_sync
                raise SubmoduleUpdateError(
                    f"protected-hash sync incomplete: {pending_sync['reason']}"
                )
            apply_allowlist = _submodule_apply_mutation_allowlist(submodule_path, repo, hook_dir)
            overlapping, parent_dirty_before = _capture_parent_dirty_snapshot(
                repo,
                allowlist=apply_allowlist,
            )
            ignored_untracked_before = _ignored_untracked_paths(repo)
            hook_overlapping = _preexisting_unmanaged_hook_overlaps(
                repo,
                submodule_repo,
                hook_dir,
            )
            # Raised after the read-only protected preflight below, so a known
            # protected-file state is reported as such rather than as dirt.
            apply_overlap = sorted(set(overlapping) | set(hook_overlapping))

        try:
            _require_safe_hook_mutation_authority(repo)
        except SubmoduleUpdateError as exc:
            if not dry_run:
                # Keep the existing dirty-scope / unmanaged-hook diagnostic,
                # but refuse before target resolution can fetch into the
                # submodule's Git directory under the shared common directory.
                _require_clean_apply_overlap(apply_overlap)
                raise
            apply_warning = str(exc)

        before_head = _resolve_head(submodule_repo, "HEAD")
        target_head, target_source = _resolve_target_head(
            submodule_repo,
            target_ref=target_ref,
            explicit_target=explicit_target,
            fetch_remote=fetch_remote,
            fetch_ref=fetch_ref,
            dry_run=dry_run,
        )
        if expected_target is not None and target_head != expected_target:
            raise SubmoduleUpdateError("upstream changed after preview; review the new target before applying")
        target_resolution = {
            "target_ref": target_ref,
            "fetch_remote": fetch_remote,
            "fetch_ref": fetch_ref,
            "target_source": target_source,
            "target_fresh_upstream_verified": _fresh_upstream_verified(target_source),
            "target_claim_boundary": _target_claim_boundary(target_source),
            "target_head": target_head,
        }

        # A-3: judge the protected file before anything moves. A HOLD found
        # here leaves the pointer, lock and receipt exactly as they were, so a
        # failed update cannot leave a new version recorded beside an old state.
        protected_preflight = preflight_protected_agents_base(
            repo,
            submodule_repo,
            target_commit=target_head,
            previous_commit=before_head,
            committed_pin=_committed_gitlink(repo, submodule_path),
            git_dir=_git_dir(repo),
        )
        preflight_errors = _protected_sync_blocking_errors(protected_preflight)
        if preflight_errors:
            protected_sync_report = protected_preflight
            hold_stage_report = _build_full_update_stage_report(
                framework_pointer="blocked",
                target_source=target_source,
                protected_hash_sync=protected_preflight["status"],
                governance_maturity_summary=_governance_maturity_stage(repo, submodule_repo),
                details={
                    "protected_hash_sync": protected_preflight,
                    "target_resolution": target_resolution,
                },
            )
            hold = _protected_sync_hold_result(
                repo=repo,
                submodule_path=submodule_path,
                update_mode="held_before_update",
                fast_forward=None,
                before_head=before_head,
                target_head=target_head,
                after_head=before_head,
                errors=preflight_errors,
                protected_sync_report=protected_preflight,
                full_update_stage_report=hold_stage_report,
                target_source=target_source,
                update_receipt=skipped_update_receipt(
                    "protected-hash sync "
                    f"{protected_preflight['status']} before the update: nothing changed; "
                    "no update receipt written"
                ),
                apply_allowlist=apply_allowlist,
                parent_dirty_before=parent_dirty_before,
                ignored_untracked_before=ignored_untracked_before,
                allowed_ignored_transitions=allowed_ignored_transitions,
            )
            if dry_run:
                hold.mode = "dry_run"
                if apply_warning:
                    hold.message += f"; {apply_warning}"
            return hold
        if not dry_run:
            _require_clean_apply_overlap(apply_overlap)

        if not dry_run and before_head == target_head:
            instruction_report = _refresh_repo_local_instructions(
                repo, submodule_repo, framework_commit=before_head, previous_commit=before_head
            )
            protected_sync_report = instruction_report["protected_hash_sync"]
            early_hold = _protected_hold_before_other_writes(
                repo=repo,
                submodule_repo=submodule_repo,
                submodule_path=submodule_path,
                update_mode="already_current",
                fast_forward=True,
                before_head=before_head,
                target_head=target_head,
                after_head=before_head,
                target_source=target_source,
                target_resolution=target_resolution,
                candidate_status="already_current",
                instruction_report=instruction_report,
                apply_allowlist=apply_allowlist,
                parent_dirty_before=parent_dirty_before,
                ignored_untracked_before=ignored_untracked_before,
            )
            if early_hold is not None:
                return early_hold
            hook_report = _ensure_hook_advisory(repo, submodule_repo, hook_dir)
            gitignore_report = _ensure_gitignore_hygiene(repo)
            allowed_ignored_transitions = _freeze_allowed_ignored_transitions(
                repo,
                dirty_before=parent_dirty_before,
                ignored_before=ignored_untracked_before,
            )
            lock_report = _sync_existing_framework_lock(repo, submodule_repo, before_head)
            if (stage or commit) and lock_report["changed_files"]:
                _run_git(repo, ["add", "--", FRAMEWORK_LOCK_RELATIVE_PATH.as_posix()])
            full_update_stage_report = _build_full_update_stage_report(
                framework_pointer=_framework_pointer_status(
                    candidate_status="already_current",
                    target_source=target_source,
                ),
                target_source=target_source,
                repo_local_instruction=instruction_report["status"],
                memory_writer_coverage=_check_memory_writer_coverage(repo),
                hook_validator_enforcement=hook_report["status"],
                existing_memory_normalization=_check_existing_memory_normalization(repo),
                gitignore_hygiene=gitignore_report["status"],
                protected_hash_sync=protected_sync_report["status"],
                governance_maturity_summary=_governance_maturity_stage(repo, submodule_repo),
                details={
                    "repo_local_instruction": instruction_report,
                    "protected_hash_sync": protected_sync_report,
                    "hook_validator_enforcement": hook_report,
                    "gitignore_hygiene": gitignore_report,
                    "framework_lock": lock_report,
                    "target_resolution": target_resolution,
                },
            )
            update_receipt = write_update_receipt(
                tool="external_governance_submodule_updater",
                repo_root=repo,
                framework_root=submodule_repo,
                framework_before=before_head,
                framework_after=before_head,
                update_status="already_current",
                remote_evidence=target_resolution,
            )
            if stage or commit:
                allowed = {
                    submodule_path,
                    "AGENTS.base.md",
                    "AGENTS.md",
                    RECEIPT_RELATIVE_PATH,
                }
                add_args = ["AGENTS.base.md", "AGENTS.md", RECEIPT_RELATIVE_PATH]
                if PROTECTED_BASELINE_RELATIVE_PATH in protected_sync_report["changed_files"]:
                    allowed.add(PROTECTED_BASELINE_RELATIVE_PATH)
                    add_args.append(PROTECTED_BASELINE_RELATIVE_PATH)
                if gitignore_report["changed_files"]:
                    allowed.add(".gitignore")
                    add_args.append(".gitignore")
                if lock_report["changed_files"]:
                    allowed.add(FRAMEWORK_LOCK_RELATIVE_PATH.as_posix())
                    add_args.append(FRAMEWORK_LOCK_RELATIVE_PATH.as_posix())
                _run_git(repo, ["add", "--", *add_args])
                staged = _staged_files(repo)
                if not set(staged) <= allowed:
                    raise SubmoduleUpdateError(
                        f"staged files are outside F-7 full update scope: {staged}"
                    )
                update_receipt["staged"] = RECEIPT_RELATIVE_PATH in staged
            else:
                staged = []
            _verify_parent_dirty_snapshot_unchanged(
                repo,
                allowlist=apply_allowlist,
                before=parent_dirty_before,
                ignored_before=ignored_untracked_before,
                allowed_ignored_transitions=allowed_ignored_transitions,
            )
            if commit and staged:
                _run_git(repo, ["commit", "-m", commit_message])
                committed = True
                commit_hash = _resolve_head(repo, "HEAD")
                _verify_parent_dirty_snapshot_unchanged(
                    repo,
                    allowlist=apply_allowlist,
                    before=parent_dirty_before,
                    ignored_before=ignored_untracked_before,
                    allowed_ignored_transitions=allowed_ignored_transitions,
                )
                _refresh_stage_report_after_commit(
                    full_update_stage_report,
                    repo=repo,
                    framework_root=submodule_repo,
                )
            return UpdateResult(
                ok=True,
                mode="apply",
                update_mode="already_current",
                fast_forward=True,
                repo=str(repo),
                submodule_path=submodule_path,
                before_head=before_head,
                target_head=target_head,
                after_head=before_head,
                staged_files=staged,
                committed=committed,
                commit_hash=commit_hash,
                message="submodule already at target; update receipt written",
                errors=[],
                full_update_stage_report=full_update_stage_report,
                target_source=target_source,
                update_receipt=update_receipt,
            )

        if dry_run:
            fast_forward = _dry_run_fast_forward_status(
                submodule_repo,
                before_head,
                target_head,
            )
            return UpdateResult(
                ok=True,
                mode="dry_run",
                update_mode="dry_run",
                fast_forward=fast_forward,
                repo=str(repo),
                submodule_path=submodule_path,
                before_head=before_head,
                target_head=target_head,
                after_head=before_head,
                staged_files=[],
                committed=False,
                commit_hash=None,
                message="dry run complete; no files modified" + (
                    f"; {apply_warning}" if apply_warning else ""
                ),
                errors=[],
                full_update_stage_report=_build_full_update_stage_report(
                    framework_pointer=_framework_pointer_status(
                        candidate_status=(
                            "already_current" if before_head == target_head else "not_verified"
                        ),
                        target_source=target_source,
                    ),
                    target_source=target_source,
                    repo_local_instruction=_check_repo_local_instruction_coverage(repo),
                    memory_writer_coverage=_check_memory_writer_coverage(repo),
                    hook_validator_enforcement=_report_hook_validator_enforcement(repo, hook_dir),
                    existing_memory_normalization=_check_existing_memory_normalization(repo),
                    gitignore_hygiene=_check_gitignore_hygiene(repo),
                    protected_hash_sync=protected_preflight["status"],
                    governance_maturity_summary=_governance_maturity_stage(repo, submodule_repo),
                    details={
                        "dry_run": True,
                        "target_resolution": target_resolution,
                        "protected_hash_sync": protected_preflight,
                    },
                ),
                target_source=target_source,
                update_receipt=skipped_update_receipt("dry_run"),
            )

        merge_result = _run_git(
            submodule_repo,
            ["merge", "--ff-only", target_head],
            check=False,
        )
        if merge_result.returncode == 0:
            update_mode = "fast_forward"
            fast_forward = True
        elif allow_detached_target_checkout:
            _run_git(submodule_repo, ["checkout", target_head])
            update_mode = "detached_target_checkout"
            fast_forward = False
        else:
            detail = (
                merge_result.stderr
                or merge_result.stdout
                or f"exit {merge_result.returncode}"
            )
            raise SubmoduleUpdateError(
                f"{' '.join(merge_result.command)} failed: {detail}"
            )
        after_head = _resolve_head(submodule_repo, "HEAD")

        if after_head != target_head:
            raise SubmoduleUpdateError(
                f"after_head {after_head} does not match target_head {target_head}"
            )

        instruction_report = _refresh_repo_local_instructions(
            repo, submodule_repo, framework_commit=after_head, previous_commit=before_head
        )
        protected_sync_report = instruction_report["protected_hash_sync"]
        early_hold = _protected_hold_before_other_writes(
            repo=repo,
            submodule_repo=submodule_repo,
            submodule_path=submodule_path,
            update_mode=update_mode,
            fast_forward=fast_forward,
            before_head=before_head,
            target_head=target_head,
            after_head=after_head,
            target_source=target_source,
            target_resolution=target_resolution,
            candidate_status="updated",
            instruction_report=instruction_report,
            apply_allowlist=apply_allowlist,
            parent_dirty_before=parent_dirty_before,
            ignored_untracked_before=ignored_untracked_before,
        )
        if early_hold is not None:
            return early_hold
        hook_report = _ensure_hook_advisory(repo, submodule_repo, hook_dir)
        gitignore_report = _ensure_gitignore_hygiene(repo)
        allowed_ignored_transitions = _freeze_allowed_ignored_transitions(
            repo,
            dirty_before=parent_dirty_before,
            ignored_before=ignored_untracked_before,
        )
        lock_report = _sync_existing_framework_lock(repo, submodule_repo, after_head)
        if (stage or commit) and lock_report["changed_files"]:
            _run_git(repo, ["add", "--", FRAMEWORK_LOCK_RELATIVE_PATH.as_posix()])
        full_update_stage_report = _build_full_update_stage_report(
            framework_pointer=_framework_pointer_status(
                candidate_status="updated",
                target_source=target_source,
            ),
            target_source=target_source,
            repo_local_instruction=instruction_report["status"],
            memory_writer_coverage=_check_memory_writer_coverage(repo),
            hook_validator_enforcement=hook_report["status"],
            existing_memory_normalization=_check_existing_memory_normalization(repo),
            gitignore_hygiene=gitignore_report["status"],
            protected_hash_sync=protected_sync_report["status"],
            governance_maturity_summary=_governance_maturity_stage(repo, submodule_repo),
            details={
                "repo_local_instruction": instruction_report,
                "protected_hash_sync": protected_sync_report,
                "hook_validator_enforcement": hook_report,
                "gitignore_hygiene": gitignore_report,
                "framework_lock": lock_report,
                "target_resolution": target_resolution,
            },
        )
        update_receipt = write_update_receipt(
            tool="external_governance_submodule_updater",
            repo_root=repo,
            framework_root=submodule_repo,
            framework_before=before_head,
            framework_after=after_head,
            update_status="updated",
            remote_evidence=target_resolution,
        )

        if stage or commit:
            allowed = {
                submodule_path,
                "AGENTS.base.md",
                "AGENTS.md",
                RECEIPT_RELATIVE_PATH,
            }
            add_args = [submodule_path, "AGENTS.base.md", "AGENTS.md", RECEIPT_RELATIVE_PATH]
            if PROTECTED_BASELINE_RELATIVE_PATH in protected_sync_report["changed_files"]:
                allowed.add(PROTECTED_BASELINE_RELATIVE_PATH)
                add_args.append(PROTECTED_BASELINE_RELATIVE_PATH)
            if gitignore_report["changed_files"]:
                allowed.add(".gitignore")
                add_args.append(".gitignore")
            if lock_report["changed_files"]:
                allowed.add(FRAMEWORK_LOCK_RELATIVE_PATH.as_posix())
                add_args.append(FRAMEWORK_LOCK_RELATIVE_PATH.as_posix())
            _run_git(repo, ["add", "--", *add_args])
            staged = _staged_files(repo)
            if not set(staged) <= allowed:
                raise SubmoduleUpdateError(
                    f"staged files are outside F-7 full update scope: {staged}"
                )
            update_receipt["staged"] = RECEIPT_RELATIVE_PATH in staged
        else:
            staged = []

        _verify_parent_dirty_snapshot_unchanged(
            repo,
            allowlist=apply_allowlist,
            before=parent_dirty_before,
            ignored_before=ignored_untracked_before,
            allowed_ignored_transitions=allowed_ignored_transitions,
        )
        if commit:
            _run_git(repo, ["commit", "-m", commit_message])
            committed = True
            commit_hash = _resolve_head(repo, "HEAD")
            _verify_parent_dirty_snapshot_unchanged(
                repo,
                allowlist=apply_allowlist,
                before=parent_dirty_before,
                ignored_before=ignored_untracked_before,
                allowed_ignored_transitions=allowed_ignored_transitions,
            )
            _refresh_stage_report_after_commit(
                full_update_stage_report,
                repo=repo,
                framework_root=submodule_repo,
            )

        return UpdateResult(
            ok=True,
            mode="apply",
            update_mode=update_mode,
            fast_forward=fast_forward,
            repo=str(repo),
            submodule_path=submodule_path,
            before_head=before_head,
            target_head=target_head,
            after_head=after_head,
            staged_files=staged,
            committed=committed,
            commit_hash=commit_hash,
            message="submodule pointer update complete",
            errors=[],
            full_update_stage_report=full_update_stage_report,
            target_source=target_source,
            update_receipt=update_receipt,
        )
    except (SubmoduleUpdateError, OSError) as exc:
        error = str(exc)
        if isinstance(exc, OSError):
            error = f"{type(exc).__name__}: {error}"
        errors.append(error)
        if parent_dirty_before is not None:
            try:
                _verify_parent_dirty_snapshot_unchanged(
                    repo,
                    allowlist=apply_allowlist,
                    before=parent_dirty_before,
                    ignored_before=ignored_untracked_before,
                    allowed_ignored_transitions=allowed_ignored_transitions,
                )
            except (SubmoduleUpdateError, OSError) as boundary_exc:
                boundary_error = str(boundary_exc)
                if isinstance(boundary_exc, OSError):
                    boundary_error = (
                        f"{type(boundary_exc).__name__}: {boundary_error}"
                    )
                if boundary_error not in errors:
                    errors.append(boundary_error)
        try:
            if _is_initialized_git_checkout(submodule_repo):
                current_head = _resolve_head(submodule_repo, "HEAD")
                if not before_head:
                    before_head = current_head
                if not after_head:
                    after_head = current_head
        except Exception:
            pass
        # A-3: a receipt written earlier in this run says "updated"; the run
        # failed, so the receipt on disk must say so rather than claim success.
        if update_receipt.get("status") == "written":
            try:
                # Ask the index itself: `git add` may have run even if a later
                # scope check failed before the receipt was marked as staged.
                was_staged = bool(update_receipt.get("staged")) or bool(
                    _run_git(
                        repo,
                        ["diff", "--cached", "--name-only", "--", RECEIPT_RELATIVE_PATH],
                        check=False,
                    ).stdout.strip()
                )
                update_receipt = write_update_receipt(
                    tool="external_governance_submodule_updater",
                    repo_root=repo,
                    framework_root=submodule_repo,
                    framework_before=before_head or None,
                    framework_after=after_head or None,
                    update_status="failed",
                    remote_evidence=target_resolution or None,
                    warnings=list(errors),
                )
                if was_staged and not committed:
                    # The index would otherwise still carry the success receipt.
                    _run_git(repo, ["add", "--", RECEIPT_RELATIVE_PATH])
                    update_receipt["staged"] = True
                elif committed:
                    errors.append(
                        f"commit {commit_hash} already records an 'updated' receipt; the "
                        "working-tree receipt now says failed"
                    )
            except (OSError, SubmoduleUpdateError) as receipt_exc:
                errors.append(
                    f"update receipt still records a successful update and could not be "
                    f"rewritten ({type(receipt_exc).__name__}: {receipt_exc}); do not rely on it"
                )
        return UpdateResult(
            ok=False,
            mode="dry_run" if dry_run else "apply",
            update_mode="failed",
            fast_forward=None,
                repo=str(repo),
                submodule_path=submodule_path,
                before_head=before_head,
                target_head=target_head,
                after_head=after_head,
                staged_files=staged,
                committed=committed,
                commit_hash=commit_hash,
                message="submodule pointer update failed",
            errors=errors,
            full_update_stage_report=_build_full_update_stage_report(
                framework_pointer=(
                    "not_present"
                    if errors and "submodule not registered" in errors[0]
                    else "blocked"
                ),
                target_source=target_source,
                protected_hash_sync=(
                    protected_sync_report["status"]
                    if protected_sync_report is not None
                    else "not_verified"
                ),
                governance_maturity_summary=_governance_maturity_stage(repo, submodule_repo),
                details={
                    "errors": errors,
                    "target_resolution": target_resolution,
                    "protected_hash_sync": protected_sync_report,
                },
            ),
            target_source=target_source,
            update_receipt=update_receipt,
        )


def format_human(result: UpdateResult) -> str:
    lines = [
        f"ok={result.ok}",
        f"mode={result.mode}",
        f"update_mode={result.update_mode}",
        f"fast_forward={result.fast_forward if result.fast_forward is not None else '-'}",
        f"repo={result.repo}",
        f"submodule_path={result.submodule_path}",
        f"before_head={result.before_head}",
        f"target_head={result.target_head}",
        f"target_source={result.target_source}",
        f"after_head={result.after_head}",
        f"staged_files={','.join(result.staged_files) if result.staged_files else '-'}",
        f"committed={result.committed}",
        f"commit_hash={result.commit_hash or '-'}",
        f"message={result.message}",
        f"update_receipt_status={result.update_receipt.get('status', '-')}",
        f"update_receipt_path={result.update_receipt.get('path', '-')}",
        f"update_receipt_staged={result.update_receipt.get('staged', False)}",
        "full_update_stage_report:",
        f"- framework_pointer={result.full_update_stage_report.get('framework_pointer')}",
        f"- repo_local_instruction={result.full_update_stage_report.get('repo_local_instruction')}",
        f"- memory_writer_coverage={result.full_update_stage_report.get('memory_writer_coverage')}",
        f"- hook_validator_enforcement={result.full_update_stage_report.get('hook_validator_enforcement')}",
        f"- existing_memory_normalization={result.full_update_stage_report.get('existing_memory_normalization')}",
        f"- protected_hash_sync={result.full_update_stage_report.get('protected_hash_sync')}",
        f"- target_source={result.full_update_stage_report.get('target_source')}",
        (
            "- target_fresh_upstream_verified="
            f"{result.full_update_stage_report.get('target_fresh_upstream_verified')}"
        ),
        (
            "- target_claim_boundary="
            f"{result.full_update_stage_report.get('target_claim_boundary')}"
        ),
        (
            "- final_status_scope="
            f"{result.full_update_stage_report.get('final_status_scope')}"
        ),
        f"- final_status={result.full_update_stage_report.get('final_status')}",
    ]
    details = result.full_update_stage_report.get("details")
    protected_sync = details.get("protected_hash_sync") if isinstance(details, dict) else None
    if protected_sync:
        lines.extend(format_protected_hash_sync(protected_sync))
    lines.extend(
        _format_governance_maturity_stage(
            result.full_update_stage_report.get("governance_maturity_summary")
        )
    )
    lines.extend(_format_ai_governance_update_result(result.ai_governance_update_result))
    lines.extend(_format_final_report_requirement(result.final_report_requirement))
    if result.errors:
        lines.append("errors:")
        lines.extend(f"- {error}" for error in result.errors)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Update an external repo ai-governance-framework submodule with path-limited staging."
    )
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--submodule-path", default=DEFAULT_SUBMODULE_PATH)
    parser.add_argument("--target-ref")
    parser.add_argument("--fetch-remote", default="origin")
    parser.add_argument("--fetch-ref", default="main")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--stage", action="store_true")
    parser.add_argument("--commit", action="store_true")
    parser.add_argument(
        "--allow-detached-target-checkout",
        action="store_true",
        help=(
            "Allow non-fast-forward updates by checking out the fetched target "
            "commit in the nested submodule. Default is ff-only refusal."
        ),
    )
    parser.add_argument(
        "--commit-message",
        default="chore(governance): update ai governance submodule",
    )
    parser.add_argument("--format", choices=["human", "json"], default="human")
    args = parser.parse_args(argv)

    result = update_governance_submodule(
        repo=args.repo,
        submodule_path=args.submodule_path,
        target_ref=args.target_ref,
        fetch_remote=args.fetch_remote,
        fetch_ref=args.fetch_ref,
        dry_run=not args.apply,
        stage=args.stage,
        commit=args.commit,
        allow_detached_target_checkout=args.allow_detached_target_checkout,
        commit_message=args.commit_message,
    )

    if args.format == "json":
        _print_console_safe(json.dumps(asdict(result), indent=2))
    else:
        _print_console_safe(format_human(result))

    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
