# Changelog

All notable changes to **CLIPPER** are documented in this file.

## [2.0.0] - 2026-12-21

### Changed
- **Full CLIPPER v2.0.0 Rebrand & Polish:** Updated branding, titles, logos, UI copy, and backend messages across `studio/` and `web/`
- **Removed Animator Module:** Dropped `studio/animator/` and related references for a lean, focused clipping studio
- **Updated Dependencies & Security:** Updated `requirements.txt` and refined `studio/totp.py`
- **Highlighted Core Clipping Features in README:** Auto Edit, Auto Finds Best Moments, Auto Frames Streamer, Auto Split-Screen Cam + Screen Reel, and Frame Crop Selector

## [1.0.0] - 2026-12-21

### Changed
- **Local-First Mode (No Login / Sign-Up):** Removed sign-in, sign-up, and lock-screen gating for local use — opening the app goes straight into the dashboard
- **API Keys & Plugin Connectors Kept:** AI provider keys (**Settings → AI**), connected social apps (YouTube, Instagram, TikTok), and Telegram bot controller remain fully active
- **Updated Screenshots:** Replaced lock-screen screenshot with the live unlocked dark-mode studio dashboard (`screenshots/dashboard.png`)

### Added
- **Initial CLIPPER release** based on PeakCut (MIT License)
- **AI Clip Pipeline:** Automatic transcription, viral moment detection, hook/title generation, and 9:16 vertical rendering with word-by-word captions
- **Live Stream Clipping:** Rolling buffer recording with loudness, chat activity, and transcript triggers
- **Dubbing Module** (`studio/dub.py`): Multi-language dubbing support
- **TOTP 2FA** (`studio/totp.py`): Time-based one-time password protection
- **Telegram Controller** (`studio/telegram_bot.py`): Remote job control and notifications via Telegram bot
- **Multi-Provider AI Support:** Gemini, OpenAI, Grok (xAI), Groq, OpenRouter, Claude, Ollama, and custom OpenAI-compatible endpoints
- **Social Publishing:** YouTube, Instagram, and TikTok account connection and scheduled posting
- **Clean Repo & Security:** Excluded local `.env`, databases, virtual environments, `cloudflared.exe`, and generated media assets from git tracking
