# Changelog

## 2.0.0 - 2026-12-21

- Rebrand UI copy, titles, logos, and backend strings from PeakCut to CLIPPER (kept `PEAKCUT_*` env vars for compatibility).
- Remove `studio/animator/` module and related UI tabs/references.
- Add missing dependencies (`qrcode`, `edge-tts`, `opencv-python-headless`) to `requirements.txt`.
- Replace static TOTP gate cookie hash in `studio/totp.py` with a per-install random secret.
- Update `README.md` with auto-framing, split-screen, and manual frame crop docs.

## 1.0.0 - 2026-12-21

- Initial fork from PeakCut (MIT).
- Default to local-first mode (`PEAKCUT_ACCOUNTS=0`): skip login, sign-up, and gate screens locally while keeping AI settings, social connectors, and Telegram bot active.
- Add multi-language dubbing (`studio/dub.py`), TOTP 2FA (`studio/totp.py`), and Telegram bot controller (`studio/telegram_bot.py`).
- Update dashboard screenshot to unlocked dark-mode UI (`screenshots/dashboard.png`).
- Exclude `.env`, local databases, virtualenvs, `cloudflared.exe`, and generated media from git.
