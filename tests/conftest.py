"""Fixtures for the Murf AI tests."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.murf_tts.config_flow import _key_fingerprint
from custom_components.murf_tts.const import (
    CONF_FALCON_VOICE,
    CONF_PITCH,
    CONF_RATE,
    CONF_REGION,
    DOMAIN,
)

API_KEY = "test-api-key"
AUDIO = [b"ID3-first", b"-second", b"-third"]
GEN3_AUDIO = b"ID3-gen3-audio"
GEN3_URL = "https://murf-audio.example/file.mp3"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom_components in every test."""


def _locale(detail: str, styles: list[str]) -> SimpleNamespace:
    return SimpleNamespace(detail=detail, available_styles=styles)


def make_voice(
    voice_id: str, name: str, gender: str, locales: dict[str, SimpleNamespace]
) -> SimpleNamespace:
    """Build an object shaped like murf.types.ApiVoice."""
    return SimpleNamespace(
        voice_id=voice_id,
        display_name=name,
        gender=gender,
        description=None,
        locale=next(iter(locales)),
        display_language=None,
        available_styles=None,
        supported_locales=locales,
    )


FALCON_VOICES = [
    make_voice(
        "de-DE-matthias",
        "Matthias",
        "Male",
        {
            "de-DE": _locale("German (Germany)", ["Conversational"]),
            "en-UK": _locale("English (UK)", ["Conversational"]),
        },
    ),
    make_voice(
        "de-DE-lia",
        "Lia",
        "Female",
        {"de-DE": _locale("German (Germany)", ["Conversational"])},
    ),
    make_voice(
        "en-US-natalie",
        "Natalie",
        "Female",
        {"en-US": _locale("English (US & Canada)", ["Conversational"])},
    ),
]

GEN3_VOICES = [
    make_voice(
        "de-DE-josephine",
        "Josephine",
        "Female",
        {"de-DE": _locale("German (Germany)", ["Conversational", "Calm", "Promo"])},
    ),
    make_voice(
        "en-US-ken",
        "Ken",
        "Male",
        {"en-US": _locale("English (US & Canada)", ["Narration", "Promo"])},
    ),
]

CATALOGS = {"falcon-2.1": FALCON_VOICES, "gen3": GEN3_VOICES}


class FakeTextToSpeech:
    """Stand-in for AsyncMurf.text_to_speech."""

    def __init__(self) -> None:
        async def get_voices(model: str, **_: Any) -> list[SimpleNamespace]:
            return CATALOGS[model]

        self.get_voices = AsyncMock(side_effect=get_voices)
        self.generate = AsyncMock(
            return_value=SimpleNamespace(
                audio_file=GEN3_URL, encoded_audio=None, warning=None
            )
        )
        self.stream_calls: list[dict[str, Any]] = []
        self.stream_error: Exception | None = None
        # Errors for the next calls, one per call, before stream_error applies.
        self.stream_errors: list[Exception] = []

    def stream(self, **kwargs: Any) -> AsyncGenerator[bytes]:
        self.stream_calls.append(kwargs)
        error = self.stream_errors.pop(0) if self.stream_errors else self.stream_error

        async def _gen() -> AsyncGenerator[bytes]:
            if error is not None:
                raise error
            for chunk in AUDIO:
                yield chunk

        return _gen()


@pytest.fixture
def murf_tts_api() -> FakeTextToSpeech:
    """Shared fake text_to_speech API for all AsyncMurf instances."""
    return FakeTextToSpeech()


@pytest.fixture
def http_client() -> MagicMock:
    """Fake httpx client used to download Gen3 audio."""
    client = MagicMock()
    response = MagicMock(content=GEN3_AUDIO)
    response.raise_for_status = MagicMock()
    client.get = AsyncMock(return_value=response)
    return client


@pytest.fixture
def mock_murf(
    murf_tts_api: FakeTextToSpeech, http_client: MagicMock
) -> Generator[MagicMock]:
    """Replace the SDK client and the httpx client."""
    with (
        patch("custom_components.murf_tts.api.AsyncMurf") as client_cls,
        patch(
            "custom_components.murf_tts.api.get_async_client",
            return_value=http_client,
        ),
    ):
        client_cls.return_value.text_to_speech = murf_tts_api
        yield client_cls


# ---- Finch WebSocket fake ----------------------------------------------


class FakeWebSocket:
    """Scripted Finch WebSocket session."""

    def __init__(
        self,
        *,
        on_close_stream: list[dict[str, Any]] | None = None,
        start: list[dict[str, Any]] | None = None,
        close_code: int = 1000,
    ) -> None:
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        for item in start if start is not None else [{"type": "SessionStarted"}]:
            self._queue.put_nowait(item)
        self._on_close_stream = on_close_stream or []
        self._final_close_code = close_code
        self.close_code: int | None = None
        self.closed = False
        self.sent_bytes: list[bytes] = []
        self.sent_json: list[dict[str, Any]] = []
        if start is not None and not any(
            m.get("type") == "SessionStarted" for m in start
        ):
            # Murf reports a startup problem and closes right away.
            self._queue.put_nowait(None)

    async def __aenter__(self) -> FakeWebSocket:
        return self

    async def __aexit__(self, *args: object) -> None:
        self.closed = True

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> SimpleNamespace:
        item = await self._queue.get()
        if item is None:
            self.close_code = self._final_close_code
            self.closed = True
            raise StopAsyncIteration
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(item))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent_json.append(data)
        if data.get("type") == "CloseStream":
            for item in [*self._on_close_stream, None]:
                self._queue.put_nowait(item)


class FakeSession:
    """aiohttp session stand-in that hands out one FakeWebSocket."""

    def __init__(self, ws: FakeWebSocket) -> None:
        self.ws = ws
        self.calls: list[dict[str, Any]] = []

    def ws_connect(self, url: str, **kwargs: Any) -> FakeWebSocket:
        self.calls.append({"url": url, **kwargs})
        return self.ws


@pytest.fixture
def finch_ws() -> FakeWebSocket:
    """A Finch session that answers with one final transcript."""
    return FakeWebSocket(
        on_close_stream=[
            {"type": "partial", "transcript": "Schalte das"},
            {"type": "final", "transcript": "Schalte das Licht ein"},
        ]
    )


@pytest.fixture
def finch_session(finch_ws: FakeWebSocket) -> Generator[FakeSession]:
    """Patch the aiohttp session used for Finch."""
    session = FakeSession(finch_ws)
    with patch(
        "custom_components.murf_tts.api.async_get_clientsession", return_value=session
    ):
        yield session


# ---- config entries ------------------------------------------------------


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """A version 2 config entry with a default Falcon voice."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Murf AI",
        version=2,
        unique_id=_key_fingerprint(API_KEY),
        data={CONF_API_KEY: API_KEY, CONF_REGION: "eu-central"},
        options={CONF_FALCON_VOICE: "de-DE-matthias", CONF_RATE: 5, CONF_PITCH: -3},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_murf: MagicMock
) -> MockConfigEntry:
    """Set up the integration with the fake SDK."""
    hass.config.language = "de"
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
