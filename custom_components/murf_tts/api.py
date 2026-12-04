"""Access to the Murf API.

Text-to-speech goes through the official Murf SDK. The SDK has no client for
the Finch streaming WebSocket, so speech-to-text talks to it directly with the
Home Assistant aiohttp session.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import httpx
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.httpx_client import get_async_client
from murf import AsyncMurf
from murf.core.api_error import ApiError
from murf.region import MurfRegion

from .const import (
    CATALOG_NAMES,
    FALCON_MODEL_ID,
    GEN3_MODEL_VERSION,
    LOGGER,
    STT_HOSTS,
    STT_MODEL_IDS,
    TTS_MODELS,
)

# Murf uses a few locale codes that are not valid BCP 47 tags.
_MURF_TO_HA_LOCALE = {"en-UK": "en-GB"}

# Audio is forwarded in frames of at least this size (40 ms of 16 kHz,
# 16 bit mono). Murf recommends 20 to 100 ms per frame.
STT_FRAME_BYTES = 1280
STT_CONNECT_TIMEOUT = 15
STT_RESULT_TIMEOUT = 20


def murf_locale_to_ha(locale: str) -> str:
    """Convert a Murf locale code to the language tag Home Assistant uses."""
    return _MURF_TO_HA_LOCALE.get(locale, locale)


class MurfError(Exception):
    """Base error for the Murf integration."""


class MurfAuthError(MurfError):
    """The API key was rejected."""


class MurfQuotaError(MurfError):
    """No balance left, or the plan does not allow the request."""


class MurfConnectionError(MurfError):
    """Murf could not be reached, is overloaded or answered with a server error."""


class MurfRequestError(MurfError):
    """Murf rejected the request (bad voice, style, text, ...)."""


@dataclass(frozen=True, slots=True)
class MurfLocale:
    """A locale a voice can speak, with its styles."""

    code: str
    label: str
    styles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MurfVoice:
    """A Murf voice as needed by the integration."""

    voice_id: str
    name: str
    gender: str | None
    description: str | None
    locales: dict[str, MurfLocale] = field(default_factory=dict)

    @property
    def label(self) -> str:
        """Human readable label for selectors."""
        label = f"{self.name} · {self.gender}" if self.gender else self.name
        if self.description:
            label = f"{label} – {self.description}"
        return label

    def ha_languages(self) -> dict[str, str]:
        """Home Assistant language tag -> Murf locale."""
        return {murf_locale_to_ha(code): code for code in self.locales}

    def exact_locale_for(self, language: str) -> str | None:
        """Murf locale for exactly this language and region."""
        for tag, code in self.ha_languages().items():
            if tag.lower() == language.lower():
                return code
        return None

    def locale_for(self, language: str) -> str | None:
        """Murf locale for a Home Assistant language, exact match first."""
        languages = self.ha_languages()
        if language in languages:
            return languages[language]
        lowered = {tag.lower(): code for tag, code in languages.items()}
        if language.lower() in lowered:
            return lowered[language.lower()]
        primary = language.split("-")[0].lower()
        for tag, code in sorted(languages.items()):
            if tag.split("-")[0].lower() == primary:
                return code
        return None


def _error_message(body: Any) -> str:
    """Extract the human readable message from a Murf error body."""
    if isinstance(body, dict):
        for key in ("errorMessage", "error_message", "message", "detail"):
            if body.get(key):
                return str(body[key])
    return str(body) if body else "unknown error"


def translate_error(err: Exception) -> MurfError:
    """Map SDK and transport exceptions to integration exceptions."""
    if isinstance(err, MurfError):
        return err
    if isinstance(err, ApiError):
        message = _error_message(err.body)
        status = err.status_code or 0
        if status in (401, 403):
            return MurfAuthError(message)
        if status == 402:
            return MurfQuotaError(message)
        if status in (408, 429) or status >= 500:
            return MurfConnectionError(f"HTTP {status}: {message}")
        return MurfRequestError(message)
    if isinstance(err, (httpx.HTTPError, aiohttp.ClientError, TimeoutError)):
        return MurfConnectionError(str(err) or type(err).__name__)
    return MurfError(str(err))


def _parse_voice(raw: Any) -> MurfVoice | None:
    """Turn an SDK ApiVoice into a MurfVoice."""
    if not raw.voice_id:
        return None
    locales: dict[str, MurfLocale] = {}
    for code, details in (raw.supported_locales or {}).items():
        locales[code] = MurfLocale(
            code=code,
            label=(details.detail if details and details.detail else code),
            styles=tuple(details.available_styles or ()) if details else (),
        )
    # Older catalogue entries only carry the primary locale.
    if not locales and raw.locale:
        locales[raw.locale] = MurfLocale(
            code=raw.locale,
            label=raw.display_language or raw.locale,
            styles=tuple(raw.available_styles or ()),
        )
    gender = raw.gender if isinstance(raw.gender, str) else None
    return MurfVoice(
        voice_id=raw.voice_id,
        name=raw.display_name or raw.voice_id,
        gender=gender,
        description=raw.description or None,
        locales=locales,
    )


# ---- speech-to-text close codes (Finch WebSocket) ----------------------
_WS_CLOSE_ERRORS: dict[int, type[MurfError]] = {
    4001: MurfAuthError,
    4002: MurfRequestError,
    4004: MurfConnectionError,  # concurrency limit
    4005: MurfQuotaError,
    4008: MurfRequestError,  # no audio for too long
}


class MurfApi:
    """Access to the Murf API for one account."""

    def __init__(self, hass: HomeAssistant, api_key: str, region: str) -> None:
        """Create the clients.

        Catalogue and Gen3 synthesis use api.murf.ai, Falcon streaming uses
        the configured region.
        """
        self._hass = hass
        self._api_key = api_key
        self._http = get_async_client(hass)
        self._catalog = AsyncMurf(api_key=api_key, httpx_client=self._http)
        self._speech = AsyncMurf(
            api_key=api_key, region=MurfRegion(region), httpx_client=self._http
        )
        self._voices: dict[str, dict[str, MurfVoice]] = {}

    # ---- voices -----------------------------------------------------

    async def async_get_voices(
        self, model: str, *, refresh: bool = False
    ) -> dict[str, MurfVoice]:
        """Return the voices of a TTS model, keyed by voice id (cached)."""
        if model not in TTS_MODELS:
            raise MurfRequestError(f"Unknown model {model}")
        if not refresh and model in self._voices:
            return self._voices[model]

        names = CATALOG_NAMES[model]
        raw_voices: list[Any] = []
        for index, name in enumerate(names):
            try:
                raw_voices = await self._catalog.text_to_speech.get_voices(model=name)
                break
            except Exception as err:
                error = translate_error(err)
                # Murf renamed catalogues before; try the older name next.
                if isinstance(error, MurfRequestError) and index + 1 < len(names):
                    LOGGER.debug("Catalogue %s rejected (%s), trying next", name, error)
                    continue
                raise error from err

        voices: dict[str, MurfVoice] = {}
        for raw in raw_voices:
            if voice := _parse_voice(raw):
                voices[voice.voice_id] = voice
        LOGGER.debug("Loaded %d Murf voices for %s", len(voices), model)
        self._voices[model] = voices
        return voices

    def cached_voices(self, model: str) -> dict[str, MurfVoice]:
        """Return the cached voices of a model without a network call."""
        return self._voices.get(model, {})

    # ---- Falcon 2.1 (streaming) ---------------------------------------

    async def async_falcon_stream(
        self,
        *,
        text: str,
        voice_id: str,
        audio_format: str,
        locale: str | None = None,
        style: str | None = None,
        rate: int | None = None,
        pitch: int | None = None,
        volume: int | None = None,
    ) -> AsyncGenerator[bytes]:
        """Start Falcon synthesis and return the audio as an async generator.

        The first chunk is fetched before returning, so authentication and
        validation errors are raised here and not in the middle of playback.
        """
        optional = {
            "locale": locale,
            "style": style,
            "rate": rate,
            "pitch": pitch,
            "volume_offset": volume,
        }
        stream: AsyncIterator[bytes] = self._speech.text_to_speech.stream(
            text=text,
            voice_id=voice_id,
            model=FALCON_MODEL_ID,
            format=audio_format.upper(),
            channel_type="MONO",
            # The SDK would serialise None as JSON null.
            **{key: value for key, value in optional.items() if value is not None},
        )
        try:
            first_chunk = await anext(stream)
        except StopAsyncIteration as err:
            raise MurfRequestError("Murf returned no audio") from err
        except Exception as err:
            await _aclose(stream)
            raise translate_error(err) from err

        async def _audio() -> AsyncGenerator[bytes]:
            try:
                yield first_chunk
                async for chunk in stream:
                    yield chunk
            except (ApiError, httpx.HTTPError) as err:
                raise translate_error(err) from err
            finally:
                await _aclose(stream)

        return _audio()

    # ---- Gen3 (synthesis) ---------------------------------------------

    async def async_gen3_generate(
        self,
        *,
        text: str,
        voice_id: str,
        audio_format: str,
        locale: str | None = None,
        style: str | None = None,
        rate: int | None = None,
        pitch: int | None = None,
    ) -> bytes:
        """Synthesize with Gen3 and return the complete audio."""
        optional = {"locale": locale, "style": style, "rate": rate, "pitch": pitch}
        try:
            response = await self._catalog.text_to_speech.generate(
                text=text,
                voice_id=voice_id,
                model_version=GEN3_MODEL_VERSION,
                format=audio_format.upper(),
                channel_type="MONO",
                **{key: value for key, value in optional.items() if value is not None},
            )
        except Exception as err:
            raise translate_error(err) from err

        if response.warning:
            LOGGER.debug("Murf warning: %s", response.warning)
        if response.encoded_audio:
            return base64.b64decode(response.encoded_audio)
        if not response.audio_file:
            raise MurfRequestError("Murf returned no audio")
        try:
            download = await self._http.get(response.audio_file, timeout=60)
            download.raise_for_status()
        except httpx.HTTPError as err:
            raise MurfConnectionError(f"Audio download failed: {err}") from err
        return download.content

    # ---- Finch speech-to-text -----------------------------------------

    async def async_transcribe(
        self,
        audio: AsyncIterable[bytes],
        *,
        model: str,
        language: str | None,
        keywords: list[str] | None = None,
        bvc: bool = False,
    ) -> str:
        """Stream 16 kHz 16 bit mono PCM to Finch and return the transcript.

        The session uses manual commit, so pauses inside the utterance do not
        split it; the turn ends when Home Assistant's stream ends.
        """
        params: dict[str, str] = {
            "model": STT_MODEL_IDS[model],
            "commit_mode": "manual",
        }
        if language:
            params["language"] = language
        if keywords:
            params["keywords"] = ",".join(keywords)
        if bvc:
            params["bvc"] = "true"
        url = f"wss://{STT_HOSTS[model]}/v1/transcription/stream-input"
        session = async_get_clientsession(self._hass)

        try:
            async with session.ws_connect(
                url,
                params=params,
                # The header keeps the key out of URLs that proxies may log.
                headers={"api-key": self._api_key},
                timeout=aiohttp.ClientWSTimeout(ws_close=STT_CONNECT_TIMEOUT),
                heartbeat=None,
            ) as ws:
                return await _run_stt_session(ws, audio)
        except MurfError:
            raise
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                raise MurfAuthError(err.message) from err
            raise MurfConnectionError(f"HTTP {err.status}: {err.message}") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise translate_error(err) from err


async def _run_stt_session(
    ws: aiohttp.ClientWebSocketResponse, audio: AsyncIterable[bytes]
) -> str:
    """Send audio and collect final transcripts until Murf closes the session."""
    finals: list[str] = []
    started = asyncio.Event()
    error_message: str | None = None

    async def _receive() -> None:
        nonlocal error_message
        async for msg in ws:
            if msg.type is not aiohttp.WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                LOGGER.debug("Ignoring non-JSON message from Murf: %s", msg.data)
                continue
            kind = data.get("type")
            if kind == "SessionStarted":
                LOGGER.debug("Murf STT session %s started", data.get("session_id"))
                started.set()
            elif kind == "final":
                if text := (data.get("transcript") or "").strip():
                    finals.append(text)
            elif kind == "Error":
                error_message = str(data.get("message") or "unknown error")
                LOGGER.debug("Murf STT error: %s", error_message)
            elif kind == "QuotaWarning":
                LOGGER.warning(
                    "Murf balance is running low (%s left)", data.get("remaining_funds")
                )
        started.set()  # wake up the sender if the socket closed early

    receiver = asyncio.create_task(_receive())
    try:
        async with asyncio.timeout(STT_CONNECT_TIMEOUT):
            await started.wait()
        if not ws.closed:
            buffer = bytearray()
            async for chunk in audio:
                buffer.extend(chunk)
                if len(buffer) >= STT_FRAME_BYTES:
                    await ws.send_bytes(bytes(buffer))
                    buffer.clear()
                if ws.closed:
                    break
            if not ws.closed:
                if buffer:
                    await ws.send_bytes(bytes(buffer))
                await ws.send_json({"type": "CloseStream"})
        async with asyncio.timeout(STT_RESULT_TIMEOUT):
            await receiver
    except TimeoutError as err:
        raise MurfConnectionError("Timed out waiting for Murf") from err
    finally:
        if not receiver.done():
            receiver.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await receiver

    code = ws.close_code
    if code in _WS_CLOSE_ERRORS:
        raise _WS_CLOSE_ERRORS[code](error_message or f"closed with code {code}")
    if error_message and not finals:
        raise MurfRequestError(error_message)
    return " ".join(finals)


async def _aclose(stream: AsyncIterator[bytes]) -> None:
    """Close an async generator if it supports it."""
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        await aclose()
