"""Config flow for the Murf AI integration."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import MurfApi, MurfAuthError, MurfError, MurfVoice
from .const import (
    API_KEY_URL,
    AUDIO_FORMATS,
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
    DEFAULT_AUDIO_FORMAT,
    DEFAULT_REGION,
    DEFAULT_STT_MODEL,
    DOMAIN,
    LOGGER,
    PITCH_RANGE,
    RATE_RANGE,
    REGIONS,
    STT_CHOICES,
    TTS_FALCON,
    TTS_GEN3,
    VOLUME_RANGE,
)

if TYPE_CHECKING:
    from . import MurfConfigEntry

AUTO_VOICE = "auto"


def _key_fingerprint(api_key: str) -> str:
    """Stable, non-reversible id for an API key (used as unique id)."""
    return hashlib.sha256(api_key.strip().encode()).hexdigest()[:16]


def _account_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_API_KEY, default=defaults.get(CONF_API_KEY, vol.UNDEFINED)
            ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            vol.Required(
                CONF_REGION, default=defaults.get(CONF_REGION, DEFAULT_REGION)
            ): SelectSelector(
                SelectSelectorConfig(
                    options=REGIONS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_REGION,
                )
            ),
        }
    )


async def _async_validate_key(hass: HomeAssistant, api_key: str) -> dict[str, str]:
    """Check the key against the voice catalogue. Return form errors."""
    api = MurfApi(hass, api_key.strip(), DEFAULT_REGION)
    try:
        await api.async_get_voices(TTS_FALCON)
    except MurfAuthError:
        return {"base": "invalid_auth"}
    except MurfError as err:
        LOGGER.warning("Could not reach Murf: %s", err)
        return {"base": "cannot_connect"}
    except Exception:
        LOGGER.exception("Unexpected error validating the Murf API key")
        return {"base": "unknown"}
    return {}


class MurfConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the account level config flow."""

    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MurfOptionsFlow:
        """Voices, voice defaults and speech-to-text settings."""
        return MurfOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key and region."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            await self.async_set_unique_id(_key_fingerprint(api_key))
            self._abort_if_unique_id_configured()
            errors = await _async_validate_key(self.hass, api_key)
            if not errors:
                return self.async_create_entry(
                    title="Murf AI",
                    data={**user_input, CONF_API_KEY: api_key},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_account_schema(user_input or {}),
            errors=errors,
            description_placeholders={"api_key_url": API_KEY_URL},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after Murf rejected the key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            errors = await _async_validate_key(self.hass, api_key)
            if not errors:
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(),
                    unique_id=_key_fingerprint(api_key),
                    data_updates={CONF_API_KEY: api_key},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_API_KEY): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
            description_placeholders={"api_key_url": API_KEY_URL},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the API key or the region."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            errors = await _async_validate_key(self.hass, api_key)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=_key_fingerprint(api_key),
                    data_updates={**user_input, CONF_API_KEY: api_key},
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_account_schema(user_input or entry.data),
            errors=errors,
            description_placeholders={"api_key_url": API_KEY_URL},
        )


class MurfOptionsFlow(OptionsFlow):
    """Default voices, voice settings and speech-to-text."""

    def _voice_options(self, voices: dict[str, MurfVoice]) -> list[SelectOptionDict]:
        """Voices that speak the Home Assistant language first, then the rest."""
        language = (self.hass.config.language or "en").split("-")[0].lower()

        def speaks_language(voice: MurfVoice) -> bool:
            return any(code.split("-")[0].lower() == language for code in voice.locales)

        ordered = sorted(
            voices.values(),
            key=lambda voice: (not speaks_language(voice), voice.label.casefold()),
        )
        auto_label = "Automatisch" if language == "de" else "Automatic"
        options = [SelectOptionDict(value=AUTO_VOICE, label=auto_label)]
        options.extend(
            SelectOptionDict(
                value=voice.voice_id,
                label=f"{voice.label} ({', '.join(sorted(voice.ha_languages()))})",
            )
            for voice in ordered
        )
        return options

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all options on one page."""
        entry: MurfConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        api = entry.runtime_data

        if user_input is not None:
            options = dict(user_input)
            for key in (CONF_RATE, CONF_PITCH, CONF_VOLUME):
                options[key] = int(options[key])
            for key in (CONF_FALCON_VOICE, CONF_GEN3_VOICE):
                if options.get(key) == AUTO_VOICE:
                    options.pop(key)
            keywords = options.get(CONF_STT_KEYWORDS, "")
            options[CONF_STT_KEYWORDS] = ", ".join(
                word.strip() for word in keywords.split(",") if word.strip()
            )
            return self.async_create_entry(data=options)

        current = entry.options
        fields: dict[Any, Any] = {}
        for model, key in (
            (TTS_FALCON, CONF_FALCON_VOICE),
            (TTS_GEN3, CONF_GEN3_VOICE),
        ):
            voices = api.cached_voices(model)
            if not voices:
                continue
            default = current.get(key)
            fields[
                vol.Required(key, default=default if default in voices else AUTO_VOICE)
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=self._voice_options(voices),
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )

        def slider(low_high: tuple[int, int]) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(
                    min=low_high[0],
                    max=low_high[1],
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                )
            )

        fields[vol.Required(CONF_RATE, default=current.get(CONF_RATE, 0))] = slider(
            RATE_RANGE
        )
        fields[vol.Required(CONF_PITCH, default=current.get(CONF_PITCH, 0))] = slider(
            PITCH_RANGE
        )
        fields[vol.Required(CONF_VOLUME, default=current.get(CONF_VOLUME, 0))] = slider(
            VOLUME_RANGE
        )
        fields[
            vol.Required(
                CONF_AUDIO_FORMAT,
                default=current.get(CONF_AUDIO_FORMAT, DEFAULT_AUDIO_FORMAT),
            )
        ] = SelectSelector(
            SelectSelectorConfig(
                options=AUDIO_FORMATS,
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=CONF_AUDIO_FORMAT,
            )
        )
        fields[
            vol.Required(
                CONF_STT_MODEL, default=current.get(CONF_STT_MODEL, DEFAULT_STT_MODEL)
            )
        ] = SelectSelector(
            SelectSelectorConfig(
                options=STT_CHOICES,
                mode=SelectSelectorMode.LIST,
                translation_key=CONF_STT_MODEL,
            )
        )
        fields[
            vol.Optional(CONF_STT_KEYWORDS, default=current.get(CONF_STT_KEYWORDS, ""))
        ] = TextSelector()
        fields[vol.Required(CONF_STT_BVC, default=current.get(CONF_STT_BVC, False))] = (
            BooleanSelector()
        )

        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))
