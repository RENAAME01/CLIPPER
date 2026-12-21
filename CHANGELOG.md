# Changelog

All notable changes to **CLIPPER** are documented in this file.

## [1.0.0] - 2026-12-21

### Added
- **Initial CLIPPER release** based on PeakCut (MIT License)
- **AI Clip Pipeline:** Automatic transcription, viral moment detection, hook/title generation, and 9:16 vertical rendering with word-by-word captions
- **Live Stream Clipping:** Rolling buffer recording with loudness, chat activity, and transcript triggers
- **Dubbing Module** (`studio/dub.py`): Multi-language dubbing support
- **TOTP 2FA** (`studio/totp.py`): Time-based one-time password protection
- **Telegram Controller** (`studio/telegram_bot.py`): Remote job control and notifications via Telegram bot
- **2D/3D Animator Pipeline** (`studio/animator/`): Style-driven story generation and mixing tools
- **Multi-Provider AI Support:** Gemini, OpenAI, Grok (xAI), Groq, OpenRouter, Claude, Ollama, and custom OpenAI-compatible endpoints
- **Social Publishing:** YouTube, Instagram, and TikTok account connection and scheduled posting
- **Clean Repo & Security:** Excluded local `.env`, databases, virtual environments, `cloudflared.exe`, and generated media assets from git tracking
