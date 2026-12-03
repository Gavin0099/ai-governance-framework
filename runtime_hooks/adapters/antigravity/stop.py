"""Record a best-effort Antigravity stop observation without blocking exit."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        sid = payload.get("conversationId")
        cwd = payload.get("cwd")
        if (isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid)
                and isinstance(cwd, str) and cwd and Path(cwd).is_dir()):
            root = Path(cwd).resolve()
            target = root / "artifacts" / "runtime" / "hook-observations" / sid / "antigravity-stop.json"
            obs_root = (root / "artifacts" / "runtime" / "hook-observations").resolve()
            sessions = (root / "artifacts" / "runtime" / "sessions").resolve()
            if (obs_root.is_relative_to(root) and not obs_root.is_relative_to(sessions)
                    and target.resolve().is_relative_to(obs_root)
                    and not target.resolve().is_relative_to(sessions)):
                target.parent.mkdir(parents=True, exist_ok=True)
                obs_root = (root / "artifacts" / "runtime" / "hook-observations").resolve()
                if (not obs_root.is_relative_to(root) or obs_root.is_relative_to(sessions)
                        or not target.resolve().is_relative_to(obs_root)
                        or target.resolve().is_relative_to(sessions)):
                    raise ValueError("Observation path escapes isolation boundary")
                observation = {key: payload.get(key) for key in
                               ("conversationId", "cwd", "continuationActive", "error")}
                target.write_text(json.dumps(observation, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001 - observation failures cannot prevent stopping
        pass
    try:
        sys.stdout.buffer.write(b'{"decision": "stop"}\n')
    except Exception:  # noqa: BLE001 - broken stdout must not change the exit status
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
