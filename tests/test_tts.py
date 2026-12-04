"""Tests for setup and the Murf TTS entities."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import MagicMock

import httpx
import pytest
from homeassistant.components import tts
from homeassistant.components.tts import ATTR_VOICE, TTSAudioRequest
from homeassistant.components.tts.helper import get_engine_instance
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from murf.errors import BadRequestError, ForbiddenError, PaymentRequiredError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.murf_tts.const import (
    ATTR_PITCH,
    ATTR_RATE,
    ATTR_STYLE,
    ATTR_VOLUME,
)

from .conftest import AUDIO, GEN3_AUDIO, GEN3_URL, FakeTextToSpeech

FALCON = "tts.murf_ai_falcon_2_1"
GEN3 = "tts.murf_ai_gen3"


def _entity(hass: HomeAssistant, entity_id: str = FALCON) -> tts.TextToSpeechEntity:
    engine = get_engine_instance(hass, entity_id)
    assert isinstance(engine, tts.TextToSpeechEntity)
    return engine


async def _message(text: str) -> AsyncGenerator[str]:
    for word in text.split(" "):
        yield word + " "


async def test_setup_creates_one_entity_per_model(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """One device, one Falcon and one Gen3 entity, one STT entity."""
    assert setup_integration.state is ConfigEntryState.LOADED
    entries = er.async_entries_for_config_entry(
        entity_registry, setup_integration.entry_id
    )
    assert sorted(entry.entity_id for entry in entries) == [
        "stt.murf_ai_finch",
        FALCON,
        GEN3,
    ]
    assert (
        len(
            dr.async_entries_for_config_entry(
                device_registry, setup_integration.entry_id
            )
        )
        == 1
    )

    falcon = _entity(hass)
    assert falcon.supported_languages == ["de-DE", "en-GB", "en-US"]
    assert falcon.default_language == "de-DE"
    assert _entity(hass, GEN3).supported_languages == ["de-DE", "en-US"]


async def test_supported_voices_per_language(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Assist lists all voices of the model that speak the language."""
    falcon = _entity(hass)
    assert [v.voice_id for v in falcon.async_get_supported_voices("de-DE")] == [
        "de-DE-lia",
        "de-DE-matthias",
    ]
    # Exact region first, then the same language from other regions
    assert [v.voice_id for v in falcon.async_get_supported_voices("en-GB")] == [
        "de-DE-matthias",
        "en-US-natalie",
    ]
    # Same language, other region: still offered
    assert [v.voice_id for v in falcon.async_get_supported_voices("de-AT")] == [
        "de-DE-lia",
        "de-DE-matthias",
    ]
    assert falcon.async_get_supported_voices("ja-JP") is None


async def test_setup_invalid_key_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_murf: MagicMock,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """A rejected key puts the entry into reauth."""
    murf_tts_api.get_voices.side_effect = ForbiddenError(body={"error_message": "no"})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_setup_network_error_retries(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_murf: MagicMock,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """Network errors lead to a retry."""
    murf_tts_api.get_voices.side_effect = httpx.ConnectTimeout("timeout")
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_gen3_catalogue_fallback_and_absence(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_murf: MagicMock,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """An old catalogue name is tried; without Gen3 only Falcon is created."""
    calls: list[str] = []

    async def voices(model: str, **_: object) -> list:
        calls.append(model)
        if model == "falcon-2.1":
            from .conftest import FALCON_VOICES

            return FALCON_VOICES
        raise BadRequestError(body={"error_message": f"Invalid model '{model}'"})

    murf_tts_api.get_voices.side_effect = voices
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert calls == ["falcon-2.1", "gen3", "gen2"]
    assert hass.states.get(FALCON) is not None
    assert hass.states.get(GEN3) is None


async def test_falcon_uses_default_voice_and_options(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """Without a voice option the configured default voice is used."""
    extension, data = await _entity(hass).async_get_tts_audio("Hallo Welt", "de-DE", {})
    assert extension == "mp3"
    assert data == b"".join(AUDIO)
    assert murf_tts_api.stream_calls[-1] == {
        "text": "Hallo Welt",
        "voice_id": "de-DE-matthias",
        "model": "falcon-2.1",
        "format": "MP3",
        "channel_type": "MONO",
        "locale": "de-DE",
        "rate": 5,
        "pitch": -3,
        "volume_offset": 0,
    }


async def test_falcon_stream(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """Streaming joins the message and yields Murf's chunks."""
    response = await _entity(hass).async_stream_tts_audio(
        TTSAudioRequest(
            language="de-DE",
            options={ATTR_VOICE: "de-DE-lia"},
            message_gen=_message("Guten Morgen"),
        )
    )
    assert response.extension == "mp3"
    assert [chunk async for chunk in response.data_gen] == AUDIO
    assert murf_tts_api.stream_calls[-1]["voice_id"] == "de-DE-lia"


async def test_default_voice_falls_back_by_language(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """The male default voice cannot speak en-US: another voice is picked."""
    await _entity(hass).async_get_tts_audio("Hello", "en-US", {})
    assert murf_tts_api.stream_calls[-1]["voice_id"] == "en-US-natalie"
    assert murf_tts_api.stream_calls[-1]["locale"] == "en-US"

    # en-GB maps back to Murf's en-UK and the default voice speaks it
    await _entity(hass).async_get_tts_audio("Hello", "en-GB", {})
    call = murf_tts_api.stream_calls[-1]
    assert (call["voice_id"], call["locale"]) == ("de-DE-matthias", "en-UK")


async def test_per_call_options(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """Per-call options win over the defaults."""
    await _entity(hass).async_get_tts_audio(
        "Hallo",
        "de-DE",
        {
            ATTR_VOICE: "de-DE-lia",
            ATTR_STYLE: "Conversational",
            ATTR_RATE: "20",
            ATTR_PITCH: 10,
            ATTR_VOLUME: -20,
        },
    )
    call = murf_tts_api.stream_calls[-1]
    assert call["voice_id"] == "de-DE-lia"
    assert call["style"] == "Conversational"
    assert (call["rate"], call["pitch"], call["volume_offset"]) == (20, 10, -20)


@pytest.mark.parametrize(
    "options",
    [
        {ATTR_RATE: 99},
        {ATTR_VOICE: "xx-unknown"},
        {ATTR_STYLE: "Angry"},
        {ATTR_VOICE: "de-DE-lia", "language": "en-US"},
    ],
)
async def test_invalid_requests(
    hass: HomeAssistant, setup_integration: MockConfigEntry, options: dict
) -> None:
    """Invalid input is rejected before calling Murf."""
    language = options.pop("language", "de-DE")
    with pytest.raises(ServiceValidationError):
        await _entity(hass).async_get_tts_audio("Hallo", language, options)


async def test_unsupported_language(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """No voice for the language."""
    with pytest.raises(ServiceValidationError):
        await _entity(hass).async_get_tts_audio("Konnichiwa", "ja-JP", {})


async def test_gen3_generate_and_download(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
    http_client: MagicMock,
) -> None:
    """Gen3 synthesizes, then downloads the audio file."""
    extension, data = await _entity(hass, GEN3).async_get_tts_audio(
        "Willkommen", "de-DE", {ATTR_STYLE: "Calm"}
    )
    assert (extension, data) == ("mp3", GEN3_AUDIO)
    kwargs = murf_tts_api.generate.await_args.kwargs
    assert kwargs["voice_id"] == "de-DE-josephine"
    assert kwargs["model_version"] == "GEN3"
    assert kwargs["style"] == "Calm"
    assert http_client.get.await_args.args[0] == GEN3_URL


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (PaymentRequiredError(body={"errorMessage": "No balance"}), "No balance"),
        (BadRequestError(body={"errorMessage": "Invalid text"}), "Invalid text"),
        (httpx.ReadTimeout("slow"), "slow"),
    ],
)
async def test_synthesis_errors(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
    error: Exception,
    message: str,
) -> None:
    """SDK errors become translated Home Assistant errors."""
    murf_tts_api.stream_error = error
    with pytest.raises(HomeAssistantError) as exc_info:
        await _entity(hass).async_get_tts_audio("Hallo", "de-DE", {})
    assert exc_info.value.translation_placeholders["error"].endswith(message)


async def test_auth_error_during_synthesis_starts_reauth(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """A revoked key triggers reauth."""
    murf_tts_api.stream_error = ForbiddenError(body={"error_message": "revoked"})
    with pytest.raises(HomeAssistantError) as exc_info:
        await _entity(hass).async_get_tts_audio("Hallo", "de-DE", {})
    assert exc_info.value.translation_key == "invalid_auth"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_end_to_end_through_tts_manager(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """Audio requested the way media players get it."""
    for entity_id, expected in ((FALCON, b"".join(AUDIO)), (GEN3, GEN3_AUDIO)):
        media_source_id = tts.generate_media_source_id(
            hass, "Willkommen zu Hause", entity_id, language="de-DE", cache=False
        )
        extension, data = await tts.async_get_media_source_audio(hass, media_source_id)
        assert (extension, data) == ("mp3", expected)


async def test_unload(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """The entry unloads cleanly."""
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    assert setup_integration.state is ConfigEntryState.NOT_LOADED
