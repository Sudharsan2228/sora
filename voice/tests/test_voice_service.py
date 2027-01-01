"""Behavioural tests for the Voice Worker pipeline driven by injected fakes."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from fakes import (
    FakeSynthesizer,
    Harness,
    make_profile,
    silence_block,
    speech_block,
    wait_until,
)
from sora_voice import rpc
from sora_voice.voice_service import WorkerConfig


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Listening / transcription
# --------------------------------------------------------------------------- #

def test_click_finishes_valid_capture_and_ignores_blank_audio(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            await h.feed(speech_block(10))
            assert (await h.service.handle_command(rpc.CMD_CAPTURE_FINISH, {}))["result"] == "submitted"
            final = await h.wait_for("transcript.final")
            assert final["speech_ms"] >= 250
            h.transcriber.text = "[BLANK_AUDIO]"
            start = h.mark()
            await h.feed(speech_block(10))
            await h.feed(silence_block(16))
            await h.wait_for("state.changed", since=start, state="listening")
            assert not h.named("transcript.final", since=start)
            assert (await h.service.handle_command(rpc.CMD_CAPTURE_FINISH, {}))["result"] == "stopped"
            assert not h.service.session_active
        finally:
            await h.stop()

    run(scenario())


def test_normal_utterance_streams_partial_then_final_transcript(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path, partial_transcripts=True, partial_interval_seconds=2.0)
        try:
            await h.start()
            assert h.transcriber.loaded and h.vad.loaded
            start = h.mark()
            await h.feed(speech_block(5))
            await h.feed(speech_block(27))
            await asyncio.sleep(0.40)
            await h.feed(speech_block(1))
            partial = await h.wait_for("transcript.partial", since=start)
            assert partial["text"] == "hello sora"
            assert partial["utterance_id"] == "utt_1"
            await h.feed(silence_block(16))
            final = await h.wait_for("transcript.final", since=start)
            assert final["text"] == "hello sora"
            assert final["utterance_id"] == "utt_1"
            assert final["speech_ms"] > 1000
            assert final["audio_seconds"] > 1.0
            assert final["elapsed_seconds"] == 0.02
            events = [name for name, _ in h.events[start:]]
            assert "audio.level" in events
            assert events.index("transcript.partial") < events.index("transcript.final")
            states = [p["state"] for p in h.named("state.changed", since=start)]
            assert states == ["transcribing", "listening"]
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["partials_emitted"] == 1
            assert metrics["metrics"]["utterances_finalized"] == 1
            assert metrics["metrics"]["transcription_seconds_total"] == pytest.approx(0.02)
            # No raw microphone audio is written anywhere by the service.
            written = [p.name for p in tmp_path.rglob("*") if p.is_file() and p.suffix == ".wav"]
            assert written == ["reference.wav"]
        finally:
            await h.stop()

    run(scenario())


def test_final_transcript_never_overlaps_inflight_partial(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path, partial_transcripts=True, partial_interval_seconds=0.05)
        try:
            await h.start()
            state_lock = threading.Lock()
            active = 0
            max_active = 0
            calls: list[int] = []
            original = h.transcriber.transcribe

            def slow_transcribe(audio: np.ndarray, sample_rate: int) -> Any:
                nonlocal active, max_active
                with state_lock:
                    active += 1
                    max_active = max(max_active, active)
                    calls.append(int(audio.size))
                    call_number = len(calls)
                try:
                    # Keep the partial transcription in flight while the final
                    # utterance arrives, reproducing the real worker race.
                    time.sleep(0.25 if call_number == 1 else 0.02)
                finally:
                    with state_lock:
                        active -= 1
                return original(audio, sample_rate)

            h.transcriber.transcribe = slow_transcribe  # type: ignore[method-assign]
            start = h.mark()
            await h.feed(speech_block(5))
            await h.feed(speech_block(27))
            # The first partial is allowed only after ~0.35 s of speech.
            await asyncio.sleep(0.36)
            await h.feed(speech_block(1))
            await wait_until(lambda: len(calls) >= 1, timeout=2.0)
            await h.feed(speech_block(1))
            await h.feed(silence_block(16))
            final = await h.wait_for("transcript.final", since=start, timeout=4.0)
            assert final["text"] == "hello sora"
            assert final["utterance_id"] == "utt_1"
            assert len(calls) == 2
            assert max_active == 1
            # The stale partial was awaited for safety but discarded, so only
            # the final transcript is published for this utterance.
            assert h.named("transcript.partial", since=start) == []
            assert h.named("transcript.final", since=start)[-1]["text"] == "hello sora"
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["partials_emitted"] == 0
        finally:
            await h.stop()

    run(scenario())


def test_silence_never_produces_a_transcript(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            await h.feed(silence_block(80))
            await asyncio.sleep(0.05)
            assert h.named("transcript.final", since=start) == []
            assert h.named("transcript.partial", since=start) == []
            assert h.transcriber.calls == []
            assert h.service.state == "listening"
        finally:
            await h.stop()

    run(scenario())


def test_short_blip_does_not_trigger_transcription(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            await h.feed(speech_block(3))
            await h.feed(silence_block(20))
            await asyncio.sleep(0.05)
            assert h.named("transcript.final", since=start) == []
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["utterances_finalized"] == 0
        finally:
            await h.stop()

    run(scenario())


def test_two_utterances_in_one_session_get_ordered_ids(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            for _ in range(2):
                await h.feed(speech_block(12))
                await h.feed(silence_block(16))
            await h.wait_for("transcript.final", since=start, utterance_id="utt_2")
            finals = h.named("transcript.final", since=start)
            assert [item["utterance_id"] for item in finals] == ["utt_1", "utt_2"]
            assert h.service.state == "listening"
        finally:
            await h.stop()

    run(scenario())


def test_transcription_failure_emits_error_and_returns_to_listening(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()

            def fail(audio, rate):
                raise RuntimeError("whisper crashed")

            h.transcriber.transcribe = fail  # type: ignore[method-assign]
            start = h.mark()
            await h.feed(speech_block(12))
            await h.feed(silence_block(16))
            error = await h.wait_for("transcript.error", since=start)
            assert error["code"] == "VOICE_TRANSCRIPTION_FAILED"
            assert "whisper crashed" in error["message"]
            assert h.service.state == "listening"
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["transcription_errors"] == 1
        finally:
            await h.stop()

    run(scenario())


def test_capture_failure_reports_device_error_and_stops_session(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            h.source.fail_with = RuntimeError("device unplugged")
            error = await h.wait_for("device.error", since=start)
            assert error["code"] == "VOICE_CAPTURE_FAILED"
            assert "device unplugged" in error["message"]
            await wait_until(lambda: not h.service.session_active)
            await h.wait_for("state.changed", since=start, state="idle")
            assert h.source.stopped
            assert h.output.closed
        finally:
            await h.service.shutdown()

    run(scenario())


# --------------------------------------------------------------------------- #
# Streaming speech production
# --------------------------------------------------------------------------- #


def test_chunk_pipeline_speaks_and_ends_only_after_audio_drains(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            first = await h.service.handle_command(
                rpc.CMD_SPEAK,
                {"epoch": 1, "turn_id": "trn_1", "chunk_id": "c1", "text": "Hello there.", "delivery": {"speed": 1.1}},
            )
            second = await h.service.handle_command(
                rpc.CMD_SPEAK,
                {"epoch": 1, "turn_id": "trn_1", "chunk_id": "c2", "text": "How can I help?"},
            )
            finish = await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 1})
            assert first["accepted"] and second["accepted"] and finish["finished"]
            started = await h.wait_for("speech.started", since=start, epoch=1)
            assert started["turn_id"] == "trn_1" and started["chunk_id"] == "c1"
            await wait_until(lambda: h.output.pending_count(1) == 2)
            await wait_until(lambda: len(h.synthesizer.calls) == 2)
            # No `speech.ended` while synthesized audio is still queued.
            await asyncio.sleep(0.05)
            assert h.named("speech.ended", since=start) == []
            assert h.service.state == "speaking"
            assert len(h.named("speech.started", since=start)) == 1
            assert [call["text"] for call in h.synthesizer.calls] == ["Hello there.", "How can I help?"]
            assert h.synthesizer.calls[0]["speed"] == 1.1
            assert h.synthesizer.calls[0]["reference_text"] == "A short exact transcript."
            assert h.synthesizer.calls[0]["reference_audio"].endswith("reference.wav")
            # Draining happens on the audio callback thread in real life.
            thread = h.output.drain_in_thread()
            ended = await h.wait_for("speech.ended", since=start, epoch=1)
            thread.join(timeout=2.0)
            assert ended["reason"] == "completed"
            assert ended["turn_id"] == "trn_1"
            assert ended["chunks_spoken"] == 2
            assert h.output.played_tokens == [1, 1]
            assert h.output.enqueued[0][1] == 24000
            await h.wait_for("state.changed", since=start, state="listening")
            assert h.service.state == "listening"
            assert any(p["source"] == "output" and p["level"] > 0 for p in h.named("audio.level", since=start))
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["speech_responses_started"] == 1
            assert metrics["metrics"]["chunks_synthesized"] == 2
            assert metrics["metrics"]["chunks_enqueued"] == 2
            assert metrics["metrics"]["chunks_spoken"] == 2
        finally:
            await h.stop()

    run(scenario())


def test_speak_requires_active_session_and_profile(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "text": "hi"})
            assert caught.value.code == "VOICE_SESSION_INACTIVE"
            await h.service.handle_command(rpc.CMD_SESSION_START, {})
            await h.wait_for("state.changed", state="listening")
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "text": "hi"})
            assert caught.value.code == "VOICE_PROFILE_MISSING"
            await h.service.handle_command(rpc.CMD_PROFILE_ACTIVATE, {"profile": make_profile(tmp_path)})
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": "one", "text": "hi"})
            assert caught.value.code == "VOICE_INVALID_EPOCH"
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "text": 5})
            assert caught.value.code == "VOICE_SPEAK_INVALID"
        finally:
            await h.stop()

    run(scenario())


def test_empty_text_is_not_queued_for_synthesis(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            result = await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "text": "   "})
            assert result == {"accepted": False, "reason": "empty", "epoch": 1}
            assert h.synthesizer.calls == []
        finally:
            await h.stop()

    run(scenario())


def test_finish_before_any_text_is_harmless(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            result = await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 3})
            assert result["finished"] is True and result["pending"] == 0
            await asyncio.sleep(0.05)
            assert h.named("speech.ended", epoch=3) == []
        finally:
            await h.stop()

    run(scenario())


def test_cancel_drops_late_synthesis_and_old_epochs_are_rejected(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            gate = threading.Event()
            h.synthesizer.gate = gate
            start = h.mark()
            accepted = await h.service.handle_command(
                rpc.CMD_SPEAK, {"epoch": 5, "turn_id": "trn_5", "text": "This will be cancelled."}
            )
            assert accepted["accepted"] is True
            await wait_until(h.synthesizer.started.is_set)
            cancelled = await h.service.handle_command(rpc.CMD_SPEECH_CANCEL, {"epoch": 5, "reason": "user_stop"})
            assert cancelled["cancelled"] is True
            ended = await h.wait_for("speech.ended", since=start, epoch=5)
            assert ended["reason"] == "user_stop"
            assert ended["chunks_spoken"] == 0
            # A second cancel is idempotent.
            again = await h.service.handle_command(rpc.CMD_SPEECH_CANCEL, {"epoch": 5})
            assert again == {"cancelled": False, "reason": "already_ended", "epoch": 5}
            # Release the in-flight synthesis: it must be dropped, never played.
            gate.set()
            await wait_until(lambda: h.named("speech.ended", since=start)[0]["reason"] == "user_stop")
            await asyncio.sleep(0.15)
            assert h.output.enqueued == []
            assert h.named("speech.started", since=start) == []
            assert h.named("speech.ended", since=start) == [ended]
            # Stale / cancelled epochs are refused.
            for epoch in (4, 5):
                stale = await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": epoch, "text": "late"})
                assert stale["accepted"] is False and stale["reason"] == "stale_epoch"
            finish = await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 5})
            assert finish == {"finished": False, "reason": "epoch_not_active", "epoch": 5}
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["cancellations"] == 1
            assert metrics["metrics"]["speech_responses_started"] == 0
            assert metrics["metrics"]["chunks_dropped"] >= 1
        finally:
            await h.stop()

    run(scenario())


def test_newer_epoch_supersedes_older_pending_speech(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            gate = threading.Event()
            h.synthesizer.gate = gate
            start = h.mark()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "turn_id": "trn_1", "text": "old reply"})
            await wait_until(h.synthesizer.started.is_set)
            # Epoch 2 arrives while epoch 1 is still synthesizing.
            h.synthesizer.gate = None
            result = await h.service.handle_command(
                rpc.CMD_SPEAK, {"epoch": 2, "turn_id": "trn_2", "text": "new reply"}
            )
            assert result["accepted"] is True
            superseded = await h.wait_for("speech.ended", since=start, epoch=1)
            assert superseded["reason"] == "superseded"
            assert len(h.named("speech.ended", since=start)) == 1
            # Let the in-flight epoch-1 synthesis return; it must be discarded
            # before the single synthesis loop picks up epoch 2.
            gate.set()
            await h.wait_for("speech.started", since=start, epoch=2)
            await wait_until(lambda: h.output.pending_count(2) == 1)
            assert all(audio_token == 2 for audio_token, _ in h.output.enqueued)
            await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 2})
            h.output.drain_in_thread().join(timeout=2.0)
            finished = await h.wait_for("speech.ended", since=start, epoch=2)
            assert finished["reason"] == "completed"
            # The released old job was dropped and never enqueued epoch 1 audio.
            await asyncio.sleep(0.15)
            assert h.synthesizer.calls[0]["text"] == "old reply"
            assert h.synthesizer.calls[1]["text"] == "new reply"
            assert [token for token, _ in h.output.enqueued] == [2]
            assert len(h.named("speech.started", since=start)) == 1
        finally:
            await h.stop()

    run(scenario())


def test_synthesis_failure_emits_speech_error_and_aborts_epoch(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            h.synthesizer.fail_with = RuntimeError("CUDA out of memory")
            start = h.mark()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 8, "turn_id": "trn_8", "text": "Hello"})
            await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 8})
            error = await h.wait_for("speech.error", since=start, epoch=8)
            assert error["code"] == "VOICE_SYNTHESIS_FAILED"
            assert "CUDA out of memory" in error["message"]
            ended = await h.wait_for("speech.ended", since=start, epoch=8)
            assert ended["reason"] == "error"
            assert h.service.state == "listening"
            assert h.named("speech.started", since=start) == []
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["speech_errors"] == 1
        finally:
            await h.stop()

    run(scenario())


def test_missing_profile_reference_fails_validation(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            raw = make_profile(tmp_path)
            raw["reference_audio_sha256"] = "0" * 64
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_PROFILE_ACTIVATE, {"profile": raw})
            assert caught.value.code == "VOICE_PROFILE_AUDIO_HASH"
            assert h.service.profile is None
            raw = make_profile(tmp_path, consent_recorded=False)
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_PROFILE_VALIDATE, {"profile": raw})
            assert caught.value.code == "VOICE_PROFILE_CONSENT"
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_PROFILE_VALIDATE, {})
            assert caught.value.code == "VOICE_PROFILE_SHAPE"
            valid = await h.service.handle_command(rpc.CMD_PROFILE_VALIDATE, {"profile": make_profile(tmp_path)})
            assert valid["valid"] is True
            assert valid["profile"]["id"] == "voice_test"
            activated = await h.service.handle_command(rpc.CMD_PROFILE_ACTIVATE, {"profile": make_profile(tmp_path)})
            assert activated["active"] is True
            assert h.named("profile.activated")[0]["profile_id"] == "voice_test"
            assert h.service.profile is not None and h.service.profile.id == "voice_test"
        finally:
            await h.stop()

    run(scenario())


# --------------------------------------------------------------------------- #
# Barge-in, echo modes and epochs
# --------------------------------------------------------------------------- #


def test_barge_in_clears_playback_and_transcribes_the_interruption(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            await h.service.handle_command(
                rpc.CMD_SPEAK, {"epoch": 1, "turn_id": "trn_1", "chunk_id": "c1", "text": "A long spoken answer."}
            )
            await h.wait_for("speech.started", since=start, epoch=1)
            await wait_until(lambda: h.output.pending_count(1) == 1)
            # Two sub-threshold bursts cannot combine across silence.
            await h.feed(speech_block(9))
            await h.feed(silence_block(16))
            await h.feed(speech_block(9))
            await h.feed(silence_block(16))
            assert not h.named("interrupted", since=start)
            assert not h.named("transcript.final", since=start)
            assert h.output.pending_count(1) == 1
            await h.feed(speech_block(16))
            interrupted = await h.wait_for("interrupted", since=start)
            assert interrupted["epoch"] == 1
            assert interrupted["turn_id"] == "trn_1"
            assert interrupted["utterance_id"] == "utt_1"
            assert h.output.pending_count() == 0
            assert h.output.clears >= 1
            ended = h.named("speech.ended", since=start)
            assert len(ended) == 1 and ended[0]["reason"] == "interrupted"
            assert h.named("state.changed", since=start, state="listening")[-1]["detail"] == {"reason": "interrupted"}
            assert h.named("audio.level", since=start)[-1]["source"] == "output"
            assert h.named("audio.level", since=start)[-1]["level"] == 0.0
            # The interrupting utterance is still captured and transcribed.
            await h.feed(speech_block(7))
            await h.feed(silence_block(16))
            final = await h.wait_for("transcript.final", since=start, utterance_id="utt_1")
            assert final["text"] == "hello sora"
            assert h.service.state == "listening"
            assert h.named("transcript.final", since=start)[-1]["utterance_id"] == "utt_1"
            metrics = await h.service.handle_command("metrics.snapshot", {})
            assert metrics["metrics"]["barge_ins"] == 1
            assert metrics["metrics"]["utterances_finalized"] == 1
            # A fresh epoch speaks normally after the interruption.
            h.output.enqueued.clear()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 2, "turn_id": "trn_2", "text": "Sure."})
            await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 2})
            await h.wait_for("speech.started", since=start, epoch=2)
            await wait_until(lambda: h.output.pending_count(2) == 1)
            h.output.drain_in_thread().join(timeout=2.0)
            finished = await h.wait_for("speech.ended", since=start, epoch=2)
            assert finished["reason"] == "completed"
        finally:
            await h.stop()

    run(scenario())


def test_barge_in_stops_speech_not_a_running_core_task(tmp_path: Path) -> None:
    """The worker has no notion of tasks: barge-in only cancels its own epoch."""

    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "turn_id": "trn_1", "text": "Working on it."})
            await h.wait_for("speech.started", since=start, epoch=1)
            await wait_until(lambda: h.output.pending_count(1) == 1)
            await h.feed(speech_block(16))
            interrupted = await h.wait_for("interrupted", since=start)
            assert "task" not in interrupted
            assert set(interrupted) == {"turn_id", "epoch", "utterance_id"}
            assert h.named("speech.error", since=start) == []
            assert h.named("interrupted", since=start) == [interrupted]
        finally:
            await h.stop()

    run(scenario())


def test_speaker_mode_gates_own_playback_out_of_vad_no_barge_in(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path, echo_mode="speaker", echo_guard_ms=150)
        try:
            await h.start()
            start = h.mark()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "turn_id": "trn_1", "text": "Speaker output."})
            await h.service.handle_command(rpc.CMD_SPEAK_FINISH, {"epoch": 1})
            await h.wait_for("speech.started", since=start, epoch=1)
            await wait_until(lambda: h.output.pending_count(1) == 1)
            vad_calls_before = h.vad.calls
            await h.feed(speech_block(12))
            assert h.vad.calls == vad_calls_before
            assert h.named("interrupted", since=start) == []
            assert h.named("speech.ended", since=start) == []
            # Finish playback; the echo guard keeps ignoring the mic briefly.
            h.output.drain_in_thread().join(timeout=2.0)
            ended = await h.wait_for("speech.ended", since=start, epoch=1)
            assert ended["reason"] == "completed"
            await h.feed(speech_block(12))
            assert h.named("interrupted", since=start) == []
            await asyncio.sleep(0.2)
            # After playback + guard, user speech is recognised and transcribed.
            await h.feed(speech_block(12))
            await h.feed(silence_block(16))
            final = await h.wait_for("transcript.final", since=start)
            assert final["text"] == "hello sora"
        finally:
            await h.stop()

    run(scenario())


def test_barge_in_disabled_keeps_playing_through_user_speech(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path, barge_in_enabled=False)
        try:
            await h.start()
            start = h.mark()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 1, "turn_id": "trn_1", "text": "Still talking."})
            await h.wait_for("speech.started", since=start, epoch=1)
            await wait_until(lambda: h.output.pending_count(1) == 1)
            await h.feed(speech_block(15))
            assert h.named("interrupted", since=start) == []
            assert h.output.pending_count(1) == 1
            assert h.service.state == "speaking"
        finally:
            await h.stop()

    run(scenario())


def test_cancel_during_playback_clears_audio_and_finishes_epoch_once(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            await h.start()
            start = h.mark()
            await h.service.handle_command(rpc.CMD_SPEAK, {"epoch": 4, "turn_id": "trn_4", "text": "Stop this."})
            await h.wait_for("speech.started", since=start, epoch=4)
            await wait_until(lambda: h.output.pending_count(4) == 1)
            result = await h.service.handle_command(rpc.CMD_SPEECH_CANCEL, {"epoch": 4})
            assert result["cancelled"] is True
            assert h.output.pending_count() == 0
            ended = h.named("speech.ended", since=start)
            assert [(item["epoch"], item["reason"]) for item in ended] == [(4, "cancelled")]
            await h.wait_for("state.changed", since=start, state="listening")
            # A late drain notification must not emit a second speech.ended.
            h.output.drain_all()
            await asyncio.sleep(0.05)
            assert len(h.named("speech.ended", since=start)) == 1
        finally:
            await h.stop()

    run(scenario())


# --------------------------------------------------------------------------- #
# Devices, configuration, metrics, session lifecycle
# --------------------------------------------------------------------------- #


def test_device_selection_and_config_update_round_trip(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            listed = await h.service.handle_command(rpc.CMD_DEVICES_LIST, {})
            assert [item["index"] for item in listed["inputs"]] == [1]
            assert [item["index"] for item in listed["outputs"]] == [2]
            assert listed["selected_input"] is None
            selected = await h.service.handle_command(rpc.CMD_DEVICES_SELECT, {"input": 1, "output": "Test Speakers"})
            assert selected["selected_input"] == 1 and selected["selected_output"] == "Test Speakers"
            assert selected["applies_to"] == "next_session"
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_DEVICES_SELECT, {})
            assert caught.value.code == "VOICE_DEVICE_SELECT_EMPTY"
            updated = await h.service.handle_command(
                rpc.CMD_CONFIG_UPDATE,
                {"changes": {"endpoint_silence_ms": 700, "output_volume": 0.8, "echo_mode": "speaker", "input_device": 3}},
            )
            assert set(updated["changed"]) == {"endpoint_silence_ms", "output_volume", "echo_mode", "input_device"}
            assert updated["config"]["endpoint_silence_ms"] == 700
            assert updated["config"]["output_volume"] == 0.8
            assert "input_device" in updated["applies_next_session"]
            assert "echo_mode" in updated["applies_now"]
            ping = await h.service.handle_command(rpc.CMD_PING, {})
            assert ping["protocol"] == rpc.PROTOCOL_VERSION and ping["state"] == "idle"
            metrics = await h.service.handle_command(rpc.CMD_METRICS_SNAPSHOT, {})
            assert metrics["session_active"] is False
            assert metrics["config"]["endpoint_silence_ms"] == 700
            assert metrics["metrics"]["sessions_started"] == 0
            assert metrics["profile_id"] is None
        finally:
            await h.service.shutdown()

    run(scenario())


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"unknown": 1}, "VOICE_CONFIG_UNKNOWN_FIELD"),
        ({"echo_mode": "stadium"}, "VOICE_CONFIG_INVALID"),
        ({"output_volume": 9}, "VOICE_CONFIG_INVALID"),
        ({"vad_threshold": 0.2, "neg_threshold": 0.6}, "VOICE_CONFIG_INVALID"),
        ({"barge_in_enabled": "yes"}, "VOICE_CONFIG_INVALID"),
        ({"input_device": []}, "VOICE_CONFIG_INVALID"),
        ({"max_utterance_seconds": 0.1}, "VOICE_CONFIG_INVALID"),
    ],
)
def test_invalid_config_updates_are_rejected(tmp_path: Path, changes: dict[str, Any], code: str) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_CONFIG_UPDATE, {"changes": changes})
            assert caught.value.code == code
            # Rejected updates never partially apply. The harness uses explicit
            # legacy timing for synthetic 32 ms blocks; production defaults are strict.
            assert h.service.config_snapshot()["endpoint_silence_ms"] == 500
        finally:
            await h.service.shutdown()

    run(scenario())


def test_session_start_is_idempotent_and_stop_is_safe(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            first = await h.service.handle_command(rpc.CMD_SESSION_START, {})
            assert first["already_active"] is False and first["state"] == "listening"
            second = await h.service.handle_command(rpc.CMD_SESSION_START, {})
            assert second["already_active"] is True
            metrics = await h.service.handle_command(rpc.CMD_METRICS_SNAPSHOT, {})
            assert metrics["session_active"] is True and metrics["metrics"]["sessions_started"] == 1
            stopped = await h.service.handle_command(rpc.CMD_SESSION_STOP, {})
            assert stopped["already_stopped"] is False and stopped["state"] == "idle"
            again = await h.service.handle_command(rpc.CMD_SESSION_STOP, {})
            assert again["already_stopped"] is True
            assert h.source.started and h.source.stopped and h.output.closed
            # A new session gets a clean endpointer and epoch bookkeeping.
            h.source.stopped = False
            restarted = await h.service.handle_command(rpc.CMD_SESSION_START, {})
            assert restarted["already_active"] is False
            await h.wait_for("state.changed", state="listening")
            start = h.mark()
            await h.feed(speech_block(12))
            await h.feed(silence_block(16))
            final = await h.wait_for("transcript.final", since=start)
            assert final["utterance_id"] == "utt_1"
        finally:
            await h.service.shutdown()

    run(scenario())


def test_shutdown_from_interactive_state_is_clean(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.service.shutdown()
        assert h.service.state == "idle"
        assert not h.service.session_active
        with pytest.raises(rpc.RpcError) as caught:
            await h.service.handle_command(rpc.CMD_SESSION_START, {})
        assert caught.value.code == "VOICE_WORKER_CLOSED"

    run(scenario())


def test_unknown_command_and_bad_payload_are_errors(tmp_path: Path) -> None:
    async def scenario() -> None:
        h = Harness(tmp_path)
        try:
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command("does.not.exist", {})
            assert caught.value.code == "RPC_UNKNOWN_COMMAND"
            with pytest.raises(rpc.RpcError) as caught:
                await h.service.handle_command(rpc.CMD_PING, ["not", "an", "object"])  # type: ignore[arg-type]
            assert caught.value.code == "RPC_INVALID_PAYLOAD"
        finally:
            await h.service.shutdown()

    run(scenario())


def test_idle_endpoint_does_not_start_capture_without_a_mic(tmp_path: Path) -> None:
    async def scenario() -> None:
        from sora_voice.voice_service import VoiceService

        calls: list[str] = []

        def broken_source(_config):
            calls.append("source")
            raise RuntimeError("no microphone")

        service = VoiceService(
            source_factory=broken_source,
            vad_factory=lambda: _loadable(lambda: calls.append("vad")),  # type: ignore[arg-type]
            transcriber_factory=lambda: _loadable(lambda: calls.append("stt")),  # type: ignore[arg-type]
            synthesizer_factory=lambda _profile: None,  # type: ignore[arg-type,return-value]
            output_factory=lambda _config: None,  # type: ignore[arg-type]
            config=WorkerConfig(),
        )
        try:
            with pytest.raises(rpc.RpcError) as caught:
                await service.handle_command(rpc.CMD_SESSION_START, {})
            assert caught.value.code == "VOICE_MIC_UNAVAILABLE"
            assert calls == ["vad", "stt", "source"]
            assert not service.session_active and service.state == "idle"
        finally:
            await service.shutdown()

    run(scenario())


def _loadable(on_load):
    class _Thing:
        def load(self) -> None:
            on_load()

    return _Thing()
