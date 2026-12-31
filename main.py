import base64
import json
import os
import random
import subprocess
import time
from pathlib import Path

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ---------------------------------------------------------------------------
# Configuration & Constants
# ---------------------------------------------------------------------------
HISTORY_FILE = Path("history.json")
MUSIC_DIR = Path("music")
IMAGES_DIR = Path("images")
AUDIO_PATH = "voice.mp3"
SRT_PATH = "captions.srt"
OUTPUT_VIDEO = "short.mp4"

NICHES = [
    "Psychology & Human Behavior",
    "History & Lost Places",
    "Horror & Unexplained Mysteries",
    "True Crime & Unsolved Cases",
    "Space & Cosmic Anomalies",
    "Stoicism & Ancient Wisdom",
    "Future Tech & AI Secrets",
]

# Speechify simba-3.2 built-in English voices
VOICE_OPTIONS = [
    "geffen_32",
    "harper_32",
    "dominic_32",
    "beatrice_32",
    "edmund_32",
    "hugh_32",
]

# Gemini 3.8 only — no lower Gemini variants
GEMINI_MODELS_PRIORITY = (
    "gemini-3.8-pro",
    "gemini-3.8-flash",
)

GROQ_FALLBACK_MODEL = "openai/gpt-oss-120b"
CF_TEXT_FALLBACK_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"


# ---------------------------------------------------------------------------
# Helpers: Telegram, History & Media Probing
# ---------------------------------------------------------------------------
def tg_notify(message: str) -> None:
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "disable_web_page_preview": False},
            timeout=15,
        )
    except Exception as e:
        print(f"Telegram notify failed: {e}")


def load_history() -> list[str]:
    if HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_history(history: list[str]) -> None:
    HISTORY_FILE.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")


def get_audio_duration(path: str) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(res.stdout.strip())


# ---------------------------------------------------------------------------
# Step 1: Script Generation (Gemini 3.8 -> Groq -> Cloudflare Workers AI)
# ---------------------------------------------------------------------------
def generate_script(niche: str, recent_titles: list[str]) -> dict:
    gemini_key = os.environ.get("GEMINI_API_KEY")
    groq_key = os.environ.get("GROQ_API_KEY")
    cf_account = os.environ.get("CF_ACCOUNT_ID")
    cf_token = os.environ.get("CF_API_TOKEN")

    avoid_block = "\n".join(f"- {t}" for t in recent_titles[-40:]) or "None yet"

    prompt = f"""
You are a viral YouTube Shorts scriptwriter.
Create ONE faceless YouTube Short script for the niche: "{niche}".

Avoid repeating or closely paraphrasing any of these previous titles:
{avoid_block}

Rules:
- Open with a punchy 1-sentence hook that stops scrolling immediately.
- Narration length: 110 to 145 words (about 45-55 seconds spoken).
- Keep language vivid, suspenseful, and conversational. No stage directions, no emojis in narration.
- Provide exactly 12 distinct visual scenes matching the story beats, with cinematic vertical 9:16 image prompts (no text inside images).
- Return ONLY valid JSON with this exact schema:
{{
  "title": "Catchy Title Under 70 Chars #Shorts",
  "description": "Short engaging description with 3-5 relevant hashtags including #Shorts",
  "tags": ["shorts", "facts", "tag3", "tag4", "tag5"],
  "narration": "Full spoken voiceover script here.",
  "scenes": [
    {{"image_prompt": "Vertical 9:16 cinematic ..."}},
    {{"image_prompt": "Vertical 9:16 cinematic ..."}},
    {{"image_prompt": "Vertical 9:16 cinematic ..."}},
    {{"image_prompt": "Vertical 9:16 cinematic ..."}}
  ]
}}
"""

    text_out = None
    last_err = None

    # 1. Primary: Gemini 3.8 only (REST API, no google-genai package needed)
    if gemini_key:
        gemini_payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        for model_name in GEMINI_MODELS_PRIORITY:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={gemini_key}"
            )
            for attempt in range(1, 3):
                try:
                    print(f"Trying Gemini model: {model_name} (attempt {attempt})...")
                    resp = requests.post(url, json=gemini_payload, timeout=60)
                    resp.raise_for_status()
                    body = resp.json()
                    text_out = body["candidates"][0]["content"]["parts"][0]["text"]
                    print(f"Script generated using: {model_name}")
                    break
                except Exception as e:
                    last_err = e
                    print(f"Gemini {model_name} attempt {attempt} failed: {e}")
                    time.sleep(3 * attempt)
            if text_out:
                break

    # 2. Fallback 1: Groq free tier (if GROQ_API_KEY is set)
    if not text_out and groq_key:
        groq_url = "https://api.groq.com/openai/v1/chat/completions"
        groq_headers = {
            "Authorization": f"Bearer {groq_key}",
            "Content-Type": "application/json",
        }
        groq_payload = {
            "model": GROQ_FALLBACK_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
        }
        for attempt in range(1, 3):
            try:
                print(f"Trying Groq fallback: {GROQ_FALLBACK_MODEL} (attempt {attempt})...")
                resp = requests.post(groq_url, headers=groq_headers, json=groq_payload, timeout=60)
                resp.raise_for_status()
                text_out = resp.json()["choices"][0]["message"]["content"]
                print(f"Script generated using: Groq ({GROQ_FALLBACK_MODEL})")
                break
            except Exception as e:
                last_err = e
                print(f"Groq attempt {attempt} failed: {e}")
                time.sleep(3 * attempt)

    # 3. Fallback 2: Cloudflare Workers AI (uses your existing CF credentials)
    if not text_out and cf_account and cf_token:
        cf_url = (
            f"https://api.cloudflare.com/client/v4/accounts/{cf_account}"
            f"/ai/run/{CF_TEXT_FALLBACK_MODEL}"
        )
        cf_headers = {"Authorization": f"Bearer {cf_token}"}
        cf_payload = {
            "messages": [
                {"role": "system", "content": "Return ONLY valid JSON with no markdown or extra text."},
                {"role": "user", "content": prompt},
            ]
        }
        for attempt in range(1, 3):
            try:
                print(f"Trying Cloudflare text fallback (attempt {attempt})...")
                resp = requests.post(cf_url, headers=cf_headers, json=cf_payload, timeout=60)
                resp.raise_for_status()
                result = resp.json()["result"]["response"]
                text_out = json.dumps(result) if isinstance(result, dict) else str(result)
                print(f"Script generated using: Cloudflare ({CF_TEXT_FALLBACK_MODEL})")
                break
            except Exception as e:
                last_err = e
                print(f"Cloudflare text fallback attempt {attempt} failed: {e}")
                time.sleep(3 * attempt)

    if not text_out:
        raise RuntimeError(f"All AI script providers failed. Last error: {last_err}")

    raw = text_out.strip()
    start_idx = raw.find("{")
    end_idx = raw.rfind("}")
    if start_idx == -1 or end_idx == -1:
        raise ValueError(f"Model did not return valid JSON:\n{raw[:300]}")

    data = json.loads(raw[start_idx : end_idx + 1])
    if not data.get("scenes"):
        raise ValueError("Returned JSON is missing 'scenes'.")

    data["niche"] = niche
    data["voice"] = random.choice(VOICE_OPTIONS)
    return data


# ---------------------------------------------------------------------------
# Step 2: Vertical AI Images (Cloudflare Workers AI - flux-1-schnell)
# ---------------------------------------------------------------------------
def download_images(scenes: list[dict], out_dir: Path = IMAGES_DIR) -> list[str]:
    import base64
    from urllib.parse import quote

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []

    cf_acc = os.environ.get("CF_ACCOUNT_ID")
    cf_tok = os.environ.get("CF_API_TOKEN")
    pol_key = os.environ.get("POLLINATIONS_API_KEY")

    for i, scene in enumerate(scenes, start=1):
        prompt = str(scene.get("image_prompt") or scene.get("visual") or scene.get("text") or "cinematic vertical scene").strip()
        out_path = out_dir / f"scene_{i:02d}.jpg"
        saved = False

        # 1. Cloudflare Workers AI
        if cf_acc and cf_tok and not saved:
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
                    print(f"[IMG {i}] Cloudflare OK ({out_path.stat().st_size // 1024} KB)")
                    saved = True
                else:
                    print(f"[IMG {i}] Cloudflare {r.status_code}: {r.text[:150]}")
            except Exception as e:
                print(f"[IMG {i}] Cloudflare failed: {e}")

        # 2. Pollinations.ai (9:16 vertical for Shorts)
        if not saved:
            try:
                headers = {"Authorization": f"Bearer {pol_key}"} if pol_key else {}
                url = f"https://gen.pollinations.ai/image/{quote(prompt[:400])}?width=720&height=1280&nologo=true"
                r = requests.get(url, headers=headers, timeout=90)
                if r.ok and r.headers.get("content-type", "").startswith("image/"):
                    out_path.write_bytes(r.content)
                    print(f"[IMG {i}] Pollinations OK ({out_path.stat().st_size // 1024} KB)")
                    saved = True
                else:
                    print(f"[IMG {i}] Pollinations {r.status_code}: {r.text[:150]}")
            except Exception as e:
                print(f"[IMG {i}] Pollinations failed: {e}")

        # No blank fallback — Shorts requires a real generated image
        if not saved:
            raise RuntimeError(f"Scene {i}: All image providers failed (Cloudflare, Pollinations). Aborting Short.")

        paths.append(str(out_path))

    return paths


# ---------------------------------------------------------------------------
# Step 3: Voiceover & Word-Synced Captions (Speechify API - simba-3.2)
# ---------------------------------------------------------------------------
def make_audio_and_srt(
    text: str,
    voice_id: str = "geffen_32",
    audio_path: str = AUDIO_PATH,
    srt_path: str = SRT_PATH,
) -> tuple[str, str]:
    api_key = os.environ["SPEECHIFY_API_KEY"]

    resp = requests.post(
        "https://api.speechify.ai/v1/audio/speech",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "input": text,
            "voice_id": voice_id,
            "model": "simba-3.2",
            "audio_format": "mp3",
            "options": {"loudness_normalization": True},
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()

    with open(audio_path, "wb") as f:
        f.write(base64.b64decode(data["audio_data"]))

    def fmt_time(ms: float) -> str:
        total_sec, rem_ms = divmod(max(0, int(ms)), 1000)
        h, rem = divmod(total_sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d},{rem_ms:03d}"

    chunks = (data.get("speech_marks") or {}).get("chunks") or []
    group_size = 4
    srt_lines: list[str] = []

    if chunks:
        for idx, start_i in enumerate(range(0, len(chunks), group_size), start=1):
            group = chunks[start_i : start_i + group_size]
            start_ms = group[0]["start_time"]
            end_ms = group[-1]["end_time"]
            line_text = " ".join(w["value"] for w in group)
            srt_lines.append(f"{idx}\n{fmt_time(start_ms)} --> {fmt_time(end_ms)}\n{line_text}\n")
    else:
        duration_ms = get_audio_duration(audio_path) * 1000
        words = text.split()
        word_groups = [" ".join(words[i : i + group_size]) for i in range(0, len(words), group_size)]
        step = duration_ms / max(len(word_groups), 1)
        for idx, line_text in enumerate(word_groups, start=1):
            srt_lines.append(
                f"{idx}\n{fmt_time((idx - 1) * step)} --> {fmt_time(min(idx * step, duration_ms))}\n{line_text}\n"
            )

    Path(srt_path).write_text("\n".join(srt_lines), encoding="utf-8")
    return audio_path, srt_path


# ---------------------------------------------------------------------------
# Step 4: Render Vertical Video (FFmpeg centered zoompan + SFX + captions)
# ---------------------------------------------------------------------------
def build_video(
    image_paths: list[str],
    audio_path: str = AUDIO_PATH,
    srt_path: str = SRT_PATH,
    output_path: str = OUTPUT_VIDEO,
) -> str:
    duration = get_audio_duration(audio_path)
    fps = 30
    scene_dur = duration / len(image_paths)
    frames_per_scene = max(1, int(round(scene_dur * fps)))

    # 1. Create individual centered zoompan clips and concat them
    clip_paths: list[str] = []
    for idx, img in enumerate(image_paths):
        clip_path = f"clip_{idx + 1}.mp4"
        zoom_expr = (
            "min(zoom+0.0012,1.15)" if idx % 2 == 0 else "if(lte(zoom,1.0),1.15,max(1.001,zoom-0.0012))"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            img,
            "-vf",
            (
                f"scale=1080:1920:force_original_aspect_ratio=increase,"
                f"crop=1080:1920,"
                f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={frames_per_scene}:s=1080x1920:fps={fps},"
                f"format=yuv420p"
            ),
            "-t",
            f"{scene_dur:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-an",
            clip_path,
        ]
        subprocess.run(cmd, check=True)
        clip_paths.append(clip_path)

    concat_list = Path("concat.txt")
    concat_list.write_text("\n".join(f"file '{p}'" for p in clip_paths), encoding="utf-8")

    # 2. Pick optional background music track or synthesize subtle ambient bed
    music_files = list(MUSIC_DIR.glob("*.mp3")) + list(MUSIC_DIR.glob("*.wav")) if MUSIC_DIR.exists() else []
    bg_music = str(random.choice(music_files)) if music_files else None

    # Safe-zone subtitle style (centered slightly above YouTube Shorts UI chrome)
    srt_escaped = srt_path.replace("\\", "/").replace(":", "\\:")
    sub_style = (
        "FontName=Arial,FontSize=20,Bold=1,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=1,"
        "Alignment=2,MarginV=120"
    )

    if bg_music:
        filter_complex = (
            f"[0:v]subtitles='{srt_escaped}':force_style='{sub_style}',eq=contrast=1.12:brightness=-0.03:saturation=0.72,colorchannelmixer=rr=0.95:rg=0.05:rb=0.0:gr=0.05:gg=0.90:gb=0.05:br=0.0:bg=0.05:bb=0.82,noise=alls=14:allf=t+u,rgbashift=rh=4:bh=-4,vignette=PI/4.5[v];"
            f"[1:a]volume=1.0[vo];"
            f"[2:a]volume=0.14,aloop=loop=-1:size=2e+09,atrim=0:{duration:.3f}[bg];"
            f"[3:a]atrim=0:0.45,volume=0.55[thump];"
            f"[vo][bg][thump]amix=inputs=3:duration=first:dropout_transition=2[a]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-i",
            audio_path,
            "-i",
            bg_music,
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=58:duration=0.45,afade=t=out:st=0.05:d=0.40",
            "-filter_complex",
            filter_complex,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            output_path,
        ]
    else:
        filter_complex = (
            f"[0:v]subtitles='{srt_escaped}':force_style='{sub_style}',eq=contrast=1.12:brightness=-0.03:saturation=0.72,colorchannelmixer=rr=0.95:rg=0.05:rb=0.0:gr=0.05:gg=0.90:gb=0.05:br=0.0:bg=0.05:bb=0.82,noise=alls=14:allf=t+u,rgbashift=rh=4:bh=-4,vignette=PI/4.5[v];"
            f"[1:a]volume=1.0[vo];"
            f"[2:a]volume=0.04,atrim=0:{duration:.3f}[bed];"
            f"[3:a]atrim=0:0.45,volume=0.55[thump];"
            f"[vo][bed][thump]amix=inputs=3:duration=first:dropout_transition=2[a]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-i",
            audio_path,
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=brown:duration={duration:.3f},lowpass=f=220",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=58:duration=0.45,afade=t=out:st=0.05:d=0.40",
            "-filter_complex",
            filter_complex,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            output_path,
        ]

    subprocess.run(cmd, check=True)
    return output_path


# ---------------------------------------------------------------------------
# Step 5: Upload to YouTube (Public)
# ---------------------------------------------------------------------------
def upload_to_youtube(video_path: str, data: dict) -> str:
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": data["title"][:100],
            "description": data["description"],
            "tags": data.get("tags", ["shorts"]),
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = request.execute()
    video_id = response["id"]
    return f"https://youtube.com/shorts/{video_id}"


# ---------------------------------------------------------------------------
# Main Pipeline
# ---------------------------------------------------------------------------
def main() -> None:
    try:
        history = load_history()
        niche = NICHES[len(history) % len(NICHES)]

        print("1/5 Generating script...")
        tg_notify(f"1/5 Generating script [{niche}]...")
        data = generate_script(niche, history)
        print(f"Script ready [{niche}]: {data['title']}")

        print("2/5 Generating vertical AI images (Cloudflare Workers AI)...")
        tg_notify(f"2/5 Generating images for:\n{data['title']}")
        imgs = download_images(data["scenes"])

        print("3/5 Generating voiceover & synced captions (Speechify)...")
        tg_notify("3/5 Generating Speechify voiceover & captions...")
        make_audio_and_srt(data["narration"], data["voice"])

        print("4/5 Rendering vertical video with FFmpeg...")
        tg_notify("4/5 Rendering video with FFmpeg...")
        build_video(imgs, AUDIO_PATH, SRT_PATH, OUTPUT_VIDEO)

        print("5/5 Uploading Public Short to YouTube...")
        tg_notify("5/5 Uploading to YouTube...")
        link = upload_to_youtube(OUTPUT_VIDEO, data)

        history.append(data["title"])
        save_history(history)

        print(f"Done! Uploaded: {link}")
        tg_notify(f"Short uploaded (Public):\n{data['title']}\n{link}")

    except Exception as e:
        print(f"Short pipeline failed: {e}")
        tg_notify(f"Short pipeline failed:\n{e}")
        raise


if __name__ == "__main__":
    main()

