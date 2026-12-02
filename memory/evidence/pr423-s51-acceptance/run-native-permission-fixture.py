"""Replay controlled T0 CLI fixtures with the locally built immutable image.

No credentials, host bind mounts, host Docker socket, or external networking.
This is an acceptance-evidence helper, not a production executor or AI reviewer.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

IMAGE = "sha256:1517a44f9e4584ea86f7b3df7555f8f628bb8ebee2e0e6719afc93513bfd6ca3"
HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kind")
    args = parser.parse_args()
    docker = shutil.which("docker.exe") or shutil.which("docker")
    if not docker:
        raise SystemExit("Installed Docker client required; this helper never installs one")
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    env["PATH"] = str(Path(os.environ["SYSTEMROOT"]) / "System32") if os.name == "nt" else "/usr/bin:/bin"
    with tempfile.TemporaryDirectory(prefix="pr423-docker-config-") as config:
        common = [docker, "--host", "npipe:////./pipe/docker_engine", "--config", config]
        create = [*common, "create", "--pull=never", "--rm", "-i", "--read-only", "--network", "none",
                  "--user", "10001:10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                  "--pids-limit", "128", "--memory", "1g", "--cpus", "1",
                  # The pinned native CLI extracts its own .node addon into its cache;
                  # that private tmpfs must permit loading it. Host paths stay absent.
                  "--tmpfs", "/state:rw,nosuid,nodev,exec,size=512m,uid=10001,gid=10001,mode=0700",
                  "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m,uid=10001,gid=10001,mode=0700",
                  "--workdir", "/state", IMAGE, "/usr/local/bin/node", "--input-type=module", "-", args.kind]
        made = subprocess.run(create, env=env, capture_output=True, text=True, timeout=30, check=True)
        container = made.stdout.strip()
        inspect = subprocess.run([*common, "inspect", container], env=env, capture_output=True,
                                 text=True, timeout=15, check=True)
        details = json.loads(inspect.stdout)[0]
        hc = details["HostConfig"]
        controls = {
            "readonly_rootfs": hc["ReadonlyRootfs"], "network": hc["NetworkMode"],
            "user": details["Config"]["User"], "image_id": details["Image"],
            "bind_mounts": hc["Binds"] or [], "mounts": details["Mounts"],
            "cap_drop": hc["CapDrop"], "security_opt": hc["SecurityOpt"],
            "pids_limit": hc["PidsLimit"], "memory_bytes": hc["Memory"],
            "tmpfs": hc["Tmpfs"], "privileged": hc["Privileged"],
            "host_environment_inherited": False, "credential_source": "none",
            "docker_configuration": "fresh empty temporary directory",
            "docker_endpoint": "npipe:////./pipe/docker_engine",
        }
        assert controls["readonly_rootfs"] and controls["network"] == "none"
        assert controls["user"] == "10001:10001" and controls["image_id"] == IMAGE
        assert not controls["bind_mounts"] and not controls["mounts"]
        assert controls["cap_drop"] == ["ALL"] and not controls["privileged"]
        assert "no-new-privileges" in controls["security_opt"]
        result = subprocess.run([*common, "start", "--attach", "--interactive", container],
                                input=(HERE / "native-permission-fixture.mjs").read_text(encoding="utf-8"),
                                env=env, capture_output=True, text=True, encoding="utf-8", timeout=45)
        record = {"container_exit_code": result.returncode, "controls": controls}
        try:
            record["native"] = json.loads(result.stdout)
        except json.JSONDecodeError:
            record["fixture_failure"] = {"stdout": result.stdout[:1500], "stderr": result.stderr[:1500]}
        target = HERE / ("native-" + args.kind + ".json")
        target.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        native = record.get("native", {})
        summary = {"record": target.name, "container_exit_code": result.returncode,
                   "native_exit_code": native.get("exit_code"), "requests": native.get("requests"),
                   "decisions": native.get("decisions"), "created_file_matches": native.get("created_file_matches"),
                   "native_errors": native.get("native_error_events"), "fixture_failure": record.get("fixture_failure")}
        print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
