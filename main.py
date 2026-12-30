import asyncio
import json
import os
import subprocess
import urllib.parse
import edge_tts
import requests
from google import genai
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# 1. Generate script & scene prompts using Gemini (JSON output)
def generate_script():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = """
    Pick one trending, fascinating, or mind-blowing fact/story for a 30-second YouTube Short.
    Return ONLY valid JSON with these exact keys:
    {
      "title": "Catchy title under 70 chars #Shorts",
      "description": "Short description with 3 hashtags #Shorts",
      "tags": ["shorts", "facts", "trending"],
      "narration": "A punchy 60-75 word voiceover script.",
      "scenes": [
        "Vertical 9:16 cinematic image prompt for scene 1",
        "Vertical 9:16 cinematic image prompt for scene 2",
        "Vertical 9:16 cinematic image prompt for scene 3",
        "Vertical 9:16 cinematic image prompt for scene 4"
      ]
    }
    """
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )
    return json.loads(response.text)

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

# 3. Generate free natural voiceover using edge-tts
async def make_audio(text, out_file="voice.mp3"):
    communicate = edge_tts.Communicate(text, voice="en-US-AndrewNeural")
    await communicate.save(out_file)

def get_audio_duration(audio_file):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", audio_file
    ]
    return float(subprocess.check_output(cmd).decode().strip())

# 4. Stitch images with smooth zoom + voiceover using FFmpeg
def build_video(images, audio_file="voice.mp3", out_file="short.mp4"):
    duration = get_audio_duration(audio_file)
    per_scene = duration / len(images)
    clips = []

    for i, img in enumerate(images):
        clip = f"clip_{i}.mp4"
        frames = int(per_scene * 30)
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", img,
            "-vf", f"scale=1080:1920,zoompan=z='min(zoom+0.001,1.12)':d={frames}:s=1080x1920:fps=30",
            "-t", f"{per_scene:.2f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip
        ]
        subprocess.run(cmd, check=True)
        clips.append(clip)

    with open("concat.txt", "w") as f:
        for c in clips:
            f.write(f"file '{c}'\n")

    cmd_final = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt",
        "-i", audio_file, "-c:v", "libx264", "-c:a", "aac", "-shortest", out_file
    ]
    subprocess.run(cmd_final, check=True)
    return out_file

# 5. Upload directly to YouTube Shorts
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
            # Start with "unlisted" for your first test, then change to "public"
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
    print(f"Uploaded successfully! Video ID: {response['id']}")

if __name__ == "__main__":
    print("Generating script...")
    data = generate_script()
    print("Downloading images...")
    imgs = download_images(data["scenes"])
    print("Generating voiceover...")
    asyncio.run(make_audio(data["narration"]))
    print("Rendering Short...")
    video = build_video(imgs)
    print("Uploading to YouTube...")
    upload_to_youtube(video, data)
