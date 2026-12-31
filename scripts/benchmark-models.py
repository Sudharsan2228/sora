"""Quick local benchmark for Ollama models used by SORA.

Measures, for each model, on this machine:
  * whether a short planning request returns valid JSON;
  * time to first token and end-to-end latency;
  * generation speed (tokens/sec);
  * how much of the loaded model sits in VRAM vs system RAM (`/api/ps`).

Usage:
    backend\\.venv\\Scripts\\python.exe scripts\\benchmark-models.py qwen3.5:4b qwen3.5:9b
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

OLLAMA = "http://127.0.0.1:11434"
NUM_CTX = 8192

CHAT_PROMPT = "Reply with one short sentence: what is two plus two?"

PLAN_PROMPT = (
    "You are a task planner. Return ONLY a JSON object with this shape: "
    '{"objective": string, "steps": [{"title": string, "tool": string}]}. '
    "Objective: create a folder named Reports on the Desktop and save a file called "
    "summary.txt inside it. Keep the plan to at most 4 steps."
)


def http_json(path: str, payload: dict | None = None, timeout: float = 600.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        OLLAMA + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def unload(model: str) -> None:
    try:
        http_json("/api/generate", {"model": model, "keep_alive": 0})
    except urllib.error.HTTPError:
        pass


def ps() -> list[dict]:
    return http_json("/api/ps", timeout=30).get("models", [])


def run_stream(model: str, prompt: str, json_format: bool = False) -> dict:
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": True,
        "keep_alive": "5m",
        "options": {"num_ctx": NUM_CTX, "temperature": 0.1 if json_format else 0.7},
    }
    if json_format:
        payload["format"] = "json"
    req = urllib.request.Request(
        OLLAMA + "/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    first_token = None
    chunks: list[str] = []
    final: dict = {}
    with urllib.request.urlopen(req, timeout=900) as response:
        for raw in response:
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            event = json.loads(line)
            piece = event.get("response", "")
            if piece and first_token is None:
                first_token = time.perf_counter() - started
            chunks.append(piece)
            if event.get("done"):
                final = event
                break
    total = time.perf_counter() - started
    text = "".join(chunks).strip()
    eval_count = final.get("eval_count") or 0
    eval_duration_s = (final.get("eval_duration") or 0) / 1e9
    tps = eval_count / eval_duration_s if eval_duration_s > 0 else 0.0
    return {
        "text": text,
        "ttft": first_token if first_token is not None else total,
        "total": total,
        "eval_count": eval_count,
        "tps": tps,
    }


def vram_share(model: str) -> dict:
    for entry in ps():
        if entry.get("name") == model or entry.get("model") == model:
            size = entry.get("size") or 0
            size_vram = entry.get("size_vram") or 0
            pct = round(100.0 * size_vram / size) if size else 0
            return {
                "size_gb": round(size / 1e9, 2),
                "vram_gb": round(size_vram / 1e9, 2),
                "vram_pct": pct,
            }
    return {}


def benchmark(model: str) -> None:
    print(f"\n=== {model} ===")
    unload(model)
    time.sleep(1.0)

    chat = run_stream(model, CHAT_PROMPT)
    loaded = vram_share(model)
    print(f"chat : ttft={chat['ttft']:.2f}s total={chat['total']:.2f}s "
          f"tokens={chat['eval_count']} speed={chat['tps']:.1f} tok/s")
    print(f"       loaded: size={loaded.get('size_gb')}GB vram={loaded.get('vram_gb')}GB "
          f"({loaded.get('vram_pct')}% in VRAM)")
    print(f"       reply: {chat['text'][:140]!r}")

    plan = run_stream(model, PLAN_PROMPT, json_format=True)
    try:
        parsed = json.loads(plan["text"])
        valid_json = isinstance(parsed, dict) and isinstance(parsed.get("steps"), list)
        step_count = len(parsed.get("steps", [])) if isinstance(parsed, dict) else 0
    except ValueError:
        valid_json = False
        step_count = 0
    print(f"plan : ttft={plan['ttft']:.2f}s total={plan['total']:.2f}s "
          f"tokens={plan['eval_count']} speed={plan['tps']:.1f} tok/s "
          f"valid_json={valid_json} steps={step_count}")
    print(f"       output: {plan['text'][:300]!r}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="+")
    args = parser.parse_args()
    try:
        health = http_json("/api/version", timeout=10)
        print(f"ollama {health.get('version')} at {OLLAMA}")
    except Exception as error:  # noqa: BLE001
        print(f"Ollama is not reachable at {OLLAMA}: {error!r}")
        return 2
    for model in args.models:
        try:
            benchmark(model)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:200]
            print(f"\n=== {model} ===\nFAILED: HTTP {error.code}: {detail}")
        finally:
            unload(model)
    print("\ndone; models unloaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
