"""Complete PeakCut Studio & 2D/3D Animator Remote Control via Telegram Bot.

Interactive Confirmation Workflow:
- Nothing starts automatically: AI creates the Plan, Script, Style & Options first.
- The user reviews the full Script, Narration, Visual Plan, and Configuration on Telegram.
- The user can adjust any parameter, regenerate the script, or tap [CONFIRM & START].
- Once confirmed, background rendering starts and final MP4 videos are delivered directly to Telegram
  with 1-click publishing buttons to YouTube Shorts and Instagram Reels.
"""
import json
import os
import re
import threading
import time
import traceback
from pathlib import Path

import httpx

from . import accounts, auth, config, creators, ctx, jobs, media, posting, render

_lock = threading.RLock()
_running = False
_last_update_id = 0

SETTINGS_FILE = config.DATA_DIR / "telegram_settings.json"

DEFAULT_USER_CONFIG = {
    "quality": 720,
    "layout": "split_auto",
    "style": "bounce",
    "caption_mode": "both",
    "target_subtitles": "en",
    "dub_audio": False,
    "foreign_audio": False,
    "custom_title": "",
    "caption_pos": "bottom",
    "max_clips": 6,
    "min_len": 15,
    "max_len": 60,
    "post_target": "none",  # Always manual approval first! Never auto-post without review.
}

# Storage for pending plans awaiting user review & confirmation
_VIDEO_PLANS: dict = {}      # ref -> dict (url, title, options)
_ANIMATOR_PLANS: dict = {}   # ref -> dict (topic, style, voice, language, script_data)
_AWAITING_PROMPT_USERS: set = set()
_AWAITING_SCHEDULE_TIME: dict = {}  # chat_id -> {"platform": str, "job_id": str, "clip_id": str}
_AWAITING_CUSTOM_TITLE: dict = {}   # chat_id -> ref
_AWAITING_CLIP_HOOK: dict = {}      # chat_id -> {"jid": str, "cid": str}
_CLIP_EDITS: dict = {}              # f"{jid}:{cid}" -> dict of pending adjustments


def _load_settings() -> dict:
    try:
        if SETTINGS_FILE.exists():
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"owner_chat": "", "config": dict(DEFAULT_USER_CONFIG)}


def _save_settings(data: dict):
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get_token() -> str:
    token = config.env("TELEGRAM_BOT_TOKEN") or config.env("PEAKCUT_TELEGRAM_TOKEN")
    if token:
        return token.strip()
    if config.ACCOUNTS:
        return ""
    try:
        u = auth.local_user().id
        with ctx.as_user(u):
            s = accounts.settings()
            return (s.get("telegram_token") or "").strip()
    except Exception:
        return ""


def _get_owner_chat() -> str:
    s = _load_settings()
    if s.get("owner_chat"):
        return str(s["owner_chat"])
    env_c = config.env("TELEGRAM_CHAT_ID")
    return str(env_c).strip() if env_c else ""


def _set_owner_chat(chat_id: str):
    s = _load_settings()
    s["owner_chat"] = str(chat_id)
    _save_settings(s)


def _get_user_config() -> dict:
    s = _load_settings()
    cfg = dict(DEFAULT_USER_CONFIG)
    cfg.update(s.get("config", {}))
    return cfg


def _update_user_config(updates: dict):
    s = _load_settings()
    cfg = dict(DEFAULT_USER_CONFIG)
    cfg.update(s.get("config", {}))
    cfg.update(updates)
    s["config"] = cfg
    _save_settings(s)
    return cfg


# ------------------------------------------------------------- Telegram API Transport (Forced IPv4)
def _api_call(method: str, token: str, data: dict = None, files: dict = None, timeout: float = 30.0) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        transport = httpx.HTTPTransport(local_address="0.0.0.0")
        t = httpx.Timeout(timeout, connect=10.0, read=timeout, write=timeout)
        with httpx.Client(transport=transport, timeout=t) as client:
            if files:
                r = client.post(url, data=data or {}, files=files)
            else:
                r = client.post(url, json=data or {})
            res = r.json()
            return res if res.get("ok") else {}
    except Exception:
        return {}


def send_message(text: str, reply_markup: dict = None, chat_id: str = None) -> dict:
    token = _get_token()
    cid = chat_id or _get_owner_chat()
    if not token or not cid:
        return {}
    payload = {
        "chat_id": cid,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return _api_call("sendMessage", token, payload)


def edit_message(chat_id: str, message_id: int, text: str, reply_markup: dict = None) -> bool:
    token = _get_token()
    if not token or not chat_id:
        return False
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = _api_call("editMessageText", token, payload)
    return bool(res.get("ok"))


def send_video(video_path: Path, caption: str, reply_markup: dict = None, chat_id: str = None) -> bool:
    token = _get_token()
    cid = chat_id or _get_owner_chat()
    if not token or not cid or not video_path.exists():
        return False
    size_mb = video_path.stat().st_size / (1024 * 1024)
    pub_url = config.PUBLIC_URL.rstrip("/")
    link = f"{pub_url}/api/public/video?f={video_path.name}"

    # Agar video 32MB se badi hai, direct upload timeout/stall ho sakti hai: isliye link bhejo jo instant stream hoti hai
    if size_mb > 32.0:
        return bool(send_message(f"{caption}\n\n📦 <b>Video Ready ({size_mb:.1f} MB)</b>\n▶️ <b>Watch / Download:</b> <a href='{link}'>{link}</a>", reply_markup=reply_markup, chat_id=cid))

    data = {
        "chat_id": cid,
        "caption": caption[:1020],
        "parse_mode": "HTML",
        "supports_streaming": "true",
    }
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)

    try:
        with video_path.open("rb") as f:
            files = {"video": (video_path.name, f, "video/mp4")}
            res = _api_call("sendVideo", token, data=data, files=files, timeout=45.0)
            if res.get("ok"):
                return True
    except Exception:
        pass

    # Fallback to link message if direct upload timed out or failed
    return bool(send_message(f"{caption}\n\n▶️ <b>Watch / Download:</b> <a href='{link}'>{link}</a>", reply_markup=reply_markup, chat_id=cid))


# ------------------------------------------------------------- Labels & Formatting Helpers
LAYOUT_LABELS = {
    "split_auto": "🎭 Streamer Split (Auto Facecam)",
    "split_tr": "↗️ Facecam Top-Right",
    "split_br": "↘️ Facecam Bottom-Right",
    "split_tl": "↖️ Facecam Top-Left",
    "split_bl": "↙️ Facecam Bottom-Left",
    "blur": "🔲 Blurred Fill (Normal)",
    "crop": "🔍 Zoomed In Center",
    "fill": "📱 Fill Screen",
}

STYLE_LABELS = {
    "bounce": "⚡ Bounce (Yellow/White)",
    "hype": "🔥 Hype (Red/White Gradient)",
    "clean": "✍️ Clean (Boxed)",
    "classic": "📜 Classic (Simple Yellow)",
    "title": "📌 Static Title Only",
    "off": "🚫 No Captions (Clean Video)",
}

MODE_LABELS = {
    "both": "✨ Dono Ek Saath (Title Top + Subs Bottom)",
    "subs": "💬 Only Subtitles (Bottom)",
    "title": "📌 Only Static Title (Top Banner)",
    "none": "🚫 Off (Clean Video)",
}

LANG_LABELS = {
    "en": "🇬🇧 English Subtitles (Translated)",
    "hi": "🇮🇳 Hinglish Subtitles (Translated)",
    "orig": "🌐 Original Native Language",
}

POS_LABELS = {
    "bottom": "⬇️ Bottom (Lower Third)",
    "middle": "⏺️ Middle (Center)",
    "top": "⬆️ Top (Upper Third)",
}

POST_LABELS = {
    "both": "🚀 Both (YouTube Shorts + Instagram Reels)",
    "youtube": "📢 YouTube Shorts Only",
    "instagram": "📸 Instagram Reels Only",
    "none": "📁 Manual (Don't auto-post, send MP4 to Telegram only)",
}

ANIMATOR_STYLES = {
    "inside-out": "🎭 Inside Out 2D (Kinetic Characters)",
    "deep-dive": "🌌 3D Deep Dive (Zack D Films 3D)",
    "night-file": "🌑 Night File 3D (Dark Mystery)",
    "stick-story": "✏️ Stick Story (Clean Minimalist)",
}


def _main_menu_keyboard() -> dict:
    return {
        "keyboard": [
            [{"text": "📊 Status"}, {"text": "📁 Recent Clips"}],
            [{"text": "⏰ Scheduled Posts"}, {"text": "🎬 2D/3D Shorts"}],
            [{"text": "⚙️ Settings"}, {"text": "ℹ️ Help"}],
        ],
        "resize_keyboard": True,
        "persistent": True,
    }


def _publish_buttons(job_id: str, clip_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🚀 Approve & Post Both (YT + IG)", "callback_data": f"post_both:{job_id}:{clip_id}"},
            ],
            [
                {"text": "📢 Post to YouTube", "callback_data": f"post_yt:{job_id}:{clip_id}"},
                {"text": "📸 Post to Instagram", "callback_data": f"post_ig:{job_id}:{clip_id}"},
            ],
            [
                {"text": "🛠️ Re-make / Adjust Clip", "callback_data": f"ced_open:{job_id}:{clip_id}"},
                {"text": "⏰ Schedule Post", "callback_data": f"sched_plat:{job_id}:{clip_id}"},
            ],
            [
                {"text": "⬇️ Download Video File", "callback_data": f"get_file:{job_id}:{clip_id}"},
            ],
        ]
    }


def _build_clip_edit_view(jid: str, cid: str) -> tuple:
    job = jobs.get(jid)
    clip = next((c for c in job.get("clips", []) if c["id"] == cid), None) if job else None
    if not clip:
        return "⚠️ Clip not found.", None
    key = f"{jid}:{cid}"
    edits = _CLIP_EDITS.setdefault(key, {
        "hook": clip.get("hook", ""),
        "caption_mode": clip.get("caption_mode") or job.get("options", {}).get("caption_mode", "both"),
        "style": clip.get("style", "bounce"),
        "layout": clip.get("layout", "split_auto"),
        "target_subtitles": clip.get("target_subtitles", "en"),
        "dub_audio": bool(clip.get("dub_audio", False)),
    })

    text = (
        f"🛠️ <b>Clip Editor & Customizer</b>\n\n"
        f"📌 <b>Static Title Header:</b> <code>{edits['hook'] or '(None - Auto)'}</code>\n"
        f"✨ <b>Mode:</b> {MODE_LABELS.get(edits['caption_mode'], edits['caption_mode'])}\n"
        f"💬 <b>Subtitle Style:</b> {STYLE_LABELS.get(edits['style'], edits['style'])}\n"
        f"🎭 <b>Frame / Layout:</b> {LAYOUT_LABELS.get(edits['layout'], edits['layout'])}\n"
        f"🌐 <b>Subtitle Lang:</b> {LANG_LABELS.get(edits['target_subtitles'], edits['target_subtitles'])}\n"
        f"🎙️ <b>AI Voice Dubbing:</b> {'✅ Enabled (English Voiceover)' if edits['dub_audio'] else '❌ Disabled'}\n\n"
        f"<i>Neeche buttons se koi bhi option badlein, phir <b>RE-RENDER CLIP</b> dabayein:</i>"
    )
    markup = {
        "inline_keyboard": [
            [
                {"text": "✨ Title & Subs Mode ▾", "callback_data": f"ced_mmode:{jid}:{cid}"},
                {"text": "💬 Caption Style ▾", "callback_data": f"ced_mstyle:{jid}:{cid}"},
            ],
            [
                {"text": "🎭 Frame / Layout ▾", "callback_data": f"ced_mlay:{jid}:{cid}"},
                {"text": "🌐 Subtitles Lang ▾", "callback_data": f"ced_mlang:{jid}:{cid}"},
            ],
            [
                {"text": f"🎙️ Dubbing: {'ON ✅' if edits['dub_audio'] else 'OFF ❌'} ⇄", "callback_data": f"ced_tdub:{jid}:{cid}"},
                {"text": "✏️ Edit Header Text", "callback_data": f"ced_mhook:{jid}:{cid}"},
            ],
            [
                {"text": "🔄 RE-RENDER CLIP NOW 🚀", "callback_data": f"ced_render:{jid}:{cid}"},
            ],
            [
                {"text": "🔙 Back to Video", "callback_data": f"ced_back:{jid}:{cid}"},
            ],
        ]
    }
    return text, markup


# ------------------------------------------------------------- Scheduling Views & Helpers
def _build_schedule_platform_view(job_id: str, clip_id: str) -> tuple:
    job = jobs.get(job_id)
    clip = next((c for c in job.get("clips", []) if c["id"] == clip_id), None) if job else None
    title = (clip.get("title") or clip.get("hook") if clip else "Clip") if clip else "Clip"
    text = (
        f"⏰ <b>Schedule Post — Platform Selection</b>\n\n"
        f"📌 <b>Video:</b> <i>{title}</i>\n\n"
        f"Aap yeh video kis platform par schedule karna chahte hain?"
    )
    markup = {
        "inline_keyboard": [
            [
                {"text": "🌐 Both (YouTube + Instagram)", "callback_data": f"sched_time:both:{job_id}:{clip_id}"},
            ],
            [
                {"text": "📢 YouTube Only", "callback_data": f"sched_time:youtube:{job_id}:{clip_id}"},
                {"text": "📸 Instagram Only", "callback_data": f"sched_time:instagram:{job_id}:{clip_id}"},
            ],
            [
                {"text": "🔙 Back", "callback_data": f"sched_back:{job_id}:{clip_id}"},
            ],
        ]
    }
    return text, markup


def _build_schedule_time_view(platform: str, job_id: str, clip_id: str) -> tuple:
    job = jobs.get(job_id)
    clip = next((c for c in job.get("clips", []) if c["id"] == clip_id), None) if job else None
    title = (clip.get("title") or clip.get("hook") if clip else "Clip") if clip else "Clip"
    plat_name = "YouTube + Instagram" if platform == "both" else ("YouTube" if platform == "youtube" else "Instagram")

    now = time.time()
    in_30m = int(now + 30 * 60)
    in_1h = int(now + 60 * 60)
    in_2h = int(now + 120 * 60)
    in_4h = int(now + 240 * 60)

    lt = time.localtime(now)
    t_6pm = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 18, 0, 0, 0, 0, -1)))
    t_9pm = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 21, 0, 0, 0, 0, -1)))
    tmr_10am = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 10, 0, 0, 0, 0, -1)))
    tmr_6pm = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 18, 0, 0, 0, 0, -1)))

    preset_rows = [
        [
            {"text": "⏱️ In 30 Mins", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{in_30m}"},
            {"text": "⏱️ In 1 Hour", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{in_1h}"},
        ],
        [
            {"text": "⏱️ In 2 Hours", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{in_2h}"},
            {"text": "⏱️ In 4 Hours", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{in_4h}"},
        ],
    ]

    if t_6pm > now + 900:
        preset_rows.append([{"text": "🌆 Today 6:00 PM", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{t_6pm}"}])
    elif t_9pm > now + 900:
        preset_rows.append([{"text": "🌙 Today 9:00 PM", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{t_9pm}"}])

    preset_rows.append([
        {"text": "🌅 Tomorrow 10:00 AM", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{tmr_10am}"},
        {"text": "📅 Tomorrow 6:00 PM", "callback_data": f"sched_set:{platform}:{job_id}:{clip_id}:{tmr_6pm}"},
    ])
    preset_rows.append([
        {"text": "✍️ Custom Time (Chat mein likhein)", "callback_data": f"sched_custom:{platform}:{job_id}:{clip_id}"},
    ])
    preset_rows.append([
        {"text": "🔙 Back", "callback_data": f"sched_plat:{job_id}:{clip_id}"},
    ])

    text = (
        f"⏰ <b>Schedule Post — Time Selection</b>\n\n"
        f"📌 <b>Video:</b> <i>{title}</i>\n"
        f"🎯 <b>Platform:</b> <b>{plat_name}</b>\n\n"
        f"Kab upload karni hai? Neeche preset button choose karein ya Custom Time select karein:"
    )
    return text, {"inline_keyboard": preset_rows}


def _parse_time_string(s: str) -> float:
    s = s.strip().lower()
    now = time.time()
    lt = time.localtime(now)
    m_min = re.search(r'in\s+(\d+)\s*(?:m|min|minute|minutes)', s)
    if m_min:
        return now + int(m_min.group(1)) * 60
    m_hr = re.search(r'in\s+(\d+)\s*(?:h|hr|hour|hours)', s)
    if m_hr:
        return now + int(m_hr.group(1)) * 3600
    is_tomorrow = bool(re.search(r'(?:tomorrow|kal)', s))
    m_time = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje)?', s)
    if m_time:
        hr = int(m_time.group(1))
        mn = int(m_time.group(2) or 0)
        ampm = m_time.group(3) or ''
        if (ampm == 'pm' or 'shaam' in s or 'raat' in s) and hr < 12:
            hr += 12
        elif (ampm == 'am' or 'subah' in s) and hr == 12:
            hr = 0
        day_offset = 1 if is_tomorrow else 0
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + day_offset, hr, mn, 0, 0, 0, -1))
        if not is_tomorrow and t < now - 60:
            t += 86400
        return t
    m_full = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})', s)
    if m_full:
        y, m, d, hr, mn = (int(x) for x in m_full.groups())
        return time.mktime((y, m, d, hr, mn, 0, 0, 0, -1))
    return 0.0


def _execute_schedule(platform: str, job_id: str, clip_id: str, due_epoch: float, chat_id: str):
    u = auth.local_user().id
    with ctx.as_user(u):
        all_accs = accounts.list_accounts()
        target_accs = []
        if platform in ("both", "youtube"):
            yt = [a for a in all_accs if a.get("platform") == "youtube"]
            if yt:
                target_accs.append(yt[0])
        if platform in ("both", "instagram"):
            ig = [a for a in all_accs if a.get("platform") == "instagram"]
            if ig:
                target_accs.append(ig[0])

        if not target_accs:
            send_message(f"⚠️ No connected {platform.upper()} accounts found! Check Settings.", chat_id=str(chat_id))
            return

        job = jobs.get(job_id)
        clip = next((c for c in job.get("clips", []) if c["id"] == clip_id), None) if job else None
        if not clip or clip.get("status") != "done":
            send_message("❌ Clip is not ready.", chat_id=str(chat_id))
            return

        from . import posting
        made = posting.enqueue(job, clip, [a["id"] for a in target_accs], due_at=due_epoch)
        title = clip.get("title") or clip.get("hook") or "Clip"
        acc_names = ", ".join(a.get("name") for a in target_accs)
        time_str = time.strftime("%A, %d %b %Y at %I:%M %p", time.localtime(due_epoch))
        diff = max(0, int(due_epoch - time.time()))
        diff_h, diff_m = diff // 3600, (diff % 3600) // 60

        if made:
            msg = (
                f"✅ <b>Post Successfully Scheduled!</b>\n\n"
                f"📌 <b>Video:</b> <i>{title}</i>\n"
                f"🎯 <b>Target:</b> <code>{acc_names}</code>\n"
                f"⏰ <b>Scheduled Time:</b> <b>{time_str}</b>\n"
                f"⏳ <b>Posting In:</b> ~{diff_h} hours {diff_m} minutes\n\n"
                f"<i>Time aate hi Rename_Studio ise automatically publish kar dega!</i>"
            )
            markup = {
                "inline_keyboard": [
                    [{"text": "📋 View All Scheduled Posts", "callback_data": "view_scheduled"}],
                    [{"text": "❌ Cancel This Post", "callback_data": f"cancel_post:{made[0]['id']}"}],
                ]
            }
            send_message(msg, reply_markup=markup, chat_id=str(chat_id))
        else:
            send_message(f"ℹ️ This video is already queued or posted to {acc_names}.", chat_id=str(chat_id))


def _handle_scheduled_posts(chat_id: int):
    u = auth.local_user().id
    with ctx.as_user(u):
        from . import posting
        all_posts = posting._mine()
    sched = [p for p in all_posts if p.get("status") == "scheduled" and p.get("due_at", 0) > time.time()]
    sched.sort(key=lambda p: p.get("due_at", 0))

    if not sched:
        send_message(
            "⏰ <b>Scheduled Posts Queue</b>\n\n"
            "ℹ️ Abhi koi scheduled post pending nahi hai.\n\n"
            "Aap kisi bhi clip ke neeche <b>[⏰ Schedule Post]</b> dabakar uski date/time customize kar sakte hain!",
            chat_id=str(chat_id)
        )
        return

    lines = [f"⏰ <b>Active Scheduled Posts ({len(sched)}):</b>\n"]
    markup_rows = []
    for p in sched[:8]:
        due = p.get("due_at", 0)
        diff = max(0, int(due - time.time()))
        hours = diff // 3600
        mins = (diff % 3600) // 60
        time_str = time.strftime("%d %b, %I:%M %p", time.localtime(due))
        plat_icon = "▶️" if p.get("platform") == "youtube" else ("📸" if p.get("platform") == "instagram" else "📢")
        lines.append(f"• {plat_icon} <b>{p.get('title')[:28]}</b>\n  Account: <code>{p.get('account_name')}</code>\n  ⏰ <b>{time_str}</b> (in {hours}h {mins}m)\n")
        markup_rows.append([{"text": f"❌ Cancel {p.get('account_name')} Post", "callback_data": f"cancel_post:{p['id']}"}])

    send_message("\n".join(lines), reply_markup={"inline_keyboard": markup_rows}, chat_id=str(chat_id))


# ------------------------------------------------------------- Settings Menu View
def _build_settings_view() -> tuple:
    cfg = _get_user_config()
    text = (
        f"⚙️ <b>Rename_Studio Default Settings</b>\n\n"
        f"📹 <b>Quality:</b> <code>{cfg['quality']}p</code> {'(Fast)' if cfg['quality'] == 720 else '(Full HD)'}\n"
        f"✨ <b>Mode:</b> {MODE_LABELS.get(cfg.get('caption_mode', 'both'), cfg.get('caption_mode', 'both'))}\n"
        f"💬 <b>Caption Style:</b> {STYLE_LABELS.get(cfg['style'], cfg['style'])}\n"
        f"🎭 <b>Layout / Frame:</b> {LAYOUT_LABELS.get(cfg['layout'], cfg['layout'])}\n"
        f"🌐 <b>Subtitle Lang:</b> {LANG_LABELS.get(cfg.get('target_subtitles', 'en'), cfg.get('target_subtitles', 'en'))}\n"
        f"🎙️ <b>AI Voice Dubbing:</b> {'✅ Enabled (English Voiceover)' if cfg.get('dub_audio') else '❌ Disabled'}\n"
        f"📍 <b>Caption Position:</b> {POS_LABELS.get(cfg['caption_pos'], cfg['caption_pos'])}\n"
        f"✂️ <b>Clips Per Video:</b> <code>{cfg['max_clips']} clips</code>\n"
        f"⏱ <b>Shorts Duration:</b> <code>{cfg['min_len']}s - {cfg['max_len']}s</code>\n"
        f"📢 <b>Auto-Post Target:</b> {POST_LABELS.get(cfg['post_target'], cfg['post_target'])}\n\n"
        f"<i>Tap any option below to change default preference:</i>"
    )
    markup = {
        "inline_keyboard": [
            [
                {"text": "✨ Title & Subs Mode ▾", "callback_data": "cfg_menu_mode"},
                {"text": "💬 Caption Style ▾", "callback_data": "cfg_menu_style"},
            ],
            [
                {"text": "🎭 Frame / Layout ▾", "callback_data": "cfg_menu_layout"},
                {"text": "🌐 Subtitles Lang ▾", "callback_data": "cfg_menu_lang"},
            ],
            [
                {"text": f"🎙️ Dubbing: {'ON ✅' if cfg.get('dub_audio') else 'OFF ❌'} ⇄", "callback_data": "cfg_toggle_dub"},
                {"text": f"📹 Quality: {cfg['quality']}p ⇄", "callback_data": "cfg_toggle_qual"},
            ],
            [
                {"text": "📍 Caption Position ▾", "callback_data": "cfg_menu_pos"},
                {"text": f"✂️ Clips: {cfg['max_clips']} ▾", "callback_data": "cfg_menu_clips"},
            ],
            [
                {"text": f"⏱ Duration: {cfg['min_len']}-{cfg['max_len']}s ▾", "callback_data": "cfg_menu_dur"},
                {"text": "📢 Auto-Post Target ▾", "callback_data": "cfg_menu_post"},
            ],
        ]
    }
    return text, markup


# ------------------------------------------------------------- Video Clipping Plan View
def _build_video_plan_view(ref: str) -> tuple:
    plan = _VIDEO_PLANS.get(ref)
    if not plan:
        return "⚠️ Session expired. Please paste the video link again.", None
    url = plan["url"]
    title = plan.get("title") or url
    uploader = plan.get("uploader") or "Online Stream/Video"
    dur_str = f"{plan.get('duration', 0)//60}m {plan.get('duration', 0)%60}s" if plan.get("duration") else "Video"
    opts = plan["options"]

    text = (
        f"📋 <b>Video Clipping Plan & Strategy</b>\n\n"
        f"🎥 <b>Video:</b> <b>{title[:60]}</b> ({dur_str})\n"
        f"👤 <b>Creator:</b> <i>{uploader}</i>\n"
        f"🔗 <code>{url[:65]}</code>\n\n"
        f"<b>🎯 AI Execution Plan:</b>\n"
        f"• AI Transcript & Audio scan to detect viral hooks, chat spam spikes & funny moments.\n"
        f"• <b>Clips to Create:</b> <code>{opts['max_clips']} clips</code> ({opts['min_len']}s - {opts['max_len']}s)\n"
        f"• <b>Quality:</b> <code>{opts['quality']}p</code> {'(Fast Render)' if opts['quality'] == 720 else '(Full HD)'}\n"
        f"• <b>Frame / Layout:</b> {LAYOUT_LABELS.get(opts['layout'], opts['layout'])}\n"
        f"• <b>Title & Subs:</b> {MODE_LABELS.get(opts.get('caption_mode', 'both'), opts.get('caption_mode', 'both'))}\n"
        f"• <b>Caption Style:</b> {STYLE_LABELS.get(opts['style'], opts['style'])}\n"
        f"• <b>Subtitle Language:</b> {LANG_LABELS.get(opts.get('target_subtitles', 'en'), opts.get('target_subtitles', 'en'))}\n"
        f"• <b>AI Voice Dubbing:</b> {'🎙️ Enabled (English Voiceover)' if opts.get('dub_audio') else '❌ Disabled'}\n"
        f"• <b>Header Banner:</b> <code>{opts.get('custom_title') or '(Auto AI Hook Title)'}</code>\n"
        f"• <b>Post Target:</b> {POST_LABELS.get(opts['post_target'], opts['post_target'])}\n\n"
        f"👉 <i>Plan review karein. Koi option badalna ho toh neeche buttons se adjust karein. Jab ready hon toh <b>CONFIRM</b> dabayein:</i>"
    )

    markup = {
        "inline_keyboard": [
            [
                {"text": "✅ CONFIRM & START CLIPPING 🚀", "callback_data": f"plan_confirm:{ref}"},
            ],
            [
                {"text": "✨ Title & Subs Mode ▾", "callback_data": f"plan_mmode:{ref}"},
                {"text": "💬 Caption Style ▾", "callback_data": f"plan_mstyle:{ref}"},
            ],
            [
                {"text": "🎭 Frame / Layout ▾", "callback_data": f"plan_mlayout:{ref}"},
                {"text": "🌐 Subtitles Lang ▾", "callback_data": f"plan_mlang:{ref}"},
            ],
            [
                {"text": f"🎙️ Dubbing: {'ON ✅' if opts.get('dub_audio') else 'OFF ❌'} ⇄", "callback_data": f"plan_tdub:{ref}"},
                {"text": f"✏️ Title: {(opts.get('custom_title')[:12] + '...') if opts.get('custom_title') else 'Auto ▾'}", "callback_data": f"plan_mtitle:{ref}"},
            ],
            [
                {"text": f"📹 Quality: {opts['quality']}p ⇄", "callback_data": f"plan_tqual:{ref}"},
                {"text": "📍 Position ▾", "callback_data": f"plan_mpos:{ref}"},
            ],
            [
                {"text": f"✂️ Clips: {opts['max_clips']} ▾", "callback_data": f"plan_mclips:{ref}"},
                {"text": f"⏱ Duration: {opts['min_len']}-{opts['max_len']}s ▾", "callback_data": f"plan_mdur:{ref}"},
            ],
            [
                {"text": f"📢 Post: {opts['post_target'].upper()} ▾", "callback_data": f"plan_mpost:{ref}"},
                {"text": "❌ Cancel", "callback_data": f"plan_cancel:{ref}"},
            ],
        ]
    }
    return text, markup


# ------------------------------------------------------------- Animator Script & Plan View
def _build_animator_plan_view(ref: str) -> tuple:
    plan = _ANIMATOR_PLANS.get(ref)
    if not plan:
        return "⚠️ Session expired. Please type /animate <topic> again.", None

    topic = plan["topic"]
    style_id = plan["style"]
    style_label = ANIMATOR_STYLES.get(style_id, style_id)
    voice_label = "Puck (Hindi AI 🇮🇳)" if plan["voice"] == "puck" else "Kokoro (English AI 🇬🇧)"
    script_data = plan.get("script_data") or {}

    title = script_data.get("title") or topic
    lines = script_data.get("lines", [])

    lines_preview = []
    visuals_preview = []
    for i, l in enumerate(lines[:6]):
        spoken = l.get("spoken") or l.get("text") or ""
        note = l.get("note") or l.get("visual") or ""
        lines_preview.append(f"<b>{i+1}.</b> {spoken}")
        if note:
            visuals_preview.append(f"• <i>Scene {i+1}:</i> {note[:70]}")

    script_text = "\n".join(lines_preview) if lines_preview else "Script generation in progress..."
    visuals_text = "\n".join(visuals_preview[:4]) if visuals_preview else "AI visual scene timeline"

    duration_val = plan.get("duration", 60)

    text = (
        f"🎬 <b>2D/3D Animated Short Plan & Script</b>\n\n"
        f"📌 <b>Title:</b> <b>{title}</b>\n"
        f"📝 <b>Topic:</b> <i>{topic}</i>\n"
        f"🎭 <b>Visual Style:</b> {style_label}\n"
        f"🎙️ <b>AI Voice:</b> {voice_label}\n"
        f"⏱ <b>Target Duration:</b> <b>{duration_val}s</b> (~{len(lines)*4}s audio, {len(lines)} animated cuts)\n\n"
        f"📜 <b>Generated Script & Narration:</b>\n{script_text}\n\n"
        f"🎨 <b>Visual Scene Plan:</b>\n{visuals_text}\n\n"
        f"👉 <i>Yeh plan aur script review karein. Duration, Style ya Voice badal sakte hain, ya direct CONFIRM dabayein:</i>"
    )

    markup = {
        "inline_keyboard": [
            [
                {"text": "✅ CONFIRM & RENDER VIDEO 🚀", "callback_data": f"anm_confirm:{ref}"},
            ],
            [
                {"text": f"⏱ Duration: {duration_val}s ▾", "callback_data": f"anm_pick_dur:{ref}"},
                {"text": "🔄 Regenerate", "callback_data": f"anm_regen:{ref}"},
            ],
            [
                {"text": "🎭 Change Style ▾", "callback_data": f"anm_pick_style:{ref}"},
                {"text": "🎙️ Change Voice ▾", "callback_data": f"anm_pick_voice:{ref}"},
            ],
            [
                {"text": "❌ Cancel", "callback_data": f"anm_cancel:{ref}"},
            ],
        ]
    }
    return text, markup


# ------------------------------------------------------------- Clip Ready Hook
def on_clip_finished(job, clip):
    """Automatically called whenever any clip finishes rendering. Dispatched in a background thread so the rendering pipeline is never blocked."""
    def _notify():
        try:
            cid = _get_owner_chat()
            if not cid:
                return
            video_dir = Path(job.get("dir", "")) / "clips"
            video_path = video_dir / clip.get("file", "")
            title = clip.get("title") or clip.get("hook") or "Finished Clip"
            score = clip.get("score", 0)
            dur = int(clip.get("end", 0) - clip.get("start", 0)) if clip.get("end") else 30

            job_opts = job.get("options", {})
            post_target = job_opts.get("post_target", "both")
            c_mode = clip.get("caption_mode") or job_opts.get("caption_mode", "both")
            c_dub = "🎙️ AI Dubbed (English)" if (clip.get("dub_audio") if clip.get("dub_audio") is not None else job_opts.get("dub_audio")) else ""
            c_lang = clip.get("target_subtitles") or job_opts.get("target_subtitles", "en")
            c_layout = clip.get("layout") or job_opts.get("layout", "blur")

            caption = (
                f"🎬 <b>New Video Ready for Review!</b>\n\n"
                f"📌 <b>{title}</b>\n"
                f"⭐ Quality Score: <b>{score}/100</b> | ⏱ Duration: <b>{dur}s</b>\n"
                f"✨ Mode: <b>{MODE_LABELS.get(c_mode, c_mode)}</b>\n"
                f"⚙️ Style: <code>{clip.get('style', job_opts.get('style', 'bounce'))}</code> ({LAYOUT_LABELS.get(c_layout, c_layout)})\n"
                + (f"🌐 {LANG_LABELS.get(c_lang, c_lang)}\n" if c_lang else "")
                + (f"{c_dub}\n\n" if c_dub else "\n") +
                f"👀 <b>Video preview dekhein. Niche buttons se Approve karein, Schedule karein, ya Edit/Re-make karein:</b>"
            )
            markup = _publish_buttons(job["id"], clip["id"])
            if video_path.exists():
                send_video(video_path, caption, reply_markup=markup, chat_id=cid)
            else:
                send_message(caption, reply_markup=markup, chat_id=cid)
        except Exception:
            traceback.print_exc()

    threading.Thread(target=_notify, daemon=True).start()


# ------------------------------------------------------------- Bot Message Handlers
def _handle_start(chat_id: int):
    _set_owner_chat(str(chat_id))
    pub_url = config.PUBLIC_URL
    msg = (
        f"👋 <b>Welcome to Tipu Bhai Studio Bot!</b>\n\n"
        f"Connected to: <code>{pub_url}</code>\n"
        f"Aapka mobile ab Rename_Studio ka complete remote control hai.\n\n"
        f"🛡️ <b>Safe Review Feature Active:</b>\n"
        f"Koi bhi video ya clip <b>direct start nahi hogi</b>. Pehle AI aapko <b>Plan, Script, Scene Breakdown &amp; Options</b> dikhayega. Jab aap Confirm karenge, tabhi video banegi!\n\n"
        f"<b>Commands:</b>\n"
        f"• 🔗 <b>Paste any video link</b> (YouTube / Twitch / Kick) ➡️ Review Clipping Strategy &amp; Options ➡️ Confirm!\n"
        f"• 🎬 <b>2D/3D Shorts</b> ➡️ AI script aur scenes plan banayega ➡️ Review &amp; Confirm ➡️ Render!\n"
        f"• ⚙️ <b>Settings</b> ➡️ Default settings customize karein\n"
        f"• 📊 <b>Status</b> ➡️ PC live rendering progress\n"
        f"• 📁 <b>Recent Clips</b> ➡️ Pichli clips dekhein aur publish karein"
    )
    send_message(msg, reply_markup=_main_menu_keyboard(), chat_id=str(chat_id))


def _handle_status(chat_id: int):
    u = auth.local_user().id
    with ctx.as_user(u):
        all_j = jobs.list_jobs()
    active = [j for j in all_j if j.get("status") in ("queued", "running", "downloading", "transcribing", "cutting")]
    lines = ["📊 <b>Rename_Studio Server Live Status</b>\n"]
    if active:
        lines.append(f"<b>Active Processing Jobs ({len(active)}):</b>")
        for j in active[:4]:
            st = j.get("stage") or j.get("status", "running")
            pct = int(j.get("progress", 0) * 100)
            title = j.get("title") or j.get("source", {}).get("name", "Task")
            lines.append(f"• <b>{title[:30]}</b>: <code>{st} ({pct}%)</code>")
    else:
        lines.append("✅ <b>No active tasks running. System is Idle & Ready!</b>")

    lines.append(f"\n📁 Total Projects: <b>{len(all_j)}</b>")
    pub_url = config.PUBLIC_URL
    lines.append(f"🌐 Web Dashboard: <a href='{pub_url}'>{pub_url}</a>")
    send_message("\n".join(lines), chat_id=str(chat_id))


def _handle_clips(chat_id: int):
    u = auth.local_user().id
    with ctx.as_user(u):
        all_j = jobs.list_jobs()
    done_clips = []
    for j in all_j:
        for c in j.get("clips", []):
            if c.get("status") == "done":
                done_clips.append((j, c))
    done_clips.sort(key=lambda x: x[1].get("made_at") or 0, reverse=True)

    if not done_clips:
        send_message("ℹ️ No finished clips found yet. Send a YouTube link to make clips!", chat_id=str(chat_id))
        return

    send_message(f"📁 <b>Latest {min(4, len(done_clips))} Ready Clips:</b>", chat_id=str(chat_id))
    for j, c in done_clips[:4]:
        title = c.get("title") or c.get("hook") or "Clip"
        score = c.get("score", 0)
        markup = _publish_buttons(j["id"], c["id"])
        caption = f"🎬 <b>{title}</b>\n⭐ Score: {score}/100"
        video_path = Path(j.get("dir", "")) / "clips" / c.get("file", "")
        if video_path.exists():
            send_video(video_path, caption, reply_markup=markup, chat_id=str(chat_id))
        else:
            send_message(caption, reply_markup=markup, chat_id=str(chat_id))


def _handle_settings_menu(chat_id: int):
    text, markup = _build_settings_view()
    send_message(text, reply_markup=markup, chat_id=str(chat_id))


# ------------------------------------------------------------- URL Handler (Clipping Plan)
def _handle_url(chat_id: int, url: str, custom_opts: dict = None):
    ref = hex(abs(hash(url + str(time.time()))) & 0xFFFFFFFF)[2:]
    cfg = _get_user_config()
    if custom_opts:
        cfg.update({k: v for k, v in custom_opts.items() if v is not None})
    title = url
    uploader = "Online Stream / Video"
    dur = 0
    seen = media._PREVIEWS.get(url)
    if seen:
        title = seen.get("title") or url
        uploader = seen.get("uploader") or uploader
        dur = seen.get("duration") or dur

    _VIDEO_PLANS[ref] = {
        "url": url,
        "title": title,
        "uploader": uploader,
        "duration": dur,
        "options": dict(cfg),
    }
    text, markup = _build_video_plan_view(ref)
    send_message(text, reply_markup=markup, chat_id=str(chat_id))


# ------------------------------------------------------------- Gemini AI Agent Integration
def _ask_gemini_agent(user_text: str) -> dict:
    from . import ai
    key = ai.key()
    if not key:
        return {"intent": "chat", "reply_text": "Gemini API key configure nahi hai."}

    models = ai.models()
    model = models[0] if models else "gemini-3.1-flash-lite"

    system_instruction = (
        "You are Gemini, the intelligent AI Director and Brain of Tipu Bhai Rename_Studio Telegram Bot. "
        "The user will talk to you naturally in Hindi, Hinglish, or English. "
        "Analyze the user's input and reply strictly in valid JSON matching this schema:\n"
        "{\n"
        '  "intent": "create_clipping_job" | "create_animator_video" | "check_status" | "recent_clips" | "view_scheduled" | "schedule_post" | "chat",\n'
        '  "reply_text": "Friendly conversational Hinglish reply confirming what you did or answering user questions",\n'
        '  "clip_params": {\n'
        '    "url": "full url string or null",\n'
        '    "max_clips": int (default 6),\n'
        '    "quality": 720 or 1080 (default 720),\n'
        '    "layout": "split_auto" | "split_tr" | "split_br" | "split_tl" | "split_bl" | "blur" | "crop" | "fill",\n'
        '    "caption_mode": "both" | "subs" | "title" | "none",\n'
        '    "style": "bounce" | "hype" | "clean" | "classic" | "title" | "off",\n'
        '    "target_subtitles": "en" | "hi" | "orig",\n'
        '    "dub_audio": bool,\n'
        '    "custom_title": "string or null",\n'
        '    "caption_pos": "bottom" | "middle" | "top",\n'
        '    "static_caption": bool\n'
        '  },\n'
        '  "schedule_params": {\n'
        '    "clip_id": "clip01 or null",\n'
        '    "platform": "both" | "youtube" | "instagram",\n'
        '    "time_str": "string e.g. tomorrow 6pm or in 2 hours or null"\n'
        '  },\n'
        '  "animator_params": {\n'
        '    "topic": "topic for 2D/3D video or null",\n'
        '    "style": "inside-out" | "deep-dive" | "night-file" | "stick-story",\n'
        '    "voice": "puck" | "heart",\n'
        '    "language": "hi" | "en"\n'
        "  }\n"
        "}\n\n"
        "Rules:\n"
        "- If user gives a video link or asks for clips: intent='create_clipping_job'.\n"
        "- If user says 'dono ek saath' or 'title aur subtitles dono' or 'both': caption_mode='both'.\n"
        "- If user says 'sirf subtitles' or 'only subtitles': caption_mode='subs'.\n"
        "- If user says 'sirf title' or 'only title banner': caption_mode='title'.\n"
        "- If user says 'no captions' or 'bina caption': caption_mode='none', style='off'.\n"
        "- If user mentions dubbing, 'english dub', foreign speech to English audio: dub_audio=true, target_subtitles='en'.\n"
        "- If user specifies custom title/header text: custom_title=text.\n"
        "- If user says 'without facecam' or 'bina facecam': layout='blur'.\n"
        "- If user says 'facecam' or 'streamer split' or 'split screen': layout='split_auto'.\n"
        "- If user mentions facecam corner: layout='split_tr' (top right), 'split_tl' (top left), 'split_br' (bottom right), or 'split_bl' (bottom left).\n"
        "- If user asks to create an animated/2D/3D video: intent='create_animator_video'.\n"
        "- If user asks for server status: intent='check_status'.\n"
        "- If user asks for previous clips: intent='recent_clips'.\n"
        "- If user asks to schedule a video, set upload time, or upload at a specific time: intent='schedule_post'.\n"
        "- If user asks to see scheduled posts or schedule queue: intent='view_scheduled'.\n"
        "- If user asks about clip timing, hooks, or context: explain that all reels/shorts now automatically start 10 seconds before the hook/moment for full backstory context.\n"
        "- If user asks general questions, tips, ideas, or greetings: intent='chat'.\n"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    body = {
        "contents": [{"role": "user", "parts": [{"text": system_instruction + "\nUser message: " + user_text}]}],
        "generationConfig": {"response_mime_type": "application/json"}
    }
    transport = httpx.HTTPTransport(local_address="0.0.0.0")
    with httpx.Client(transport=transport, timeout=20.0) as client:
        r = client.post(url, json=body)
        data = r.json()
        raw = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(raw)


def _handle_gemini_interaction(chat_id: int, user_text: str):
    try:
        # Show typing indicator
        _api_call("sendChatAction", _get_token(), {"chat_id": chat_id, "action": "typing"})
        res = _ask_gemini_agent(user_text)
    except Exception as e:
        # Fallback to direct URL detection if Gemini call fails
        m = re.search(r"https?://(?:www\.)?(?:youtube\.com|youtu\.be|twitch\.tv|kick\.com)\S+", user_text)
        if m:
            _handle_url(chat_id, m.group(0))
        else:
            send_message(f"🤖 <b>Gemini Response:</b>\n\nMujhe samajh nahi aaya. Kripya video link bhein ya apna question poochein.", chat_id=str(chat_id))
        return

    intent = res.get("intent", "chat")
    reply_text = res.get("reply_text") or ""
    clip_p = res.get("clip_params") or {}
    anm_p = res.get("animator_params") or {}

    # Extract URL either from Gemini or regex fallback
    target_url = clip_p.get("url")
    if not target_url:
        m = re.search(r"https?://(?:www\.)?(?:youtube\.com|youtu\.be|twitch\.tv|kick\.com)\S+", user_text)
        if m:
            target_url = m.group(0)

    if intent == "create_clipping_job" and target_url:
        if reply_text:
            send_message(f"🤖 <b>Gemini AI:</b>\n{reply_text}", chat_id=str(chat_id))
        opts = {}
        if clip_p.get("max_clips"):
            opts["max_clips"] = int(clip_p["max_clips"])
        if clip_p.get("quality"):
            opts["quality"] = 1080 if str(clip_p["quality"]).startswith("1080") else 720
        if clip_p.get("layout"):
            opts["layout"] = clip_p["layout"]
        if clip_p.get("caption_mode"):
            opts["caption_mode"] = clip_p["caption_mode"]
        if clip_p.get("style"):
            opts["style"] = clip_p["style"]
        if clip_p.get("target_subtitles"):
            opts["target_subtitles"] = clip_p["target_subtitles"]
        if clip_p.get("dub_audio") is not None:
            opts["dub_audio"] = bool(clip_p["dub_audio"])
            if opts["dub_audio"]:
                opts["foreign_audio"] = True
        if clip_p.get("custom_title"):
            opts["custom_title"] = str(clip_p["custom_title"])
        if clip_p.get("caption_pos"):
            opts["caption_pos"] = clip_p["caption_pos"]
        if clip_p.get("static_caption"):
            opts["static_caption"] = bool(clip_p["static_caption"])
        _handle_url(chat_id, target_url, custom_opts=opts)

    elif intent == "create_animator_video" and anm_p.get("topic"):
        if reply_text:
            send_message(f"🤖 <b>Gemini AI:</b>\n{reply_text}", chat_id=str(chat_id))
        topic = anm_p["topic"]
        _handle_animator_prompt(chat_id, topic)

    elif intent == "check_status":
        if reply_text:
            send_message(f"🤖 <b>Gemini AI:</b>\n{reply_text}", chat_id=str(chat_id))
        _handle_status(chat_id)

    elif intent == "recent_clips":
        if reply_text:
            send_message(f"🤖 <b>Gemini AI:</b>\n{reply_text}", chat_id=str(chat_id))
        _handle_clips(chat_id)

    elif intent == "view_scheduled":
        if reply_text:
            send_message(f"🤖 <b>Gemini AI:</b>\n{reply_text}", chat_id=str(chat_id))
        _handle_scheduled_posts(chat_id)

    elif intent == "schedule_post":
        if reply_text:
            send_message(f"🤖 <b>Gemini AI:</b>\n{reply_text}", chat_id=str(chat_id))
        sp = res.get("schedule_params") or {}
        p_time = sp.get("time_str") or ""
        platform = sp.get("platform") or "both"
        cid = sp.get("clip_id")
        u = auth.local_user().id
        with ctx.as_user(u):
            all_j = jobs.list_jobs()
        target_job, target_clip = None, None
        for j in all_j:
            for c in j.get("clips", []):
                if c.get("status") == "done":
                    if cid and c["id"].lower() == cid.lower():
                        target_job, target_clip = j, c
                        break
                    if not target_clip:
                        target_job, target_clip = j, c
            if target_job and cid and target_clip and target_clip["id"].lower() == cid.lower():
                break
        if not target_clip:
            send_message("⚠️ Koi ready clip nahi mili jise schedule kiya ja sake. Pehle video se clips generate karein!", chat_id=str(chat_id))
        else:
            due = _parse_time_string(p_time) if p_time else 0.0
            if due and due > time.time() + 30:
                _execute_schedule(platform, target_job["id"], target_clip["id"], due, str(chat_id))
            else:
                text, markup = _build_schedule_time_view(platform, target_job["id"], target_clip["id"])
                send_message(text, reply_markup=markup, chat_id=str(chat_id))

    else:
        # Conversational / Brainstorming chat
        send_message(f"🤖 <b>Gemini AI:</b>\n\n{reply_text}", chat_id=str(chat_id))


# ------------------------------------------------------------- 2D/3D Animator Plan Generator
def _handle_animator_prompt(chat_id: int, prompt: str = ""):
    if not prompt:
        _AWAITING_PROMPT_USERS.add(chat_id)
        msg = (
            f"🎬 <b>2D/3D Animated Short Creator</b>\n\n"
            f"Apna video topic ya script idea yahan chat mein likhein:\n"
            f"(Example: <i>Bermuda Triangle ka mysterious rahasya</i> ya <i>Why humans dream</i>)\n\n"
            f"<i>Direct start nahi hoga — pehle AI complete Script aur Scenes plan generate karega review ke liye.</i>"
        )
        send_message(msg, chat_id=str(chat_id))
        return

    _AWAITING_PROMPT_USERS.discard(chat_id)
    ref = hex(abs(hash(prompt + str(time.time()))) & 0xFFFFFFFF)[2:]
    style = "inside-out"
    voice = "puck"
    lang = "hi"
    duration = 60

    status_msg = send_message(
        f"🧠 <b>Generating Video Plan & Script with Gemini AI...</b>\n\n"
        f"📝 Topic: <i>{prompt}</i>\n"
        f"🎭 Style: <b>Inside Out 2D</b>\n"
        f"⏱ Duration: <b>60s</b> (Standard Short)\n"
        f"🎙️ Voice: <b>Puck (Hindi AI)</b>\n\n"
        f"Script aur scene timeline taiyar ho rahi hai, ek pal rukiye...",
        chat_id=str(chat_id)
    )
    status_mid = status_msg.get("result", {}).get("message_id")

    def _generate_script_async():
        try:
            from .animator import generator
            script_data = generator.generate_script_prompt(prompt, style, lang, duration=duration)
            _ANIMATOR_PLANS[ref] = {
                "topic": prompt,
                "style": style,
                "voice": voice,
                "language": lang,
                "duration": duration,
                "script_data": script_data,
            }
            text, markup = _build_animator_plan_view(ref)
            if status_mid:
                edit_message(str(chat_id), status_mid, text, markup)
            else:
                send_message(text, reply_markup=markup, chat_id=str(chat_id))
        except Exception as e:
            err = f"❌ Error generating script: {e}"
            if status_mid:
                edit_message(str(chat_id), status_mid, err)
            else:
                send_message(err, chat_id=str(chat_id))

    threading.Thread(target=_generate_script_async, daemon=True).start()


# ------------------------------------------------------------- Callback Queries
def _handle_callback_query(cq: dict):
    token = _get_token()
    qid = cq.get("id")
    from_id = str(cq.get("from", {}).get("id"))
    data = cq.get("data", "")
    msg = cq.get("message", {})
    mid = msg.get("message_id")
    _api_call("answerCallbackQuery", token, {"callback_query_id": qid})

    owner = _get_owner_chat()
    if owner and from_id != owner:
        return

    # ========================== Global Settings Callbacks ==========================
    if data == "cfg_toggle_qual":
        cfg = _get_user_config()
        new_q = 1080 if cfg.get("quality") == 720 else 720
        _update_user_config({"quality": new_q})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_mode":
        m = {
            "inline_keyboard": [
                [{"text": "✨ Dono Ek Saath (Title Top + Subs)", "callback_data": "cfg_set_mode:both"}],
                [{"text": "💬 Only Subtitles (Bottom)", "callback_data": "cfg_set_mode:subs"}],
                [{"text": "📌 Only Static Title (Top Banner)", "callback_data": "cfg_set_mode:title"}],
                [{"text": "🚫 Off (Clean Video)", "callback_data": "cfg_set_mode:none"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "✨ <b>Choose Default Title & Subtitles Mode:</b>", m)

    elif data.startswith("cfg_set_mode:"):
        mode = data.split(":", 1)[1]
        _update_user_config({"caption_mode": mode})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_lang":
        m = {
            "inline_keyboard": [
                [{"text": "🇬🇧 English Subtitles (Translated)", "callback_data": "cfg_set_lang:en"}],
                [{"text": "🇮🇳 Hinglish Subtitles (Translated)", "callback_data": "cfg_set_lang:hi"}],
                [{"text": "🌐 Original Native Language", "callback_data": "cfg_set_lang:orig"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "🌐 <b>Choose Default Subtitles Translation Language:</b>", m)

    elif data.startswith("cfg_set_lang:"):
        lang = data.split(":", 1)[1]
        _update_user_config({"target_subtitles": lang})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_toggle_dub":
        cfg = _get_user_config()
        new_dub = not cfg.get("dub_audio", False)
        _update_user_config({"dub_audio": new_dub, "foreign_audio": new_dub})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_layout":
        m = {
            "inline_keyboard": [
                [{"text": "🎭 Streamer Split (Auto)", "callback_data": "cfg_set_lay:split_auto"}],
                [{"text": "↗️ Facecam Top-Right", "callback_data": "cfg_set_lay:split_tr"},
                 {"text": "↘️ Facecam Bottom-Right", "callback_data": "cfg_set_lay:split_br"}],
                [{"text": "↖️ Facecam Top-Left", "callback_data": "cfg_set_lay:split_tl"},
                 {"text": "↙️ Facecam Bottom-Left", "callback_data": "cfg_set_lay:split_bl"}],
                [{"text": "🔲 Blurred Fill", "callback_data": "cfg_set_lay:blur"},
                 {"text": "🔍 Zoomed In", "callback_data": "cfg_set_lay:crop"},
                 {"text": "📱 Fill", "callback_data": "cfg_set_lay:fill"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "🎭 <b>Choose Default Video Layout:</b>", m)

    elif data.startswith("cfg_set_lay:"):
        lay = data.split(":", 1)[1]
        _update_user_config({"layout": lay})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_style":
        m = {
            "inline_keyboard": [
                [{"text": "🔥 Hype (Red/White Gradient)", "callback_data": "cfg_set_sty:hype"}],
                [{"text": "⚡ Bounce (Yellow/White Animated)", "callback_data": "cfg_set_sty:bounce"}],
                [{"text": "✍️ Clean Subtitle Box", "callback_data": "cfg_set_sty:clean"}],
                [{"text": "📌 Static Title Only", "callback_data": "cfg_set_sty:title"}],
                [{"text": "🚫 No Captions", "callback_data": "cfg_set_sty:off"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "💬 <b>Choose Default Caption Style:</b>", m)

    elif data.startswith("cfg_set_sty:"):
        sty = data.split(":", 1)[1]
        _update_user_config({"style": sty})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_pos":
        m = {
            "inline_keyboard": [
                [{"text": "⬇️ Bottom (Lower Third - Standard)", "callback_data": "cfg_set_pos:bottom"}],
                [{"text": "⏺️ Middle (Center Screen)", "callback_data": "cfg_set_pos:middle"}],
                [{"text": "⬆️ Top (Upper Third)", "callback_data": "cfg_set_pos:top"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "📍 <b>Choose Default Caption Position on Screen:</b>", m)

    elif data.startswith("cfg_set_pos:"):
        pos = data.split(":", 1)[1]
        _update_user_config({"caption_pos": pos})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_clips":
        m = {
            "inline_keyboard": [
                [{"text": "1 Clip", "callback_data": "cfg_set_cnt:1"},
                 {"text": "3 Clips", "callback_data": "cfg_set_cnt:3"},
                 {"text": "5 Clips", "callback_data": "cfg_set_cnt:5"}],
                [{"text": "6 Clips (Default)", "callback_data": "cfg_set_cnt:6"},
                 {"text": "8 Clips", "callback_data": "cfg_set_cnt:8"},
                 {"text": "10 Clips", "callback_data": "cfg_set_cnt:10"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "✂️ <b>Choose Default Number of Clips from One Video:</b>", m)

    elif data.startswith("cfg_set_cnt:"):
        cnt = int(data.split(":", 1)[1])
        _update_user_config({"max_clips": cnt})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_dur":
        m = {
            "inline_keyboard": [
                [{"text": "15s - 30s (Snappy & Fast)", "callback_data": "cfg_set_dur:15:30"}],
                [{"text": "15s - 60s (Recommended Standard)", "callback_data": "cfg_set_dur:15:60"}],
                [{"text": "30s - 60s (Medium/Full Shorts)", "callback_data": "cfg_set_dur:30:60"}],
                [{"text": "60s - 90s (Extended Clips)", "callback_data": "cfg_set_dur:60:90"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "⏱ <b>Choose Default Shorts Duration Range:</b>", m)

    elif data.startswith("cfg_set_dur:"):
        _, lo, hi = data.split(":")
        _update_user_config({"min_len": int(lo), "max_len": int(hi)})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_menu_post":
        m = {
            "inline_keyboard": [
                [{"text": "🚀 Both (YouTube Shorts + Instagram Reels)", "callback_data": "cfg_set_pst:both"}],
                [{"text": "📢 YouTube Shorts Only", "callback_data": "cfg_set_pst:youtube"}],
                [{"text": "📸 Instagram Reels Only", "callback_data": "cfg_set_pst:instagram"}],
                [{"text": "📁 Manual (Don't auto-post, send to Telegram only)", "callback_data": "cfg_set_pst:none"}],
                [{"text": "⬅️ Back to Settings", "callback_data": "cfg_back"}],
            ]
        }
        edit_message(from_id, mid, "📢 <b>Choose Where Finished Clips Should Automatically Post:</b>", m)

    elif data.startswith("cfg_set_pst:"):
        pst = data.split(":", 1)[1]
        _update_user_config({"post_target": pst})
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    elif data == "cfg_back":
        t, m = _build_settings_view()
        edit_message(from_id, mid, t, m)

    # ========================== Video Plan Review Callbacks ==========================
    elif data.startswith("plan_tqual:"):
        ref = data.split(":", 1)[1]
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["quality"] = 1080 if plan["options"]["quality"] == 720 else 720
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mmode:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "✨ Dono Ek Saath (Title Top + Subs)", "callback_data": f"plan_smode:both:{ref}"}],
                [{"text": "💬 Only Subtitles (Bottom)", "callback_data": f"plan_smode:subs:{ref}"}],
                [{"text": "📌 Only Static Title (Top Banner)", "callback_data": f"plan_smode:title:{ref}"}],
                [{"text": "🚫 Off (Clean Video)", "callback_data": f"plan_smode:none:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "✨ <b>Select Title & Subtitles Mode for this video:</b>", m)

    elif data.startswith("plan_smode:"):
        _, mode, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["caption_mode"] = mode
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mlang:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "🇬🇧 English Subtitles (Translated)", "callback_data": f"plan_slang:en:{ref}"}],
                [{"text": "🇮🇳 Hinglish Subtitles (Translated)", "callback_data": f"plan_slang:hi:{ref}"}],
                [{"text": "🌐 Original Native Language", "callback_data": f"plan_slang:orig:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "🌐 <b>Select Subtitles Translation Language:</b>", m)

    elif data.startswith("plan_slang:"):
        _, lang, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["target_subtitles"] = lang
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_tdub:"):
        ref = data.split(":", 1)[1]
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            new_dub = not plan["options"].get("dub_audio", False)
            plan["options"]["dub_audio"] = new_dub
            plan["options"]["foreign_audio"] = new_dub
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mtitle:"):
        ref = data.split(":", 1)[1]
        _AWAITING_CUSTOM_TITLE[int(from_id)] = ref
        send_message(
            "✏️ <b>Custom Static Title Header</b>\n\n"
            "Aap video clips ke top banner par kya title likhna chahte hain? Type karke bhejein:\n"
            "(Example: <code>WAIT FOR THE END 😱</code> ya <code>TOP 5 MOMENTS</code>)\n\n"
            "<i>Note: 'clear' likhkar bhejenge toh auto AI title reset ho jayega.</i>",
            chat_id=from_id
        )

    elif data.startswith("plan_mlayout:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "🎭 Streamer Split (Auto Facecam)", "callback_data": f"plan_slay:split_auto:{ref}"}],
                [{"text": "↗️ Facecam Top-Right", "callback_data": f"plan_slay:split_tr:{ref}"},
                 {"text": "↘️ Facecam Bottom-Right", "callback_data": f"plan_slay:split_br:{ref}"}],
                [{"text": "↖️ Facecam Top-Left", "callback_data": f"plan_slay:split_tl:{ref}"},
                 {"text": "↙️ Facecam Bottom-Left", "callback_data": f"plan_slay:split_bl:{ref}"}],
                [{"text": "🔲 Blurred Fill", "callback_data": f"plan_slay:blur:{ref}"},
                 {"text": "🔍 Zoomed In", "callback_data": f"plan_slay:crop:{ref}"},
                 {"text": "📱 Fill Screen", "callback_data": f"plan_slay:fill:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "🎭 <b>Select Layout for this video:</b>", m)

    elif data.startswith("plan_slay:"):
        _, lay, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["layout"] = lay
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mstyle:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "🔥 Hype Style", "callback_data": f"plan_sstyle:hype:{ref}"}],
                [{"text": "⚡ Bounce Style", "callback_data": f"plan_sstyle:bounce:{ref}"}],
                [{"text": "✍️ Clean Subtitle", "callback_data": f"plan_sstyle:clean:{ref}"}],
                [{"text": "📌 Static Title Only", "callback_data": f"plan_sstyle:title:{ref}"}],
                [{"text": "🚫 No Captions", "callback_data": f"plan_sstyle:off:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "💬 <b>Select Caption Style:</b>", m)

    elif data.startswith("plan_sstyle:"):
        _, sty, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["style"] = sty
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mpos:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "⬇️ Bottom (Standard)", "callback_data": f"plan_spos:bottom:{ref}"}],
                [{"text": "⏺️ Middle (Center Screen)", "callback_data": f"plan_spos:middle:{ref}"}],
                [{"text": "⬆️ Top (Upper Third)", "callback_data": f"plan_spos:top:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "📍 <b>Select Caption Position:</b>", m)

    elif data.startswith("plan_spos:"):
        _, pos, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["caption_pos"] = pos
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mclips:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "1 Clip", "callback_data": f"plan_sclips:1:{ref}"},
                 {"text": "3 Clips", "callback_data": f"plan_sclips:3:{ref}"},
                 {"text": "5 Clips", "callback_data": f"plan_sclips:5:{ref}"}],
                [{"text": "6 Clips", "callback_data": f"plan_sclips:6:{ref}"},
                 {"text": "8 Clips", "callback_data": f"plan_sclips:8:{ref}"},
                 {"text": "10 Clips", "callback_data": f"plan_sclips:10:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "✂️ <b>How many clips to extract?</b>", m)

    elif data.startswith("plan_sclips:"):
        _, cnt, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["max_clips"] = int(cnt)
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mdur:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "15s - 30s (Short & Punchy)", "callback_data": f"plan_sdur:15:30:{ref}"}],
                [{"text": "15s - 60s (Recommended Standard)", "callback_data": f"plan_sdur:15:60:{ref}"}],
                [{"text": "30s - 60s (Full Short)", "callback_data": f"plan_sdur:30:60:{ref}"}],
                [{"text": "60s - 90s (Extended)", "callback_data": f"plan_sdur:60:90:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "⏱ <b>Select Shorts Duration:</b>", m)

    elif data.startswith("plan_sdur:"):
        _, lo, hi, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["min_len"] = int(lo)
            plan["options"]["max_len"] = int(hi)
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_mpost:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "🚀 Both (YouTube Shorts + Instagram Reels)", "callback_data": f"plan_spost:both:{ref}"}],
                [{"text": "📢 YouTube Shorts Only", "callback_data": f"plan_spost:youtube:{ref}"}],
                [{"text": "📸 Instagram Reels Only", "callback_data": f"plan_spost:instagram:{ref}"}],
                [{"text": "📁 Manual (Don't auto-post, send to Telegram)", "callback_data": f"plan_spost:none:{ref}"}],
                [{"text": "⬅️ Back to Plan", "callback_data": f"plan_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "📢 <b>Select Auto-Post Destination:</b>", m)

    elif data.startswith("plan_spost:"):
        _, pst, ref = data.split(":")
        plan = _VIDEO_PLANS.get(ref)
        if plan:
            plan["options"]["post_target"] = pst
            t, m = _build_video_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("plan_back:"):
        ref = data.split(":", 1)[1]
        t, m = _build_video_plan_view(ref)
        edit_message(from_id, mid, t, m)

    elif data.startswith("plan_cancel:"):
        ref = data.split(":", 1)[1]
        _VIDEO_PLANS.pop(ref, None)
        edit_message(from_id, mid, "❌ Video clipping task cancelled.")

    elif data.startswith("plan_confirm:"):
        ref = data.split(":", 1)[1]
        plan = _VIDEO_PLANS.pop(ref, None)
        if not plan:
            send_message("⚠️ Session expired. Please re-send the video link.", chat_id=from_id)
            return
        url = plan["url"]
        opts = plan["options"]
        edit_message(from_id, mid, "⏳ <b>Starting video processing on PC...</b>")
        try:
            u = auth.local_user().id
            with ctx.as_user(u):
                job = jobs.create({"type": "url", "url": url, "name": url}, opts)
            seen = media._PREVIEWS.get(url)
            if seen:
                job.update(title=seen.get("title", ""), uploader=seen.get("uploader", ""))
                jobs.save(job)
            dub_label = "🎙️ AI Dubbing ON (English Voice)" if opts.get("dub_audio") else "OFF"
            c_hdr = opts.get("custom_title") or "(Auto AI Hook)"
            confirm = (
                f"🚀 <b>Clipping Confirmed & Running!</b>\n\n"
                f"📌 <b>Video:</b> {job.get('title') or url}\n"
                f"📹 <b>Quality:</b> {opts['quality']}p | ✂️ <b>Clips:</b> {opts['max_clips']}\n"
                f"🎭 <b>Layout / Frame:</b> {LAYOUT_LABELS.get(opts['layout'])}\n"
                f"✨ <b>Mode:</b> {MODE_LABELS.get(opts.get('caption_mode', 'both'))}\n"
                f"💬 <b>Captions Style:</b> {STYLE_LABELS.get(opts['style'])}\n"
                f"🌐 <b>Subtitle Lang:</b> {LANG_LABELS.get(opts.get('target_subtitles', 'en'))}\n"
                f"🎙️ <b>Dubbing:</b> {dub_label}\n"
                f"📌 <b>Static Title:</b> <code>{c_hdr}</code>\n"
                f"⏱ <b>Duration:</b> {opts['min_len']}s - {opts['max_len']}s\n"
                f"📢 <b>Target:</b> {POST_LABELS.get(opts['post_target'])}\n\n"
                f"Clips ready hote hi seedhe aapke Telegram par video files aayengi!"
            )
            edit_message(from_id, mid, confirm)
        except Exception as e:
            edit_message(from_id, mid, f"❌ Failed to start job: {e}")

    # ========================== Animator Plan & Script Callbacks ==========================
    elif data.startswith("anm_regen:"):
        ref = data.split(":", 1)[1]
        plan = _ANIMATOR_PLANS.get(ref)
        if not plan:
            edit_message(from_id, mid, "⚠️ Session expired.")
            return
        topic = plan["topic"]
        style = plan["style"]
        lang = plan["language"]
        edit_message(from_id, mid, "🔄 <b>Regenerating fresh script & angles with Gemini AI...</b>")

        def _regen_async():
            try:
                from .animator import generator
                new_script = generator.generate_script_prompt(topic, style, lang, duration=plan.get("duration", 60))
                plan["script_data"] = new_script
                t, m = _build_animator_plan_view(ref)
                edit_message(from_id, mid, t, m)
            except Exception as e:
                edit_message(from_id, mid, f"❌ Error regenerating: {e}")

        threading.Thread(target=_regen_async, daemon=True).start()

    elif data.startswith("anm_pick_style:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "🎭 Inside Out 2D", "callback_data": f"anm_set_style:inside-out:{ref}"}],
                [{"text": "🌌 3D Deep Dive", "callback_data": f"anm_set_style:deep-dive:{ref}"}],
                [{"text": "🌑 Night File 3D", "callback_data": f"anm_set_style:night-file:{ref}"}],
                [{"text": "✏️ Stick Story", "callback_data": f"anm_set_style:stick-story:{ref}"}],
                [{"text": "⬅️ Back to Script", "callback_data": f"anm_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "🎭 <b>Choose 2D/3D Animation Visual Style:</b>", m)

    elif data.startswith("anm_set_style:"):
        _, st, ref = data.split(":")
        plan = _ANIMATOR_PLANS.get(ref)
        if plan:
            plan["style"] = st
            t, m = _build_animator_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("anm_pick_voice:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "🇮🇳 Hindi / Hinglish (Puck AI)", "callback_data": f"anm_set_voice:puck:hi:{ref}"}],
                [{"text": "🇬🇧 English US (Kokoro AI)", "callback_data": f"anm_set_voice:heart:en-us:{ref}"}],
                [{"text": "⬅️ Back to Script", "callback_data": f"anm_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "🎙️ <b>Choose AI Voice & Language:</b>", m)

    elif data.startswith("anm_set_voice:"):
        _, vc, lang, ref = data.split(":")
        plan = _ANIMATOR_PLANS.get(ref)
        if plan:
            plan["voice"] = vc
            plan["language"] = lang
            t, m = _build_animator_plan_view(ref)
            edit_message(from_id, mid, t, m)

    elif data.startswith("anm_pick_dur:"):
        ref = data.split(":", 1)[1]
        m = {
            "inline_keyboard": [
                [{"text": "⚡ 30s (Fast Hook Short)", "callback_data": f"anm_set_dur:30:{ref}"}],
                [{"text": "⏱️ 60s (Standard Short / Reel)", "callback_data": f"anm_set_dur:60:{ref}"}],
                [{"text": "📖 90s (Deep Explainer)", "callback_data": f"anm_set_dur:90:{ref}"}],
                [{"text": "🎬 120s / 2 Min (Full Detailed Story)", "callback_data": f"anm_set_dur:120:{ref}"}],
                [{"text": "⬅️ Back to Script", "callback_data": f"anm_back:{ref}"}],
            ]
        }
        edit_message(from_id, mid, "⏱ <b>Choose Target Video Duration:</b>", m)

    elif data.startswith("anm_set_dur:"):
        _, dur_str, ref = data.split(":")
        plan = _ANIMATOR_PLANS.get(ref)
        if plan:
            dur_int = int(dur_str)
            plan["duration"] = dur_int
            edit_message(from_id, mid, f"⏱ <b>Updating script & scenes for {dur_int}s duration with Gemini AI...</b>")

            def _regen_dur():
                try:
                    from .animator import generator
                    sd = generator.generate_script_prompt(plan["topic"], plan["style"], plan["language"], duration=dur_int)
                    plan["script_data"] = sd
                    t, m = _build_animator_plan_view(ref)
                    edit_message(from_id, mid, t, m)
                except Exception as e:
                    edit_message(from_id, mid, f"❌ Error updating script: {e}")

            threading.Thread(target=_regen_dur, daemon=True).start()

    elif data.startswith("anm_back:"):
        ref = data.split(":", 1)[1]
        t, m = _build_animator_plan_view(ref)
        edit_message(from_id, mid, t, m)

    elif data.startswith("anm_cancel:"):
        ref = data.split(":", 1)[1]
        _ANIMATOR_PLANS.pop(ref, None)
        edit_message(from_id, mid, "❌ Animated video creation cancelled.")

    elif data.startswith("anm_confirm:"):
        ref = data.split(":", 1)[1]
        plan = _ANIMATOR_PLANS.pop(ref, None)
        if not plan:
            send_message("⚠️ Session expired. Please type /animate <topic> again.", chat_id=from_id)
            return

        topic = plan["topic"]
        style = plan["style"]
        voice = plan["voice"]
        lang = plan["language"]
        dur = plan.get("duration", 60)
        script_data = plan.get("script_data")

        edit_message(from_id, mid, f"🚀 <b>Script Approved! Rendering 2D/3D Video ({dur}s)...</b>\n\n📝 Topic: <i>{topic}</i>\n🎭 Style: <b>{style}</b>\n⏱ Duration: <b>{dur}s</b>\n🎙️ Voice: <b>{voice} ({lang})</b>\n\nVideo complete hote hi direct aapke Telegram par deliver ho jayegi!")

        def _bg_anm():
            try:
                u = auth.local_user().id
                with ctx.as_user(u):
                    opts = {"topic": topic, "style": style, "voice": voice, "language": lang, "duration": dur, "script_text": script_data}
                    job = jobs.create({"type": "animator", "name": f"Short: {topic[:30]}"}, opts, enqueue=False, kind="animator")
                    jobs.enqueue(job)
            except Exception as e:
                send_message(f"❌ Error rendering short: {e}", chat_id=from_id)

        threading.Thread(target=_bg_anm, daemon=True).start()

    # ========================== Publish Callbacks ==========================
    elif data.startswith("post_yt:") or data.startswith("post_ig:") or data.startswith("post_both:"):
        mode = "both" if data.startswith("post_both:") else ("youtube" if data.startswith("post_yt:") else "instagram")
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        u = auth.local_user().id
        with ctx.as_user(u):
            all_accs = accounts.list_accounts()
            target_accs = []
            if mode in ("both", "youtube"):
                yt = [a for a in all_accs if a.get("platform") == "youtube"]
                if yt:
                    target_accs.append(yt[0])
            if mode in ("both", "instagram"):
                ig = [a for a in all_accs if a.get("platform") == "instagram"]
                if ig:
                    target_accs.append(ig[0])

            if not target_accs:
                send_message(f"⚠️ No connected {mode.upper()} accounts found! Check Settings in PeakCut.", chat_id=from_id)
                return
            job = jobs.get(jid)
            clip = next((c for c in job.get("clips", []) if c["id"] == cid), None) if job else None
            if not clip or clip.get("status") != "done":
                send_message("❌ Clip is not ready.", chat_id=from_id)
                return
            made = posting.enqueue(job, clip, [a["id"] for a in target_accs], now=True)
            acc_names = ", ".join(a.get("name") for a in target_accs)
            if made:
                send_message(f"🚀 <b>Publishing Started!</b>\nTarget: <b>{acc_names}</b>\nTitle: <i>{clip.get('title') or clip.get('hook')}</i>", chat_id=from_id)
            else:
                send_message(f"ℹ️ Already posted or in queue for {acc_names}.", chat_id=from_id)

    elif data.startswith("get_file:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        job = jobs.get(jid)
        clip = next((c for c in job.get("clips", []) if c["id"] == cid), None) if job else None
        if clip:
            v_path = Path(job.get("dir", "")) / "clips" / clip.get("file", "")
            if v_path.exists():
                send_video(v_path, f"⬇️ <b>{clip.get('title') or clip.get('hook')}</b>", chat_id=from_id)

    # ========================== Clip Editor & Re-make Callbacks ==========================
    elif data.startswith("ced_open:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        text, markup = _build_clip_edit_view(jid, cid)
        if text:
            if mid:
                edit_message(from_id, mid, text, markup)
            else:
                send_message(text, reply_markup=markup, chat_id=from_id)

    elif data.startswith("ced_back:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        markup = _publish_buttons(jid, cid)
        if mid:
            edit_message(from_id, mid, "👀 <b>Video ready. Approve, Schedule ya Edit karein:</b>", markup)

    elif data.startswith("ced_mmode:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        m = {
            "inline_keyboard": [
                [{"text": "✨ Dono Ek Saath (Title Top + Subs)", "callback_data": f"ced_smode:both:{jid}:{cid}"}],
                [{"text": "💬 Only Subtitles (Bottom)", "callback_data": f"ced_smode:subs:{jid}:{cid}"}],
                [{"text": "📌 Only Static Title (Top Banner)", "callback_data": f"ced_smode:title:{jid}:{cid}"}],
                [{"text": "🚫 Off (Clean Video)", "callback_data": f"ced_smode:none:{jid}:{cid}"}],
                [{"text": "⬅️ Back to Clip Editor", "callback_data": f"ced_open:{jid}:{cid}"}],
            ]
        }
        edit_message(from_id, mid, "✨ <b>Select Title & Subtitles Mode for this clip:</b>", m)

    elif data.startswith("ced_smode:"):
        _, mode, jid, cid = data.split(":")
        key = f"{jid}:{cid}"
        _CLIP_EDITS.setdefault(key, {})["caption_mode"] = mode
        text, markup = _build_clip_edit_view(jid, cid)
        edit_message(from_id, mid, text, markup)

    elif data.startswith("ced_mstyle:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        m = {
            "inline_keyboard": [
                [{"text": "⚡ Bounce Style", "callback_data": f"ced_sstyle:bounce:{jid}:{cid}"}],
                [{"text": "🔥 Hype Style", "callback_data": f"ced_sstyle:hype:{jid}:{cid}"}],
                [{"text": "✍️ Clean Subtitle", "callback_data": f"ced_sstyle:clean:{jid}:{cid}"}],
                [{"text": "📜 Classic Subtitle", "callback_data": f"ced_sstyle:classic:{jid}:{cid}"}],
                [{"text": "⬅️ Back to Clip Editor", "callback_data": f"ced_open:{jid}:{cid}"}],
            ]
        }
        edit_message(from_id, mid, "💬 <b>Select Subtitle Style for this clip:</b>", m)

    elif data.startswith("ced_sstyle:"):
        _, style, jid, cid = data.split(":")
        key = f"{jid}:{cid}"
        _CLIP_EDITS.setdefault(key, {})["style"] = style
        text, markup = _build_clip_edit_view(jid, cid)
        edit_message(from_id, mid, text, markup)

    elif data.startswith("ced_mlay:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        m = {
            "inline_keyboard": [
                [{"text": "🎭 Streamer Split (Auto Facecam)", "callback_data": f"ced_slay:split_auto:{jid}:{cid}"}],
                [{"text": "↗️ Facecam Top-Right", "callback_data": f"ced_slay:split_tr:{jid}:{cid}"},
                 {"text": "↘️ Facecam Bottom-Right", "callback_data": f"ced_slay:split_br:{jid}:{cid}"}],
                [{"text": "↖️ Facecam Top-Left", "callback_data": f"ced_slay:split_tl:{jid}:{cid}"},
                 {"text": "↙️ Facecam Bottom-Left", "callback_data": f"ced_slay:split_bl:{jid}:{cid}"}],
                [{"text": "🔲 Blurred Fill (Normal)", "callback_data": f"ced_slay:blur:{jid}:{cid}"}],
                [{"text": "🔍 Zoomed In Center", "callback_data": f"ced_slay:crop:{jid}:{cid}"},
                 {"text": "📱 Fill Screen", "callback_data": f"ced_slay:fill:{jid}:{cid}"}],
                [{"text": "⬅️ Back to Clip Editor", "callback_data": f"ced_open:{jid}:{cid}"}],
            ]
        }
        edit_message(from_id, mid, "🎭 <b>Select Frame Layout for this clip:</b>", m)

    elif data.startswith("ced_slay:"):
        _, lay, jid, cid = data.split(":")
        key = f"{jid}:{cid}"
        _CLIP_EDITS.setdefault(key, {})["layout"] = lay
        text, markup = _build_clip_edit_view(jid, cid)
        edit_message(from_id, mid, text, markup)

    elif data.startswith("ced_mlang:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        m = {
            "inline_keyboard": [
                [{"text": "🇬🇧 English Subtitles (Translated)", "callback_data": f"ced_slang:en:{jid}:{cid}"}],
                [{"text": "🇮🇳 Hinglish Subtitles (Translated)", "callback_data": f"ced_slang:hi:{jid}:{cid}"}],
                [{"text": "🌐 Original Language (Native)", "callback_data": f"ced_slang:orig:{jid}:{cid}"}],
                [{"text": "⬅️ Back to Clip Editor", "callback_data": f"ced_open:{jid}:{cid}"}],
            ]
        }
        edit_message(from_id, mid, "🌐 <b>Select Subtitles Language for this clip:</b>", m)

    elif data.startswith("ced_slang:"):
        _, lang, jid, cid = data.split(":")
        key = f"{jid}:{cid}"
        _CLIP_EDITS.setdefault(key, {})["target_subtitles"] = lang
        text, markup = _build_clip_edit_view(jid, cid)
        edit_message(from_id, mid, text, markup)

    elif data.startswith("ced_tdub:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        key = f"{jid}:{cid}"
        edits = _CLIP_EDITS.setdefault(key, {})
        edits["dub_audio"] = not edits.get("dub_audio", False)
        text, markup = _build_clip_edit_view(jid, cid)
        edit_message(from_id, mid, text, markup)

    elif data.startswith("ced_mhook:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        _AWAITING_CLIP_HOOK[int(from_id)] = {"jid": jid, "cid": cid}
        send_message(
            "✏️ <b>Edit Static Title Header</b>\n\n"
            "Is clip ke top banner par kya title likhna chahte hain? Type karke bhejein:\n"
            "(Example: <code>CRAZIEST ENDING 😱</code>)\n\n"
            "<i>Note: 'clear' likhenge toh header remove ho jayega.</i>",
            chat_id=from_id
        )

    elif data.startswith("ced_render:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        key = f"{jid}:{cid}"
        edits = _CLIP_EDITS.get(key)
        if not edits:
            edit_message(from_id, mid, "⚠️ No edits found or clip expired.")
        else:
            edit_message(from_id, mid, "🔄 <b>Re-rendering clip with your custom settings...</b>\n\nNayi video render hote hi aapko seedhe yahan deliver ho jayegi! 🚀")
            try:
                u = auth.local_user().id
                with ctx.as_user(u):
                    jobs.request_render(jid, cid, edits)
            except Exception as e:
                send_message(f"❌ Failed to request re-render: {e}", chat_id=from_id)

    # ========================== Scheduling Callbacks ==========================
    elif data.startswith("sched_plat:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        text, markup = _build_schedule_platform_view(jid, cid)
        if mid:
            edit_message(from_id, mid, text, markup)
        else:
            send_message(text, reply_markup=markup, chat_id=from_id)

    elif data.startswith("sched_time:"):
        parts = data.split(":")
        platform, jid, cid = parts[1], parts[2], parts[3]
        text, markup = _build_schedule_time_view(platform, jid, cid)
        if mid:
            edit_message(from_id, mid, text, markup)
        else:
            send_message(text, reply_markup=markup, chat_id=from_id)

    elif data.startswith("sched_set:"):
        parts = data.split(":")
        platform, jid, cid, due_epoch = parts[1], parts[2], parts[3], float(parts[4])
        _execute_schedule(platform, jid, cid, due_epoch, from_id)

    elif data.startswith("sched_custom:"):
        parts = data.split(":")
        platform, jid, cid = parts[1], parts[2], parts[3]
        _AWAITING_SCHEDULE_TIME[int(from_id)] = {"platform": platform, "job_id": jid, "clip_id": cid}
        job = jobs.get(jid)
        clip = next((c for c in job.get("clips", []) if c["id"] == cid), None) if job else None
        title = clip.get("title") or clip.get("hook") if clip else "Clip"
        msg = (
            f"✍️ <b>Custom Scheduling Time</b>\n\n"
            f"📌 <b>Video:</b> <i>{title}</i>\n"
            f"🎯 <b>Platform:</b> <b>{platform.upper()}</b>\n\n"
            f"Aap ise kab upload karna chahte hain? Message mein likhein:\n\n"
            f"Examples:\n"
            f"• <code>today 7pm</code>\n"
            f"• <code>tomorrow 10:30 am</code>\n"
            f"• <code>in 3 hours</code>\n"
            f"• <code>2026-11-19 18:00</code>"
        )
        send_message(msg, chat_id=from_id)

    elif data.startswith("sched_back:"):
        parts = data.split(":")
        jid, cid = parts[1], parts[2]
        markup = _publish_buttons(jid, cid)
        if mid:
            edit_message(from_id, mid, "👀 <b>Video ready. Approve & Publish ya Schedule karein:</b>", markup)

    elif data == "view_scheduled":
        _handle_scheduled_posts(int(from_id))

    elif data.startswith("cancel_post:"):
        pid = data.split(":", 1)[1]
        u = auth.local_user().id
        with ctx.as_user(u):
            try:
                from . import posting
                posting.cancel(pid)
                send_message("✅ <b>Scheduled post cancelled successfully!</b>", chat_id=from_id)
            except Exception as e:
                send_message(f"❌ Error cancelling post: {e}", chat_id=from_id)


# ------------------------------------------------------------- Polling Loop
def _poll_updates():
    global _last_update_id
    token = _get_token()
    if not token:
        return
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    params = {"offset": _last_update_id + 1, "timeout": 20}
    try:
        transport = httpx.HTTPTransport(local_address="0.0.0.0")
        with httpx.Client(transport=transport, timeout=25.0) as client:
            r = client.get(url, params=params)
            res = r.json()
            if not res.get("ok"):
                return
            for up in res.get("result", []):
                _last_update_id = max(_last_update_id, up.get("update_id", 0))
                if "callback_query" in up:
                    _handle_callback_query(up["callback_query"])
                    continue
                msg = up.get("message")
                if not msg:
                    continue
                chat_id = msg.get("chat", {}).get("id")
                text = (msg.get("text") or "").strip()
                if not text:
                    continue

                if text.startswith("/start") or text in ("/help", "ℹ️ Help"):
                    _handle_start(chat_id)
                elif text in ("/status", "📊 Status"):
                    _handle_status(chat_id)
                elif text in ("/clips", "📁 Recent Clips"):
                    _handle_clips(chat_id)
                elif text in ("/scheduled", "⏰ Scheduled Posts", "/schedule", "Scheduled", "Schedule"):
                    _handle_scheduled_posts(chat_id)
                elif text in ("/settings", "⚙️ Settings"):
                    _handle_settings_menu(chat_id)
                elif text in ("🎬 2D/3D Shorts",):
                    _handle_animator_prompt(chat_id, "")
                elif text.startswith("/animate"):
                    prompt = text[8:].strip()
                    _handle_animator_prompt(chat_id, prompt)
                elif chat_id in _AWAITING_PROMPT_USERS:
                    _handle_animator_prompt(chat_id, text)
                elif chat_id in _AWAITING_CUSTOM_TITLE:
                    ref = _AWAITING_CUSTOM_TITLE.pop(chat_id)
                    plan = _VIDEO_PLANS.get(ref)
                    if plan:
                        if text.lower() in ("clear", "none", "reset", "auto", "off"):
                            plan["options"]["custom_title"] = ""
                            send_message("✅ <b>Custom title cleared.</b> Using auto AI title.", chat_id=str(chat_id))
                        else:
                            plan["options"]["custom_title"] = text[:100]
                            send_message(f"✅ <b>Custom title header set:</b> <code>{text[:100]}</code>", chat_id=str(chat_id))
                        t, m = _build_video_plan_view(ref)
                        send_message(t, reply_markup=m, chat_id=str(chat_id))
                elif chat_id in _AWAITING_CLIP_HOOK:
                    spec = _AWAITING_CLIP_HOOK.pop(chat_id)
                    jid, cid = spec["jid"], spec["cid"]
                    key = f"{jid}:{cid}"
                    edits = _CLIP_EDITS.get(key, {})
                    if text.lower() in ("clear", "none", "reset", "off"):
                        edits["hook"] = ""
                        send_message("✅ <b>Title header cleared.</b>", chat_id=str(chat_id))
                    else:
                        edits["hook"] = text[:80]
                        send_message(f"✅ <b>Title header set:</b> <code>{text[:80]}</code>", chat_id=str(chat_id))
                    t, m = _build_clip_edit_view(jid, cid)
                    send_message(t, reply_markup=m, chat_id=str(chat_id))
                elif chat_id in _AWAITING_SCHEDULE_TIME:
                    spec = _AWAITING_SCHEDULE_TIME.pop(chat_id)
                    due = _parse_time_string(text)
                    if due and due > time.time() + 30:
                        _execute_schedule(spec["platform"], spec["job_id"], spec["clip_id"], due, str(chat_id))
                    else:
                        send_message(
                            "⚠️ <b>Time samajh nahi aaya!</b>\n\n"
                            "Kripya is tarah likhein:\n"
                            "• <code>today 7pm</code>\n"
                            "• <code>tomorrow 11:30 am</code>\n"
                            "• <code>in 2 hours</code>\n"
                            "• <code>2026-11-19 18:00</code>",
                            chat_id=str(chat_id)
                        )
                else:
                    _handle_gemini_interaction(chat_id, text)
    except Exception:
        pass


def _worker_loop():
    while _running:
        token = _get_token()
        if token:
            _poll_updates()
        else:
            time.sleep(5)
        time.sleep(1)


def start():
    """Start the Telegram Bot controller."""
    global _running
    with _lock:
        if _running:
            return
        _running = True
        jobs.on_clip_ready.append(on_clip_finished)
        threading.Thread(target=_worker_loop, daemon=True, name="TelegramBotController").start()
