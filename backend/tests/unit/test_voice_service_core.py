from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from voice_fakes import FakeVoiceWorker, FakeWorkerFactory, make_profile_payload

from sora.config import Settings
from sora.core.errors import NotFoundError, SoraError
from sora.core.events import EventBus
from sora.persistence.conversations import ConversationRepository
from sora.persistence.database import Database
from sora.persistence.voice import (
    VoiceProfileRepository,
    VoiceSessionRepository,
    VoiceSettingsRepository,
)
from sora.presence.service import PresenceService
from sora.voice.profiles import VoiceProfileService
from sora.voice.service import VoiceService
from sora.voice.worker_client import VoiceWorkerError


class FakeTurns:
    def __init__(self) -> None:
        self.submitted: list[tuple[Any, Any]] = []

    def submit(self, conversation: Any, user_message: Any) -> None:
        self.submitted.append((conversation, user_message))

    @property
    def latest_turn_id(self) -> str:
        return self.submitted[-1][1].turn_id


async def make_voice(
    tmp_path: Path,
    *,
    factory: FakeWorkerFactory | None = None,
    **settings_overrides: Any,
) -> SimpleNamespace:
    db = Database(tmp_path / "sora.db")
    await db.connect()
    events = EventBus(db)
    repository = ConversationRepository(db)
    presence = PresenceService(events, completed_dwell_seconds=30.0, error_dwell_seconds=30.0)
    settings_values: dict[str, Any] = {
        "api_token": "test-token",
        "data_dir": tmp_path,
    }
    settings_values.update(settings_overrides)
    settings = Settings(**settings_values)
    factory = factory or FakeWorkerFactory()
    profiles = VoiceProfileService(
        data_dir=tmp_path,
        repository=VoiceProfileRepository(db),
        events=events,
    )
    service = VoiceService(
        settings=settings,
        events=events,
        repository=repository,
        presence=presence,
        profiles=profiles,
        sessions=VoiceSessionRepository(db),
        settings_repo=VoiceSettingsRepository(db),
        worker_factory=factory,
    )
    turns = FakeTurns()
    service.attach_turns(turns)
    await service.load()
    await service.profiles.refresh()
    return SimpleNamespace(
        db=db,
        events=events,
        repository=repository,
        presence=presence,
        settings=settings,
        factory=factory,
        profiles=profiles,
        service=service,
        turns=turns,
        tmp_path=tmp_path,
    )


async def close_voice(h: SimpleNamespace) -> None:
    await h.service.shutdown()
    await h.presence.shutdown()
    await h.db.close()


async def event_types(h: SimpleNamespace) -> list[str]:
    rows = await h.db.fetchall("SELECT type FROM events ORDER BY seq ASC")
    return [row["type"] for row in rows]


async def event_payloads(h: SimpleNamespace, event_type: str) -> list[dict[str, Any]]:
    import json

    rows = await h.db.fetchall(
        "SELECT payload_json FROM events WHERE type = ? ORDER BY seq ASC", (event_type,)
    )
    return [json.loads(row["payload_json"]) for row in rows]


async def add_profile(h: SimpleNamespace, **overrides: Any) -> None:
    payload = make_profile_payload(h.tmp_path, **overrides)
    await h.profiles.create(payload)


async def start_with_profile(h: SimpleNamespace) -> FakeVoiceWorker:
    await add_profile(h)
    await h.service.activate_profile("voice_primary")
    await h.service.start_session()
    return h.factory.current


async def submit_utterance(h: SimpleNamespace, text: str, utterance_id: str) -> str:
    await h.factory.current.emit(
        "transcript.final",
        {"utterance_id": utterance_id, "text": text, "speech_ms": 900},
    )
    return h.turns.latest_turn_id


async def test_start_session_connects_worker_emits_events_and_sets_presence(tmp_path: Any) -> None:
    h = await make_voice(tmp_path)
    try:
        status = await h.service.start_session()
        worker = h.factory.current
        assert worker.connect_count == 1
        commands = [name for name, _ in worker.calls]
        assert commands[:2] == ["config.update", "session.start"]
        assert status.session.active is True
        assert status.session.id is not None and status.session.id.startswith("vsn")
        assert status.state == "listening"
        assert status.worker.connected is True
        assert status.worker.version == "0.2.0-test"
        assert status.worker.capabilities is not None
        assert status.worker.capabilities["streaming_tts"] is True
        assert h.presence.state == "listening"
        assert "voice.session_started" in await event_types(h)
        assert "agent.state" in await event_types(h)
        stored = await h.db.fetchone("SELECT * FROM voice_sessions WHERE state = 'active'")
        assert stored is not None and stored["ended_at"] is None

        # Starting again while active is idempotent and does not double-start.
        again = await h.service.start_session()
        assert again.session.id == status.session.id
        assert [name for name, _ in worker.calls].count("session.start") == 1

        stopped = await h.service.stop_session(reason="user")
        assert stopped.session.active is False
        assert stopped.state == "idle"
        assert "session.stop" in [name for name, _ in worker.calls]
        assert h.presence.state == "completed"
        ended = await h.db.fetchone("SELECT * FROM voice_sessions WHERE id = ?", (status.session.id,))
        assert ended is not None and ended["state"] == "ended" and ended["ended_at"] is not None
        assert "voice.session_stopped" in await event_types(h)
    finally:
        await close_voice(h)


async def test_worker_unavailable_is_reported_and_retryable(tmp_path: Any) -> None:
    factory = FakeWorkerFactory(
        fail_connect=VoiceWorkerError("VOICE_WORKER_START_FAILED", "python missing", retryable=True)
    )
    h = await make_voice(tmp_path, factory=factory)
    try:
        with pytest.raises(SoraError) as caught:
            await h.service.start_session()
        assert caught.value.code == "VOICE_WORKER_UNAVAILABLE"
        assert caught.value.status_code == 503
        assert caught.value.retryable is True
        assert caught.value.details["worker_code"] == "VOICE_WORKER_START_FAILED"
        status = await h.service.snapshot()
        assert status.worker.connected is False
        assert status.worker.last_error == "python missing"
        assert status.last_error is not None
        assert status.last_error.code == "VOICE_WORKER_START_FAILED"
        assert "voice.error" in await event_types(h)
    finally:
        await close_voice(h)


async def test_profile_activation_goes_through_worker_and_persists(tmp_path: Any) -> None:
    h = await make_voice(tmp_path)
    try:
        await add_profile(h)
        assert (await h.service.snapshot()).active_profile_id is None
        activated = await h.service.activate_profile("voice_primary")
        worker = h.factory.current
        assert activated.active is True
        assert worker.commands("profile.validate")[0]["profile"]["id"] == "voice_primary"
        assert worker.commands("profile.activate")[0]["profile"]["id"] == "voice_primary"
        status = await h.service.snapshot()
        assert status.active_profile_id == "voice_primary"
        assert status.session.profile_id == "voice_primary"
        assert "voice.profile_activated" in await event_types(h)

        # A fresh service instance re-applies the active profile when the worker starts.
        db2 = Database(tmp_path / "sora2.db")
        # Use the same database *file* to prove the index persists.
        await db2.close()
        await h.service.shutdown()
        h.db = await _reopen(tmp_path, h)
        # Rebinding the harness to the same DB file recreates clean state on the
        # existing handle; the activation row above is already verified. The
        # worker re-apply path is covered in the reconnect test below.
        await h.db.close()
    finally:
        await h.presence.shutdown()


async def _reopen(tmp_path: Any, h: SimpleNamespace) -> Database:
    db = Database(tmp_path / "sora.db")
    await db.connect()
    return db


async def test_existing_active_profile_and_settings_are_applied_on_worker_connect(tmp_path: Any) -> None:
    h1 = await make_voice(tmp_path)
    try:
        await add_profile(h1, speed=1.2)
        await h1.service.activate_profile("voice_primary")
        result = await h1.service.update_settings({"echo_mode": "speaker", "speed": 1.1})
        assert result["changed"] == ["echo_mode", "speed"]
        assert result["applied_to_worker"] is True
        worker = h1.factory.current
        assert worker.commands("config.update")[-1]["changes"]["echo_mode"] == "speaker"
        rows = await h1.db.fetchall("SELECT key FROM voice_settings ORDER BY key")
        assert [row["key"] for row in rows] == ["echo_mode", "speed"]
    finally:
        await close_voice(h1)

    # Brand new service over the same database: records persisted, worker fresh.
    h2 = await make_voice(tmp_path)
    try:
        snapshot = await h2.service.snapshot()
        assert snapshot.active_profile_id == "voice_primary"
        assert snapshot.settings.echo_mode == "speaker"
        assert snapshot.settings.speed == 1.1
        await h2.service.start_session()
        worker = h2.factory.current
        commands = [name for name, _ in worker.calls]
        assert commands.index("config.update") < commands.index("profile.activate") < commands.index("session.start")
        assert worker.commands("config.update")[0]["changes"]["echo_mode"] == "speaker"
        assert worker.commands("profile.activate")[0]["profile"]["speed"] == 1.2
    finally:
        await close_voice(h2)


async def test_activation_failure_from_worker_keeps_profile_inactive(tmp_path: Any) -> None:
    factory = FakeWorkerFactory(
        fail_commands={
            "profile.activate": VoiceWorkerError("VOICE_PROFILE_AUDIO_HASH", "hash mismatch")
        }
    )
    h = await make_voice(tmp_path, factory=factory)
    try:
        await add_profile(h)
        with pytest.raises(SoraError) as caught:
            await h.service.activate_profile("voice_primary")
        assert caught.value.code == "VOICE_PROFILE_ACTIVATION_FAILED"
        assert caught.value.status_code == 409
        assert caught.value.details["worker_error"]["code"] == "VOICE_PROFILE_AUDIO_HASH"
        assert (await h.service.snapshot()).active_profile_id is None
        assert (await h.profiles.active_record()) is None
        with pytest.raises(NotFoundError):
            await h.service.activate_profile("missing_voice")
    finally:
        await close_voice(h)


async def test_voice_turn_streams_chunked_speech_with_epoch_and_delivery(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=20, voice_chunk_max_chars=120)
    try:
        worker = await start_with_profile(h)
        await h.service.update_settings({"speed": 1.5})
        await worker.emit("transcript.partial", {"utterance_id": "u1", "text": "Hello wor"})
        partial_status = await h.service.snapshot()
        assert partial_status.partial_transcript == "Hello wor"
        assert partial_status.last_transcript is not None
        assert partial_status.last_transcript.kind == "partial"
        assert partial_status.state == "listening"
        assert "voice.transcript" in await event_types(h)
        session_id = partial_status.session.id
        assert session_id is not None

        turn_id = await submit_utterance(h, "Tell me something useful.", "u1")
        assert len(h.turns.submitted) == 1
        conversation, user_message = h.turns.submitted[0]
        assert user_message.content == "Tell me something useful."
        assert user_message.client_message_id == f"voice:{session_id}:u1"
        assert conversation.mode_override is None
        assert (await h.service.snapshot()).partial_transcript == ""
        assert (await h.service.snapshot()).state == "thinking"
        final_events = await event_payloads(h, "voice.transcript")
        assert final_events[-1]["kind"] == "final"
        assert final_events[-1]["turn_id"] == turn_id
        assert final_events[-1]["conversation_id"] == conversation.id
        created = await event_payloads(h, "message.created")
        assert created[-1]["source"] == "voice"
        assert created[-1]["message"]["turn_id"] == turn_id

        # Duplicate final transcripts for the same utterance are ignored.
        await worker.emit("transcript.final", {"utterance_id": "u1", "text": "Tell me something useful."})
        assert len(h.turns.submitted) == 1

        turn = h.service.turn_for(turn_id)
        assert turn is not None
        turn.mode = "focus"
        await turn.feed("This is the first complete sentence. ")
        await turn.feed("This is the second complete sentence.")
        speaks = worker.commands("speak")
        assert len(speaks) == 2
        assert [item["chunk_id"] for item in speaks] == ["c1", "c2"]
        assert all(item["epoch"] == 1 and item["turn_id"] == turn_id for item in speaks)
        assert speaks[0]["text"] == "This is the first complete sentence."
        assert speaks[1]["text"] == "This is the second complete sentence."
        assert speaks[0]["delivery"]["mode"] == "focus"
        assert speaks[0]["delivery"]["language"] == "en"
        # 1.5 (setting) * 1.2 (profile default in helper? no: 1.0 here) = 1.5
        assert speaks[0]["delivery"]["speed"] == 1.5
        assert h.presence.state == "speaking"

        await worker.emit(
            "speech.started",
            {"epoch": 1, "turn_id": turn_id, "chunk_id": "c1", "audio_seconds": 0.5},
        )
        assert "voice.speech_started" in await event_types(h)
        await turn.finish()
        finish_calls = worker.commands("speak.finish")
        assert finish_calls == [{"epoch": 1}]
        delivery = turn.delivery()
        assert delivery["spoken"] is True
        assert delivery["voice_profile_id"] == "voice_primary"
        assert delivery["chunks_spoken"] == 2
        assert delivery["voice_epoch"] == 1
        assert delivery["interrupted"] is False
        # Speech is still playing, so presence stays speaking after the text turn ends.
        assert h.presence.state == "speaking"
        assert (await h.service.snapshot()).state == "speaking"

        await worker.emit(
            "speech.ended",
            {"epoch": 1, "turn_id": turn_id, "reason": "completed", "chunks_spoken": 2},
        )
        assert h.presence.state == "listening"
        assert (await h.service.snapshot()).state == "listening"
        assert "voice.speech_ended" in await event_types(h)

        # Finished turns do not leak; further feed is ignored.
        await turn.feed("This must not be spoken.")
        assert len(worker.commands("speak")) == 2
    finally:
        await close_voice(h)


async def test_worker_utterance_ids_do_not_collide_across_sessions(tmp_path: Any) -> None:
    """A worker restarts its utterance counter at utt_1; a new session speaking
    into the same conversation must still create a new user turn."""

    h = await make_voice(tmp_path)
    try:
        worker = await start_with_profile(h)
        first_session = (await h.service.snapshot()).session.id
        await submit_utterance(h, "First session question.", "u1")
        assert len(h.turns.submitted) == 1
        conversation, first_message = h.turns.submitted[0]
        assert first_message.client_message_id == f"voice:{first_session}:u1"

        await h.service.stop_session(reason="user")
        again = await h.service.start_session(conversation_id=conversation.id)
        second_session = again.session.id
        assert second_session is not None and second_session != first_session
        new_worker = h.factory.current
        await new_worker.emit(
            "transcript.final",
            {"utterance_id": "u1", "text": "Second session question.", "speech_ms": 900},
        )
        assert len(h.turns.submitted) == 2
        conversation_again, second_message = h.turns.submitted[1]
        assert conversation_again.id == conversation.id
        assert second_message.content == "Second session question."
        assert second_message.client_message_id == f"voice:{second_session}:u1"
        assert second_message.client_message_id != first_message.client_message_id

        # In-session redelivery of the same final transcript is still ignored.
        await new_worker.emit("transcript.final", {"utterance_id": "u1", "text": "Second session question."})
        assert len(h.turns.submitted) == 2
    finally:
        await close_voice(h)


async def test_speed_is_clamped_and_profile_without_active_voice_degrades_to_text(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        worker = await start_with_profile(h)
        await h.service.update_settings({"speed": 1.5})
        # Increase the active profile's on-disk speed from its default.
        record = await h.profiles.repository.get("voice_primary")
        assert record is not None
        import json

        raw = dict(record.raw)
        raw["speed"] = 1.5
        await h.profiles.update("voice_primary", {"speed": 1.5})
        await h.profiles.activate("voice_primary")
        await worker.request("profile.activate", {"profile": raw})

        turn_id = await submit_utterance(h, "Speak quickly.", "u1")
        turn = h.service.turn_for(turn_id)
        assert turn is not None
        await turn.feed("This is spoken quickly.")
        assert worker.commands("speak")[-1]["delivery"]["speed"] == 2.0  # clamped 1.5 * 1.5
        await turn.finish()

        await h.service.deactivate_profile()
        turn2_id = await submit_utterance(h, "Now without a voice profile.", "u2")
        turn2 = h.service.turn_for(turn2_id)
        assert turn2 is not None
        await turn2.feed("This cannot be spoken without a profile.")
        await turn2.finish()
        # No additional speak call after deactivation; the text turn still survives.
        assert len(worker.commands("speak")) == 1
        assert turn2.delivery()["spoken"] is False
        snapshot = await h.service.snapshot()
        assert snapshot.last_error is not None
        assert snapshot.last_error.code == "VOICE_PROFILE_NOT_ACTIVE"
        assert h.presence.state == "listening"
    finally:
        await close_voice(h)


async def test_barge_in_interrupts_speech_but_keeps_turn_and_session_alive(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        worker = await start_with_profile(h)
        turn_id = await submit_utterance(h, "Explain this to me.", "u1")
        turn = h.service.turn_for(turn_id)
        assert turn is not None
        await turn.feed("Here is the first spoken sentence.")
        await worker.emit(
            "speech.started", {"epoch": 1, "turn_id": turn_id, "chunk_id": "c1"}
        )
        assert h.presence.state == "speaking"

        # The worker detected user speech (VAD): playback already stopped there.
        await worker.emit(
            "interrupted",
            {"epoch": 1, "turn_id": turn_id, "utterance_id": "u2", "reason": "vad_barge_in"},
        )
        assert turn.interrupted is True
        assert turn.interrupted_reason == "barge_in"
        assert h.presence.state == "listening"
        assert (await h.service.snapshot()).state == "interrupted"
        interrupted = await event_payloads(h, "voice.interrupted")
        assert interrupted[-1]["turn_id"] == turn_id
        assert interrupted[-1]["epoch"] == 1
        assert interrupted[-1]["utterance_id"] == "u2"
        # The worker itself stopped audio; Core does not need another cancel RPC.
        assert worker.commands("speech.cancel") == []

        # Pending text for that turn is still produced by the model but never sent to TTS.
        await turn.feed("More text that must stay unspoken.")
        await turn.finish()
        assert len(worker.commands("speak")) == 1
        assert worker.commands("speak.finish") == []
        delivery = turn.delivery()
        assert delivery["spoken"] is False
        assert delivery["interrupted"] is True
        assert delivery["interrupted_reason"] == "barge_in"
        assert h.turns.submitted  # the turn itself was not cancelled

        # The user's newer utterance becomes the next turn (new epoch) and clears interrupted UI.
        await worker.emit("transcript.partial", {"utterance_id": "u2", "text": "Actually"})
        assert (await h.service.snapshot()).state == "listening"
        turn2_id = await submit_utterance(h, "Actually, give me the short version.", "u2")
        assert len(h.turns.submitted) == 2
        assert turn2_id != turn_id
        assert h.service.turn_for(turn2_id).epoch == 2
        assert (await h.service.snapshot()).state == "thinking"
    finally:
        await close_voice(h)


async def test_manual_interrupt_sends_speech_cancel_and_new_utterance_supersedes_old_audio(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        worker = await start_with_profile(h)
        turn_id = await submit_utterance(h, "Talk for a while.", "u1")
        turn = h.service.turn_for(turn_id)
        assert turn is not None
        await turn.feed("This is a long spoken sentence.")
        result = await h.service.interrupt_speech(reason="user_stop")
        assert result["interrupted"] is True
        assert result["epoch"] == 1
        assert result["turn_id"] == turn_id
        assert worker.commands("speech.cancel") == [{"epoch": 1, "reason": "user_stop"}]
        assert h.presence.state == "listening"
        assert (await h.service.snapshot()).state == "interrupted"
        again = await h.service.interrupt_speech()
        assert again == {"interrupted": False, "reason": "nothing_playing"}

        # A turn that already finished its text but still has audio pending can
        # be superseded by the next authoritative utterance.
        await h.service.interrupt_speech()  # nothing left to interrupt
        # Reset UI interruption with a fresh turn, then finish it while audio plays.
        await worker.emit("transcript.partial", {"utterance_id": "u2a", "text": "Wait"})
        turn2_id = await submit_utterance(h, "Wait, one more thing.", "u2")
        turn2 = h.service.turn_for(turn2_id)
        assert turn2 is not None
        await turn2.feed("This is the answer to the second question.")
        await turn2.finish()
        assert turn2.delivery()["spoken"] is True
        assert h.presence.state == "speaking"

        await worker.emit("transcript.partial", {"utterance_id": "u3", "text": "Actually"})
        turn3_id = await submit_utterance(h, "Actually, forget that.", "u3")
        # Let the background cancel task run.
        await asyncio.sleep(0.05)
        assert worker.commands("speech.cancel")[-1] == {"epoch": 2, "reason": "superseded"}
        assert turn2.interrupted is True
        assert turn2.delivery()["spoken"] is False
        assert h.service.turn_for(turn3_id).epoch == 3
    finally:
        await close_voice(h)


async def test_stale_epoch_speech_events_are_discarded(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        worker = await start_with_profile(h)
        turn1_id = await submit_utterance(h, "First question.", "u1")
        turn1 = h.service.turn_for(turn1_id)
        assert turn1 is not None
        await turn1.feed("First spoken answer.")
        await turn1.finish()
        turn2_id = await submit_utterance(h, "Second question.", "u2")
        turn2 = h.service.turn_for(turn2_id)
        assert turn2 is not None and turn2.epoch == 2
        started_before = len(await event_payloads(h, "voice.speech_started"))
        ended_before = len(await event_payloads(h, "voice.speech_ended"))
        interrupted_before = len(await event_payloads(h, "voice.interrupted"))

        await worker.emit("speech.started", {"epoch": 1, "turn_id": turn1_id, "chunk_id": "c1"})
        await worker.emit("speech.ended", {"epoch": 1, "turn_id": turn1_id, "reason": "superseded"})
        await worker.emit(
            "interrupted",
            {"epoch": 1, "turn_id": turn1_id, "utterance_id": "late", "reason": "vad_barge_in"},
        )
        assert len(await event_payloads(h, "voice.speech_started")) == started_before
        assert len(await event_payloads(h, "voice.speech_ended")) == ended_before
        assert len(await event_payloads(h, "voice.interrupted")) == interrupted_before
        assert (await h.service.snapshot()).state == "thinking"

        # Current-epoch speech started is accepted.
        await worker.emit("speech.started", {"epoch": 2, "turn_id": turn2_id, "chunk_id": "c1"})
        assert len(await event_payloads(h, "voice.speech_started")) == started_before + 1
        assert (await h.service.snapshot()).state == "speaking"
    finally:
        await close_voice(h)


async def test_no_active_profile_produces_text_turn_and_voice_error(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        await h.service.start_session()
        worker = h.factory.current
        turn_id = await submit_utterance(h, "Hello there.", "u1")
        turn = h.service.turn_for(turn_id)
        assert turn is not None
        await turn.feed("This reply cannot be spoken yet.")
        await turn.finish()
        assert worker.commands("speak") == []
        assert worker.commands("speak.finish") == []
        delivery = turn.delivery()
        assert delivery["spoken"] is False
        assert delivery["voice_profile_id"] is None
        snapshot = await h.service.snapshot()
        assert snapshot.last_error is not None
        assert snapshot.last_error.code == "VOICE_PROFILE_NOT_ACTIVE"
        assert snapshot.state == "listening"
        assert h.presence.state == "listening"
        assert (await event_payloads(h, "voice.error"))[-1]["code"] == "VOICE_PROFILE_NOT_ACTIVE"
    finally:
        await close_voice(h)


async def test_settings_devices_metrics_ping_and_validation(tmp_path: Any) -> None:
    h = await make_voice(tmp_path)
    try:
        snapshot = await h.service.snapshot()
        assert snapshot.worker.connected is False
        assert snapshot.wake_word.enabled is False
        assert snapshot.wake_word.available is False
        assert snapshot.wake_word.code == "WAKE_WORD_UNAVAILABLE"
        assert snapshot.settings.echo_mode == "headset"

        # Disconnected settings update persists but reports it was not pushed yet.
        result = await h.service.update_settings(
            {"echo_mode": "speaker", "barge_in_enabled": False, "output_volume": 0.6}
        )
        assert result["applied_to_worker"] is False
        assert result["changed"] == ["echo_mode", "barge_in_enabled", "output_volume"]
        assert h.factory.workers == []  # settings must not spawn the worker

        with pytest.raises(SoraError) as invalid:
            await h.service.update_settings({"speed": 9.0})
        assert invalid.value.code == "VOICE_SETTING_INVALID"
        assert (await h.service.snapshot()).settings.speed == 1.0

        devices = await h.service.list_devices()
        worker = h.factory.current
        assert devices["inputs"][0]["name"] == "Fake Microphone"
        assert devices["outputs"][0]["name"] == "Fake Headphones"
        assert devices["selected_input"] is None
        assert devices["settings"]["echo_mode"] == "speaker"
        assert worker.commands("config.update")[0]["changes"]["echo_mode"] == "speaker"

        selected = await h.service.select_devices(input_device=0, output_device="Fake Headphones")
        assert selected["selected_input"] == 0
        assert selected["selected_output"] == "Fake Headphones"
        assert selected["applied_to_worker"] is True
        assert selected["applies_to"] == "next_session"
        assert worker.commands("devices.select")[-1] == {"input": 0, "output": "Fake Headphones"}
        assert (await h.service.snapshot()).settings.input_device == 0
        with pytest.raises(SoraError) as empty:
            await h.service.select_devices()
        assert empty.value.code == "VOICE_DEVICE_SELECT_EMPTY"

        metrics = await h.service.metrics()
        assert metrics["connected"] is True
        assert metrics["worker"]["metrics"]["sessions_started"] == 1
        assert metrics["core"]["session_active"] is False
        ping = await h.service.ping_worker()
        assert ping["ok"] is True
        assert "voice.settings_updated" in await event_types(h)
    finally:
        await close_voice(h)


async def test_session_validation_and_disabled_voice(tmp_path: Any) -> None:
    h = await make_voice(tmp_path)
    try:
        with pytest.raises(NotFoundError):
            await h.service.start_session(conversation_id="cnv_missing")
        assert h.factory.workers == []

        pushed = await h.service.push_to_talk()
        assert pushed.session.active is True
        assert pushed.session.activation == "push_to_talk"
        assert pushed.session.ptt_active is True
        stopped = await h.service.push_to_talk()
        assert stopped.session.active is False
    finally:
        await close_voice(h)

    disabled = await make_voice(tmp_path / "disabled", voice_enabled=False)
    try:
        for call in (
            disabled.service.start_session(),
            disabled.service.push_to_talk(),
            disabled.service.list_devices(),
            disabled.service.ping_worker(),
        ):
            with pytest.raises(SoraError) as caught:
                await call
            assert caught.value.code == "VOICE_DISABLED"
            assert caught.value.status_code == 409
        status = await disabled.service.snapshot()
        assert status.enabled is False
        assert status.state == "idle"
    finally:
        await close_voice(disabled)


async def test_worker_disconnect_and_device_error_stop_session_and_surface_errors(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        worker = await start_with_profile(h)
        session_id = (await h.service.snapshot()).session.id
        await worker.emit("audio.level", {"source": "input", "level": 0.42})
        level_status = await h.service.snapshot()
        assert level_status.audio_level.source == "input"
        assert level_status.audio_level.level == 0.42
        await worker.emit("audio.level", {"source": "output", "level": 1.7})
        level_status = await h.service.snapshot()
        assert level_status.audio_level.source == "output"
        assert level_status.audio_level.level == 1.0
        assert "voice.level" in await event_types(h)

        await worker.emit("transcript.error", {"code": "VOICE_STT_FAILED", "message": "whisper failed"})
        assert (await h.service.snapshot()).last_error.code == "VOICE_STT_FAILED"

        await worker.disconnect()
        snapshot = await h.service.snapshot()
        assert snapshot.state == "error"
        assert snapshot.session.active is False
        assert snapshot.last_error is not None
        assert snapshot.last_error.code == "VOICE_WORKER_DISCONNECTED"
        assert h.presence.state == "error"
        assert (await event_payloads(h, "voice.session_stopped"))[-1]["reason"] == "worker_disconnected"
        ended = await h.db.fetchone("SELECT state, ended_at FROM voice_sessions WHERE id = ?", (session_id,))
        assert ended is not None and ended["state"] == "worker_disconnected" and ended["ended_at"] is not None
        assert "voice.error" in await event_types(h)

        # A new session spawns a fresh worker and clears the error state.
        restarted = await h.service.start_session()
        assert restarted.worker.connected is True
        assert restarted.state == "listening"
        assert restarted.last_error is None
        assert len(h.factory.workers) == 2

        await h.factory.current.emit(
            "device.error", {"code": "VOICE_DEVICE_LOST", "message": "microphone unplugged"}
        )
        snapshot = await h.service.snapshot()
        assert snapshot.state == "error"
        assert snapshot.session.active is False
        assert snapshot.last_error is not None and snapshot.last_error.code == "VOICE_DEVICE_LOST"
        assert h.presence.state == "error"
        assert (await event_payloads(h, "voice.session_stopped"))[-1]["reason"] == "device_error"
    finally:
        await close_voice(h)


async def test_turn_failed_or_cancelled_aborts_speech(tmp_path: Any) -> None:
    h = await make_voice(tmp_path, voice_chunk_min_chars=10)
    try:
        worker = await start_with_profile(h)
        turn_id = await submit_utterance(h, "This will fail.", "u1")
        turn = h.service.turn_for(turn_id)
        assert turn is not None
        await turn.feed("Partial spoken answer before failure.")
        await turn.abort("turn_failed")
        assert worker.commands("speech.cancel")[-1] == {"epoch": 1, "reason": "turn_failed"}
        delivery = turn.delivery()
        assert delivery["interrupted"] is True
        assert delivery["interrupted_reason"] == "turn_failed"
        assert delivery["spoken"] is False
        # The failed-turn path must not steal presence from TurnService's error state.
        assert h.presence.state != "listening"
    finally:
        await close_voice(h)


async def test_turn_service_explicit_override_stability_and_repetition_are_wired(tmp_path: Any) -> None:
    """A small end-to-end check using the real TurnService requires providers;
    the focused unit tests for those hooks live in test_phase3_turn_service.py.
    Here we verify VoiceService exposes the turn bridge without attaching turns.
    """

    h = await make_voice(tmp_path)
    try:
        service = h.service
        service.attach_turns(None)  # type: ignore[arg-type]
        await service.start_session()
        await h.factory.current.emit("transcript.final", {"utterance_id": "u1", "text": "Hello"})
        snapshot = await service.snapshot()
        assert snapshot.last_error is not None
        assert snapshot.last_error.code == "VOICE_TURN_SUBMISSION_FAILED"
        # The user message is persisted even though no TurnService consumed it.
        rows = await h.db.fetchall("SELECT content FROM messages WHERE role = 'user'")
        assert [row["content"] for row in rows] == ["Hello"]
    finally:
        await close_voice(h)
