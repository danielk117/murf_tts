"""Constants for the Murf AI integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "murf_tts"
LOGGER = logging.getLogger(__package__)

API_KEY_URL: Final = "https://murf.ai/api/dashboard"

# ---- config entry data ------------------------------------------------
CONF_REGION: Final = "region"

# ---- config entry options ---------------------------------------------
CONF_FALCON_VOICE: Final = "falcon_voice"
CONF_GEN3_VOICE: Final = "gen3_voice"
CONF_RATE: Final = "rate"
CONF_PITCH: Final = "pitch"
CONF_VOLUME: Final = "volume"
CONF_AUDIO_FORMAT: Final = "audio_format"
CONF_STT_MODEL: Final = "stt_model"
CONF_STT_KEYWORDS: Final = "stt_keywords"
CONF_STT_BVC: Final = "stt_bvc"

# ---- per-call TTS options (besides tts.ATTR_VOICE) ---------------------
ATTR_STYLE: Final = "style"
ATTR_RATE: Final = "rate"
ATTR_PITCH: Final = "pitch"
ATTR_VOLUME: Final = "volume"

# ---- regions for Falcon streaming --------------------------------------
# The voice catalogue and Gen3 synthesis are only served from api.murf.ai,
# speech-to-text is bound to the host of its model.
REGIONS: Final = [
    "global",
    "eu-central",
    "uk",
    "us-east",
    "us-west",
    "ca",
    "sa-east",
    "in",
    "jp",
    "kr",
    "au",
    "me",
]
DEFAULT_REGION: Final = "global"

# ---- text-to-speech models ---------------------------------------------
# Each model has its own voice catalogue; voice ids are not interchangeable.
TTS_FALCON: Final = "falcon"  # streaming, low latency (Falcon 2.1)
TTS_GEN3: Final = "gen3"  # synthesis, highest quality (Gen3)
TTS_MODELS: Final = [TTS_FALCON, TTS_GEN3]

FALCON_MODEL_ID: Final = "falcon-2.1"
GEN3_MODEL_VERSION: Final = "GEN3"
# Catalogue names accepted by GET /v1/speech/voices, newest first.
CATALOG_NAMES: Final = {
    TTS_FALCON: ("falcon-2.1",),
    TTS_GEN3: ("gen3", "gen2"),
}

# The format value doubles as the file extension for Home Assistant.
AUDIO_FORMATS: Final = ["mp3", "ogg", "wav", "flac"]
DEFAULT_AUDIO_FORMAT: Final = "mp3"

RATE_RANGE: Final = (-50, 50)
PITCH_RANGE: Final = (-50, 50)
VOLUME_RANGE: Final = (-50, 50)

# ---- speech-to-text (Finch) --------------------------------------------
STT_GLOBAL: Final = "finch_global"
STT_INDIC: Final = "finch_indic"
STT_DISABLED: Final = "disabled"
STT_CHOICES: Final = [STT_GLOBAL, STT_INDIC, STT_DISABLED]
DEFAULT_STT_MODEL: Final = STT_GLOBAL

STT_MODEL_IDS: Final = {
    STT_GLOBAL: "finch_global_1.0",
    STT_INDIC: "finch_indic_1.0",
}
STT_HOSTS: Final = {
    STT_GLOBAL: "us-east.api.murf.ai",
    STT_INDIC: "in.api.murf.ai",
}

# Home Assistant language tag -> Murf language value, per model.
STT_LANGUAGES: Final = {
    STT_GLOBAL: {
        "en": "en",
        "en-US": "en",
        "en-GB": "en",
        "en-AU": "en",
        "de": "de",
        "de-DE": "de",
        "de-AT": "de",
        "de-CH": "de",
        "es": "es",
        "es-ES": "es",
        "es-MX": "es",
        "fr": "fr",
        "fr-FR": "fr",
        "fr-BE": "fr",
        "fr-CA": "fr",
        "fr-CH": "fr",
        "it": "it",
        "it-IT": "it",
        "pt": "pt",
        "pt-PT": "pt",
        "pt-BR": "pt",
        "nl": "nl",
        "nl-NL": "nl",
        "nl-BE": "nl",
    },
    STT_INDIC: {
        "en-IN": "en_IN",
        "hi": "hi",
        "hi-IN": "hi",
        "as": "as",
        "bn": "bn",
        "bn-IN": "bn",
        "gu": "gu",
        "kn": "kn",
        "ml": "ml",
        "mr": "mr",
        "or": "or",
        "pa": "pa",
        "ta": "ta",
        "ta-IN": "ta",
        "te": "te",
    },
}
