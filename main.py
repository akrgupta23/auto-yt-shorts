import asyncio
import json
import os
import random
import subprocess
import urllib.parse
from datetime import datetime, timezone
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

# 1. Pick a random niche & generate a high-retention hook + script via Gemini
def generate_script():
    niche, voice = random.choice(NICHES)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    prompt = f"""
    Niche: {niche}
    Current Timestamp (use to pick a fresh, unique angle): {now_str}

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

# 2. Download free vertical AI images from Pollinations.ai
def download_images(scenes):
    paths = []
    for i, scene in enumerate(scenes):
        encoded = urllib.parse.quote(scene)
        url = f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&nologo=true"
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        path = f"scene_{i}.jpg"
        with open(path, "wb") as f:
            f.write(r.content)
        paths.append(path)
    return paths

# 3. Generate voiceover with edge-tts using the niche-matched voice
async def make_audio(text, voice, out_file="voice.mp3"):
    communicate = edge_tts.Communicate(text, voice=voice, rate="+5%")
    await communicate.save(out_file)

def get_audio_duration(audio_file):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", audio_file
    ]
    return float(subprocess.check_output(cmd).decode().strip())

# 4. Generate built-in SFX (hook bass hit, transition swoosh, ambient bed) via FFmpeg
def build_sfx_mix(voice_file, duration, num_scenes, out_audio="mixed_audio.m4a"):
    per_scene = duration / num_scenes

    # Deep hook thump (0.0s - 0.8s)
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", "sine=frequency=55:duration=0.8",
        "-af", "afade=t=out:st=0.05:d=0.75,volume=0.35",
        "hook_hit.wav"
    ], check=True)

    # Short transition swoosh (0.45s filtered white noise)
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", "anoisesrc=d=0.45:c=pink:r=44100",
        "-af", "bandpass=f=900:w=600,afade=t=in:st=0:d=0.15,afade=t=out:st=0.15:d=0.3,volume=0.22",
        "swoosh.wav"
    ], check=True)

    # Subtle ambient low drone for the full video
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", f"sine=frequency=65:duration={duration:.2f}",
        "-af", "lowpass=f=180,volume=0.04",
        "ambient.wav"
    ], check=True)

    # Build FFmpeg filter_complex to place hook_hit at 0ms and swooshes at each scene change
    inputs = ["-i", voice_file, "-i", "ambient.wav", "-i", "hook_hit.wav"]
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

    cmd = [
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outa]", "-c:a", "aac", "-b:a", "192k", out_audio
    ]
    subprocess.run(cmd, check=True)
    return out_audio

# 5. Stitch images with smooth zoom + mixed voiceover/SFX into vertical MP4
def build_video(images, mixed_audio, duration, out_file="short.mp4"):
    per_scene = duration / len(images)
    clips = []

    for i, img in enumerate(images):
        clip = f"clip_{i}.mp4"
        frames = int(per_scene * 30)
        zoom_expr = (
            f"min(zoom+0.0012,1.15)" if i % 2 == 0
            else f"max(1.15-0.0012*on,1.0)"
        )
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", img,
            "-vf", f"scale=1080:1920,zoompan=z='{zoom_expr}':d={frames}:s=1080x1920:fps=30",
            "-t", f"{per_scene:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip
        ]
        subprocess.run(cmd, check=True)
        clips.append(clip)

    with open("concat.txt", "w") as f:
        for c in clips:
            f.write(f"file '{c}'\n")

    cmd_final = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt",
        "-i", mixed_audio, "-c:v", "libx264", "-c:a", "copy", "-shortest", out_file
    ]
    subprocess.run(cmd_final, check=True)
    return out_file

# 6. Upload to YouTube Shorts (Unlisted for your review)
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
    print(f"Uploaded [{data['niche']}] successfully! Video ID: {response['id']}")

if __name__ == "__main__":
    print("Generating script...")
    data = generate_script()
    print(f"Selected niche: {data['niche']} | Title: {data['title']}")
    print("Downloading images...")
    imgs = download_images(data["scenes"])
    print("Generating voiceover...")
    asyncio.run(make_audio(data["narration"], data["voice"]))
    duration = get_audio_duration("voice.mp3")
    print("Building SFX audio mix...")
    mixed_audio = build_sfx_mix("voice.mp3", duration, len(imgs))
    print("Rendering Short...")
    video = build_video(imgs, mixed_audio, duration)
    print("Uploading to YouTube (unlisted)...")
    upload_to_youtube(video, data)
