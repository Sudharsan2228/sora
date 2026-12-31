"""Deterministic streaming text chunker for F5-TTS chunk pipelining.

The language model streams small token deltas. Speech synthesis works best on
complete phrases: this chunker emits a chunk as soon as a natural boundary
(sentence end or paragraph break) is present and the chunk has enough content
to sound natural, merges tiny fragments, splits overly long sentences at
clause or word boundaries, and never rewrites meaning. It performs no
reasoning and only strips markdown decoration that should not be read aloud.
"""

from __future__ import annotations

import re

_BOUNDARY = re.compile(r'[.!?](?:["\')\]]+)?(?=\s|$)|\n+')
_SOFT_BREAK = re.compile(r"[,;:—–]\s+")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_FENCE = re.compile(r"`{3}[a-zA-Z0-9_+-]*|`{3}")
_MD_MARKS = re.compile(r"[*_`#>]+")
_BULLET = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")
_SPACE = re.compile(r"\s+")


def clean_for_speech(text: str) -> str:
    """Make text speakable without changing its meaning or punctuation."""

    value = _MD_FENCE.sub(" ", text)
    value = _MD_LINK.sub(r"\1", value)
    value = _BULLET.sub(" ", value)
    value = _MD_MARKS.sub("", value)
    value = value.replace("→", " to ").replace("•", " ")
    value = _SPACE.sub(" ", value)
    return value.strip()


class SpeechChunker:
    def __init__(self, *, max_chars: int = 220, min_chars: int = 24, first_min_chars: int | None = None) -> None:
        if max_chars < 20:
            raise ValueError("max_chars must be at least 20")
        if not 0 <= min_chars <= max_chars:
            raise ValueError("min_chars must be between 0 and max_chars")
        self.max_chars = max_chars
        self.min_chars = min_chars
        self.first_min_chars = min_chars if first_min_chars is None else first_min_chars
        if not 0 <= self.first_min_chars <= max_chars:
            raise ValueError("first_min_chars must be between 0 and max_chars")
        self._buffer = ""
        self._emitted_any = False

    @property
    def pending(self) -> str:
        return self._buffer

    def feed(self, delta: str) -> list[str]:
        if delta:
            self._buffer += delta
        return self._drain(final=False)

    def flush(self) -> list[str]:
        return self._drain(final=True)

    def reset(self) -> None:
        self._buffer = ""
        self._emitted_any = False

    # -- internals -----------------------------------------------------------

    def _threshold(self) -> int:
        return self.min_chars if self._emitted_any else max(self.min_chars, self.first_min_chars)

    def _drain(self, *, final: bool) -> list[str]:
        out: list[str] = []
        while True:
            cut = self._find_cut(final=final)
            if cut <= 0:
                break
            piece, self._buffer = self._buffer[:cut], self._buffer[cut:]
            self._emit(piece, out)
            if final and not self._buffer.strip():
                self._buffer = ""
                break
        if final and self._buffer:
            self._buffer = ""
        return out

    def _emit(self, piece: str, out: list[str]) -> None:
        cleaned = clean_for_speech(piece)
        if not cleaned:
            return
        if len(cleaned) <= self.max_chars:
            out.append(cleaned)
            self._emitted_any = True
            return
        for part in _split_long(cleaned, self.max_chars):
            if part:
                out.append(part)
                self._emitted_any = True

    def _find_cut(self, *, final: bool) -> int:
        text = self._buffer
        if not text.strip():
            return -1 if not final else 0
        threshold = self._threshold()
        # 1. Natural boundary once there is enough speakable material.
        for match in _BOUNDARY.finditer(text):
            end = match.end()
            if match.group(0).startswith("\n"):
                # A newline inside a long paragraph only counts when enough text
                # has accumulated; it is a softer boundary than a full stop.
                if len(clean_for_speech(text[:end])) >= threshold:
                    return end
                continue
            if len(clean_for_speech(text[:end])) >= threshold:
                return end
        if final:
            return len(text)
        # 2. Overflow: split at a clause or word boundary within max_chars.
        if len(text) > self.max_chars:
            window = text[: self.max_chars + 1]
            cut = _soft_cut(window, self.max_chars)
            if cut > 0 and len(clean_for_speech(text[:cut])) >= min(self.min_chars, 8):
                return cut
        return -1


def _soft_cut(window: str, limit: int) -> int:
    """Best cut position <= limit at punctuation, else whitespace."""

    best = -1
    for match in _SOFT_BREAK.finditer(window):
        if match.end() <= limit:
            best = match.end()
    if best > 0:
        return best
    space = window.rfind(" ", 0, limit + 1)
    return space if space > 0 else limit


def _split_long(text: str, max_chars: int) -> list[str]:
    parts: list[str] = []
    remaining = text.strip()
    while len(remaining) > max_chars:
        window = remaining[: max_chars + 1]
        cut = _soft_cut(window, max_chars)
        if cut <= 0:
            cut = max_chars
        piece = remaining[:cut].strip()
        if piece:
            parts.append(piece)
        remaining = remaining[cut:].lstrip()
    if remaining:
        parts.append(remaining)
    return parts


__all__ = ["SpeechChunker", "clean_for_speech"]
