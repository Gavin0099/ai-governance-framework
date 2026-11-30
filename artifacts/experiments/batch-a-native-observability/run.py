"""Check Codex App Server transport using a synthetic loopback Responses API.

Run from the framework checkout. Set BATCH_A_CODEX_BIN to an explicit native
Codex executable or pass --codex. Use --codex-sha256 to pin its bytes.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
from tempfile import mkdtemp
from threading import Thread
from time import monotonic, sleep


MODEL = "fixture-request"
TASK = "batch-a-native-transport"
TURN_TIMEOUT = 35


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class FixtureServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ResponsesFixture)
        self.models = []
        self.unexpected_requests = 0


class ResponsesFixture(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def refuse(self):
        self.server.unexpected_requests += 1
        self.send_error(403)

    do_CONNECT = do_GET = refuse

    def do_POST(self):
        if self.path != "/v1/responses":
            self.refuse()
            return
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= 1_000_000:
            self.refuse()
            return
        request = json.loads(self.rfile.read(size))
        self.server.models.append(request.get("model"))
        response = {"id": "resp-fixture", "object": "response", "status": "in_progress", "output": []}
        item = {"id": "msg-fixture", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "local fixture", "annotations": []}]}
        # There is deliberately no model ID in this synthetic response.
        frames = [
            ("response.created", {"response": response}),
            ("response.output_item.added", {"output_index": 0,
                                             "item": {**item, "status": "in_progress", "content": []}}),
            ("response.output_text.delta", {"item_id": "msg-fixture", "output_index": 0,
                                            "content_index": 0, "delta": "local fixture"}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": {**response, "status": "completed", "output": [item]}}),
        ]
        body = "".join(
            f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"
            for kind, data in frames
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def isolated_directory():
    root = Path(mkdtemp(prefix="ba-native-")).resolve()
    try:
        yield root
    finally:
        # Windows can briefly retain the native profile handle after process exit.
        for attempt in range(8):
            try:
                shutil.rmtree(root)
            except FileNotFoundError:
                if not root.exists():
                    break
                raise
            except PermissionError:
                if attempt == 7:
                    raise
                sleep(0.25)
            else:
                break


def child_environment(root, profile, endpoint):
    allowed = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "SYSTEMDRIVE",
               "PROGRAMFILES", "PROGRAMFILES(X86)"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update({key: str(root) for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")})
    scratch = root / "scratch"
    scratch.mkdir()
    env.update({key: str(scratch) for key in ("TMP", "TEMP", "TMPDIR")})
    env.update(CODEX_HOME=str(profile), GIT_CONFIG_NOSYSTEM="1",
               NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[key] = env[key.lower()] = endpoint
    return env


def write_config(profile, endpoint):
    (profile / "config.toml").write_text(
        f'model = "{MODEL}"\nmodel_provider = "fixture"\ncheck_for_update_on_startup = false\n'
        'web_search = "disabled"\n[analytics]\nenabled = false\n[feedback]\nenabled = false\n'
        '[model_providers.fixture]\nname = "Loopback fixture"\n'
        f'base_url = "{endpoint}/v1"\nwire_api = "responses"\n'
        'requires_openai_auth = false\nsupports_websockets = false\n',
        encoding="utf-8",
    )


def native_turn(binary, repo, env):
    notifications = []
    inbox = Queue()
    with subprocess.Popen(
        [binary, "--no-daemon", "app-server", "--listen", "stdio://"],
        cwd=repo, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="strict", bufsize=1,
    ) as process:
        def read_output():
            try:
                for line in process.stdout:
                    if line.strip():
                        inbox.put(json.loads(line))
            finally:
                inbox.put(None)

        reader = Thread(target=read_output, daemon=True)
        reader.start()
        deadline = monotonic() + TURN_TIMEOUT

        def wait_for(predicate):
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Codex App Server turn exceeded deadline")
                try:
                    event = inbox.get(timeout=remaining)
                except Empty:
                    raise TimeoutError("Codex App Server turn exceeded deadline") from None
                if event is None:
                    raise RuntimeError("Codex App Server closed stdout early")
                if "method" in event:
                    notifications.append(event)
                if predicate(event):
                    if "error" in event:
                        raise RuntimeError("Codex App Server rejected a fixture request")
                    return event

        def send(method, params=None, request_id=None):
            event = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                event["params"] = params
            if request_id is not None:
                event["id"] = request_id
            process.stdin.write(json.dumps(event) + "\n")
            process.stdin.flush()
            if request_id is not None:
                return wait_for(lambda frame: frame.get("id") == request_id)["result"]
            return None

        try:
            started = utc_now()
            send("initialize", {"clientInfo": {"name": "batch-a-fixture", "version": "1"},
                                "capabilities": {"experimentalApi": True}}, 1)
            send("initialized")
            session = send("thread/start", {"cwd": str(repo), "model": MODEL, "modelProvider": "fixture",
                           "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": True}, 2)
            thread_id = session["thread"]["id"]
            turn = send("turn/start", {"threadId": thread_id,
                        "input": [{"type": "text", "text": "Return the local fixture marker."}]}, 3)
            turn_id = turn["turn"]["id"]
            completed = wait_for(lambda frame: frame.get("method") == "turn/completed"
                                 and frame["params"]["threadId"] == thread_id
                                 and frame["params"]["turn"]["id"] == turn_id)
            if completed["params"]["turn"]["status"] != "completed" or session["model"] != MODEL:
                raise RuntimeError("Native thread or turn did not match its fixture request")
            return thread_id, turn_id, started, utc_now(), notifications
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            reader.join(timeout=2)


def status_through_cli(framework, root, thread_id, turn_id, started, ended, notifications):
    def section(name, data):
        return f"## {name}\n\n```json\n{json.dumps(data)}\n```\n"

    packet = root / "task.md"
    packet.write_text(f"## identity\n- task_id: {TASK}\n" + section("routing", {
        "routes": [], "run_state": "state.md",
    }), encoding="utf-8")
    (root / "state.md").write_text(section("routing observations", {
        "task_id": TASK, "as_of": ended, "dispatches": [],
        "main": {"thread_id": thread_id, "turn_id": turn_id, "platform": "codex_app_server",
                 "invocation_id": turn_id, "requested_model": MODEL, "started_at": started},
    }), encoding="utf-8")
    capture = root / "native.json"
    capture.write_text(json.dumps([
        {"task_id": TASK, "invocation_id": turn_id, "role": "main", "parent_id": None,
         "observed_at": ended, "platform": "codex_app_server",
         "event": notification, "evidence_ref": f"fixture-notification:{index}"}
        for index, notification in enumerate(notifications)
    ]), encoding="utf-8")
    status = json.loads(subprocess.check_output([
        sys.executable, "-B", "-m", "governance_tools.orchestrator_status",
        "--task-packet", str(packet), "--native-events", str(capture),
    ], cwd=framework, text=True, encoding="utf-8", timeout=10))
    return status["main"]


def run(binary, framework):
    with isolated_directory() as root, FixtureServer() as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            repo, profile = root / "work", root / "profile"
            repo.mkdir()
            profile.mkdir()
            endpoint = f"http://127.0.0.1:{server.server_address[1]}"
            env = child_environment(root, profile, endpoint)
            write_config(profile, endpoint)
            subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env, timeout=10)
            version = subprocess.check_output(
                [binary, "--version"], env=env, cwd=repo, text=True, encoding="utf-8",
                stderr=subprocess.DEVNULL, timeout=10,
            ).strip()
            if not re.fullmatch(r"codex-cli [A-Za-z0-9.+-]+", version):
                raise RuntimeError("Selected binary did not return a Codex CLI version")
            thread_id, turn_id, started, ended, events = native_turn(binary, repo, env)
            if server.models != [MODEL]:
                raise RuntimeError(f"Fixture Responses requests: {len(server.models)} (expected one with the fixture model)")
            main = status_through_cli(framework, root, thread_id, turn_id, started, ended, events)
            if main["requested_model"] != MODEL:
                raise RuntimeError("Status lost the declared fixture model")
            if (main["effective_model"], main["effective_effort"], main["native_candidates"]) != (
                "UNKNOWN", "UNKNOWN", [],
            ):
                raise RuntimeError("Status did not preserve UNKNOWN for missing model identity")
            return {
                "client": version, "endpoint": "loopback Responses fixture", "loopback_requests": 1,
                "requests_refused_by_loopback_proxy": server.unexpected_requests,
                "requested_model": MODEL, "turn_status": "completed",
                "thread_id_sha256_prefix": hashlib.sha256(thread_id.encode()).hexdigest()[:12],
                "turn_id_sha256_prefix": hashlib.sha256(turn_id.encode()).hexdigest()[:12],
                "native_notifications": len(events),
                "native_reroute_events": sum(event["method"] == "model/rerouted" for event in events),
                "native_candidates": len(main["native_candidates"]),
                "reported_effective_model": main["effective_model"],
                "reported_effective_effort": main["effective_effort"],
            }
        finally:
            server.shutdown()
            worker.join(timeout=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=os.environ.get("BATCH_A_CODEX_BIN", "codex"))
    parser.add_argument("--codex-sha256", help="Require this SHA-256 for the executable")
    args = parser.parse_args()
    binary = shutil.which(args.codex)
    if not binary or (os.name == "nt" and Path(binary).suffix.lower() != ".exe"):
        parser.error("select a native Codex executable via --codex or BATCH_A_CODEX_BIN")
    binary = Path(binary).resolve()
    with binary.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if args.codex_sha256 is not None and digest != args.codex_sha256.lower():
        parser.error("selected executable does not match --codex-sha256")
    result = run(str(binary), Path.cwd())
    print(json.dumps({**result, "client_sha256": digest}, sort_keys=True))


if __name__ == "__main__":
    main()
