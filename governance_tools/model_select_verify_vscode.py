"""Read-only entry to the existing verifier; never dispatches."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from governance_tools import model_select_dispatch as dispatch


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--expected-profile")
    parser.add_argument("--copilot-state-root", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    result = dispatch.verify_vscode_session_telemetry(
        args.repo_root,
        args.session_id,
        expected_profile=args.expected_profile,
        copilot_state_root=args.copilot_state_root,
    )
    text = json.dumps(result, sort_keys=True, allow_nan=False)
    print(text)
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
    return 0 if result.get("verified") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
