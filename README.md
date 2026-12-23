# CLIPPER

Self-hosted video clipping tool that turns long videos and live streams into captioned 9:16 vertical clips for YouTube Shorts, Instagram Reels, and TikTok.

- **Repo:** [github.com/RENAAME01/CLIPPER](https://github.com/RENAAME01/CLIPPER)
- **Version:** `v2.0.0` ([CHANGELOG.md](CHANGELOG.md))
- **License:** [MIT](LICENSE) — forked from [PeakCut](https://github.com/haziqahmedqasmi/PeakCut)

## Screenshots

| Dashboard | Landing Page |
| :---: | :---: |
| ![CLIPPER Dashboard](screenshots/dashboard.png) | ![CLIPPER Landing Page](screenshots/landing.png) |

## What It Does

- **Clip detection** — Paste a YouTube, Twitch, or Kick URL (or upload a file). CLIPPER transcribes the audio, picks candidate segments using the transcript and audio energy, writes titles/hooks, and renders 9:16 MP4s with synced word-by-word captions.
- **Auto framing & split-screen** — Keeps speakers centered in 9:16 or splits facecam + gameplay/screen into a stacked vertical layout.
- **Manual frame crop** — Lock custom facecam and screen crop boxes per video or creator when auto-framing isn't enough.
- **Live stream clipping** — Records active streams into a rolling buffer and cuts clips on the fly from loudness, chat activity, and transcript triggers.
- **Voice dubbing** (`studio/dub.py`) — Multi-language TTS dubbing via `edge-tts` mixed over ducked original audio.
- **Telegram bot** (`studio/telegram_bot.py`) — Queue jobs, tweak render options, receive finished MP4s, and trigger posts from Telegram.
- **Local-first by default** — Opens straight into the dashboard with no login screen (`PEAKCUT_ACCOUNTS=0`). Multi-user auth, TOTP 2FA, and social connectors (YouTube, Instagram, TikTok) are built in if you deploy it on a server.
- **Bring your own model** — Works with Gemini, OpenAI, xAI, Groq, OpenRouter, Anthropic, Ollama, or any OpenAI-compatible endpoint. Without an API key, it falls back to audio loudness.
- **No frontend build step** — Plain HTML, CSS, and JS served directly by FastAPI. Speech-to-text runs locally (`sherpa-onnx` / `faster-whisper`).

## Layout

```text
CLIPPER/
├── studio/
│   ├── server.py           # FastAPI routes, request gate, limits & headers
│   ├── config.py           # Environment config loader
│   ├── ai.py               # Multi-provider LLM client
│   ├── brain.py            # Prompts for clip selection, hooks, titles & captions
│   ├── jobs.py             # Processing pipeline & job queue
│   ├── live.py             # Live stream buffer & clipping
│   ├── transcribe.py       # Local / remote speech-to-text
│   ├── render.py           # ffmpeg cutting, 9:16 layouts & ASS captions
│   ├── media.py            # yt-dlp download, probing & audio helpers
│   ├── dub.py              # edge-tts dubbing track builder
│   ├── totp.py             # TOTP 2FA
│   └── telegram_bot.py     # Telegram bot controller
├── web/
│   ├── index.html          # Main dashboard
│   ├── landing.html        # Public landing page
│   ├── gate.html           # Password / TOTP gate
│   └── brand/              # Icons & logos
├── tests/                  # Integration & unit tests
├── deploy/                 # Caddy, Nginx, Traefik & GPU configs
├── .env.example
├── CHANGELOG.md
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## Quick Start

Requires **Python 3.10+** and **ffmpeg** (`winget install Gyan.FFmpeg` / `brew install ffmpeg` / `sudo apt install ffmpeg`).

```bash
git clone https://github.com/RENAAME01/CLIPPER.git
cd CLIPPER
pip install -r requirements.txt
cp .env.example .env
python -m studio.server
```

Open **http://127.0.0.1:8765**. On first launch, the speech model (~480 MB) downloads automatically. You can set your AI API key in `.env` or inside **Settings → AI**.

## AI Providers

| `PEAKCUT_AI_PROVIDER` | Service | Key / Endpoint |
| --- | --- | --- |
| `gemini` | Google Gemini | https://aistudio.google.com/apikey |
| `openai` | OpenAI | https://platform.openai.com/api-keys |
| `xai` | Grok (xAI) | https://console.x.ai |
| `groq` | Groq | https://console.groq.com/keys |
| `openrouter` | OpenRouter | https://openrouter.ai/keys |
| `anthropic` | Claude | https://console.anthropic.com |
| `ollama` | Local Ollama (no key) | https://ollama.com |
| `custom` | OpenAI-compatible | Set `PEAKCUT_AI_BASE_URL` |

## Common Env Vars

See [`.env.example`](.env.example) for the full list.

| Variable | Purpose |
| --- | --- |
| `PEAKCUT_AI_PROVIDER` | AI provider (`gemini`, `openai`, `groq`, `ollama`, etc.) |
| `PEAKCUT_AI_MODELS` | Comma-separated model IDs tried in order |
| `PEAKCUT_AI_KEY` | AI API key |
| `PEAKCUT_ACCOUNTS` | Set `1` to enable multi-user login on public servers |
| `PEAKCUT_PASSWORD` | Optional studio gate password |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token for remote control |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google OAuth & YouTube Shorts upload |

## Tests

```bash
python tests/run.py
```

## Credits

MIT License. Built on [PeakCut](https://github.com/haziqahmedqasmi/PeakCut). Maintained by **Karan**.
