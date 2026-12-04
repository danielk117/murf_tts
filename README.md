# Murf AI for Home Assistant

Text-to-speech and speech-to-text for Home Assistant with the official [Murf AI API](https://murf.ai/api) and the official `murf` Python SDK.

One Murf account is one integration entry. It provides:

| Entity | Model | Use |
|---|---|---|
| `tts.murf_ai_falcon_2_1` | Falcon 2.1 | Streaming TTS with very low latency, best for Assist |
| `tts.murf_ai_gen3` | Gen3 | Most natural sound and most styles, audio arrives in one piece |
| `stt.murf_ai_finch` | Finch | Streaming speech-to-text for Assist |

Each TTS entity offers **all voices** of its model. In a voice assistant you pick the engine, the language and then the voice; there is nothing to set up per voice.

## Features

- Voice catalogue loaded from Murf; every language a voice speaks is offered (Murf's `en-UK` is exposed as `en-GB`)
- Voice per language in Assist, per call with `voice`, or a default voice per model
- Automatic voice choice: exact region first (`en-US` gets an American voice), then the same language, preferring the default voice's gender
- Per-call `style`, `rate`, `pitch` and (Falcon) `volume`
- Finch speech-to-text over Murf's streaming WebSocket, with keywords and background voice removal
- Region selection for Falcon synthesis
- Reauthentication when the key is revoked, English and German UI

## Requirements

- Home Assistant 2026.2 or newer
- A Murf API key from the [Murf API dashboard](https://murf.ai/api/dashboard). The API is billed separately from Murf Studio.

## Installation

**HACS:** HACS → three-dot menu → *Custom repositories* → add this repository as *Integration* → install **Murf AI** → restart.

**Manual:** copy `custom_components/murf_tts` to `<config>/custom_components/` and restart.

## Setup

1. *Settings → Devices & services → Add integration → Murf AI*
2. Enter the API key and the region for Falcon
3. Optional: *Configure* on the entry for default voices, speed, pitch, volume, audio format and speech-to-text

### Assist

*Settings → Voice assistants → your assistant*:

- **Speech-to-text:** Murf AI Finch
- **Text-to-speech:** Murf AI Falcon 2.1, then choose language and voice

## Usage

```yaml
action: tts.speak
target:
  entity_id: tts.murf_ai_falcon_2_1
data:
  media_player_entity_id: media_player.kitchen
  message: "Die Waschmaschine ist fertig."
  language: de-DE
  options:
    voice: de-DE-matthias   # optional, otherwise the default voice
    rate: 5                 # -50 .. 50
    pitch: -3               # -50 .. 50
    volume: 10              # -50 .. 50, Falcon only
```

Styles depend on voice and model. Gen3 voices have many (`Promo`, `Calm`, `Narration` …), Falcon 2.1 voices mostly `Conversational`. An unknown style is rejected with a list of the available ones.

## Murf limits

Murf limits simultaneous requests per plan. On Free and Pay-as-you-go, Falcon 2.1 allows **2 at a time per region (5 in US East)**; a slot stays busy until the audio is finished. The integration queues its own parallel Falcon requests, retries briefly when Murf answers "Concurrency limit reached" (HTTP 429), and with region **Global** falls back to US East. If you often see the limit (several speakers announcing at once), choose region **US East** or ask Murf for a higher limit. Gen3 allows 5 simultaneous requests.

## Speech-to-text

| Option | Servers | Languages |
|---|---|---|
| Finch Global (default) | US East | English, German, Spanish, French, Italian, Portuguese, Dutch |
| Finch Indic | India | Indian English, Hindi and 10 more Indian languages |
| Off | | No STT entity |

Home Assistant sends 16 kHz 16-bit mono audio, which Finch takes as is. The session uses Murf's manual commit mode, so pauses inside a command do not cut it off; it ends when Home Assistant stops recording.

## Privacy and costs

- Text you synthesize and speech you transcribe is processed by Murf. Finch runs on servers in the US or India, independent of the Falcon region.
- Do not send personal data you would not want to leave your network.
- Finch costs USD 0.12 per hour of audio (per second). Home Assistant caches TTS audio by default, so repeated messages are not charged again.

## Upgrading from 1.x

Version 1 created one entry per voice. On first start, 2.0 migrates automatically: the voice entries and their entities are removed, the first Falcon voice becomes the default voice, and its speed, pitch and format become the defaults. Update automations and Assist pipelines to the new entity ids above.

## Development

```bash
pip install -r requirements_test.txt
pytest
```

The tests replace the Murf SDK and the Finch WebSocket with fakes and run against a real Home Assistant core.

## License

MIT
