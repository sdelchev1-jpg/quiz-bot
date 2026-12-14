"""Daily Instagram quiz bot v3.

One run per day:
1. Posts an English and a Bulgarian quiz as feed posts with a native 4-option poll.
2. Posts ONE Story: "new quizzes are up" + yesterday's answers (correct = green, wrong = red).
"""
import hashlib
import json
import os
import random
import time

import anthropic
import requests
from PIL import Image, ImageDraw, ImageFont

# ---------- Settings ----------
GRAPH = os.environ.get("IG_GRAPH_URL", "https://graph.facebook.com/v21.0")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
DRY_RUN = os.environ.get("DRY_RUN") == "1"  # make images only, post nothing

TOPICS = ["History", "Geography", "Science", "Space", "Animals", "Famous people",
          "Inventions", "Human body", "Art and culture", "Sports history",
          "World records", "Food and drink", "Languages", "Literature", "Technology"]

LANGS = {
    "en": {"name": "English", "label": "DAILY QUIZ", "vote": "Vote in today's post",
           "answer": "THE ANSWER", "title": "Daily Quiz",
           "cta": "Vote in the poll 👆 The answer is revealed in tomorrow's Story!",
           "nopoll": "Comment your answer: A, B, C or D 👇 The answer is revealed in tomorrow's Story!",
           "tags": "#quiz #trivia #dailyquiz #didyouknow #generalknowledge #facts"},
    "bg": {"name": "Bulgarian", "label": "ДНЕВНА ВИКТОРИНА", "vote": "Гласувай в днешната публикация",
           "answer": "ОТГОВОРЪТ", "title": "Дневна викторина",
           "cta": "Гласувай в анкетата 👆 Отговорът ще е в утрешното Story!",
           "nopoll": "Напиши отговора си: A, B, C или D 👇 Отговорът ще е в утрешното Story!",
           "tags": "#викторина #общакултура #знаеш_ли_че #любопитно #българия #quiz"},
}

HISTORY_FILE = "history.json"
PENDING_FILE = "pending.json"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
W = 1080
FEED_H, STORY_H = 1350, 1920


# ---------- JSON helpers ----------
def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


# ---------- 1. Quiz generation ----------
def generate_quiz(lang, topic, history, avoid_extra=()):
    client = anthropic.Anthropic()
    cfg = LANGS[lang]
    recent = [h["question"] for h in history if h.get("lang") == lang][-50:] + list(avoid_extra)
    prompt = f"""Create ONE multiple-choice trivia question for an Instagram quiz.
Topic: {topic}
Write everything natively in {cfg['name']} (not a translation of an English quiz).
Difficulty: medium (interesting, not trivial, not obscure).
Rules:
- Exactly 4 answer options, each MAX 22 characters, only one correct, wrong ones plausible.
- The fact must be verifiable and undisputed.
- Do not repeat or resemble these earlier questions: {json.dumps(recent, ensure_ascii=False)}
- Question max 150 characters. Explanation: 1-2 sentences, max 200 characters.
Reply with ONLY JSON, no markdown:
{{"topic": "...", "question": "...", "correct": "...", "wrong": ["...", "...", "..."], "explanation": "..."}}"""

    for attempt in range(3):
        msg = client.messages.create(model=MODEL, max_tokens=800,
                                     messages=[{"role": "user", "content": prompt}])
        text = msg.content[0].text.strip().replace("```json", "").replace("```", "").strip()
        try:
            data = json.loads(text)
            assert len(data["wrong"]) == 3 and data["correct"] and data["question"]
            options = [o.strip()[:25] for o in data["wrong"] + [data["correct"]]]
            assert len(set(options)) == 4
            correct = data["correct"].strip()[:25]
            random.shuffle(options)
            return {"lang": lang, "topic": data.get("topic") or topic,
                    "question": data["question"].strip(), "options": options,
                    "correct_index": options.index(correct),
                    "explanation": data.get("explanation", "").strip()}
        except Exception as e:
            print(f"[{lang}] bad AI output (attempt {attempt + 1}): {e}")
    raise RuntimeError(f"Could not generate a valid {lang} quiz")


# ---------- 2. Image rendering ----------
def font(path, size):
    return ImageFont.truetype(path, size)


def wrap(draw, text, fnt, max_width):
    lines, line = [], ""
    for word in text.split():
        test = f"{line} {word}".strip()
        if draw.textlength(test, font=fnt) <= max_width:
            line = test
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def background(h):
    img = Image.new("RGB", (W, h))
    px = ImageDraw.Draw(img)
    top, bottom = (28, 25, 77), (88, 44, 140)
    for y in range(h):
        t = y / h
        px.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return img


def render(quiz, path):
    """Feed image: the question with 4 options."""
    cfg = LANGS[quiz["lang"]]
    img = background(FEED_H)
    d = ImageDraw.Draw(img)
    m, y = 80, 80
    d.text((m, y), quiz["topic"].upper()[:28], font=font(FONT_BOLD, 40), fill=(255, 205, 80))
    d.text((m, y + 55), cfg["label"], font=font(FONT_REG, 30), fill=(200, 200, 230))
    y += 140
    q_font = font(FONT_BOLD, 54)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m):
        d.text((m, y), line, font=q_font, fill="white")
        y += 70
    y += 40
    o_font = font(FONT_BOLD, 38)
    box_h = 120
    for i, option in enumerate(quiz["options"]):
        d.rounded_rectangle([m, y, W - m, y + box_h], radius=28, fill=(255, 255, 255),
                            outline=(255, 205, 80), width=3)
        d.ellipse([m + 22, y + 22, m + 98, y + 98], fill=(88, 44, 140))
        letter = "ABCD"[i]
        d.text((m + 60 - d.textlength(letter, font=o_font) / 2, y + 36), letter, font=o_font, fill="white")
        lines = wrap(d, option, o_font, W - 2 * m - 160)[:2]
        ty = y + (box_h - len(lines) * 48) // 2
        for line in lines:
            d.text((m + 125, ty), line, font=o_font, fill=(28, 25, 77))
            ty += 48
        y += box_h + 24
    d.text((m, FEED_H - 70), cfg["vote"] + "  >", font=font(FONT_REG, 30), fill=(200, 200, 230))
    img.save(path, "JPEG", quality=92)


def render_story(yesterday, path):
    """The daily Story: reminder + yesterday's answers (green = correct, red = wrong)."""
    img = background(STORY_H)
    d = ImageDraw.Draw(img)
    m, y = 80, 230  # top 230px is covered by Story UI
    d.text((m, y), "NEW QUIZZES ARE UP!", font=font(FONT_BOLD, 60), fill="white")
    d.text((m, y + 85), "Новите викторини са тук!", font=font(FONT_BOLD, 50), fill=(255, 205, 80))
    sub = font(FONT_REG, 32)
    d.text((m, y + 160), "Vote in today's posts  ↑", font=sub, fill=(200, 200, 230))
    d.text((m, y + 205), "Гласувай в днешните публикации  ↑", font=sub, fill=(200, 200, 230))
    y += 310

    if yesterday:
        d.text((m, y), "YESTERDAY'S ANSWERS · ОТГОВОРИ ОТ ВЧЕРА", font=font(FONT_BOLD, 28), fill=(255, 205, 80))
        y += 60
        q_font, o_font = font(FONT_BOLD, 34), font(FONT_BOLD, 30)
        for quiz in yesterday:
            lines = wrap(d, quiz["question"], q_font, W - 2 * m)
            if len(lines) > 3:
                lines = lines[:3]
                lines[-1] = lines[-1].rstrip(" ,.;:") + "…"
            for line in lines:
                d.text((m, y), line, font=q_font, fill="white")
                y += 44
            y += 10
            for i, option in enumerate(quiz["options"]):
                ok = i == quiz["correct_index"]
                fill = (46, 160, 90) if ok else (200, 60, 70)
                d.rounded_rectangle([m, y, W - m, y + 58], radius=16, fill=fill)
                d.text((m + 24, y + 11), "ABCD"[i], font=o_font, fill="white")
                d.text((m + 80, y + 11), option, font=o_font, fill="white")
                d.text((W - m - 60, y + 8), "✓" if ok else "✗", font=font(FONT_BOLD, 40), fill="white")
                y += 68
            y += 30
    img.save(path, "JPEG", quality=92)


# ---------- 3. Public hosting (Cloudinary) ----------
def upload_image(path):
    cloud = os.environ["CLOUDINARY_CLOUD_NAME"]
    key = os.environ["CLOUDINARY_API_KEY"]
    secret = os.environ["CLOUDINARY_API_SECRET"]
    ts = str(int(time.time()))
    signature = hashlib.sha1(f"timestamp={ts}{secret}".encode()).hexdigest()
    with open(path, "rb") as f:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/image/upload",
                          data={"api_key": key, "timestamp": ts, "signature": signature},
                          files={"file": f}, timeout=60)
    check(r)
    return r.json()["secure_url"]


# ---------- 4. Instagram ----------
def check(r):
    if not r.ok:
        raise RuntimeError(f"{r.request.method} {r.url.split('?')[0]} -> {r.status_code}: {r.text}")


def wait_until_ready(container_id, token):
    for _ in range(30):
        r = requests.get(f"{GRAPH}/{container_id}",
                         params={"fields": "status_code", "access_token": token}, timeout=30)
        check(r)
        status = r.json().get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Container {container_id} failed: {r.text}")
        time.sleep(4)
    raise RuntimeError("Timed out waiting for Instagram to process the media")


def publish_container(params):
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    r = requests.post(f"{GRAPH}/{ig_id}/media", data={**params, "access_token": token}, timeout=60)
    check(r)
    cid = r.json()["id"]
    wait_until_ready(cid, token)
    r = requests.post(f"{GRAPH}/{ig_id}/media_publish",
                      data={"creation_id": cid, "access_token": token}, timeout=60)
    check(r)
    return r.json()["id"]


def post_poll(image_url, quiz):
    cfg = LANGS[quiz["lang"]]
    caption_head = f"🧠 {cfg['title']}: {quiz['topic']}\n\n{quiz['question']}\n\n"
    poll = {f"option_{'abcd'[i]}": o for i, o in enumerate(quiz["options"])}
    try:
        return publish_container({
            "image_url": image_url,
            "caption": f"{caption_head}{cfg['cta']}\n\n{cfg['tags']}",
            "poll_attachment": json.dumps(poll, ensure_ascii=False)})
    except RuntimeError as e:
        print(f"Poll was rejected, posting without it. Reason: {e}")
        return publish_container({
            "image_url": image_url,
            "caption": f"{caption_head}{cfg['nopoll']}\n\n{cfg['tags']}"})


def post_story(image_url):
    return publish_container({"image_url": image_url, "media_type": "STORIES"})


# ---------- Daily run ----------
def main():
    history = load_json(HISTORY_FILE)
    yesterday = load_json(PENDING_FILE)  # quizzes posted in the previous run
    topics = random.sample(TOPICS, 2)
    os.makedirs("out", exist_ok=True)
    done, errors, asked = [], [], []

    for lang, topic in zip(LANGS, topics):
        try:
            quiz = generate_quiz(lang, topic, history, asked)
            asked.append(quiz["question"])
            print(f"[{lang}] {quiz['question']} | {quiz['options']} | correct: {'ABCD'[quiz['correct_index']]}")
            feed = f"out/{lang}_feed.jpg"
            render(quiz, feed)
            if not DRY_RUN:
                print(f"[{lang}] poll post id:", post_poll(upload_image(feed), quiz))
            done.append(quiz)
        except Exception as e:
            print(f"[{lang}] FAILED: {e}")
            errors.append(str(e))

    try:
        render_story(yesterday, "out/story.jpg")
        if DRY_RUN:
            print("DRY RUN: images saved in out/, nothing posted.")
        elif done:
            print("story id:", post_story(upload_image("out/story.jpg")))
    except Exception as e:
        print(f"[story] FAILED: {e}")
        errors.append(str(e))

    if not DRY_RUN:
        save_json(PENDING_FILE, done)  # tomorrow's Story shows these answers
        history += [{"lang": q["lang"], "question": q["question"], "topic": q["topic"]} for q in done]
        save_json(HISTORY_FILE, history[-400:])
    if errors:
        raise RuntimeError("; ".join(errors))


if __name__ == "__main__":
    main()
