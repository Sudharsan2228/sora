from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from sora.voice.worker_client import PROTOCOL_VERSION, VoiceWorkerClient, VoiceWorkerError

TOKEN = "test-launch-token"


class FakeWorkerServer:
    def __init__(
        self,
        *,
        reject: str | None = None,
        protocol: int = PROTOCOL_VERSION,
        hello_delay: float = 0.0,
        reply_delay: float = 0.0,
    ) -> None:
        self.reject = reject
        self.protocol = protocol
        self.hello_delay = hello_delay
        self.reply_delay = reply_delay
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.hello: dict[str, Any] | None = None
        self.commands: list[dict[str, Any]] = []
        self._writers: set[asyncio.StreamWriter] = set()

    async def __aenter__(self) -> "FakeWorkerServer":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self.server.sockets[0].getsockname()[1])
        return self

    async def __aexit__(self, *exc: object) -> None:
        for writer in list(self._writers):
            writer.close()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            line = await reader.readline()
            if not line:
                return
            hello = json.loads(line)
            self.hello = hello
            if self.hello_delay:
                await asyncio.sleep(self.hello_delay)
            if self.reject is not None:
                frame = {"type": "error", "error": {"code": self.reject, "message": "rejected"}}
                writer.write((json.dumps(frame) + "\n").encode())
                await writer.drain()
                return
            if hello.get("token") != TOKEN:
                frame = {"type": "error", "error": {"code": "RPC_UNAUTHORIZED", "message": "bad token"}}
                writer.write((json.dumps(frame) + "\n").encode())
                await writer.drain()
                return
            ack = {
                "type": "hello.ack",
                "protocol": self.protocol,
                "worker": "sora-voice",
                "version": "9.9.9-test",
                "capabilities": {"streaming_tts": True, "push_to_talk": True},
            }
            writer.write((json.dumps(ack) + "\n").encode())
            await writer.drain()

            while True:
                line = await reader.readline()
                if not line:
                    return
                message = json.loads(line)
                self.commands.append(message)
                command = message.get("type")
                if command == "hang":
                    continue
                if command == "drop":
                    return
                if self.reply_delay:
                    await asyncio.sleep(self.reply_delay)
                if command == "ping":
                    event = {"type": "event", "event": "state.changed", "payload": {"state": "listening"}}
                    writer.write((json.dumps(event) + "\n").encode())
                    reply = {"id": message["id"], "ok": True, "result": {"ok": True, "state": "listening"}}
                elif command == "fail":
                    reply = {
                        "id": message["id"],
                        "ok": False,
                        "error": {"code": "VOICE_TEST_ERROR", "message": "synthetic failure", "retryable": True},
                    }
                elif command == "shutdown":
                    reply = {"id": message["id"], "ok": True, "result": {"shutdown": True}}
                    writer.write((json.dumps(reply) + "\n").encode())
                    await writer.drain()
                    return
                else:
                    reply = {"id": message["id"], "ok": True, "result": {"echo": message.get("payload")}}
                writer.write((json.dumps(reply) + "\n").encode())
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            return
        finally:
            self._writers.discard(writer)
            writer.close()


async def test_handshake_requests_events_errors_and_timeout() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    async with FakeWorkerServer() as server:
        client = VoiceWorkerClient(
            TOKEN,
            host="127.0.0.1",
            port=server.port,
            request_timeout=0.3,
            on_event=lambda event, payload: events.append((event, payload)),
        )
        await client.connect()
        assert client.connected is True
        assert server.hello is not None
        assert server.hello["type"] == "hello"
        assert server.hello["protocol"] == PROTOCOL_VERSION
        assert server.hello["client"] == "sora-core"
        assert client.version == "9.9.9-test"
        assert client.capabilities == {"streaming_tts": True, "push_to_talk": True}

        pong = await client.request("ping")
        assert pong == {"ok": True, "state": "listening"}
        assert events == [("state.changed", {"state": "listening"})]

        echoed = await client.request("custom", {"value": 7})
        assert echoed == {"echo": {"value": 7}}
        assert server.commands[-1] == {"id": "c2", "type": "custom", "payload": {"value": 7}}

        with pytest.raises(VoiceWorkerError) as failed:
            await client.request("fail")
        assert failed.value.code == "VOICE_TEST_ERROR"
        assert failed.value.message == "synthetic failure"
        assert failed.value.retryable is True

        with pytest.raises(VoiceWorkerError) as timed_out:
            await client.request("hang", timeout=0.05)
        assert timed_out.value.code == "VOICE_WORKER_TIMEOUT"
        assert timed_out.value.retryable is True

        # The client stays usable after a failed or timed-out command.
        assert (await client.request("ping"))["ok"] is True

        await client.close(graceful=True)
        assert client.connected is False
        assert server.commands[-1]["type"] == "shutdown"


async def test_handshake_rejections_and_protocol_mismatch() -> None:
    async with FakeWorkerServer(reject="RPC_TOKEN_INVALID") as server:
        client = VoiceWorkerClient(TOKEN, host="127.0.0.1", port=server.port)
        with pytest.raises(VoiceWorkerError) as rejected:
            await client.connect()
        assert rejected.value.code == "RPC_TOKEN_INVALID"
        assert client.connected is False
        await client.close()

    async with FakeWorkerServer(protocol=99) as server:
        client = VoiceWorkerClient(TOKEN, host="127.0.0.1", port=server.port)
        with pytest.raises(VoiceWorkerError) as mismatch:
            await client.connect()
        assert mismatch.value.code == "RPC_PROTOCOL_MISMATCH"
        assert client.connected is False
        await client.close()

    # Nothing listening on this port: unavailable, retryable, no hang.
    async with FakeWorkerServer() as probe:
        unused_port = probe.port
    client = VoiceWorkerClient(TOKEN, host="127.0.0.1", port=unused_port, request_timeout=0.2)
    with pytest.raises(VoiceWorkerError) as unavailable:
        await client.connect()
    assert unavailable.value.code == "VOICE_WORKER_UNAVAILABLE"
    assert unavailable.value.retryable is True
    await client.close()


async def test_disconnect_fails_pending_requests_and_notifies_once() -> None:
    disconnected = asyncio.Event()
    calls = 0

    async def on_disconnect() -> None:
        nonlocal calls
        calls += 1
        disconnected.set()

    async with FakeWorkerServer() as server:
        client = VoiceWorkerClient(
            TOKEN,
            host="127.0.0.1",
            port=server.port,
            request_timeout=2.0,
            on_disconnect=on_disconnect,
        )
        await client.connect()
        task = asyncio.create_task(client.request("drop"))
        await asyncio.wait_for(disconnected.wait(), timeout=2.0)
        with pytest.raises(VoiceWorkerError) as dropped:
            await task
        assert dropped.value.code == "VOICE_WORKER_DISCONNECTED"
        assert dropped.value.retryable is True
        assert calls == 1
        assert client.connected is False
        with pytest.raises(VoiceWorkerError) as offline:
            await client.request("ping")
        assert offline.value.code == "VOICE_WORKER_UNAVAILABLE"
        await client.close()


SPAWN_WORKER_SCRIPT = r"""
import asyncio, json, os, sys

TOKEN = os.environ.get("SORA_VOICE_TOKEN", "")

async def handle(reader, writer):
    line = await reader.readline()
    hello = json.loads(line)
    if hello.get("token") != TOKEN or not TOKEN:
        writer.write(b'{"type":"error","error":{"code":"RPC_UNAUTHORIZED","message":"bad token"}}\n')
        await writer.drain()
        writer.close()
        return
    writer.write((json.dumps({
        "type": "hello.ack", "protocol": 1, "version": "spawn-test",
        "capabilities": {"push_to_talk": True},
    }) + "\n").encode())
    await writer.drain()
    while True:
        line = await reader.readline()
        if not line:
            return
        message = json.loads(line)
        command = message.get("type")
        if command == "shutdown":
            writer.write((json.dumps({"id": message["id"], "ok": True, "result": {"shutdown": True}}) + "\n").encode())
            await writer.drain()
            writer.close()
            return
        writer.write((json.dumps({"id": message["id"], "ok": True, "result": {"command": command}}) + "\n").encode())
        await writer.drain()

async def main():
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    print(f"SORA_VOICE_LISTENING host=127.0.0.1 port={port}", flush=True)
    async with server:
        await server.serve_forever()

asyncio.run(main())
"""


CRASHING_WORKER_SCRIPT = r"""
import asyncio, json, os, sys

TOKEN = os.environ.get("SORA_VOICE_TOKEN", "")

async def handle(reader, writer):
    line = await reader.readline()
    hello = json.loads(line)
    writer.write((json.dumps({
        "type": "hello.ack", "protocol": 1, "version": "crash-test",
        "capabilities": {},
    }) + "\n").encode())
    await writer.drain()
    line = await reader.readline()
    if line:
        print("worker stderr: simulated fatal native abort", file=sys.stderr, flush=True)
        sys.stderr.flush()
        os._exit(3)

async def main():
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    print(f"SORA_VOICE_LISTENING host=127.0.0.1 port={port}", flush=True)
    async with server:
        await server.serve_forever()

asyncio.run(main())
"""


async def test_worker_crash_captures_exit_code_and_stderr_tail(tmp_path: Path) -> None:
    script = tmp_path / "crashing_worker.py"
    script.write_text(CRASHING_WORKER_SCRIPT, encoding="utf-8")
    disconnected = asyncio.Event()
    seen: list[tuple[int | None, str]] = []

    async def on_disconnect() -> None:
        seen.append((client.exit_code, client.stderr_tail))
        disconnected.set()

    client = VoiceWorkerClient(
        TOKEN,
        command=[sys.executable, "-u", str(script)],
        cwd=tmp_path,
        env={"PYTHONUNBUFFERED": "1"},
        ready_timeout=15.0,
        request_timeout=5.0,
        on_disconnect=on_disconnect,
    )
    await client.connect()
    try:
        assert client.connected is True
        with pytest.raises(VoiceWorkerError) as crashed:
            await client.request("ping")
        assert crashed.value.code == "VOICE_WORKER_DISCONNECTED"
        await asyncio.wait_for(disconnected.wait(), timeout=3.0)
        assert seen == [(3, "worker stderr: simulated fatal native abort")]
        assert client.connected is False
    finally:
        await client.close(graceful=False)


async def test_client_spawns_worker_and_passes_token_only_through_environment(tmp_path: Path) -> None:
    script = tmp_path / "spawn_worker.py"
    script.write_text(SPAWN_WORKER_SCRIPT, encoding="utf-8")
    client = VoiceWorkerClient(
        TOKEN,
        command=[sys.executable, "-u", str(script)],
        cwd=tmp_path,
        env={"PYTHONUNBUFFERED": "1"},
        ready_timeout=15.0,
        request_timeout=5.0,
    )
    await client.connect()
    try:
        assert client.connected is True
        assert client.version == "spawn-test"
        assert client.capabilities == {"push_to_talk": True}
        result = await client.request("ping")
        assert result == {"command": "ping"}
    finally:
        await client.close(graceful=True)
    assert client.connected is False
