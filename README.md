# CLIPPER (v2.0.0)

AI-powered video clipping studio that turns long videos and live streams into captioned 9:16 vertical clips — **ready to post to YouTube Shorts, Instagram Reels, and TikTok**.

- **Repository:** [github.com/RENAAME01/CLIPPER](https://github.com/RENAAME01/CLIPPER)
- **Version:** `v2.0.0` (see [CHANGELOG.md](CHANGELOG.md))
- **License:** [MIT License](LICENSE) — built on [PeakCut](https://github.com/haziqahmedqasmi/PeakCut)

## Screenshots

| Dashboard | Landing Page |
| :---: | :---: |
| ![CLIPPER Dashboard](screenshots/dashboard.png) | ![CLIPPER Landing Page](screenshots/landing.png) |

## Features

- **AI Clip Detection** — Paste a YouTube, Twitch, or Kick link (or upload a video) and CLIPPER transcribes the audio, detects high-retention moments, writes hooks/titles, and renders 9:16 vertical clips with word-by-word captions
- **Auto Edit** — Automatically cuts, trims, formats to 9:16 vertical, adds hooks/titles, and burns synced word-by-word captions ready to post
- **Auto Finds Best Moments** — AI reads the transcript alongside audio loudness and activity signals to automatically pick the most viral, high-retention moments
- **Auto Frames Streamer** — Smart vertical framing automatically keeps the streamer/speaker cleanly centered in the 9:16 frame
- **Auto Split-Screen Cam + Screen Reel** — Automatically splits the streamer's facecam and gameplay/screen into a complete, ready-to-post vertical reel
- **Frame Crop Selector** — Built-in manual frame crop tool to lock and fine-tune custom facecam and screen regions per video or creator
- **Live Stream Clipping** — Records active streams into a rolling buffer and clips highlights in real time using loudness, chat activity, and transcript signals
- **Dubbing Module** (`studio/dub.py`) — Multi-language audio dubbing workflow
- **Telegram Bot Controller** (`studio/telegram_bot.py`) — Control clipping jobs and get notifications remotely from Telegram
- **Zero Login / Local-First** — Opens straight into the dashboard with no sign-in, sign-up, or lock screen (while keeping all API key settings and plugin connectors active)
- **Multi-Provider AI** — Supports Gemini, OpenAI, Grok (xAI), Groq, OpenRouter, Claude, Ollama (local), or any OpenAI-compatible API
- **Creator Workspaces & Auto-Posting** — Per-creator channels, rules, and connected publishing to YouTube, Instagram, and TikTok
- **Local-First Speech-to-Text** — Audio transcription runs on your own machine (model downloads automatically on first start)
- **Clean Self-Hosted UI** — Plain HTML, CSS, and JavaScript dashboard with no frontend build step

## Project Structure

```text
CLIPPER/
├── studio/
│   ├── server.py           # FastAPI routes, request gate, limits & headers
│   ├── config.py           # Environment configuration loader
│   ├── ai.py               # Multi-provider AI client (Gemini, OpenAI, etc.)
│   ├── brain.py            # Prompts for clip detection, hooks, titles & captions
│   ├── jobs.py             # Video processing pipeline & fair queue
│   ├── live.py             # Live stream recording & real-time clipping
│   ├── transcribe.py       # Local / remote speech-to-text
│   ├── render.py           # Cutting, 9:16 layouts & word-by-word captions
│   ├── media.py            # yt-dlp downloading, probing & audio tools
│   ├── dub.py              # Dubbing module
│   ├── totp.py             # TOTP 2FA authentication
│   └── telegram_bot.py     # Remote Telegram bot controller
├── web/
│   ├── landing.html        # Public landing page
│   ├── index.html          # Main studio dashboard
│   ├── gate.html           # Password / TOTP lock screen
│   └── brand/              # Logos & icons
├── screenshots/
│   ├── dashboard.png
│   └── landing.png
├── tests/                  # Automated test suite
├── deploy/                 # Docker / reverse proxy deployment configs
├── .env.example            # Documented environment variable template
├── .gitignore              # Keeps secrets, data & local binaries out of git
├── CHANGELOG.md
├── Dockerfile
├── docker-compose.yml
├── LICENSE
├── README.md
└── requirements.txt
```

## Setup & How to Use

### Prerequisites

- **Python 3.10+**
- **ffmpeg**
  - Windows: `winget install Gyan.FFmpeg`
  - macOS: `brew install ffmpeg`
  - Linux: `sudo apt install ffmpeg`

### 1. Clone & Install

```bash
git clone https://github.com/RENAAME01/CLIPPER.git
cd CLIPPER
pip install -r requirements.txt
```

### 2. Configure Environment (`.env`)

Copy the template and add only the keys you need (never commit `.env`):

```bash
cp .env.example .env
```

Or configure your AI provider directly inside the dashboard under **Settings → AI**.

### 3. Run the Server

```bash
python -m studio.server
```

Open **http://127.0.0.1:8765** in your browser. The speech model (~480 MB) downloads automatically on the first run.

## AI Providers

| `PEAKCUT_AI_PROVIDER` | Service | Key Source |
| --- | --- | --- |
| `gemini` | Google Gemini | https://aistudio.google.com/apikey |
| `openai` | OpenAI | https://platform.openai.com/api-keys |
| `xai` | Grok (xAI) | https://console.x.ai |
| `groq` | Groq | https://console.groq.com/keys |
| `openrouter` | OpenRouter | https://openrouter.ai/keys |
| `anthropic` | Claude | https://console.anthropic.com |
| `ollama` | Local model (no key) | https://ollama.com |
| `custom` | OpenAI-compatible URL | Set `PEAKCUT_AI_BASE_URL` |

> No AI key? CLIPPER still works — clips are selected by audio loudness automatically.

## Environment Variables

All supported variables are documented in [`.env.example`](.env.example). Common settings:

| Variable | Description |
| --- | --- |
| `PEAKCUT_AI_PROVIDER` | AI service (`gemini`, `openai`, `groq`, `ollama`, etc.) |
| `PEAKCUT_AI_MODELS` | Comma-separated model IDs (used in order as fallback) |
| `PEAKCUT_AI_KEY` | Your AI API key |
| `PEAKCUT_ACCOUNTS` | Set `1` to enable multi-user sign-in on public servers |
| `PEAKCUT_PASSWORD` | Optional studio gate password |
| `TELEGRAM_BOT_TOKEN` | Optional Telegram bot token for remote control |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Optional Google sign-in & YouTube Shorts posting |

## Running Tests

```bash
python tests/run.py
```

## License & Credits

Licensed under the [MIT License](LICENSE). Built on top of [PeakCut](https://github.com/haziqahmedqasmi/PeakCut).

## Author

Created by **Karan**.
