"""Turns a time range into a vertical clip: 9:16 layout, bouncy word captions, hook title, cover."""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import numpy as np

from . import config, roman
from .media import NO_WINDOW, run

W, H = config.OUT_W, config.OUT_H

# ASS colours are &HBBGGRR. `size` is the ASS font size (line height); _Font turns it into real pixels.
STYLES = {
    "bounce": {"label": "Bounce", "font": "Poppins ExtraBold", "size": 132, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Anton", "size": 152, "base": "FFFFFF", "active": "3C3CFF",
             "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Poppins ExtraBold", "size": 100, "base": "FFFFFF", "active": "6BD7FF",
              "strong": "FFFFFF", "outline": 5, "pop": 106, "upper": False, "per": 4},
    "static": {"label": "Static Title", "font": "Poppins ExtraBold", "size": 104, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 100, "upper": True, "per": 0},
    "none": {"label": "No captions", "font": "Poppins ExtraBold", "size": 0, "base": "FFFFFF", "active": "FFFFFF",
             "strong": "FFFFFF", "outline": 0, "pop": 100, "upper": False, "per": 3},
}
HOOK = {"font": "Poppins ExtraBold", "size": 96, "ink": "14100E", "box": "FFFFFF", "pad_x": 36, "pad_y": 22, "radius": 26,
        "max_w": 900}
FONT_FILES = {"Poppins ExtraBold": "Poppins-ExtraBold.ttf", "Anton": "Anton-Regular.ttf", "Archivo Black": "ArchivoBlack-Regular.ttf"}
CAP_MAX_W = 960   # captions never run wider than this, whatever is said


class _Font:
    """Measures text exactly as the renderer will draw it, so every word can be placed by hand: the highlighted
    word can grow without pushing its neighbours, and the heading box fits its text."""
    _cache: dict = {}

    def __init__(self, name):
        import struct
        path = Path(__file__).resolve().parent / "fonts" / FONT_FILES.get(name, FONT_FILES["Poppins ExtraBold"])
        d = path.read_bytes()
        tables = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, _ = struct.unpack(">4sIII", d[12 + 16 * i: 28 + 16 * i])
            tables[tag] = off
        self.upm = struct.unpack(">H", d[tables[b"head"] + 18: tables[b"head"] + 20])[0]
        o = tables[b"OS/2"]
        self.asc, self.desc = struct.unpack(">HH", d[o + 74: o + 78])      # what the renderer sizes the font by
        self.cap = struct.unpack(">h", d[o + 88: o + 90])[0] or int(self.upm * 0.7)
        self.path = str(path)
        self._pil = {}

    @classmethod
    def get(cls, name):
        if name not in cls._cache:
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        """Pixels wide at this ASS size."""
        try:
            from PIL import ImageFont
            if "f" not in self._pil:
                self._pil["f"] = ImageFont.truetype(self.path, 200)
            return self._pil["f"].getlength(text) * self.em(size) / 200
        except Exception:  # noqa: BLE001 - no measuring library: a fair estimate keeps clips rendering
            return len(text) * self.em(size) * 0.62

    def cap_shift(self, size):
        """How far below the anchor the middle of a capital letter sits when text is centred on a point."""
        return ((self.asc - self.desc) / 2 - self.cap / 2) * size / (self.asc + self.desc)


CAPTION_LEAD = 0.0  # measured: word stamps are within 0.15 s of the voice, so no shift is needed
def install_fonts():
    """Copy the bundled caption fonts next to the data, so captions look the same on every machine and server."""
    src = Path(__file__).resolve().parent / "fonts"
    for f in src.glob("*.ttf"):
        if not (config.FONTS_DIR / f.name).exists():
            shutil.copyfile(f, config.FONTS_DIR / f.name)


LAYOUTS = {
    "blur": "Full frame + blurred fill",
    "zoom": "Zoomed in + blurred fill",
    "crop": "Fill the screen (centre crop)",
    "split_auto": "Streamer Split: Auto Facecam + Stream",
    "split_custom": "Streamer Split: Custom Drag Crop 🎯",
    "split_tr": "Streamer Split: Facecam Top-Right + Stream",
    "split_br": "Streamer Split: Facecam Bottom-Right + Stream",
    "split_tl": "Streamer Split: Facecam Top-Left + Stream",
    "split_bl": "Streamer Split: Facecam Bottom-Left + Stream",
}


def _ts(t):
    t = max(0.0, t)
    h, m = int(t // 3600), int(t % 3600 // 60)
    return f"{h}:{m:02d}:{t % 60:05.2f}"


def _clean(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _groups(words, per):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= per or sum(len(x["w"]) for x in cur) + len(w["w"]) > 16
                    or w["s"] - cur[-1]["e"] > 0.45 or cur[-1]["w"][-1:] in ".?!"):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def geometry(src_w, src_h, layout):
    """Where the video sits in the 1080x1920 frame, and where hook and captions go."""
    if layout.startswith("split"):
        return layout, 860, 100, 1520
    if src_h >= src_w and layout != "crop":
        layout = "crop"  # already vertical or square: nothing to gain from a blurred fill
    if layout == "blur":
        fg_h = min(H, int(round(W * src_h / src_w / 2)) * 2)
    elif layout == "zoom":
        fg_h = 1000
    else:
        fg_h = H
    top = (H - fg_h) // 2
    if layout == "crop":
        return layout, fg_h, 300, 1380
    return layout, fg_h, max(230, top - 190), min(1640, top + fg_h + 180)


def _hook_events(hook, dur, y):
    """The heading: dark text in a white rounded box that fits it, on one line or two balanced ones."""
    f, size = _Font.get(HOOK["font"]), HOOK["size"]
    words = hook.split()
    if not words:
        return []
    lines = [" ".join(words)]
    if f.width(lines[0], size) > HOOK["max_w"] and len(words) > 1:      # two lines, split where they come out most even
        cut = min(range(1, len(words)), key=lambda i: max(f.width(" ".join(words[:i]), size), f.width(" ".join(words[i:]), size)))
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    widest = max(f.width(l, size) for l in lines)
    if widest > HOOK["max_w"]:
        size = max(40, int(size * HOOK["max_w"] / widest))
        widest = max(f.width(l, size) for l in lines)
    line_h = f.em(size) * 1.16
    bw, bh = widest + 2 * HOOK["pad_x"], line_h * len(lines) + 2 * HOOK["pad_y"]
    x0, y0, r = (W - bw) / 2, y - bh / 2, min(HOOK["radius"], bh / 2)
    x1, y1 = x0 + bw, y0 + bh
    n = lambda v: f"{v:.0f}"                                                         # noqa: E731
    box = (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
           f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
           f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
           f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")
    span = f"{_ts(0)},{_ts(dur)}"
    ev = [f"Dialogue: 3,{span},Hook,,0,0,0,,{{\\an7\\pos(0,0)\\fad(160,0)\\c&H{HOOK['box']}&\\p1}}{box}{{\\p0}}"]
    for i, line in enumerate(lines):
        cy = y - line_h * (len(lines) - 1) / 2 + i * line_h - f.cap_shift(size)
        ev.append(f"Dialogue: 4,{span},Hook,,0,0,0,,{{\\an5\\pos({W // 2},{cy:.0f})\\fad(160,0)\\fs{size}}}{line}")
    return ev


def _clean_title(t: str) -> str:
    t = str(t or "").strip()
    t = re.sub(r"\.(mp4|mkv|mov|avi|webm|flv|wmv|ts|m4v)$", "", t, flags=re.IGNORECASE)
    if ("." in t or "_" in t) and ("  " not in t):
        t = re.sub(r"[._]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return _clean(t)


def _static_title_events(title: str, dur: float, cap_y: float, st: dict) -> list:
    f, size = _Font.get(st.get("font", "Poppins ExtraBold")), st.get("size", 104)
    text = _clean_title(title)
    if not text:
        return []
    if st.get("upper"):
        text = text.upper()
    words = text.split()
    if not words:
        return []
    lines = [" ".join(words)]
    if f.width(lines[0], size) > CAP_MAX_W and len(words) > 1:
        cut = min(range(1, len(words)), key=lambda i: max(f.width(" ".join(words[:i]), size), f.width(" ".join(words[i:]), size)))
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    widest = max(f.width(l, size) for l in lines)
    if widest > CAP_MAX_W:
        size = max(36, int(size * CAP_MAX_W / widest))
    line_h = f.em(size) * 1.18
    span = f"{_ts(0)},{_ts(dur)}"
    ev = []
    outline = st.get("outline", 7)
    base = st.get("base", "FFFFFF")
    for i, line in enumerate(lines):
        cy = cap_y - line_h * (len(lines) - 1) / 2 + i * line_h - f.cap_shift(size)
        ev.append(f"Dialogue: 2,{span},Cap,,0,0,0,,{{\\an5\\pos({W // 2},{cy:.0f})\\fs{size}\\c&H{base}&\\3c&H000000&\\bord{outline}}}{line}")
    return ev


def build_ass(words, start, end, hook, style_name, highlight, hook_y, cap_y, title="") -> str:
    if style_name == "none" and not hook:
        return ""
    st = STYLES.get(style_name, STYLES["bounce"])
    dur = end - start
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{st['outline']},0,5,0,0,0,1
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    if style_name == "none":
        ev = _hook_events(_clean(hook), dur, hook_y)
        return head + "\n".join(ev) + "\n"
    if style_name == "static":
        caption_text = title or hook
        ev = _static_title_events(caption_text, dur, cap_y, st)
        if hook and hook != "WAIT FOR IT" and hook.strip().upper() != caption_text.strip().upper():
            ev.extend(_hook_events(_clean(hook), dur, hook_y))
        return head + "\n".join(ev) + "\n"

    words = [dict(w, s=w["s"] - CAPTION_LEAD, e=w["e"] - CAPTION_LEAD) for w in words]
    strong = {_key(h) for h in highlight if _key(h)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{st['outline']},0,5,0,0,0,1
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = end - start
    ev = _hook_events(_clean(hook), dur, hook_y)
    f = _Font.get(st["font"])
    inside = [dict(w, w=_clean(w["w"])) for w in words if w["s"] >= start - 0.05 and w["s"] < end]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"], min(w["e"], inside[i + 1]["s"]))
    groups = _groups(inside, st["per"])
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - start)
        g_end = min(g[-1]["e"] + 0.25, groups[gi + 1][0]["s"] if gi + 1 < len(groups) else end) - start
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        if not all(roman.drawable(t) for t in texts):
            # A script the caption font cannot draw (Japanese, Thai, Chinese...): its words cannot be measured, so
            # they are not placed one by one. The line is drawn whole and centred, in a font the system has for it.
            line = " ".join(texts)
            fs = max(44, min(int(st["size"] * 0.7), int(1500 / max(1, len(line)) * 1.6)))
            ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,60,60,0,,{{\\an5\\pos({W // 2},{cap_y:.0f})\\q0\\fs{fs}}}{line}")
            continue
        size = st["size"]
        gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6) * size / st["size"]   # a space, plus room for both outlines
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:                                  # a long phrase: shrink it to fit, never run off the frame
            size = max(36, int(size * CAP_MAX_W / total))
            gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6) * size / st["size"]   # a space, plus room for both outlines
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = cap_y - f.cap_shift(size)
        x = (W - total) / 2
        p = st["pop"]
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = f.width(t, size)
            p = max(104, min(st["pop"], 100 + int(2200 / max(wd, 1))))   # long words grow less, so they never touch their neighbours
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, w["s"] - start)
            b = (g[i + 1]["s"] - start) if i + 1 < len(g) else g_end
            base = st["strong"] if _key(w["w"]) in strong else st["base"]
            if a - g_start >= 0.02:                                                   # waiting to be said
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
            if b - a >= 0.02:                                                         # being said: colour and a quick pop, in front
                ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                          f"\\t(0,90,\\fscx{p}\\fscy{p})\\t(90,200,\\fscx{p - 5}\\fscy{p - 5})}}{t}")
            if g_end - b >= 0.02:                                                     # said
                ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&\\fscx{p - 5}\\fscy{p - 5}"
                          f"\\t(0,90,\\fscx100\\fscy100)}}{t}")
    return head + "\n".join(ev) + "\n"


def detect_facecam_corner(src: Path, start: float, end: float, src_w: int, src_h: int) -> str:
    """Uses OpenCV to sample a frame and find which corner has the facecam.
    Returns 'tr', 'br', 'tl', or 'bl' (defaults to 'tr')."""
    try:
        import cv2
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(cascade_path)
        if cascade.empty():
            return "tr"

        mid = (start + end) / 2.0
        cmd = [
            "ffmpeg", "-y", "-ss", f"{mid:.2f}", "-i", str(src),
            "-vframes", "1", "-f", "image2pipe", "-vcodec", "rawvideo", "-pix_fmt", "bgr24", "-"
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        if not proc.stdout or len(proc.stdout) != src_w * src_h * 3:
            return "tr"

        frame = np.frombuffer(proc.stdout, dtype=np.uint8).reshape((src_h, src_w, 3))
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        w_cut = int(src_w * 0.35)
        h_cut = int(src_h * 0.45)

        corners = {
            "tr": gray[0:h_cut, src_w - w_cut:src_w],
            "br": gray[src_h - h_cut:src_h, src_w - w_cut:src_w],
            "tl": gray[0:h_cut, 0:w_cut],
            "bl": gray[src_h - h_cut:src_h, 0:w_cut],
        }

        for c_name, crop_img in corners.items():
            faces = cascade.detectMultiScale(crop_img, scaleFactor=1.15, minNeighbors=4, minSize=(30, 30))
            if len(faces) > 0:
                return c_name

        small = cv2.resize(gray, (640, 360))
        faces = cascade.detectMultiScale(small, scaleFactor=1.2, minNeighbors=4)
        if len(faces) > 0:
            fx, fy, fw, fh = faces[0]
            cx, cy = fx + fw / 2, fy + fh / 2
            is_right = cx >= 320
            is_bottom = cy >= 180
            if not is_bottom and is_right: return "tr"
            elif is_bottom and is_right: return "br"
            elif not is_bottom and not is_right: return "tl"
            else: return "bl"
    except Exception:
        pass
    return "tr"


def _filter(layout, fg_h, corner="tr", face_box=None):
    if layout.startswith("split"):
        if face_box and isinstance(face_box, dict) and "w" in face_box and "h" in face_box:
            bx = max(0.0, min(0.95, float(face_box.get("x", 0.65))))
            by = max(0.0, min(0.95, float(face_box.get("y", 0.0))))
            bw = max(0.05, min(1.0 - bx, float(face_box.get("w", 0.35))))
            bh = max(0.05, min(1.0 - by, float(face_box.get("h", 0.48))))
            face_crop = f"crop=iw*{bw:.4f}:ih*{bh:.4f}:iw*{bx:.4f}:ih*{by:.4f}"
        else:
            c = corner or "tr"
            if layout == "split_tr": c = "tr"
            elif layout == "split_br": c = "br"
            elif layout == "split_tl": c = "tl"
            elif layout == "split_bl": c = "bl"

            if c == "tr": face_crop = "crop=iw*0.35:ih*0.48:iw*0.65:0"
            elif c == "br": face_crop = "crop=iw*0.35:ih*0.48:iw*0.65:ih*0.52"
            elif c == "tl": face_crop = "crop=iw*0.35:ih*0.48:0:0"
            else: face_crop = "crop=iw*0.35:ih*0.48:0:ih*0.52"

        return (
            f"[0:v]fps={config.OUT_FPS},split=2[v_face][v_game];"
            f"[v_face]{face_crop},scale={W}:860:force_original_aspect_ratio=increase,crop={W}:860,setsar=1[top];"
            f"[v_game]scale={W}:1060:force_original_aspect_ratio=increase,crop={W}:1060,setsar=1[bot];"
            f"[top][bot]vstack=inputs=2,drawbox=y=858:color=white@0.25:w={W}:h=4:t=fill,setsar=1[v0];"
        )
    if layout == "crop":
        return f"[0:v]fps={config.OUT_FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[v0];"
    return (f"[0:v]fps={config.OUT_FPS},split=2[a][b];"
            f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
            f"scale={W}:{H},eq=brightness=-0.14:saturation=1.15[bg];"
            f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];"
            f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")


_qsv_ok = None
RENDER_SECONDS = 600      # one clip's video encode; far beyond normal, so a frozen encoder is stopped, not waited on


def render_clip(src: Path, out_dir: Path, name: str, clip: dict, words: list, src_w: int, src_h: int, dub_audio: Path = None) -> dict:
    """Writes <name>.mp4, <name>.jpg and <name>.ass into out_dir. Returns file names."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start, end = clip["start"], clip["end"]
    layout, fg_h, hook_y, cap_y = geometry(src_w, src_h, clip.get("layout", "blur"))
    cpos = clip.get("caption_pos") or "bottom"
    if cpos == "top":
        cap_y = 350
    elif cpos == "middle":
        cap_y = 960
    elif cpos == "bottom" and not layout.startswith("split"):
        cap_y = 1520
    title = clip.get("title") or clip.get("video_title") or ""
    ass = build_ass(words, start, end, clip.get("hook", ""), clip.get("style", "bounce"),
                    clip.get("highlight_words", []), hook_y, cap_y, title=title)
    corner = "tr"
    face_box = clip.get("face_box")
    if layout == "split_auto" and not face_box:
        corner = detect_facecam_corner(src, start, end, src_w, src_h)
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        return _render_in(work, src, out_dir, name, start, end, layout, fg_h, ass, corner=corner, face_box=face_box, dub_audio=dub_audio)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _render_in(work: Path, src: Path, out_dir: Path, name: str, start, end, layout, fg_h, ass: str, corner: str = "tr", face_box: dict = None, dub_audio: Path = None) -> dict:
    global _qsv_ok
    encoders = []
    if _qsv_ok is not False:
        encoders.append(("qsv", ["nv12", "-c:v", "h264_qsv", "-global_quality", "25", "-preset", "fast"]))
    encoders.append(("x264", ["yuv420p", "-c:v", "libx264", "-crf", "23", "-preset", "veryfast"]))

    # 1. Pehle video cut ho jaye (9:16 vertical layout + audio normalization)
    fc_cut = _filter(layout, fg_h, corner=corner, face_box=face_box) + "[v0]null[v]"
    if dub_audio and Path(dub_audio).is_file():
        fc_cut_full = fc_cut + ";[0:a]volume=0.15[bg];[1:a]volume=1.0[dub];[bg][dub]amix=inputs=2:duration=first:dropout_transition=2,loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        cut_base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src),
                    "-i", str(dub_audio),
                    "-filter_complex", fc_cut_full, "-map", "[v]", "-map", "[aout]",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-pix_fmt"]
    else:
        cut_base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src),
                    "-filter_complex", fc_cut, "-map", "[v]", "-map", "0:a:0", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-pix_fmt"]
    err = None
    for label, enc in encoders:
        p = subprocess.run(cut_base + enc + [f"{name}_cut.mp4"], cwd=work, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=RENDER_SECONDS)
        if p.returncode == 0:
            if label == "qsv":
                _qsv_ok = True
            break
        err = p.stderr[-1200:]
        if label == "qsv":
            _qsv_ok = False
    else:
        raise RuntimeError(f"Video cut failed: {err}")

    # 2. Phir caption add karne wala kaam alag se separately last me ho jaye (agar captions enabled hain)
    if ass.strip():
        (work / f"{name}.ass").write_text(ass, encoding="utf-8")
        (work / "f").mkdir(exist_ok=True)
        for f in config.FONTS_DIR.glob("*.ttf"):
            shutil.copyfile(f, work / "f" / f.name)

        cap_base = ["ffmpeg", "-y", "-v", "error", "-i", f"{name}_cut.mp4",
                    "-vf", f"ass={name}.ass:fontsdir=f",
                    "-c:a", "copy", "-movflags", "+faststart", "-pix_fmt"]
        err = None
        for label, enc in encoders:
            p = subprocess.run(cap_base + enc + [f"{name}.mp4"], cwd=work, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=RENDER_SECONDS)
            if p.returncode == 0:
                break
            err = p.stderr[-1200:]
        else:
            raise RuntimeError(f"Caption burning failed: {err}")
    else:
        shutil.copyfile(work / f"{name}_cut.mp4", work / f"{name}.mp4")
        (work / f"{name}.ass").write_text("", encoding="utf-8")

    cover_t = min(1.2, (end - start) / 2)
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{cover_t:.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
         "-q:v", "3", f"{name}.jpg"], cwd=work)
    for ext in ("mp4", "jpg", "ass"):
        shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
    cut_target = work / f"{name}_cut.mp4"
    if cut_target.exists():
        shutil.move(str(cut_target), str(out_dir / f"{name}_cut.mp4"))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg", "layout": layout, "cut_file": f"{name}_cut.mp4"}
