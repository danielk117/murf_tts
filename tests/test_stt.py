"""Tests for the Finch speech-to-text entity."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import MagicMock

import pytest
from homeassistant.components import stt
from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResultState,
)
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.murf_tts.const import (
    CONF_STT_BVC,
    CONF_STT_KEYWORDS,
    CONF_STT_MODEL,
)

from .conftest import FakeSession, FakeWebSocket

ENTITY_ID = "stt.murf_ai_finch"


def _metadata(language: str = "de-DE") -> SpeechMetadata:
    return SpeechMetadata(
        language=language,
        format=AudioFormats.WAV,
        codec=AudioCodecs.PCM,
        bit_rate=AudioBitRates.BITRATE_16,
        sample_rate=AudioSampleRates.SAMPLERATE_16000,
        channel=AudioChannels.CHANNEL_MONO,
    )


async def _audio(chunks: int = 10, size: int = 320) -> AsyncGenerator[bytes]:
    for index in range(chunks):
        yield bytes([index]) * size


def _entity(hass: HomeAssistant) -> stt.SpeechToTextEntity:
    entity = stt.async_get_speech_to_text_entity(hass, ENTITY_ID)
    assert entity is not None
    return entity


async def test_entity_capabilities(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Finch Global is the default and takes 16 kHz mono PCM."""
    entity = _entity(hass)
    assert "de-DE" in entity.supported_languages
    assert "en-GB" in entity.supported_languages
    assert "hi" not in entity.supported_languages
    assert entity.check_metadata(_metadata())


async def test_transcribe(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    finch_session: FakeSession,
    finch_ws: FakeWebSocket,
) -> None:
    """Audio is framed, the stream is closed and the final transcript returned."""
    result = await _entity(hass).async_process_audio_stream(_metadata(), _audio())
    assert result.result is SpeechResultState.SUCCESS
    assert result.text == "Schalte das Licht ein"

    call = finch_session.calls[0]
    assert call["url"] == "wss://us-east.api.murf.ai/v1/transcription/stream-input"
    assert call["params"] == {
        "model": "finch_global_1.0",
        "commit_mode": "manual",
        "language": "de",
    }
    assert call["headers"] == {"api-key": "test-api-key"}
    # 10 x 320 bytes are sent in frames of at least 1280 bytes
    assert [len(frame) for frame in finch_ws.sent_bytes] == [1280, 1280, 640]
    assert finch_ws.sent_json == [{"type": "CloseStream"}]


async def test_transcribe_indic_with_options(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    finch_session: FakeSession,
) -> None:
    """Finch Indic uses its own host, keywords and background voice removal."""
    entry = setup_integration
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_STT_MODEL: "finch_indic",
            CONF_STT_KEYWORDS: "Alexa, Hue",
            CONF_STT_BVC: True,
        },
    )
    await hass.async_block_till_done()
    entity = _entity(hass)
    assert "hi" in entity.supported_languages
    assert "de-DE" not in entity.supported_languages

    result = await entity.async_process_audio_stream(_metadata("en-IN"), _audio(2))
    assert result.result is SpeechResultState.SUCCESS
    call = finch_session.calls[0]
    assert call["url"] == "wss://in.api.murf.ai/v1/transcription/stream-input"
    assert call["params"] == {
        "model": "finch_indic_1.0",
        "commit_mode": "manual",
        "language": "en_IN",
        "keywords": "Alexa,Hue",
        "bvc": "true",
    }


async def test_stt_disabled(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_murf: MagicMock,
) -> None:
    """With speech-to-text off no STT entity is created."""
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, CONF_STT_MODEL: "disabled"}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID) is None


async def test_unsupported_language(
    hass: HomeAssistant, setup_integration: MockConfigEntry, finch_session: FakeSession
) -> None:
    """A language Finch Global does not know returns an error result."""
    result = await _entity(hass).async_process_audio_stream(
        _metadata("ja-JP"), _audio()
    )
    assert result.result is SpeechResultState.ERROR
    assert finch_session.calls == []


@pytest.mark.parametrize("close_code", [4004, 4005, 4002])
async def test_session_errors(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    close_code: int,
) -> None:
    """Close codes become an error result."""
    from unittest.mock import patch

    ws = FakeWebSocket(
        start=[{"type": "Error", "message": "nope"}], close_code=close_code
    )
    with patch(
        "custom_components.murf_tts.api.async_get_clientsession",
        return_value=FakeSession(ws),
    ):
        result = await _entity(hass).async_process_audio_stream(_metadata(), _audio())
    assert result.result is SpeechResultState.ERROR
    assert ws.sent_bytes == []


async def test_invalid_key_starts_reauth(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Close code 4001 starts reauthentication."""
    from unittest.mock import patch

    ws = FakeWebSocket(
        start=[{"type": "Error", "message": "Unauthorized"}], close_code=4001
    )
    with patch(
        "custom_components.murf_tts.api.async_get_clientsession",
        return_value=FakeSession(ws),
    ):
        result = await _entity(hass).async_process_audio_stream(_metadata(), _audio())
    assert result.result is SpeechResultState.ERROR
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_empty_transcript(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Silence is a successful, empty transcript."""
    from unittest.mock import patch

    ws = FakeWebSocket(on_close_stream=[{"type": "final", "transcript": ""}])
    with patch(
        "custom_components.murf_tts.api.async_get_clientsession",
        return_value=FakeSession(ws),
    ):
        result = await _entity(hass).async_process_audio_stream(_metadata(), _audio())
    assert result.result is SpeechResultState.SUCCESS
    assert result.text == ""
