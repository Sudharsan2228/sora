from __future__ import annotations

import pytest

from sora.voice.chunking import SpeechChunker, clean_for_speech


def test_chunker_waits_for_a_natural_boundary_then_emits() -> None:
    chunker = SpeechChunker(max_chars=120, min_chars=12)
    assert chunker.feed("Hello") == []
    assert chunker.feed(" there.") == ["Hello there."]
    assert chunker.pending == ""


def test_chunker_merges_tiny_fragments() -> None:
    chunker = SpeechChunker(max_chars=120, min_chars=12)
    assert chunker.feed("Hi. ") == []
    assert chunker.feed("This is a complete sentence.") == ["Hi. This is a complete sentence."]


def test_chunker_splits_sentences_but_keeps_the_tail_buffered() -> None:
    chunker = SpeechChunker(max_chars=120, min_chars=10)
    out = chunker.feed("This is one complete sentence. Another sentence follows")
    assert out == ["This is one complete sentence."]
    assert chunker.pending == " Another sentence follows"
    assert chunker.flush() == ["Another sentence follows"]
    assert chunker.flush() == []


def test_chunker_splits_long_text_on_clause_or_word_boundaries() -> None:
    chunker = SpeechChunker(max_chars=48, min_chars=10)
    text = (
        "This is a deliberately long clause without any full stop, and then it keeps "
        "going for a while before ending with a final sentence."
    )
    emitted = chunker.feed(text)
    emitted.extend(chunker.flush())
    assert len(emitted) >= 2
    assert all(0 < len(chunk) <= 48 for chunk in emitted)
    assert " ".join(emitted) == " ".join(text.split())


def test_chunker_newlines_are_boundaries_once_enough_text_exists() -> None:
    chunker = SpeechChunker(max_chars=120, min_chars=12)
    assert chunker.feed("Short line\n") == []
    out = chunker.feed("Second line is long enough.\nThird line")
    assert out == ["Short line Second line is long enough."]
    assert chunker.flush() == ["Third line"]


def test_clean_for_speech_strips_markdown_but_keeps_words() -> None:
    raw = "## Title\n- [docs](https://example.com) and `code` **bold**\n1. item → next"
    cleaned = clean_for_speech(raw)
    assert "Title" in cleaned
    assert "docs and code bold" in cleaned
    assert "item to next" in cleaned
    for mark in ("##", "[", "]", "`", "**", "https://"):
        assert mark not in cleaned


def test_chunker_reset_discards_pending_text() -> None:
    chunker = SpeechChunker()
    chunker.feed("Unfinished text with no stop")
    assert chunker.pending
    chunker.reset()
    assert chunker.pending == ""
    assert chunker.feed("A new complete sentence.") == ["A new complete sentence."]


@pytest.mark.parametrize("kwargs", [{"max_chars": 10}, {"max_chars": 40, "min_chars": 50}, {"max_chars": 40, "first_min_chars": 99}])
def test_chunker_rejects_invalid_configuration(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        SpeechChunker(**kwargs)
