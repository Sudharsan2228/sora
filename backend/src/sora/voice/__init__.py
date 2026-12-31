"""Phase 3 voice subsystem for SORA Core.

This package never imports the voice worker's Python package (which runs in a
separate Python 3.12 environment with Torch). Core talks to the worker only
through the authenticated loopback JSON-lines RPC in :mod:`.worker_client`.
"""

from sora.voice.chunking import SpeechChunker
from sora.voice.worker_client import (
    PROTOCOL_VERSION,
    VoiceWorkerClient,
    VoiceWorkerError,
)

__all__ = [
    "PROTOCOL_VERSION",
    "SpeechChunker",
    "VoiceWorkerClient",
    "VoiceWorkerError",
]
