"""Install the Model Select routing hint hook into a consumer's Claude settings.

The hook (``runtime_hooks/adapters/claude_code/model_route_hint.py``) adds the
routed tier and profile to each prompt as context. It is separate from the
closeout lifecycle hooks, which ``manage_agent_closeout`` owns.

Usage:
    python -m governance_tools.model_select_hooks install --repo <consumer> [--framework-root <path>]
    python -m governance_tools.model_select_hooks verify --repo <consumer> [--framework-root <path>]
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

HOOK_SCRIPT = Path("runtime_hooks/adapters/claude_code/model_route_hint.py")
EVENT = "UserPromptSubmit"
TIMEOUT = 10
DEFAULT_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]


def hook_command(repo_root: Path, framework_root: Path) -> str:
    """Prefer a project-relative path so a clone does not call another checkout."""
    script = (framework_root.resolve() / HOOK_SCRIPT)
    try:
        rel = script.relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return "python " + shlex.join([script.as_posix()])
    return f'python "$CLAUDE_PROJECT_DIR"/{shlex.quote(rel)}'


def _is_route_hook(hook) -> bool:
    return (isinstance(hook, dict) and isinstance(hook.get("command"), str)
            and HOOK_SCRIPT.as_posix() in hook["command"].replace("\\", "/"))


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        raise ValueError(f"{path} must hold a JSON object with an object 'hooks'")
    groups = data.get("hooks", {}).get(EVENT, [])
    if not isinstance(groups, list) or not all(isinstance(g, dict) and isinstance(g.get("hooks", []), list)
                                               for g in groups):
        raise ValueError(f"{path} hooks.{EVENT} must be a list of hook groups")
    return data


def verify(repo_root: Path, framework_root: Path = DEFAULT_FRAMEWORK_ROOT) -> dict:
    path = repo_root / ".claude" / "settings.json"
    expected = hook_command(repo_root, framework_root)
    try:
        groups = _load(path).get("hooks", {}).get(EVENT, [])
    except (OSError, ValueError) as exc:
        return {"installed": False, "state": "UNREADABLE", "location": str(path), "error": str(exc)}
    found = [h for g in groups for h in g.get("hooks", []) if _is_route_hook(h)]
    if len(found) == 1 and found[0].get("command") == expected:
        state = "CORRECTLY_INSTALLED"
    else:
        state = "STALE_OR_DUPLICATE" if found else "NOT_INSTALLED"
    return {"installed": state == "CORRECTLY_INSTALLED", "state": state, "location": str(path),
            "script_present": (framework_root / HOOK_SCRIPT).is_file(),
            "note": "Configuration only; whether a session applies the hint is not verified here."}


def install(repo_root: Path, framework_root: Path = DEFAULT_FRAMEWORK_ROOT) -> dict:
    path = repo_root / ".claude" / "settings.json"
    if not (framework_root / HOOK_SCRIPT).is_file():
        return {"status": "blocked", "location": str(path), "message": "model_route_hint.py not found"}
    try:
        data = _load(path)
    except (OSError, ValueError) as exc:
        return {"status": "blocked", "location": str(path), "message": f"settings not modified: {exc}"}
    if verify(repo_root, framework_root)["installed"]:
        return {"status": "already_installed", "location": str(path)}
    hooks = data.setdefault("hooks", {})
    kept = []
    for group in hooks.get(EVENT, []):
        rest = [h for h in group.get("hooks", []) if not _is_route_hook(h)]
        if rest:
            kept.append({**group, "hooks": rest})
    kept.append({"hooks": [{"type": "command", "command": hook_command(repo_root, framework_root),
                            "timeout": TIMEOUT}]})
    hooks[EVENT] = kept
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return {"status": "installed", "location": str(path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("install", "verify"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--framework-root", type=Path, default=DEFAULT_FRAMEWORK_ROOT)
    args = parser.parse_args(argv)
    fn = install if args.action == "install" else verify
    result = fn(args.repo, args.framework_root)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    ok = result.get("installed") if args.action == "verify" else result["status"] != "blocked"
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
