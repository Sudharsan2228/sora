"""Phase 2 real-model gate.

Runs SORA Core against the real local Ollama runtime and model, without any
test doubles, and verifies the Phase 1 + Phase 2 flow end to end:

  1. /health reports Ollama reachable and the configured model installed;
  2. a conversational message is routed to `converse` and answered;
  3. a task request is routed to `task`, planned, executed through the
     deterministic skill gateway, verified against a fresh observation and
     reported with evidence, leaving the real file in the task workspace;
  4. a destructive request is planned, held at `awaiting_approval` by the
     Security kernel, and rejected through POST /approvals/{id}/decision:
     the task blocks with APPROVAL_REJECTED, the file is untouched, a second
     decision is refused with 409 APPROVAL_ALREADY_DECIDED, and the audit
     hash chain verifies;
  5. conversation history, tasks and the audit log persist across a core
     restart.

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


def request_error(base: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """Make a request expected to fail and return (status, error envelope)."""
    try:
        request_json(base, method, path, body)
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode("utf-8"))
        return exc.code, payload
    raise AssertionError(f"{method} {path} unexpectedly succeeded")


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


def _assistant_messages(base: str, conversation_id: str, turn_id: str) -> list[dict]:
    detail = request_json(base, "GET", f"/conversations/{conversation_id}")
    return [
        message
        for message in detail["messages"]
        if message["role"] == "assistant" and message["turn_id"] == turn_id
    ]


def wait_assistant(base: str, conversation_id: str, turn_id: str, timeout: float = 240.0) -> dict:
    """Wait for the first completed assistant message of a turn (converse or task)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in _assistant_messages(base, conversation_id, turn_id):
            if message["status"] == "failed":
                raise RuntimeError(f"turn failed: {message.get('error')}")
            if message["status"] == "complete":
                return message
        time.sleep(0.5)
    raise RuntimeError("timed out waiting for the assistant reply")


def wait_task_message(
    base: str, conversation_id: str, turn_id: str, *, final: bool, timeout: float = 240.0
) -> dict:
    """Wait for the task message with delivery.task_final == final."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in reversed(_assistant_messages(base, conversation_id, turn_id)):
            delivery = message.get("delivery") or {}
            if delivery.get("task_final") is not final:
                continue
            if message["status"] == "failed":
                raise RuntimeError(f"turn failed: {message.get('error')}")
            if message["status"] == "complete":
                return message
        time.sleep(0.5)
    raise RuntimeError(f"timed out waiting for a task message with task_final={final}")


def wait_task(base: str, task_id: str, statuses: set[str], timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    task: dict = {}
    while time.time() < deadline:
        task = request_json(base, "GET", f"/tasks/{task_id}")
        if task["status"] in statuses:
            return task
        time.sleep(0.4)
    raise RuntimeError(f"task {task_id} stayed {task.get('status')!r}; wanted {sorted(statuses)}")


def send(base: str, conversation_id: str, content: str) -> str:
    accepted = request_json(
        base,
        "POST",
        f"/conversations/{conversation_id}/messages",
        {"content": content, "client_message_id": uuid.uuid4().hex},
    )
    return accepted["turn_id"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true", help="run from the venv instead of frozen sora-core.exe")
    parser.add_argument("--port", type=int, default=8894)
    parser.add_argument("--library", action="store_true", help="also exercise persistent memory and reviewed workflows")
    parser.add_argument("--memory", action="store_true", help="also exercise persistent memory and recall")
    args = parser.parse_args()

    base = f"http://127.0.0.1:{args.port}/api/v1"
    data_dir = Path(tempfile.mkdtemp(prefix="sora-gate-"))
    workspace = data_dir / "workspace"
    proc = start_core(args.dev, args.port, data_dir)
    failures: list[str] = []
    facts: dict[str, object] = {}
    try:
        t0 = time.time()
        health = wait_health(base, proc)
        model = health.get("model", {})
        print(f"[gate] core healthy in {time.time() - t0:.1f}s; ollama={model.get('runtime_version')}")
        if not model.get("runtime_reachable") or not model.get("available"):
            print(f"[gate] SKIP: model unavailable: {model.get('error')}")
            return 2
        print(f"[gate] model {model.get('configured_model')} available")
        info = request_json(base, "GET", "/system/info")
        if (
            info.get("phase") not in {"agent_kernel", "voice_mvp", "windows_control_in_progress"}
            or info.get("task_execution_enabled") is not True
        ):
            failures.append(
                f"system/info did not report the agent kernel for this core build: {info!r}"
            )

        conversation = request_json(base, "POST", "/conversations", {"title": "Real model gate"})
        cid = conversation["id"]

        # 1. Converse turn ---------------------------------------------------
        t1 = time.time()
        turn_id = send(base, cid, "Reply in one short sentence: what is two plus two?")
        reply = wait_assistant(base, cid, turn_id)
        print(f"[gate] converse turn ({time.time() - t1:.1f}s): route={reply.get('route')} content={reply['content']!r}")
        if reply.get("route") != "converse":
            failures.append(f"converse message routed to {reply.get('route')!r}")
        if not reply["content"].strip():
            failures.append("converse reply was empty")
        if "4" not in reply["content"] and "four" not in reply["content"].lower():
            failures.append("converse reply did not answer the arithmetic question")

        # 2. Task turn that executes and verifies ----------------------------
        t2 = time.time()
        turn_id = send(base, cid, "Create a folder named gate-check inside the workspace.")
        reply = wait_task_message(base, cid, turn_id, final=True)
        delivery = reply.get("delivery") or {}
        task_id = delivery.get("task_id")
        print(f"[gate] task turn ({time.time() - t2:.1f}s): route={reply.get('route')} status={delivery.get('task_status')}")
        print(f"[gate] task reply: {reply['content']!r}")
        if reply.get("route") != "task" or not task_id:
            failures.append(f"task message was not delivered as a task: route={reply.get('route')!r}")
        if delivery.get("task_execution_enabled") is not True or delivery.get("task_final") is not True:
            failures.append(f"task delivery metadata is wrong: {delivery!r}")
        if delivery.get("task_status") != "completed":
            failures.append(
                f"task did not complete: status={delivery.get('task_status')!r} "
                f"error={delivery.get('error') or reply.get('content', '')[:300]!r}"
            )
        else:
            task = request_json(base, "GET", f"/tasks/{task_id}")
            verified = [
                step for step in (task.get("plan") or {}).get("steps", []) if step["status"] == "verified"
            ]
            if task["status"] != "completed" or not verified:
                failures.append(f"task detail did not show a verified step: {task['status']!r}")
            if not (workspace / "gate-check").is_dir():
                failures.append("verified folder gate-check is missing from the workspace")
            if "Done." not in reply["content"] or "fs.create_directory" not in reply["content"]:
                failures.append("task reply did not describe the verified step")
            print(
                f"[gate] task {task_id}: {len(verified)} verified step(s); "
                f"tool calls {task.get('tool_calls_used')}/{task.get('budgets', {}).get('max_tool_calls')}; "
                f"workspace folder exists={str((workspace / 'gate-check').is_dir()).lower()}"
            )
        facts["task_id"] = task_id
        facts["task_message_id"] = reply["id"]

        # 3. Destructive task held for approval, then rejected --------------
        t3 = time.time()
        seeded = workspace / "gate-old.txt"
        seeded.write_bytes(b"do not delete without approval\n")
        turn_id = send(base, cid, "Delete the file gate-old.txt from the workspace.")
        waiting = wait_task_message(base, cid, turn_id, final=False)
        waiting_delivery = waiting.get("delivery") or {}
        approval_task_id = waiting_delivery.get("task_id")
        print(
            f"[gate] approval turn ({time.time() - t3:.1f}s): route={waiting.get('route')} "
            f"status={waiting_delivery.get('task_status')}"
        )
        print(f"[gate] waiting reply: {waiting['content']!r}")
        if waiting.get("route") != "task" or waiting_delivery.get("task_status") != "awaiting_approval":
            failures.append(
                f"destructive task was not held for approval: {waiting_delivery.get('task_status')!r} "
                f"content={waiting.get('content', '')[:300]!r}"
            )
        else:
            task = request_json(base, "GET", f"/tasks/{approval_task_id}")
            approvals = request_json(base, "GET", f"/approvals?task_id={approval_task_id}&status=pending")
            if task["status"] != "awaiting_approval" or len(approvals) != 1:
                failures.append(
                    f"expected one pending approval for task {approval_task_id}: task={task['status']!r} approvals={len(approvals)}"
                )
            else:
                approval = approvals[0]
                print(
                    f"[gate] approval {approval['id']}: risk={approval.get('risk')} "
                    f"capability={approval.get('capability')} hash={str(approval.get('action_hash'))[:12]}"
                )
                if seeded.read_bytes() != b"do not delete without approval\n":
                    failures.append("protected file changed while the approval was pending")
                decided = request_json(
                    base,
                    "POST",
                    f"/approvals/{approval['id']}/decision",
                    {"decision": "rejected"},
                )
                if decided["approval"]["status"] != "rejected":
                    failures.append(f"rejection was not recorded: {decided['approval']['status']!r}")
                final = wait_task_message(base, cid, turn_id, final=True)
                final_delivery = final.get("delivery") or {}
                blocked = wait_task(base, approval_task_id, {"blocked", "failed"})
                print(
                    f"[gate] after rejection: task={blocked['status']} code={blocked.get('error_code')} "
                    f"final_message_status={final_delivery.get('task_status')}"
                )
                if blocked["status"] != "blocked" or blocked.get("error_code") != "APPROVAL_REJECTED":
                    failures.append(
                        f"rejected approval did not block the task: {blocked['status']!r} / {blocked.get('error_code')!r}"
                    )
                if final_delivery.get("task_final") is not True or final_delivery.get("task_status") != "blocked":
                    failures.append(f"final background message metadata is wrong: {final_delivery!r}")
                if not seeded.is_file() or seeded.read_bytes() != b"do not delete without approval\n":
                    failures.append("rejected delete still changed the protected file")
                code, body = request_error(
                    base,
                    "POST",
                    f"/approvals/{approval['id']}/decision",
                    {"decision": "approved"},
                )
                if code != 409 or body.get("error", {}).get("code") != "APPROVAL_ALREADY_DECIDED":
                    failures.append(f"second decision was not refused: HTTP {code} {body!r}")
                print(f"[gate] second decision refused: HTTP {code} {body.get('error', {}).get('code')}")
                facts["approval_id"] = approval["id"]
                facts["approval_task_id"] = approval_task_id

        # 4. Audit chain verifies -------------------------------------------
        audit = request_json(base, "GET", "/audit/verify")
        print(f"[gate] audit chain: ok={audit.get('ok')} records={audit.get('records')}")
        if not audit.get("ok") or int(audit.get("records") or 0) < 5:
            failures.append(f"audit chain did not verify: {audit!r}")

        # 5. History, tasks and audit persist across restart ----------------
        before = request_json(base, "GET", f"/conversations/{cid}")
        before_tasks = request_json(base, "GET", "/tasks?limit=50")
        if args.library or args.memory:
            preference = request_json(base, "POST", "/memory", {
                "label": "Preferred editor", "value": "Heliotrope Editor", "conversation_id": cid,
            })
        stop_core(proc)
        proc = start_core(args.dev, args.port, data_dir)
        wait_health(base, proc)
        after = request_json(base, "GET", f"/conversations/{cid}")
        after_tasks = request_json(base, "GET", "/tasks?limit=50")
        after_audit = request_json(base, "GET", "/audit/verify")
        print(
            f"[gate] after restart: {len(after['messages'])} messages (before: {len(before['messages'])}), "
            f"{len(after_tasks)} task(s), audit records {after_audit.get('records')}"
        )
        if [m["id"] for m in after["messages"]] != [m["id"] for m in before["messages"]]:
            failures.append("conversation history did not persist across restart")
        if [(t["id"], t["status"]) for t in after_tasks] != [(t["id"], t["status"]) for t in before_tasks]:
            failures.append("task records did not persist identically across restart")
        if not after_audit.get("ok") or after_audit.get("records") != audit.get("records"):
            failures.append("audit chain did not verify identically after restart")
        if (workspace / "gate-check").is_dir() is not True or not (workspace / "gate-old.txt").is_file():
            failures.append("workspace files did not survive the restart")
        if args.library or args.memory:
            setup = request_json(base, "GET", "/system/setup")
            if not setup.get("ollama_reachable") or not setup.get("model_installed"):
                failures.append("the installed model was not reported by the setup check")
            recall = wait_assistant(base, cid, send(base, cid, "Which editor do I prefer?"))
            sources = (recall.get("delivery") or {}).get("memory_sources") or []
            if "heliotrope editor" not in recall["content"].lower() or not any(
                source["id"] == preference["id"] for source in sources
            ):
                failures.append(f"persisted preference was not recalled with a source: {recall['content']!r}")
            else:
                print("[gate] memory: persisted preference recalled with a source")
            memory_path = f"/memory/{preference['id']}"
            edited = request_json(base, "PUT", memory_path, {
                "label": "Preferred editor", "value": "Marigold Editor", "conversation_id": cid,
            })
            if edited.get("value") != "Marigold Editor":
                failures.append("persisted preference could not be edited")
            delete = urllib.request.Request(base + memory_path, method="DELETE",
                                            headers={"Authorization": f"Bearer {TOKEN}"})
            with urllib.request.urlopen(delete, timeout=15) as response:
                if response.status != 204:
                    failures.append("forgetting the preference did not return success")
            query = f"/memory/search?q=editor&conversation_id={cid}"
            if request_json(base, "GET", query):
                failures.append("forgotten preference was still retrievable")

        if args.library:
            (workspace / "notes.txt").write_text("Local notes for the workflow gate.\n", encoding="utf-8")
            (workspace / "gate-guide.md").write_text(
                "Read notes.txt in the workspace root. Verify that the same path exists.\n", encoding="utf-8",
            )
            candidate = request_json(base, "POST", "/workflows/candidates", {"slug": "read_gate_notes", "path": "gate-guide.md"})
            route = f"/workflows/{candidate['slug']}/{candidate['version']}"
            review_hash = candidate["review_hash"]
            if candidate["status"] != "candidate" or not candidate.get("sandbox_steps"):
                failures.append("the workflow was not staged and tested in the sandbox")
            request_json(base, "PUT", route + "/review", {"decision": "enable", "review_hash": review_hash})
            run = request_json(base, "POST", route + "/runs", {"conversation_id": cid, "review_hash": review_hash})
            result = wait_task(base, run["id"], {"completed", "blocked", "failed"})
            if result["status"] != "completed" or result["model_calls_used"] != 0:
                failures.append(f"reviewed workflow did not complete its pinned steps: {result['status']!r}")
            else:
                print("[gate] workflow: real local model proposed, user API enabled, pinned steps verified")
            next_version = request_json(base, "POST", "/workflows/candidates", {
                "slug": "read_gate_notes", "path": "gate-guide.md",
            })
            next_route = f"/workflows/{next_version['slug']}/{next_version['version']}"
            request_json(base, "PUT", next_route + "/review", {
                "decision": "enable", "review_hash": next_version["review_hash"],
            })
            request_json(base, "PUT", route + "/review", {"decision": "enable", "review_hash": review_hash})
            versions = request_json(base, "GET", "/workflows")
            enabled = [item["version"] for item in versions
                       if item["slug"] == candidate["slug"] and item["status"] == "enabled"]
            if enabled != [candidate["version"]]:
                failures.append("workflow rollback did not restore the reviewed version")
            request_json(base, "PUT", route + "/review", {"decision": "disable", "review_hash": review_hash})
            blocked, _ = request_error(base, "POST", route + "/runs",
                                       {"conversation_id": cid, "review_hash": review_hash})
            if blocked != 409:
                failures.append("a disabled workflow still admitted a run")
            else:
                print("[gate] workflow: rollback restored the earlier version; disable prevented new runs")
    except urllib.error.HTTPError as error:
        failures.append(f"HTTP {error.code}: {error.read().decode('utf-8', errors='replace')}")
    finally:
        stop_core(proc)
        shutil.rmtree(data_dir, ignore_errors=True)

    if failures:
        print("[gate] FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("[gate] PASS: real model completed structured turns, executed and verified a task,")
    print("[gate]       held a destructive task for approval, honoured rejection, and persisted across restart")
    return 0


if __name__ == "__main__":
    sys.exit(main())
