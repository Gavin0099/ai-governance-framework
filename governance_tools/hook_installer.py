#!/usr/bin/env python3
"""
Cross-platform AI Governance hook installer.

This is the Python equivalent of the hook deployment portion of
scripts/install-hooks.sh. It is intentionally narrow: copy managed hook files,
write the framework-root config without a BOM, and deploy Copilot instructions.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Collection, Sequence

from governance_tools.composed_hook import (
    MARKER, CompositionError, _git_environment, atomic_write_hook, declared_fragment, expected_hook,
    matches_prior_composition, normalized,
)
from governance_tools.copilot_instructions_projection import (
    PROJECTION_BEGIN_PREFIX, PROJECTION_END, extract_projection_region,
)
from governance_tools.external_tree_inventory_guard import (
    IDENTITY_CONFIG_REL,
    IDENTITY_CONFIG_SCHEMA,
    REPOSITORY_ROOT_TOKEN,
    IdentityConfigError,
    load_repository_identity_values,
)
# Re-export the constant for existing installer callers.
from governance_tools.instruction_context_budget import (
    CODEX_PROJECT_DOC_DEFAULT_MAX_BYTES,
    measure_codex_project_doc,
)


FRAMEWORK_MARKER = "AI Governance Framework"
COPILOT_MARKER = "AI Governance Framework: copilot-instructions"
COPILOT_BLOCK_BEGIN = "<!-- AI Governance Framework: copilot-instructions BEGIN -->"
COPILOT_BLOCK_END = "<!-- AI Governance Framework: copilot-instructions END -->"
COPILOT_LIFECYCLE_MARKER = "Thin lifecycle bridge for VS Code and GitHub Copilot hooks."
# Content digests of every copilot-instructions template this framework has
# shipped, before the managed block existed. A target matching one of these is
# provably unedited framework content, so replacing it whole loses nothing.
# Regenerate with:
#   git log --format=%H -- governance/copilot-instructions-template.md
# hashing each revision's LF-normalized, newline-stripped bytes.
LEGACY_COPILOT_TEMPLATE_DIGESTS = frozenset(
    {
        "3bf3774cdfff3559fab50821e7789c96c0c8bbeb4557a8a5619b8574bacbc1bb",
        "545f348b14b23c6e1eaf374001cd33c8e07b54e09f0cfcf09fff230d003c20c0",
        "c6ba29f1079200f77e9d93adb434de1039468788b96f09cf6ed9760c31affe8e",
        "c9ae3e68d2065d8f3d19d7005a208a21567fce5748624b167398eb0e90d47659",
        "d4a6ec07b63b8335cc963f2a08b89ae1f97b89fd4fb8eb74cfac0bbb61645b7b",
        "d517bd05fdc866f9bbc603f6b0f0a917653ff05179b89a50fbf1f614212e5349",
        "e2974ed5cd88125561395c4d749d182b595bd865e219991c0a133579c9569ced",
    }
)
COPILOT_HOOK_COMMAND_MARKER = "ai-governance-lifecycle.py"
# The instruction file each agent reads at session start. Copilot has its own
# template and its own managed block; these three are files a consumer already
# owns, so the contract goes in as a block alongside their content and never
# replaces the file.
AGENT_CONTRACT_TEMPLATE_REL = Path("governance/agent-contract-template.md")
AGENT_CONTRACT_BLOCK_BEGIN = "<!-- AI Governance Framework: agent-contract BEGIN -->"
AGENT_CONTRACT_BLOCK_END = "<!-- AI Governance Framework: agent-contract END -->"
AGENT_CONTRACT_TARGETS = (
    (Path("AGENTS.md"), "codex"),
    (Path("CLAUDE.md"), "claude"),
    (Path("GEMINI.md"), "gemini"),
)
HOOK_NAMES = ("pre-commit", "pre-push")
# Records the digest of every managed lifecycle file this installer wrote, so a
# later install can tell "the framework wrote this" from "the consumer edited
# this". Without it, a marker check passes on an edited file and the edit is
# overwritten with no backup.
MANAGED_MANIFEST_REL = Path(".github/hooks/.ai-governance-managed.json")
COPILOT_CLI_HOOK_TEMPLATE_REL = Path("governance/copilot-hooks-session-end-template.json")
COPILOT_LIFECYCLE_FILES = (
    (
        Path("runtime_hooks/adapters/copilot/lifecycle.py"),
        Path(".github/hooks/ai-governance-lifecycle.py"),
        COPILOT_LIFECYCLE_MARKER,
    ),
    (
        Path("governance/copilot-hooks-vscode-template.json"),
        Path(".github/hooks/ai-governance-vscode.json"),
        COPILOT_HOOK_COMMAND_MARKER,
    ),
    (
        COPILOT_CLI_HOOK_TEMPLATE_REL,
        Path(".github/hooks/ai-governance-copilot.json"),
        COPILOT_HOOK_COMMAND_MARKER,
    ),
)


@dataclass
class HookInstallApplyResult:
    ok: bool
    repo_root: str
    framework_root: str
    installed_files: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    backups: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    copilot_instructions_mode: str | None = None
    # Report-only: never feeds `ok`. See _codex_project_doc_budget.
    warnings: list[str] = field(default_factory=list)
    codex_project_doc_budget: dict[str, object] | None = None


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write_text_if_changed(path: Path, text: str) -> bool:
    if path.exists() and _read_text(path) == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return True


def _write_bytes_if_changed(path: Path, payload: bytes) -> bool:
    if path.exists() and path.read_bytes() == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return True


def _ensure_managed_hook_executable(path: Path) -> bool:
    """Make an installed hook executable on POSIX without changing Windows ACLs."""

    if os.name == "nt":
        return False
    current_mode = path.stat().st_mode
    executable_mode = current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    if executable_mode == current_mode:
        return False
    path.chmod(executable_mode)
    return True


def _shell_hook_payload(path: Path) -> bytes:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _framework_root_config_value(path: Path) -> str:
    return path.as_posix() if os.name == "nt" else str(path)


def _origin_remote_identity(repo_root: Path) -> str | None:
    """Return the exact configured origin URL; do not synthesize repository aliases."""

    completed = subprocess.run(
        ["git", "-C", str(repo_root), "remote", "get-url", "origin"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        return None
    value = (completed.stdout or "").strip()
    return value or None


def _requested_repository_identities(
    repo_root: Path,
    repository_identities: Sequence[str] | None,
    existing_identities: Sequence[str] = (),
) -> tuple[str, ...]:
    if repository_identities is not None:
        explicit = tuple(value.strip() for value in repository_identities)
        if not explicit or any(not value for value in explicit):
            raise ValueError("repository identity must be a non-empty string")
        aliases = explicit
    else:
        origin = _origin_remote_identity(repo_root)
        if origin is not None:
            aliases = (origin,)
        elif any(identity != REPOSITORY_ROOT_TOKEN for identity in existing_identities):
            aliases = ()
        else:
            raise ValueError(
                "repository identity is unavailable; configure origin or pass --repository-id"
            )

    # The repo root is an exact local alias, but it is not a substitute for an
    # explicit repository identity. Persist the token rather than a
    # machine-specific absolute path.
    return (*aliases, REPOSITORY_ROOT_TOKEN)


def _apply_external_tree_identity_config(
    repo_root: Path,
    *,
    repository_identities: Sequence[str] | None,
    installed: list[str],
    changed: list[str],
    errors: list[str],
) -> None:
    config = repo_root / IDENTITY_CONFIG_REL
    existing: tuple[str, ...] = ()
    if config.exists():
        try:
            existing = load_repository_identity_values(config)
        except IdentityConfigError as exc:
            errors.append(str(exc))
            return

    try:
        requested = _requested_repository_identities(
            repo_root,
            repository_identities,
            existing,
        )
    except ValueError as exc:
        errors.append(str(exc))
        return

    merged = list(existing)
    for identity in requested:
        if identity not in merged:
            merged.append(identity)
    if not merged or REPOSITORY_ROOT_TOKEN not in merged:
        errors.append("repository identity config must contain @repository-root")
        return

    payload = (
        json.dumps(
            {
                "schema": IDENTITY_CONFIG_SCHEMA,
                "repository_identities": merged,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    if _write_bytes_if_changed(config, payload):
        changed.append(str(config))
    installed.append(str(config))


def _has_marker(path: Path, marker: str) -> bool:
    if not path.exists():
        return False
    try:
        return marker in path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _content_digest(text: str) -> str:
    """Line-ending-insensitive content digest, so a CRLF checkout still matches."""
    return hashlib.sha256(_normalize_newlines(text).strip("\n").encode("utf-8")).hexdigest()


def _extract_managed_block(
    source_text: str,
    begin: str = COPILOT_BLOCK_BEGIN,
    end: str = COPILOT_BLOCK_END,
) -> str:
    """Return the framework-managed region of a template.

    Templates from framework versions that predate the managed block have no
    BEGIN/END markers; the whole file is framework content, so it is wrapped.
    """
    text = _normalize_newlines(source_text).strip("\n")
    lines = text.split("\n")
    begins = [i for i, line in enumerate(lines) if line.strip() == begin]
    ends = [i for i, line in enumerate(lines) if line.strip() == end]
    if not begins and not ends:
        return f"{begin}\n{text}\n{end}"
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise ValueError(
            f"template must contain exactly one managed block "
            f"(found {len(begins)} BEGIN / {len(ends)} END markers)"
        )
    return "\n".join(lines[begins[0] : ends[0] + 1])


def _reuse_standalone_checkpoint(block: str, before: str, after: str) -> str:
    """Keep a checkpoint already owned by the surrounding instruction file."""
    if PROJECTION_BEGIN_PREFIX not in block:
        return block
    standalone = []
    for part in (before, after):
        outer_lines = map(str.strip, _normalize_newlines(part).split("\n"))
        if any(line.startswith(PROJECTION_BEGIN_PREFIX) or line == PROJECTION_END for line in outer_lines):
            standalone.append(part)
    if not standalone:
        return block
    if len(standalone) != 1:
        raise ValueError("expected one standalone checkpoint projection outside the managed block")
    extract_projection_region(standalone[0])

    _, _, first, last = extract_projection_region(block)
    lines = block.split("\n")
    # Omit the checkpoint's heading and introduction with its marker region.
    heading = max((i for i in range(first) if lines[i].startswith("## ")), default=first)
    return "\n".join(lines[:heading] + lines[last + 1:])


def _managed_block_bounds(lines: list[str], begin: str, end: str) -> tuple[int, int] | None:
    begins = [i for i, line in enumerate(lines) if line.strip() == begin]
    ends = [i for i, line in enumerate(lines) if line.strip() == end]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise ValueError(
            f"target has {len(begins)} managed BEGIN and {len(ends)} managed END markers; "
            "expected exactly one matched pair — resolve manually before reinstalling"
        )
    return begins[0], ends[0]


def _merge_copilot_instructions(existing_text: str | None, block: str) -> tuple[str, str]:
    """Keep the Copilot instructions installer's LF output and legacy migration."""
    if existing_text is None:
        return f"{block}\n", "created"

    text = _normalize_newlines(existing_text)
    lines = text.split("\n")
    bounds = _managed_block_bounds(lines, COPILOT_BLOCK_BEGIN, COPILOT_BLOCK_END)
    if bounds is not None:
        first, last = bounds
        merged = "\n".join(lines[:first] + block.split("\n") + lines[last + 1:])
        return merged.rstrip("\n") + "\n", "replaced"

    if COPILOT_MARKER in text:
        # Only replace a legacy whole-file install if it matches an untouched template.
        if _content_digest(text) in LEGACY_COPILOT_TEMPLATE_DIGESTS:
            return f"{block}\n", "migrated"
        raise ValueError(
            "target carries a framework marker but no managed block, and its content matches "
            "no template this framework has shipped — it was edited after install. Move the "
            "repository-specific parts outside the managed block markers (or delete the file "
            "to reinstall from scratch) before reinstalling"
        )

    preserved = text.rstrip("\n")
    if not preserved:
        return f"{block}\n", "created"
    return f"{preserved}\n\n{block}\n", "appended"


def _splice_agent_contract(existing_text: str | None, block: str) -> tuple[str, str]:
    """Preserve the consumer's bytes outside the managed agent contract."""
    if existing_text is None:
        return f"{block}\n", "created"

    bom = "\ufeff" if existing_text.startswith("\ufeff") else ""
    text = existing_text.removeprefix(bom)
    lines = io.StringIO(text, newline="").readlines()
    first_line = lines[0] if lines else ""
    newline = first_line[len(first_line.rstrip("\r\n")):] or "\n"
    bounds = _managed_block_bounds(lines, AGENT_CONTRACT_BLOCK_BEGIN, AGENT_CONTRACT_BLOCK_END)
    if bounds is not None:
        first, last = bounds
        before = "".join(lines[:first])
        end_line = lines[last]
        after = end_line[len(end_line.rstrip("\r\n")):] + "".join(lines[last + 1:])
        block = _reuse_standalone_checkpoint(block, before, after)
        return bom + before + block.replace("\n", newline) + after, "replaced"

    block = _reuse_standalone_checkpoint(block, text, "")
    rendered = block.replace("\n", newline) + newline
    if not text:
        return bom + rendered, "created"
    separator = ""
    if not text.endswith(("\r", "\n")):
        separator = newline * 2
    elif lines[-1].strip():
        separator = newline
    return existing_text + separator + rendered, "appended"


def _read_managed_manifest(repo_root: Path) -> dict[str, str]:
    path = repo_root / MANAGED_MANIFEST_REL
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    files = payload.get("files")
    if not isinstance(files, dict):
        return {}
    return {str(key): str(value) for key, value in files.items()}


def _write_managed_manifest(
    repo_root: Path,
    recorded: dict[str, str],
    changed: list[str],
    installed: list[str],
) -> None:
    path = repo_root / MANAGED_MANIFEST_REL
    payload = (
        json.dumps(
            {"version": 1, "files": dict(sorted(recorded.items()))},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    if _write_bytes_if_changed(path, payload.encode("utf-8")):
        changed.append(str(path))
    installed.append(str(path))


def _backup_file(path: Path, backups: list[str]) -> None:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = path.with_name(f"{path.name}.bak.{timestamp}")
    shutil.copy2(path, backup)
    backups.append(str(backup))


def _backup_unmanaged(path: Path, marker: str, backups: list[str]) -> None:
    if not path.exists() or _has_marker(path, marker):
        return
    _backup_file(path, backups)


def _resolve_hook_dir(repo_root: Path) -> Path:
    dot_git = repo_root / ".git"
    if dot_git.is_dir():
        return dot_git / "hooks"
    if not dot_git.is_file():
        return dot_git / "hooks"
    completed = subprocess.run(
        [
            "git",
            "-c",
            f"safe.directory={repo_root.as_posix()}",
            "-C",
            str(repo_root),
            "rev-parse",
            "--git-common-dir",
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    common_dir = (completed.stdout or "").strip()
    if completed.returncode == 0 and common_dir:
        common_path = Path(common_dir)
        if not common_path.is_absolute():
            common_path = repo_root / common_path
        return common_path.resolve() / "hooks"
    return dot_git / "hooks"


def _apply_copilot_instructions(
    repo_root: Path,
    framework_root: Path,
    *,
    installed: list[str],
    changed: list[str],
    backups: list[str],
    errors: list[str],
) -> str | None:
    source = framework_root / "governance" / "copilot-instructions-template.md"
    target = repo_root / ".github" / "copilot-instructions.md"
    if not source.is_file():
        errors.append(f"missing copilot instructions template: {source}")
        return None

    try:
        block = _extract_managed_block(_read_text(source))
        existing = _read_text(target) if target.is_file() else None
        merged, mode = _merge_copilot_instructions(existing, block)
    except ValueError as exc:
        errors.append(f"cannot update {target}: {exc}")
        return None

    # An equivalent CRLF checkout does not need a rewrite.
    if existing == merged:
        installed.append(str(target))
        return mode

    # `replaced` only changes the managed content and normalizes newlines.
    # `appended` and `migrated` rewrite content this installer did
    # not author in the current format — a consumer's own file, or a whole-file
    # install from an older framework version that may since have been edited by
    # hand. Keep a copy of those before writing.
    if existing is not None and mode in ("appended", "migrated"):
        _backup_file(target, backups)

    if _write_bytes_if_changed(target, merged.encode("utf-8")):
        changed.append(str(target))
    installed.append(str(target))
    return mode


def _apply_copilot_lifecycle_files(
    repo_root: Path,
    framework_root: Path,
    *,
    installed: list[str],
    changed: list[str],
    backups: list[str],
    errors: list[str],
    vscode_payloads: dict[Path, bytes] | None = None,
) -> None:
    """Install the managed lifecycle bridge and its two hook configs.

    Lifecycle files are additive for framework versions that provide them, so
    older framework fixtures remain installable and the validator reports an
    absent lifecycle surface as advisory.

    The bridge and Copilot config retain their whole-file backup semantics.
    The VS Code compatibility config retires known framework entries only and
    keeps consumer hooks active. Edited files are backed up before rewriting.
    """
    # Prepare retirement before writing lifecycle files. An unknown or malformed
    # consumer config must remain untouched, not be replaced by the template.
    config_source, config_target, _ = COPILOT_LIFECYCLE_FILES[1]
    vscode_payload = None
    if (framework_root / config_source).is_file():
        try:
            vscode_payload = _retired_vscode_payload(
                repo_root / config_target, framework_root / config_source
            )
        except (OSError, ValueError) as exc:
            errors.append(f"cannot retire {repo_root / config_target}: {exc}")
            return
    manifest = _read_managed_manifest(repo_root)
    wrote_any = False
    for source_rel, target_rel, _marker in COPILOT_LIFECYCLE_FILES:
        if vscode_payloads is not None and target_rel not in vscode_payloads:
            continue
        source = framework_root / source_rel
        if not source.is_file():
            continue
        target = repo_root / target_rel
        payload = source.read_bytes() if vscode_payloads is None else vscode_payloads[target_rel]
        if target_rel == config_target:
            payload = vscode_payload
            assert payload is not None
        payload_digest = _content_digest(payload.decode("utf-8", errors="replace"))
        key = target_rel.as_posix()

        if target.is_file():
            current_digest = _content_digest(target.read_text(encoding="utf-8", errors="replace"))
            if current_digest != payload_digest and manifest.get(key) != current_digest:
                _backup_file(target, backups)

        if _write_bytes_if_changed(target, payload):
            changed.append(str(target))
        manifest[key] = payload_digest
        installed.append(str(target))
        wrote_any = True

    if wrote_any:
        _write_managed_manifest(repo_root, manifest, changed, installed)


def _retired_vscode_payload(target: Path, source: Path) -> bytes:
    """Install the managed VS Code Stop execution point; retain consumer settings.

    Recognized retired framework entries (Stop -> session_end, SessionStart) are
    removed, the managed Stop entry is present exactly once, and every consumer
    entry is kept in its place. Unknown bridge invocations require manual resolution.
    The file is rewritten only when its parsed content would change.
    """
    from governance_tools.hook_install_validator import (
        VSCODE_MANAGED_HOOKS, _read_vscode_hook_config, _references_copilot_bridge,
    )

    if _read_vscode_hook_config(source)["hooks"] != VSCODE_MANAGED_HOOKS:
        raise ValueError("VS Code template must hold exactly the managed Stop execution point")
    if not target.exists():
        return source.read_bytes()
    original = target.read_bytes()
    config = _read_vscode_hook_config(target)
    before = json.loads(json.dumps(config))
    hooks = config["hooks"]
    for event, entries in list(hooks.items()):
        kept = []
        for entry in entries:
            if not _references_copilot_bridge(entry):
                kept.append(entry)
                continue
            if entry in VSCODE_MANAGED_HOOKS.get(event, []):
                continue  # Re-added below, so it is present exactly once.
            event_type = {"Stop": "session_end", "SessionStart": "session_start"}.get(event)
            expected = f"python .github/hooks/ai-governance-lifecycle.py --event-type {event_type} --surface auto"
            if (event_type is None or entry.get("type") != "command" or entry.get("command") != expected
                    or set(entry) - {"type", "command", "timeout", "env", "cwd"}
                    or not isinstance(entry.get("env", {}), dict)
                    or set(entry.get("env", {})) - {"AI_GOVERNANCE_FRAMEWORK_ROOT"}):
                raise ValueError("unrecognized framework bridge wiring; preserve custom config and resolve manually")
        if kept or not entries or event in VSCODE_MANAGED_HOOKS:
            hooks[event] = kept
        else:
            del hooks[event]
    for event, managed in VSCODE_MANAGED_HOOKS.items():
        hooks[event] = list(hooks.get(event, [])) + [dict(entry) for entry in managed]
    if config == before:
        return original
    return (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _apply_agent_contract_surfaces(
    repo_root: Path,
    framework_root: Path,
    *,
    installed: list[str],
    changed: list[str],
    backups: list[str],
    errors: list[str],
    targets: Sequence[tuple[Path, str]] = AGENT_CONTRACT_TARGETS,
    backed_up_by_caller: Collection[str] = (),
) -> dict[str, str]:
    """Install the agent contract into the selected instruction files.

    Copilot reads `.github/copilot-instructions.md`, Codex reads `AGENTS.md`,
    Claude Code reads `CLAUDE.md`, Gemini reads `GEMINI.md`. Projecting the rules
    into the framework's own copies gave the framework repo parity; a consumer
    still only had Copilot, because nothing deployed the other three.

    These files belong to the consumer, so the contract goes in as a managed
    block and everything outside it is preserved.

    ``backed_up_by_caller`` names repo-relative files the caller copied aside
    before its own first write. They get no copy here: this one would hold the
    caller's edits rather than the original, and could replace the caller's
    backup when both land in the same second.
    """
    skip_backup = {Path(name).as_posix() for name in backed_up_by_caller}
    source = framework_root / AGENT_CONTRACT_TEMPLATE_REL
    modes: dict[str, str] = {}
    if not source.is_file():
        # Older framework checkouts have no template; the surface is additive.
        return modes

    try:
        block = _extract_managed_block(
            _read_text(source), AGENT_CONTRACT_BLOCK_BEGIN, AGENT_CONTRACT_BLOCK_END
        )
    except ValueError as exc:
        errors.append(f"cannot read {source}: {exc}")
        return modes

    for target_rel, surface in targets:
        target = repo_root / target_rel
        existing = target.read_bytes().decode("utf-8") if target.is_file() else None
        try:
            merged, mode = _splice_agent_contract(existing, block)
        except ValueError as exc:
            errors.append(f"cannot update {target}: {exc}")
            continue

        if existing == merged:
            installed.append(str(target))
            modes[surface] = mode
            continue

        if existing is not None and mode == "appended" and target_rel.as_posix() not in skip_backup:
            _backup_file(target, backups)

        if _write_bytes_if_changed(target, merged.encode("utf-8")):
            changed.append(str(target))
        installed.append(str(target))
        modes[surface] = mode

    return modes


def install_gemini_instructions(repo_root: Path, framework_root: Path) -> HookInstallApplyResult:
    """Project shared and Gemini instructions without installing Copilot or Claude files."""
    result = HookInstallApplyResult(ok=True, repo_root=str(repo_root), framework_root=str(framework_root))
    targets = tuple(target for target in AGENT_CONTRACT_TARGETS if target[1] in {"gemini", "codex"})
    try:
        _apply_agent_contract_surfaces(
            repo_root, framework_root, installed=result.installed_files,
            changed=result.changed_files, backups=result.backups, errors=result.errors, targets=targets,
        )
    except (OSError, UnicodeError) as exc:
        result.errors.append(str(exc))
    result.ok = not result.errors
    return result


def install_claude_instructions(repo_root: Path, framework_root: Path) -> HookInstallApplyResult:
    """Project shared and Claude instructions without installing Copilot or Gemini files."""
    result = HookInstallApplyResult(ok=True, repo_root=str(repo_root), framework_root=str(framework_root))
    targets = tuple(target for target in AGENT_CONTRACT_TARGETS if target[1] in {"claude", "codex"})
    try:
        _apply_agent_contract_surfaces(
            repo_root, framework_root, installed=result.installed_files,
            changed=result.changed_files, backups=result.backups, errors=result.errors, targets=targets,
        )
    except (OSError, UnicodeError) as exc:
        result.errors.append(str(exc))
    result.ok = not result.errors
    return result


def _codex_project_doc_budget(
    repo_root: Path,
    installed: Sequence[str],
) -> tuple[dict[str, object] | None, list[str]]:
    """Measure the installed root `AGENTS.md` against Codex's default budget.

    Codex truncates the tail of an over-budget project doc, so the trailing
    instructions, including the end of the managed block, may never reach it.
    An install that put the contract there must say so instead of reporting
    plain success. Both the on-disk size and the CRLF-equivalent worst case
    (every LF stored as CRLF, as a Windows checkout may do) are reported. This
    is a report, not a gate: it never changes `ok`.
    """
    target = repo_root / "AGENTS.md"
    if str(target) not in installed or not target.is_file():
        return None, []
    try:
        payload = target.read_bytes()
    except OSError:
        return None, []
    report: dict[str, object] = {
        "path": str(target),
        **measure_codex_project_doc(payload),
    }
    if not report["over_budget_with_crlf"]:
        return report, []
    budget = report["budget_bytes"]
    on_disk = report["on_disk_bytes"]
    crlf_worst_case = report["crlf_worst_case_bytes"]
    overflow = report["overflow_bytes"]
    crlf_overflow = report["crlf_worst_case_overflow_bytes"]
    if report["over_budget"]:
        size = (
            f"is {on_disk} bytes on disk ({crlf_worst_case} with CRLF line endings), "
            f"{overflow} bytes ({crlf_overflow} with CRLF) over"
        )
    else:
        size = (
            f"is {on_disk} bytes on disk and fits, but with CRLF line endings it is "
            f"{crlf_worst_case} bytes, {crlf_overflow} bytes over"
        )
    warning = (
        f"codex-project-doc-budget: {target} {size} Codex's default project-doc budget "
        f"of {budget} bytes; Codex truncates the tail, so trailing instructions "
        "(including the end of the AI Governance managed block) may not be delivered "
        "to Codex. The budget is Codex's default project_doc_max_bytes and differs "
        "if the consumer's Codex config overrides it."
    )
    return report, [warning]


def _apply_copilot_surface(
    repo_root: Path,
    framework_root: Path,
    *,
    installed: list[str],
    changed: list[str],
    backups: list[str],
    errors: list[str],
    preserve_agent_docs: bool = False,
    backed_up_by_caller: Collection[str] = (),
) -> str | None:
    mode = _apply_copilot_instructions(
        repo_root,
        framework_root,
        installed=installed,
        changed=changed,
        backups=backups,
        errors=errors,
    )
    _apply_copilot_lifecycle_files(
        repo_root,
        framework_root,
        installed=installed,
        changed=changed,
        backups=backups,
        errors=errors,
    )
    if not preserve_agent_docs:
        _apply_agent_contract_surfaces(
            repo_root,
            framework_root,
            installed=installed,
            changed=changed,
            backups=backups,
            errors=errors,
            backed_up_by_caller=backed_up_by_caller,
        )
    return mode


def install_copilot_vscode_lifecycle(
    repo_root: Path,
    framework_root: Path,
) -> HookInstallApplyResult:
    """Retire the old VS Code registrations, preserving consumer hooks.

    SessionStart is not needed to reach the closeout core. Missing envelopes
    remain core diagnostics; this entrypoint does not create or repair them.
    Legacy CLI/cloud hooks and all instruction surfaces are intentionally left
    alone. The normal managed-file backup and digest behavior is reused.
    """
    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    result = HookInstallApplyResult(
        ok=False, repo_root=str(repo_root), framework_root=str(framework_root)
    )
    try:
        if not (repo_root / ".git").exists():
            raise ValueError(f"not a git repo: {repo_root}")
        # Prepare both files before any writes, including missing-source errors.
        bridge_source, bridge_target, _ = COPILOT_LIFECYCLE_FILES[0]
        config_source, config_target, _ = COPILOT_LIFECYCLE_FILES[1]
        bridge = (framework_root / bridge_source).read_bytes()
        config = _retired_vscode_payload(repo_root / config_target, framework_root / config_source)
        payloads = {
            bridge_target: bridge,
            config_target: config,
        }
        _apply_copilot_lifecycle_files(
            repo_root, framework_root,
            installed=result.installed_files,
            changed=result.changed_files,
            backups=result.backups,
            errors=result.errors,
            vscode_payloads=payloads,
        )
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        result.errors.append(str(exc))
    result.ok = not result.errors
    return result


def install_copilot_surface(
    repo_root: Path,
    framework_root: Path,
    *,
    preserve_agent_docs: bool = False,
) -> HookInstallApplyResult:
    """Install the whole managed Copilot surface: instructions plus lifecycle.

    scripts/install-hooks.sh delegates here so both entry points apply the same
    backup and merge semantics. Reimplementing them in shell is what let an
    edited lifecycle file be overwritten with no backup.
    """
    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    installed: list[str] = []
    changed: list[str] = []
    backups: list[str] = []
    errors: list[str] = []
    mode = _apply_copilot_surface(
        repo_root,
        framework_root,
        installed=installed,
        changed=changed,
        backups=backups,
        errors=errors,
        preserve_agent_docs=preserve_agent_docs,
    )
    budget_report, budget_warnings = _codex_project_doc_budget(repo_root, installed)
    return HookInstallApplyResult(
        ok=not errors,
        repo_root=str(repo_root),
        framework_root=str(framework_root),
        installed_files=installed,
        changed_files=changed,
        backups=backups,
        errors=errors,
        copilot_instructions_mode=mode,
        warnings=budget_warnings,
        codex_project_doc_budget=budget_report,
    )


def install_copilot_instructions(
    repo_root: Path,
    framework_root: Path,
) -> HookInstallApplyResult:
    """Install only the managed Copilot instructions block."""
    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    installed: list[str] = []
    changed: list[str] = []
    backups: list[str] = []
    errors: list[str] = []
    mode = _apply_copilot_instructions(
        repo_root,
        framework_root,
        installed=installed,
        changed=changed,
        backups=backups,
        errors=errors,
    )
    return HookInstallApplyResult(
        ok=not errors,
        repo_root=str(repo_root),
        framework_root=str(framework_root),
        installed_files=installed,
        changed_files=changed,
        backups=backups,
        errors=errors,
        copilot_instructions_mode=mode,
    )


def install_external_tree_identity_config(
    repo_root: Path,
    framework_root: Path,
    *,
    repository_identities: Sequence[str] | None = None,
) -> HookInstallApplyResult:
    """Install only the tracked identity authority required by the pre-push guard."""

    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    installed: list[str] = []
    changed: list[str] = []
    errors: list[str] = []
    if not (repo_root / ".git").exists():
        errors.append(f"not a git repo: {repo_root}")
    else:
        _apply_external_tree_identity_config(
            repo_root,
            repository_identities=repository_identities,
            installed=installed,
            changed=changed,
            errors=errors,
        )
    return HookInstallApplyResult(
        ok=not errors,
        repo_root=str(repo_root),
        framework_root=str(framework_root),
        installed_files=installed,
        changed_files=changed,
        errors=errors,
    )


def _matches_standard_hook(framework_root: Path, hook_name: str, installed: bytes) -> bool:
    """Recognize exact current or reachable standard hooks, never marker-only edits."""
    framework_root = framework_root.resolve()
    relative = f"scripts/hooks/{hook_name}"
    installed = normalized(installed)
    if installed == _shell_hook_payload(framework_root / relative):
        return True

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-replace-objects", "-c", f"safe.directory={framework_root.as_posix()}",
             "-C", str(framework_root), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=10,
            env=_git_environment(),
        ).stdout

    try:
        root = Path(os.fsdecode(git("rev-parse", "--show-toplevel")).strip())
        if root.resolve() != framework_root:
            return False
        revisions = git("log", "--full-history", "--format=%H", "HEAD", "--", relative)
        for revision in revisions.splitlines():
            commit = revision.decode("ascii")
            if not git("ls-tree", "-z", commit, "--", relative):
                continue
            if installed == normalized(git("show", f"{commit}:{relative}")):
                return True
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return False


def _codex_lifecycle_report(
    repo_root: Path, framework_root: Path, operation: str,
) -> tuple[Path, int, dict]:
    """Read the selected checkout's verifier or installer report."""
    target = repo_root / ".codex" / "hooks.json"
    if target.resolve() != target or target.is_symlink() or target.parent.is_symlink():
        raise ValueError("Codex lifecycle hook configuration is redirected")
    entry = framework_root / "governance_tools" / "manage_agent_closeout.py"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(entry), "--project-root", str(repo_root),
         "--format", "json", operation, "--agent", "codex"],
        cwd=framework_root, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise ValueError("Codex lifecycle command returned an invalid report")
    return target, result.returncode, payload


def _preflight_codex_lifecycle(repo_root: Path, framework_root: Path) -> None:
    from governance_tools.codex_session_start_wiring import INSTALLED_CORRECTLY, NOT_INSTALLED

    _, exit_code, payload = _codex_lifecycle_report(repo_root, framework_root, "verify")
    # A missing or stale framework-owned Stop is installable even though the
    # existing verifier exits 1. The installer repeats both checks before writing.
    if (
        exit_code not in (0, 1)
        or payload.get("configuration_state") not in {
            "missing", "standard_stale", "standard_duplicate", "standard", "project_adapter_verified",
        }
        or payload.get("session_start_state") not in {NOT_INSTALLED, INSTALLED_CORRECTLY}
    ):
        raise ValueError(payload.get("note") or "Codex lifecycle configuration could not be verified for installation")


def _install_codex_lifecycle(repo_root: Path, framework_root: Path) -> tuple[Path, bool]:
    target, exit_code, payload = _codex_lifecycle_report(repo_root, framework_root, "install")
    if exit_code or payload.get("status") not in {"installed", "already_installed", "already_configured"}:
        raise ValueError(payload.get("message") or "Codex lifecycle installer did not succeed")
    if target.resolve() != target or not target.is_file():
        raise ValueError("Codex lifecycle installer did not leave a local hook file")
    return target, payload["status"] == "installed"


def install_governance_hooks(
    repo_root: Path,
    framework_root: Path,
    *,
    include_copilot: bool = True,
    repository_identities: Sequence[str] | None = None,
    dry_run: bool = False,
    codex_lifecycle: bool = False,
    backed_up_by_caller: Collection[str] = (),
) -> HookInstallApplyResult:
    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    hook_dir = _resolve_hook_dir(repo_root)
    source_hook_dir = framework_root / "scripts" / "hooks"
    errors: list[str] = []
    installed: list[str] = []
    changed: list[str] = []
    backups: list[str] = []
    copilot_mode: str | None = None

    if not (repo_root / ".git").exists():
        errors.append(f"not a git repo: {repo_root}")
    if not source_hook_dir.is_dir():
        errors.append(f"missing framework hooks source: {source_hook_dir}")
    payloads: dict[str, bytes] = {}
    try:
        # Read both candidates before any writes. Marker helpers deliberately
        # suppress read errors elsewhere; preflight must refuse those errors.
        existing_hooks: dict[str, bytes] = {}
        for hook_name in HOOK_NAMES:
            target = hook_dir / hook_name
            if target.is_symlink():
                raise CompositionError(f"symlink hook {target}; refusing overwrite")
            if target.is_file():
                try:
                    existing_hooks[hook_name] = target.read_bytes()
                except OSError as exc:
                    raise CompositionError(f"cannot read existing hook {target}; refusing overwrite: {exc}") from exc
        fragment = declared_fragment(repo_root)
        for hook_name in HOOK_NAMES:
            source = source_hook_dir / hook_name
            if source.is_file():
                payloads[hook_name] = expected_hook(repo_root, hook_name, _shell_hook_payload(source))
            elif fragment is not None:
                errors.append(f"missing source hook: {source}")
        existing_push = existing_hooks.get("pre-push")
        if fragment is None and existing_push is not None and MARKER in existing_push:
            errors.append("installed consumer extension has no valid declaration; refusing overwrite")
        if fragment is not None and existing_push is not None:
            if (
                normalized(existing_push) != payloads.get("pre-push")
                and not matches_prior_composition(framework_root, existing_push, fragment)
            ):
                errors.append("declared composed pre-push differs from expected hook; refusing overwrite")
        # Check both hooks before identity/config writes or any hook backup.
        # A framework marker identifies ownership, not unedited standard bytes.
        for hook_name in HOOK_NAMES:
            if hook_name == "pre-push" and fragment is not None:
                continue  # The stricter declared-composition check above owns it.
            existing = existing_hooks.get(hook_name)
            if existing is not None and FRAMEWORK_MARKER.encode("utf-8") in existing:
                if not _matches_standard_hook(
                    framework_root, hook_name, existing,
                ):
                    errors.append(f"framework-marked {hook_name} differs from standard hook; refusing overwrite")
    except (CompositionError, OSError) as exc:
        errors.append(str(exc))
    if codex_lifecycle and not errors:
        try:
            _preflight_codex_lifecycle(repo_root, framework_root)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            errors.append(f"Codex lifecycle preflight failed: {exc}")
    if errors:
        return HookInstallApplyResult(
            ok=False,
            repo_root=str(repo_root),
            framework_root=str(framework_root),
            errors=errors,
        )

    if dry_run:
        return HookInstallApplyResult(
            ok=True,
            repo_root=str(repo_root),
            framework_root=str(framework_root),
        )

    _apply_external_tree_identity_config(
        repo_root,
        repository_identities=repository_identities,
        installed=installed,
        changed=changed,
        errors=errors,
    )
    if errors:
        return HookInstallApplyResult(
            ok=False,
            repo_root=str(repo_root),
            framework_root=str(framework_root),
            installed_files=installed,
            changed_files=changed,
            errors=errors,
        )

    hook_dir.mkdir(parents=True, exist_ok=True)
    for hook_name in HOOK_NAMES:
        source = source_hook_dir / hook_name
        target = hook_dir / hook_name
        if not source.is_file():
            errors.append(f"missing source hook: {source}")
            continue
        _backup_unmanaged(target, FRAMEWORK_MARKER, backups)
        try:
            payload_changed = atomic_write_hook(target, payloads[hook_name])
            mode_changed = _ensure_managed_hook_executable(target)
        except OSError as exc:
            errors.append(f"could not install complete hook {target}: {exc}")
            break
        if payload_changed or mode_changed:
            changed.append(str(target))
        installed.append(str(target))

    config = hook_dir / "ai-governance-framework-root"
    # Python's utf-8 writer does not emit a BOM. Keep a trailing newline to match
    # shell-created config files while preserving deterministic content.
    config_payload = f"{_framework_root_config_value(framework_root)}\n".encode("utf-8")
    if _write_bytes_if_changed(config, config_payload):
        changed.append(str(config))
    installed.append(str(config))

    if include_copilot:
        copilot_mode = _apply_copilot_surface(
            repo_root,
            framework_root,
            installed=installed,
            changed=changed,
            backups=backups,
            errors=errors,
            backed_up_by_caller=backed_up_by_caller,
        )

    # Full and hooks-only installs deploy the default self-smoke pre-push.
    # Do not promote optional validator findings or block non-hook modes.
    from governance_tools.hook_install_validator import validate_self_smoke_dependency

    _, dependency_errors = validate_self_smoke_dependency(framework_root)
    errors.extend(dependency_errors)
    budget_report, budget_warnings = _codex_project_doc_budget(repo_root, installed)
    if codex_lifecycle and not errors:
        try:
            native_path, native_changed = _install_codex_lifecycle(repo_root, framework_root)
            installed.append(str(native_path))
            if native_changed:
                changed.append(str(native_path))
            budget_warnings.append("Codex lifecycle configured; host trust and execution are separate.")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"Codex lifecycle installation failed: {exc}")
    return HookInstallApplyResult(
        ok=not errors,
        repo_root=str(repo_root),
        framework_root=str(framework_root),
        installed_files=installed,
        changed_files=changed,
        backups=backups,
        errors=errors,
        copilot_instructions_mode=copilot_mode,
        warnings=budget_warnings,
        codex_project_doc_budget=budget_report,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install AI Governance hooks without requiring bash.")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--framework-root", required=True, type=Path)
    parser.add_argument(
        "--hooks-only",
        action="store_true",
        help=(
            "Install .git/hooks managed files, framework-root config, and the required tracked "
            "external-tree identity config; do not touch tracked Copilot instructions."
        ),
    )
    parser.add_argument(
        "--identity-config-only",
        action="store_true",
        help="Install only the tracked external-tree repository identity config.",
    )
    parser.add_argument(
        "--repository-id",
        action="append",
        dest="repository_ids",
        help="Exact consumer repository identity; repeat for explicit aliases. Defaults to origin URL.",
    )
    parser.add_argument(
        "--copilot-instructions-only",
        action="store_true",
        help="Install only the managed .github/copilot-instructions.md block; do not touch git hooks.",
    )
    parser.add_argument(
        "--copilot-only",
        action="store_true",
        help="Install the managed Copilot surface (instructions plus lifecycle); do not touch git hooks.",
    )
    parser.add_argument(
        "--preserve-agent-docs", action="store_true",
        help="With --copilot-only, leave AGENTS.md, CLAUDE.md and GEMINI.md untouched.",
    )
    parser.add_argument(
        "--copilot-vscode-only", action="store_true",
        help="Retire legacy VS Code lifecycle registrations, preserving custom hooks and the managed manifest.",
    )
    parser.add_argument("--format", choices=("human", "json"), default="human")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Check hook overwrite safety without writing any files (requires --hooks-only).",
    )
    parser.add_argument(
        "--codex-lifecycle", action="store_true",
        help="Configure the existing Codex SessionStart and Stop hooks without changing host trust.",
    )
    args = parser.parse_args(argv)

    if args.preserve_agent_docs and not args.copilot_only:
        parser.error("--preserve-agent-docs requires --copilot-only")

    if args.codex_lifecycle and (args.identity_config_only or args.copilot_only
                                 or args.copilot_instructions_only or args.copilot_vscode_only):
        parser.error("--codex-lifecycle requires the common hook installer")

    if args.dry_run and not args.hooks_only:
        parser.error("--dry-run requires --hooks-only")

    exclusive = [
        args.hooks_only,
        args.identity_config_only,
        args.copilot_instructions_only,
        args.copilot_only,
        args.copilot_vscode_only,
    ]
    if sum(1 for flag in exclusive if flag) > 1:
        parser.error(
            "--hooks-only, --identity-config-only, --copilot-instructions-only, --copilot-only and --copilot-vscode-only are mutually exclusive"
        )

    if args.repository_ids and (args.copilot_only or args.copilot_instructions_only or args.copilot_vscode_only):
        parser.error("--repository-id applies only to hook or identity-config installation")

    if args.copilot_vscode_only:
        result = install_copilot_vscode_lifecycle(args.repo, args.framework_root)
    elif args.copilot_only:
        result = install_copilot_surface(
            args.repo, args.framework_root, preserve_agent_docs=args.preserve_agent_docs
        )
    elif args.copilot_instructions_only:
        result = install_copilot_instructions(args.repo, args.framework_root)
    elif args.identity_config_only:
        result = install_external_tree_identity_config(
            args.repo,
            args.framework_root,
            repository_identities=args.repository_ids,
        )
    else:
        result = install_governance_hooks(
            args.repo,
            args.framework_root,
            include_copilot=not args.hooks_only,
            repository_identities=args.repository_ids,
            dry_run=args.dry_run,
            codex_lifecycle=args.codex_lifecycle,
        )
    if args.format == "json":
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    else:
        print(f"ok={result.ok}")
        print(f"repo_root={result.repo_root}")
        print(f"framework_root={result.framework_root}")
        print(f"changed_files={len(result.changed_files)}")
        if result.copilot_instructions_mode:
            print(f"copilot_instructions_mode={result.copilot_instructions_mode}")
        # Backups are the only record of content this install replaced, so they
        # belong in the terminal output, not just the JSON payload.
        for backup in result.backups:
            print(f"backup: {backup}")
        budget = result.codex_project_doc_budget
        if budget is not None:
            print(
                "codex_project_doc_bytes="
                f"{budget['on_disk_bytes']} (crlf_worst_case={budget['crlf_worst_case_bytes']}, "
                f"codex_default_budget={budget['budget_bytes']})"
            )
        for warning in result.warnings:
            print(f"warning: {warning}")
        for error in result.errors:
            print(f"error: {error}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
