"""A tiny scripted HTTP server that speaks the subset of Ollama used by SORA tests.

It is test infrastructure only. Production code always talks to Ollama.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def json_action(content: dict[str, Any]) -> dict[str, Any]:
    return {"type": "json", "content": content}


def raw_action(content: str) -> dict[str, Any]:
    return {"type": "raw", "content": content}


def stream_action(*chunks: str) -> dict[str, Any]:
    return {"type": "stream", "chunks": list(chunks)}


def error_action(message: str = "upstream failure", status: int = 500) -> dict[str, Any]:
    return {"type": "error", "status": status, "message": message}


def stream_error_action(chunks: list[str], error: str = "stream interrupted") -> dict[str, Any]:
    return {"type": "stream_error", "chunks": chunks, "error": error}


class FakeOllama:
    def __init__(self, model: str = "qwen3.5:4b") -> None:
        self.model = model
        self.script: deque[dict[str, Any]] = deque()
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def start(self) -> "FakeOllama":
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/version":
                    self._send_json({"version": "0.0.0-fake"})
                    return
                if self.path == "/api/tags":
                    self._send_json({"models": [{"name": fake.model}]})
                    return
                self._send_json({"error": "not found"}, status=404)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/api/chat":
                    self._send_json({"error": "not found"}, status=404)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                with fake._lock:
                    fake.requests.append({"path": self.path, "payload": payload})
                    action = fake.script.popleft() if fake.script else None

                if action is None:
                    self._send_json({"error": "FakeOllama script is empty"}, status=500)
                    return
                if action.get("delay"):
                    time.sleep(float(action["delay"]))
                kind = action.get("type")
                if kind == "error":
                    self._send_json(
                        {"error": action.get("message", "upstream failure")},
                        status=int(action.get("status", 500)),
                    )
                    return

                if payload.get("stream") is True:
                    if kind not in ("stream", "stream_error"):
                        self._send_json({"error": f"stream requested but script was {kind}"}, status=500)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for chunk in action.get("chunks", []):
                        line = {"message": {"role": "assistant", "content": chunk}, "done": False}
                        self.wfile.write((json.dumps(line) + "\n").encode("utf-8"))
                        self.wfile.flush()
                    if kind == "stream_error":
                        self.wfile.write(
                            (json.dumps({"error": action.get("error", "stream interrupted")}) + "\n").encode(
                                "utf-8"
                            )
                        )
                        self.wfile.flush()
                    else:
                        done = {"message": {"role": "assistant", "content": ""}, "done": True}
                        self.wfile.write((json.dumps(done) + "\n").encode("utf-8"))
                        self.wfile.flush()
                    self.close_connection = True
                    return

                if kind == "json":
                    content = json.dumps(action["content"])
                elif kind == "raw":
                    content = action["content"]
                else:
                    self._send_json({"error": f"non-stream requested but script was {kind}"}, status=500)
                    return
                self._send_json(
                    {
                        "model": fake.model,
                        "message": {"role": "assistant", "content": content},
                        "done": True,
                    }
                )

            def handle_one_request(self) -> None:
                try:
                    super().handle_one_request()
                except (ConnectionError, BrokenPipeError):
                    self.close_connection = True

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._httpd.fake = fake  # type: ignore[attr-defined]
        host, port = self._httpd.server_address
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def queue(self, *actions: dict[str, Any]) -> "FakeOllama":
        with self._lock:
            self.script.extend(actions)
        return self

    def clear(self) -> None:
        with self._lock:
            self.script.clear()
            self.requests.clear()
