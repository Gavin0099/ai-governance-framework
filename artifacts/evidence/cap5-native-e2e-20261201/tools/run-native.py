"""Run one authorized native CLI with closed stdin and retained local evidence."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time


def main() -> int:
    spec_path = Path(sys.argv[1]).resolve(strict=True)
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    directory = spec_path.parent
    label = spec["label"]
    args = spec["argv"] + [Path(spec["prompt_path"]).read_text(encoding="utf-8")]
    config = Path("C:/Users/daish/.codex/config.toml")
    digest = lambda: hashlib.sha256(config.read_bytes()).hexdigest()
    meta = {
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cwd": spec["cwd"],
        "argv": args,
        "config_sha256_before": digest(),
    }
    metadata = directory / (label + ".meta.json")
    metadata.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    started = time.monotonic()
    with (directory / (label + ".jsonl")).open("w", encoding="utf-8") as log:
        child = subprocess.Popen(
            args, cwd=spec["cwd"], stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT,
        )
        meta["pid"] = child.pid
        metadata.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"label": label, "pid": child.pid}), flush=True)
        code = child.wait()
    meta.update(
        exit_code=code,
        elapsed_seconds=round(time.monotonic() - started, 3),
        config_sha256_after=digest(),
    )
    metadata.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in meta.items() if key != "argv"}), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
