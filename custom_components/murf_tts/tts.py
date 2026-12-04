"""Text-to-speech entities for Murf AI.

One entity per model. Every entity offers all voices of its model; the voice
is chosen per language in the Assist pipeline or per call with ``voice``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

from homeassistant.components.tts import (
    ATTR_VOICE,
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
    TtsAudioType,
    Voice,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MurfConfigEntry
from .api import (
    MurfAuthError,
    MurfConnectionError,
    MurfError,
    MurfQuotaError,
    MurfRateLimitError,
    MurfVoice,
)
from .const import (
    ATTR_PITCH,
    ATTR_RATE,
    ATTR_STYLE,
    ATTR_VOLUME,
    AUDIO_FORMATS,
    CONF_AUDIO_FORMAT,
    CONF_FALCON_VOICE,
    CONF_GEN3_VOICE,
    CONF_PITCH,
    CONF_RATE,
    CONF_VOLUME,
    DEFAULT_AUDIO_FORMAT,
    DOMAIN,
    PITCH_RANGE,
    RATE_RANGE,
    TTS_FALCON,
    TTS_GEN3,
    VOLUME_RANGE,
)

PARALLEL_UPDATES = 0


def murf_device_info(entry: MurfConfigEntry) -> DeviceInfo:
    """The service device all Murf entities belong to."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Murf AI",
        entry_type=DeviceEntryType.SERVICE,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MurfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one TTS entity per model with a voice catalogue."""
    api = entry.runtime_data
    entities: list[MurfTTSEntity] = []
    if api.cached_voices(TTS_FALCON):
        entities.append(MurfFalconEntity(entry))
    if api.cached_voices(TTS_GEN3):
        entities.append(MurfGen3Entity(entry))
    async_add_entities(entities)


class MurfTTSEntity(TextToSpeechEntity):
    """Common code of the Murf TTS entities."""

    _attr_has_entity_name = True
    _model: str
    _default_voice_option: str
    _supports_volume = False

    def __init__(self, entry: MurfConfigEntry) -> None:
        """Initialize the entity."""
        self._entry = entry
        self._api = entry.runtime_data
        options = entry.options
        self._default_voice_id: str | None = options.get(self._default_voice_option)
        self._rate = int(options.get(CONF_RATE, 0))
        self._pitch = int(options.get(CONF_PITCH, 0))
        self._volume = int(options.get(CONF_VOLUME, 0))
        audio_format = str(options.get(CONF_AUDIO_FORMAT, DEFAULT_AUDIO_FORMAT))
        self._format = audio_format if audio_format in AUDIO_FORMATS else "mp3"

        self._attr_unique_id = f"{entry.entry_id}_{self._model}"
        self._attr_translation_key = self._model
        self._attr_device_info = murf_device_info(entry)
        self._attr_supported_options = [ATTR_VOICE, ATTR_STYLE, ATTR_RATE, ATTR_PITCH]
        if self._supports_volume:
            self._attr_supported_options.append(ATTR_VOLUME)

        languages = {
            language
            for voice in self._voices.values()
            for language in voice.ha_languages()
        }
        self._attr_supported_languages = sorted(languages)
        default_voice = self._voices.get(self._default_voice_id or "")
        self._attr_default_language = self._pick_default_language(
            default_voice, languages
        )

    # ---- voices and languages ----------------------------------------

    @property
    def _voices(self) -> dict[str, MurfVoice]:
        return self._api.cached_voices(self._model)

    def _pick_default_language(
        self, default_voice: MurfVoice | None, languages: set[str]
    ) -> str:
        """Provisional default; refined with HA's language once added to hass."""
        if default_voice is not None:
            return next(iter(sorted(default_voice.ha_languages())))
        for preferred in ("en-US", "en-GB"):
            if preferred in languages:
                return preferred
        return next(iter(sorted(languages)), "en-US")

    async def async_added_to_hass(self) -> None:
        """Prefer the Home Assistant language as default when a voice speaks it."""
        await super().async_added_to_hass()
        language = self.hass.config.language
        default_voice = self._voices.get(self._default_voice_id or "")
        candidates = [v for v in (default_voice,) if v] or list(self._voices.values())
        for voice in candidates:
            if locale := voice.locale_for(language):
                self._attr_default_language = next(
                    tag for tag, code in voice.ha_languages().items() if code == locale
                )
                return

    @callback
    def async_get_supported_voices(self, language: str) -> list[Voice] | None:
        """All voices that speak the language (exact locale or same language)."""
        matching = sorted(
            (voice for voice in self._voices.values() if voice.locale_for(language)),
            # Voices for exactly this region first, then the same language.
            key=lambda voice: (
                voice.exact_locale_for(language) is None,
                voice.label.casefold(),
            ),
        )
        return [Voice(voice.voice_id, voice.label) for voice in matching] or None

    def _resolve_voice(self, language: str | None, voice_id: str | None) -> MurfVoice:
        """Pick the voice for a request.

        An explicit voice wins. Otherwise the configured default voice is used
        if it speaks the language, else the first voice that does, preferring
        the default voice's gender.
        """
        language = language or self.default_language
        if voice_id:
            voice = self._voices.get(voice_id)
            if voice is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_voice",
                    translation_placeholders={"voice": voice_id},
                )
            return voice
        default = self._voices.get(self._default_voice_id or "")
        # Exact region first (en-US gets an American voice), then the same
        # language in another region. Within a tier the default voice wins,
        # then voices with the default voice's gender.
        for speaks in (MurfVoice.exact_locale_for, MurfVoice.locale_for):
            if default is not None and speaks(default, language):
                return default
            matching = sorted(
                (voice for voice in self._voices.values() if speaks(voice, language)),
                key=lambda voice: (
                    default is not None and voice.gender != default.gender,
                    voice.name.casefold(),
                ),
            )
            if matching:
                return matching[0]
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unsupported_language",
            translation_placeholders={"language": language},
        )

    # ---- request preparation -----------------------------------------

    @staticmethod
    def _int_option(
        options: dict[str, Any], key: str, value_range: tuple[int, int]
    ) -> int | None:
        if (value := options.get(key)) is None:
            return None
        low, high = value_range
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = None
        if number is None or not low <= number <= high:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_number",
                translation_placeholders={
                    "option": key,
                    "min": str(low),
                    "max": str(high),
                },
            )
        return number

    def _request(self, language: str | None, options: dict[str, Any]) -> dict[str, Any]:
        """Validate the options and build the arguments for the API call."""
        voice = self._resolve_voice(language, options.get(ATTR_VOICE))
        locale = voice.locale_for(language or self.default_language)
        if locale is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="voice_language",
                translation_placeholders={
                    "voice": voice.name,
                    "language": language or self.default_language,
                },
            )
        style = options.get(ATTR_STYLE)
        styles = voice.locales[locale].styles
        if style is not None and styles and style not in styles:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_style",
                translation_placeholders={
                    "style": str(style),
                    "voice": voice.name,
                    "styles": ", ".join(styles),
                },
            )
        rate = self._int_option(options, ATTR_RATE, RATE_RANGE)
        pitch = self._int_option(options, ATTR_PITCH, PITCH_RANGE)
        return {
            "voice_id": voice.voice_id,
            "locale": locale,
            "style": style,
            "rate": self._rate if rate is None else rate,
            "pitch": self._pitch if pitch is None else pitch,
            "audio_format": self._format,
        }

    def _to_ha_error(self, err: MurfError) -> HomeAssistantError:
        if isinstance(err, MurfAuthError):
            self._entry.async_start_reauth(self.hass)
            return HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        if isinstance(err, MurfRateLimitError):
            key = "rate_limited"
        elif isinstance(err, MurfQuotaError):
            key = "quota_exceeded"
        elif isinstance(err, MurfConnectionError):
            key = "cannot_connect"
        else:
            key = "request_failed"
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"error": str(err)},
        )


class MurfFalconEntity(MurfTTSEntity):
    """Falcon 2.1: streaming with low latency, made for voice assistants."""

    _model = TTS_FALCON
    _default_voice_option = CONF_FALCON_VOICE
    _supports_volume = True

    async def _async_open(
        self, message: str, language: str | None, options: dict[str, Any]
    ) -> AsyncIterator[bytes]:
        request = self._request(language, options)
        volume = self._int_option(options, ATTR_VOLUME, VOLUME_RANGE)
        try:
            return await self._api.async_falcon_stream(
                text=message,
                volume=self._volume if volume is None else volume,
                **request,
            )
        except MurfError as err:
            raise self._to_ha_error(err) from err

    async def _async_wrap(self, stream: AsyncIterator[bytes]) -> AsyncGenerator[bytes]:
        """Translate errors raised while the audio is still streaming."""
        try:
            async for chunk in stream:
                yield chunk
        except MurfError as err:
            raise self._to_ha_error(err) from err
        finally:
            if (aclose := getattr(stream, "aclose", None)) is not None:
                await aclose()

    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        """Stream audio back while Murf is still producing it."""
        message = "".join([chunk async for chunk in request.message_gen])
        stream = await self._async_open(message, request.language, request.options)
        return TTSAudioResponse(
            extension=self._format, data_gen=self._async_wrap(stream)
        )

    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        """Return the complete audio (cached, non-streamed playback)."""
        stream = await self._async_open(message, language, options)
        audio = b"".join([chunk async for chunk in self._async_wrap(stream)])
        return self._format, audio


class MurfGen3Entity(MurfTTSEntity):
    """Gen3: highest quality and the most styles; audio arrives in one piece."""

    _model = TTS_GEN3
    _default_voice_option = CONF_GEN3_VOICE

    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        """Synthesize the complete audio."""
        request = self._request(language, options)
        try:
            audio = await self._api.async_gen3_generate(text=message, **request)
        except MurfError as err:
            raise self._to_ha_error(err) from err
        return self._format, audio
