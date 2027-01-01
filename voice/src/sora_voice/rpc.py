"""JSON-lines RPC protocol shared by the Voice Worker server and its clients.

The transport is a loopback TCP connection carrying one JSON object per line.
The first frame must be a ``hello`` carrying the per-launch bearer token; the
worker answers with ``hello.ack`` or closes the connection. After that:

- clients send commands ``{"id": "...", "type": "<command>", "payload": {...}}``
- the worker answers each command with ``{"id": "...", "ok": true, "result": {...}}``
  or ``{"id": "...", "ok": false, "error": {"code", "message", "retryable"}}``
- the worker pushes events ``{"type": "event", "event": "<name>", "payload": {...}}``

All voice messages (``speak``, ``speech.cancel``, ``speech.started`` ...) carry
the turn epoch the Core assigned, so the worker can discard late audio and
Core can discard late events from obsolete epochs.
"""

from __future__ import annotations

import asyncio
import hmac
import json
from typing import Any

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 1_000_000

# Commands (Core -> Worker)
CMD_HELLO = "hello"
CMD_SESSION_START = "session.start"
CMD_SESSION_STOP = "session.stop"
CMD_CAPTURE_FINISH = "capture.finish"
CMD_SPEAK = "speak"
CMD_SPEAK_FINISH = "speak.finish"
CMD_SPEECH_CANCEL = "speech.cancel"
CMD_PROFILE_VALIDATE = "profile.validate"
CMD_PROFILE_ACTIVATE = "profile.activate"
CMD_DEVICES_LIST = "devices.list"
CMD_DEVICES_SELECT = "devices.select"
CMD_CONFIG_UPDATE = "config.update"
CMD_METRICS_SNAPSHOT = "metrics.snapshot"
CMD_PING = "ping"
CMD_SHUTDOWN = "shutdown"

# Events (Worker -> Core)
EVT_STATE_CHANGED = "state.changed"
EVT_TRANSCRIPT_PARTIAL = "transcript.partial"
EVT_TRANSCRIPT_FINAL = "transcript.final"
EVT_TRANSCRIPT_ERROR = "transcript.error"
EVT_SPEECH_STARTED = "speech.started"
EVT_SPEECH_ENDED = "speech.ended"
EVT_AUDIO_LEVEL = "audio.level"
EVT_INTERRUPTED = "interrupted"
EVT_SPEECH_ERROR = "speech.error"
EVT_DEVICE_ERROR = "device.error"

COMMANDS = frozenset(
    {
        CMD_SESSION_START,
        CMD_SESSION_STOP,
        CMD_CAPTURE_FINISH,
        CMD_SPEAK,
        CMD_SPEAK_FINISH,
        CMD_SPEECH_CANCEL,
        CMD_PROFILE_ACTIVATE,
        CMD_DEVICES_LIST,
        CMD_DEVICES_SELECT,
        CMD_CONFIG_UPDATE,
        CMD_METRICS_SNAPSHOT,
        CMD_PING,
        CMD_SHUTDOWN,
    }
)


class RpcError(Exception):
    """A protocol or command error that can be sent back over the wire."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = bool(retryable)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "retryable": self.retryable}


def encode_message(message: dict[str, Any]) -> bytes:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise RpcError("RPC_MESSAGE_TOO_LARGE", f"Message exceeds {MAX_MESSAGE_BYTES} bytes.")
    return data + b"\n"


def decode_message(line: bytes) -> dict[str, Any]:
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RpcError("RPC_INVALID_JSON", f"Malformed JSON frame: {error}") from error
    if not isinstance(message, dict):
        raise RpcError("RPC_INVALID_FRAME", "Every RPC frame must be a JSON object.")
    return message


async def read_message(reader: asyncio.StreamReader, *, timeout: float | None = None) -> dict[str, Any] | None:
    """Read one frame. Returns ``None`` on clean end-of-stream."""

    try:
        if timeout is None:
            line = await reader.readline()
        else:
            line = await asyncio.wait_for(reader.readline(), timeout=timeout)
    except asyncio.TimeoutError as error:
        raise RpcError("RPC_TIMEOUT", "Timed out waiting for a worker message.", retryable=True) from error
    except ValueError as error:  # asyncio LimitOverrunError / separator issues
        raise RpcError("RPC_FRAME_TOO_LARGE", f"RPC frame too large: {error}") from error
    if not line:
        return None
    return decode_message(line.rstrip(b"\r\n"))


async def write_message(writer: asyncio.StreamWriter, message: dict[str, Any]) -> None:
    writer.write(encode_message(message))
    await writer.drain()


def tokens_match(expected: str, supplied: Any) -> bool:
    if not isinstance(supplied, str) or not supplied or not expected:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))


def command_reply(command_id: Any, result: Any) -> dict[str, Any]:
    return {"id": command_id, "ok": True, "result": result}


def error_reply(command_id: Any, error: RpcError) -> dict[str, Any]:
    return {"id": command_id, "ok": False, "error": error.to_dict()}


def event_message(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"type": "event", "event": event, "payload": payload}


def hello_ack(worker_version: str, capabilities: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "hello.ack",
        "protocol": PROTOCOL_VERSION,
        "worker": "sora-voice",
        "version": worker_version,
        "capabilities": capabilities,
    }
