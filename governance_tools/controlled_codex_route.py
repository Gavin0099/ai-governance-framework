"""Select Codex CLI arguments without invoking Codex or granting authority."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from governance_tools.model_select_router import select_route


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=("codex",))
    parser.add_argument("--tier", required=True, choices=("T1", "T2", "T3"))
    parser.add_argument("--task-id")
    parser.add_argument("--requested-profile")
    parser.add_argument("--strict-profile", action="store_true")
    parser.add_argument("--receipt-out", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    result = select_route(args.platform, args.tier, requested_profile=args.requested_profile,
                          strict_profile=args.strict_profile)
    output = {"router": result}
    profile, effort = result["effective_profile"], result["effective_effort"]
    if result["decision"] not in ("SELECTED", "FALLBACK") or not profile or not effort:
        print(json.dumps(output, sort_keys=True))
        return 2
    receipt = {"decision_id": str(uuid4()), "queried_at": datetime.now(timezone.utc).isoformat(),
               "task_id": args.task_id, "tier": args.tier, "decision": result["decision"],
               "effective_profile": profile, "effective_effort": effort,
               "policy_source": result["policy_source"], "execution_authority": False,
               "scope": "routing only; no execution authorization or isolation proof"}
    output["cli_args"] = ["exec", "-m", profile, "-c", f'model_reasoning_effort="{effort}"']
    output["receipt"] = receipt
    if args.receipt_out and not args.dry_run:
        with args.receipt_out.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(receipt, sort_keys=True) + "\n")
    print(json.dumps(output, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
