"""Advance a bounded Codex workstream through the existing read-only worker carrier."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import string
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools.composed_hook import _git_environment
from governance_tools.model_select_dispatch import _cli, _run_bounded_codex, dispatch_task
from governance_tools.model_select_router import select_route
from governance_tools.orchestrator_status import TARGET, advance
from governance_tools.plan_current_state import add_o300_arguments, o300_request


_GIT_HEAD = ("rev-parse", "--verify", "HEAD^{commit}")
_MODEL_OPERATION = "read_git_head"


def _git_root(repo: Path) -> Path:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=repo, env=_git_environment(),
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=15,
    )
    return Path(proc.stdout.strip()).resolve()


def _codex_sandbox_command(repo: Path, git_exe: str) -> list[str]:
    launcher = Path(_cli("codex")).resolve(strict=True)
    if sys.platform == "win32" and launcher.suffix.casefold() != ".exe":
        raise ValueError("Codex read-only capability probe requires the native executable")
    repo = repo.resolve(strict=True)
    trust_key = str(repo)
    if sys.platform == "win32":
        # Match Codex's canonical Windows trust key (ASCII case folding).
        trust_key = trust_key.translate(str.maketrans(string.ascii_uppercase, string.ascii_lowercase))
    # Codex applies these overrides before discovering project config. Limit
    # discovery to the command directory and override any saved trust there.
    return [
        str(launcher), "sandbox",
        "-c", "project_root_markers=[]",
        "-c", f'projects={{{json.dumps(trust_key, ensure_ascii=False)}={{trust_level="untrusted"}}}}',
        "--permission-profile", ":read-only", "--cd", str(repo),
        "--", git_exe, "rev-parse", "--verify", "HEAD",
    ]


def _codex_records(stdout: str) -> list[dict]:
    records = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "item.completed":
            item = event.get("item")
            if isinstance(item, dict):
                records.append(item)
    return records


def _git_head_command(command: object) -> bool:
    if not isinstance(command, str):
        return False
    # Accept the native shell wrappers exercised by this read-only operation.
    wrapper = re.fullmatch(
        r'(?:"C:\\+Windows\\+System32\\+WindowsPowerShell\\+v1\.0\\+powershell\.exe" -Command'
        r'|/(?:usr/)?bin/(?:bash|sh) -lc) (.+)',
        command, re.IGNORECASE,
    )
    if wrapper:
        command = wrapper[1].strip()
        if len(command) >= 2 and command[0] == command[-1] and command[0] in "\"'":
            command = command[1:-1]
    return command in {"git rev-parse HEAD", "git rev-parse --verify HEAD"}


def product_continuation_context(repo, mission_context):
    """Restrict a fresh Controller grant snapshot to explicitly opted-in Delivery."""
    from governance_tools import mission_grant

    def current():
        mission_grant.verify_no_revocation_marker(repo)
        facts = mission_context()
        spec = mission_grant.parse_grant(facts.get("grant_bytes"))
        if spec.get("allow_product_continuation") is not True:
            raise ValueError("Mission Grant does not allow product continuation")
        return facts

    return current


def advance_codex(
    packet: Path, *, repo_root: Path, approved_packet_sha256: str,
    expected_head: str, approved_profiles: tuple[str, ...] = (), o300=None, dispatch_guard=None,
    mission_context=None, require_mission_grant=False,
) -> dict:
    """Bind an approved packet to one worktree and a read-only route inventory.

    The foreground adapter automates the protected HEAD check and a bounded
    native model lookup with an external oracle. Other operations stay at the
    existing manual or separately authorized native entry points. A live
    dispatch guard scopes this invocation to deterministic checks.
    Only a trusted controller may supply fresh Mission Grant facts.
    """
    repo = repo_root.resolve(strict=True)
    if not TARGET.fullmatch(expected_head):
        raise ValueError("expected HEAD must be a full lowercase commit SHA")
    if _git_root(repo) != repo:
        raise ValueError("repo root must be its own Git worktree root")
    memory = repo / "memory"
    packet = packet.absolute()
    if packet.resolve(strict=True) != packet or memory.resolve() != memory or not packet.is_relative_to(memory):
        raise ValueError("approved packet must be inside this worktree's own memory directory")
    git_exe = shutil.which("git")
    if not git_exe:
        raise ValueError("git is unavailable")
    profiles = ("deterministic", *approved_profiles)

    def run_git(route, description, *, cwd, deterministic_cmd):
        env = _git_environment()
        if dispatch_guard is not None and dispatch_guard() is not True:
            return {"rc": 1, "stderr": "check admission expired or revoked"}
        proc = _run_bounded_codex(deterministic_cmd, "", cwd, timeout=15, env=env)
        return {"rc": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr,
                "effective_model": "deterministic",
                "usage": {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0}}

    def check_git(attempt):
        matches = attempt["stdout"].strip() == expected_head
        return matches, None if matches else "worktree_head_mismatch"

    def check_model(attempt):
        records = _codex_records(attempt["stdout"])
        command_results = [item for item in records if item.get("type") == "command_execution"]
        messages = [item.get("text") for item in records if item.get("type") == "agent_message"]
        if len(command_results) != 1:
            return False, "native_git_read_missing_or_ambiguous"
        command = command_results[0]
        output = command.get("aggregated_output")
        if (not _git_head_command(command.get("command")) or type(command.get("exit_code")) is not int
                or command["exit_code"] != 0 or not isinstance(output, str) or output.strip() != expected_head):
            return False, "native_git_read_unverified"
        matches = len(messages) == 1 and isinstance(messages[0], str) and messages[0].strip() == expected_head
        return matches, None if matches else "native_model_lookup_mismatch"

    def preflight_head(command=None):
        return dispatch_task(
            "Verify authorized worktree HEAD", platform="codex", cwd=repo, task_kind="git_sha",
            deterministic_cmd=command if command is not None else [git_exe, *_GIT_HEAD],
            executor=run_git, acceptance_check=check_git,
            max_escalations=0,
        )

    def authorize(task_id, route, profile):
        operation = route.get("operation")
        tier = route["tier"]
        if route["write_paths"] or route["role"] == "reviewer" or route["provider"] != "openai":
            return False
        if tier == "T0":
            operations = {"verify_git_head", _MODEL_OPERATION} if require_mission_grant else {"verify_git_head"}
            if operation not in operations or profile["model"] != "deterministic":
                return False
        elif (dispatch_guard is not None or operation != _MODEL_OPERATION or tier != "T1"
              or profile["model"] not in approved_profiles):
            return False
        selected = select_route(
            "codex", tier, requested_profile=profile["model"], strict_profile=True,
            available_profiles=profiles,
        )
        return (selected["decision"] == "SELECTED" and selected["effective_profile"] == profile["model"]
                and selected.get("effective_effort") == profile.get("effort")
                and (dispatch_guard is None or dispatch_guard() is True))

    def dispatch(task_id, route, profile, attempt_id):
        preflight = preflight_head()
        audit = host_probe = None
        reason = None
        if preflight["status"] != "COMPLETED":
            reason = "authorized worktree HEAD could not be confirmed"
        elif route["tier"] != "T0":
            try:
                host_probe = preflight_head(_codex_sandbox_command(repo, git_exe))
                if host_probe["status"] != "COMPLETED":
                    reason = "Codex read-only sandbox could not verify the worktree HEAD"
            except (OSError, ValueError) as exc:
                reason = f"Codex read-only sandbox unavailable: {exc}"
            if reason is None:
                audit = dispatch_task(
                    "Run only git rev-parse --verify HEAD using the shell tool in this worktree. "
                    "Return only the exact full commit SHA observed. Make no changes.",
                    platform="codex", cwd=repo, task_kind="lookup",
                    requested_profile=profile["model"], strict_profile=True, available_profiles=profiles,
                    acceptance_check=check_model, max_escalations=0, codex_timeout=120,
                )
        status = "HOLD" if reason is not None else "COMPLETED"
        if audit is not None:
            status = audit["status"]
        ref = packet.parent / f"dispatch-{attempt_id}.json"
        with ref.open("x", encoding="utf-8") as stream:
            json.dump({
                "task_id": task_id, "stage": route["stage"], "role": route["role"],
                "attempt_id": attempt_id, "worktree": str(repo), "expected_head": expected_head,
                "requested_profile": profile["model"], "preflight": preflight,
                "codex_sandbox_preflight": host_probe, "dispatch": audit,
            }, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        outcome = {"status": status, "evidence_ref": ref.relative_to(repo).as_posix()}
        if mission_context is not None:
            outcome["receipt_sha256"] = hashlib.sha256(ref.read_bytes()).hexdigest()
        if status == "HOLD":
            outcome["reason"] = reason or audit["hold_reason"] or "native dispatch acceptance is unverified"
        return outcome

    preflight = preflight_head()
    if preflight["status"] != "COMPLETED":
        return {"status": "HOLD", "reason": "authorized worktree HEAD could not be confirmed",
                "preflight": preflight}
    return advance(
        packet, approved_packet_sha256=approved_packet_sha256, authorize=authorize, dispatch=dispatch, o300=o300,
        authority_binding={"worktree": str(repo), "head": expected_head, "profiles": sorted(set(approved_profiles))},
        **({"mission_context": mission_context} if mission_context is not None else {}),
        **({"require_mission_grant": True} if require_mission_grant else {}),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-packet", required=True, type=Path,
                        help="Task Packet, including any dispatch support covered by its approved digest")
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--approved-packet-sha256", required=True)
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--approved-profile", action="append", default=[])
    parser.add_argument("--delivery-worktree", type=Path, help="Explicitly authorized linked worktree for patch delivery")
    parser.add_argument("--allow-path", action="append", default=[], help="Exact approved writable file in the linked worktree")
    parser.add_argument("--test-file", action="append", default=[], help="Approved tracked test file outside the writable scope")
    parser.add_argument("--node", type=Path, help="Absolute path to node.exe for one approved JavaScript test file")
    parser.add_argument("--allow-repair", action="store_true", help="Authorize the approved Packet's one conditional correction")
    add_o300_arguments(parser)
    args = parser.parse_args(argv)
    o300 = o300_request(args)
    try:
        if args.delivery_worktree is not None:
            from governance_tools.orchestrator_delivery import advance_delivery

            outcome = advance_delivery(
                args.task_packet, repo_root=args.repo_root, worktree=args.delivery_worktree,
                approved_packet_sha256=args.approved_packet_sha256, expected_head=args.expected_head,
                approved_profiles=tuple(args.approved_profile), approved_paths=tuple(args.allow_path),
                test_files=tuple(args.test_file), allow_repair=args.allow_repair, o300=o300,
                **({"node": args.node} if args.node is not None else {}),
            )
        elif args.allow_path or args.test_file or args.allow_repair or args.node is not None:
            parser.error("engineering delivery flags require --delivery-worktree")
        else:
            outcome = advance_codex(
                args.task_packet, repo_root=args.repo_root,
                approved_packet_sha256=args.approved_packet_sha256, expected_head=args.expected_head,
                approved_profiles=tuple(args.approved_profile), o300=o300,
            )
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"orchestrator dispatch: {exc}\n")
    print(json.dumps(outcome, indent=2))
    return 2 if outcome.get("wip", {}).get("allowed") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
