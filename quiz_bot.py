"""Daily Instagram quiz bot v4 (more personal, less templated).

One run per day:
1. An English and a Bulgarian quiz as feed posts with a native 4-option poll.
2. ONE Story: "new quizzes are up" + yesterday's answers, real poll percentages and a fun fact.
"""
import hashlib
import json
import os
import random
import time

import anthropic
import requests
from PIL import Image, ImageChops, ImageDraw, ImageFont

# ---------- Settings you can edit ----------
GRAPH = os.environ.get("IG_GRAPH_URL", "https://graph.facebook.com/v21.0")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
DRY_RUN = os.environ.get("DRY_RUN") == "1"  # make images only, post nothing

# Describe YOUR voice here. The AI writes the captions in this voice. Be specific!
HOST_STYLE = ("a friendly, slightly nerdy teacher who loves odd facts. Short, casual sentences, "
              "a dry joke now and then, talks to followers like friends, never like a press release")

TOPICS = ["History", "Geography", "Science", "Space", "Animals", "Famous people",
          "Inventions", "Human body", "Art and culture", "Sports history",
          "World records", "Food and drink", "Languages", "Literature", "Technology"]

# Each topic gets a look: palette (top color, bottom color, accent) + serif or sans question font
PALETTES = {
    "warm": ((62, 39, 35), (122, 74, 50), (240, 200, 120)),
    "teal": ((10, 58, 74), (22, 112, 122), (255, 214, 120)),
    "green": ((18, 52, 43), (42, 102, 72), (250, 220, 130)),
    "night": ((8, 10, 30), (34, 32, 88), (140, 200, 255)),
    "red": ((70, 20, 32), (142, 42, 52), (255, 225, 170)),
}
THEME_OF = {"History": "warm", "Literature": "warm", "Art and culture": "warm",
            "Geography": "teal", "World records": "teal", "Food and drink": "teal",
            "Science": "green", "Animals": "green", "Human body": "green",
            "Space": "night", "Technology": "night", "Inventions": "night",
            "Famous people": "red", "Sports history": "red", "Languages": "red"}
SERIF_THEMES = {"warm", "red"}

LANGS = {
    "en": {"name": "English", "label": "DAILY QUIZ", "vote": "Vote in today's post", "title": "Daily Quiz",
           "ctas": ["Vote in the poll and tell me tomorrow if you got it.",
                    "Poll's open. No googling!",
                    "Pick one. Answer is in tomorrow's Story.",
                    "What's your pick? Poll below 👇"],
           "nopoll": "Drop your answer in the comments: A, B, C or D. Answer is in tomorrow's Story.",
           "right": "{p}% got this right", "fact": "Fact",
           "tags": ["#quiz", "#trivia", "#dailyquiz", "#generalknowledge", "#didyouknow"]},
    "bg": {"name": "Bulgarian", "label": "ДНЕВНА ВИКТОРИНА", "vote": "Гласувай в днешната публикация",
           "title": "Дневна викторина",
           "ctas": ["Гласувай в анкетата, утре ще кажа кой е верният.",
                    "Анкетата е отворена. Без Google!",
                    "Избери един. Отговорът е в утрешното Story.",
                    "Кой е твоят избор? Анкетата е отдолу 👇"],
           "nopoll": "Напиши отговора в коментар: A, B, C или D. Отговорът е в утрешното Story.",
           "right": "{p}% познаха", "fact": "Факт",
           "tags": ["#викторина", "#общакултура", "#любопитно", "#знаешличе", "#quiz"]},
}

HISTORY_FILE = "history.json"
PENDING_FILE = "pending.json"
SERIF_BOLD = ["/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"]
SANS_BOLD = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
SANS_REG = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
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
    difficulty = random.choices(["easy (most people get it)", "medium", "hard (only a few get it)"],
                                weights=[3, 5, 2])[0]
    local = ""
    if lang == "bg" and random.random() < 0.5:
        local = "- Give this one a Bulgarian or Balkan angle if it fits the topic naturally.\n"
    prompt = f"""You run an Instagram trivia account. Your voice: {HOST_STYLE}.
Write ONE multiple-choice question in {cfg['name']}, written natively (not translated).
Topic: {topic}. Difficulty: {difficulty}.
Rules:
- 4 options, each MAX 22 characters, exactly one correct, wrong ones plausible.
- The fact must be true and undisputed. Prefer a surprising or story-like angle over a dry textbook question.
{local}- Do not repeat or resemble these earlier questions: {json.dumps(recent, ensure_ascii=False)}
- "intro": 1-2 short sentences in your voice that make people curious. Never reveal the answer.
- "fact": the answer with one interesting detail, max 110 characters.
- "hashtags": 3 specific lowercase hashtags for this topic, no spaces, in {cfg['name']}.
Style rules for all text: sound like a real person. No em dashes. No emojis. Avoid cliches like
"Did you know", "Let's test your knowledge", "Get ready", "fascinating", "delve".
Question max 150 characters.
Reply with ONLY JSON, no markdown:
{{"topic": "...", "question": "...", "correct": "...", "wrong": ["...", "...", "..."], "intro": "...", "fact": "...", "hashtags": ["#...", "#...", "#..."]}}"""

    for attempt in range(3):
        msg = client.messages.create(model=MODEL, max_tokens=900, temperature=1.0,
                                     messages=[{"role": "user", "content": prompt}])
        text = msg.content[0].text.strip().replace("```json", "").replace("```", "").strip()
        try:
            data = json.loads(text)
            assert len(data["wrong"]) == 3 and data["correct"] and data["question"]
            options = [o.strip()[:25] for o in data["wrong"] + [data["correct"]]]
            assert len(set(options)) == 4
            correct = data["correct"].strip()[:25]
            random.shuffle(options)
            tags = [t if t.startswith("#") else "#" + t for t in data.get("hashtags", [])[:3]]
            return {"lang": lang, "theme": THEME_OF.get(topic, "teal"),
                    "topic": data.get("topic") or topic, "question": data["question"].strip(),
                    "options": options, "correct_index": options.index(correct),
                    "intro": data.get("intro", "").strip(), "fact": data.get("fact", "").strip(),
                    "hashtags": tags}
        except Exception as e:
            print(f"[{lang}] bad AI output (attempt {attempt + 1}): {e}")
    raise RuntimeError(f"Could not generate a valid {lang} quiz")


# ---------- 2. Image rendering ----------
def font(paths, size):
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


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


def background(h, theme):
    top, bottom, _ = PALETTES[theme]
    img = Image.new("RGB", (W, h))
    px = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        px.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    grain = Image.effect_noise((W, h), 24).convert("RGB")  # slight film grain, less "perfect"
    return Image.blend(img, grain, 0.05)


def render(quiz, path):
    """Feed image: the question with 4 options."""
    cfg, theme = LANGS[quiz["lang"]], quiz["theme"]
    accent = PALETTES[theme][2]
    img = background(FEED_H, theme)
    d = ImageDraw.Draw(img)
    m, y = 80, 80
    d.text((m, y), quiz["topic"].upper()[:28], font=font(SANS_BOLD, 38), fill=accent)
    d.line([(m, y + 58), (m + 90, y + 58)], fill=accent, width=4)
    d.text((m, y + 75), cfg["label"], font=font(SANS_REG, 28), fill=(215, 215, 225))
    y += 160
    q_font = font(SERIF_BOLD if theme in SERIF_THEMES else SANS_BOLD, 56)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m):
        d.text((m, y), line, font=q_font, fill="white")
        y += 72
    y += 36
    outline_style = hash(quiz["question"]) % 2 == 0  # two box styles, varies by quiz
    o_font = font(SANS_BOLD, 38)
    for i, option in enumerate(quiz["options"]):
        box_h = 118
        if outline_style:
            d.rounded_rectangle([m, y, W - m, y + box_h], radius=24, outline=accent, width=4)
            text_col, circle_fill, letter_col = "white", accent, PALETTES[theme][0]
        else:
            d.rounded_rectangle([m, y, W - m, y + box_h], radius=24, fill=(250, 248, 243))
            text_col, circle_fill, letter_col = PALETTES[theme][0], PALETTES[theme][1], "white"
        d.ellipse([m + 22, y + 21, m + 98, y + 97], fill=circle_fill)
        letter = "ABCD"[i]
        d.text((m + 60 - d.textlength(letter, font=o_font) / 2, y + 35), letter, font=o_font, fill=letter_col)
        lines = wrap(d, option, o_font, W - 2 * m - 160)[:2]
        ty = y + (box_h - len(lines) * 48) // 2
        for line in lines:
            d.text((m + 125, ty), line, font=o_font, fill=text_col)
            ty += 48
        y += box_h + 22
    d.text((m, FEED_H - 70), cfg["vote"] + "  >", font=font(SANS_REG, 28), fill=(215, 215, 225))
    img.save(path, "JPEG", quality=92)


def fetch_poll_percentages(media_id):
    """Reads the poll results of a post. Returns [pA, pB, pC, pD] in percent, or None."""
    try:
        r = requests.get(f"{GRAPH}/{media_id}/poll_attachment",
                         params={"access_token": os.environ["IG_ACCESS_TOKEN"]}, timeout=30)
        if not r.ok:
            return None
        data = r.json()
        data = data.get("poll_attachment", data)
        vals = [data.get(f"option_{c}_votes_percentage") for c in "abcd"]
        if any(v is None for v in vals):
            return None
        scale = 100 if sum(vals) <= 1.5 else 1  # API may give 0.62 or 62
        return [round(v * scale) for v in vals]
    except Exception:
        return None


def render_story(yesterday, path):
    """Daily Story: reminder + yesterday's answers (green = correct, red = wrong)."""
    img = background(STORY_H, "night")
    d = ImageDraw.Draw(img)
    accent = PALETTES["night"][2]
    m, y = 80, 230  # top ~230px is covered by Story UI
    d.text((m, y), "NEW QUIZZES ARE UP", font=font(SANS_BOLD, 58), fill="white")
    d.text((m, y + 85), "Новите викторини са тук", font=font(SANS_BOLD, 48), fill=accent)
    sub = font(SANS_REG, 32)
    d.text((m, y + 160), "Vote in today's posts  ↑", font=sub, fill=(215, 215, 225))
    d.text((m, y + 205), "Гласувай в днешните публикации  ↑", font=sub, fill=(215, 215, 225))
    y += 310

    if yesterday:
        d.text((m, y), "YESTERDAY'S ANSWERS · ОТГОВОРИ ОТ ВЧЕРА", font=font(SANS_BOLD, 26), fill=accent)
        y += 56
        q_font, o_font = font(SANS_BOLD, 32), font(SANS_BOLD, 28)
        small, mark_font = font(SANS_REG, 26), font(SANS_BOLD, 36)
        for quiz in yesterday:
            cfg = LANGS[quiz["lang"]]
            lines = wrap(d, quiz["question"], q_font, W - 2 * m)
            if len(lines) > 2:
                lines = lines[:2]
                lines[-1] = lines[-1].rstrip(" ,.;:") + "…"
            for line in lines:
                d.text((m, y), line, font=q_font, fill="white")
                y += 42
            y += 8
            pct = quiz.get("percentages")
            for i, option in enumerate(quiz["options"]):
                ok = i == quiz["correct_index"]
                d.rounded_rectangle([m, y, W - m, y + 52], radius=14,
                                    fill=(46, 160, 90) if ok else (190, 58, 68))
                d.text((m + 22, y + 10), "ABCD"[i], font=o_font, fill="white")
                d.text((m + 72, y + 10), option, font=o_font, fill="white")
                if pct:
                    label = f"{pct[i]}%"
                    d.text((W - m - 110 - d.textlength(label, font=o_font), y + 10), label, font=o_font, fill="white")
                d.text((W - m - 56, y + 4), "✓" if ok else "✗", font=mark_font, fill="white")
                y += 60
            y += 6
            if pct:
                d.text((m, y), cfg["right"].format(p=pct[quiz["correct_index"]]), font=small, fill=accent)
                y += 34
            if quiz.get("fact"):
                for line in wrap(d, f"{cfg['fact']}: {quiz['fact']}", small, W - 2 * m)[:2]:
                    d.text((m, y), line, font=small, fill=(225, 225, 235))
                    y += 34
            y += 26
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


def build_caption(quiz, with_poll):
    """Caption layout varies from day to day so posts don't look copy-pasted."""
    cfg = LANGS[quiz["lang"]]
    cta = random.choice(cfg["ctas"]) if with_poll else cfg["nopoll"]
    intro, question = quiz["intro"], quiz["question"]
    layout = random.choice(["intro_first", "question_first", "short"])
    if layout == "question_first":
        parts = [question, intro, cta]
    elif layout == "short":
        parts = [intro or question, cta]
    else:
        parts = [intro, question, cta]
    tags = quiz["hashtags"] + random.sample(cfg["tags"], 2)
    return "\n\n".join(p for p in parts if p) + "\n\n" + " ".join(tags)


def post_poll(image_url, quiz):
    poll = {f"option_{'abcd'[i]}": o for i, o in enumerate(quiz["options"])}
    try:
        return publish_container({"image_url": image_url, "caption": build_caption(quiz, True),
                                  "poll_attachment": json.dumps(poll, ensure_ascii=False)})
    except RuntimeError as e:
        print(f"Poll was rejected, posting without it. Reason: {e}")
        return publish_container({"image_url": image_url, "caption": build_caption(quiz, False)})


def post_story(image_url):
    return publish_container({"image_url": image_url, "media_type": "STORIES"})


# ---------- Daily run ----------
def main():
    history = load_json(HISTORY_FILE)
    yesterday = load_json(PENDING_FILE)  # quizzes posted in the previous run
    for quiz in yesterday:
        if quiz.get("media_id") and not DRY_RUN:
            quiz["percentages"] = fetch_poll_percentages(quiz["media_id"])
            print(f"[{quiz['lang']}] yesterday's poll results:", quiz["percentages"])

    topics = random.sample(TOPICS, 2)
    os.makedirs("out", exist_ok=True)
    done, errors, asked = [], [], []

    for lang, topic in zip(LANGS, topics):
        try:
            quiz = generate_quiz(lang, topic, history, asked)
            asked.append(quiz["question"])
            print(f"[{lang}] {quiz['question']} | {quiz['options']} | correct: {'ABCD'[quiz['correct_index']]}")
            print(f"[{lang}] caption:\n{build_caption(quiz, True)}\n")
            feed = f"out/{lang}_feed.jpg"
            render(quiz, feed)
            if not DRY_RUN:
                quiz["media_id"] = post_poll(upload_image(feed), quiz)
                print(f"[{lang}] poll post id:", quiz["media_id"])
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
