import asyncio
import json
import os
import random
import subprocess
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import edge_tts
import requests
from google import genai
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

NICHES = [
    ("Psychology & Human Behavior", "en-US-AndrewNeural"),
    ("History & Lost Places", "en-US-ChristopherNeural"),
    ("Horror & Scary Stories", "en-US-DavisNeural"),
    ("True Crime & Unsolved Mysteries", "en-US-EricNeural"),
    ("Space, Science & What If", "en-US-AndrewNeural"),
    ("Stoicism & Philosophy", "en-US-BrianNeural"),
    ("AI Tools & Tech Explainers", "en-US-GuyNeural"),
]

HISTORY_FILE = "history.json"


# --- Helpers: GitHub Step Summary & Telegram Alerts ---
def write_summary(text):
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def notify(message):
    print(message)
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if token and chat_id:
        try:
            requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": message},
                timeout=15,
            )
        except Exception as e:
            print(f"Telegram alert skipped: {e}")


# --- History Tracking (Prevents Duplicate Topics) ---
def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def save_history(title):
    history = load_history()
    history.append(title)
    history = history[-30:]  # Keep the last 30 titles
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


# --- 1. Generate Script & Scene Prompts via Gemini ---
def generate_script():
    niche, voice = random.choice(NICHES)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    past_titles = load_history()
    avoid_block = ""
    if past_titles:
        avoid_list = "\n".join(f"- {t}" for t in past_titles[-20:])
        avoid_block = f"\nDo NOT repeat or closely resemble any of these recent topics:\n{avoid_list}\n"

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
    Niche: {niche}
    Current Timestamp: {now_str}
    {avoid_block}
    Write a high-retention 30-to-40 second YouTube Short.
    RULES:
    - The FIRST sentence MUST be a punchy, curiosity-driven hook (under 12 words) that stops viewers from scrolling.
    - Keep sentences short and dramatic for voiceover pacing.
    - End with a subtle loop or thought-provoking closing line.

    Return ONLY valid JSON with these exact keys:
    {{
      "title": "Catchy curiosity title under 70 chars #Shorts",
      "description": "Short engaging description with 3 relevant hashtags #Shorts",
      "tags": ["shorts", "facts", "viral"],
      "narration": "75-95 word script starting immediately with the hook.",
      "scenes": [
        "Vertical 9:16 dramatic cinematic image prompt matching the hook",
        "Vertical 9:16 cinematic image prompt for scene 2",
        "Vertical 9:16 cinematic image prompt for scene 3",
        "Vertical 9:16 cinematic image prompt for scene 4"
      ]
    }}
    """
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )
    data = json.loads(response.text)
    data["niche"] = niche
    data["voice"] = voice
    return data


# --- 2. Download Vertical AI Images with Retry Logic ---
def download_images(scenes, out_dir="images", max_retries=3):
    import os
    import time
    import shutil
    import urllib.parse
    import requests

    os.makedirs(out_dir, exist_ok=True)
    paths = []

    for i, scene in enumerate(scenes):
        prompt = scene.get("image_prompt", "") if isinstance(scene, dict) else str(scene)
        encoded = urllib.parse.quote(prompt, safe="")
        # Lower resolution avoids most anonymous 402/rate-limit rejections;
        # FFmpeg scales it back up to 1080x1920 during rendering.
        url = (
            f"https://image.pollinations.ai/prompt/{encoded}"
            f"?width=720&height=1280&nologo=true&seed={int(time.time()) + i}"
        )
        out_path = os.path.join(out_dir, f"scene_{i + 1}.jpg")
        success = False

        for attempt in range(1, max_retries + 1):
            try:
                resp = requests.get(
                    url,
                    timeout=60,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                if resp.status_code == 402:
                    print(
                        f"Image {i + 1} attempt {attempt}: 402 Payment Required "
                        f"(rate-limited by Pollinations). Waiting..."
                    )
                    time.sleep(5 * attempt)
                    continue
                resp.raise_for_status()
                with open(out_path, "wb") as f:
                    f.write(resp.content)
                paths.append(out_path)
                success = True
                break
            except Exception as e:
                print(f"Image {i + 1} attempt {attempt} failed: {e}")
                time.sleep(4 * attempt)

        if not success:
            if paths:
                # Reuse the previous downloaded scene image so the Short still builds
                print(f"Image {i + 1} fallback: reusing previous scene image.")
                shutil.copy(paths[-1], out_path)
                paths.append(out_path)
            else:
                raise RuntimeError(
                    f"Failed to download image {i + 1} after {max_retries} attempts."
                )

        # Pause between requests to avoid triggering rate limits
        time.sleep(4)

    return paths



# --- 3. Generate Voiceover + Timed SRT Captions with edge-tts ---
async def make_audio_and_srt(text, voice, audio_file="voice.mp3", srt_file="captions.srt"):
    communicate = edge_tts.Communicate(text, voice=voice, rate="+5%")
    submaker = edge_tts.SubMaker()
    with open(audio_file, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                submaker.feed(chunk)
    with open(srt_file, "w", encoding="utf-8") as f:
        f.write(submaker.get_srt())


def get_audio_duration(audio_file):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", audio_file
    ]
    return float(subprocess.check_output(cmd).decode().strip())


# --- 4. Mix Voiceover + Hook Thump + Swooshes + Music (or Ambient Drone) ---
def build_sfx_mix(voice_file, duration, num_scenes, out_audio="mixed_audio.m4a"):
    per_scene = duration / num_scenes

    # Hook bass hit at 0.0s
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", "sine=frequency=55:duration=0.8",
        "-af", "afade=t=out:st=0.05:d=0.75,volume=0.35",
        "hook_hit.wav"
    ], check=True)

    # Scene-transition swoosh
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", "anoisesrc=d=0.45:c=pink:r=44100",
        "-af", "bandpass=f=900:w=600,afade=t=in:st=0:d=0.15,afade=t=out:st=0.15:d=0.3,volume=0.22",
        "swoosh.wav"
    ], check=True)

    # Background track: pick random MP3 from music/ if available, else generate drone
    music_files = list(Path("music").glob("*.mp3")) if Path("music").exists() else []
    if music_files:
        chosen_music = str(random.choice(music_files))
        print(f"Using background music: {chosen_music}")
        subprocess.run([
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", chosen_music,
            "-t", f"{duration:.2f}",
            "-af", "volume=0.10,afade=t=out:st={:.2f}:d=1.5".format(max(0, duration - 1.5)),
            "bg_bed.wav"
        ], check=True)
    else:
        subprocess.run([
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"sine=frequency=65:duration={duration:.2f}",
            "-af", "lowpass=f=180,volume=0.04",
            "bg_bed.wav"
        ], check=True)

    inputs = ["-i", voice_file, "-i", "bg_bed.wav", "-i", "hook_hit.wav"]
    mix_labels = ["[0:a]", "[1:a]", "[2:a]"]
    filter_parts = []

    for s in range(1, num_scenes):
        delay_ms = max(0, int((s * per_scene - 0.15) * 1000))
        idx = s + 2
        inputs += ["-i", "swoosh.wav"]
        lbl = f"[sw{s}]"
        filter_parts.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms}{lbl}")
        mix_labels.append(lbl)

    total_inputs = len(mix_labels)
    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={total_inputs}:duration=first:dropout_transition=2:normalize=0[outa]"
    )

    subprocess.run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outa]", "-c:a", "aac", "-b:a", "192k", out_audio
    ], check=True)
    return out_audio


# --- 5. Stitch Video Clips + Burn-In Safe-Zone Captions ---
def build_video(images, mixed_audio, srt_file, duration, out_file="short.mp4"):
    per_scene = duration / len(images)
    clips = []

    for i, img in enumerate(images):
        clip = f"clip_{i}.mp4"
        frames = int(per_scene * 30)
        zoom_expr = (
            "min(zoom+0.0012,1.15)" if i % 2 == 0
            else "max(1.15-0.0012*on,1.0)"
        )
        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-i", img,
            "-vf", f"scale=1080:1920,zoompan=z='{zoom_expr}':d={frames}:s=1080x1920:fps=30",
            "-t", f"{per_scene:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip
        ], check=True)
        clips.append(clip)

    with open("concat.txt", "w") as f:
        for c in clips:
            f.write(f"file '{c}'\n")

    # Burn high-contrast captions centered safely away from Shorts UI buttons
    sub_style = (
        "Alignment=2,MarginV=360,FontSize=20,Bold=1,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Shadow=1"
    )
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt",
        "-i", mixed_audio,
        "-vf", f"subtitles={srt_file}:force_style='{sub_style}'",
        "-c:v", "libx264", "-c:a", "copy", "-shortest", out_file
    ], check=True)
    return out_file


# --- 6. Upload to YouTube Shorts (Unlisted) ---
def upload_to_youtube(video_file, data):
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
            "title": data["title"],
            "description": data["description"],
            "tags": data["tags"],
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "unlisted",
            "selfDeclaredMadeForKids": False,
        },
    }

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=MediaFileUpload(video_file, chunksize=-1, resumable=True),
    )
    response = request.execute()
    return response["id"]


if __name__ == "__main__":
    try:
        notify("1/5 Generating script with Gemini...")
        data = generate_script()
        notify(f"Script ready [{data['niche']}]: {data['title']}")

        notify("2/5 Downloading vertical AI images...")
        imgs = download_images(data["scenes"])

        notify("3/5 Generating voiceover & timed captions...")
        asyncio.run(make_audio_and_srt(data["narration"], data["voice"]))
        duration = get_audio_duration("voice.mp3")

        notify("4/5 Mixing SFX & rendering Short with captions...")
        mixed_audio = build_sfx_mix("voice.mp3", duration, len(imgs))
        video = build_video(imgs, mixed_audio, "captions.srt", duration)

        notify("5/5 Uploading to YouTube (Unlisted)...")
        video_id = upload_to_youtube(video, data)
        save_history(data["title"])

        yt_url = f"https://youtube.com/shorts/{video_id}"
        write_summary(f"""
### Short Uploaded (Unlisted)
| Field | Value |
| :--- | :--- |
| **Niche** | {data['niche']} |
| **Title** | {data['title']} |
| **Duration** | {duration:.1f}s |
| **Status** | Unlisted (ready to review) |
| **YouTube Link** | {yt_url} |
""")
        notify(f"Done! Unlisted Short ready to review:\n{yt_url}")

    except Exception as e:
        notify(f"Short pipeline failed: {e}")
        raise
