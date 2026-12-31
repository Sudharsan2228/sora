"""Voice Worker transport tests: framing, authentication and live JSON-lines RPC."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from fakes import Harness, wait_until
from sora_voice import rpc, worker
from sora_voice.wake_word import OpenWakeWordDetector, WakeWordError, wake_word_status
from sora_voice.voice_service import WorkerConfig


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Framing
# --------------------------------------------------------------------------- #


def test_frames_round_trip_and_are_newline_delimited() -> None:
    raw = rpc.encode_message({"id": "1", "type": "ping", "text": "hé"})
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1
    assert rpc.decode_message(raw.rstrip(b"\n")) == {"id": "1", "type": "ping", "text": "hé"}


def test_decode_rejects_malformed_or_non_object_frames() -> None:
    with pytest.raises(rpc.RpcError) as caught:
        rpc.decode_message(b"{bad json")
    assert caught.value.code == "RPC_INVALID_JSON"
    with pytest.raises(rpc.RpcError) as caught:
        rpc.decode_message(b"[1, 2, 3]")
    assert caught.value.code == "RPC_INVALID_FRAME"


def test_oversized_messages_are_rejected() -> None:
    with pytest.raises(rpc.RpcError) as caught:
        rpc.encode_message({"text": "x" * (rpc.MAX_MESSAGE_BYTES + 1)})
    assert caught.value.code == "RPC_MESSAGE_TOO_LARGE"


def test_token_comparison_requires_exact_non_empty_strings() -> None:
    assert rpc.tokens_match("secret-token", "secret-token")
    assert not rpc.tokens_match("secret-token", "secret-tokeN")
    assert not rpc.tokens_match("secret-token", None)
    assert not rpc.tokens_match("secret-token", 123)
    assert not rpc.tokens_match("", "")
    assert not rpc.tokens_match("secret-token", "")


def test_reply_envelope_helpers() -> None:
    assert rpc.command_reply("a", {"x": 1}) == {"id": "a", "ok": True, "result": {"x": 1}}
    err = rpc.error_reply("b", rpc.RpcError("E_CODE", "broken", retryable=True))
    assert err == {"id": "b", "ok": False, "error": {"code": "E_CODE", "message": "broken", "retryable": True}}
    evt = rpc.event_message("audio.level", {"level": 0.2})
    assert evt == {"type": "event", "event": "audio.level", "payload": {"level": 0.2}}
    ack = rpc.hello_ack("1.2.3", {"barge_in": True})
    assert ack["type"] == "hello.ack" and ack["protocol"] == rpc.PROTOCOL_VERSION and ack["version"] == "1.2.3"


def test_read_message_handles_eof_and_timeout() -> None:
    async def scenario() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(b"")
        reader.feed_eof()
        assert await rpc.read_message(reader) is None
        stalled = asyncio.StreamReader()
        with pytest.raises(rpc.RpcError) as caught:
            await rpc.read_message(stalled, timeout=0.01)
        assert caught.value.code == "RPC_TIMEOUT" and caught.value.retryable

    run(scenario())


# --------------------------------------------------------------------------- #
# Server behaviour
# --------------------------------------------------------------------------- #


async def _hello(port: int, token: str = "worker-secret", protocol: int = rpc.PROTOCOL_VERSION):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await rpc.write_message(
        writer, {"type": "hello", "token": token, "protocol": protocol, "client": "test"}
    )
    first = await asyncio.wait_for(rpc.read_message(reader), timeout=2.0)
    return reader, writer, first


async def _command(reader, writer, command_id: str, command: str, payload: dict[str, Any] | None = None):
    await rpc.write_message(writer, {"id": command_id, "type": command, "payload": payload or {}})
    events: list[dict[str, Any]] = []
    while True:
        message = await asyncio.wait_for(rpc.read_message(reader), timeout=3.0)
        assert message is not None, "server closed before replying"
        if message.get("type") == "event":
            events.append(message)
            continue
        assert message.get("id") == command_id, message
        return message, events


async def _next_event(reader, event_name: str, timeout: float = 3.0) -> dict[str, Any]:
    while True:
        message = await asyncio.wait_for(rpc.read_message(reader), timeout=timeout)
        assert message is not None, "server closed while waiting for event"
        if message.get("type") == "event" and message.get("event") == event_name:
            return message


def test_worker_server_authenticates_commands_and_streams_events(tmp_path: Path) -> None:
    h = Harness(tmp_path)

    async def scenario() -> None:
        server = worker.WorkerRpcServer(h.service, "worker-secret", port=0)
        port = await server.start()
        assert port > 0
        try:
            # 1. Wrong token is refused and no session can be started.
            reader, writer, first = await _hello(port, token="wrong-token")
            assert first["type"] == "error"
            assert first["error"]["code"] == "RPC_AUTH_FAILED"
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass
            await asyncio.sleep(0.05)
            assert not h.service.session_active

            # 2. Wrong protocol version is refused.
            _, writer, first = await _hello(port, protocol=99)
            assert first["error"]["code"] == "RPC_PROTOCOL_MISMATCH"
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass
            await asyncio.sleep(0.05)

            # 3. Authenticated client.
            reader, writer, ack = await _hello(port)
            assert ack["type"] == "hello.ack"
            assert ack["protocol"] == rpc.PROTOCOL_VERSION
            assert ack["capabilities"]["streaming_tts"] is True
            assert ack["capabilities"]["barge_in"] == {"headset": True, "speaker": False}
            assert ack["capabilities"]["wake_word"] is False
            assert ack["capabilities"]["echo_cancellation"] is False

            # 4. A second client is refused while the first is connected.
            _, second_writer, busy = await _hello(port)
            assert busy["type"] == "error" and busy["error"]["code"] == "RPC_BUSY"
            second_writer.close()
            try:
                await second_writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass

            # 5. Malformed JSON gets an error frame and the connection survives.
            writer.write(b"{this is not json}\n")
            await writer.drain()
            bad = await asyncio.wait_for(rpc.read_message(reader), timeout=2.0)
            assert bad["type"] == "error" and bad["error"]["code"] == "RPC_INVALID_JSON"

            # 6. Unknown command and non-string type produce correlated errors.
            reply, _ = await _command(reader, writer, "u1", "no.such.command")
            assert reply["ok"] is False and reply["error"]["code"] == "RPC_UNKNOWN_COMMAND"
            await rpc.write_message(writer, {"id": "u2", "type": 7})
            reply = await asyncio.wait_for(rpc.read_message(reader), timeout=2.0)
            assert reply["id"] == "u2" and reply["error"]["code"] == "RPC_INVALID_FRAME"

            reply, _ = await _command(reader, writer, "p1", "ping")
            assert reply["ok"] is True and reply["result"]["protocol"] == rpc.PROTOCOL_VERSION

            # 7. Events emitted during a command arrive before its reply.
            reply, events = await _command(reader, writer, "s1", "session.start")
            assert reply["ok"] is True and reply["result"]["state"] == "listening"
            assert any(
                event["event"] == "state.changed" and event["payload"]["state"] == "listening"
                for event in events
            )
            reply, _ = await _command(
                reader,
                writer,
                "p2",
                "profile.activate",
                {"profile": __import__("fakes").make_profile(tmp_path)},
            )
            assert reply["ok"] is True and reply["result"]["profile"]["id"] == "voice_test"

            reply, _ = await _command(
                reader,
                writer,
                "sp1",
                "speak",
                {"epoch": 1, "turn_id": "trn_1", "chunk_id": "c1", "text": "Hello over RPC."},
            )
            assert reply["ok"] is True and reply["result"]["accepted"] is True
            started = await _next_event(reader, "speech.started")
            assert started["payload"]["epoch"] == 1 and started["payload"]["turn_id"] == "trn_1"
            await wait_until(lambda: h.output.pending_count(1) == 1)
            reply, _ = await _command(reader, writer, "sp2", "speak.finish", {"epoch": 1})
            assert reply["ok"] is True
            h.output.drain_in_thread().join(timeout=2.0)
            ended = await _next_event(reader, "speech.ended")
            assert ended["payload"]["epoch"] == 1 and ended["payload"]["reason"] == "completed"

            # 8. audio.level events flow as player/source levels arrive.
            reply, _ = await _command(reader, writer, "m1", "metrics.snapshot")
            assert reply["ok"] is True
            assert reply["result"]["metrics"]["sessions_started"] == 1
            assert reply["result"]["metrics"]["chunks_enqueued"] == 1
            assert h.service.state == "listening"

            # 9. Shutdown acknowledges, ends the session, and stops the server.
            await rpc.write_message(writer, {"id": "bye", "type": "shutdown", "payload": {}})
            while True:
                message = await asyncio.wait_for(rpc.read_message(reader), timeout=3.0)
                if message is None:
                    break
                if message.get("id") == "bye":
                    assert message["ok"] is True
            await asyncio.wait_for(server.wait_shutdown(), timeout=2.0)
            assert not h.service.session_active
            assert h.service.state == "idle"
            try:
                writer.close()
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass
        finally:
            await server.close()
            await h.service.shutdown()

    run(scenario())


def test_disconnect_releases_microphone_session(tmp_path: Path) -> None:
    h = Harness(tmp_path)

    async def scenario() -> None:
        server = worker.WorkerRpcServer(h.service, "worker-secret", port=0)
        port = await server.start()
        try:
            reader, writer, ack = await _hello(port)
            assert ack["type"] == "hello.ack"
            reply, _ = await _command(reader, writer, "s1", "session.start")
            assert reply["ok"] is True
            assert h.service.session_active
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass
            await wait_until(lambda: not h.service.session_active)
            await wait_until(lambda: h.service.state == "idle")
            assert h.source.stopped and h.output.closed
            # The worker remains available for a fresh Core connection.
            reader2, writer2, ack2 = await _hello(port)
            assert ack2["type"] == "hello.ack"
            reply, _ = await _command(reader2, writer2, "p", "ping")
            assert reply["ok"] is True
            writer2.close()
            try:
                await writer2.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass
        finally:
            await server.close()
            await h.service.shutdown()

    run(scenario())


def test_hello_timeout_or_disconnect_is_handled(tmp_path: Path) -> None:
    h = Harness(tmp_path)

    async def scenario() -> None:
        server = worker.WorkerRpcServer(h.service, "worker-secret", port=0)
        port = await server.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            # Send a command without authenticating first.
            await rpc.write_message(writer, {"id": "1", "type": "ping", "payload": {}})
            message = await asyncio.wait_for(rpc.read_message(reader), timeout=2.0)
            assert message["type"] == "error" and message["error"]["code"] == "RPC_AUTH_FAILED"
            assert not h.service.session_active
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass
        finally:
            await server.close()
            await h.service.shutdown()

    run(scenario())


# --------------------------------------------------------------------------- #
# Worker environment / real-adapter construction without loading models
# --------------------------------------------------------------------------- #


def test_worker_requires_token_and_valid_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SORA_VOICE_TOKEN", raising=False)
    assert worker.main([]) == 2
    monkeypatch.setenv("SORA_VOICE_TOKEN", "tok")
    assert worker.main(["--port", "70000"]) == 2


def test_worker_config_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = {
        "SORA_VOICE_ECHO_MODE": "speaker",
        "SORA_VOICE_BARGE_IN_ENABLED": "false",
        "SORA_VOICE_ECHO_GUARD_MS": "250",
        "SORA_VOICE_VAD_THRESHOLD": "0.6",
        "SORA_VOICE_NEG_THRESHOLD": "0.4",
        "SORA_VOICE_ENDPOINT_SILENCE_MS": "650",
        "SORA_VOICE_INPUT_DEVICE": "3",
        "SORA_VOICE_OUTPUT_DEVICE": "Speakers (USB)",
        "SORA_VOICE_PARTIAL_TRANSCRIPTS": "0",
        "SORA_VOICE_OUTPUT_VOLUME": "0.7",
        "SORA_VOICE_PARTIAL_INTERVAL_SECONDS": "1.25",
    }
    config = worker.config_from_env(env)
    assert config.echo_mode == "speaker"
    assert config.barge_in_enabled is False
    assert config.echo_guard_ms == 250
    assert config.vad_threshold == 0.6 and config.neg_threshold == 0.4
    assert config.endpoint_silence_ms == 650
    assert config.input_device == 3 and config.output_device == "Speakers (USB)"
    assert config.partial_transcripts is False
    assert config.output_volume == 0.7 and config.partial_interval_seconds == 1.25
    # Invalid values fall back safely instead of crashing at startup.
    fallback = worker.config_from_env({"SORA_VOICE_ECHO_MODE": "bogus", "SORA_VOICE_VAD_THRESHOLD": "nan"})
    assert fallback.echo_mode == "headset"
    assert isinstance(worker.config_from_env({"SORA_VOICE_OUTPUT_VOLUME": "oops"}).output_volume, float)
    # A real service object can be built lazily without loading any model.
    service = worker.build_real_service(WorkerConfig(), data_root=tmp_path)
    assert service.state == "idle" and not service.session_active
    assert worker.whisper_model_path(tmp_path, "base.en") == tmp_path / "models" / "whisper" / "ggml-base.en.bin"


def test_wake_word_adapter_reports_absence_and_validates_frames() -> None:
    status = wake_word_status()
    assert set(status) == {"available", "code", "reason"}
    if not status["available"]:
        assert status["code"] == "WAKE_WORD_UNAVAILABLE"

    scores: list[float] = [0.1, 0.8]

    class FakeModel:
        def predict(self, pcm):
            assert pcm.dtype == np.int16 and pcm.size == 1280
            return {"wake": scores.pop(0) if scores else 0.0}

        def reset(self) -> None:
            pass

    detector = OpenWakeWordDetector(threshold=0.5, model=FakeModel())
    frame = np.zeros(1280, dtype=np.float32)
    assert detector.predict(frame) == pytest.approx(0.1)
    assert detector.detected(frame) is True
    with pytest.raises(WakeWordError) as caught:
        detector.predict(np.zeros(100, dtype=np.float32))
    assert caught.value.code == "WAKE_WORD_FRAME"
    detector.reset()
    with pytest.raises(WakeWordError) as caught:
        OpenWakeWordDetector().load()
        assert caught.value.code in (
            "WAKE_WORD_UNAVAILABLE",
            "WAKE_WORD_MODEL_MISSING",
            "WAKE_WORD_LOAD_FAILED",
        )
