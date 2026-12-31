"""Phase 1 real-model gate.

Runs SORA Core against the real local Ollama runtime and model, without any
test doubles, and verifies the Phase 1 exit gate:

  1. /health reports Ollama reachable and the configured model installed;
  2. a conversational message is routed to `converse` and answered;
  3. a task request is routed to `task` and answered honestly (no execution);
  4. history persists across a core restart.

Usage (from the repository root):
    backend\\.venv\\Scripts\\python.exe scripts\\real-model-gate.py
    backend\\.venv\\Scripts\\python.exe scripts\\real-model-gate.py --dev

Exit codes: 0 pass, 2 dependency unavailable, 1 failure.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXE = ROOT / "desktop" / "src-tauri" / "resources" / "backend" / "sora-core.exe"
DEV_PYTHON = ROOT / "backend" / ".venv" / "Scripts" / "python.exe"
TOKEN = "gate-" + uuid.uuid4().hex


def request_json(base: str, method: str, path: str, body: dict | None = None, timeout: float = 30.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def start_core(use_dev: bool, port: int, data_dir: Path) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k not in ("SORA_OLLAMA_BASE_URL", "SORA_API_BASE")}
    env.update(
        {
            "SORA_API_TOKEN": TOKEN,
            "SORA_HOST": "127.0.0.1",
            "SORA_PORT": str(port),
            "SORA_DATA_DIR": str(data_dir),
        }
    )
    if use_dev:
        if not DEV_PYTHON.is_file():
            raise SystemExit(f"dev python not found: {DEV_PYTHON}")
        command = [str(DEV_PYTHON), "-m", "sora"]
        cwd = str(ROOT / "backend")
    else:
        exe = DEFAULT_EXE
        if not exe.is_file():
            raise SystemExit(f"frozen core not found: {exe}. Run scripts\\build-core.ps1 first.")
        command = [str(exe)]
        cwd = str(exe.parent)
    creation = 0x08000000 if os.name == "nt" else 0
    return subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation,
    )


def stop_core(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            creationflags=0x08000000,
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def wait_health(base: str, proc: subprocess.Popen, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"core exited early with code {proc.returncode}")
        try:
            return request_json(base, "GET", "/health", timeout=15.0)
        except Exception as error:  # noqa: BLE001
            last_error = error
            time.sleep(0.5)
    raise RuntimeError(f"core did not become healthy: {last_error!r}")


def wait_assistant(base: str, conversation_id: str, turn_id: str, timeout: float = 240.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        detail = request_json(base, "GET", f"/conversations/{conversation_id}")
        for message in reversed(detail["messages"]):
            if message["turn_id"] == turn_id and message["role"] == "assistant":
                if message["status"] == "failed":
                    raise RuntimeError(f"turn failed: {message.get('error')}")
                if message["status"] == "complete":
                    return message
        time.sleep(0.5)
    raise RuntimeError("timed out waiting for the assistant reply")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true", help="run from the venv instead of frozen sora-core.exe")
    parser.add_argument("--port", type=int, default=8894)
    args = parser.parse_args()

    base = f"http://127.0.0.1:{args.port}/api/v1"
    data_dir = Path(tempfile.mkdtemp(prefix="sora-gate-"))
    proc = start_core(args.dev, args.port, data_dir)
    failures: list[str] = []
    try:
        t0 = time.time()
        health = wait_health(base, proc)
        model = health.get("model", {})
        print(f"[gate] core healthy in {time.time() - t0:.1f}s; ollama={model.get('runtime_version')}")
        if not model.get("runtime_reachable") or not model.get("available"):
            print(f"[gate] SKIP: model unavailable: {model.get('error')}")
            return 2
        print(f"[gate] model {model.get('configured_model')} available")

        conversation = request_json(base, "POST", "/conversations", {"title": "Real model gate"})
        cid = conversation["id"]

        t1 = time.time()
        accepted = request_json(
            base,
            "POST",
            f"/conversations/{cid}/messages",
            {
                "content": "Reply in one short sentence: what is two plus two?",
                "client_message_id": uuid.uuid4().hex,
            },
        )
        reply = wait_assistant(base, cid, accepted["turn_id"])
        print(f"[gate] converse turn ({time.time() - t1:.1f}s): route={reply.get('route')} content={reply['content']!r}")
        if reply.get("route") != "converse":
            failures.append(f"converse message routed to {reply.get('route')!r}")
        if not reply["content"].strip():
            failures.append("converse reply was empty")
        if "4" not in reply["content"] and "four" not in reply["content"].lower():
            failures.append("converse reply did not answer the arithmetic question")

        t2 = time.time()
        accepted = request_json(
            base,
            "POST",
            f"/conversations/{cid}/messages",
            {
                "content": "Create a folder named SORA gate test on my Desktop.",
                "client_message_id": uuid.uuid4().hex,
            },
        )
        reply = wait_assistant(base, cid, accepted["turn_id"])
        print(f"[gate] task turn ({time.time() - t2:.1f}s): route={reply.get('route')} content={reply['content']!r}")
        if reply.get("route") != "task":
            failures.append(f"task message routed to {reply.get('route')!r}")
        if "enabled in this build" not in reply["content"]:
            failures.append("task reply did not use the honest not-available template")
        if "SORA gate test" not in reply["content"]:
            failures.append("task reply did not reflect the objective")

        before = request_json(base, "GET", f"/conversations/{cid}")
        stop_core(proc)
        proc = start_core(args.dev, args.port, data_dir)
        wait_health(base, proc)
        after = request_json(base, "GET", f"/conversations/{cid}")
        print(f"[gate] after restart: {len(after['messages'])} messages persisted (before: {len(before['messages'])})")
        if [m["id"] for m in after["messages"]] != [m["id"] for m in before["messages"]]:
            failures.append("conversation history did not persist across restart")
    finally:
        stop_core(proc)
        shutil.rmtree(data_dir, ignore_errors=True)

    if failures:
        print("[gate] FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("[gate] PASS: real model completed structured turns and history persisted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
