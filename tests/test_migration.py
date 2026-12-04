"""Tests for the migration from version 1 (one subentry per voice)."""

from __future__ import annotations

from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.murf_tts.const import (
    CONF_AUDIO_FORMAT,
    CONF_FALCON_VOICE,
    CONF_PITCH,
    CONF_RATE,
    CONF_REGION,
    DOMAIN,
)


def _v1_subentry(title: str, model: str, voice_id: str) -> ConfigSubentryData:
    return ConfigSubentryData(
        subentry_type="tts",
        title=title,
        unique_id=None,
        data={
            "model": model,
            "locale": "de-DE",
            "voice_id": voice_id,
            "style": "Conversational",
            "rate": 7,
            "pitch": 2,
            "audio_format": "OGG",
        },
    )


async def test_migrate_v1_entry(
    hass: HomeAssistant,
    mock_murf: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Voice subentries are replaced by one entity per model."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Murf AI",
        version=1,
        data={CONF_API_KEY: "key", CONF_REGION: "global"},
        subentries_data=[
            _v1_subentry("Lia Gen2", "gen2", "de-DE-lia"),
            _v1_subentry("Matthias", "FALCON", "de-DE-matthias"),
        ],
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 2
    assert entry.subentries == {}
    assert entry.options == {
        CONF_FALCON_VOICE: "de-DE-matthias",
        CONF_RATE: 7,
        CONF_PITCH: 2,
        CONF_AUDIO_FORMAT: "ogg",
    }
    entity_ids = sorted(
        e.entity_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    )
    assert entity_ids == [
        "stt.murf_ai_finch",
        "tts.murf_ai_falcon_2_1",
        "tts.murf_ai_gen3",
    ]


async def test_future_version_is_rejected(
    hass: HomeAssistant, mock_murf: MagicMock
) -> None:
    """Downgrades are refused."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=3, data={CONF_API_KEY: "key", CONF_REGION: "global"}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
