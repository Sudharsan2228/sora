"""SORA Voice Worker (Phase V0 feasibility spike).

This package is intentionally separate from the Core environment: it owns the
heavy Torch / F5-TTS / Silero / whisper.cpp dependencies and imports no Core
engine modules. V0 implements the pieces needed to measure the voice stack;
the JSON-RPC worker service and playback/interruption loop arrive in Phase 3.
"""

__version__ = "0.1.0"
