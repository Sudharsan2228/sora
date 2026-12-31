"""Phase V0 voice feasibility benchmark for the target laptop.

Runs on real hardware and records what was measured (no mocked numbers):
  * microphone capture via PortAudio (1 s ambient sample, not saved);
  * Silero VAD on the reference recording with added silence;
  * whisper.cpp transcription latency and word error rate;
  * F5-TTS load / synthesis latency / RTF / VRAM / RAM on GPU and on CPU;
  * Qwen (Ollama) + F5-TTS co-residency and swap behaviour.

Heavy GPU work runs in fresh child processes (``--trial-file``) so an
out-of-memory failure in one configuration cannot contaminate the next.

Usage:
    voice\\.venv\\Scripts\\python.exe voice\\benchmarks\\bench_voice.py
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import gc
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "voice" / "src"))

OLLAMA = os.environ.get("SORA_OLLAMA_URL", "http://127.0.0.1:11434")
DATA_ROOT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SORA"
DEFAULT_PROFILE = DATA_ROOT / "voices" / "voice_spike" / "profile.json"
DEFAULT_WHISPER = DATA_ROOT / "models" / "whisper" / "ggml-base.en.bin"
F5_CHECKPOINT = DATA_ROOT / "models" / "f5tts" / "F5TTS_v1_Base" / "model_1250000.safetensors"
F5_VOCODER = DATA_ROOT / "models" / "f5tts" / "vocos-mel-24khz"

WARMUP_TEXT = "Hello. This is a short warmup."
FULL_CHUNKS = [
    "Good evening. I am SORA, your local assistant.",
    "Everything I say is generated on this computer, so your conversations stay private.",
    "When you ask a question, I think it through, check my answer, and reply in a clear and natural voice.",
]
SHORT_CHUNKS = ["Good evening. I am SORA, your local assistant."]

# (name, tts_device, qwen config, chunk set, run concurrent Qwen probe, extra options)
# Covers the plan 14.1 candidate configurations: co-resident, swap, and CPU TTS.
DEFAULT_CONFIGS = [
    ("tts_gpu_alone", "cuda", None, "full", False, {}),
    ("tts_cpu_alone", "cpu", None, "short", False, {}),
    ("qwen9b_n22_plus_f5gpu", "cuda", {"model": "qwen3.5:9b", "num_gpu": 22}, "short", True, {}),
    ("qwen9b_n16_plus_f5gpu", "cuda", {"model": "qwen3.5:9b", "num_gpu": 16}, "short", True, {}),
    ("qwen4b_default_plus_f5gpu", "cuda", {"model": "qwen3.5:4b", "num_gpu": None}, "short", True, {}),
    ("qwen4b_n20_plus_f5gpu", "cuda", {"model": "qwen3.5:4b", "num_gpu": 20}, "short", True, {}),
    ("qwen9b_n22_swap_f5gpu", "cuda", {"model": "qwen3.5:9b", "num_gpu": 22}, "short", False, {"swap": True}),
    ("qwen4b_gpu_plus_tts_cpu", "cpu", {"model": "qwen3.5:4b", "num_gpu": None}, "short", True, {}),
]


# --------------------------------------------------------------------------- #
# Environment probes
# --------------------------------------------------------------------------- #


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def ram_gb() -> dict[str, float]:
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return {
        "total_gb": round(status.ullTotalPhys / 1e9, 2),
        "available_gb": round(status.ullAvailPhys / 1e9, 2),
    }


def nvidia_smi() -> dict[str, int] | None:
    exe = Path(r"C:\Windows\System32\nvidia-smi.exe")
    if not exe.is_file():
        return None
    try:
        output = subprocess.check_output(
            [str(exe), "--query-gpu=memory.used,memory.free", "--format=csv,noheader,nounits"],
            text=True,
            timeout=15,
        ).strip()
        used, free = [int(part.strip()) for part in output.splitlines()[0].split(",")]
        return {"used_mib": used, "free_mib": free}
    except Exception:
        return None


def snapshot() -> dict:
    return {"gpu": nvidia_smi(), "ram": ram_gb()}


def http_json(path: str, payload: dict | None = None, timeout: float = 300.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        OLLAMA + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


# --------------------------------------------------------------------------- #
# Ollama (Qwen) helpers
# --------------------------------------------------------------------------- #


def ollama_ps() -> list[dict]:
    try:
        models = http_json("/api/ps", timeout=20).get("models", [])
    except Exception:
        return []
    result = []
    for entry in models:
        size = entry.get("size") or 0
        vram = entry.get("size_vram") or 0
        result.append(
            {
                "name": entry.get("name") or entry.get("model"),
                "size_gb": round(size / 1e9, 2),
                "vram_gb": round(vram / 1e9, 2),
                "vram_pct": round(100.0 * vram / size) if size else 0,
            }
        )
    return result


def _options(num_gpu: int | None, num_ctx: int) -> dict:
    options: dict = {"num_ctx": num_ctx}
    if num_gpu is not None:
        options["num_gpu"] = int(num_gpu)
    return options


def ollama_load(model: str, num_gpu: int | None, num_ctx: int = 8192, keep_alive: str = "10m") -> dict:
    payload = {
        "model": model,
        "prompt": "Reply with the single word: ready.",
        "stream": False,
        "think": False,
        "keep_alive": keep_alive,
        "options": _options(num_gpu, num_ctx),
    }
    started = time.perf_counter()
    response = http_json("/api/generate", payload, timeout=300)
    elapsed = time.perf_counter() - started
    eval_count = response.get("eval_count") or 0
    eval_duration = (response.get("eval_duration") or 0) / 1e9
    return {
        "load_seconds": round(elapsed, 2),
        "reply": (response.get("response") or "").strip()[:80],
        "tokens": eval_count,
        "eval_tps": round(eval_count / eval_duration, 1) if eval_duration else None,
    }


def ollama_probe(model: str, num_gpu: int | None, num_ctx: int = 8192) -> dict:
    payload = {
        "model": model,
        "prompt": "List the numbers from 1 to 20 separated by commas. No other text.",
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "options": _options(num_gpu, num_ctx),
    }
    started = time.perf_counter()
    response = http_json("/api/generate", payload, timeout=300)
    elapsed = time.perf_counter() - started
    tokens = response.get("eval_count") or 0
    eval_duration = (response.get("eval_duration") or 0) / 1e9
    prompt_tokens = response.get("prompt_eval_count") or 0
    prompt_duration = (response.get("prompt_eval_duration") or 0) / 1e9
    return {
        "total_seconds": round(elapsed, 2),
        "tokens": tokens,
        "eval_tps": round(tokens / eval_duration, 1) if eval_duration else None,
        "ttft_seconds": round(prompt_duration, 3) if prompt_duration else None,
        "prompt_tokens": prompt_tokens,
    }


def ollama_unload(model: str) -> dict:
    started = time.perf_counter()
    try:
        http_json("/api/generate", {"model": model, "keep_alive": 0}, timeout=60)
    except Exception as error:
        return {"unloaded": False, "error": str(error)[:200]}
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        names = [entry["name"] for entry in ollama_ps()]
        if model not in names:
            break
        time.sleep(0.25)
    names = [entry["name"] for entry in ollama_ps()]
    return {"unloaded": model not in names, "seconds": round(time.perf_counter() - started, 2)}


# --------------------------------------------------------------------------- #
# Child trial: F5-TTS alone or alongside a loaded Qwen model
# --------------------------------------------------------------------------- #


def _chunk_gaps(chunks: list[dict]) -> dict:
    if not chunks:
        return {"first_chunk_latency_seconds": None, "projected_gaps_seconds": [], "projected_underruns": 0}
    first = chunks[0]["generation_seconds"]
    gaps: list[float] = []
    synth_from_second = 0.0
    audio_so_far = 0.0
    for index, chunk in enumerate(chunks):
        if index > 0:
            synth_from_second += chunk["generation_seconds"]
            gap = max(0.0, synth_from_second - audio_so_far)
            gaps.append(round(gap, 3))
        audio_so_far += chunk["audio_seconds"]
    return {
        "first_chunk_latency_seconds": round(first, 2),
        "projected_gaps_seconds": gaps,
        "projected_underruns": sum(1 for gap in gaps if gap > 0.05),
        "note": "Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.",
    }


def _torch_stats() -> dict:
    try:
        import torch

        if not torch.cuda.is_available():
            return {"cuda_available": False}
        free_bytes, total_bytes = torch.cuda.mem_get_info()
        return {
            "cuda_available": True,
            "device": torch.cuda.get_device_name(0),
            "allocated_mb": round(torch.cuda.memory_allocated() / 1e6, 1),
            "reserved_mb": round(torch.cuda.memory_reserved() / 1e6, 1),
            "torch_free_mb": round(free_bytes / 1e6, 1),
            "torch_total_mb": round(total_bytes / 1e6, 1),
        }
    except Exception as error:
        return {"cuda_available": False, "error": str(error)[:200]}


def run_trial(spec: dict, out_dir: Path, profile_path: Path, max_chunks: int | None) -> dict:
    from sora_voice.speech_synthesis.base import SpeechSynthesisError
    from sora_voice.speech_synthesis.f5_tts import F5TTSSynthesizer
    from sora_voice.voice_configuration import load_profile

    profile = load_profile(profile_path)
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    name = spec["name"]
    tts_device = spec["tts_device"]
    qwen = spec.get("qwen")
    chunks = FULL_CHUNKS if spec.get("chunks") == "full" else SHORT_CHUNKS
    if max_chunks is not None:
        chunks = chunks[:max_chunks]
    nfe_step = int(spec.get("nfe_step", 32))
    keep_alive = spec.get("keep_alive", "10m")

    result: dict = {
        "name": name,
        "tts_device": tts_device,
        "tts_device_requested": tts_device,
        "qwen": qwen,
        "nfe_step": nfe_step,
        "chunks_requested": len(chunks),
        "baseline": snapshot(),
        "errors": [],
        "audio_files": [],
    }

    swap = bool(spec.get("swap"))
    qwen_loaded = False
    if qwen:
        try:
            result["qwen_load"] = ollama_load(qwen["model"], qwen.get("num_gpu"), keep_alive=keep_alive)
            qwen_loaded = True
            result["after_qwen_load"] = snapshot()
            result["qwen_ps"] = ollama_ps()
            result["qwen_probe_before_tts"] = ollama_probe(qwen["model"], qwen.get("num_gpu"))
            if swap:
                # Mode 2: Qwen is unloaded on demand so F5-TTS can own the GPU,
                # then reloaded afterwards to measure the swap-in cost.
                result["qwen_unload_for_swap"] = ollama_unload(qwen["model"])
                qwen_loaded = False
                result["after_qwen_swap_unload"] = snapshot()
        except Exception as error:
            result["errors"].append({"phase": "qwen_load", "error": str(error)[:300]})
            if qwen and qwen_loaded:
                result["after_qwen_unload"] = ollama_unload(qwen["model"])
            return result

    synth = F5TTSSynthesizer(
        device=tts_device,
        nfe_step=nfe_step,
        cfg_strength=2.0,
        checkpoint_path=F5_CHECKPOINT,
        vocoder_path=F5_VOCODER,
    )
    try:
        started = time.perf_counter()
        synth.load()
        result["tts_load_seconds"] = round(synth.load_seconds, 2)
        result["after_tts_load"] = snapshot()
        result["torch_after_tts_load"] = _torch_stats()

        warmup = synth.synthesize(
            WARMUP_TEXT,
            reference_audio=profile.reference_file,
            reference_text=profile.reference_text,
            output_path=audio_dir / f"{name}_warmup.wav",
            speed=profile.speed,
        )
        result["warmup"] = {
            "generation_seconds": round(warmup.generation_seconds, 2),
            "audio_seconds": round(warmup.audio_seconds, 2),
            "rtf": round(warmup.real_time_factor, 3),
        }

        measured: list[dict] = []
        for index, text in enumerate(chunks):
            output_path = audio_dir / f"{name}_chunk{index}.wav"
            synthesis = synth.synthesize(
                text,
                reference_audio=profile.reference_file,
                reference_text=profile.reference_text,
                output_path=output_path,
                speed=profile.speed,
                seed=1234 + index,
            )
            measured.append(
                {
                    "index": index,
                    "text": text,
                    "generation_seconds": round(synthesis.generation_seconds, 2),
                    "audio_seconds": round(synthesis.audio_seconds, 2),
                    "rtf": round(synthesis.real_time_factor, 3),
                    "output": str(output_path),
                }
            )
            result["audio_files"].append(str(output_path))
        result["chunks"] = measured
        result["pipeline"] = _chunk_gaps(measured)
        result["after_tts_synthesis"] = snapshot()
        result["torch_after_tts_synthesis"] = _torch_stats()

        if qwen and not swap:
            try:
                result["qwen_probe_with_tts_resident"] = ollama_probe(qwen["model"], qwen.get("num_gpu"))
            except Exception as error:  # noqa: BLE001
                result["qwen_probe_with_tts_error"] = str(error)[:300]

        if qwen and spec.get("concurrent") and not swap:
            concurrent: dict = {}
            tts_holder: dict = {}

            def _synth_worker() -> None:
                try:
                    item = synth.synthesize(
                        "While I am speaking, a local language model can keep generating the next part of the answer.",
                        reference_audio=profile.reference_file,
                        reference_text=profile.reference_text,
                        output_path=audio_dir / f"{name}_concurrent.wav",
                        speed=profile.speed,
                        seed=99,
                    )
                    tts_holder["result"] = {
                        "generation_seconds": round(item.generation_seconds, 2),
                        "audio_seconds": round(item.audio_seconds, 2),
                        "rtf": round(item.real_time_factor, 3),
                    }
                except Exception as error:  # noqa: BLE001
                    tts_holder["error"] = str(error)[:300]

            worker = threading.Thread(target=_synth_worker, name="tts-concurrent")
            worker.start()
            time.sleep(0.3)
            try:
                concurrent["qwen_probe"] = ollama_probe(qwen["model"], qwen.get("num_gpu"))
            except Exception as error:  # noqa: BLE001
                concurrent["qwen_error"] = str(error)[:300]
            worker.join(timeout=300)
            if "result" in tts_holder:
                concurrent["tts"] = tts_holder["result"]
            if "error" in tts_holder:
                concurrent["tts_error"] = tts_holder["error"]
            concurrent["note"] = "Both calls overlapped: TTS generation in a Python thread, Qwen generation in Ollama's runner."
            result["concurrent"] = concurrent

        if qwen and swap:
            try:
                result["qwen_reload"] = ollama_load(
                    qwen["model"], qwen.get("num_gpu"), keep_alive=keep_alive
                )
                qwen_loaded = True
                result["after_qwen_reload"] = snapshot()
                result["qwen_probe_after_tts"] = ollama_probe(qwen["model"], qwen.get("num_gpu"))
            except Exception as error:  # noqa: BLE001
                result["errors"].append({"phase": "qwen_reload", "error": str(error)[:300]})
    except SpeechSynthesisError as error:
        result["errors"].append(
            {"phase": "tts", "code": error.code, "message": error.message[:400]}
        )
        result["after_failure"] = snapshot()
    except Exception as error:  # noqa: BLE001
        result["errors"].append(
            {"phase": "tts", "code": type(error).__name__, "message": str(error)[:400]}
        )
        result["after_failure"] = snapshot()
    finally:
        try:
            synth.unload()
        except Exception as error:  # noqa: BLE001
            result["errors"].append({"phase": "tts_unload", "error": str(error)[:300]})
        gc.collect()
        time.sleep(1.0)
        result["after_tts_unload"] = snapshot()
        result["torch_after_tts_unload"] = _torch_stats()
        if qwen and qwen_loaded:
            result["qwen_unload"] = ollama_unload(qwen["model"])
            result["after_qwen_unload"] = snapshot()
    return result


# --------------------------------------------------------------------------- #
# Parent measurements: microphone, VAD, whisper.cpp
# --------------------------------------------------------------------------- #


def measure_microphone() -> dict:
    from sora_voice.audio_capture import (
        MicrophoneCapture,
        default_input_device,
        list_input_devices,
        rms_level,
    )

    result: dict = {}
    try:
        devices = list_input_devices()
        result["default_index"] = default_input_device()
        result["input_devices"] = [
            {
                "index": device.index,
                "name": device.name,
                "hostapi": device.hostapi,
                "default_samplerate": device.default_samplerate,
            }
            for device in devices
        ]
        with MicrophoneCapture(samplerate=16000, block_ms=32, preroll_ms=500) as microphone:
            audio = microphone.capture(1.0)
            preroll = microphone.preroll()
            result.update(
                {
                    "ok": True,
                    "capture_seconds": round(audio.size / 16000.0, 3),
                    "capture_samplerate": microphone.samplerate,
                    "device_capture_samplerate": microphone.capture_samplerate,
                    "rms": round(rms_level(audio), 5),
                    "peak": round(float(abs(audio).max()) if audio.size else 0.0, 4),
                    "preroll_seconds": round(preroll.size / 16000.0, 3),
                    "overflowed": microphone.status.overflowed,
                    "note": "1 s ambient sample; raw audio was not persisted.",
                }
            )
    except Exception as error:  # noqa: BLE001
        result.update({"ok": False, "error": str(error)[:300]})
    return result


def _word_wer(reference: str, hypothesis: str) -> tuple[float, int, int]:
    def words(text: str) -> list[str]:
        return re.findall(r"[a-z0-9']+", text.lower())

    ref = words(reference)
    hyp = words(hypothesis)
    if not ref:
        return 0.0, 0, len(hyp)
    previous = list(range(len(hyp) + 1))
    for i, ref_word in enumerate(ref, start=1):
        current = [i] + [0] * len(hyp)
        for j, hyp_word in enumerate(hyp, start=1):
            cost = 0 if ref_word == hyp_word else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
        previous = current
    return previous[-1] / len(ref), previous[-1], len(ref)


def measure_vad(profile_path: Path) -> dict:
    import numpy as np

    from sora_voice.voice_activity_detection import VoiceActivityDetector
    from sora_voice.voice_configuration import load_profile

    profile = load_profile(profile_path)
    wav_path = Path(profile.reference_file)
    import soundfile as sf

    speech, rate = sf.read(str(wav_path), dtype="float32", always_2d=False)
    speech = np.asarray(speech, dtype=np.float32).reshape(-1)
    padded = np.concatenate(
        [np.zeros(int(0.5 * rate), dtype=np.float32), speech, np.zeros(int(0.75 * rate), dtype=np.float32)]
    )
    detector = VoiceActivityDetector(threshold=0.5, min_speech_ms=250, min_silence_ms=300, speech_pad_ms=80)
    started = time.perf_counter()
    detector.load()
    load_seconds = time.perf_counter() - started

    timings: list[float] = []
    segments = []
    for _ in range(3):
        t0 = time.perf_counter()
        segments = detector.detect(padded, rate)
        timings.append(time.perf_counter() - t0)
    silence_segments = detector.detect(np.zeros(rate * 2, dtype=np.float32), 16000)
    total_audio = padded.size / float(rate)
    return {
        "ok": True,
        "model": "silero-vad (JIT, CPU, 16 kHz)",
        "load_seconds": round(load_seconds, 2),
        "input_audio_seconds": round(total_audio, 2),
        "input_rate": int(rate),
        "detect_seconds_median": round(statistics.median(timings), 3),
        "real_time_factor": round(statistics.median(timings) / total_audio, 4),
        "segments": [
            {
                "start_seconds": round(segment.start_seconds, 2),
                "end_seconds": round(segment.end_seconds, 2),
                "duration_seconds": round(segment.duration_seconds, 2),
            }
            for segment in segments
        ],
        "speech_seconds_detected": round(sum(s.duration_seconds for s in segments), 2),
        "silence_false_positives": len(silence_segments),
        "note": "Reference WAV padded with 0.5 s leading and 0.75 s trailing silence.",
    }


def measure_stt(profile_path: Path, whisper_model: Path) -> dict:
    from sora_voice.speech_recognition import WhisperCppTranscriber
    from sora_voice.voice_configuration import load_profile

    profile = load_profile(profile_path)
    result: dict = {
        "ok": False,
        "model": str(whisper_model),
        "threads": 6,
    }
    if not whisper_model.is_file():
        result["error"] = (
            f"whisper.cpp model not found: {whisper_model}. "
            "Download it with voice\\benchmarks\\setup_voice_models.py."
        )
        return result
    try:
        transcriber = WhisperCppTranscriber(whisper_model, n_threads=6, language="en")
        transcriber.load()
        result["load_seconds"] = round(transcriber.load_seconds, 2)
        transcriber.transcribe_file(profile.reference_file)  # warmup
        timings: list[float] = []
        transcript = None
        for _ in range(3):
            transcript = transcriber.transcribe_file(profile.reference_file)
            timings.append(transcript.elapsed_seconds)
        assert transcript is not None
        wer, edits, words = _word_wer(profile.reference_text, transcript.text)
        result.update(
            {
                "ok": True,
                "transcript": transcript.text,
                "reference": profile.reference_text,
                "wer": round(wer, 4),
                "word_edits": edits,
                "reference_words": words,
                "audio_seconds": round(transcript.audio_seconds, 2),
                "elapsed_seconds_median": round(statistics.median(timings), 2),
                "real_time_factor": round(statistics.median(timings) / transcript.audio_seconds, 3),
                "note": "3 timed runs after one warmup on the clean 24 kHz SAPI reference recording.",
            }
        )
        # Noisy condition: deterministic additive white noise at 10 dB SNR.
        import numpy as np
        import soundfile as sf

        speech, rate = sf.read(str(profile.reference_file), dtype="float32", always_2d=False)
        speech = np.asarray(speech, dtype=np.float32).reshape(-1)
        rng = np.random.default_rng(1234)
        noise = rng.normal(0.0, 1.0, size=speech.shape).astype(np.float32)
        speech_power = float(np.mean(np.square(speech, dtype=np.float64)))
        noise_power = float(np.mean(np.square(noise, dtype=np.float64)))
        noise *= np.float32((speech_power / (10.0 ** (10.0 / 10.0)) / noise_power) ** 0.5)
        noisy = np.clip(speech + noise, -1.0, 1.0).astype(np.float32)
        noisy_timings: list[float] = []
        noisy_transcript = None
        for _ in range(3):
            noisy_transcript = transcriber.transcribe(noisy, sample_rate=rate)
            noisy_timings.append(noisy_transcript.elapsed_seconds)
        assert noisy_transcript is not None
        noisy_wer, noisy_edits, noisy_words = _word_wer(profile.reference_text, noisy_transcript.text)
        result["noisy_10db"] = {
            "transcript": noisy_transcript.text,
            "wer": round(noisy_wer, 4),
            "word_edits": noisy_edits,
            "reference_words": noisy_words,
            "elapsed_seconds_median": round(statistics.median(noisy_timings), 2),
            "noise": "deterministic white noise (numpy default_rng(1234)) at 10 dB SNR",
        }
    except Exception as error:  # noqa: BLE001
        result["error"] = str(error)[:400]
    return result


def transcribe_generated_audio(result: dict, whisper_model: Path, profile_path: Path) -> None:
    """Attach ASR round-trip WER for every generated chunk of each successful trial."""

    from sora_voice.speech_recognition import WhisperCppTranscriber
    from sora_voice.voice_configuration import load_profile

    if not whisper_model.is_file():
        return
    profile = load_profile(profile_path)
    if not profile.reference_file.is_file():
        return
    transcriber = WhisperCppTranscriber(whisper_model, n_threads=6, language="en")
    try:
        transcriber.load()
        for trial in result.get("trials", []):
            for chunk in trial.get("chunks") or []:
                wav_path = Path(chunk["output"])
                if not wav_path.is_file():
                    continue
                transcript = transcriber.transcribe_file(wav_path)
                wer, edits, words = _word_wer(chunk["text"], transcript.text)
                chunk["asr_roundtrip"] = {
                    "transcript": transcript.text,
                    "wer": round(wer, 4),
                    "word_edits": edits,
                    "reference_words": words,
                    "transcribe_seconds": round(transcript.elapsed_seconds, 2),
                }
    except Exception as error:  # noqa: BLE001
        result["stt_roundtrip_error"] = str(error)[:300]


# --------------------------------------------------------------------------- #
# Markdown rendering
# --------------------------------------------------------------------------- #


def _gpu_text(snap: dict | None) -> str:
    if not snap or not snap.get("gpu"):
        return "n/a"
    return f"{snap['gpu']['used_mib']} MiB used / {snap['gpu']['free_mib']} MiB free"


def render_markdown(result: dict) -> str:
    lines: list[str] = []
    env = result.get("environment", {})
    lines += [
        "# SORA Voice V0 — Feasibility Benchmark",
        "",
        f"Measured: {result.get('measured_at')} on this machine. All numbers below were produced by",
        "`voice/benchmarks/bench_voice.py`; none are estimated or synthesized.",
        "",
        "## Environment",
        "",
        f"- GPU: {env.get('gpu_name', 'n/a')}",
        f"- Torch: {env.get('torch')}; CUDA available: {env.get('cuda_available')}; CUDA device: {env.get('cuda_device')}",
        f"- Python: {env.get('python')}; CPU logical cores: {env.get('cpu_count')}",
        f"- RAM: {env.get('ram_total_gb')} GB total",
        f"- Ollama: {env.get('ollama_version')} at `{OLLAMA}`",
        f"- Reference profile: `{result.get('profile', {}).get('id')}` ({result.get('profile', {}).get('engine')}, {result.get('profile', {}).get('language')})",
        f"- Reference audio: {result.get('profile', {}).get('audio_seconds')} s, SHA-256 `{str(result.get('profile', {}).get('sha256'))[:16]}…`",
        "",
    ]
    mic = result.get("microphone", {})
    lines += ["## Microphone capture (PortAudio)", ""]
    if mic.get("ok"):
        lines += [
            f"- Result: **captured** {mic['capture_seconds']} s from device index {mic.get('default_index', 'default')} at {mic.get('capture_samplerate')} Hz (device opened at {mic.get('device_capture_samplerate')} Hz).",
            f"- RMS level {mic.get('rms')}, peak {mic.get('peak')}, pre-roll {mic.get('preroll_seconds')} s, overflow {mic.get('overflowed')}.",
            f"- Input devices: {', '.join(d['name'] for d in mic.get('input_devices', []))}.",
            "- Raw audio was not persisted.",
        ]
    else:
        lines.append(f"- **Failed:** {mic.get('error')}")
    lines.append("")

    vad = result.get("vad", {})
    lines += ["## Silero VAD (CPU)", ""]
    if vad.get("ok"):
        lines += [
            f"- Model load: {vad['load_seconds']} s; detection median: {vad['detect_seconds_median']} s for {vad['input_audio_seconds']} s audio (RTF {vad['real_time_factor']}).",
            f"- Detected {len(vad['segments'])} speech segment(s), {vad['speech_seconds_detected']} s total: {vad['segments']}.",
            f"- Silence-only false positives: {vad['silence_false_positives']}.",
        ]
    else:
        lines.append(f"- **Failed:** {vad.get('error')}")
    lines.append("")

    stt = result.get("stt", {})
    lines += ["## whisper.cpp STT (CPU)", ""]
    if stt.get("ok"):
        lines += [
            f"- Model: `{Path(stt['model']).name}`; load {stt['load_seconds']} s; threads {stt['threads']}.",
            f"- Clean: {stt['audio_seconds']} s reference transcribed in median {stt['elapsed_seconds_median']} s (RTF {stt['real_time_factor']}), WER **{stt['wer']:.3f}** ({stt['word_edits']} word edits / {stt['reference_words']} words).",
            f"- Clean transcript: “{stt['transcript']}”",
        ]
        noisy = stt.get("noisy_10db")
        if noisy:
            lines += [
                f"- Noisy ({noisy['noise']}): median {noisy['elapsed_seconds_median']} s, WER **{noisy['wer']:.3f}** ({noisy['word_edits']} edits / {noisy['reference_words']} words).",
                f"- Noisy transcript: “{noisy['transcript']}”",
            ]
    else:
        lines.append(f"- **Not measured:** {stt.get('error')}")
    lines.append("")

    lines += [
        "## F5-TTS and Qwen co-residency",
        "",
        "| Trial | Device | Qwen config | TTS load | Chunk 1 gen / audio / RTF | Qwen speed before → resident → while speaking | GPU after TTS load | Outcome |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for trial in result.get("trials", []):
        qwen = trial.get("qwen")
        qwen_text = "none" if not qwen else f"{qwen['model']} num_gpu={qwen.get('num_gpu')}"
        chunks = trial.get("chunks") or []
        first = chunks[0] if chunks else None
        first_text = (
            f"{first['generation_seconds']} s / {first['audio_seconds']} s / {first['rtf']}"
            if first
            else "—"
        )
        q_before = (trial.get("qwen_probe_before_tts") or {}).get("eval_tps")
        q_res = (trial.get("qwen_probe_with_tts_resident") or {}).get("eval_tps")
        q_conc = ((trial.get("concurrent") or {}).get("qwen_probe") or {}).get("eval_tps")
        q_text = "—"
        if qwen:
            q_text = f"{q_before or '—'} → {q_res or '—'} → {q_conc or '—'} tok/s"
        outcome = "OK"
        if trial.get("errors"):
            outcome = "; ".join(error.get("code") or error.get("phase") or "error" for error in trial["errors"])
        elif chunks:
            outcome = f"OK, {len(chunks)} chunk(s)"
        lines.append(
            f"| {trial['name']} | {trial['tts_device']} | {qwen_text} | {trial.get('tts_load_seconds', '—')} s | {first_text} | {q_text} | {_gpu_text(trial.get('after_tts_load'))} | {outcome} |"
        )
    lines += [
        "",
        "### Per-trial detail",
        "",
    ]
    for trial in result.get("trials", []):
        lines += [f"#### {trial['name']}", ""]
        if trial.get("errors"):
            for error in trial["errors"]:
                lines.append(f"- Error in {error.get('phase')}: {error.get('code') or ''} {error.get('message') or error.get('error')}")
        for chunk in trial.get("chunks") or []:
            extra = ""
            if chunk.get("asr_roundtrip"):
                rt = chunk["asr_roundtrip"]
                extra = f"; ASR round-trip WER {rt['wer']:.3f} (“{rt['transcript']}”)"
            lines.append(
                f"- chunk {chunk['index']}: {chunk['generation_seconds']} s to generate {chunk['audio_seconds']} s audio (RTF {chunk['rtf']}){extra}"
            )
        if trial.get("pipeline"):
            p = trial["pipeline"]
            lines.append(
                f"- first-chunk latency {p['first_chunk_latency_seconds']} s; projected gaps {p['projected_gaps_seconds']} s; projected underruns {p['projected_underruns']} ({p['note']})"
            )
        for phase in (
            "baseline",
            "after_qwen_load",
            "after_qwen_swap_unload",
            "after_tts_load",
            "after_tts_synthesis",
            "after_tts_unload",
            "after_qwen_reload",
            "after_qwen_unload",
        ):
            snap = trial.get(phase)
            if snap:
                gpu = snap.get("gpu")
                gpu_text = f"{gpu['used_mib']}/{gpu['free_mib']} MiB used/free" if gpu else "n/a"
                lines.append(f"- {phase}: GPU {gpu_text}; RAM available {snap['ram']['available_gb']} GB")
        if trial.get("torch_after_tts_load"):
            lines.append(f"- torch after TTS load: {trial['torch_after_tts_load']}")
        if trial.get("torch_after_tts_unload"):
            lines.append(f"- torch after TTS unload: {trial['torch_after_tts_unload']}")
        if trial.get("qwen_load"):
            lines.append(f"- Qwen load: {trial['qwen_load']}")
        if trial.get("qwen_probe_before_tts"):
            lines.append(f"- Qwen probe before TTS: {trial['qwen_probe_before_tts']}")
        if trial.get("qwen_probe_with_tts_resident"):
            lines.append(f"- Qwen probe with TTS resident: {trial['qwen_probe_with_tts_resident']}")
        if trial.get("qwen_probe_after_tts"):
            lines.append(f"- Qwen probe after TTS unload/reload: {trial['qwen_probe_after_tts']}")
        if trial.get("concurrent"):
            lines.append(f"- concurrent overlap: {trial['concurrent']}")
        if trial.get("qwen_unload_for_swap"):
            lines.append(f"- Qwen unload before TTS (swap): {trial['qwen_unload_for_swap']}")
        if trial.get("qwen_reload"):
            lines.append(f"- Qwen reload after TTS: {trial['qwen_reload']}")
        if trial.get("qwen_unload"):
            lines.append(f"- Qwen unload: {trial['qwen_unload']}")
        lines.append("")
    if result.get("notes"):
        lines += ["## Notes and limits", ""] + [f"- {note}" for note in result["notes"]] + [""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def _environment() -> dict:
    env: dict = {
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
        "ram_total_gb": ram_gb()["total_gb"],
        "torch": None,
        "cuda_available": None,
        "cuda_device": None,
        "gpu_name": None,
    }
    try:
        import torch

        env["torch"] = torch.__version__
        env["cuda_available"] = bool(torch.cuda.is_available())
        if env["cuda_available"]:
            env["cuda_device"] = torch.cuda.get_device_name(0)
            env["gpu_name"] = torch.cuda.get_device_name(0)
    except Exception as error:  # noqa: BLE001
        env["torch_error"] = str(error)[:200]
    try:
        smi = subprocess.check_output(
            [r"C:\Windows\System32\nvidia-smi.exe", "--query-gpu=name", "--format=csv,noheader"],
            text=True,
            timeout=15,
        ).strip()
        env["gpu_name"] = smi.splitlines()[0] if smi else env.get("gpu_name")
    except Exception:
        pass
    try:
        env["ollama_version"] = http_json("/api/version", timeout=10).get("version")
    except Exception as error:  # noqa: BLE001
        env["ollama_version"] = None
        env["ollama_error"] = str(error)[:200]
    return env


def run_parent(args: argparse.Namespace) -> int:
    from sora_voice.voice_configuration import load_profile

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = load_profile(args.profile)
    import soundfile as sf

    info = sf.info(str(profile.reference_file))
    result: dict = {
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": _environment(),
        "profile": {
            "id": profile.id,
            "engine": profile.engine,
            "checkpoint": profile.checkpoint,
            "language": profile.language,
            "sha256": profile.reference_audio_sha256,
            "audio_seconds": round(info.frames / info.samplerate, 2),
            "samplerate": info.samplerate,
            "license_note": profile.license_note,
        },
        "microphone": measure_microphone(),
        "trials": [],
        "notes": [],
    }
    print(f"[bench] ollama={result['environment'].get('ollama_version')} torch={result['environment'].get('torch')} cuda={result['environment'].get('cuda_available')}")
    try:
        result["vad"] = measure_vad(args.profile)
        print(f"[bench] VAD: {result['vad'].get('detect_seconds_median')} s detect")
    except Exception as error:  # noqa: BLE001
        result["vad"] = {"ok": False, "error": str(error)[:400]}
        print(f"[bench] VAD failed: {error}")
    try:
        result["stt"] = measure_stt(args.profile, Path(args.whisper_model))
        print(f"[bench] STT: {result['stt'].get('real_time_factor')} RTF, WER {result['stt'].get('wer')}")
    except Exception as error:  # noqa: BLE001
        result["stt"] = {"ok": False, "error": str(error)[:400]}
        print(f"[bench] STT failed: {error}")

    configs = [cfg for cfg in DEFAULT_CONFIGS if cfg[0] not in set(args.skip or [])]
    if not result["environment"].get("ollama_version"):
        configs = [cfg for cfg in configs if cfg[2] is None]
        result["notes"].append("Ollama was not reachable during this run, so Qwen co-residency trials were skipped.")
    for name, tts_device, qwen, chunk_set, concurrent, extra in configs:
        spec = {
            "name": name,
            "tts_device": tts_device,
            "qwen": qwen,
            "chunks": chunk_set,
            "concurrent": concurrent,
            "nfe_step": args.nfe_step,
            **extra,
        }
        spec_file = out_dir / f"spec_{name}.json"
        result_file = out_dir / f"result_{name}.json"
        spec_file.write_text(json.dumps(spec), encoding="utf-8")
        if result_file.exists():
            result_file.unlink()
        print(f"[bench] trial {name} ...", flush=True)
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--trial-file",
            str(spec_file),
            "--trial-result",
            str(result_file),
            "--trial-out-dir",
            str(out_dir),
            "--profile",
            str(args.profile),
        ]
        if args.max_chunks is not None:
            command += ["--max-chunks", str(args.max_chunks)]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=args.trial_timeout)
        if result_file.is_file():
            trial = json.loads(result_file.read_text(encoding="utf-8"))
        else:
            trial = {
                "name": name,
                "tts_device": tts_device,
                "qwen": qwen,
                "errors": [{"phase": "child", "code": "NO_RESULT", "message": (completed.stderr or completed.stdout)[-800:]}],
                "chunks": [],
            }
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout).strip().splitlines()[-3:]
            print(f"[bench] trial {name} child exited {completed.returncode}: {' | '.join(tail)}")
        else:
            summary = ""
            if trial.get("chunks"):
                first = trial["chunks"][0]
                summary = f"chunk0 {first['generation_seconds']}s / {first['audio_seconds']}s audio, load {trial.get('tts_load_seconds')}s"
            if trial.get("errors"):
                summary += " errors=" + ";".join(error.get("code") or error.get("phase") or "?" for error in trial["errors"])
            print(f"[bench] trial {name}: {summary or 'no chunks'}")
        result["trials"].append(trial)

    transcribe_generated_audio(result, Path(args.whisper_model), args.profile)
    result["notes"] += [
        "F5-TTS reference voice is a synthetic Windows SAPI recording for the spike; a user-owned or authorized human voice is required for production.",
        "First-time model downloads are setup-time only and are not part of the measured cold load after the weights are cached.",
        "Speech quality was checked only by ASR round-trip WER; no human listening panel or voice-similarity score was run.",
        "CPU numbers come from this laptop's 4-core/8-thread CPU while the desktop was running; other apps will change both RAM and VRAM availability.",
        "Projected gaps assume sequential single-chunk synthesis and immediate playback start; Phase 3 will measure real playback underruns with echo cancellation and barge-in.",
    ]
    json_path = Path(args.json_out)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    markdown = render_markdown(result)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(markdown, encoding="utf-8")
    print(f"[bench] wrote {json_path}")
    if args.report:
        print(f"[bench] wrote {args.report}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE))
    parser.add_argument("--whisper-model", default=str(DEFAULT_WHISPER))
    parser.add_argument("--out-dir", default=str(Path(__file__).resolve().parent / "out"))
    parser.add_argument("--json-out", default=str(ROOT / "docs" / "benchmarks" / "voice-v0-results.json"))
    parser.add_argument("--report", default=str(ROOT / "docs" / "benchmarks" / "voice-v0-benchmark.md"))
    parser.add_argument("--skip", action="append", default=[], help="trial name to skip (repeatable)")
    parser.add_argument("--max-chunks", type=int, default=None)
    parser.add_argument("--nfe-step", type=int, default=32)
    parser.add_argument("--trial-timeout", type=int, default=600)
    parser.add_argument("--trial-file", help=argparse.SUPPRESS)
    parser.add_argument("--trial-result", help=argparse.SUPPRESS)
    parser.add_argument("--trial-out-dir", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.trial_file:
        spec = json.loads(Path(args.trial_file).read_text(encoding="utf-8"))
        trial = run_trial(
            spec,
            Path(args.trial_out_dir),
            Path(args.profile),
            max_chunks=args.max_chunks,
        )
        Path(args.trial_result).write_text(json.dumps(trial, indent=2, ensure_ascii=False), encoding="utf-8")
        encoded = base64.b64encode(json.dumps({"trial": spec["name"], "errors": len(trial.get("errors", []))}).encode()).decode()
        print("TRIAL_DONE " + encoded)
        return 0
    return run_parent(args)


if __name__ == "__main__":
    sys.exit(main())
