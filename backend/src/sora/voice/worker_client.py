"""Loopback JSON-lines RPC client for the SORA Voice Worker.

Core owns the worker process lifecycle: it picks a free loopback port, passes
a random per-launch bearer token only through the child environment
(``SORA_VOICE_TOKEN``), waits for the worker's ready line, then authenticates
with a ``hello`` frame. Commands are request/response; worker events arrive
interleaved and are dispatched to the callback.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 1_000_000
READY_LINE = re.compile(r"SORA_VOICE_LISTENING\s+host=(\S+)\s+port=(\d+)")

# Commands (Core -> Worker) -- mirror of voice/src/sora_voice/rpc.py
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

EventCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]
DisconnectCallback = Callable[[], Awaitable[None] | None]


class VoiceWorkerError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "retryable": self.retryable}


def _encode(message: dict[str, Any]) -> bytes:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise VoiceWorkerError("RPC_MESSAGE_TOO_LARGE", f"Voice RPC message exceeds {MAX_MESSAGE_BYTES} bytes.")
    return data + b"\n"


def _decode(line: bytes) -> dict[str, Any]:
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise VoiceWorkerError("RPC_INVALID_JSON", f"Invalid JSON from voice worker: {error}") from error
    if not isinstance(message, dict):
        raise VoiceWorkerError("RPC_INVALID_FRAME", "Every voice RPC frame must be a JSON object.")
    return message


def _tokens_match(expected: str, supplied: Any) -> bool:
    return (
        isinstance(supplied, str)
        and bool(supplied)
        and hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))
    )


class VoiceWorkerClient:
    def __init__(
        self,
        token: str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        command: list[str] | None = None,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        request_timeout: float = 20.0,
        ready_timeout: float = 45.0,
        on_event: EventCallback | None = None,
        on_disconnect: DisconnectCallback | None = None,
    ) -> None:
        if not token:
            raise ValueError("A voice worker token is required")
        self.token = token
        self.host = host
        self.port = int(port)
        self.command = list(command) if command else None
        self.cwd = str(cwd) if cwd is not None else None
        self.env = dict(env) if env else None
        self.request_timeout = request_timeout
        self.ready_timeout = ready_timeout
        self.on_event = on_event
        self.on_disconnect = on_disconnect

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._connected = False
        self._closing = False
        self.version: str | None = None
        self.capabilities: dict[str, Any] | None = None
        self.exit_code: int | None = None
        self._stderr_tail: list[str] = []

    @property
    def connected(self) -> bool:
        return self._connected and self._writer is not None and not self._writer.is_closing()

    @property
    def stderr_tail(self) -> str:
        return " | ".join(self._stderr_tail[-14:])

    # -- connection ----------------------------------------------------------

    async def connect(self) -> None:
        if self.connected:
            return
        self._closing = False
        if self.command is not None:
            await self._spawn()
        try:
            await self._handshake()
        except Exception:
            await self._teardown(graceful=False)
            raise
        self._reader_task = asyncio.create_task(self._read_loop(), name="sora-voice-rpc-reader")

    async def _spawn(self) -> None:
        env = dict(os.environ)
        if self.env:
            env.update(self.env)
        env["SORA_VOICE_TOKEN"] = self.token
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.command,  # type: ignore[misc]
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd,
                env=env,
            )
        except OSError as error:
            raise VoiceWorkerError(
                "VOICE_WORKER_UNAVAILABLE",
                f"Could not start the SORA Voice Worker: {error}",
                retryable=True,
            ) from error
        assert self._process.stdout is not None and self._process.stderr is not None
        self._stderr_task = asyncio.create_task(self._drain_stderr(self._process.stderr), name="sora-voice-rpc-stderr")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.ready_timeout
        buffer = b""
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                chunk = await asyncio.wait_for(self._process.stdout.read(4096), timeout=remaining)
            except asyncio.TimeoutError:
                break
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                raw_line, buffer = buffer.split(b"\n", 1)
                line = raw_line.decode("utf-8", errors="replace").strip()
                match = READY_LINE.search(line)
                if match:
                    self.host = match.group(1)
                    self.port = int(match.group(2))
                    self._stdout_task = asyncio.create_task(
                        self._drain_stdout(self._process.stdout), name="sora-voice-rpc-stdout"
                    )
                    return
        code = self._process.returncode
        detail = self.stderr_tail or "no diagnostics"
        raise VoiceWorkerError(
            "VOICE_WORKER_START_FAILED",
            f"The Voice Worker did not report a listening address (exit={code}): {detail}",
            retryable=True,
        )

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        try:
            while True:
                line = await stream.readline()
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    self._stderr_tail.append(text)
                    del self._stderr_tail[:-20]
                    lowered = text.lower()
                    if any(marker in lowered for marker in ("traceback", "error", "exception", "fatal", "abort", "critical")):
                        logger.warning("voice worker stderr: %s", text)
                    else:
                        logger.debug("voice worker stderr: %s", text)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - diagnostics only
            return

    async def _drain_stdout(self, stream: asyncio.StreamReader) -> None:
        try:
            while True:
                line = await stream.readline()
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    logger.debug("voice worker stdout: %s", text)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - diagnostics only
            return

    async def _handshake(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=self.request_timeout
            )
        except (OSError, asyncio.TimeoutError) as error:
            raise VoiceWorkerError(
                "VOICE_WORKER_UNAVAILABLE",
                f"Could not connect to the Voice Worker at {self.host}:{self.port}: {error}",
                retryable=True,
            ) from error
        await self._send(
            {"type": CMD_HELLO, "token": self.token, "protocol": PROTOCOL_VERSION, "client": "sora-core"}
        )
        try:
            line = await asyncio.wait_for(self._reader.readline(), timeout=self.request_timeout)
        except asyncio.TimeoutError as error:
            raise VoiceWorkerError("VOICE_WORKER_TIMEOUT", "Voice Worker did not answer the hello frame.", retryable=True) from error
        if not line:
            raise VoiceWorkerError("VOICE_WORKER_UNAVAILABLE", "Voice Worker closed the connection during handshake.", retryable=True)
        reply = _decode(line.rstrip(b"\r\n"))
        if reply.get("type") == "error":
            error = reply.get("error") or {}
            raise VoiceWorkerError(
                str(error.get("code") or "VOICE_WORKER_REJECTED"),
                str(error.get("message") or "Voice Worker rejected the handshake."),
            )
        if reply.get("type") != "hello.ack":
            raise VoiceWorkerError("VOICE_WORKER_HANDSHAKE", f"Unexpected handshake reply: {reply.get('type')!r}")
        if int(reply.get("protocol", 0)) != PROTOCOL_VERSION:
            raise VoiceWorkerError(
                "RPC_PROTOCOL_MISMATCH",
                f"Voice Worker protocol {reply.get('protocol')} does not match Core protocol {PROTOCOL_VERSION}.",
            )
        self.version = str(reply.get("version") or "")
        self.capabilities = dict(reply.get("capabilities") or {})
        self._connected = True

    # -- messaging -----------------------------------------------------------

    async def _send(self, message: dict[str, Any]) -> None:
        writer = self._writer
        if writer is None or writer.is_closing():
            raise VoiceWorkerError("VOICE_WORKER_UNAVAILABLE", "The Voice Worker is not connected.", retryable=True)
        async with self._write_lock:
            writer.write(_encode(message))
            await writer.drain()

    async def request(self, command: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        if not self.connected:
            raise VoiceWorkerError("VOICE_WORKER_UNAVAILABLE", "The Voice Worker is not connected.", retryable=True)
        self._next_id += 1
        command_id = f"c{self._next_id}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[command_id] = future
        try:
            await self._send({"id": command_id, "type": command, "payload": payload or {}})
        except Exception:
            self._pending.pop(command_id, None)
            raise
        wait = self.request_timeout if timeout is None else timeout
        try:
            return await asyncio.wait_for(future, timeout=wait)
        except asyncio.TimeoutError as error:
            self._pending.pop(command_id, None)
            raise VoiceWorkerError(
                "VOICE_WORKER_TIMEOUT", f"Voice Worker did not answer '{command}' within {wait:.1f}s.", retryable=True
            ) from error

    async def _read_loop(self) -> None:
        reader = self._reader
        disconnected = False
        try:
            while reader is not None:
                line = await reader.readline()
                if not line:
                    break
                try:
                    message = _decode(line.rstrip(b"\r\n"))
                except VoiceWorkerError:
                    logger.warning("ignoring malformed frame from voice worker")
                    continue
                if message.get("type") == "event":
                    await self._dispatch_event(str(message.get("event") or ""), message.get("payload"))
                    continue
                if "id" in message and message.get("id") in self._pending:
                    future = self._pending.pop(str(message["id"]))
                    if future.done():
                        continue
                    if message.get("ok") is True:
                        future.set_result(message.get("result") or {})
                    else:
                        error = message.get("error") or {}
                        future.set_exception(
                            VoiceWorkerError(
                                str(error.get("code") or "VOICE_WORKER_ERROR"),
                                str(error.get("message") or "Voice Worker command failed."),
                                retryable=bool(error.get("retryable")),
                            )
                        )
                    continue
                if message.get("type") == "error":
                    logger.warning("voice worker sent an uncorrelated error: %s", message.get("error"))
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - connection reset etc.
            logger.debug("voice worker read loop ended", exc_info=True)
        finally:
            was_connected = self._connected and not self._closing
            self._connected = False
            self._fail_pending(VoiceWorkerError("VOICE_WORKER_DISCONNECTED", "The Voice Worker connection closed.", retryable=True))
            if was_connected:
                disconnected = True
        if disconnected:
            await self._collect_exit_details()
            await self._notify_disconnect()

    async def _collect_exit_details(self, timeout: float = 2.0) -> None:
        """Capture the worker exit code and let stderr drain after a disconnect.

        The RPC socket can close a moment before the process object reports its
        return code, so wait briefly and record it for crash diagnostics.
        """
        process = self._process
        if process is None:
            return
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return
        self.exit_code = process.returncode
        stderr_task = self._stderr_task
        if stderr_task is not None and not stderr_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(stderr_task), timeout=0.5)
            except asyncio.TimeoutError:
                pass
            except Exception:  # pragma: no cover - diagnostics only
                pass

    async def _dispatch_event(self, event: str, payload: Any) -> None:
        callback = self.on_event
        if callback is None:
            return
        data = payload if isinstance(payload, dict) else {}
        try:
            result = callback(event, data)
            if asyncio.iscoroutine(result):
                # Events are handled concurrently so a slow handler (for example
                # submitting a turn) never blocks command replies.
                task = asyncio.create_task(result, name=f"sora-voice-event-{event}")
                task.add_done_callback(self._log_event_task)
        except Exception:
            logger.exception("voice event handler failed for %s", event)

    def _log_event_task(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("voice event task failed", exc_info=exc)

    async def _notify_disconnect(self) -> None:
        callback = self.on_disconnect
        if callback is None:
            return
        try:
            result = callback()
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.exception("voice disconnect handler failed")

    def _fail_pending(self, error: VoiceWorkerError) -> None:
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(error)

    # -- shutdown ------------------------------------------------------------

    async def _teardown(self, *, graceful: bool) -> None:
        writer, self._writer = self._writer, None
        reader, self._reader = self._reader, None
        self._connected = False
        self._fail_pending(VoiceWorkerError("VOICE_WORKER_DISCONNECTED", "The Voice Worker connection closed.", retryable=True))
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
        for task in (self._reader_task, self._stdout_task, self._stderr_task):
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()
        tasks = [task for task in (self._reader_task, self._stdout_task, self._stderr_task) if task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = self._stdout_task = self._stderr_task = None
        process, self._process = self._process, None
        if process is not None:
            if process.returncode is None and graceful:
                try:
                    await asyncio.wait_for(process.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass
            if process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(process.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()

    async def close(self, *, graceful: bool = True) -> None:
        self._closing = True
        if graceful and self.connected:
            try:
                await self.request(CMD_SHUTDOWN, {}, timeout=2.0)
            except VoiceWorkerError:
                pass
        await self._teardown(graceful=graceful)


__all__ = [
    "PROTOCOL_VERSION",
    "VoiceWorkerClient",
    "VoiceWorkerError",
    "CMD_DEVICES_LIST",
    "CMD_DEVICES_SELECT",
    "CMD_CONFIG_UPDATE",
    "CMD_METRICS_SNAPSHOT",
    "CMD_PING",
    "CMD_PROFILE_ACTIVATE",
    "CMD_PROFILE_VALIDATE",
    "CMD_SESSION_START",
    "CMD_SESSION_STOP",
    "CMD_SHUTDOWN",
    "CMD_SPEAK",
    "CMD_SPEAK_FINISH",
    "CMD_SPEECH_CANCEL",
    "EVT_AUDIO_LEVEL",
    "EVT_DEVICE_ERROR",
    "EVT_INTERRUPTED",
    "EVT_SPEECH_ENDED",
    "EVT_SPEECH_ERROR",
    "EVT_SPEECH_STARTED",
    "EVT_STATE_CHANGED",
    "EVT_TRANSCRIPT_ERROR",
    "EVT_TRANSCRIPT_FINAL",
    "EVT_TRANSCRIPT_PARTIAL",
]
