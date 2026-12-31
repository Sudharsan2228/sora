"""SORA Voice Worker (Phase 3 Voice MVP).

This package is intentionally separate from the Core environment: it owns the
heavy Torch / F5-TTS / Silero / whisper.cpp dependencies and imports no Core
engine modules. It exposes an authenticated loopback JSON-lines RPC service
used by the Core for capture, streaming recognition, chunked synthesis,
playback, barge-in and optional wake-word detection.
"""

__version__ = "0.2.0"
