"""Speech-to-text entity for Murf AI (Finch)."""

from __future__ import annotations

from collections.abc import AsyncIterable

from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResult,
    SpeechResultState,
    SpeechToTextEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MurfConfigEntry
from .api import MurfAuthError, MurfError
from .const import (
    CONF_STT_BVC,
    CONF_STT_KEYWORDS,
    CONF_STT_MODEL,
    DEFAULT_STT_MODEL,
    LOGGER,
    STT_DISABLED,
    STT_LANGUAGES,
)
from .tts import murf_device_info

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MurfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the Finch entity unless speech-to-text is switched off."""
    model = entry.options.get(CONF_STT_MODEL, DEFAULT_STT_MODEL)
    if model in STT_LANGUAGES:
        async_add_entities([MurfSTTEntity(entry, model)])
    elif model != STT_DISABLED:
        LOGGER.warning("Unknown speech-to-text model %s, skipping", model)


class MurfSTTEntity(SpeechToTextEntity):
    """Finch streaming speech-to-text."""

    _attr_has_entity_name = True
    _attr_translation_key = "finch"

    def __init__(self, entry: MurfConfigEntry, model: str) -> None:
        """Initialize the entity."""
        self._entry = entry
        self._api = entry.runtime_data
        self._model = model
        self._languages = STT_LANGUAGES[model]
        keywords = entry.options.get(CONF_STT_KEYWORDS, "")
        self._keywords = [word.strip() for word in keywords.split(",") if word.strip()]
        self._bvc = bool(entry.options.get(CONF_STT_BVC, False))
        self._attr_unique_id = f"{entry.entry_id}_stt"
        self._attr_device_info = murf_device_info(entry)

    @property
    def supported_languages(self) -> list[str]:
        """Languages Finch understands with the configured model."""
        return sorted(self._languages)

    @property
    def supported_formats(self) -> list[AudioFormats]:
        """Home Assistant sends WAV framed PCM."""
        return [AudioFormats.WAV]

    @property
    def supported_codecs(self) -> list[AudioCodecs]:
        """Raw PCM, which is Finch's default input."""
        return [AudioCodecs.PCM]

    @property
    def supported_bit_rates(self) -> list[AudioBitRates]:
        """16 bit samples."""
        return [AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[AudioSampleRates]:
        """16 kHz, Finch's default sample rate."""
        return [AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[AudioChannels]:
        """Mono."""
        return [AudioChannels.CHANNEL_MONO]

    def _murf_language(self, language: str) -> str | None:
        """Murf language value for a Home Assistant language tag."""
        if language in self._languages:
            return self._languages[language]
        lowered = {tag.lower(): value for tag, value in self._languages.items()}
        if language.lower() in lowered:
            return lowered[language.lower()]
        return lowered.get(language.split("-")[0].lower())

    async def async_process_audio_stream(
        self, metadata: SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> SpeechResult:
        """Send the audio to Finch and return the transcript."""
        language = self._murf_language(metadata.language)
        if language is None:
            LOGGER.warning("Finch does not support language %s", metadata.language)
            return SpeechResult(None, SpeechResultState.ERROR)
        try:
            text = await self._api.async_transcribe(
                stream,
                model=self._model,
                language=language,
                keywords=self._keywords,
                bvc=self._bvc,
            )
        except MurfAuthError as err:
            LOGGER.error("Murf rejected the API key: %s", err)
            self._entry.async_start_reauth(self.hass)
            return SpeechResult(None, SpeechResultState.ERROR)
        except MurfError as err:
            LOGGER.error("Murf speech-to-text failed: %s", err)
            return SpeechResult(None, SpeechResultState.ERROR)
        LOGGER.debug("Murf transcript: %s", text)
        return SpeechResult(text, SpeechResultState.SUCCESS)
