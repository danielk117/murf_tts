"""Falcon routing and Murf's concurrency limit (HTTP 429)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components import tts
from homeassistant.components.tts.helper import get_engine_instance
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from murf.errors import TooManyRequestsError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.murf_tts.const import CONF_REGION

from .conftest import AUDIO, FakeTextToSpeech

FALCON = "tts.murf_ai_falcon_2_1"


def _too_many(retry_after: str | None = None) -> TooManyRequestsError:
    return TooManyRequestsError(
        body={"errorMessage": "Concurrency limit reached"},
        headers={"Retry-After": retry_after} if retry_after else {},
    )


def _entity(hass: HomeAssistant) -> tts.TextToSpeechEntity:
    engine = get_engine_instance(hass, FALCON)
    assert isinstance(engine, tts.TextToSpeechEntity)
    return engine


@pytest.fixture(autouse=True)
def no_sleep():
    """Do not wait for real between retries; record the delays."""
    delays: list[float] = []

    async def _sleep(delay: float) -> None:
        delays.append(delay)

    with patch("custom_components.murf_tts.api._async_sleep", _sleep):
        yield delays


def _environments(mock_murf: MagicMock) -> list[str]:
    """global_router of every AsyncMurf created with an environment."""
    return [
        call.kwargs["environment"].global_router
        for call in mock_murf.call_args_list
        if "environment" in call.kwargs
    ]


async def test_stream_goes_to_configured_region(
    hass: HomeAssistant, setup_integration: MockConfigEntry, mock_murf: MagicMock
) -> None:
    """The SDK would send streams to global.api.murf.ai for every region."""
    assert _environments(mock_murf) == ["https://eu-central.api.murf.ai"]


async def test_global_region_has_us_east_fallback(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_murf: MagicMock
) -> None:
    """With "global" US East is prepared as fallback."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_REGION: "global"}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert _environments(mock_murf) == [
        "https://global.api.murf.ai",
        "https://us-east.api.murf.ai",
    ]


async def test_retry_after_429(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
    no_sleep: list[float],
) -> None:
    """A busy slot is retried, honouring Retry-After (capped)."""
    murf_tts_api.stream_errors = [_too_many("1"), _too_many("30")]
    _, data = await _entity(hass).async_get_tts_audio("Hallo", "de-DE", {})
    assert data == b"".join(AUDIO)
    assert len(murf_tts_api.stream_calls) == 3
    assert no_sleep == [1.0, 2.0]


async def test_persistent_429_gives_clear_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """After the retries the user gets the concurrency message, not 'unreachable'."""
    murf_tts_api.stream_error = _too_many()
    with pytest.raises(HomeAssistantError) as exc_info:
        await _entity(hass).async_get_tts_audio("Hallo", "de-DE", {})
    assert exc_info.value.translation_key == "rate_limited"
    # eu-central has no fallback: 3 attempts
    assert len(murf_tts_api.stream_calls) == 3


async def test_global_falls_back_to_us_east(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_murf: MagicMock,
    murf_tts_api: FakeTextToSpeech,
) -> None:
    """With "global", US East is tried after the retries."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_REGION: "global"}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    murf_tts_api.stream_errors = [_too_many()] * 3
    _, data = await _entity(hass).async_get_tts_audio("Hallo", "de-DE", {})
    assert data == b"".join(AUDIO)
    assert len(murf_tts_api.stream_calls) == 4


async def test_own_requests_are_queued(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """At most 2 Falcon streams run at once; slots come back when done."""
    api = setup_integration.runtime_data
    kwargs = {"text": "Hallo", "voice_id": "de-DE-lia", "audio_format": "mp3"}

    first = await api.async_falcon_stream(**kwargs)
    second = await api.async_falcon_stream(**kwargs)
    with (
        patch("custom_components.murf_tts.api.FALCON_SLOT_TIMEOUT", 0.05),
        pytest.raises(Exception, match="same time"),
    ):
        await api.async_falcon_stream(**kwargs)

    assert b"".join([chunk async for chunk in first]) == b"".join(AUDIO)
    third = await api.async_falcon_stream(**kwargs)
    await second.aclose()
    await third.aclose()
    # All slots free again
    for _ in range(2):
        stream = await api.async_falcon_stream(**kwargs)
        await stream.aclose()


async def test_dropped_stream_frees_its_slot(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Audio that is never read nor closed does not keep its slot forever."""
    import gc

    api = setup_integration.runtime_data
    kwargs = {"text": "Hallo", "voice_id": "de-DE-lia", "audio_format": "mp3"}
    for _ in range(3):
        stream = await api.async_falcon_stream(**kwargs)
        del stream
        gc.collect()
        await hass.async_block_till_done()
    assert api._falcon_active == 0


async def test_entity_stream_releases_slots(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Many requests through the entity in a row never exhaust the slots."""
    for _ in range(5):
        await _entity(hass).async_get_tts_audio("Hallo", "de-DE", {})
    assert setup_integration.runtime_data._falcon_active == 0
