# SORA Voice V0 — Feasibility Benchmark

Measured: 2026-12-31T07:35:09+00:00 on this machine. All numbers below were produced by
`voice/benchmarks/bench_voice.py`; none are estimated or synthesized.

## Environment

- GPU: NVIDIA GeForce RTX 3050 6GB Laptop GPU
- Torch: 2.9.1+cu130; CUDA available: True; CUDA device: NVIDIA GeForce RTX 3050 6GB Laptop GPU
- Python: 3.12.16; CPU logical cores: 8
- RAM: 25.44 GB total
- Ollama: 0.40.26 at `http://127.0.0.1:11434`
- Reference profile: `voice_spike` (f5_tts, en)
- Reference audio: 10.23 s, SHA-256 `15ea7dbcbe30f88d…`

## Microphone capture (PortAudio)

- Result: **captured** 1.0 s from device index 0 at 16000 Hz (device opened at 16000 Hz).
- RMS level 1e-05, peak 0.0, pre-roll 0.512 s, overflow False.
- Input devices: Microsoft Sound Mapper - Input, Microphone Array (Realtek(R) Au, Primary Sound Capture Driver, Microphone Array (Realtek(R) Audio), Microphone Array (Realtek(R) Audio), Headset (@System32\drivers\bthhfenum.sys,#2;%1 Hands-Free%0
;(Future 50)), Headset (@System32\drivers\bthhfenum.sys,#2;%1 Hands-Free%0
;(Airdopes Alpha)), Headset (@System32\drivers\bthhfenum.sys,#2;%1 Hands-Free%0
;(Buds 2r)), Microphone (Realtek HD Audio Mic input), PC Speaker (Realtek HD Audio 2nd output with HAP), Stereo Mix (Realtek HD Audio Stereo input), PC Speaker (Realtek HD Audio output with HAP), Microphone Array (Realtek HD Audio Mic Array input), Headset (@System32\drivers\bthhfenum.sys,#2;%1 Hands-Free%0
;(SnapUp Boom X2)), Input (), Input (@System32\drivers\bthhfenum.sys,#4;%1 Hands-Free HF Audio%0
;(V2030)).
- Raw audio was not persisted.

## Silero VAD (CPU)

- Model load: 0.08 s; detection median: 0.153 s for 11.48 s audio (RTF 0.0134).
- Detected 3 speech segment(s), 8.19 s total: [{'start_seconds': 0.53, 'end_seconds': 2.58, 'duration_seconds': 2.05}, {'start_seconds': 3.25, 'end_seconds': 5.9, 'duration_seconds': 2.66}, {'start_seconds': 6.61, 'end_seconds': 10.1, 'duration_seconds': 3.49}].
- Silence-only false positives: 0.

## whisper.cpp STT (CPU)

- Model: `ggml-base.en.bin`; load 0.33 s; threads 6.
- Clean: 10.23 s reference transcribed in median 0.8 s (RTF 0.079), WER **0.000** (0 word edits / 23 words).
- Clean transcript: “Sora voice feasibility check. The quick brown fox jumps over the lazy dog. Please confirm that this reference recording is clear and natural.”
- Noisy (deterministic white noise (numpy default_rng(1234)) at 10 dB SNR): median 0.8 s, WER **0.087** (2 edits / 23 words).
- Noisy transcript: “Sora voice feasibility check. The quick ground box jumps over the lazy dog. Please confirm that this reference recording is clear and natural.”

## F5-TTS and Qwen co-residency

| Trial | Device | Qwen config | TTS load | Chunk 1 gen / audio / RTF | Qwen speed before → resident → while speaking | GPU after TTS load | Outcome |
|---|---|---|---|---|---|---|---|
| tts_gpu_alone | cuda | none | 3.94 s | 4.8 s / 3.02 s / 1.591 | — | 1446 MiB used / 4556 MiB free | OK, 3 chunk(s) |
| tts_cpu_alone | cpu | none | 3.07 s | 189.39 s / 3.02 s / 62.74 | — | 698 MiB used / 5304 MiB free | OK, 1 chunk(s) |
| qwen9b_n22_plus_f5gpu | cuda | qwen3.5:9b num_gpu=22 | 3.59 s | 4.88 s / 3.02 s / 1.615 | 13.3 → 13.6 → 5.5 tok/s | 4607 MiB used / 1395 MiB free | OK, 1 chunk(s) |
| qwen9b_n16_plus_f5gpu | cuda | qwen3.5:9b num_gpu=16 | 3.31 s | 5.04 s / 3.02 s / 1.668 | 10.3 → 10.1 → 8.3 tok/s | 4464 MiB used / 1538 MiB free | OK, 1 chunk(s) |
| qwen4b_default_plus_f5gpu | cuda | qwen3.5:4b num_gpu=None | 3.08 s | 4.87 s / 3.02 s / 1.615 | 47.2 → 47.9 → 21.6 tok/s | 4647 MiB used / 1355 MiB free | OK, 1 chunk(s) |
| qwen4b_n20_plus_f5gpu | cuda | qwen3.5:4b num_gpu=20 | 2.93 s | 4.88 s / 3.02 s / 1.616 | 22.5 → 22.1 → 14.1 tok/s | 3454 MiB used / 2548 MiB free | OK, 1 chunk(s) |
| qwen9b_n22_swap_f5gpu | cuda | qwen3.5:9b num_gpu=22 | 2.83 s | 4.87 s / 3.02 s / 1.612 | 14.0 → — → — tok/s | 1276 MiB used / 4726 MiB free | OK, 1 chunk(s) |
| qwen4b_gpu_plus_tts_cpu | cpu | qwen3.5:4b num_gpu=None | 2.07 s | 184.77 s / 3.02 s / 61.208 | 47.4 → 45.9 → 45.2 tok/s | 4455 MiB used / 1547 MiB free | OK, 1 chunk(s) |

### Per-trial detail

#### tts_gpu_alone

- chunk 0: 4.8 s to generate 3.02 s audio (RTF 1.591); ASR round-trip WER 0.000 (“Good evening, I am Sora your local assistant.”)
- chunk 1: 5.52 s to generate 5.45 s audio (RTF 1.012); ASR round-trip WER 0.077 (“Everything I say is generated on this computer. So your conversation stay private.”)
- chunk 2: 5.89 s to generate 6.63 s audio (RTF 0.888); ASR round-trip WER 0.000 (“When you ask a question, I think it through, check my answer. And reply in a clear and natural voice.”)
- first-chunk latency 4.8 s; projected gaps [2.5, 2.94] s; projected underruns 2 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 625/5377 MiB used/free; RAM available 14.97 GB
- after_tts_load: GPU 1446/4556 MiB used/free; RAM available 13.67 GB
- after_tts_synthesis: GPU 1594/4408 MiB used/free; RAM available 12.64 GB
- after_tts_unload: GPU 770/5232 MiB used/free; RAM available 12.63 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 738.0, 'reserved_mb': 763.4, 'torch_free_mb': 4627.4, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 9.8, 'reserved_mb': 27.3, 'torch_free_mb': 5336.2, 'torch_total_mb': 6441.9}

#### tts_cpu_alone

- chunk 0: 189.39 s to generate 3.02 s audio (RTF 62.74); ASR round-trip WER 0.125 (“Good evening, I am SOAR, your local assistant.”)
- first-chunk latency 189.39 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 625/5377 MiB used/free; RAM available 14.91 GB
- after_tts_load: GPU 698/5304 MiB used/free; RAM available 12.68 GB
- after_tts_synthesis: GPU 800/5202 MiB used/free; RAM available 13.08 GB
- after_tts_unload: GPU 800/5202 MiB used/free; RAM available 13.19 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 0.0, 'reserved_mb': 0.0, 'torch_free_mb': 5403.3, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 0.0, 'reserved_mb': 0.0, 'torch_free_mb': 5403.3, 'torch_total_mb': 6441.9}

#### qwen9b_n22_plus_f5gpu

- chunk 0: 4.88 s to generate 3.02 s audio (RTF 1.615); ASR round-trip WER 0.000 (“Good evening, I am Sora your local assistant.”)
- first-chunk latency 4.88 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 719/5283 MiB used/free; RAM available 15.28 GB
- after_qwen_load: GPU 4572/1430 MiB used/free; RAM available 11.89 GB
- after_tts_load: GPU 4607/1395 MiB used/free; RAM available 9.63 GB
- after_tts_synthesis: GPU 4719/1283 MiB used/free; RAM available 9.16 GB
- after_tts_unload: GPU 4533/1469 MiB used/free; RAM available 9.38 GB
- after_qwen_unload: GPU 735/5267 MiB used/free; RAM available 13.89 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 738.0, 'reserved_mb': 763.4, 'torch_free_mb': 4627.4, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 9.8, 'reserved_mb': 27.3, 'torch_free_mb': 5084.5, 'torch_total_mb': 6441.9}
- Qwen load: {'load_seconds': 12.35, 'reply': 'ready', 'tokens': 2, 'eval_tps': 18.1}
- Qwen probe before TTS: {'total_seconds': 6.14, 'tokens': 70, 'eval_tps': 13.3, 'ttft_seconds': 0.818, 'prompt_tokens': 30}
- Qwen probe with TTS resident: {'total_seconds': 5.51, 'tokens': 70, 'eval_tps': 13.6, 'ttft_seconds': 0.169, 'prompt_tokens': 30}
- concurrent overlap: {'qwen_probe': {'total_seconds': 20.51, 'tokens': 70, 'eval_tps': 5.5, 'ttft_seconds': 7.735, 'prompt_tokens': 30}, 'tts': {'generation_seconds': 15.7, 'audio_seconds': 6.05, 'rtf': 2.596}, 'note': "Both calls overlapped: TTS generation in a Python thread, Qwen generation in Ollama's runner."}
- Qwen unload: {'unloaded': True, 'seconds': 2.76}

#### qwen9b_n16_plus_f5gpu

- chunk 0: 5.04 s to generate 3.02 s audio (RTF 1.668); ASR round-trip WER 0.000 (“Good evening, I am Sora your local assistant.”)
- first-chunk latency 5.04 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 590/5412 MiB used/free; RAM available 15.99 GB
- after_qwen_load: GPU 3643/2359 MiB used/free; RAM available 11.46 GB
- after_tts_load: GPU 4464/1538 MiB used/free; RAM available 10.01 GB
- after_tts_synthesis: GPU 4576/1426 MiB used/free; RAM available 9.04 GB
- after_tts_unload: GPU 3788/2214 MiB used/free; RAM available 9.44 GB
- after_qwen_unload: GPU 735/5267 MiB used/free; RAM available 14.2 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 738.0, 'reserved_mb': 763.4, 'torch_free_mb': 4627.4, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 9.8, 'reserved_mb': 27.3, 'torch_free_mb': 5336.2, 'torch_total_mb': 6441.9}
- Qwen load: {'load_seconds': 5.99, 'reply': 'ready', 'tokens': 2, 'eval_tps': 21.4}
- Qwen probe before TTS: {'total_seconds': 7.77, 'tokens': 70, 'eval_tps': 10.3, 'ttft_seconds': 0.95, 'prompt_tokens': 30}
- Qwen probe with TTS resident: {'total_seconds': 7.24, 'tokens': 70, 'eval_tps': 10.1, 'ttft_seconds': 0.281, 'prompt_tokens': 30}
- concurrent overlap: {'qwen_probe': {'total_seconds': 8.7, 'tokens': 70, 'eval_tps': 8.3, 'ttft_seconds': 0.28, 'prompt_tokens': 30}, 'tts': {'generation_seconds': 7.86, 'audio_seconds': 6.05, 'rtf': 1.299}, 'note': "Both calls overlapped: TTS generation in a Python thread, Qwen generation in Ollama's runner."}
- Qwen unload: {'unloaded': True, 'seconds': 1.55}

#### qwen4b_default_plus_f5gpu

- chunk 0: 4.87 s to generate 3.02 s audio (RTF 1.615); ASR round-trip WER 0.000 (“Good evening, I am Sora your local assistant.”)
- first-chunk latency 4.87 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 590/5412 MiB used/free; RAM available 16.09 GB
- after_qwen_load: GPU 4567/1435 MiB used/free; RAM available 14.91 GB
- after_tts_load: GPU 4647/1355 MiB used/free; RAM available 12.56 GB
- after_tts_synthesis: GPU 4817/1185 MiB used/free; RAM available 11.66 GB
- after_tts_unload: GPU 4576/1426 MiB used/free; RAM available 11.76 GB
- after_qwen_unload: GPU 600/5402 MiB used/free; RAM available 14.01 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 738.0, 'reserved_mb': 763.4, 'torch_free_mb': 4627.4, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 9.8, 'reserved_mb': 27.3, 'torch_free_mb': 5084.0, 'torch_total_mb': 6441.9}
- Qwen load: {'load_seconds': 5.77, 'reply': 'ready', 'tokens': 2, 'eval_tps': 69.9}
- Qwen probe before TTS: {'total_seconds': 1.28, 'tokens': 51, 'eval_tps': 47.2, 'ttft_seconds': 0.165, 'prompt_tokens': 30}
- Qwen probe with TTS resident: {'total_seconds': 1.83, 'tokens': 70, 'eval_tps': 47.9, 'ttft_seconds': 0.052, 'prompt_tokens': 30}
- concurrent overlap: {'qwen_probe': {'total_seconds': 2.51, 'tokens': 51, 'eval_tps': 21.6, 'ttft_seconds': 0.093, 'prompt_tokens': 30}, 'tts': {'generation_seconds': 7.2, 'audio_seconds': 6.05, 'rtf': 1.19}, 'note': "Both calls overlapped: TTS generation in a Python thread, Qwen generation in Ollama's runner."}
- Qwen unload: {'unloaded': True, 'seconds': 1.23}

#### qwen4b_n20_plus_f5gpu

- chunk 0: 4.88 s to generate 3.02 s audio (RTF 1.616); ASR round-trip WER 0.000 (“Good evening, I am Sora your local assistant.”)
- first-chunk latency 4.88 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 455/5547 MiB used/free; RAM available 15.99 GB
- after_qwen_load: GPU 2634/3368 MiB used/free; RAM available 13.1 GB
- after_tts_load: GPU 3454/2548 MiB used/free; RAM available 11.55 GB
- after_tts_synthesis: GPU 3566/2436 MiB used/free; RAM available 10.61 GB
- after_tts_unload: GPU 2778/3224 MiB used/free; RAM available 10.97 GB
- after_qwen_unload: GPU 600/5402 MiB used/free; RAM available 14.08 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 738.0, 'reserved_mb': 763.4, 'torch_free_mb': 4627.4, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 9.8, 'reserved_mb': 27.3, 'torch_free_mb': 5336.2, 'torch_total_mb': 6441.9}
- Qwen load: {'load_seconds': 3.92, 'reply': 'ready', 'tokens': 2, 'eval_tps': 37.8}
- Qwen probe before TTS: {'total_seconds': 2.79, 'tokens': 51, 'eval_tps': 22.5, 'ttft_seconds': 0.496, 'prompt_tokens': 30}
- Qwen probe with TTS resident: {'total_seconds': 2.48, 'tokens': 51, 'eval_tps': 22.1, 'ttft_seconds': 0.12, 'prompt_tokens': 30}
- concurrent overlap: {'qwen_probe': {'total_seconds': 5.15, 'tokens': 70, 'eval_tps': 14.1, 'ttft_seconds': 0.165, 'prompt_tokens': 30}, 'tts': {'generation_seconds': 7.43, 'audio_seconds': 6.05, 'rtf': 1.229}, 'note': "Both calls overlapped: TTS generation in a Python thread, Qwen generation in Ollama's runner."}
- Qwen unload: {'unloaded': True, 'seconds': 1.19}

#### qwen9b_n22_swap_f5gpu

- chunk 0: 4.87 s to generate 3.02 s audio (RTF 1.612); ASR round-trip WER 0.000 (“Good evening, I am Sora your local assistant.”)
- first-chunk latency 4.87 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 455/5547 MiB used/free; RAM available 15.95 GB
- after_qwen_load: GPU 4308/1694 MiB used/free; RAM available 12.26 GB
- after_qwen_swap_unload: GPU 455/5547 MiB used/free; RAM available 15.97 GB
- after_tts_load: GPU 1276/4726 MiB used/free; RAM available 14.57 GB
- after_tts_synthesis: GPU 1388/4614 MiB used/free; RAM available 13.65 GB
- after_tts_unload: GPU 4452/1550 MiB used/free; RAM available 9.87 GB
- after_qwen_reload: GPU 5240/762 MiB used/free; RAM available 9.97 GB
- after_qwen_unload: GPU 600/5402 MiB used/free; RAM available 13.72 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 738.0, 'reserved_mb': 763.4, 'torch_free_mb': 4627.4, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 9.8, 'reserved_mb': 27.3, 'torch_free_mb': 5336.2, 'torch_total_mb': 6441.9}
- Qwen load: {'load_seconds': 5.94, 'reply': 'ready', 'tokens': 2, 'eval_tps': 24.8}
- Qwen probe before TTS: {'total_seconds': 5.75, 'tokens': 70, 'eval_tps': 14.0, 'ttft_seconds': 0.704, 'prompt_tokens': 30}
- Qwen probe after TTS unload/reload: {'total_seconds': 5.76, 'tokens': 70, 'eval_tps': 14.0, 'ttft_seconds': 0.717, 'prompt_tokens': 30}
- Qwen unload before TTS (swap): {'unloaded': True, 'seconds': 1.15}
- Qwen reload after TTS: {'load_seconds': 5.69, 'reply': 'ready', 'tokens': 2, 'eval_tps': 26.6}
- Qwen unload: {'unloaded': True, 'seconds': 1.68}

#### qwen4b_gpu_plus_tts_cpu

- chunk 0: 184.77 s to generate 3.02 s audio (RTF 61.208); ASR round-trip WER 0.125 (“Good evening, I am SOAR, your local assistant.”)
- first-chunk latency 184.77 s; projected gaps [] s; projected underruns 0 (Projected sequential pipeline: first chunk plays when ready; later chunks synthesize while earlier audio plays.)
- baseline: GPU 4455/1547 MiB used/free; RAM available 14.76 GB
- after_qwen_load: GPU 4455/1547 MiB used/free; RAM available 14.86 GB
- after_tts_load: GPU 4455/1547 MiB used/free; RAM available 12.53 GB
- after_tts_synthesis: GPU 4536/1466 MiB used/free; RAM available 12.68 GB
- after_tts_unload: GPU 4532/1470 MiB used/free; RAM available 12.71 GB
- after_qwen_unload: GPU 555/5447 MiB used/free; RAM available 14.04 GB
- torch after TTS load: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 0.0, 'reserved_mb': 0.0, 'torch_free_mb': 5183.0, 'torch_total_mb': 6441.9}
- torch after TTS unload: {'cuda_available': True, 'device': 'NVIDIA GeForce RTX 3050 6GB Laptop GPU', 'allocated_mb': 0.0, 'reserved_mb': 0.0, 'torch_free_mb': 5218.3, 'torch_total_mb': 6441.9}
- Qwen load: {'load_seconds': 0.39, 'reply': 'ready', 'tokens': 2, 'eval_tps': 78.3}
- Qwen probe before TTS: {'total_seconds': 1.57, 'tokens': 70, 'eval_tps': 47.4, 'ttft_seconds': 0.054, 'prompt_tokens': 30}
- Qwen probe with TTS resident: {'total_seconds': 1.93, 'tokens': 70, 'eval_tps': 45.9, 'ttft_seconds': 0.366, 'prompt_tokens': 30}
- concurrent overlap: {'qwen_probe': {'total_seconds': 1.21, 'tokens': 51, 'eval_tps': 45.2, 'ttft_seconds': 0.063, 'prompt_tokens': 30}, 'tts': {'generation_seconds': 244.61, 'audio_seconds': 6.05, 'rtf': 40.444}, 'note': "Both calls overlapped: TTS generation in a Python thread, Qwen generation in Ollama's runner."}
- Qwen unload: {'unloaded': True, 'seconds': 1.25}

## Notes and limits

- F5-TTS reference voice is a synthetic Windows SAPI recording for the spike; a user-owned or authorized human voice is required for production.
- First-time model downloads are setup-time only and are not part of the measured cold load after the weights are cached.
- Speech quality was checked only by ASR round-trip WER; no human listening panel or voice-similarity score was run.
- CPU numbers come from this laptop's 4-core/8-thread CPU while the desktop was running; other apps will change both RAM and VRAM availability.
- Projected gaps assume sequential single-chunk synthesis and immediate playback start; Phase 3 will measure real playback underruns with echo cancellation and barge-in.
- The qwen4b_gpu_plus_tts_cpu trial was re-run separately after the original parent benchmark timed out at 600 s while waiting for CPU TTS; the result file was produced with the same spec and max-chunks=1 and merged here. The top-level microphone/VAD/STT measurements were re-run with the same harness functions and profile.
