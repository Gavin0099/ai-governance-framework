#!/usr/bin/env python3
"""
Validate whether AI Governance git hooks are installed correctly for a target repo.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from governance_tools.copilot_instructions_projection import (
    CHECKPOINT_PROJECTION_VERSION,
    CANONICAL_SOURCE_REL,
    canonical_source_token,
    extract_canonical_section,
    extract_projection_region,
    section_digest,
)
from governance_tools.external_tree_inventory_guard import (
    IDENTITY_CONFIG_REL,
    REPOSITORY_ROOT_TOKEN,
    IdentityConfigError,
    load_repository_identity_values,
)
from governance_tools.framework_versioning import load_framework_lock
from governance_tools.pre_push_installation_integrity import effective_hooks_dir
from governance_tools.self_smoke_capability_reader import read_self_smoke_capability


FRAMEWORK_MARKER = "AI Governance Framework"
COPILOT_INSTRUCTIONS_MARKER = "AI Governance Framework: copilot-instructions"
COPILOT_BLOCK_BEGIN = "<!-- AI Governance Framework: copilot-instructions BEGIN -->"
COPILOT_BLOCK_END = "<!-- AI Governance Framework: copilot-instructions END -->"
COPILOT_LIFECYCLE_MARKER = "Thin lifecycle bridge for VS Code and GitHub Copilot hooks."
COPILOT_HOOK_COMMAND_MARKER = "ai-governance-lifecycle.py"
REQUIRED_FRAMEWORK_FILES = [
    "scripts/lib/python.sh",
    "scripts/run-runtime-governance.sh",
    "governance_tools/plan_freshness.py",
    "governance_tools/contract_validator.py",
]


def validate_self_smoke_dependency(framework_root: Path) -> tuple[dict[str, bool], list[str]]:
    """Check the target's declared dependency for a default self-smoke install.

    Call only for installations deploying that hook, not Copilot/identity-only
    modes. Read target bytes equally for Git and plain-directory deployments.
    This checks installation inputs, never runtime execution or contract validity.
    """
    field = "default_self_smoke_contract_dependency"
    manifest = framework_root / ".governance/version_manifest.yaml"
    value = read_self_smoke_capability(framework_root)
    declared = value != "UNKNOWN"
    checks = {"self_smoke_dependency_declared": declared}
    if not declared:
        return checks, [
            f"Self-smoke hook installation incomplete: UNKNOWN {field} in {manifest}; "
            "dependency applicability is not verified"
        ]
    if value == "not_applicable":
        return checks, []
    contract = framework_root / "contract.yaml"
    try:
        if not contract.is_file():
            raise OSError("not a worktree file")
        with contract.open("rb") as stream:
            stream.read(1)
    except OSError:
        checks["framework_file:contract.yaml"] = False
        return checks, [f"Self-smoke hook installation incomplete: missing or unreadable runtime dependency: {contract}"]
    checks["framework_file:contract.yaml"] = True
    return checks, []


@dataclass
class HookInstallResult:
    valid: bool
    repo_root: str
    hook_dir: str
    framework_root: str | None
    checks: dict[str, bool] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # framework_root remains the installation target checked for hook dependencies.
    comparison_framework_root: str | None = None


def _contains_marker(path: Path, marker: str) -> bool:
    if not path.is_file():
        return False
    try:
        return marker in path.read_text(encoding="utf-8")
    except OSError:
        return False


def _contains_framework_marker(path: Path) -> bool:
    return _contains_marker(path, FRAMEWORK_MARKER)


def _read_vscode_hook_config(path: Path) -> dict:
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate hook config key: {key}")
            result[key] = value
        return result

    payload = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("hook config must have version 1")
    hooks = payload.get("hooks")
    if not isinstance(hooks, dict) or not all(
        isinstance(entries, list) and all(isinstance(entry, dict) for entry in entries)
        for entries in hooks.values()
    ):
        raise ValueError("invalid hook entries")
    return payload


def _references_copilot_bridge(entry: dict) -> bool:
    """Inspect executable fields, never metadata, env values or working paths."""
    def references(value):
        if isinstance(value, list):
            return any(references(item) for item in value)
        if not isinstance(value, str) or COPILOT_HOOK_COMMAND_MARKER not in value:
            return False
        # Only unquoted literal display text is exempt. Do not try to parse
        # shell expressions: (), process substitution, redirects and expansion
        # may execute the bridge even behind a display command.
        if re.fullmatch(r"(?:echo|printf|write-output)[ \t]+[\w .:/\\-]+", value, re.IGNORECASE):
            return False
        return True

    return any(references(entry.get(key)) for key in (
        "command", "windows", "linux", "osx", "bash", "powershell", "exec", "args",
    ))


# The one framework entry the VS Code hook file may carry (owner ruling 2026-11-11). Stop is
# not session end: the bridge's agent_stop only runs an already prepared R2 closeout and
# otherwise does nothing. SessionStart stays out of this file because VS Code also loads the
# shared Copilot registration, whose sessionStart now establishes the identity for both.
VSCODE_MANAGED_STOP_ENTRY = {
    "type": "command",
    "command": "python .github/hooks/ai-governance-lifecycle.py --event-type agent_stop --surface vscode",
    "timeout": 60,
}
VSCODE_MANAGED_HOOKS = {"Stop": [VSCODE_MANAGED_STOP_ENTRY]}


def _vscode_hook_config_safe(path: Path) -> bool:
    """The VS Code surface is optional and may retain consumer hooks.

    The only framework bridge registration allowed is the managed Stop execution
    point, exactly once. The retired Stop -> session_end and SessionStart wiring,
    or any other bridge invocation, is unsafe.
    """
    try:
        payload = _read_vscode_hook_config(path)
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return _vscode_hook_payload_safe(payload)


def _vscode_hook_payload_safe(payload: dict) -> bool:
    bridged = [(event, entry) for event, entries in payload["hooks"].items()
               for entry in entries if _references_copilot_bridge(entry)]
    return all(event == "Stop" and entry == VSCODE_MANAGED_STOP_ENTRY for event, entry in bridged) \
        and len(bridged) <= 1


COPILOT_SHARED_EVENTS = {
    "sessionStart": ("session_start", "auto"),
    "sessionEnd": ("session_end", "auto"),
}


def _read_managed_copilot_config(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if (
        not isinstance(payload, dict) or type(payload.get("version")) is not int
        or payload["version"] != 1 or not isinstance(payload.get("hooks"), dict)
    ):
        return {}
    return payload


def _command_option(tokens: list[str], option: str) -> str | None:
    try:
        index = tokens.index(option)
    except ValueError:
        return None
    if index + 1 >= len(tokens):
        return None
    return tokens[index + 1]



def _managed_copilot_hook_config(
    path: Path,
    expected_events: dict[str, tuple[str, str]],
) -> bool:
    """Check that the config declares exactly the managed events, wired correctly.

    The set is exact on purpose. VS Code loads every `*.json` under
    `.github/hooks/` and converts the Copilot config's lowerCamelCase names to
    PascalCase, so `sessionStart` there is already VS Code's start handler.
    Declaring `SessionStart` in the VS Code config as well registers a second
    handler for the same boundary and writes the session envelope twice, so an
    extra event is a defect to report rather than a variation to tolerate.
    """
    hooks = _read_managed_copilot_config(path).get("hooks", {})
    return _managed_copilot_hook_payload_matches(hooks, expected_events)


def _managed_copilot_hook_payload_matches(hooks: dict, expected_events: dict[str, tuple[str, str]]) -> bool:
    if set(hooks) != set(expected_events):
        return False
    for event_name, (expected_event_type, expected_surface) in expected_events.items():
        entries = hooks.get(event_name)
        if not isinstance(entries, list) or len(entries) != 1:
            return False
        entry = entries[0]
        if not isinstance(entry, dict) or entry.get("type") != "command":
            return False
        command = str(entry.get("command", ""))
        try:
            tokens = shlex.split(command)
        except ValueError:
            return False
        if (
            COPILOT_HOOK_COMMAND_MARKER not in command
            or _command_option(tokens, "--event-type") != expected_event_type
            or _command_option(tokens, "--surface") != expected_surface
        ):
            return False
    return True


def _managed_copilot_hook_entries(hooks: dict) -> dict[str, dict]:
    entries_by_event = {}
    for event_name in COPILOT_SHARED_EVENTS:
        # PascalCase and lowerCamelCase aliases can register the same event twice.
        if any(name != event_name and name.casefold() == event_name.casefold() for name in hooks):
            continue
        entries = hooks.get(event_name)
        if isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict):
            entries_by_event[event_name] = entries[0]
    return entries_by_event


def _cli_hook_matches_template(entry: dict, expected: dict) -> bool:
    # For repository command hooks, the shell-specific key precedes command.
    # https://docs.github.com/en/copilot/reference/hooks-reference#command-hooks
    shell_key = "powershell" if sys.platform == "win32" else "bash"
    absent = object()
    expected_command = expected.get(shell_key, expected.get("command"))
    if not isinstance(expected_command, str):
        return False
    commands = {expected_command}
    if shell_key == "bash" and expected_command.startswith("python "):
        commands.add("python3 " + expected_command.removeprefix("python "))
    actual = entry.get(shell_key, entry.get("command"))
    if not isinstance(actual, str) or actual not in commands:
        return False
    # exec is a different way to select the executable. The template uses shell commands.
    fields = ("exec", "cwd", "type", "timeoutSec", "timeout")
    if any(entry.get(key, absent) != expected.get(key, absent) for key in fields):
        return False
    # The installer does not override the environment for either lifecycle hook.
    return "env" not in entry


def _cli_hook_file_has_required_shape(hooks: dict) -> bool:
    # Directory configs require array-valued events. The loader can skip a bad
    # item without dropping the file; managed entries are checked below.
    # https://docs.github.com/en/copilot/reference/hooks-reference#hook-configuration-format
    return all(isinstance(items, list) for items in hooks.values())


def _managed_cli_hook_events(config: dict, framework_root: Path | None) -> dict[str, bool]:
    from governance_tools.hook_installer import COPILOT_CLI_HOOK_TEMPLATE_REL

    # https://docs.github.com/en/copilot/reference/hooks-reference#disable-all-hooks
    hooks = config.get("hooks", {})
    if config.get("disableAllHooks") is True or not _cli_hook_file_has_required_shape(hooks):
        return dict.fromkeys(COPILOT_SHARED_EVENTS, False)
    root = framework_root if framework_root is not None else Path(__file__).parent.parent
    template_config = _read_managed_copilot_config(root / COPILOT_CLI_HOOK_TEMPLATE_REL)
    template = _managed_copilot_hook_entries(template_config.get("hooks", {}))
    entries = _managed_copilot_hook_entries(hooks)
    return {
        event: event in entries and event in template and _cli_hook_matches_template(entries[event], template[event])
        for event in COPILOT_SHARED_EVENTS
    }


def _copilot_shared_wiring(repo_root: Path) -> tuple[bool, dict]:
    hooks_dir = repo_root / ".github" / "hooks"
    bridge = hooks_dir / "ai-governance-lifecycle.py"
    try:
        bridge_governed = COPILOT_LIFECYCLE_MARKER in bridge.read_text(encoding="utf-8")
    except (OSError, ValueError):
        bridge_governed = False
    config = _read_managed_copilot_config(hooks_dir / "ai-governance-copilot.json") if bridge_governed else {}
    return bridge_governed, config


def copilot_cli_session_id_wired(repo_root: Path, *, framework_root: Path | None = None) -> bool:
    """The ID hand-off needs both CLI events and never consults VS Code wiring."""
    bridge_governed, config = _copilot_shared_wiring(repo_root)
    return bridge_governed and all(_managed_cli_hook_events(config, framework_root).values())


def copilot_closeout_wiring(repo_root: Path, *, framework_root: Path | None = None) -> dict[str, bool]:
    """Report the configured closeout execution points independently."""
    bridge_governed, config = _copilot_shared_wiring(repo_root)
    # VS Code verification keeps the install validator's whole-file judgment.
    shared = bridge_governed and _managed_copilot_hook_payload_matches(config.get("hooks", {}), COPILOT_SHARED_EVENTS)
    vscode_stop = False
    if shared:
        try:
            payload = _read_vscode_hook_config(repo_root / ".github" / "hooks" / "ai-governance-vscode.json")
        except (OSError, ValueError):
            pass
        else:
            vscode_stop = (
                _vscode_hook_payload_safe(payload)
                and VSCODE_MANAGED_STOP_ENTRY in payload["hooks"].get("Stop", [])
            )
    return {
        "bridge_governed": bridge_governed,
        "shared_registration_governed": shared,
        "vscode_stop": vscode_stop,
        "cli_session_end": bridge_governed and _managed_cli_hook_events(config, framework_root)["sessionEnd"],
    }


def is_self_hosted_framework(repo_root: Path) -> bool:
    """Identify the source checkout, not a consumer with a copied lock or hooks."""
    if not all((repo_root / "governance_tools" / name).is_file()
               for name in ("adoption_doctor.py", "hook_install_validator.py")):
        return False
    try:
        lock = load_framework_lock(repo_root)
    except (OSError, ValueError, TypeError):
        return False
    note = (lock or {}).get("_self_reference_note")
    return isinstance(note, str) and bool(note.strip())


def _normalize_framework_root(raw_value: str) -> Path:
    """Accept Windows-native paths and Git Bash/MSYS paths like /e/work/repo."""
    candidate = raw_value.strip().lstrip("\ufeff")
    msys_match = re.match(r"^/([a-zA-Z])/(.*)$", candidate)
    if msys_match:
        drive = msys_match.group(1).upper()
        remainder = msys_match.group(2).replace("/", "\\")
        return Path(f"{drive}:\\{remainder}").expanduser()
    return Path(candidate).expanduser()


def _resolve_hook_dir(repo_root: Path) -> Path:
    """Legacy adoption-doctor lookup; installation validation uses Git directly."""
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
    return repo_root / ".git" / "hooks"


_PROJECTION_CHECK_KEYS = (
    "copilot_instructions_managed_block_unique",
    "copilot_checkpoint_projection_present",
    "copilot_checkpoint_projection_inside_managed_block",
    "copilot_checkpoint_source_expected",
    "copilot_checkpoint_version_current",
    "copilot_checkpoint_body_matches_header",
    "copilot_checkpoint_matches_canonical",
)


def _check_copilot_instructions_projection(
    instructions_path: Path,
    framework_root: Path | None,
    checks: dict[str, bool],
    warnings: list[str],
) -> None:
    """Report-only checks on the installed Copilot instructions.

    The projection header is a claim, not evidence: the digest of the body that
    actually shipped is recomputed and compared against both the header and the
    canonical section. Nothing here matches checkpoint wording — prose is not a
    reliable signal that the rules are present and current. Every check is set on
    every path, so an unverifiable state reads as False rather than absent.
    """
    for key in _PROJECTION_CHECK_KEYS:
        checks[key] = False

    if not instructions_path.is_file():
        return

    try:
        text = instructions_path.read_text(encoding="utf-8")
    except OSError as exc:
        warnings.append(f"cannot read {instructions_path}: {exc}")
        return

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    begins = [i for i, line in enumerate(lines) if line.strip() == COPILOT_BLOCK_BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == COPILOT_BLOCK_END]
    block_unique = len(begins) == 1 and len(ends) == 1 and begins[0] < ends[0]
    checks["copilot_instructions_managed_block_unique"] = block_unique
    if not block_unique:
        ordering = (
            " (END precedes BEGIN)"
            if len(begins) == 1 and len(ends) == 1 and begins[0] > ends[0]
            else ""
        )
        warnings.append(
            f"{instructions_path} has {len(begins)} managed BEGIN and {len(ends)} managed END "
            f"markers{ordering}; expected exactly one matched pair in order — reinstall will "
            "refuse to merge until this is resolved"
        )

    try:
        header, body, projection_begin, projection_end = extract_projection_region(text)
    except ValueError as exc:
        warnings.append(
            f"{instructions_path} has no usable checkpoint projection ({exc}); "
            "Governance Contract checkpoint rules are not known to be installed"
        )
        return
    checks["copilot_checkpoint_projection_present"] = True

    inside = block_unique and begins[0] < projection_begin and projection_end < ends[0]
    checks["copilot_checkpoint_projection_inside_managed_block"] = inside
    if not inside:
        warnings.append(
            f"{instructions_path} checkpoint projection sits outside the framework-managed "
            "block; reinstall will not refresh it"
        )

    expected_source = canonical_source_token()
    source_expected = header["source"] == expected_source
    checks["copilot_checkpoint_source_expected"] = source_expected
    if not source_expected:
        warnings.append(
            f"{instructions_path} checkpoint projection claims source {header['source']}; "
            f"framework projects from {expected_source}"
        )

    version_current = header["version"] == CHECKPOINT_PROJECTION_VERSION
    checks["copilot_checkpoint_version_current"] = version_current
    if not version_current:
        warnings.append(
            f"{instructions_path} checkpoint projection is version {header['version']}; "
            f"framework expects {CHECKPOINT_PROJECTION_VERSION} — reinstall to update"
        )

    body_digest = section_digest(body)
    body_matches_header = body_digest == header["sha256"]
    checks["copilot_checkpoint_body_matches_header"] = body_matches_header
    if not body_matches_header:
        warnings.append(
            f"{instructions_path} checkpoint projection body does not match its own header; "
            f"header sha256={header['sha256']}, body sha256={body_digest} — the rules were "
            "edited or removed after the header was written"
        )

    if framework_root is None:
        warnings.append(
            f"cannot verify {instructions_path} against canonical "
            f"{CANONICAL_SOURCE_REL}: framework root is unknown"
        )
        return

    canonical_path = framework_root / CANONICAL_SOURCE_REL
    try:
        expected = section_digest(
            extract_canonical_section(canonical_path.read_text(encoding="utf-8"))
        )
    except (OSError, ValueError) as exc:
        warnings.append(f"cannot derive canonical checkpoint digest from {canonical_path}: {exc}")
        return

    # Both must hold: the header must claim the canonical digest, and the body
    # actually present must hash to it.
    matches = header["sha256"] == expected and body_digest == expected
    checks["copilot_checkpoint_matches_canonical"] = matches
    if not matches:
        warnings.append(
            f"{instructions_path} checkpoint projection does not match {canonical_path}; "
            f"expected sha256={expected}, header sha256={header['sha256']}, "
            f"body sha256={body_digest} — reinstall to update"
        )


def validate_hook_install(repo_root: Path, framework_root: Path | None = None) -> HookInstallResult:
    repo_root = repo_root.resolve()
    comparison_root = framework_root.resolve() if framework_root is not None else None
    if comparison_root is None and is_self_hosted_framework(repo_root):
        comparison_root = repo_root
    checks: dict[str, bool] = {}
    errors: list[str] = []
    warnings: list[str] = []

    try:
        if not (repo_root / ".git").exists():
            raise OSError(f"not a git repo: {repo_root}")
        hook_dir = effective_hooks_dir(repo_root)
    except OSError as exc:
        return HookInstallResult(
            valid=False,
            repo_root=str(repo_root),
            hook_dir="",
            framework_root=None,
            comparison_framework_root=str(comparison_root) if comparison_root else None,
            checks={"git_hooks_dir_present": False},
            errors=[str(exc)],
        )

    if not hook_dir.is_dir():
        return HookInstallResult(
            valid=False,
            repo_root=str(repo_root),
            hook_dir=str(hook_dir),
            framework_root=None,
            comparison_framework_root=str(comparison_root) if comparison_root else None,
            checks={"git_hooks_dir_present": False},
            errors=[f"missing git hooks directory: {hook_dir}"],
        )

    checks["git_hooks_dir_present"] = True

    pre_commit = hook_dir / "pre-commit"
    pre_push = hook_dir / "pre-push"
    config_file = hook_dir / "ai-governance-framework-root"

    checks["pre_commit_installed"] = _contains_framework_marker(pre_commit)
    checks["pre_push_installed"] = _contains_framework_marker(pre_push)
    checks["framework_root_config_present"] = config_file.is_file()

    if not checks["pre_commit_installed"]:
        errors.append(f"missing AI Governance pre-commit hook: {pre_commit}")
    if not checks["pre_push_installed"]:
        errors.append(f"missing AI Governance pre-push hook: {pre_push}")

    identity_config = repo_root / IDENTITY_CONFIG_REL
    checks["external_tree_identity_config_present"] = identity_config.is_file()
    checks["external_tree_identity_config_valid"] = False
    checks["external_tree_identity_config_has_repository_root"] = False
    if not identity_config.is_file():
        errors.append(f"missing external-tree repository identity config: {identity_config}")
    else:
        try:
            identity_values = load_repository_identity_values(identity_config)
        except IdentityConfigError as exc:
            errors.append(str(exc))
        else:
            checks["external_tree_identity_config_valid"] = True
            has_repository_root = REPOSITORY_ROOT_TOKEN in identity_values
            checks["external_tree_identity_config_has_repository_root"] = has_repository_root
            if not has_repository_root:
                errors.append(
                    "external-tree repository identity config must contain @repository-root: "
                    f"{identity_config}"
                )

    # copilot-instructions check (warning only — not a blocking requirement)
    copilot_instructions = repo_root / ".github" / "copilot-instructions.md"
    copilot_present = copilot_instructions.is_file()
    copilot_governed = copilot_present and COPILOT_INSTRUCTIONS_MARKER in (
        copilot_instructions.read_text(encoding="utf-8") if copilot_present else ""
    )
    checks["copilot_instructions_present"] = copilot_present
    checks["copilot_instructions_governed"] = copilot_governed
    if not copilot_present:
        warnings.append(
            f"copilot-instructions.md not found: {copilot_instructions} "
            f"— run install-hooks.sh to deploy DONE boundary rules for Copilot Workspace"
        )
    elif not copilot_governed:
        warnings.append(
            f"copilot-instructions.md exists but was not deployed by AI Governance Framework: {copilot_instructions}"
        )

    lifecycle_bridge = repo_root / ".github" / "hooks" / "ai-governance-lifecycle.py"
    vscode_hooks = repo_root / ".github" / "hooks" / "ai-governance-vscode.json"
    copilot_hooks = repo_root / ".github" / "hooks" / "ai-governance-copilot.json"
    lifecycle_bridge_present = lifecycle_bridge.is_file()
    lifecycle_bridge_governed = lifecycle_bridge_present and _contains_marker(
        lifecycle_bridge,
        COPILOT_LIFECYCLE_MARKER,
    )
    vscode_hooks_present = vscode_hooks.is_file()
    vscode_hooks_governed = _vscode_hook_config_safe(vscode_hooks)
    copilot_hooks_present = copilot_hooks.is_file()
    copilot_hooks_governed = _managed_copilot_hook_config(copilot_hooks, COPILOT_SHARED_EVENTS)
    checks["copilot_lifecycle_bridge_present"] = lifecycle_bridge_present
    checks["copilot_lifecycle_bridge_governed"] = lifecycle_bridge_governed
    checks["copilot_vscode_hooks_present"] = vscode_hooks_present
    checks["copilot_vscode_hooks_governed"] = vscode_hooks_governed
    checks["copilot_session_end_hooks_present"] = copilot_hooks_present
    checks["copilot_session_end_hooks_governed"] = copilot_hooks_governed
    if vscode_hooks_present and not vscode_hooks_governed:
        errors.append(
            f"unsafe VS Code hook config (Stop is not session end): {vscode_hooks}; "
            "retire legacy managed entries or resolve custom wiring manually"
        )
    checks["copilot_lifecycle_installed"] = all(
        (
            lifecycle_bridge_governed,
            vscode_hooks_governed,
            copilot_hooks_governed,
        )
    )
    if not checks["copilot_lifecycle_installed"]:
        warnings.append(
            "Copilot lifecycle hooks are not fully installed; expected managed "
            ".github/hooks lifecycle bridge and genuine Copilot sessionEnd config. "
            "The optional VS Code config must not register the framework lifecycle bridge: "
            "Stop is not session end; adding SessionStart writes the session envelope twice. "
            "Retire legacy managed entries with hook_installer; resolve custom wiring manually"
        )

    resolved_framework_root = framework_root.resolve() if framework_root is not None else None
    configured_root = None
    if config_file.is_file():
        raw_value = config_file.read_text(encoding="utf-8-sig").strip()
        if raw_value:
            configured_root = _normalize_framework_root(raw_value).resolve()
            resolved_framework_root = configured_root
        else:
            errors.append(f"framework root config is empty: {config_file}")
    elif resolved_framework_root is not None:
        warnings.append(
            f"ai-governance-framework-root not found; using explicit framework root: {resolved_framework_root}"
        )
    else:
        warnings.append(
            "ai-governance-framework-root not found; temporarily treating the target repo as the framework root."
        )
        resolved_framework_root = repo_root

    if resolved_framework_root is not None:
        checks["framework_root_exists"] = resolved_framework_root.is_dir()
        if not checks["framework_root_exists"]:
            errors.append(f"framework root does not exist: {resolved_framework_root}")
        else:
            for relpath in REQUIRED_FRAMEWORK_FILES:
                key = f"framework_file:{relpath}"
                present = (resolved_framework_root / relpath).is_file()
                checks[key] = present
                if not present:
                    errors.append(f"framework root missing required file: {resolved_framework_root / relpath}")
    else:
        checks["framework_root_exists"] = False

    if resolved_framework_root is not None and checks.get("pre_push_installed"):
        dependency_checks, dependency_errors = validate_self_smoke_dependency(resolved_framework_root)
        checks.update(dependency_checks)
        errors.extend(dependency_errors)

    # A linked worktree can legitimately use a shared, differently pinned hook.
    # Compare the document against the requested source without hiding that split.
    comparison_root = comparison_root or resolved_framework_root
    if configured_root is not None and comparison_root is not None:
        matches = configured_root == comparison_root
        checks["hook_root_matches_comparison"] = matches
        if not matches:
            warnings.append(
                f"Git hook config points to {configured_root}; "
                f"comparing instructions against {comparison_root}. "
                "Configuration alone does not prove which version ran."
            )
    _check_copilot_instructions_projection(
        copilot_instructions,
        comparison_root,
        checks,
        warnings,
    )

    return HookInstallResult(
        valid=len(errors) == 0,
        comparison_framework_root=str(comparison_root) if comparison_root else None,
        repo_root=str(repo_root),
        hook_dir=str(hook_dir),
        framework_root=(
            str(resolved_framework_root.resolve())
            if resolved_framework_root and resolved_framework_root.exists()
            else (str(resolved_framework_root) if resolved_framework_root else None)
        ),
        checks=checks,
        errors=errors,
        warnings=warnings,
    )


def format_human(result: HookInstallResult) -> str:
    lines = [
        "AI Governance Hook Install Validation",
        "",
        f"valid              = {result.valid}",
        f"repo_root          = {result.repo_root}",
        f"hook_dir           = {result.hook_dir}",
        f"framework_root     = {result.framework_root or '<missing>'}",
        f"comparison_root    = {result.comparison_framework_root or '<missing>'}",
        "",
        "[Copilot configuration format / Copilot 配置格式]",
    ]
    # Describe only existing format evidence. This renderer does not resolve
    # framework bindings or infer installation/runtime success from markers.
    for label, prefix in (
        ("Copilot VS Code", "copilot_vscode_hooks"),
        ("Copilot CLI/cloud", "copilot_session_end_hooks"),
    ):
        present = result.checks.get(f"{prefix}_present")
        governed = result.checks.get(f"{prefix}_governed")
        if present is False:
            status = "NOT_PRESENT（配置不存在）"
        elif present is True and governed is True:
            status = "GOVERNED（符合既有配置格式）"
        elif present is True and governed is False:
            status = "NOT_GOVERNED（不符合既有配置格式）"
        else:
            status = "NOT_EVALUATED（未評估）"
        lines.extend([
            f"{label} configuration format = {status}",
            f"{label} framework binding = NOT_VERIFIED_BY_THIS_CHECK（此檢查未驗證綁定）",
            f"{label} runtime = NOT_EVALUATED_BY_THIS_CHECK（此檢查未評估實際執行）",
        ])
    lines.extend([
        "配置格式符合不代表安裝完整、framework 綁定正確或 runtime 已驗證。",
        "總體 copilot_lifecycle_installed 保留原判斷；請分別查看兩種配置的格式狀態。",
        "",
        "[checks]",
    ])
    for key in sorted(result.checks):
        lines.append(f"{key:<32} = {result.checks[key]}")

    if result.errors:
        lines.append("")
        lines.append(f"errors: {len(result.errors)}")
        for item in result.errors:
            lines.append(f"- {item}")

    if result.warnings:
        lines.append("")
        lines.append(f"warnings: {len(result.warnings)}")
        for item in result.warnings:
            lines.append(f"- {item}")

    return "\n".join(lines)


def format_json(result: HookInstallResult) -> str:
    return json.dumps(
        {
            "valid": result.valid,
            "repo_root": result.repo_root,
            "hook_dir": result.hook_dir,
            "framework_root": result.framework_root,
            "comparison_framework_root": result.comparison_framework_root,
            "checks": result.checks,
            "errors": result.errors,
            "warnings": result.warnings,
        },
        ensure_ascii=False,
        indent=2,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate AI Governance hook installation state for a target repo."
    )
    parser.add_argument(
        "--repo",
        default=".",
        help="Target git repo root to inspect (default: current directory).",
    )
    parser.add_argument(
        "--framework-root",
        help="Compare instructions against this source. Installed hook dependencies use their configured root.",
    )
    parser.add_argument(
        "--format",
        choices=("human", "json"),
        default="human",
        help="Output format.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    result = validate_hook_install(
        Path(args.repo),
        framework_root=Path(args.framework_root) if args.framework_root else None,
    )
    if args.format == "json":
        print(format_json(result))
    else:
        print(format_human(result))
    return 0 if result.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
