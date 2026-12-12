"""Daily Instagram quiz bot: AI writes a quiz -> images -> Cloudinary -> Instagram carousel."""
import hashlib
import json
import os
import random
import time

import anthropic
import requests
from PIL import Image, ImageDraw, ImageFont

# ---------- Settings ----------
GRAPH = "https://graph.facebook.com/v21.0"
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
LANGUAGE = os.environ.get("QUIZ_LANGUAGE", "English")
DRY_RUN = os.environ.get("DRY_RUN") == "1"  # generate images only, don't post

TOPICS = ["History", "Geography", "Science", "Space", "Animals", "Famous people",
          "Inventions", "Human body", "Art and culture", "Sports history",
          "World records", "Food and drink", "Languages", "Literature", "Technology"]

HASHTAGS = "#quiz #trivia #dailyquiz #history #geography #facts #didyouknow #generalknowledge"

HISTORY_FILE = "history.json"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
W, H = 1080, 1350  # 4:5 portrait, the best size for the feed


# ---------- 1. Quiz generation ----------
def load_history():
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-300:], f, ensure_ascii=False, indent=1)


def generate_quiz(history):
    client = anthropic.Anthropic()
    topic = random.choice(TOPICS)
    recent = [h["question"] for h in history[-60:]]
    prompt = f"""Create ONE multiple-choice trivia question for an Instagram quiz.
Topic: {topic}
Language: {LANGUAGE}
Difficulty: medium (interesting, not trivial, not obscure).
Rules:
- Exactly 4 answer options, short (max 40 characters each), only one correct.
- The wrong answers must be plausible. The fact must be verifiable and undisputed.
- Do not repeat or closely resemble these earlier questions: {json.dumps(recent, ensure_ascii=False)}
- Question max 150 characters. Explanation: 1-2 sentences, max 200 characters.
Reply with ONLY JSON, no markdown:
{{"topic": "...", "question": "...", "correct": "...", "wrong": ["...", "...", "..."], "explanation": "..."}}"""

    for attempt in range(3):
        msg = client.messages.create(
            model=MODEL, max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )
        text = msg.content[0].text.strip().replace("```json", "").replace("```", "").strip()
        try:
            data = json.loads(text)
            assert len(data["wrong"]) == 3 and data["correct"] and data["question"]
            options = data["wrong"] + [data["correct"]]
            random.shuffle(options)  # random position of the right answer
            data["options"] = options
            data["correct_index"] = options.index(data["correct"])
            data["topic"] = data.get("topic") or topic
            return data
        except Exception as e:
            print(f"Bad AI output (attempt {attempt + 1}): {e}")
    raise RuntimeError("Could not generate a valid quiz")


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
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def gradient_background():
    img = Image.new("RGB", (W, H))
    px = ImageDraw.Draw(img)
    top, bottom = (28, 25, 77), (88, 44, 140)
    for y in range(H):
        t = y / H
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        px.line([(0, y), (W, y)], fill=color)
    return img


def draw_lines(draw, lines, fnt, x, y, fill, spacing=14):
    for line in lines:
        draw.text((x, y), line, font=fnt, fill=fill)
        y += fnt.size + spacing
    return y


def render_question(quiz, path):
    img = gradient_background()
    d = ImageDraw.Draw(img)
    margin = 80
    d.text((margin, 80), quiz["topic"].upper(), font=font(FONT_BOLD, 40), fill=(255, 205, 80))
    d.text((margin, 135), "DAILY QUIZ", font=font(FONT_REG, 30), fill=(200, 200, 230))

    q_font = font(FONT_BOLD, 56)
    y = draw_lines(d, wrap(d, quiz["question"], q_font, W - 2 * margin), q_font, margin, 240, "white", 16)

    y = max(y + 50, 640)
    o_font = font(FONT_BOLD, 40)
    box_h = 120
    for i, option in enumerate(quiz["options"]):
        top = y + i * (box_h + 24)
        d.rounded_rectangle([margin, top, W - margin, top + box_h], radius=28,
                            fill=(255, 255, 255), outline=(255, 205, 80), width=3)
        d.ellipse([margin + 22, top + 22, margin + 98, top + 98], fill=(88, 44, 140))
        letter = "ABCD"[i]
        lw = d.textlength(letter, font=o_font)
        d.text((margin + 60 - lw / 2, top + 36), letter, font=o_font, fill="white")
        lines = wrap(d, option, o_font, W - 2 * margin - 160)[:2]
        ty = top + (box_h - (len(lines) * 52)) // 2
        for line in lines:
            d.text((margin + 125, ty), line, font=o_font, fill=(28, 25, 77))
            ty += 52
    d.text((margin, H - 70), "Swipe for the answer  >", font=font(FONT_REG, 30), fill=(200, 200, 230))
    img.save(path, "JPEG", quality=92)


def render_answer(quiz, path):
    img = gradient_background()
    d = ImageDraw.Draw(img)
    margin = 80
    d.text((margin, 100), "THE ANSWER", font=font(FONT_BOLD, 44), fill=(255, 205, 80))

    letter = "ABCD"[quiz["correct_index"]]
    a_font = font(FONT_BOLD, 64)
    d.rounded_rectangle([margin, 220, W - margin, 560], radius=36, fill=(46, 160, 90))
    d.text((margin + 40, 250), f"{letter}", font=font(FONT_BOLD, 110), fill="white")
    draw_lines(d, wrap(d, quiz["correct"], a_font, W - 2 * margin - 80)[:3], a_font,
               margin + 40, 390, "white", 10)

    e_font = font(FONT_REG, 44)
    draw_lines(d, wrap(d, quiz["explanation"], e_font, W - 2 * margin), e_font, margin, 650, "white", 18)
    d.text((margin, H - 120), "Follow for a new quiz every day!", font=font(FONT_BOLD, 36), fill=(255, 205, 80))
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


def post_carousel(image_urls, caption):
    ig_id = os.environ["IG_USER_ID"]
    token = os.environ["IG_ACCESS_TOKEN"]

    children = []
    for url in image_urls:
        r = requests.post(f"{GRAPH}/{ig_id}/media",
                          data={"image_url": url, "is_carousel_item": "true", "access_token": token},
                          timeout=60)
        check(r)
        children.append(r.json()["id"])
    for cid in children:
        wait_until_ready(cid, token)

    r = requests.post(f"{GRAPH}/{ig_id}/media",
                      data={"media_type": "CAROUSEL", "children": ",".join(children),
                            "caption": caption, "access_token": token}, timeout=60)
    check(r)
    carousel_id = r.json()["id"]
    wait_until_ready(carousel_id, token)

    r = requests.post(f"{GRAPH}/{ig_id}/media_publish",
                      data={"creation_id": carousel_id, "access_token": token}, timeout=60)
    check(r)
    return r.json()["id"]


# ---------- Main ----------
def main():
    history = load_history()
    quiz = generate_quiz(history)
    print("Question:", quiz["question"])
    print("Options:", quiz["options"], "| correct:", "ABCD"[quiz["correct_index"]])

    os.makedirs("out", exist_ok=True)
    q_path, a_path = "out/question.jpg", "out/answer.jpg"
    render_question(quiz, q_path)
    render_answer(quiz, a_path)

    if DRY_RUN:
        print("DRY RUN: images saved in out/, nothing posted.")
        return

    urls = [upload_image(q_path), upload_image(a_path)]
    caption = (f"🧠 Daily Quiz: {quiz['topic']}\n\n{quiz['question']}\n\n"
               "Think you know it? Comment your answer (A, B, C or D) 👇\n"
               "Swipe to see the correct answer ➡️\n\n"
               f"{HASHTAGS}")
    media_id = post_carousel(urls, caption)
    print("Published! Media id:", media_id)

    history.append({"question": quiz["question"], "topic": quiz["topic"]})
    save_history(history)


if __name__ == "__main__":
    main()
