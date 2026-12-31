#!/data/data/com.termux/files/usr/bin/python3
import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
HISTORY_FILE = BASE_DIR / "freq_history.json"
WORK_DIR = BASE_DIR / "freq_build"
WORK_DIR.mkdir(exist_ok=True)

DURATION_SEC = 1800  # 30 minutes


def load_history() -> list:
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def save_history(history: list):
    HISTORY_FILE.write_text(json.dumps(history, indent=2), encoding="utf-8")


def send_telegram(msg: str):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg},
            timeout=15,
        )
    except Exception:
        pass


def extract_json(text) -> dict:
    if isinstance(text, dict):
        return text
    text = str(text).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"No JSON found in AI response: {text[:200]}")
    return json.loads(m.group(0))


# --- Clean Telegram Run Reporter ---
_RUN_LOG = {"script": [], "bg": [], "thumb": []}

def _reset_run_log():
    _RUN_LOG["script"].clear()
    _RUN_LOG["bg"].clear()
    _RUN_LOG["thumb"].clear()

def _log_step(stage: str, provider: str, ok: bool, detail: str = ""):
    icon = "✅" if ok else "❌"
    suffix = f" ({detail})" if detail else ""
    _RUN_LOG[stage].append(f"• {provider}: {icon} {'OK' if ok else 'FAIL'}{suffix}")

def _format_run_report(header: str, extra_lines: list = None) -> str:
    lines = [header]
    if extra_lines:
        lines.append("")
        lines.extend(extra_lines)
    if _RUN_LOG["script"]:
        lines.append("\n🧠 Script / Concept:")
        lines.extend(_RUN_LOG["script"])
    if _RUN_LOG["bg"]:
        lines.append("\n🖼 Background Image:")
        lines.extend(_RUN_LOG["bg"])
    if _RUN_LOG["thumb"]:
        lines.append("\n🏷 Thumbnail (4K):")
        lines.extend(_RUN_LOG["thumb"])
    return "\n".join(lines)

def send_tg_raw(text: str):
    tok = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not tok or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as e:
        print(f"[TG] Failed to send: {e}")


def ask_ai_for_concept(history: list) -> dict:
    today = datetime.now().strftime("%B %d, %Y")
    past = [f"- {h.get('id', h.get('title'))}: {h.get('title')}" for h in history[-40:]]
    past_text = "\n".join(past) if past else "None yet."

    prompt = f"""You are a YouTube channel producer.
Today's date is {today}.
Pick ONE fresh, distinct video concept NOT already in the history below.
Already used (DO NOT REPEAT):
{past_text}

Return ONLY valid JSON with keys:
{{
  "id": "unique_short_slug",
  "title": "SEO YouTube Title (max 90 chars)",
  "description": "2-3 sentence description + hashtags",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],
  "label": "Short bold label on screen",
  "thumb_badge": "Big top thumbnail badge (e.g. '30 MIN' or '25 MIN')",
  "duration_min": 30,
  "audio_type": "brown" | "pink" | "tone",
  "freq_hz": 432,
  "image_prompt": "16:9 widescreen atmospheric minimalist visual prompt, no text, no letters, no numbers, no watermark"
}}"""

    # 1. Gemini
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={gemini_key}"
            r = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=45)
            if r.ok:
                txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                _log_step("script", "Gemini", True)
                return extract_json(txt)
            _log_step("script", "Gemini", False, f"HTTP {r.status_code}")
            print(f"[AI] Gemini {r.status_code}: {r.text[:150]}")
        except Exception as e:
            _log_step("script", "Gemini", False, str(e)[:40])
            print(f"[AI] Gemini failed: {e}")

    # 2a. OpenAI (optional)
    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        try:
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}"},
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": prompt}], "temperature": 0.9},
                timeout=45,
            )
            if r.ok:
                _log_step("script", "OpenAI", True)
                return extract_json(r.json()["choices"][0]["message"]["content"])
            _log_step("script", "OpenAI", False, f"HTTP {r.status_code}")
        except Exception as e:
            _log_step("script", "OpenAI", False, str(e)[:40])

    # 2b. Groq
    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {groq_key}"},
                json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": prompt}], "temperature": 0.9},
                timeout=45,
            )
            if r.ok:
                _log_step("script", "Groq", True)
                return extract_json(r.json()["choices"][0]["message"]["content"])
            _log_step("script", "Groq", False, f"HTTP {r.status_code}")
        except Exception as e:
            _log_step("script", "Groq", False, str(e)[:40])

    # 3. Cloudflare Workers AI
    cf_acc = os.environ.get("CF_ACCOUNT_ID")
    cf_tok = os.environ.get("CF_API_TOKEN")
    if cf_acc and cf_tok:
        try:
            r = requests.post(
                f"https://api.cloudflare.com/client/v4/accounts/{cf_acc}/ai/run/@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                headers={"Authorization": f"Bearer {cf_tok}"},
                json={"messages": [{"role": "user", "content": prompt}]},
                timeout=60,
            )
            if r.ok:
                _log_step("script", "Cloudflare", True)
                return extract_json(r.json()["result"]["response"])
            _log_step("script", "Cloudflare", False, f"HTTP {r.status_code}")
        except Exception as e:
            _log_step("script", "Cloudflare", False, str(e)[:40])

    # 4. Pollinations.ai
    pol_key = os.environ.get("POLLINATIONS_API_KEY")
    try:
        headers = {"Authorization": f"Bearer {pol_key}"} if pol_key else {}
        r = requests.post(
            "https://gen.pollinations.ai/v1/chat/completions",
            headers=headers,
            json={"model": "openai", "messages": [{"role": "user", "content": prompt}]},
            timeout=60,
        )
        if r.ok:
            _log_step("script", "Pollinations", True)
            return extract_json(r.json()["choices"][0]["message"]["content"])
        _log_step("script", "Pollinations", False, f"HTTP {r.status_code}")
    except Exception as e:
        _log_step("script", "Pollinations", False, str(e)[:40])

    raise RuntimeError("All text AI providers failed")


def generate_image(prompt: str, out_path: Path):
    from urllib.parse import quote

    # 1. Cloudflare Workers AI
    cf_acc = os.environ.get("CF_ACCOUNT_ID")
    cf_tok = os.environ.get("CF_API_TOKEN")
    if cf_acc and cf_tok:
        try:
            url = f"https://api.cloudflare.com/client/v4/accounts/{cf_acc}/ai/run/@cf/black-forest-labs/flux-1-schnell"
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {cf_tok}"},
                json={"prompt": prompt[:500], "steps": 4},
                timeout=90,
            )
            if r.ok:
                out_path.write_bytes(base64.b64decode(r.json()["result"]["image"]))
                _log_step("bg", "Cloudflare", True, f"{out_path.stat().st_size // 1024} KB")
                return
            _log_step("bg", "Cloudflare", False, f"HTTP {r.status_code}")
        except Exception as e:
            _log_step("bg", "Cloudflare", False, str(e)[:40])

    # 2. Pollinations.ai
    pol_key = os.environ.get("POLLINATIONS_API_KEY")
    try:
        headers = {"Authorization": f"Bearer {pol_key}"} if pol_key else {}
        url = f"https://gen.pollinations.ai/image/{quote(prompt[:400])}?width=1280&height=720&nologo=true"
        r = requests.get(url, headers=headers, timeout=90)
        if r.ok and r.headers.get("content-type", "").startswith("image/"):
            out_path.write_bytes(r.content)
            _log_step("bg", "Pollinations", True, f"{out_path.stat().st_size // 1024} KB")
            return
        _log_step("bg", "Pollinations", False, f"HTTP {r.status_code}")
    except Exception as e:
        _log_step("bg", "Pollinations", False, str(e)[:40])

    # 3. FFmpeg gradient fallback
    res = subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "gradients=s=1920x1080:c0=#101828:c1=#2E1A47:c2=#0F2027:c3=#1D2B64:d=1", "-frames:v", "1", "-q:v", "2", str(out_path)],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=#141E30:s=1920x1080:d=1", "-frames:v", "1", "-q:v", "2", str(out_path)], check=True)
    _log_step("bg", "FFmpeg gradient", True, "fallback")


def escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def build_video(concept: dict, img_path: Path, out_path: Path):
    audio_type = concept.get("audio_type", "sine")
    freq = float(concept.get("freq_hz") or 432)
    beat = float(concept.get("beat_hz") or 10)
    noise_color = concept.get("noise_color") or "brown"
    if noise_color not in ("brown", "pink", "white"):
        noise_color = "brown"

    label = escape_drawtext(concept.get("label", concept.get("title", "30 Minutes")))

    # Audio filter / source
    if audio_type == "noise":
        audio_input = f"anoisesrc=color={noise_color}:d={DURATION_SEC}:a=0.18"
        audio_filter = "[1:a]afade=t=in:st=0:d=3,afade=t=out:st=1796:d=4[a]"
    elif audio_type == "binaural":
        f_left = freq
        f_right = freq + (beat if beat > 0 else 8)
        audio_input = (
            f"sine=frequency={f_left}:duration={DURATION_SEC}:sample_rate=44100[l];"
            f"sine=frequency={f_right}:duration={DURATION_SEC}:sample_rate=44100[r];"
            f"[l][r]amerge=inputs=2,volume=0.18,afade=t=in:st=0:d=3,afade=t=out:st=1796:d=4"
        )
        audio_filter = None
    elif audio_type == "timer":
        audio_input = f"anoisesrc=color=brown:d={DURATION_SEC}:a=0.10"
        audio_filter = "[1:a]afade=t=in:st=0:d=3,afade=t=out:st=1796:d=4[a]"
    else:  # sine
        audio_input = f"sine=frequency={freq}:duration={DURATION_SEC}:sample_rate=44100"
        audio_filter = "[1:a]volume=0.18,afade=t=in:st=0:d=3,afade=t=out:st=1796:d=4[a]"

    # Video filter: scale/crop 16:9 + darken slightly + centered label (+ countdown if timer)
    vf = (
        f"scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,"
        f"eq=brightness=-0.12:saturation=0.95,"
        f"drawtext=text='{label}':fontcolor=white:fontsize=64:"
        f"x=(w-text_w)/2:y=(h-text_h)/2-40:shadowcolor=black@0.7:shadowx=3:shadowy=3"
    )
    if audio_type == "timer":
        vf += (
            f",drawtext=text='%{{eif\\:floor((1800-t)/60)\\:d\\:2}}\\:%{{eif\\:mod(1800-t\\,60)\\:d\\:2}}':"
            f"fontcolor=white@0.92:fontsize=110:"
            f"x=(w-text_w)/2:y=(h-text_h)/2+60:shadowcolor=black@0.7:shadowx=3:shadowy=3"
        )

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-framerate", "1", "-i", str(img_path),
        "-f", "lavfi", "-i", audio_input,
    ]
    if audio_filter:
        cmd += ["-filter_complex", f"[0:v]{vf}[v];{audio_filter}", "-map", "[v]", "-map", "[a]"]
    else:
        cmd += ["-vf", vf, "-map", "0:v", "-map", "1:a"]

    cmd += [
        "-t", str(DURATION_SEC),
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(out_path),
    ]

    print("[FFMPEG] Rendering 30-minute 16:9 video...")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg failed:\n{res.stderr[-1200:]}")
    print(f"[FFMPEG] Done: {out_path} ({out_path.stat().st_size / (1024*1024):.1f} MB)")


def get_access_token() -> str:
    r = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": os.environ["YT_CLIENT_ID"],
            "client_secret": os.environ["YT_CLIENT_SECRET"],
            "refresh_token": os.environ["YT_REFRESH_TOKEN"],
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def _compress_thumb_4k(src_path: Path, thumb_path: Path, vf: str = None):
    if vf is None:
        vf = "scale=3840:2160:force_original_aspect_ratio=increase:flags=lanczos,crop=3840:2160"
    for q in (2, 4, 6, 8, 11):
        cmd = [
            "ffmpeg", "-y", "-i", str(src_path),
            "-vf", vf, "-frames:v", "1", "-q:v", str(q),
            str(thumb_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError("Thumbnail FFmpeg failed: " + res.stderr[-800:])
        size_mb = thumb_path.stat().st_size / (1024 * 1024)
        if size_mb <= 1.95:
            break
    print(f"[THUMB] Saved 4K {thumb_path} ({thumb_path.stat().st_size // 1024} KB, q={q})")


def build_thumbnail(concept: dict, img_path: Path, thumb_path: Path):
    from urllib.parse import quote

    raw_label = concept.get("label", concept.get("title", "VIDEO"))
    raw_badge = concept.get("thumb_badge") or (f"{concept.get('duration_min')} MIN" if concept.get("duration_min") else "30 MIN")
    badge = escape_drawtext(str(raw_badge))
    label = escape_drawtext(str(raw_label).upper())

    thumb_prompt = (
        f"Ultra-high-contrast 16:9 YouTube thumbnail artwork. "
        f"Background: {concept.get('image_prompt', concept.get('title', 'calm atmospheric space'))}. "
        f"Giant bold centered text reading '{raw_badge}' in golden yellow above "
        f"'{raw_label}' in huge clean white letters with strong dark drop shadow. Cinematic lighting, no watermark."
    )
    raw_thumb = thumb_path.with_name("thumb_raw.png")

    # 1. Cloudflare Workers AI
    cf_acc = os.environ.get("CF_ACCOUNT_ID")
    cf_tok = os.environ.get("CF_API_TOKEN")
    if cf_acc and cf_tok:
        try:
            url = f"https://api.cloudflare.com/client/v4/accounts/{cf_acc}/ai/run/@cf/black-forest-labs/flux-1-schnell"
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {cf_tok}"},
                json={"prompt": thumb_prompt[:500], "steps": 4},
                timeout=90,
            )
            if r.ok:
                raw_thumb.write_bytes(base64.b64decode(r.json()["result"]["image"]))
                _compress_thumb_4k(raw_thumb, thumb_path)
                _log_step("thumb", "Cloudflare", True, "4K")
                return
            _log_step("thumb", "Cloudflare", False, f"HTTP {r.status_code}")
        except Exception as e:
            _log_step("thumb", "Cloudflare", False, str(e)[:40])

    # 2. Pollinations.ai
    pol_key = os.environ.get("POLLINATIONS_API_KEY")
    try:
        headers = {"Authorization": f"Bearer {pol_key}"} if pol_key else {}
        url = f"https://gen.pollinations.ai/image/{quote(thumb_prompt[:400])}?width=1280&height=720&nologo=true"
        r = requests.get(url, headers=headers, timeout=90)
        if r.ok and r.headers.get("content-type", "").startswith("image/"):
            raw_thumb.write_bytes(r.content)
            _compress_thumb_4k(raw_thumb, thumb_path)
            _log_step("thumb", "Pollinations", True, "4K")
            return
        _log_step("thumb", "Pollinations", False, f"HTTP {r.status_code}")
    except Exception as e:
        _log_step("thumb", "Pollinations", False, str(e)[:40])

    # 3. Classic FFmpeg 4K fallback over bg.jpg
    vf = (
        "scale=3840:2160:force_original_aspect_ratio=increase:flags=lanczos,crop=3840:2160,"
        "unsharp=5:5:0.8:3:3:0.4,"
        "eq=brightness=-0.18:contrast=1.18:saturation=1.2,"
        f"drawtext=text='{badge}':fontcolor=0xFFD54F:fontsize=240:"
        "x=(w-text_w)/2:y=(h-text_h)/2-270:shadowcolor=black@0.9:shadowx=10:shadowy=10,"
        f"drawtext=text='{label}':fontcolor=white:fontsize=310:"
        "x=(w-text_w)/2:y=(h-text_h)/2+60:shadowcolor=black@0.92:shadowx=12:shadowy=12"
    )
    _compress_thumb_4k(img_path, thumb_path, vf)
    _log_step("thumb", "FFmpeg 4K", True, "fallback")


def upload_thumbnail(video_id: str, thumb_path: Path, token: str):
    url = f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={video_id}&uploadType=media"
    with thumb_path.open("rb") as f:
        r = requests.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "image/jpeg"},
            data=f,
            timeout=60,
        )
    if not r.ok:
        raise RuntimeError(f"Thumbnail upload failed ({r.status_code}): {r.text}")
    print(f"[THUMB] Uploaded thumbnail for {video_id}")


def upload_to_youtube(video_path: Path, concept: dict, thumb_path: Path = None) -> str:
    token = get_access_token()
    meta = {
        "snippet": {
            "title": concept["title"][:100],
            "description": concept["description"],
            "tags": concept.get("tags", []),
            "categoryId": "10",  # Music
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }
    init_res = requests.post(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(video_path.stat().st_size),
        },
        data=json.dumps(meta),
        timeout=30,
    )
    if not init_res.ok:
        raise RuntimeError(f"YouTube init failed ({init_res.status_code}): {init_res.text}")
    upload_url = init_res.headers["Location"]

    with video_path.open("rb") as f:
        up_res = requests.put(
            upload_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(video_path.stat().st_size),
            },
            data=f,
            timeout=600,
        )
    up_res.raise_for_status()
    vid_id = up_res.json()["id"]
    if thumb_path and thumb_path.exists():
        try:
            upload_thumbnail(vid_id, thumb_path, token)
        except Exception as e:
            print(f"[THUMB] Warning: {e}")
            send_telegram(f"⚠️ Thumbnail upload failed: {e}")
    return f"https://www.youtube.com/watch?v={vid_id}"


def main():
    print("=== Frequency Video Generator (vid.py) ===")
    send_telegram("⏳ vid.py started: picking a new 30m frequency concept...")
    history = load_history()
    concept = ask_ai_for_concept(history)
    print(f"[CONCEPT] {concept['title']} ({concept['audio_type']})")
    send_telegram(f"🎯 Making: {concept['title']}\nType: {concept['audio_type']} | Freq: {concept.get('freq_hz', 'N/A')} Hz")

    img_path = WORK_DIR / "bg.jpg"
    video_path = WORK_DIR / "freq_30m.mp4"

    generate_image(concept["image_prompt"], img_path)
    send_telegram(f"🖼️ Image generated ({img_path.stat().st_size // 1024} KB). Rendering 30m video...")
    build_video(concept, img_path, video_path)
    send_telegram(f"🎬 Video generated ({video_path.stat().st_size / (1024*1024):.1f} MB). Uploading to YouTube...")
    thumb_path = WORK_DIR / "thumb.jpg"
    build_thumbnail(concept, img_path, thumb_path)
    send_telegram(f"🧷 Thumbnail ready ({thumb_path.stat().st_size // 1024} KB). Uploading video + thumbnail...")
    yt_url = upload_to_youtube(video_path, concept, thumb_path)

    history.append({
        "id": concept["id"],
        "title": concept["title"],
        "audio_type": concept["audio_type"],
        "freq_hz": concept.get("freq_hz"),
        "date": datetime.now().isoformat(timespec="seconds"),
        "url": yt_url,
    })
    save_history(history)

    msg = f"Public 30m Frequency Video uploaded!\n{concept['title']}\n{yt_url}"
    print(msg)
    send_telegram(msg)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        err = f"vid.py failed: {e}"
        print(err, file=sys.stderr)
        send_telegram(err)
        sys.exit(1)
