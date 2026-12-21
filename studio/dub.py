"""AI Voice Dubbing: translate and voice foreign audio dialogue into English using neural TTS."""
import asyncio
import os
import subprocess
from pathlib import Path
import edge_tts

VOICES = {
    "en": "en-US-ChristopherNeural",   # Crisp, natural energetic male English voice
    "en-female": "en-US-JennyNeural",   # Natural female English voice
    "hi": "hi-IN-MadhurNeural",        # Natural Hindi male voice
}


async def _gen_speech_files(lines: list, out_dir: Path, voice: str = "en-US-ChristopherNeural") -> list:
    tasks = []
    files = []
    for i, line in enumerate(lines):
        text = str(line.get("text") or "").strip()
        if not text:
            continue
        fn = out_dir / f"dub_{i}.mp3"
        files.append((float(line["s"]), float(line["e"]), fn))
        c = edge_tts.Communicate(text, voice)
        tasks.append(c.save(str(fn)))
    if tasks:
        await asyncio.gather(*tasks)
    return files


def build_dub_track(lines: list, clip_start: float, clip_end: float, work_dir: Path, lang: str = "en") -> Path:
    """Generates an audio track for the clip with translated spoken lines aligned to clip timing."""
    if not lines:
        return None
    voice = VOICES.get(lang, VOICES["en"])
    dub_dir = work_dir / "dub_parts"
    dub_dir.mkdir(parents=True, exist_ok=True)
    try:
        speech_files = asyncio.run(_gen_speech_files(lines, dub_dir, voice))
    except Exception:
        return None
    if not speech_files:
        return None

    dur = max(1.0, clip_end - clip_start)
    inputs = []
    delays = []
    valid = []
    for s, e, fn in speech_files:
        if not fn.is_file() or fn.stat().st_size == 0:
            continue
        offset = max(0.0, s - clip_start)
        if offset >= dur:
            continue
        valid.append((offset, fn))

    if not valid:
        return None

    for offset, fn in valid:
        inputs.extend(["-i", str(fn)])
        delays.append(int(offset * 1000))

    fc = ""
    outs = []
    for i, d in enumerate(delays):
        fc += f"[{i}:a]adelay={d}|{d}[a{i}];"
        outs.append(f"[a{i}]")
    fc += "".join(outs) + f"amix=inputs={len(valid)}:duration=longest:dropout_transition=0[out]"

    out_wav = work_dir / "voice_dub.wav"
    cmd = ["ffmpeg", "-y", "-v", "error"] + inputs + [
        "-filter_complex", fc, "-map", "[out]", "-ar", "48000", "-ac", "2", str(out_wav)
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(cmd, capture_output=True, text=True, creationflags=creationflags)
    if p.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 0:
        return out_wav
    return None
