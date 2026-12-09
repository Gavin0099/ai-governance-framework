"""Read-only entry to the existing verifier; never dispatches."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from governance_tools import model_select_dispatch as dispatch


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--session-id")
    parser.add_argument("--chat-session", type=Path)
    parser.add_argument("--expected-profile")
    parser.add_argument("--copilot-state-root", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.chat_session is not None:
        if args.session_id is not None or args.repo_root is not None:
            parser.error("--chat-session cannot be combined with --session-id or --repo-root")
        result = dispatch.read_vscode_chat_session(args.chat_session, expected_profile=args.expected_profile)
    else:
        if args.repo_root is None or args.session_id is None:
            parser.error("--repo-root and --session-id are required without --chat-session")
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
