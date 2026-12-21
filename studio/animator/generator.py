"""2D & 3D Procedural Short Video Generator Engine.
Combines Gemini Flash TTS (Puck), Faster-Whisper subtitle alignment,
Canvas 2D / Three.js 3D WebGL rendering via Headless Chrome, and FFmpeg.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .. import ai, brain, config, ctx, jobs, safe

ANIMATOR_DIR = Path(__file__).resolve().parent
STYLES_DIR = ANIMATOR_DIR / "styles"
SCRIPTS_DIR = ANIMATOR_DIR / "scripts"

ANIM_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "hook": {"type": "string"},
        "description": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
        "topic": {"type": "string"},
        "music": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "spoken": {"type": "string"},
                    "caps": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["text", "caps"],
            },
        },
    },
    "required": ["title", "lines"],
}

# Dedicated python environment holding numpy, scipy, faster-whisper, kokoro
PYTHON_EXE = (
    Path(r"C:\Users\knegi\.faceless-shorts\venv\Scripts\python.exe")
    if Path(r"C:\Users\knegi\.faceless-shorts\venv\Scripts\python.exe").exists()
    else Path(sys.executable)
)

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
CHROME_PATH = next((p for p in CHROME_CANDIDATES if Path(p).exists()), "chrome")

STYLES = {
    "deep-dive": {
        "id": "deep-dive",
        "name": "Deep Dive 3D",
        "tagline": "Zack D. Films 3D anatomy, biology & 'what happens if' science explainers",
        "type": "3D WebGL (Three.js)",
        "best_for": "Science, medical, biology, human body explainers",
        "icon": "dna",
        "badge": "Popular 3D",
    },
    "inside-out": {
        "id": "inside-out",
        "name": "Inside Out 2D",
        "tagline": "Punchy flat 2D cartoon anatomy, dynamic badges, calendar drops & medical myths",
        "type": "2D Vector (Canvas)",
        "best_for": "Lighthearted 2D explainers, science myths & everyday facts",
        "icon": "zap",
        "badge": "Fast 2D",
    },
    "night-file": {
        "id": "night-file",
        "name": "Night File 3D",
        "tagline": "Moody dark 3D rooms, single-source light, glowing red subject & case files",
        "type": "3D WebGL (Three.js)",
        "best_for": "Unsolved mysteries, true crime, horror & eerie historical legends",
        "icon": "eye",
        "badge": "Mystery / Horror",
    },
    "stick-story": {
        "id": "stick-story",
        "name": "Stick Story",
        "tagline": "Minimalist expressive stick-figure 2D animation, big acting eyes & step cards",
        "type": "2D Vector (Canvas)",
        "best_for": "Survival tips, life hacks, safety guides & emergency what-ifs",
        "icon": "shield",
        "badge": "Life Hacks / Survival",
    },
    "paper-atlas": {
        "id": "paper-atlas",
        "name": "Paper Atlas",
        "tagline": "Vintage textured cut-paper maps, crimson route arrows & wax seal stamps",
        "type": "2D Paper Craft",
        "best_for": "History, famous battles, geography, conquests & how cities were built",
        "icon": "globe",
        "badge": "History / Maps",
    },
    "tall-tale": {
        "id": "tall-tale",
        "name": "Tall Tale 3D",
        "tagline": "Flat 2D cartoon characters in a continuous sunny 3D stylized town world",
        "type": "2D / 3D Hybrid",
        "best_for": "Funny real-life stories, bizarre scams, clever loopholes & hilarious anecdotes",
        "icon": "smile",
        "badge": "Funny Stories",
    },
}


def get_styles_list():
    return list(STYLES.values())


def _set(job, **kw):
    with jobs._lock:
        job.update(kw)
    jobs.save(job)


def generate_script_prompt(topic: str, style_id: str, language: str, duration: int = 60) -> dict:
    """Uses Gemini to generate structured script.json tailored for vertical shorts."""
    style_info = STYLES.get(style_id, STYLES["inside-out"])
    dur = int(duration or 60)
    if dur <= 35:
        target_time = "30-35 second"
        line_count = "8 to 10 lines total"
    elif dur <= 65:
        target_time = "55-60 second (Standard YouTube Short / Reel)"
        line_count = "15 to 18 lines total"
    elif dur <= 95:
        target_time = "80-90 second (Deep Explainer)"
        line_count = "22 to 26 lines total"
    else:
        target_time = "110-120 second / 2-minute (Full Detailed Explainer)"
        line_count = "28 to 35 lines total"

    is_hindi = language in ("hi", "hinglish", "hindi")
    if is_hindi:
        lang_rule = "LANGUAGE: Hindi / Hinglish. Write 'spoken' in natural conversational Devanagari Hindi for TTS pronunciation (e.g. 'अगर आप अपनी सांस रोक लें तो क्या होगा?'). Write 'caps' in uppercase Roman Hinglish with exactly one starred *word per segment for caption highlighting (e.g. 'AGAR AAP | APNI *SAANS | ROK LEIN'). Write 'text' in Roman Hinglish."
        text_sample = "Roman Hinglish narration"
        spoken_line = '"spoken": "Devanagari Hindi narration for TTS",'
    else:
        lang_rule = "LANGUAGE: English. Write 'text' in natural conversational English. Write 'caps' with exactly one starred *word per segment for dynamic subtitles (e.g. 'WHAT *HAPPENS | IF YOU *SWALLOW | YOUR *GUM?')."
        text_sample = "English narration"
        spoken_line = ""

    prompt = f"""You are an elite YouTube Shorts and Instagram Reels video scriptwriter and director.
Create a captivating {target_time} vertical short video script on the topic: "{topic}".
Style: {style_info['name']} ({style_info['best_for']}).

Rules for the script:
1. Pacing: High retention, fast viral hook in the first 2 seconds, rising tension/curiosity across scenes, and a punchy climax with call to action.
2. {line_count}. Each line is a single cut/beat of 2-4 seconds.
3. {lang_rule}
4. Generate:
   - 'title': Catchy title for YouTube Shorts / Reels with emoji (e.g. "What Happens If You Swallow Gum? 🍬")
   - 'hook': Bold uppercase on-screen hook with emoji (e.g. "CAN GUM STAY IN YOUR STOMACH 7 YEARS? 😱")
   - 'description': Engaging 3-4 sentence description explaining the facts/story with hashtags.
   - 'hashtags': 5 to 8 high-reach hashtags (e.g. ["shorts", "facts", "science", "viral", "explore"]).
5. Music: choose one from: "tension", "bed", "chase", "dramatic".

Return ONLY a valid JSON object matching this schema:
{{
  "title": "Catchy title with emoji",
  "hook": "BOLD HOOK FOR VIDEO 😱",
  "description": "Engaging description explaining the story and facts...",
  "hashtags": ["shorts", "viral", "facts"],
  "topic": "{topic}",
  "music": "tension",
  "lead": 0.35,
  "outro": 1.0,
  "sources": ["Fact source 1", "Fact source 2"],
  "lines": [
    {{
      "text": "{text_sample}",
      {spoken_line}
      "caps": "SEGMENT 1 | *HIGHLIGHTED SEGMENT 2",
      "note": "Visual description of what appears in this animation cut"
    }}
  ]
}}"""

    out, model, tokens = brain.ask_ai(prompt, schema=ANIM_SCHEMA, purpose="2D/3D Short Script")
    return out


def patch_timing_file(proj_dir: Path):
    """Makes src/core/timing.js resilient so missing word prefixes don't crash rendering."""
    timing_file = proj_dir / "src" / "core" / "timing.js"
    if not timing_file.exists():
        return
    content = timing_file.read_text(encoding="utf-8")
    # Replace throw with safe fallback midpoint
    target = 'if (!hit) throw new Error(`word "${word}" not found'
    if target in content:
        replacement = """if (!hit) {
    const l = T.lines[line != null ? line : 0];
    return l ? l.start + (l.end - l.start) * 0.5 : 0;
  }
  // fallback original: if (!hit) throw new Error(`word "${word}" not found"""
        content = content.replace(target, replacement, 1)
        timing_file.write_text(content, encoding="utf-8")


def adapt_shots_to_lines(proj_dir: Path, lines: list):
    """Adapts src/shots.js cuts dynamically so every line has a corresponding cut."""
    shots_file = proj_dir / "src" / "shots.js"
    if not shots_file.exists():
        return
    text = shots_file.read_text(encoding="utf-8")
    # Add a safety bounds check in buildShots if needed
    # Usually the example has S01 to S11.
    # If the new script has fewer or more lines, ensure cuts don't request out-of-range lines:
    safe_cut = "const cut = (i) => (i === 0 ? 0 : (T.lines[i] ? L(i) - 0.08 : (T.dur || 30) * (i / 10)));"
    if "const cut = (i) => (i === 0 ? 0 : L(i) - 0.08);" in text:
        text = text.replace("const cut = (i) => (i === 0 ? 0 : L(i) - 0.08);", safe_cut)
        shots_file.write_text(text, encoding="utf-8")


def run_job(job: dict):
    """Background runner for 2D/3D animator jobs."""
    job_id = job["id"]
    d = Path(job["dir"])
    opts = job.get("options", {})
    topic = job.get("title") or opts.get("topic") or "Explainer Short"
    style_id = opts.get("style") or "inside-out"
    if style_id not in STYLES:
        style_id = "inside-out"
    voice = opts.get("voice") or "puck"
    language = opts.get("language") or "hi"
    user_script = opts.get("script_text")
    target_duration = int(opts.get("duration") or 60)

    t0 = time.time()
    _set(job, status="running", stage="Setting up 2D/3D project workspace", progress=0.05)

    proj_dir = d / "project"
    clips_dir = d / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy style example project into job dir
    style_src = STYLES_DIR / style_id / "example"
    if not style_src.exists():
        raise RuntimeError(f"Style template not found for '{style_id}'")

    if proj_dir.exists():
        shutil.rmtree(proj_dir)
    shutil.copytree(style_src, proj_dir)
    (proj_dir / "renders").mkdir(exist_ok=True)
    (proj_dir / "review").mkdir(exist_ok=True)

    patch_timing_file(proj_dir)

    # 2. Generate or apply script.json
    _set(job, stage="Writing script & visual scene timeline with AI...", progress=0.15)
    if user_script and isinstance(user_script, dict) and "lines" in user_script:
        script_data = user_script
    elif user_script and isinstance(user_script, str) and user_script.strip().startswith("{"):
        try:
            script_data = json.loads(user_script)
        except Exception:
            script_data = generate_script_prompt(topic, style_id, language, duration=target_duration)
    else:
        script_data = generate_script_prompt(topic, style_id, language, duration=target_duration)

    # Save title to job
    if script_data.get("title"):
        _set(job, title=script_data["title"])

    (proj_dir / "script.json").write_text(json.dumps(script_data, indent=2, ensure_ascii=False), encoding="utf-8")
    adapt_shots_to_lines(proj_dir, script_data.get("lines", []))

    # 3. Voice generation & timestamp alignment
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    key = ai.key() or os.environ.get("GEMINI_API_KEY", "")
    if key:
        env["GEMINI_API_KEY"] = key
    env["CHROME"] = CHROME_PATH

    if voice == "puck" or language in ("hi", "hindi", "hinglish"):
        _set(job, stage="Synthesizing narration with Gemini Puck & aligning subtitles...", progress=0.35)
        puck_script = SCRIPTS_DIR / "voice_puck.py"
        cmd = [str(PYTHON_EXE), str(puck_script), str(proj_dir)]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=str(ANIMATOR_DIR))
        if proc.returncode != 0:
            raise RuntimeError(f"Puck TTS error: {proc.stderr or proc.stdout}")
    else:
        _set(job, stage="Synthesizing voiceover with Kokoro & Whisper...", progress=0.35)
        voice_script = SCRIPTS_DIR / "voice.py"
        words_script = SCRIPTS_DIR / "words.py"
        proc = subprocess.run([str(PYTHON_EXE), str(voice_script), str(proj_dir)], env=env, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"Voice generation error: {proc.stderr or proc.stdout}")
        proc = subprocess.run([str(PYTHON_EXE), str(words_script), str(proj_dir)], env=env, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"Whisper alignment error: {proc.stderr or proc.stdout}")

    # 4. Generate sound cues and mix audio
    _set(job, stage="Synthesizing sound effects & mixing master audio track...", progress=0.55)
    capture_script = proj_dir / "tools" / "capture.mjs"
    mix_script = proj_dir / "tools" / "mix.py"

    # node tools/capture.mjs cues
    proc = subprocess.run(["node", str(capture_script), "cues"], env=env, capture_output=True, text=True, cwd=str(proj_dir))
    if proc.returncode != 0:
        raise RuntimeError(f"Audio cues generation failed: {proc.stderr or proc.stdout}")

    # python tools/mix.py .
    proc = subprocess.run([str(PYTHON_EXE), str(mix_script), "."], env=env, capture_output=True, text=True, cwd=str(proj_dir))
    if proc.returncode != 0:
        raise RuntimeError(f"Audio mixing failed: {proc.stderr or proc.stdout}")

    # 5. Render 1080x1920 video with Headless Chrome & FFmpeg
    _set(job, stage="Rendering 1080x1920 animation frames with Chrome & FFmpeg...", progress=0.7)
    out_rel = "renders/clip01.mp4"
    proc = subprocess.run(["node", str(capture_script), "video", out_rel], env=env, capture_output=True, text=True, cwd=str(proj_dir))
    if proc.returncode != 0:
        raise RuntimeError(f"Video rendering failed: {proc.stderr or proc.stdout}")

    rendered_mp4 = proj_dir / out_rel
    if not rendered_mp4.exists():
        raise RuntimeError(f"Rendered video not found at {rendered_mp4}")

    # Move to clips directory
    final_clip = clips_dir / "clip01.mp4"
    shutil.copy2(rendered_mp4, final_clip)

    # 6. Generate thumbnail clip01.jpg
    _set(job, stage="Generating thumbnail & finalizing export...", progress=0.92)
    final_thumb = clips_dir / "clip01.jpg"
    thumb_cmd = [
        "ffmpeg", "-y", "-ss", "00:00:01.5", "-i", str(final_clip),
        "-vframes", "1", "-q:v", "2", str(final_thumb)
    ]
    subprocess.run(thumb_cmd, capture_output=True)

    # Copy to job root thumb.jpg so job head displays it
    job_thumb = d / "thumb.jpg"
    if final_thumb.exists():
        try:
            shutil.copy2(final_thumb, job_thumb)
        except Exception:
            pass

    # Read duration from lines.json
    duration = 35.0
    lines_json = proj_dir / "data" / "lines.json"
    if lines_json.exists():
        try:
            lj = json.loads(lines_json.read_text(encoding="utf-8"))
            duration = round(float(lj.get("duration", 35.0)), 2)
        except Exception:
            pass

    # Build description & hashtags
    tags = script_data.get("hashtags") or ["shorts", "viral", "facts", "ai"]
    tags_clean = [t.lstrip("#") for t in tags]
    tags_str = " ".join("#" + t for t in tags_clean)
    desc_base = script_data.get("description") or topic
    full_desc = f"{desc_base}\n\n{tags_str}" if tags_str not in desc_base else desc_base

    clip_title = script_data.get("title") or job.get("title") or topic
    clip_hook = script_data.get("hook") or clip_title

    # Update job clip
    clip_obj = {
        "id": "clip01",
        "file": "clip01.mp4",
        "cover": "clip01.jpg",
        "cut_file": "clip01.mp4",
        "name": "clip01.mp4",
        "title": clip_title,
        "hook": clip_hook,
        "description": full_desc,
        "hashtags": tags_clean,
        "score": 96,
        "category": "story",
        "start": 0.0,
        "end": duration,
        "duration": duration,
        "status": "done",
        "version": 1,
        "layout": "9:16",
        "style": style_id,
        "src": str(final_clip),
        "made_at": time.time(),
    }

    _set(
        job,
        status="done",
        stage="Done",
        progress=1.0,
        duration=duration,
        thumb=True,
        title=clip_title,
        clips=[clip_obj],
        took=round(time.time() - t0),
    )

    try:
        from .. import notices
        notices.add(
            job.get("user"),
            "clips",
            f"1 2D/3D Short ready: {job.get('title') or topic}",
            job.get("title") or topic,
            "/app/animator",
        )
    except Exception:
        pass
