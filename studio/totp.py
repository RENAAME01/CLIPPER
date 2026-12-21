"""Two-Factor Authentication (TOTP / Google Authenticator / Microsoft Authenticator)
for CLIPPER. Supports standard RFC 6238 6-digit codes.
"""
import base64
import hashlib
import hmac
import io
import json
import secrets
import struct
import time
from pathlib import Path

import qrcode

from . import config

_TOTP_FILE = config.DATA_DIR / "totp.json"


def _load() -> dict:
    if _TOTP_FILE.is_file():
        try:
            return json.loads(_TOTP_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"enabled": False, "secret": "", "lock_on_refresh": True}


def _save(data: dict):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _TOTP_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def gate_token() -> str:
    """Derive the gate session cookie hash from a per-install secret (never a hardcoded string)."""
    conf = _load()
    if config.GATE_PASSWORD:
        key = config.GATE_PASSWORD
    else:
        key = conf.get("gate_secret") or ""
        if not key:
            key = secrets.token_hex(32)
            conf["gate_secret"] = key
            _save(conf)
    if conf.get("secret"):
        key = f"{key}:{conf['secret']}"
    return hashlib.sha256(f"peakcut_gate:{key}".encode("utf-8")).hexdigest()


def generate_secret() -> str:
    """Generate standard RFC 3548 Base32 secret (16 chars)."""
    raw = secrets.token_bytes(10)
    return base64.b32encode(raw).decode("utf-8").upper()


def get_totp(secret: str, t_offset: int = 0) -> str:
    """Compute current 6-digit TOTP code for the given secret."""
    secret = secret.replace(" ", "").upper()
    pad = (8 - len(secret) % 8) % 8
    key = base64.b32decode(secret + "=" * pad)
    t = struct.pack(">Q", int(time.time() // 30) + t_offset)
    h = hmac.new(key, t, hashlib.sha1).digest()
    o = h[19] & 15
    return str((struct.unpack(">I", h[o : o + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    """Verify a 6-digit code within +-window (30-second steps) to allow clock drift."""
    code = str(code or "").strip()
    if len(code) != 6 or not code.isdigit():
        return False
    for offset in range(-window, window + 1):
        if hmac.compare_digest(get_totp(secret, offset), code):
            return True
    return False


def get_qr_data_uri(secret: str, issuer: str = "CLIPPER", user: str = "Admin") -> str:
    """Generate high-contrast QR code as PNG data URI for scanning in Google Authenticator."""
    uri = f"otpauth://totp/{issuer}:{user}?secret={secret}&issuer={issuer}&algorithm=SHA1&digits=6&period=30"
    qr = qrcode.QRCode(box_size=6, border=2)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")


def is_enabled() -> bool:
    return bool(_load().get("enabled"))


def get_status() -> dict:
    conf = _load()
    if not conf.get("secret"):
        conf["secret"] = generate_secret()
        _save(conf)
    qr = get_qr_data_uri(conf["secret"])
    return {
        "enabled": bool(conf.get("enabled")),
        "secret": conf["secret"],
        "qr_uri": qr,
        "lock_on_refresh": conf.get("lock_on_refresh", True),
    }


def enable(code: str) -> bool:
    conf = _load()
    secret = conf.get("secret")
    if not secret:
        return False
    if verify_totp(secret, code):
        conf["enabled"] = True
        conf["lock_on_refresh"] = True
        _save(conf)
        return True
    return False


def disable(pwd: str) -> bool:
    val = str(pwd or "").strip()
    if not val:
        return False
    conf = _load()
    secret = conf.get("secret")
    if secret and verify_totp(secret, val):
        conf["enabled"] = False
        _save(conf)
        return True
    if config.GATE_PASSWORD and hmac.compare_digest(val, config.GATE_PASSWORD):
        conf["enabled"] = False
        _save(conf)
        return True
    return False


def set_lock_on_refresh(enabled: bool):
    conf = _load()
    conf["lock_on_refresh"] = bool(enabled)
    _save(conf)


def verify(input_str: str) -> bool:
    """Verify input against 6-digit Authenticator TOTP or custom master password."""
    val = str(input_str or "").strip()
    if not val:
        return False

    # 1. TOTP Authenticator code check (Primary)
    conf = _load()
    secret = conf.get("secret")
    if secret and verify_totp(secret, val):
        return True

    # 2. Master password check (only if explicitly configured)
    if config.GATE_PASSWORD and hmac.compare_digest(val, config.GATE_PASSWORD):
        return True

    return False
