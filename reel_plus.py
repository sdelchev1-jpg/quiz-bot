"""Narrated, image-rich reels for the daily quiz bot. Put this file next to your bot script.

Needs:  pip install edge-tts      (free voices, no key; an unofficial Microsoft service)
        PIXABAY_API_KEY           (free key from pixabay.com/api/docs; without it you get plain backgrounds)
        ffmpeg + ffprobe
Usage:  reel_plus.make_reel(bot_module, quiz, prefix)  ->  path to the MP4
"""
import asyncio
import io
import json
import os
import re
import subprocess

import anthropic
import requests
from PIL import Image, ImageDraw, ImageOps

# ---------- Settings ----------
VOICES = {"en": os.environ.get("VOICE_EN", "en-GB-RyanNeural"),
          "bg": os.environ.get("VOICE_BG", "bg-BG-KalinaNeural")}
VOICE_RATE = os.environ.get("VOICE_RATE", "+5%")
W, H = 1080, 1920
FPS = 30

TEXT = {
    "en": {"think": "What is your guess?", "answer": "The answer is {letter}: {option}.",
           "outro": "Did you get it? Follow for a new quiz every day.", "story": "THE BACKSTORY"},
    "bg": {"think": "Кой е твоят отговор?", "answer": "Верният отговор е {letter}: {option}.",
           "outro": "Позна ли? Последвай ни за нова викторина всеки ден.", "story": "ИСТОРИЯТА ОТЗАД"},
}
# Bulgarian TTS reads Latin "A, B, C, D" oddly, so spell them out for the voice only.
SPOKEN_LETTERS = {"en": ["A", "B", "C", "D"], "bg": ["А", "Бэ", "Цэ", "Дэ"]}


# ---------- Image search terms ----------
def image_queries(bot, quiz):
    """Asks Claude for short English stock-photo searches. Falls back to the quiz text."""
    correct = quiz["options"][quiz["correct_index"]]
    fallback = {"question": quiz["topic"], "options": quiz["options"],
                "story": [correct, quiz["topic"], correct]}
    prompt = f"""Choose stock photo searches for a quiz video. Each is 2-4 English words
describing something visible and photographable.
Question: {quiz['question']}
Options: {quiz['options']}
Correct: {correct}
Story: {quiz.get('fact', '')} {quiz.get('background', '')}

Return ONLY JSON: {{"question": "scene that does NOT give away the answer",
"options": ["one per option, same order"], "story": ["3 different scenes about the story"]}}"""
    try:
        msg = anthropic.Anthropic().messages.create(
            model=bot.MODEL, max_tokens=2000, messages=[{"role": "user", "content": prompt}])
        text = "".join(b.text for b in msg.content if b.type == "text")
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        assert len(data["options"]) == 4 and len(data["story"]) >= 1
        return data
    except Exception as e:
        print(f"Image query fallback: {e}")
        return fallback


def fetch_photo(query, used):
    """Returns a PIL image from Pixabay, or None."""
    key = os.environ.get("PIXABAY_API_KEY")
    if not key:
        print("PIXABAY_API_KEY is not set, using a plain background")
        return None
    try:
        r = requests.get("https://pixabay.com/api/", timeout=30,
                         params={"key": key, "q": query[:100], "image_type": "photo",
                                 "orientation": "vertical", "safesearch": "true", "per_page": 8})
        if not r.ok:  # don't print the URL, it contains the key
            print(f"Pixabay error {r.status_code} for '{query}'")
            return None
        for p in r.json().get("hits", []):
            if p["id"] not in used:
                used.add(p["id"])
                img = requests.get(p["largeImageURL"], timeout=60)
                img.raise_for_status()
                return Image.open(io.BytesIO(img.content)).convert("RGB")
    except Exception as e:
        print(f"No photo for '{query}': {type(e).__name__}")
    return None


# ---------- Voice ----------
def duration_of(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def speak(text, lang, path):
    """Creates an mp3. Returns (path, seconds), or (None, estimated seconds) if TTS fails."""
    try:
        import edge_tts
        asyncio.run(edge_tts.Communicate(text, VOICES[lang], rate=VOICE_RATE).save(path))
        return path, duration_of(path)
    except Exception as e:
        print(f"Voice failed, scene will be silent: {e}")
        return None, max(2.0, len(text.split()) / 2.5)


# ---------- Drawing ----------
def canvas():
    """Transparent overlay with darkening at top and bottom so text stays readable on photos."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 90))
    return img, ImageDraw.Draw(img)


def text_block(bot, d, text, y, size, fill="white", max_lines=8):
    """Centered text on a dark rounded panel. Returns the y below the panel."""
    f = bot.font(bot.SANS_BOLD, size)
    lines = bot.wrap(d, text, f, W - 200)[:max_lines]
    step = int(size * 1.3)
    d.rounded_rectangle([60, y, W - 60, y + len(lines) * step + 60], radius=32, fill=(10, 10, 20, 190))
    ty = y + 30
    for line in lines:
        d.text((W / 2, ty), line, font=f, fill=fill, anchor="ma")
        ty += step
    return ty + 60


def option_grid(bot, quiz, photos, accent, highlight=None, reveal=False):
    """2x2 photo cards. `highlight` marks the option being read; `reveal` shows the right one."""
    img = bot.background(H, quiz["theme"]).convert("RGBA")
    d = ImageDraw.Draw(img)
    text_block(bot, d, quiz["question"], 270, 46, max_lines=4)
    cw, ch = 450, 410
    for i, option in enumerate(quiz["options"]):
        x, y = 75 + (i % 2) * (cw + 30), 580 + (i // 2) * (ch + 30)
        card = Image.new("RGBA", (cw, ch), (30, 30, 45, 255))
        if photos[i]:
            card = ImageOps.fit(photos[i], (cw, ch)).convert("RGBA")
        cd = ImageDraw.Draw(card)
        right = i == quiz["correct_index"]
        cd.rectangle([0, ch - 100, cw, ch],
                     fill=(46, 160, 90, 255) if reveal and right else (10, 10, 20, 225))
        size = 38
        while cd.textlength(f"{'ABCD'[i]}  {option}", font=bot.font(bot.SANS_BOLD, size)) > cw - 30:
            size -= 2
        cd.text((cw / 2, ch - 50), f"{'ABCD'[i]}  {option}",
                font=bot.font(bot.SANS_BOLD, size), fill="white", anchor="mm")
        if reveal and not right:
            card = Image.blend(card, Image.new("RGBA", card.size, (0, 0, 0, 255)), 0.65)
        img.paste(card, (x, y))
        if i == highlight or (reveal and right):
            d.rectangle([x - 8, y - 8, x + cw + 8, y + ch + 8], outline=accent, width=10)
    return img


# ---------- Scene -> video clip ----------
def make_clip(bot, quiz, path, overlay, photo, audio, seconds, zoom):
    """One scene. With a photo, the photo slowly zooms behind the still text."""
    over = path + ".png"
    overlay.save(over)
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if photo or overlay.getextrema()[3][0] < 255:
        base = path + ".jpg"
        img = ImageOps.fit(photo, (W, H)) if photo else bot.background(H, quiz["theme"])
        img.save(base, quality=92)
        frames = int(seconds * FPS) + 1
        z = f"1+0.10*on/{frames}" if zoom else f"1.10-0.10*on/{frames}"
        # upscale first, which stops zoompan from jittering
        vf = (f"[0:v]scale={W * 2}:{H * 2},zoompan=z='{z}':x='iw/2-(iw/zoom/2)':"
              f"y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS}[bg];[bg][1:v]overlay,format=yuv420p[v]")
        cmd += ["-i", base, "-i", over]
    else:  # full-screen card (the option grid), no zoom
        vf = f"[0:v]fps={FPS},format=yuv420p[v]"
        cmd += ["-loop", "1", "-i", over]
    audio_index = sum(1 for a in cmd if a == "-i")
    cmd += ["-i", audio] if audio else ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    cmd += ["-filter_complex", vf, "-map", "[v]", "-map", f"{audio_index}:a", "-af", "apad",
            "-t", f"{seconds:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", path]
    subprocess.run(cmd, check=True)


def tick(path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "sine=frequency=880:duration=0.12", "-af", "volume=0.6", path], check=True)
    return path


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]


# ---------- The reel ----------
def make_reel(bot, quiz, prefix):
    lang, t = quiz["lang"], TEXT[quiz["lang"]]
    accent = bot.PALETTES[quiz["theme"]][2]
    idx = quiz["correct_index"]
    correct = quiz["options"][idx]
    q = image_queries(bot, quiz)
    used, clips = set(), []
    scene_photo = fetch_photo(q["question"], used)
    option_photos = [fetch_photo(x, used) for x in q["options"]]
    story_photos = [fetch_photo(x, used) for x in q["story"][:3]]

    def add(overlay, photo=None, say=None, seconds=0.0, sound=None, pad=0.35):
        n = len(clips)
        audio = sound
        if say:
            audio, spoken = speak(say, lang, f"{prefix}_v{n}.mp3")
            seconds = max(seconds, spoken + pad)
        path = f"{prefix}_c{n:02d}.mkv"
        make_clip(bot, quiz, path, overlay, photo, audio, seconds, zoom=n % 2 == 0)
        clips.append(path)

    def card(text, size=64, y=700, label=None, fill="white"):
        img, d = canvas()
        bot.draw_header(d, quiz, accent, 80, y=bot.REEL_TOP)
        if label:
            text_block(bot, d, label, y - 150, 40, fill=accent)
        text_block(bot, d, text, y, size, fill=fill)
        return img

    # 1. Question over a photo
    add(card(quiz["question"], 72), scene_photo, say=quiz["question"])
    # 2. Each answer is read while its picture is highlighted
    for i, option in enumerate(quiz["options"]):
        add(option_grid(bot, quiz, option_photos, accent, highlight=i),
            say=f"{SPOKEN_LETTERS[lang][i]}. {option}.", pad=0.2)
    # 3. Countdown with ticks
    beep = tick(f"{prefix}_tick.wav")
    add(option_grid(bot, quiz, option_photos, accent), say=t["think"], pad=0.1)
    for n in range(bot.REEL_THINK_S, 0, -1):
        img = option_grid(bot, quiz, option_photos, accent)
        d = ImageDraw.Draw(img)
        d.ellipse([W / 2 - 70, 1445, W / 2 + 70, 1585], fill=(10, 10, 20, 230), outline=accent, width=7)
        d.text((W / 2, 1515), str(n), font=bot.font(bot.SANS_BOLD, 84), fill=accent, anchor="mm")
        add(img, seconds=1.0, sound=beep)
    # 4. Reveal
    add(option_grid(bot, quiz, option_photos, accent, reveal=True),
        say=t["answer"].format(letter=SPOKEN_LETTERS[lang][idx], option=correct), pad=0.8)
    add(card(quiz.get("fact") or correct, 60, 1000, label=correct), option_photos[idx],
        say=quiz.get("fact") or correct)
    # 5. Backstory, one sentence per scene
    for i, line in enumerate(sentences(quiz.get("background") or quiz.get("context"))):
        add(card(line, 52, 1000, label=t["story"]), story_photos[i % len(story_photos)], say=line)
    # 6. Outro
    add(card(t["outro"], 64), scene_photo, say=t["outro"], pad=0.8)

    out = f"{prefix}_reel.mp4"
    listing = f"{prefix}_clips.txt"
    with open(listing, "w", encoding="utf-8") as f:
        f.writelines(f"file '{os.path.abspath(c)}'\n" for c in clips)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", listing,
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-g", "60",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-use_editlist", "0", out],
                   check=True)
    print(f"Reel: {out} ({duration_of(out):.0f} s, {len(clips)} scenes)")
    return out
