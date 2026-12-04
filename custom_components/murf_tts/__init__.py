"""The Murf AI integration (text-to-speech and speech-to-text)."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import MurfApi, MurfAuthError, MurfError
from .const import (
    AUDIO_FORMATS,
    CONF_AUDIO_FORMAT,
    CONF_FALCON_VOICE,
    CONF_PITCH,
    CONF_RATE,
    CONF_REGION,
    DEFAULT_REGION,
    DOMAIN,
    LOGGER,
    TTS_FALCON,
    TTS_GEN3,
)

PLATFORMS: list[Platform] = [Platform.STT, Platform.TTS]

type MurfConfigEntry = ConfigEntry[MurfApi]


async def async_setup_entry(hass: HomeAssistant, entry: MurfConfigEntry) -> bool:
    """Set up Murf AI from a config entry."""
    api = MurfApi(
        hass, entry.data[CONF_API_KEY], entry.data.get(CONF_REGION, DEFAULT_REGION)
    )

    # Loading the Falcon catalogue validates the key and lets the entities
    # report languages and voices without network calls later on.
    try:
        await api.async_get_voices(TTS_FALCON)
    except MurfAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except MurfError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    # Gen3 is optional: without its catalogue only its entity is left out.
    try:
        await api.async_get_voices(TTS_GEN3)
    except MurfError as err:
        LOGGER.warning("Gen3 voices are not available, skipping Gen3: %s", err)

    entry.runtime_data = api
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: MurfConfigEntry) -> None:
    """Reload when the options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: MurfConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: MurfConfigEntry) -> bool:
    """Migrate entries of version 1 (one subentry per voice) to version 2.

    Version 2 has one TTS entity per model that offers every voice. The first
    Falcon voice of version 1 becomes the default voice; its speed, pitch and
    audio format become the defaults of the entry. The voice subentries and
    their entities are removed.
    """
    if entry.version > 2:
        return False
    if entry.version == 2:
        return True

    options: dict[str, Any] = dict(entry.options)
    subentries = list(entry.subentries.values())
    for subentry in subentries:
        data = subentry.data
        if str(data.get("model", "falcon")).lower() == "falcon":
            options.setdefault(CONF_FALCON_VOICE, data.get("voice_id"))
            options.setdefault(CONF_RATE, int(data.get("rate", 0)))
            options.setdefault(CONF_PITCH, int(data.get("pitch", 0)))
            audio_format = str(data.get("audio_format", "mp3")).lower()
            if audio_format in AUDIO_FORMATS:
                options.setdefault(CONF_AUDIO_FORMAT, audio_format)
            break

    for subentry in subentries:
        hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)

    hass.config_entries.async_update_entry(entry, options=options, version=2)
    LOGGER.info(
        "Migrated Murf entry to version 2: %d voice entries replaced by one "
        "TTS entity per model",
        len(subentries),
    )
    return True
