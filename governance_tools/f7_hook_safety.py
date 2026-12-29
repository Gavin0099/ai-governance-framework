"""Read-only F-7 preflight for Git hooks the installer would replace."""
from __future__ import annotations

from pathlib import Path
import stat

from governance_tools.composed_hook import (
    _committed_source,
    _regular_source,
    compose,
    declared_fragment,
    matches_prior_composition,
    normalized,
)
from governance_tools.hook_installer import HOOK_NAMES, _matches_standard_hook
from governance_tools.pre_push_installation_integrity import effective_hooks_dir


def _known_hook(repo_root: Path, framework_root: Path, name: str, installed: bytes) -> bool:
    relative = f"scripts/hooks/{name}"
    # Check source path and file type before reading it. The installer accepts
    # source exports as well as Git checkouts.
    source = _regular_source(framework_root, relative).replace(b"\r", b"\n")
    fragment = declared_fragment(repo_root) if name == "pre-push" else None
    expected = compose(source, fragment) if fragment is not None else source
    if installed == expected:
        dot_git = framework_root / ".git"
        if dot_git.exists() or dot_git.is_symlink():
            # A local edit in the pinned checkout is not a framework release.
            _committed_source(framework_root, relative)
        return True
    if fragment is not None:
        return matches_prior_composition(framework_root, installed, fragment)
    return _matches_standard_hook(framework_root, name, installed)


def hook_conflicts(repo_root: Path, framework_root: Path) -> list[str]:
    """Explain existing hooks whose safe replacement cannot be proven.

    Pass the current product pin or framework source before advancing it.
    Linked-worktree authority and the apply lifecycle belong to the caller.
    """
    try:
        hook_dir = effective_hooks_dir(repo_root, safe_directory=True)
    except OSError as exc:
        return [f"cannot resolve effective Git hooks directory: {exc}"]

    conflicts: list[str] = []
    for name in HOOK_NAMES:
        target = hook_dir / name
        try:
            target_stat = target.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            conflicts.append(f"cannot inspect Git hook {target}: {exc}")
            continue
        if not stat.S_ISREG(target_stat.st_mode):
            conflicts.append(f"Git hook {target} is not a regular file; preserve it before apply")
            continue
        try:
            if _known_hook(repo_root, framework_root, name, normalized(target.read_bytes())):
                continue
        except (OSError, ValueError) as exc:
            conflicts.append(f"cannot verify Git hook {target}; preserve it before apply: {exc}")
            continue
        conflicts.append(f"unknown Git hook {target}; preserve it before apply")
    config = hook_dir / "ai-governance-framework-root"
    try:
        config_stat = config.lstat()
        if not stat.S_ISREG(config_stat.st_mode):
            conflicts.append(f"Git hook configuration {config} is not a regular file; preserve it before apply")
        else:
            recorded_root = Path(config.read_text(encoding="utf-8").strip())
            if not recorded_root.is_absolute() or recorded_root.resolve() != framework_root.resolve():
                conflicts.append(f"unknown Git hook configuration {config}; preserve it before apply")
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        conflicts.append(f"cannot inspect Git hook configuration {config}: {exc}")
    return conflicts
