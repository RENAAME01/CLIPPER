"""Preset for Hinglish / Hindi faceless-shorts videos using Gemini 3.8 Flash TTS (Puck).
Natural Indian explainer storytelling voice, matching test_hindi_puck.wav.
Uses Single-Request Full Script Batching + Whisper Auto-Alignment to eliminate quota limits!

Usage:
  powershell -File scripts/voice_puck.ps1 <project-folder-or-name>
  python scripts/voice_puck.py <project-folder-or-name>
"""
import os, sys, json, base64, re, time, urllib.request, shutil
from pathlib import Path
import numpy as np

def fetch_full_script_tts(url, full_text, cache_path):
    if cache_path.exists():
        return cache_path.read_bytes()

    models_to_try = [
        ('gemini-3.8-flash-tts', True),
        ('gemini-3.1-flash-tts-preview', False),
    ]

    for model_name, use_annotations in models_to_try:
        content_obj = {'type': 'text', 'text': full_text}
        if use_annotations:
            content_obj['annotations'] = [{'type': 'speech_metadata', 'style': 'engaging storytelling with suspense and clear emotion'}]

        payload = {
            'model': model_name,
            'input': [{
                'type': 'user_input',
                'content': [content_obj]
            }],
            'response_format': {'type': 'audio'},
            'generation_config': {
                'speech_config': [{'voice': 'Puck'}]
            }
        }

        for attempt in range(5):
            try:
                req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(req) as resp:
                    res = json.loads(resp.read().decode())
                    audio_b64 = None
                    for st in res.get('steps', []):
                        for c in st.get('content', []):
                            if c.get('type') == 'audio':
                                audio_b64 = c.get('data')
                                break
                        if audio_b64: break

                    if audio_b64:
                        raw_bytes = base64.b64decode(audio_b64)
                        cache_path.write_bytes(raw_bytes)
                        return raw_bytes
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    wait_s = 10 + attempt * 5
                    print(f"Model {model_name} 429. Retrying in {wait_s}s...", flush=True)
                    time.sleep(wait_s)
                else:
                    time.sleep(3)
            except Exception as e:
                print(f"Attempt {attempt} error: {e}. Retrying...", flush=True)
                time.sleep(3)

    raise RuntimeError("Failed to generate narration audio from Gemini TTS.")

def main():
    target = sys.argv[1] if len(sys.argv) > 1 else '.'
    P = Path(target)
    if not P.exists():
        cand = Path.home() / 'faceless-shorts' / target
        if cand.exists(): P = cand
        else:
            print(f"Error: Project folder '{target}' not found.")
            sys.exit(1)

    key = os.environ.get('GEMINI_API_KEY')
    if not key:
        print('Error: GEMINI_API_KEY is not set in environment.')
        sys.exit(1)

    url = f'https://generativelanguage.googleapis.com/v1beta/interactions?key={key}'
    script_path = P / 'script.json'
    if not script_path.exists():
        print(f"Error: {script_path} not found.")
        sys.exit(1)

    S = json.loads(script_path.read_text(encoding='utf-8'))
    data_dir = P / 'data'
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = data_dir / 'tts_cache'
    cache_dir.mkdir(parents=True, exist_ok=True)

    orig_lines = S['lines']
    print(f"\n[Voice Preset: Puck] Synthesizing {len(orig_lines)} lines in ONE single request...", flush=True)

    full_text = ' ... '.join(ln.get('spoken', ln['text']) for ln in orig_lines)
    full_cache = cache_dir / 'full_narration_puck.wav'
    raw_audio = fetch_full_script_tts(url, full_text, full_cache)

    narration_wav = data_dir / 'narration.wav'
    narration_wav.write_bytes(raw_audio)
    total_audio_dur = round((len(raw_audio) - 44) / (24000 * 2), 2)
    print(f"[OK] Received {total_audio_dur}s narration audio in 1 request!", flush=True)

    print("Aligning timestamps with Whisper...", flush=True)
    from faster_whisper import WhisperModel
    model = WhisperModel('small', device='cpu', compute_type='int8')
    segments, _ = model.transcribe(str(narration_wav), language='hi', word_timestamps=True)
    seg_list = list(segments)

    norm = lambda w: re.sub(r'[^a-zA-Z0-9]+', '', w.lower())
    lines_out = []

    if len(seg_list) == len(orig_lines):
        for i, (orig, seg) in enumerate(zip(orig_lines, seg_list)):
            lines_out.append({
                'i': i,
                'text': orig['text'],
                'spoken': orig.get('spoken', orig['text']),
                'caps': orig.get('caps', ''),
                'start': round(seg.start, 3),
                'end': round(seg.end, 3)
            })
    else:
        for i, orig in enumerate(orig_lines):
            if i < len(seg_list):
                st = round(seg_list[i].start, 3)
                en = round(seg_list[i].end, 3)
            else:
                st = round(lines_out[-1]['end'] + 0.2, 3)
                en = round(st + 3.0, 3)
            lines_out.append({
                'i': i,
                'text': orig['text'],
                'spoken': orig.get('spoken', orig['text']),
                'caps': orig.get('caps', ''),
                'start': st,
                'end': en
            })

    total_dur = round(lines_out[-1]['end'] + S.get('outro', 1.0), 3)
    (data_dir / 'lines.json').write_text(json.dumps({'duration': total_dur, 'lines': lines_out}, indent=1, ensure_ascii=False), encoding='utf-8')

    # Build words.json
    words = []
    for i, ln in enumerate(lines_out):
        toks = [w for w in ln['text'].split() if norm(w)]
        wts = [len(norm(w)) + 2.5 + (2.5 if w.endswith(',') else 4.5 if re.search(r'[.?!]$', w) and k < len(toks) - 1 else 0) for k, w in enumerate(toks)]
        lo, hi = ln['start'], ln['end']
        c_time = lo
        tot = sum(wts) if sum(wts) > 0 else 1.0
        for w, wt in zip(toks, wts):
            d = (hi - lo) * wt / tot
            speak = d - (hi - lo) * (wt - len(norm(w)) - 2.5) / tot
            words.append({'w': w, 'line': i, 's': round(c_time, 3), 'e': round(c_time + speak * 0.92, 3)})
            c_time += d

    (data_dir / 'words.json').write_text(json.dumps(words, indent=1, ensure_ascii=False), encoding='utf-8')
    (data_dir / 'words.txt').write_text('\n'.join(f"{w['s']:7.2f} {w['e']:7.2f}  L{w['line']:<2d} {w['w']}" for w in words), encoding='utf-8')

    S['voice'] = 'gemini_puck_hindi'
    script_path.write_text(json.dumps(S, indent=1, ensure_ascii=False), encoding='utf-8')

    print(f"[OK] data/narration.wav ({total_dur}s, Gemini Puck preset) generated in 1 request.")
    print(f"[OK] Aligned {len(lines_out)} lines and {len(words)} words into data/lines.json and data/words.json\n")

if __name__ == '__main__':
    main()
