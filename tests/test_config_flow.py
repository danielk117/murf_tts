"""Tests for the Murf AI config and options flow."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from murf.errors import ForbiddenError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.murf_tts.const import (
    CONF_AUDIO_FORMAT,
    CONF_FALCON_VOICE,
    CONF_GEN3_VOICE,
    CONF_PITCH,
    CONF_RATE,
    CONF_REGION,
    CONF_STT_BVC,
    CONF_STT_KEYWORDS,
    CONF_STT_MODEL,
    CONF_VOLUME,
    DOMAIN,
)

from .conftest import API_KEY, FakeTextToSpeech


async def test_user_flow_creates_entry(
    hass: HomeAssistant, mock_murf: MagicMock
) -> None:
    """A valid key creates the account entry with version 2."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: f"  {API_KEY} ", CONF_REGION: "eu-central"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_API_KEY: API_KEY, CONF_REGION: "eu-central"}
    assert result["result"].version == 2


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ForbiddenError(body={"error_message": "Invalid 'api-key'"}), "invalid_auth"),
        (httpx.ConnectError("boom"), "cannot_connect"),
    ],
)
async def test_user_flow_errors_and_recovery(
    hass: HomeAssistant,
    mock_murf: MagicMock,
    murf_tts_api: FakeTextToSpeech,
    error: Exception,
    expected: str,
) -> None:
    """Errors are shown and the flow recovers."""
    original = murf_tts_api.get_voices.side_effect
    murf_tts_api.get_voices.side_effect = error
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY, CONF_REGION: "global"}
    )
    assert result["errors"] == {"base": expected}

    murf_tts_api.get_voices.side_effect = original
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY, CONF_REGION: "global"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_duplicate_key(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The same key cannot be added twice."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY, CONF_REGION: "global"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Reauth stores the new key and keeps the region."""
    entry = setup_integration
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == "new-key"
    assert entry.data[CONF_REGION] == "eu-central"


async def test_reconfigure_flow(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Region can be changed."""
    entry = setup_integration
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY, CONF_REGION: "uk"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_REGION] == "uk"


async def test_options_flow(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """All settings live in one options form."""
    entry = setup_integration
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema

    falcon_options = schema[CONF_FALCON_VOICE].config["options"]
    # "auto" first, then German speaking voices (HA language is de) first
    assert [o["value"] for o in falcon_options] == [
        "auto",
        "de-DE-lia",
        "de-DE-matthias",
        "en-US-natalie",
    ]
    assert falcon_options[2]["label"] == "Matthias · Male (de-DE, en-GB)"
    assert CONF_GEN3_VOICE in schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_FALCON_VOICE: "de-DE-lia",
            CONF_GEN3_VOICE: "auto",
            CONF_RATE: -10.0,
            CONF_PITCH: 0,
            CONF_VOLUME: 15.0,
            CONF_AUDIO_FORMAT: "ogg",
            CONF_STT_MODEL: "finch_global",
            CONF_STT_KEYWORDS: " Wohnzimmer,, Küche ,Hue ",
            CONF_STT_BVC: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_FALCON_VOICE: "de-DE-lia",
        CONF_RATE: -10,
        CONF_PITCH: 0,
        CONF_VOLUME: 15,
        CONF_AUDIO_FORMAT: "ogg",
        CONF_STT_MODEL: "finch_global",
        CONF_STT_KEYWORDS: "Wohnzimmer, Küche, Hue",
        CONF_STT_BVC: True,
    }
    await hass.async_block_till_done()
    assert hass.states.get("tts.murf_ai_falcon_2_1") is not None
