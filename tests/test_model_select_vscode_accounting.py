"""Offline stock-shaped AHP replay through the public dispatcher and its Node adapter."""

import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import socketserver
import struct
import subprocess
import sys
import threading

import pytest

from governance_tools import model_select_dispatch as dispatch


MAIN = "claude-sonnet-5.5"
FALLBACK = "claude-haiku-5.5"
THIRD_TIER = "fixture-third-tier"
SDK_SESSION = "sdk-sonnet-fixture"
CALLS = [
    {"schemaVersion": 1, "sdkSessionId": SDK_SESSION, "model": MAIN, "apiCallId": "api-first",
     "providerCallId": "provider-first", "inputTokens": 42428, "outputTokens": 76},
    {"schemaVersion": 1, "sdkSessionId": SDK_SESSION, "model": MAIN, "apiCallId": "api-second",
     "providerCallId": "provider-second", "inputTokens": 42516, "outputTokens": 18},
]
HOST_TOKEN = "offline-aha-token"
OFFLINE_REPLY = "Off-line replay completed."


class _AHPReplayHandler(socketserver.StreamRequestHandler):
    """Serve only the WebSocket frames and AHP methods that the adapter sends."""

    def setup(self):
        super().setup()
        self.request.settimeout(10)

    def _read_message(self):
        first, second = self.rfile.read(2)
        size = second & 127
        if size == 126:
            size = struct.unpack("!H", self.rfile.read(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", self.rfile.read(8))[0]
        mask = self.rfile.read(4)
        data = self.rfile.read(size)
        if first & 15 == 8:
            self.wfile.write(b"\x88\x00")
            return None
        assert first & 15 == 1 and second & 128
        return json.loads(bytes(value ^ mask[i % 4] for i, value in enumerate(data)))

    def _send(self, body):
        data = json.dumps({"jsonrpc": "2.0", **body}).encode()
        length = bytes([len(data)]) if len(data) < 126 else b"\x7e" + struct.pack("!H", len(data))
        self.wfile.write(b"\x81" + length + data)

    def handle(self):
        if not self.rfile.readline().startswith(f"GET /?tkn={HOST_TOKEN} ".encode()):
            return
        headers = {}
        for line in iter(self.rfile.readline, b"\r\n"):
            key, value = line.decode("ascii").split(":", 1)
            headers[key.lower()] = value.strip()
        accept = base64.b64encode(hashlib.sha1(
            (headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
        ).digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        chat = "ahp-chat:/offline-chat"
        session = None
        completed = []
        seq = 0
        while (message := self._read_message()) is not None:
            method, params = message["method"], message["params"]
            channel = params["channel"]
            if method == "initialize":
                result = {"protocolVersion": "1.1.0"}
            elif method == "createSession":
                session = channel
                result = {}
            elif method == "subscribe":
                if channel == "ahp-root://":
                    state = {"agents": [{"provider": "copilotcli", "models": [{"id": name} for name in self.server.models]}]}
                elif channel == session:
                    state = {"provider": "copilotcli", "defaultChat": chat, "chats": [{"resource": chat}]}
                else:
                    assert channel == chat
                    state = {"resource": chat, "turns": completed}
                result = {"snapshot": {"resource": channel, "fromSeq": seq, "state": state}}
            elif method == "dispatchAction":
                action = params["action"]
                assert channel == chat and action["type"] == "chat/turnStarted"
                turn_id = action["turnId"]
                model = action["message"]["model"]["id"]
                self.server.sent_turns.append(model)
                notifications, snapshot_usage = self.server.usage_for(model)
                for usage in notifications:
                    seq += 1
                    self._send({"method": "action", "params": {"channel": chat, "serverSeq": seq,
                               "action": {"type": "chat/usage", "turnId": turn_id, "usage": usage}}})
                completed = [{"id": turn_id, "state": "complete", "usage": snapshot_usage,
                              "responseParts": [{"kind": "markdown", "content": OFFLINE_REPLY}]}]
                seq += 1
                self._send({"method": "action", "params": {"channel": chat, "serverSeq": seq,
                           "action": {"type": "chat/turnComplete", "turnId": turn_id}}})
                continue
            else:
                raise AssertionError(method)
            self._send({"id": message["id"], "result": result})


@contextmanager
def offline_ahp(models, usage_for):
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _AHPReplayHandler) as host:
        host.models = models
        host.usage_for = usage_for
        host.sent_turns = []
        thread = threading.Thread(target=host.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"ws://127.0.0.1:{host.server_address[1]}/", host.sent_turns
        finally:
            host.shutdown()
            thread.join(timeout=10)


def ahp_usage(call, *, refresh=False):
    meta = {"vscode.modelCall": call}
    if refresh:
        meta["contextAttribution"] = {"refresh": True}
    return {"model": call["model"], "inputTokens": call["inputTokens"],
            "outputTokens": call["outputTokens"], "_meta": meta}


def write_sdk_ledger(root, workspace, calls, fault=None):
    sid = calls[0]["sdkSessionId"]
    session = root / sid
    session.mkdir(parents=True)
    (session / "workspace.yaml").write_text(f'id: {sid}\nclient_name: "vscode-agent-host"\n', encoding="utf-8")
    events = [{"type": "session.start", "data": {"sessionId": sid, "selectedModel": calls[0]["model"],
                                                "context": {"cwd": str(workspace)}}}]
    for index, call in enumerate(calls, 1):
        sequence = 3 if fault == "sequence_gap" and index == 2 else index
        sdk_session = "wrong-session" if fault == "wrong_native_session" and index == 2 else sid
        api_id = calls[0]["apiCallId"] if fault == "duplicate_native" and index == 2 else call["apiCallId"]
        provider_id = "wrong-provider" if fault == "provider_mismatch" and index == 2 else call["providerCallId"]
        input_tokens = 1 if fault == "token_mismatch" and index == 2 else call["inputTokens"]
        events.extend([
            {"type": "assistant.turn_start", "data": {"turnId": str(index-1)}},
            {"type": "session.usage_record", "data": {"usage": {
                "accounting": {"sourceSessionId": sdk_session, "sequence": sequence, "usageId": api_id},
                "providerCallId": provider_id, "model": call["model"], "inputTokens": input_tokens,
                "outputTokens": call["outputTokens"], "cacheReadTokens": 42424 if index == 2 else 0,
                "reasoningTokens": 0,
            }}},
            {"type": "assistant.turn_end", "data": {"turnId": str(index-1)}},
        ])
    if fault == "missing_first_turn_end":
        del events[3]
    if fault == "reused_turn_id":
        events[4]["data"]["turnId"] = "0"
        events[6]["data"]["turnId"] = "0"
    if fault == "aggregate_large_optional":
        events[2]["data"]["usage"]["cacheReadTokens"] = sys.maxsize
        events[5]["data"]["usage"]["cacheReadTokens"] = 1
    if fault == "missing_terminal":
        events.pop()
    if fault == "wrong_turn_terminal":
        events[-1]["data"]["turnId"] = "0"
    if fault in {"fractional_optional", "overflow_optional", "boolean_optional", "negative_optional",
                 "string_optional", "fractional_cache_write"}:
        field = "cacheWriteTokens" if fault == "fractional_cache_write" else "cacheReadTokens"
        value = {"fractional_optional": 3.5, "overflow_optional": 10**400,
                 "boolean_optional": True, "negative_optional": -1,
                 "string_optional": "3", "fractional_cache_write": 3.5}[fault]
        events[-2]["data"]["usage"][field] = value
    watermarks = {sid: len(calls) + (fault == "wrong_watermark")}
    if fault == "foreign_watermark":
        watermarks["different-session"] = 1
    events.append({"type": "session.shutdown", "data": {
        "usageAccountingWatermarks": watermarks,
        "modelMetrics": {calls[0]["model"]: {"usage": {"inputTokens": 84944, "outputTokens": 94}}},
    }})
    if fault == "shutdown_total_mismatch":
        events[-1]["data"]["modelMetrics"][calls[0]["model"]]["usage"]["inputTokens"] = 85044
    if fault == "shutdown_top_total_mismatch":
        events[-1]["data"]["totalInputTokens"] = 85044
    if fault == "shutdown_usage_total_mismatch":
        events[-1]["data"]["usage"] = {"totalOutputTokens": 95}
    if fault and fault.startswith("shutdown_cache_write_total_mismatch"):
        events[2]["data"]["usage"]["cacheWriteTokens"] = 1
        events[5]["data"]["usage"]["cacheWriteTokens"] = 3
        holder = events[-1]["data"]
        if fault.endswith("_metrics"):
            holder = holder["modelMetrics"][calls[0]["model"]]["usage"]
        field = {"shutdown_cache_write_total_mismatch": "cacheWriteTokens",
                 "shutdown_cache_write_total_mismatch_total": "totalCacheWriteTokens",
                 "shutdown_cache_write_total_mismatch_snake": "cache_write_tokens",
                 "shutdown_cache_write_total_mismatch_metrics": "cacheWriteTokens"}[fault]
        holder[field] = 5
    if fault == "usage_after_shutdown":
        events.append(events[-3])
    if fault == "terminal_after_shutdown":
        events.append(events[-2])
    if fault == "model_event_after_shutdown":
        events.append({"type": "assistant.message", "data": {"responseModel": calls[0]["model"]}})
    (session / "events.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")


@pytest.fixture
def native_node():
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "--version"], text=True).split(".")[0][1:]) < 22:
        pytest.skip("Node 22 or newer is required for the stock WebSocket client")


@pytest.mark.parametrize("fault", [None, "missing_wire_call", "conflicting_duplicate", "mixed_sdk_session",
                                  "wire_provider_reuse", "snapshot_mismatch", "missing_sdk_call",
                                  "sequence_gap", "wrong_native_session", "duplicate_native",
                                  "provider_mismatch", "token_mismatch", "missing_terminal", "wrong_watermark",
                                  "foreign_watermark", "wrong_turn_terminal", "usage_after_shutdown",
                                  "terminal_after_shutdown", "fractional_optional", "overflow_optional",
                                  "boolean_optional", "negative_optional", "string_optional", "fractional_cache_write",
                                  "missing_first_turn_end", "model_event_after_shutdown", "aggregate_large_optional",
                                  "reused_turn_id", "shutdown_total_mismatch", "shutdown_top_total_mismatch",
                                  "shutdown_usage_total_mismatch", "shutdown_cache_write_total_mismatch",
                                  "shutdown_cache_write_total_mismatch_total", "shutdown_cache_write_total_mismatch_snake",
                                  "shutdown_cache_write_total_mismatch_metrics"])
def test_vscode_reconciles_all_calls_in_one_dispatch(native_node, tmp_path, monkeypatch, fault):
    workspace, state = tmp_path / "repo", tmp_path / "sdk"
    workspace.mkdir()
    write_sdk_ledger(state, workspace, CALLS[:1] if fault == "missing_sdk_call" else CALLS, fault)
    if fault and fault.startswith("shutdown_cache_write_total_mismatch"):
        events = [json.loads(line) for line in (state / SDK_SESSION / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        with pytest.raises(ValueError, match="vscode_shutdown_usage_mismatch"):
            dispatch._match_vscode_dispatch_usage(events, SDK_SESSION, CALLS)
    first, second = CALLS
    second_wire = second
    if fault == "mixed_sdk_session":
        second_wire = {**second, "sdkSessionId": "another-sdk-session"}
    if fault == "wire_provider_reuse":
        second_wire = {**second, "providerCallId": first["providerCallId"]}
    notifications = [ahp_usage(first), ahp_usage(first, refresh=True), ahp_usage(second_wire),
                     ahp_usage(second_wire, refresh=True)]
    if fault == "missing_wire_call":
        notifications = notifications[2:]
    if fault == "conflicting_duplicate":
        notifications[1] = ahp_usage({**first, "outputTokens": 77}, refresh=True)
    snapshot_usage = ahp_usage(first if fault == "snapshot_mismatch" else second_wire)

    with offline_ahp((MAIN, FALLBACK), lambda model: (notifications, snapshot_usage)) as (endpoint, sent):
        monkeypatch.setenv("MODEL_SELECT_VSCODE_ENDPOINT", endpoint)
        monkeypatch.setenv("MODEL_SELECT_VSCODE_CONNECTION_TOKEN", HOST_TOKEN)
        monkeypatch.delenv("MODEL_SELECT_VSCODE_GITHUB_TOKEN", raising=False)
        result = dispatch.dispatch_task("Return a concise summary.", platform="vscode", task_kind="summary",
                                       cwd=workspace, copilot_state_root=state,
                                       vscode_profiles={"T1": MAIN, "T2": FALLBACK}, max_escalations=1)
        assert sent == [MAIN]
    assert result["escalation_count"] == 0
    attempt, = result["attempts"]
    if fault is None:
        assert result["status"] == "COMPLETED" and attempt["model_verified"]
        assert attempt["stdout"] == OFFLINE_REPLY
        assert (attempt["usage"]["input_tokens"], attempt["usage"]["output_tokens"]) == (84944, 94)
        assert attempt["usage"]["cache_read_tokens"] == 42424
        assert [row["api_call_id"] for row in attempt["model_evidence"]["model_calls"]] == ["api-first", "api-second"]
    else:
        assert result["status"] == "HOLD" and result["hold_reason"] == "vscode_dispatch_unconfirmed"
        assert not attempt["model_verified"] and attempt["usage"]["input_tokens"] is None


@pytest.mark.parametrize("cap, accept_replacement, expected, sent_models", [
    (0, False, "FAILED", [MAIN]),
    (1, True, "COMPLETED", [MAIN, FALLBACK]),
    (1, False, "FAILED", [MAIN, FALLBACK]),
])
def test_vscode_verified_multi_call_rejection_preserves_framework_cap(
        native_node, tmp_path, monkeypatch, cap, accept_replacement, expected, sent_models):
    workspace, state = tmp_path / "repo", tmp_path / "sdk"
    workspace.mkdir()
    replacement = [{**call, "sdkSessionId": "fallback-sdk-session", "model": FALLBACK} for call in CALLS]
    write_sdk_ledger(state, workspace, CALLS)
    write_sdk_ledger(state, workspace, replacement)

    def fixture_usage(model):
        calls = CALLS if model == MAIN else replacement
        return [ahp_usage(call) for call in calls], ahp_usage(calls[-1])

    def verify_answer(attempt):
        assert attempt["model_verified"] and len(attempt["model_evidence"]["model_calls"]) == 2
        accepted = accept_replacement and attempt["effective_model"] == FALLBACK
        return (True, None) if accepted else (False, "controlled_rejection")

    with offline_ahp((MAIN, FALLBACK, THIRD_TIER), fixture_usage) as (endpoint, sent):
        monkeypatch.setenv("MODEL_SELECT_VSCODE_ENDPOINT", endpoint)
        monkeypatch.setenv("MODEL_SELECT_VSCODE_CONNECTION_TOKEN", HOST_TOKEN)
        monkeypatch.delenv("MODEL_SELECT_VSCODE_GITHUB_TOKEN", raising=False)
        result = dispatch.dispatch_task("Return a concise summary.", platform="vscode", task_kind="summary",
                                       cwd=workspace, copilot_state_root=state,
                                       vscode_profiles={"T1": MAIN, "T2": FALLBACK, "T3": THIRD_TIER}, max_escalations=cap,
                                       acceptance_check=verify_answer)
        assert sent == sent_models
    assert result["status"] == expected and result["escalation_count"] == cap
    assert [row["usage"]["input_tokens"] for row in result["attempts"]] == [84944] * (1 + cap)
