#!/usr/bin/env python3
"""
Report-only diagnostics for AI Governance adoption posture.

This command reads local filesystem and local git metadata only. It does not
install, update, delete, fetch, stage, rewrite, or enforce anything.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from governance_tools.hook_install_validator import (
    _normalize_framework_root, _resolve_hook_dir, is_self_hosted_framework,
)
from governance_tools.hook_host_probe import parse_version, probe_hosts
from governance_tools.hook_infra_installer import (
    CLAUDE_CLEANUP_EVENTS, CLAUDE_CLEANUP_NOTE, CODEX_OBSERVATIONS, CODEX_OBSERVER,
    codex_observer_handler, verify_claude_worktree_cleanup,
)
from runtime_hooks.core._bound_session_start import configured_memory_delivery_opt_ins


REPORT_VERSION = "0.1"
COMMON_FRAMEWORK_PATHS = (
    "additional/ai-governance-framework",
    ".ai-governance-framework",
    "ai-governance-framework",
)
FRAMEWORK_REQUIRED_SELF_CONTAINED = (
    "governance_tools",
    "runtime_hooks",
    "governance/runtime_injection_snapshot.v0.yaml",
)


@dataclass
class ClassifiedValue:
    value: str
    confidence: str = "medium"
    checked: bool = True
    reasons: list[str] = field(default_factory=list)


@dataclass
class PinStatus:
    value: str
    checked: bool
    remote_tracking_ref: str | None = None
    remote_tracking_freshness: str = "unknown"
    last_fetch: str | None = None
    reasons: list[str] = field(default_factory=list)


@dataclass
class Finding:
    severity: str
    code: str
    message: str


@dataclass
class AdoptionDoctorReport:
    report_version: str
    repo_root: str
    report_only: bool
    adoption_class: ClassifiedValue
    self_contained: ClassifiedValue
    runtime_capable: ClassifiedValue
    root_level_leftover_runtime_hooks: ClassifiedValue
    framework_submodule: ClassifiedValue
    submodule_pin: PinStatus
    external_framework_dependency: ClassifiedValue
    hook_config_framework_root: ClassifiedValue
    findings: list[Finding] = field(default_factory=list)
    claim_boundary: str = (
        "This report does not install, update, delete, fetch, stage, rewrite, "
        "or enforce anything."
    )


def _resolve(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        _resolve(path).relative_to(_resolve(parent))
        return True
    except ValueError:
        return False


def _repo_relative(repo_root: Path, path: Path) -> str:
    try:
        return _resolve(path).relative_to(_resolve(repo_root)).as_posix()
    except ValueError:
        return str(_resolve(path))


def _looks_like_framework_root(path: Path) -> bool:
    path = _resolve(path)
    return (
        (path / "governance_tools").is_dir()
        or (path / "runtime_hooks").is_dir()
        or (path / "governance" / "runtime_injection_snapshot.v0.yaml").is_file()
    )


def _audit_surface_present(repo_root: Path) -> bool:
    return any(
        (repo_root / rel).exists()
        for rel in (
            ".governance/baseline.yaml",
            "contract.yaml",
            "AGENTS.md",
            "AGENTS.base.md",
            "PLAN.md",
            "governance",
        )
    )


def _read_hook_framework_root(repo_root: Path) -> Path | None:
    config = _resolve_hook_dir(repo_root) / "ai-governance-framework-root"
    if not config.is_file():
        return None
    raw = config.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return None
    return _resolve(_normalize_framework_root(raw))


def _parse_gitmodules_entries(repo_root: Path) -> list[tuple[str, str]]:
    """Declared submodules as (path, url).

    The url matters: a consumer may mount the framework at any path, and when the
    checkout is missing there is no content to inspect. The url is then the only
    remaining evidence of what the path was meant to be.
    """
    gitmodules = repo_root / ".gitmodules"
    if not gitmodules.is_file():
        return []
    entries: list[tuple[str, str]] = []
    current_path: str | None = None
    current_url: str = ""
    for raw_line in gitmodules.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if line.startswith("[submodule "):
            if current_path:
                entries.append((current_path, current_url))
            current_path, current_url = None, ""
            continue
        if "=" not in line:
            continue
        key, value = [part.strip() for part in line.split("=", 1)]
        if key == "path" and value:
            current_path = value
        elif key == "url":
            current_url = value
    if current_path:
        entries.append((current_path, current_url))
    return entries


def _parse_gitmodules(repo_root: Path) -> list[str]:
    return [path for path, _url in _parse_gitmodules_entries(repo_root)]


def _framework_candidates(repo_root: Path, explicit_framework_root: Path | None) -> list[tuple[str, Path]]:
    candidates: list[tuple[str, Path]] = []
    if explicit_framework_root is not None:
        return [("explicit", explicit_framework_root)]
    if is_self_hosted_framework(repo_root):
        return [("self_hosted", repo_root)]

    hook_root = _read_hook_framework_root(repo_root)
    if hook_root is not None:
        candidates.append(("hook_config", hook_root))

    for rel in _parse_gitmodules(repo_root):
        candidates.append(("gitmodules", repo_root / rel))

    for rel in COMMON_FRAMEWORK_PATHS:
        candidates.append(("common_path", repo_root / rel))

    seen: set[str] = set()
    unique: list[tuple[str, Path]] = []
    for source, path in candidates:
        key = str(_resolve(path)).lower()
        if key not in seen:
            seen.add(key)
            unique.append((source, path))
    return unique


def _select_framework_candidate(
    repo_root: Path,
    explicit_framework_root: Path | None,
) -> tuple[str | None, Path | None, bool, list[str]]:
    reasons: list[str] = []
    external_seen = False
    fallback: tuple[str | None, Path | None] = (None, None)
    for source, candidate in _framework_candidates(repo_root, explicit_framework_root):
        if _looks_like_framework_root(candidate):
            if _is_relative_to(candidate, repo_root):
                reasons.append(f"{source} framework root is inside repo: {_repo_relative(repo_root, candidate)}")
                return source, _resolve(candidate), external_seen, reasons
            external_seen = True
            fallback = (source, _resolve(candidate))
            reasons.append(f"{source} framework root is outside repo: {_resolve(candidate)}")
    return fallback[0], fallback[1], external_seen, reasons


_FRAMEWORK_SUBMODULE_NAMES = frozenset(
    rel.rsplit("/", 1)[-1] for rel in COMMON_FRAMEWORK_PATHS
)


@dataclass(frozen=True)
class SubmoduleResolution:
    """Which declared submodule is the framework, decided once.

    Previously three call sites each took `.gitmodules` entry [0]. A consumer
    that declares an unrelated submodule first — CFU declares `Host/DMF` before
    `ai-governance-framework` — had its topology classified from the wrong
    directory, and its framework pin computed from it too. The repo reported
    `framework_topology=unknown` while F-7 was concurrently updating it through
    the `submodule_consumer` path.

    Declaration order carries no meaning, so it is not consulted. Identity comes
    from the explicit framework root when one is given, then from content, then
    from the canonical names. When more than one candidate survives, this fails
    closed rather than picking one.
    """

    path: str | None
    status: str  # "resolved" | "ambiguous" | "no_framework_declared" | "none_declared"
    reasons: list[str] = field(default_factory=list)
    candidates: tuple[str, ...] = ()


def _is_framework_submodule_name(rel: str) -> bool:
    normalized = rel.replace("\\", "/").strip("/")
    return normalized in COMMON_FRAMEWORK_PATHS or normalized.rsplit("/", 1)[-1] in _FRAMEWORK_SUBMODULE_NAMES


def _declares_framework(path: str, url: str) -> bool:
    """Declarative identity, from path or url.

    Matches `manual_update_advisory._is_framework_submodule`. A consumer may
    mount the framework anywhere — `vendor/governance` with the framework's url
    is still the framework — and this is the only signal that survives a missing
    checkout, where there is nothing to inspect.
    """
    return "ai-governance-framework" in f"{path} {url}".lower()


def _resolve_framework_submodule(
    repo_root: Path,
    explicit_framework_root: Path | None = None,
) -> SubmoduleResolution:
    entries = _parse_gitmodules_entries(repo_root)
    declared = [path for path, _url in entries]
    if not declared:
        return SubmoduleResolution(None, "none_declared", [".gitmodules does not declare a submodule"])

    # An unrelated submodule cannot override a named framework declaration.
    by_declaration = [rel for rel, url in entries if _declares_framework(rel, url)]
    if explicit_framework_root is not None:
        target = _resolve(explicit_framework_root)
        for rel in by_declaration or declared:
            if _resolve(repo_root / rel) == target:
                return SubmoduleResolution(
                    rel,
                    "resolved",
                    [f"explicit framework root matches declared submodule {rel}"],
                    tuple(declared),
                )

    by_content = [rel for rel in declared if _looks_like_framework_root(repo_root / rel)]

    # Declaration first, because it is the stronger signal and the only one that
    # survives a missing checkout. `_looks_like_framework_root` accepts a bare
    # `runtime_hooks/` directory, so an unrelated submodule can collide with a
    # real framework on content alone; asking content first turned that into a
    # spurious `ambiguous` without ever consulting identity.
    if len(by_declaration) == 1:
        return SubmoduleResolution(
            by_declaration[0],
            "resolved",
            [f"declared submodule {by_declaration[0]} is identified as the framework by path or url"],
            tuple(declared),
        )
    if len(by_declaration) > 1:
        # Several declare themselves the framework; prefer the one that is
        # actually checked out, and fail closed when that does not separate them.
        checked_out = [rel for rel in by_declaration if rel in by_content]
        if len(checked_out) == 1:
            return SubmoduleResolution(
                checked_out[0],
                "resolved",
                [
                    f"{len(by_declaration)} declared submodules identify as the framework; "
                    f"only {checked_out[0]} is checked out"
                ],
                tuple(by_declaration),
            )
        return SubmoduleResolution(
            None,
            "ambiguous",
            [f"more than one declared submodule identifies as the framework: {', '.join(by_declaration)}"],
            tuple(by_declaration),
        )

    # No declarative identity: fall back to content, for a framework mounted at
    # an unrecognised path with an unrecognised url.
    if len(by_content) == 1:
        return SubmoduleResolution(
            by_content[0],
            "resolved",
            [f"declared submodule {by_content[0]} contains framework files"],
            tuple(declared),
        )
    if len(by_content) > 1:
        return SubmoduleResolution(
            None,
            "ambiguous",
            [f"more than one declared submodule looks like a framework root: {', '.join(by_content)}"],
            tuple(by_content),
        )

    by_name = [rel for rel in declared if _is_framework_submodule_name(rel)]
    if len(by_name) == 1:
        return SubmoduleResolution(
            by_name[0],
            "resolved",
            [f"declared submodule {by_name[0]} matches a known framework path name"],
            tuple(declared),
        )
    if len(by_name) > 1:
        return SubmoduleResolution(
            None,
            "ambiguous",
            [f"more than one declared submodule matches a framework path name: {', '.join(by_name)}"],
            tuple(by_name),
        )

    return SubmoduleResolution(
        None,
        "no_framework_declared",
        [f".gitmodules declares {len(declared)} submodule(s), none of which is a framework: {', '.join(declared)}"],
        tuple(declared),
    )


def _classify_submodule(repo_root: Path, resolution: SubmoduleResolution) -> ClassifiedValue:
    if resolution.status == "ambiguous":
        # Fail closed: picking one would reinstate the defect this replaced.
        return ClassifiedValue("ambiguous", confidence="high", reasons=resolution.reasons)
    submodule_path = resolution.path
    if not submodule_path:
        return ClassifiedValue("not_applicable", confidence="high", reasons=resolution.reasons)

    abs_path = repo_root / submodule_path
    if not abs_path.exists():
        return ClassifiedValue(
            "declared_missing",
            confidence="high",
            reasons=[f".gitmodules declares {submodule_path}, but the path is missing"],
        )
    if _looks_like_framework_root(abs_path):
        return ClassifiedValue(
            "initialized",
            confidence="high",
            reasons=[f".gitmodules declares initialized framework path {submodule_path}"],
        )
    return ClassifiedValue(
        "partial_or_uninitialized",
        confidence="high",
        reasons=[f".gitmodules declares {submodule_path}, but required framework files are incomplete"],
    )


def _classify_adoption(
    repo_root: Path,
    framework_source: str | None,
    framework_root: Path | None,
    external_seen: bool,
    reasons: list[str],
    submodule: ClassifiedValue,
) -> ClassifiedValue:
    # Passed in rather than recomputed: this used to call _classify_submodule a
    # second time, so the topology shown and the topology used could diverge.
    if submodule.value == "initialized":
        return ClassifiedValue("submodule_consumer", confidence="high", reasons=submodule.reasons)
    if submodule.value == "ambiguous":
        return ClassifiedValue(
            "unknown",
            confidence="medium",
            reasons=submodule.reasons + ["framework submodule could not be uniquely identified"],
        )
    if submodule.value in {"declared_missing", "partial_or_uninitialized"}:
        return ClassifiedValue(
            "unknown",
            confidence="medium",
            reasons=submodule.reasons + ["declared framework submodule evidence is incomplete"],
        )

    if framework_root is not None and _is_relative_to(framework_root, repo_root):
        if framework_source == "gitmodules":
            return ClassifiedValue("unknown", confidence="medium", reasons=submodule.reasons)
        return ClassifiedValue(
            "repo_owned_framework_path",
            confidence="high",
            reasons=reasons or [f"framework root resolves inside repo: {_repo_relative(repo_root, framework_root)}"],
        )

    if _audit_surface_present(repo_root):
        copy_reasons = ["governance audit surface exists, but no repo-owned framework checkout was found"]
        if external_seen or framework_root is not None:
            copy_reasons.append("observed framework dependency resolves outside the target repo")
        return ClassifiedValue("copy_based", confidence="medium", reasons=copy_reasons)

    return ClassifiedValue("unknown", confidence="low", reasons=["insufficient adoption evidence"])


def _classify_self_contained(repo_root: Path, framework_root: Path | None) -> ClassifiedValue:
    if framework_root is None:
        return ClassifiedValue("no", confidence="medium", reasons=["no framework root was found"])
    if not _is_relative_to(framework_root, repo_root):
        return ClassifiedValue("no", confidence="high", reasons=["framework root resolves outside the target repo"])

    missing = [rel for rel in FRAMEWORK_REQUIRED_SELF_CONTAINED if not (framework_root / rel).exists()]
    if missing:
        return ClassifiedValue(
            "no",
            confidence="high",
            reasons=[
                f"framework root is repo-owned, but static runtime surface is incomplete: {', '.join(missing)}",
                "this does not evaluate hooks, pin freshness, runtime smoke, full installer, tests, or enforcement",
            ],
        )
    return ClassifiedValue(
        "yes",
        confidence="high",
        reasons=[
            "framework root is inside the target repo and required static runtime surfaces are present",
            "this does not prove hooks installed, pin fresh, runtime smoke passed, all tests passed, or enforcement",
        ],
    )


def _classify_root_runtime_hooks(repo_root: Path, framework_root: Path | None) -> ClassifiedValue:
    root_hooks = repo_root / "runtime_hooks"
    if not root_hooks.exists():
        return ClassifiedValue("absent", confidence="high", reasons=["root-level runtime_hooks is absent"])
    if framework_root is not None and _resolve(framework_root) == _resolve(repo_root):
        return ClassifiedValue(
            "present_expected_framework_repo",
            confidence="high",
            reasons=["target repo itself appears to be the framework repo"],
        )
    return ClassifiedValue(
        "present",
        confidence="high",
        reasons=["root-level runtime_hooks exists outside the selected framework checkout"],
    )


def _classify_external_dependency(repo_root: Path, framework_root: Path | None) -> ClassifiedValue:
    if framework_root is not None and not _is_relative_to(framework_root, repo_root):
        return ClassifiedValue("observed", confidence="high", reasons=[f"framework root is external: {_resolve(framework_root)}"])
    return ClassifiedValue("not_observed", confidence="medium", reasons=["no external framework root dependency was observed"])


def _classify_hook_config_framework_root(repo_root: Path) -> ClassifiedValue:
    hook_root = _read_hook_framework_root(repo_root)
    if hook_root is None:
        return ClassifiedValue(
            "absent",
            confidence="high",
            reasons=["hook framework-root config is absent"],
        )
    if _is_relative_to(hook_root, repo_root):
        return ClassifiedValue(
            "inside_repo",
            confidence="high",
            reasons=[f"hook framework-root config points inside repo: {_repo_relative(repo_root, hook_root)}"],
        )
    return ClassifiedValue(
        "external",
        confidence="high",
        reasons=[f"hook framework-root config points outside repo: {_resolve(hook_root)}"],
    )


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    resolved_cwd = cwd.resolve()
    return subprocess.run(
        ["git", "-c", f"safe.directory={resolved_cwd.as_posix()}", *args],
        cwd=resolved_cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _git_stdout(args: list[str], cwd: Path) -> str | None:
    completed = _run_git(args, cwd)
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _git_dir(cwd: Path) -> Path | None:
    raw = _git_stdout(["rev-parse", "--git-dir"], cwd)
    if not raw:
        return None
    git_dir = Path(raw)
    if not git_dir.is_absolute():
        git_dir = cwd / git_dir
    return _resolve(git_dir)


def _is_git_worktree_root(cwd: Path) -> bool:
    top_level = _git_stdout(["rev-parse", "--show-toplevel"], cwd)
    if not top_level:
        return False
    return _resolve(Path(top_level)) == _resolve(cwd)


def _last_fetch(cwd: Path) -> tuple[str, str | None]:
    git_dir = _git_dir(cwd)
    if git_dir is None:
        return "unknown", None
    fetch_head = git_dir / "FETCH_HEAD"
    if not fetch_head.exists():
        return "unknown", None
    timestamp = datetime.fromtimestamp(fetch_head.stat().st_mtime, timezone.utc).isoformat()
    return "observed", timestamp


def _is_ancestor(cwd: Path, left: str, right: str) -> bool | None:
    completed = _run_git(["merge-base", "--is-ancestor", left, right], cwd)
    if completed.returncode == 0:
        return True
    if completed.returncode == 1:
        return False
    return None


def _pin_subject(repo_root: Path, framework_root: Path) -> str:
    if _is_relative_to(framework_root, repo_root):
        return f"framework root {_repo_relative(repo_root, framework_root)}"
    return f"framework root {_resolve(framework_root)}"


def _classify_git_root_pin(framework_root: Path, subject: str) -> PinStatus:
    if not _is_git_worktree_root(framework_root):
        return PinStatus(
            "not_applicable",
            checked=True,
            reasons=[f"{subject} is not a git repo; no local tracking comparison is available"],
        )

    head = _git_stdout(["rev-parse", "HEAD"], framework_root)
    if not head:
        return PinStatus("unknown", checked=True, reasons=[f"unable to read {subject} HEAD"])

    revision = f"{subject} checkout HEAD={head}"
    upstream = _git_stdout(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], framework_root)
    if not upstream:
        for candidate in ("origin/main", "origin/HEAD"):
            resolved = _git_stdout(["rev-parse", "--verify", candidate], framework_root)
            if resolved:
                upstream = candidate
                break
    if not upstream:
        freshness, last_fetch = _last_fetch(framework_root)
        return PinStatus(
            "unknown",
            checked=True,
            remote_tracking_freshness=freshness,
            last_fetch=last_fetch,
            reasons=[revision, "no local remote-tracking ref is available; no fetch was attempted"],
        )

    tracking = _git_stdout(["rev-parse", "--verify", upstream], framework_root)
    freshness, last_fetch = _last_fetch(framework_root)
    if not tracking:
        return PinStatus(
            "unknown",
            checked=True,
            remote_tracking_ref=upstream,
            remote_tracking_freshness=freshness,
            last_fetch=last_fetch,
            reasons=[revision, "local remote-tracking ref could not be resolved; no fetch was attempted"],
        )

    revision += f", local {upstream}={tracking}"
    if head == tracking:
        return PinStatus(
            "current_vs_local_tracking",
            checked=True,
            remote_tracking_ref=upstream,
            remote_tracking_freshness=freshness,
            last_fetch=last_fetch,
            reasons=[
                f"{subject} HEAD matches the local remote-tracking ref",
                revision,
                "this does not prove the pin matches the true current remote head",
            ],
        )

    head_behind = _is_ancestor(framework_root, head, tracking)
    tracking_behind = _is_ancestor(framework_root, tracking, head)
    if head_behind is True:
        value = "behind_local_tracking"
        reason = f"{subject} HEAD is behind the local remote-tracking ref"
    elif tracking_behind is True:
        value = "ahead_or_diverged_vs_local_tracking"
        reason = f"{subject} HEAD is ahead of the local remote-tracking ref"
    else:
        value = "ahead_or_diverged_vs_local_tracking"
        reason = f"{subject} HEAD has diverged from the local remote-tracking ref"
    return PinStatus(
        value,
        checked=True,
        remote_tracking_ref=upstream,
        remote_tracking_freshness=freshness,
        last_fetch=last_fetch,
        reasons=[reason, revision, "no fetch was attempted"],
    )


def _classify_pin(
    repo_root: Path,
    framework_submodule: ClassifiedValue,
    selected_framework_root: Path | None,
    resolution: SubmoduleResolution,
) -> PinStatus:
    if resolution.status == "ambiguous":
        # Checked before the hook root, not after. A hook root pointing at one of
        # several framework candidates would otherwise let the pin choose a
        # subject while the topology refuses to — `framework_submodule=ambiguous`
        # beside `submodule_pin=current_vs_local_tracking`, which is the
        # cross-surface disagreement this resolution exists to remove.
        return PinStatus("unknown", checked=True, reasons=resolution.reasons)

    # Same resolution the topology used, so the pin cannot describe a different
    # directory than the one classified.
    submodule_path = resolution.path
    if submodule_path:
        submodule_root = repo_root / submodule_path
        if framework_submodule.value != "initialized":
            return PinStatus("unknown", checked=True, reasons=["framework submodule is not initialized"])
        return _classify_git_root_pin(submodule_root, _pin_subject(repo_root, submodule_root))

    if selected_framework_root is not None and _looks_like_framework_root(selected_framework_root):
        return _classify_git_root_pin(
            selected_framework_root,
            _pin_subject(repo_root, selected_framework_root),
        )

    return PinStatus("not_applicable", checked=True, reasons=["no local framework git root was available"])


def _findings(report: AdoptionDoctorReport) -> list[Finding]:
    findings: list[Finding] = []
    if report.adoption_class.value == "copy_based":
        findings.append(
            Finding(
                "info",
                "copy_based_audit_surface",
                "Copy-based adoption is audit-surface only; it is not runtime self-contained governance.",
            )
        )
    if report.external_framework_dependency.value == "observed":
        findings.append(
            Finding(
                "warning",
                "external_framework_dependency",
                "Framework root resolves outside the target repo; self-contained runtime claims are not supported.",
            )
        )
    if (
        report.hook_config_framework_root.value == "external"
        and report.adoption_class.value in {"repo_owned_framework_path", "submodule_consumer"}
    ):
        findings.append(
            Finding(
                "warning",
                "external_hook_framework_root",
                "Git hooks are configured for an external framework checkout. "
                "Static configuration does not prove which version ran.",
            )
        )
    if report.root_level_leftover_runtime_hooks.value == "present":
        findings.append(
            Finding(
                "warning",
                "root_level_runtime_hooks",
                "Root-level runtime_hooks exists outside the selected framework checkout.",
            )
        )
    if report.framework_submodule.value in {"declared_missing", "partial_or_uninitialized"}:
        findings.append(
            Finding(
                "warning",
                "submodule_not_initialized",
                "A framework submodule path is declared but is missing or incomplete.",
            )
        )
    if report.submodule_pin.value == "behind_local_tracking":
        findings.append(
            Finding(
                "warning",
                "pin_behind_local_tracking",
                "Framework pin is behind the local remote-tracking ref; this is evidence, not a blocker.",
            )
        )
    if report.submodule_pin.value == "unknown":
        findings.append(
            Finding(
                "unknown",
                "pin_status_unknown",
                "Framework pin status could not be determined from local metadata.",
            )
        )
    return findings


def _gitlink_mismatch_finding(repo_root: Path, submodule_path: str) -> Finding | None:
    submodule_root = repo_root / submodule_path
    if not _is_git_worktree_root(repo_root) or not _is_git_worktree_root(submodule_root):
        return None
    # Git index paths are normalized (no "./", forward slashes); .gitmodules may not be.
    index_path = PurePosixPath(submodule_path.replace("\\", "/")).as_posix()
    entry = _git_stdout(["ls-files", "--stage", "-z", "--", f":(literal){index_path}"], repo_root)
    if not entry:
        return None
    metadata, separator, path = entry.rstrip("\0").partition("\t")
    fields = metadata.split()
    if not separator or path != index_path or len(fields) != 3 or fields[0] != "160000" or fields[2] != "0":
        return None
    head = _git_stdout(["rev-parse", "--verify", "HEAD"], submodule_root)
    if not head or head == fields[1]:
        return None
    return Finding(
        "warning",
        "checkout_differs_from_gitlink",
        "The checked-out framework submodule commit differs from the commit the consumer records "
        "for that path. Which commit any hook runs is not established here. This is evidence, not a blocker.",
    )


def inspect_adoption(repo_root: Path, framework_root: Path | None = None) -> AdoptionDoctorReport:
    repo_root = _resolve(repo_root)
    explicit_framework_root = _resolve(framework_root) if framework_root is not None else None
    submodule_resolution = _resolve_framework_submodule(repo_root, explicit_framework_root)
    requested = explicit_framework_root
    if submodule_resolution.path:
        # A consumer's own pin cannot describe a different explicit checkout.
        pinned = _resolve(repo_root / submodule_resolution.path)
        if requested is not None and requested != pinned:
            submodule_resolution = SubmoduleResolution(
                None, "ambiguous",
                [f"Requested framework root {requested} conflicts with declared checkout {pinned}."],
                submodule_resolution.candidates,
            )
        requested = pinned
    framework_source, selected_framework_root, external_seen, framework_reasons = _select_framework_candidate(
        repo_root, requested,
    )
    if submodule_resolution.status == "ambiguous":
        selected_framework_root = None
    submodule = _classify_submodule(repo_root, submodule_resolution)
    adoption_class = _classify_adoption(
        repo_root,
        framework_source,
        selected_framework_root,
        external_seen,
        framework_reasons,
        submodule,
    )
    runtime_capable = ClassifiedValue(
        "not_checked",
        confidence="high",
        checked=False,
        reasons=["runtime smoke is out of scope for the static report-only doctor"],
    )
    report = AdoptionDoctorReport(
        report_version=REPORT_VERSION,
        repo_root=str(repo_root),
        report_only=True,
        adoption_class=adoption_class,
        self_contained=_classify_self_contained(repo_root, selected_framework_root),
        runtime_capable=runtime_capable,
        root_level_leftover_runtime_hooks=_classify_root_runtime_hooks(repo_root, selected_framework_root),
        framework_submodule=submodule,
        submodule_pin=_classify_pin(repo_root, submodule, selected_framework_root, submodule_resolution),
        external_framework_dependency=_classify_external_dependency(repo_root, selected_framework_root),
        hook_config_framework_root=_classify_hook_config_framework_root(repo_root),
    )
    report.findings = _findings(report)
    if submodule_resolution.path and submodule.value == "initialized":
        mismatch = _gitlink_mismatch_finding(repo_root, submodule_resolution.path)
        if mismatch is not None:
            report.findings.append(mismatch)
    if (explicit_framework_root is not None and selected_framework_root is None
            and submodule_resolution.status != "ambiguous"):
        report.findings.append(Finding(
            "warning", "framework_root_unresolved",
            f"Requested framework root has no recognizable tooling: {explicit_framework_root}",
        ))
    return report


def report_to_dict(report: AdoptionDoctorReport) -> dict[str, object]:
    return asdict(report)


def format_json(report: AdoptionDoctorReport) -> str:
    return json.dumps(report_to_dict(report), ensure_ascii=False, indent=2)


def _format_reasons(reasons: list[str]) -> list[str]:
    return [f"  - {reason}" for reason in reasons]


def format_human(report: AdoptionDoctorReport) -> str:
    lines = [
        "Adoption Doctor",
        "",
        f"repo_root          = {report.repo_root}",
        f"adoption_class    = {report.adoption_class.value}",
        f"self_contained    = {report.self_contained.value}",
        f"runtime_capable   = {report.runtime_capable.value}",
        f"report_only       = {str(report.report_only).lower()}",
        "",
        f"Claim boundary: {report.claim_boundary}",
        "",
        "[adoption_class]",
        f"confidence        = {report.adoption_class.confidence}",
        *_format_reasons(report.adoption_class.reasons),
        "",
        "[self_contained]",
        f"checked           = {str(report.self_contained.checked).lower()}",
        f"confidence        = {report.self_contained.confidence}",
        *_format_reasons(report.self_contained.reasons),
        "",
        "[runtime_capable]",
        f"checked           = {str(report.runtime_capable.checked).lower()}",
        *_format_reasons(report.runtime_capable.reasons),
        "",
        "[framework_submodule]",
        f"state             = {report.framework_submodule.value}",
        *_format_reasons(report.framework_submodule.reasons),
        "",
        "[submodule_pin]",
        f"state             = {report.submodule_pin.value}",
        f"remote_tracking   = {report.submodule_pin.remote_tracking_ref or '<none>'}",
        f"tracking_freshness= {report.submodule_pin.remote_tracking_freshness}",
        f"last_fetch        = {report.submodule_pin.last_fetch or '<unknown>'}",
        *_format_reasons(report.submodule_pin.reasons),
        "",
        "[external_framework_dependency]",
        f"state             = {report.external_framework_dependency.value}",
        *_format_reasons(report.external_framework_dependency.reasons),
        "",
        "[hook_config_framework_root]",
        f"state             = {report.hook_config_framework_root.value}",
        *_format_reasons(report.hook_config_framework_root.reasons),
    ]
    if report.findings:
        lines.extend(["", f"findings: {len(report.findings)}"])
        for finding in report.findings:
            lines.append(f"- {finding.severity} {finding.code}: {finding.message}")
    else:
        lines.extend(["", "findings: 0"])
    return "\n".join(lines)



_ANTIGRAVITY_EVENTS = ("SessionStart", "PreInvocation", "PostInvocation", "Stop", "PreToolUse", "PostToolUse")
_OBSERVATION_FILES = ("tool-events.jsonl", "subagent-events.jsonl", "invocation-events.jsonl", "antigravity-stop.json",
                      "permission-events.jsonl", "compact-events.jsonl", "task-events.jsonl", "worktree-events.jsonl",
                      "config-events.jsonl", "error-events.jsonl",
                      "model-request-events.jsonl", "session-lifecycle-events.jsonl")

_TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied")
_LIFECYCLE_EVENTS = ("SubagentStart", "SubagentStop", "PreCompact", "PostCompact", "TaskCreated",
                     "TaskCompleted", "TeammateIdle", "WorktreeCreate", "WorktreeRemove",
                     "InstructionsLoaded", "ConfigChange")
_ERROR_EVENTS = ("StopFailure", "ErrorOccurred", "Interrupt")
_EXTENDED_SOURCES = (
    ("codex", "codex", ".codex/hooks.json", (*_TOOL_EVENTS[:2], "PermissionRequest", *_LIFECYCLE_EVENTS[:4],
                                            "Interrupt", *CODEX_OBSERVATIONS.values())),
    ("claude_code", "claude", ".claude/settings.json", (*_TOOL_EVENTS, *_LIFECYCLE_EVENTS, "StopFailure", "Interrupt")),
    ("copilot_cli", "copilot", ".github/hooks/ai-governance-hook-infra.json", (*_TOOL_EVENTS[:4], *_LIFECYCLE_EVENTS[:3], "ErrorOccurred")),
    ("vscode_copilot", "copilot", ".github/hooks/ai-governance-hook-infra.json", (*_TOOL_EVENTS[:4], *_LIFECYCLE_EVENTS[:3], "ErrorOccurred")),
    ("vscode_copilot", "vscode", ".github/hooks/ai-governance-vscode-infra.json", (*_TOOL_EVENTS[:4], *_LIFECYCLE_EVENTS[:3], "ErrorOccurred")),
    ("antigravity", "antigravity", ".agents/hooks.json", _ANTIGRAVITY_EVENTS),
)


def _event_key(name):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _extended_installation(repo, framework, platform, path, events):
    """Inspect configured commands, preserving the native field and event names."""
    hits = {}
    try:
        if not path.resolve().is_relative_to(repo):
            raise ValueError("configuration escapes the repository")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected configuration object")
        if platform == "copilot" and (type(data.get("version")) is not int or data["version"] != 1):
            raise ValueError("expected Copilot configuration version 1")
        if data.get("disableAllHooks") is True:
            raise ValueError("hooks disabled in configuration")
        groups = [item for item in data.values() if isinstance(item, dict) and item.get("enabled", True) is True
                  ] if platform == "antigravity" else [data.get("hooks", {})]
        for event in events:
            native_event = event[0].lower() + event[1:] if platform == "copilot" else event
            event_key = _event_key(event)
            codex_observer = platform == "codex" and event in CODEX_OBSERVATIONS.values()
            if codex_observer:
                script = CODEX_OBSERVER.removeprefix("runtime_hooks/adapters/")
            elif event in _ANTIGRAVITY_EVENTS[:4] and platform == "antigravity":
                script = "antigravity/" + event_key + ".py"
            elif event in _TOOL_EVENTS:
                script = "shared_tool_hook.py"
            elif event in _ERROR_EVENTS:
                script = "shared_error_hook.py"
            else:
                script = "shared_lifecycle_ext.py"
            adapter = "runtime_hooks/adapters/" + script
            target = framework / adapter
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get(native_event, []), list):
                    raise ValueError(f"invalid {native_event} event list")
                for group_index, entry in enumerate(group.get(native_event, [])):
                    if not isinstance(entry, dict):
                        raise ValueError(f"invalid {native_event} event entry")
                    grouped = platform in ("codex", "claude") or (platform == "antigravity" and event in _TOOL_EVENTS)
                    handlers = entry.get("hooks") if grouped else [entry]
                    if not isinstance(handlers, list) or any(not isinstance(item, dict) for item in handlers):
                        raise ValueError(f"invalid {native_event} handlers")
                    for hook_index, handler in enumerate(handlers):
                        command_fields = ("bash", "powershell") if platform == "copilot" else ("command",)
                        commands = [handler.get(field) for field in command_fields]
                        if not any(isinstance(cmd, str) and adapter in cmd.replace(chr(92), "/") for cmd in commands):
                            continue
                        valid = handler.get("type") == "command" and target.is_file()
                        if codex_observer:
                            valid = valid and entry.get("matcher") is None and handler == codex_observer_handler(repo, framework, event)
                            hits.setdefault(event, []).append((valid, group_index, hook_index))
                            continue
                        for field, command in zip(command_fields, commands):
                            args = _hook_command_tokens(field, command)
                            if len(args) < 2 or args[0] not in ("python", "python3"):
                                valid = False
                                continue
                            script_arg = args[1].strip("'").replace("''", "'")
                            if script_arg.startswith("$CLAUDE_PROJECT_DIR/"):
                                script_arg = script_arg.removeprefix("$CLAUDE_PROJECT_DIR/")
                            valid = valid and _resolve(repo / script_arg) == _resolve(target)
                            if script.startswith("shared_"):
                                valid = valid and args[2:6] == ["--platform", platform, "--event", event_key]
                            elif event == "SessionStart":
                                valid = valid and len(args) == 4 and args[2] == "--project-root" and _resolve(repo / args[3]) == repo
                        hits.setdefault(event, []).append((valid, group_index, hook_index))
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        return hits, str(exc)
    return hits, None


def _extended_surfaces(repo, framework, surface, trust_rows, versions):
    result = {}
    for name, platform, relative, events in _EXTENDED_SOURCES:
        path = repo / relative
        hits, error = _extended_installation(repo, framework, platform, path, events)
        for event in events:
            matches = hits.get(event, [])
            native = versions["codex"].get("events") if platform == "codex" else None
            if native is not None and event not in native:
                reason = "Event is absent from the installed Codex schema."
                installed = "FAIL"
            elif error or len(matches) != 1 or not matches[0][0]:
                reason = f"Hook command missing, invalid, or duplicated in {relative}" + (f": {error}" if error else ".")
                installed = "FAIL"
            else:
                reason = f"Hook command matches the framework adapter in {relative}."
                installed = "PASS"
            deliveries = ("PreCompact", "PostCompact", "SessionStart", "PreInvocation", "PostInvocation")
            delivery = "UNKNOWN" if event in deliveries else "N/A"
            if event in ("PreCompact", "PostCompact"):
                delivery = "N/A"
            row = surface(installed, reason, delivery=delivery)
            row.update(config_file=relative, native_event=event[0].lower() + event[1:] if platform == "copilot" else event)
            if platform == "codex" and installed == "PASS":
                _, group_index, hook_index = matches[0]
                bound = [item for item in trust_rows if item["event"] == event and
                         item.get("group_index") == group_index and item.get("hook_index") == hook_index]
                if len(bound) == 1:
                    trust = bound[0]
                    if trust["state"] in {"installed_untrusted", "installed_modified", "installed_not_loaded"} or trust.get("enabled") is False:
                        row["trusted_or_loaded"] = "FAIL"
                    elif trust.get("adopted") is True:
                        row["trusted_or_loaded"] = "PASS"
                    row["reasons"].append(trust["reason"])
            key = f"{platform}:{event}" if name == "vscode_copilot" else event
            result.setdefault(name, {})[key] = row
        if platform == "claude":
            cleanup = verify_claude_worktree_cleanup(repo, framework, versions.get(platform, {}))
            if cleanup is not None:
                installed, reason = cleanup
                for key in CLAUDE_CLEANUP_EVENTS:
                    row = surface(installed, f"{reason} {CLAUDE_CLEANUP_NOTE}", delivery="N/A")
                    # Shared lifecycle/tool samples are not observations of the cleanup adapter.
                    row.update(config_file=relative, native_event=key.partition(":")[0],
                               adapter_observation_count=None)
                    result[name][key] = row
    return result


def _hook_command_tokens(field, command):
    if not isinstance(command, str):
        return []
    command = command.replace(chr(92), "/")
    if field == "powershell":
        match = re.fullmatch(r"(python3?) (?:'((?:''|[^'])*)'|(\S+))(.*)", command)
        if not match:
            return []
        script = match[2].replace("''", "'") if match[2] is not None else match[3]
        return [match[1], script, *shlex.split(match[4])]
    return shlex.split(command)


def _antigravity_installation(repo: Path) -> tuple[str, str, list[str]]:
    path = repo / ".agents/hooks.json"
    try:
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            raise ValueError("UTF-8 BOM is not allowed")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected named hook object")
        events = set()
        scripts = {"SessionStart": "antigravity/session_start.py", "PreInvocation": "antigravity/pre_invocation.py",
                   "PostInvocation": "antigravity/post_invocation.py", "Stop": "antigravity/stop.py",
                   "PreToolUse": "shared_tool_hook.py", "PostToolUse": "shared_tool_hook.py"}
        for hook in data.values():
            if not isinstance(hook, dict) or hook.get("enabled", True) is not True:
                continue
            for event in _ANTIGRAVITY_EVENTS:
                if event not in hook:
                    continue
                entries = hook[event]
                if not isinstance(entries, list):
                    raise ValueError(f"{event} must be a list")
                handlers = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        raise ValueError(f"{event} contains a non-object")
                    if event in ("PreToolUse", "PostToolUse"):
                        if not isinstance(entry.get("matcher"), str) or not isinstance(entry.get("hooks"), list):
                            raise ValueError(f"{event} requires matcher and hooks groups")
                        handlers.extend(entry["hooks"])
                    else:
                        if "hooks" in entry or "matcher" in entry:
                            raise ValueError(f"{event} requires flat handlers")
                        handlers.append(entry)
                for handler in handlers:
                    if not isinstance(handler, dict) or not isinstance(handler.get("command"), str):
                        raise ValueError(f"{event} handler requires a command string")
                    tokens = [token.strip('"') for token in shlex.split(handler["command"], posix=False)]
                    paths = [token.replace("\\", "/") for token in tokens]
                    adapter = "runtime_hooks/adapters/" + scripts[event]
                    governance = any("runtime_hooks/adapters/antigravity/" in token or token.endswith("shared_tool_hook.py") for token in paths)
                    if not governance:
                        continue
                    if not any(token == adapter or token.endswith("/" + adapter) for token in paths):
                        raise ValueError(f"{event} has wrong governance adapter; expected {adapter}")
                    def flag_value(flag):
                        indices = [i for i, token in enumerate(tokens) if token == flag]
                        if len(indices) != 1 or indices[0] + 1 >= len(tokens):
                            raise ValueError(f"{event} requires exactly one {flag} value")
                        return tokens[indices[0] + 1]
                    if event == "SessionStart":
                        root = Path(flag_value("--project-root"))
                        if _resolve(root if root.is_absolute() else repo / root) != _resolve(repo):
                            raise ValueError(f"{event} --project-root does not match repository")
                    if event in ("PreToolUse", "PostToolUse"):
                        if flag_value("--platform") != "antigravity":
                            raise ValueError(f"{event} requires --platform antigravity")
                        expected = "pre_tool_use" if event == "PreToolUse" else "post_tool_use"
                        if flag_value("--event") != expected:
                            raise ValueError(f"{event} requires --event {expected}")
                    events.add(event)
        detected = [event for event in _ANTIGRAVITY_EVENTS if event in events]
        return ("PASS" if detected else "FAIL", f"Antigravity configuration: {path}", detected)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        return "FAIL", f"Antigravity configuration unavailable or invalid: {exc}", []


def _latency_percentile(values: list, percentile: float) -> float:
    """Return the linearly interpolated percentile, or zero for no samples."""
    if not values:
        return 0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _elapsed_value(row):
    value = row.get("handler_elapsed_ms")
    try:
        return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def _hook_observations(repo: Path, session_id: str | None) -> dict:
    root = repo / "artifacts/runtime/hook-observations"
    summary = {"session_id": None, "files": {}, "total_events": 0, "total_overhead_ms": 0,
               "overall_p50_ms": 0, "overall_p95_ms": 0, "issues": [], "observed_runtime_platforms": [],
               "timed_invocations": 0, "event_samples": {},
               "note": "Telemetry is observational and does not establish formal closeout."}
    overall_values = []
    try:
        resolved_root = root.resolve()
        if not _is_relative_to(resolved_root, repo):
            raise ValueError("observation root escapes repository")
        if session_id is not None:
            if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", session_id):
                raise ValueError("invalid session_id")
            candidates = [root / session_id]
        else:
            candidates = []
            if root.is_dir():
                for candidate in root.iterdir():
                    if not _is_relative_to(candidate.resolve(), resolved_root):
                        summary["issues"].append(f"Session path escapes observation root: {candidate.name}")
                    elif candidate.is_dir():
                        candidates.append(candidate)
                candidates.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        if not candidates:
            return summary
        session = candidates[0]
        resolved_session = session.resolve()
        if resolved_session.parent != resolved_root or resolved_session.name != session.name:
            raise ValueError("session path escapes observation root")
        if not session.is_dir():
            return summary
        summary["session_id"] = session.name
        alternative_bases = Counter()
        for name in _OBSERVATION_FILES:
            path = session / name
            if path.resolve().parent != resolved_session or path.resolve().name != name:
                summary["issues"].append(f"Observation file escapes observation root: {name}")
                continue
            if not path.is_file():
                continue
            try:
                content = path.read_text(encoding="utf-8")
                rows = [json.loads(line) for line in content.splitlines() if line.strip()] if name.endswith(".jsonl") else [json.loads(content)]
                if any(not isinstance(row, dict) for row in rows):
                    raise ValueError("expected event objects")
                platforms = {row["platform"] for row in rows if isinstance(row.get("platform"), str) and row["platform"]}
                summary["observed_runtime_platforms"] = sorted(set(summary["observed_runtime_platforms"]) | platforms)
                values = [value for row in rows if (value := _elapsed_value(row)) is not None]
                total = sum(values)
                summary["files"][name] = {"count": len(rows), "total_ms": total,
                                          "avg_ms": total / len(values) if values else 0,
                                          "max_ms": max(values, default=0),
                                          "p50_ms": _latency_percentile(values, 0.50),
                                          "p95_ms": _latency_percentile(values, 0.95)}
                excluded = 0
                deduped = 0
                for row in rows:
                    platform = row.get("platform")
                    event = row.get("event")
                    if name == "antigravity-stop.json":
                        platform, event = "antigravity", "stop"
                    if isinstance(platform, str) and isinstance(event, str):
                        counts = summary["event_samples"].setdefault(platform, {})
                        counts[event] = counts.get(event, 0) + 1
                    value = _elapsed_value(row)
                    if value is None:
                        continue
                    tool = row.get("tool_name")
                    paired_tool = platform == "antigravity" and isinstance(tool, str) and tool.casefold() in {"invoke_subagent", "send_message"}
                    if paired_tool and name == "tool-events.jsonl" and event == "post_tool_use":
                        alternative_bases[tool.casefold()] += 1
                    if (paired_tool and name == "subagent-events.jsonl" and event == "subagent_tool_observed"
                            and row.get("source") == "post_tool_use_alternative" and alternative_bases[tool.casefold()]):
                        alternative_bases[tool.casefold()] -= 1
                        excluded += value
                        deduped += 1
                        continue
                    overall_values.append(value)
                if name == "subagent-events.jsonl":
                    summary["files"][name].update(deduped_alternative_count=deduped, excluded_duplicate_ms=excluded)
                summary["total_events"] += len(rows)
            except (OSError, UnicodeError, ValueError, TypeError) as exc:
                summary["issues"].append(f"Invalid observation file {name}: {exc}")
    except (OSError, ValueError, RuntimeError) as exc:
        summary["issues"].append(f"Observation lookup unavailable: {exc}")
    summary["total_overhead_ms"] = sum(overall_values)
    summary["timed_invocations"] = len(overall_values)
    summary["overall_p50_ms"] = _latency_percentile(overall_values, 0.50)
    summary["overall_p95_ms"] = _latency_percentile(overall_values, 0.95)
    return summary


def evaluate_platform_version_compatibility(platform: str, detected_version: str | None) -> dict:
    version = parse_version(detected_version)
    status = "UNKNOWN" if version is None else "PRERELEASE_UNVERIFIED" if version[1] else "DETECTED"
    return {"detected_version": detected_version, "minimum_version": None, "status": status,
            "compatible": None, "claim_boundary": f"{platform} version alone does not establish event support."}


def _vscode_harness(repo: Path, observations: dict | None = None) -> dict:
    copilot = (repo / ".github/hooks/ai-governance-hook-infra.json").is_file()
    local = (repo / ".github/hooks/ai-governance-vscode-infra.json").is_file()
    mode = ("dual_overlap_warning" if copilot and local else "copilot_harness" if copilot
            else "local_harness" if local else "none")
    warning = ("Both harness configurations exist; overlapping hooks may fire twice."
               if copilot and local else None)
    observations = observations if observations is not None else _hook_observations(repo, None)
    platforms = observations.get("observed_runtime_platforms", [])
    return {"mode": mode, "warning": warning,
            "evidence_level": "config_and_observation" if "vscode" in platforms else "config_only",
            "claim_boundary": "File presence reflects configuration only; actual runtime harness requires live session evidence.",
            "observed_runtime_platforms": platforms}


def diagnose_hooks(repo_root: Path, framework_root: Path | None = None, session_id: str | None = None, *, detected_versions: dict[str, str | None] | None = None, query_codex_trust: bool = True) -> dict:
    """Inspect hook configuration, local host capabilities, and historical evidence."""
    from governance_tools import codex_hook_trust_status, manage_agent_closeout, model_select_hooks

    started = time.perf_counter()
    hosts = ("codex", "claude", "copilot", "antigravity", "vscode")
    versions = (probe_hosts(native_events=True) if detected_versions is None else
                {name: {"version": detected_versions.get(name), "events": None, "source": None} for name in hosts})
    repo = _resolve(repo_root)
    explicit = _resolve(framework_root) if framework_root is not None else None
    _, selected, _, _ = _select_framework_candidate(repo, explicit)
    framework = explicit or selected or model_select_hooks.DEFAULT_FRAMEWORK_ROOT

    def surface(installed: str, reason: str, *, delivery: str = "UNKNOWN") -> dict:
        return {"installed": installed, "trusted_or_loaded": "UNKNOWN",
                "triggered": "UNKNOWN", "executed": "UNKNOWN",
                "delivered": delivery, "effective": "UNKNOWN", "reasons": [reason]}

    def route(result: dict) -> dict:
        reason = f"Model routing configuration: {result.get('state', 'UNKNOWN')}"
        if result.get("error"):
            reason += f"; unreadable: {result['error']}"
        if result.get("installed") and result.get("script_present") is False:
            reason += "; hook script is missing"
        installed = result.get("installed") and result.get("script_present", True)
        return surface("PASS" if installed else "FAIL", reason)

    claude = route(model_select_hooks.verify(repo, framework))
    copilot = route(model_select_hooks.verify_copilot(repo, framework))
    platforms = {"claude_code": claude, "copilot_cli": copilot,
                 "vscode_copilot": route(model_select_hooks.verify_copilot(repo, framework))}
    lifecycle = {}
    for agent in ("claude", "codex", "copilot", "gemini"):
        try:
            lifecycle[agent] = manage_agent_closeout.get_adapter(agent).verify(repo, framework)
        except (OSError, ValueError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
            lifecycle[agent] = {"installed": None, "note": f"Verification unavailable: {exc}"}

    def lifecycle_surface(result: dict, installed=None) -> dict:
        value = result.get("installed") if installed is None else installed
        status = "UNKNOWN" if value is None else "PASS" if value else "FAIL"
        return surface(status, result.get("note") or "Lifecycle binding verification", delivery="N/A")

    def child_copy(entry: dict) -> dict:
        return {**entry, "reasons": list(entry["reasons"])}

    def aggregate_hooks(entry: dict) -> None:
        children = list(entry["hooks"].values())
        states = [child["installed"] for child in children]
        entry["installed"] = "FAIL" if "FAIL" in states else "PASS" if all(s == "PASS" for s in states) else "UNKNOWN"
        entry["reasons"] = [reason for child in children for reason in child["reasons"]]

    def event_surface(agent: str, event: str) -> dict:
        adapter = manage_agent_closeout.get_adapter(agent)
        result = lifecycle[agent]
        if result.get("installed") is None:
            item = lifecycle_surface(result)
            if event == "SessionStart":
                item["delivered"] = "UNKNOWN"
            return item
        expected = adapter._expected_hooks(repo, framework)[event]
        if agent == "claude":
            paths = [repo / ".claude/settings.json", repo / ".claude/settings.local.json", Path.home() / ".claude/settings.json"]
        else:
            paths = [repo / adapter.CONFIG_PATH, adapter._user_settings_path()]
        found = []
        try:
            for path in paths:
                data = adapter._read_user_settings(path) if agent == "gemini" and path == paths[1] else manage_agent_closeout._read_json(path)
                groups = data.get("hooks", {}).get(event, [])
                if not isinstance(groups, list):
                    raise ValueError("hook groups must be a list")
                for group in groups:
                    if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
                        raise ValueError("invalid hook group")
                    for hook in group.get("hooks", []):
                        if adapter._is_governance_hook(hook):
                            found.append(
                                hook.get("type", "command") == "command"
                                and hook.get("command") == expected["command"]
                                and hook.get("timeout") == expected.get("timeout")
                                and not hook.get("async", False)
                                and (agent != "claude" or (
                                    hook.get("args") == expected.get("args")
                                    and ("args" not in expected or "onFailure" not in hook)
                                    and not hook.get("asyncRewake", False)))
                                and not hook.get("if") and not group.get("matcher"))
            valid = len(found) == 1 and found[0]
            if result.get("binding_state") == "DISABLED_BY_SETTINGS":
                valid = False
            item = lifecycle_surface(result, valid)
            if event == "SessionStart":
                item["delivered"] = "UNKNOWN"
            return item
        except (OSError, ValueError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
            return surface("UNKNOWN", f"Invalid {event} configuration: {exc}")

    claude["hooks"] = {
        "UserPromptSubmit": child_copy(claude),
        **{event: event_surface("claude", event)
           for event in ("SessionStart", "SessionEnd", *manage_agent_closeout.ClaudeAdapter.RECOVERY_EVENTS)},
    }
    aggregate_hooks(claude)
    if lifecycle["claude"].get("installed") is False:
        claude["installed"] = "FAIL"
    def copilot_start_surface(vscode: bool) -> dict:
        from governance_tools.hook_install_validator import (
            COPILOT_SHARED_EVENTS, _managed_copilot_hook_entries,
            _managed_copilot_hook_payload_matches, _read_managed_copilot_config,
        )
        paths = [repo / ".github/hooks/ai-governance-copilot.json"]
        if vscode:
            paths.append(repo / ".github/hooks/ai-governance-vscode.json")
        saw_vscode_stop_only = False
        for path in paths:
            try:
                if not path.is_file():
                    continue
                data = _read_managed_copilot_config(path)
                hooks = data.get("hooks", {})
                entries = _managed_copilot_hook_entries(hooks)
                if path.name == "ai-governance-vscode.json" and "sessionStart" not in entries:
                    saw_vscode_stop_only = True
                    continue
                selected = {"sessionStart": [entries["sessionStart"]]} if "sessionStart" in entries else {}
                valid = _managed_copilot_hook_payload_matches(
                    selected, {"sessionStart": COPILOT_SHARED_EVENTS["sessionStart"]})
                if valid:
                    return surface("PASS", f"SessionStart configuration: {path}")
                if not vscode:
                    return surface("FAIL", f"SessionStart configuration: {path}")
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                return surface("UNKNOWN", f"SessionStart configuration invalid: {exc}")
        if saw_vscode_stop_only:
            return surface("UNKNOWN", "VS Code configuration contains no SessionStart hook.")
        return surface("FAIL", "SessionStart configuration missing or invalid.")

    for name, key, event in (("copilot_cli", "cli_session_end", "sessionEnd"),
                             ("vscode_copilot", "vscode_stop", "Stop")):
        entry = platforms[name]
        result = lifecycle["copilot"]
        entry["hooks"] = {"userPromptTransformed": child_copy(entry),
                          "sessionStart": copilot_start_surface(name == "vscode_copilot"),
                          event: lifecycle_surface(result, result.get(key))}
        aggregate_hooks(entry)

    codex = lifecycle_surface(lifecycle["codex"])
    codex["delivered"] = "UNKNOWN"  # SessionStart can deliver context.
    codex_result = lifecycle["codex"]
    def codex_installation(key: str, passing: set[str], failing: set[str]) -> str:
        if key not in codex_result:
            return codex["installed"]
        value = codex_result[key]
        if value in passing:
            return "PASS"
        if value in failing:
            return "FAIL"
        return "UNKNOWN"

    codex["hooks"] = {
        "SessionStart": surface(codex_installation("session_start_state", {"installed_correctly"},
                                                    {"not_installed", "installed_incorrectly"}),
                                str(codex_result.get("note") or "Lifecycle binding verification")),
        "Stop": surface(codex_installation("configuration_state", {"standard", "project_adapter_verified"},
                                           {"missing", "standard_stale", "standard_duplicate", "project_adapter_unverified", "conflict", "invalid"}),
                        str(codex_result.get("note") or "Lifecycle binding verification"), delivery="N/A"),
    }
    trust_rows = []
    try:
        trust = codex_hook_trust_status.inspect_codex_hook_trust(
            repo, timeout_seconds=2.0, **({} if query_codex_trust else {"query_server": False})
        )
        if not isinstance(trust, dict) or not isinstance(trust.get("hooks"), list):
            raise ValueError("malformed trust result")
        rows = trust["hooks"]
        if any(not isinstance(row, dict) or not isinstance(row.get("event"), str)
               or not isinstance(row.get("state"), str) or not isinstance(row.get("reason"), str)
               for row in rows):
            raise ValueError("malformed trust hook row")
        trust_rows = rows
        rows = [row for row in rows if row["event"] in ("SessionStart", "Stop")]
        for event in ("SessionStart", "Stop"):
            event_rows = [row for row in rows if row["event"] == event]
            states = {row["state"] for row in event_rows}
            item = codex["hooks"][event]
            if states & {"installed_untrusted", "installed_modified", "installed_not_loaded"}:
                item["trusted_or_loaded"] = "FAIL"
            elif event_rows and all(row.get("adopted") is True for row in event_rows):
                item["trusted_or_loaded"] = "PASS"
            item["reasons"].extend(row["reason"] for row in event_rows)
        levels = [item["trusted_or_loaded"] for item in codex["hooks"].values()]
        codex["trusted_or_loaded"] = "FAIL" if "FAIL" in levels else "PASS" if all(x == "PASS" for x in levels) else "UNKNOWN"
        codex["reasons"].extend(row["reason"] for row in rows)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        codex["reasons"].append(f"Codex trust unavailable: {exc}")
    platforms["codex"] = codex
    gemini = lifecycle_surface(lifecycle["gemini"])
    gemini["hooks"] = {"SessionStart": event_surface("gemini", "SessionStart"),
                       "SessionEnd": event_surface("gemini", "SessionEnd")}
    aggregate_hooks(gemini)
    platforms["gemini"] = gemini
    antigravity_status, antigravity_reason, antigravity_events = _antigravity_installation(repo)
    platforms["antigravity"] = surface(antigravity_status, antigravity_reason)
    platforms["antigravity"]["events"] = antigravity_events

    delivery_sources = []
    if os.environ.get("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY") == "1":
        delivery_sources.append("environment:AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY")
    delivery_sources.extend(str(path) for path in configured_memory_delivery_opt_ins(repo).values())
    config_paths = [repo / ".claude/settings.json", repo / ".claude/settings.local.json",
                    repo / ".gemini/settings.json", repo / ".codex/hooks.json", repo / ".agents/hooks.json"]
    config_paths.extend(sorted((repo / ".github/hooks").glob("*.json")))
    pattern = re.compile(r'AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY(?:\s*=\s*1\b|"\s*:\s*"1")')
    for path in config_paths:
        try:
            if pattern.search(path.read_text(encoding="utf-8")):
                delivery_sources.append(str(path))
        except (OSError, UnicodeError):
            pass

    bound_reasons = []
    if session_id is not None:
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", session_id):
            bound_reasons.append("Invalid session_id: expected a safe identifier without path separators.")
        else:
            envelope_path = repo / "artifacts/runtime/sessions" / session_id / "session-envelope.json"
            completion_path = repo / "artifacts/runtime/closeout-completions" / f"{session_id}.json"
            def read_bound(path):
                try:
                    if not _is_relative_to(path, path.parent) or not _is_relative_to(path.parent, repo / "artifacts/runtime"):
                        raise ValueError("evidence path escapes runtime directory")
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or data.get("session_id") != session_id:
                        raise ValueError("session_id mismatch or invalid object")
                    return data
                except (OSError, ValueError, UnicodeError) as exc:
                    bound_reasons.append(f"Bound evidence unavailable at {path}: {exc}")
                    return None
            from runtime_hooks.core._canonical_closeout import read_session_envelope, _completion_artifact_paths
            from governance_tools.shared_closeout_ownership import _receipt_schema

            try:
                envelope = read_session_envelope(session_id, repo)
            except (OSError, UnicodeError, ValueError):
                envelope = None
            if envelope is None:
                bound_reasons.append(f"Invalid or unavailable session envelope: {envelope_path}")
            names = {"claude": "claude_code", "codex": "codex", "github-copilot": "copilot_cli", "copilot": "copilot_cli", "vscode": "vscode_copilot", "vscode_copilot": "vscode_copilot", "antigravity": "antigravity", "gemini": "gemini"}
            provider = envelope.get("provider") if envelope else None
            platform_name = names.get(provider) if isinstance(provider, str) else None
            if envelope and not platform_name:
                bound_reasons.append(f"Unrecognized session provider: {provider}")
            if platform_name:
                platform = platforms[platform_name]
                hooks = platform.get("hooks", {})
                start = hooks.get("SessionStart") or hooks.get("sessionStart")
                if start:
                    # The envelope records session identity. The writer also runs
                    # outside the native launcher, so its output cannot attest
                    # how SessionStart was dispatched.
                    start["reasons"].append(
                        f"Session envelope validated for the selected session and provider: {envelope_path}. "
                        "Native SessionStart dispatch, execution, and context delivery remain unverified."
                    )
                completion = read_bound(completion_path)
                end = hooks.get("SessionEnd") or hooks.get("sessionEnd") or hooks.get("Stop")
                if end and platform_name in {"claude_code", "gemini"}:
                    end["reasons"].append(f"{platform_name} SessionEnd is checkpoint-only; formal closeout is verified separately.")
                elif completion and end:
                    digest = completion.get("canonical_closeout_sha256")
                    artifacts = _completion_artifact_paths(repo, completion.get("required_artifacts"))
                    statuses = [completion[key] for key in ("status", "state", "closeout_status") if key in completion]
                    status_ok = all(isinstance(status, str) and status.lower() in
                                    {"released", "admitted", "ok", "valid", "completed", "success", "pass"}
                                    for status in statuses)
                    closeout_path = repo / "artifacts/runtime/closeouts" / f"{session_id}.json"
                    closeout_ok = False
                    try:
                        closeout = read_bound(closeout_path)
                        closeout_ok = (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
                                       and hashlib.sha256(closeout_path.read_bytes()).hexdigest() == digest
                                       and bool(closeout) and closeout.get("closeout_status") == "valid"
                                       and closeout.get("gate_blocked") is not True)
                    except (OSError, ValueError):
                        pass
                    receipt_ok = False
                    blocked = False
                    receipt_dir = repo / "artifacts/runtime/closeout-receipts"
                    agent_ids = {"codex": {"codex"}, "copilot_cli": {"copilot", "copilot_cli", "github-copilot"},
                                 "vscode_copilot": {"vscode", "vscode_copilot", "copilot"},
                                 "antigravity": {"antigravity"}}
                    try:
                        for receipt_path in receipt_dir.glob("*.json"):
                            try:
                                if not receipt_path.resolve().is_relative_to(receipt_dir.resolve()):
                                    continue
                                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                                if not isinstance(receipt, dict) or receipt.get("session_id") != session_id:
                                    continue
                                outcome = receipt.get("hook_outcome")
                                if receipt.get("gate_blocked") is True or (isinstance(outcome, dict) and outcome.get("gate_blocked") is True):
                                    blocked = True
                                _receipt_schema(receipt)
                                if (receipt.get("trigger_mode") == "native_hook"
                                        and receipt.get("agent_id") in agent_ids.get(platform_name, set())
                                        and type(receipt.get("exit_code")) is int and receipt["exit_code"] == 0
                                        and isinstance(outcome, dict) and outcome.get("ok") is True
                                        and outcome.get("gate_blocked") is False and outcome.get("errors") == []):
                                    receipt_ok = True
                            except (OSError, ValueError, UnicodeError, KeyError, TypeError):
                                continue
                    except OSError as exc:
                        receipt_ok = False
                        end["reasons"].append(f"Receipt lookup unavailable at {receipt_dir}: {exc}")
                    if (artifacts is not None and all(path.is_file() for path in artifacts)
                            and status_ok and completion.get("gate_blocked") is not True
                            and closeout_ok and receipt_ok and not blocked):
                        # 'native_hook' is an entrypoint argument recorded on the
                        # receipt. The artifact chain can verify the closeout
                        # result, but it does not independently identify dispatch.
                        end["reasons"].append(
                            f"Bound closeout completion admitted with a receipt labeled native_hook: {completion_path}. "
                            "Native dispatch, execution, and the effect of this hook remain unverified."
                        )
                    else:
                        end["reasons"].append(f"Bound closeout completion is not admitted: {completion_path}")

    # Existence is useful for investigation, but is not event- or session-bound
    # proof. Never promote runtime levels on a filename alone.
    evidence = []
    sessions = repo / "artifacts" / "runtime" / "sessions"
    try:
        for path in sessions.glob("*/session-envelope.json"):
            if path.is_file():
                evidence.append({"path": str(path), "reason": "Session envelope found; hook invocation and delivery are not established by its presence."})
            if len(evidence) >= 100:
                break
    except OSError as exc:
        evidence.append({"path": str(sessions), "reason": f"Evidence lookup unavailable: {exc}"})
    observations = _hook_observations(repo, session_id)
    extended = _extended_surfaces(repo, framework, surface, trust_rows, versions)
    for name, hooks in extended.items():
        for row in hooks.values():
            if "adapter_observation_count" in row:
                continue
            source = {"claude_code": "claude", "copilot_cli": "copilot",
                      "vscode_copilot": "vscode"}.get(name, name)
            if name == "vscode_copilot" and row["config_file"].endswith("/ai-governance-hook-infra.json"):
                # The shared adapter labels Copilot-format calls "copilot" in both products.
                # Such rows cannot be attributed to VS Code from this telemetry.
                continue
            key = _event_key(row["native_event"][0].upper() + row["native_event"][1:])
            row["adapter_observation_count"] = observations["event_samples"].get(source, {}).get(key, 0)
        platforms[name]["extended_hooks"] = hooks
    version_report = {}
    for name, info in versions.items():
        version_report[name] = evaluate_platform_version_compatibility(name, info["version"])
        version_report[name]["source"] = info["source"]
        version_report[name]["native_config_events"] = sorted(info["events"]) if info["events"] is not None else None
    return {"repo_root": str(repo), "framework_root": str(framework), "report_only": True,
            "memory_delivery_enabled": bool(delivery_sources), "memory_delivery_sources": delivery_sources,
            "platforms": platforms, "runtime_evidence": evidence,
            "version_compatibility": version_report,
            "hook_observations": observations,
            "vscode_harness": _vscode_harness(repo, observations),
            "reasons": ["Static configuration does not establish triggering, execution, delivery, or effectiveness."] + bound_reasons,
            "measured_elapsed_ms": (time.perf_counter() - started) * 1000.0}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Report-only AI Governance adoption posture diagnostic.")
    parser.add_argument("--repo", default=".", help="Target repo root to inspect.")
    parser.add_argument("--framework-root", help="Optional explicit framework root.")
    parser.add_argument("--format", choices=("human", "json"), default="human")
    parser.add_argument("--json", action="store_true", help="Output JSON.")
    parser.add_argument("--hooks", action="store_true", help="Include read-only hook diagnostics.")
    parser.add_argument("--session-id", help="Bind runtime evidence to a safe session identifier.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    repo_root = _resolve(Path(args.repo))
    if not repo_root.is_dir():
        print(f"error: repo path is not a directory: {repo_root}", file=sys.stderr)
        return 2
    framework_root = Path(args.framework_root) if args.framework_root else None
    report = inspect_adoption(repo_root, framework_root=framework_root)
    if args.hooks:
        hooks = diagnose_hooks(repo_root, framework_root, args.session_id)
        if args.format == "json" or args.json:
            output = report_to_dict(report)
            output["hook_diagnostics"] = hooks
            print(json.dumps(output, ensure_ascii=False, indent=2))
        else:
            print(format_human(report))
            print("\n[hook_diagnostics]")
            print(json.dumps(hooks, ensure_ascii=False, indent=2))
    elif args.format == "json" or args.json:
        print(format_json(report))
    else:
        print(format_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
