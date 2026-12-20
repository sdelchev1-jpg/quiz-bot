"""Daily Instagram quiz bot v5.1 (with history tracking).

One run per day:
1. An English and a Bulgarian quiz, each a carousel post:
   slide 1 = the question, slide 2 = the 4 answers, slide 3 = the backstory (no spoilers).
   A native Instagram poll is attached so people can vote.
2. ONE Story: "new quizzes are up" + yesterday's answers, real poll percentages and a fun fact.

History: every posted quiz is saved in history.json. New quizzes are checked against it,
so the same question (or the same answer) is not asked again.
"""
import hashlib
import json
import os
import random
import re
import time
from difflib import SequenceMatcher

import anthropic
import requests
from PIL import Image, ImageChops, ImageDraw, ImageFont

# ---------- Settings you can edit ----------
GRAPH = os.environ.get("IG_GRAPH_URL", "https://graph.facebook.com/v21.0")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
DRY_RUN = os.environ.get("DRY_RUN") == "1"  # make images only, post nothing
SLIDES = int(os.environ.get("SLIDES", "3"))  # 1 = one image, 2 = question + answers, 3 = + backstory
NATIVE_POLL = os.environ.get("NATIVE_POLL", "1") == "1"  # attach a votable poll (shown under the post)

# History check settings
HISTORY_IN_PROMPT = 50    # how many past questions the AI is shown and told not to repeat
SIMILARITY_LIMIT = 0.72   # 0-1, how alike two questions are as text (lower = stricter)
WORD_OVERLAP_LIMIT = 0.6  # 0-1, share of the same words (lower = stricter)
ANSWER_MEMORY = 60        # a correct answer may not repeat within the last N quizzes of that language

# Describe YOUR voice here. The AI writes the captions in this voice. Be specific!
HOST_STYLE = ("a friendly teacher who loves interesting facts for the world that we live in.He likes explaining the world and different phenomenas to others."
              "a friendly teacher who enjoys watching the show who wants to be a millionaire and the questions that are asked there."
              "a dry joke now and then, talks to followers like friends, never like a press release")


TOPICS = [
    "Animals and wildlife",
    "Countries and geography",
    "Amazing nature",
    "Space and planets",
    "Food and origins",
    "Human body",
    "Everyday science",
    "Inventions and discoveries",
    "Famous historical events",
    "World records",
    "Oceans and sea life",
    "Ancient civilizations",
    "Famous people",
    "Extreme weather",
    "Plants and nature",
    "Technology",
    "Unusual laws and traditions",
    "Sports and world records",
    "Languages and origins",
    "Mysteries of the natural world"
]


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
           "swipe": "Swipe for the answers", "pick": "What's your pick?", "story": "Answer in tomorrow's Story",
           "backstory": "THE BACKSTORY",
           "tags": ["#quiz", "#trivia", "#dailyquiz", "#generalknowledge", "#didyouknow"]},
    "bg": {"name": "Bulgarian", "label": "ДНЕВНА ВИКТОРИНА", "vote": "Гласувай в днешната публикация",
           "title": "Дневна викторина",
           "ctas": ["Гласувай в анкетата, утре ще кажа кой е верният.",
                    "Анкетата е отворена. Без Google!",
                    "Избери един. Отговорът е в утрешното Story.",
                    "Кой е твоят избор? Анкетата е отдолу 👇"],
           "nopoll": "Напиши отговора в коментар: A, B, C или D. Отговорът е в утрешното Story.",
           "right": "{p}% познаха", "fact": "Факт",
           "swipe": "Плъзни за отговорите", "pick": "Кой е твоят избор?", "story": "Отговорът е в утрешното Story",
           "backstory": "ИСТОРИЯТА ОТЗАД",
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
def _norm(text):
    return " ".join(re.findall(r"\w+", text.lower()))


def find_duplicate(question, correct, history, lang, avoid_extra=()):
    """Returns a short reason if the quiz repeats an old one, otherwise None."""
    new_q, new_a = _norm(question), _norm(correct)
    new_words = {w for w in new_q.split() if len(w) > 3}

    old_questions = [h["question"] for h in history if h.get("lang") == lang] + list(avoid_extra)
    for old in old_questions:
        old_q = _norm(old)
        ratio = SequenceMatcher(None, new_q, old_q).ratio()
        old_words = {w for w in old_q.split() if len(w) > 3}
        overlap = len(new_words & old_words) / max(1, len(new_words | old_words))
        if ratio >= SIMILARITY_LIMIT or overlap >= WORD_OVERLAP_LIMIT:
            return f"too similar to an earlier question: {old}"

    for h in [h for h in history if h.get("lang") == lang][-ANSWER_MEMORY:]:
        opts, idx = h.get("options"), h.get("correct_index")
        if opts and idx is not None and _norm(opts[idx]) == new_a:
            return f"same correct answer as an earlier question: {opts[idx]}"
    return None


def generate_quiz(lang, topic, history, avoid_extra=()):
    client = anthropic.Anthropic()
    cfg = LANGS[lang]

    recent = [
        h["question"] for h in history if h.get("lang") == lang
    ][-HISTORY_IN_PROMPT:] + list(avoid_extra)
    recent_block = "\n".join(f"- {q}" for q in recent) or "- (none yet)"

    difficulty = random.choices(
        ["easy", "medium", "challenging"],
        weights=[4, 4, 2]
    )[0]

    local = ""
    if lang == "bg" and random.random() < 0.5:
        local = (
            "- When natural, use a Bulgarian or Balkan angle "
            "that would interest a general audience.\n"
        )

    prompt = f"""You create a popular daily Instagram general knowledge quiz.

Your voice: {HOST_STYLE}

LANGUAGE: {cfg['name']}
TOPIC: {topic}
DIFFICULTY: {difficulty}

ALREADY USED (do not repeat these questions or their facts):
{recent_block}

YOUR GOAL:
Create a question that an ordinary curious person would genuinely
enjoy answering. It should be interesting to a broad audience,
not require specialist knowledge or obscure historical research.

QUESTION STYLE:

Prefer straightforward, concrete, curiosity-driven questions.

Good examples of the TYPE of question we want:

- Which country has the most islands in the world?
- Which animal was once close to extinction because of hunting?
- Why did the population of blue whales dramatically decline?
- Which planet has the shortest day?
- What is the only mammal capable of true flight?
- Which country invented paper?
- What is the world's largest desert?
- Which animal can survive being frozen?
- Why do flamingos turn pink?
- Which everyday food was once considered a luxury?

These are examples of style, NOT questions to copy.

QUESTION REQUIREMENTS:

1. Ask one clear question about one interesting fact.
2. Use familiar subjects: countries, animals, nature, space,
   food, inventions, famous people, history and everyday science.
3. Prefer facts people can understand without background knowledge.
4. The question should be interesting even to someone who
   doesn't normally enjoy quizzes.
5. Prefer questions with a concrete answer: a country, animal,
   number, place, invention, person or scientific fact.
6. Occasionally ask WHY something happened, especially when
   the explanation is surprising or has a good story behind it.
7. Avoid obscure names, minor historical details, forgotten
   events, specialist terminology and academic trivia.
8. Avoid questions about pseudonyms, hotel registrations,
   middle names, random dates or insignificant personal details.
9. Avoid questions that depend on subjective opinions.
10. Avoid misleading superlatives or facts that are disputed.
11. Make the question short, natural and easy to understand.
12. The answer should be something people find satisfying
    and interesting to discover.

DIFFICULTY:
- Easy: Most people can make an educated guess.
- Medium: People may know the subject but not the exact fact.
- Challenging: A surprising fact that is still understandable
  to a general audience.
- Even challenging questions must never become obscure trivia.

ANSWER OPTIONS:
- Exactly 4 options.
- Exactly 1 correct answer.
- Wrong answers must be plausible but clearly distinguishable.
- Each option MAX 22 characters.
- All options should belong to the same category.
- No joke answers or obviously ridiculous alternatives.
- Avoid answers that could also reasonably be correct.

FACT CHECKING:
- Use established, verifiable facts.
- Never invent statistics, historical events or explanations.
- Be particularly careful with claims involving "first",
  "largest", "oldest", "most" and extinction dates.
- If a claim depends on a definition, use a more precise question.
- Prefer well-established facts over viral internet myths.

INTRO:
- 1-2 short sentences.
- Create curiosity without revealing the answer.
- Sound conversational and friendly.

CONTEXT:
- 2-3 short sentences, max 280 characters.
- Give interesting background about the subject.
- Do NOT reveal, directly identify or strongly hint at the answer.
- Make people want to guess.

FACT:
- Reveal the correct answer and explain WHY it is interesting.
- Include one memorable detail.
- Maximum 110 characters.

HASHTAGS:
- 3 specific lowercase hashtags.
- In {cfg['name']}.

{local}

STYLE:
- Sound like a real, friendly person.
- Short, simple sentences.
- No em dashes.
- No emojis.
- No clickbait.
- No academic language.
- Avoid clichés like "Did you know", "Let's test your knowledge",
  "Get ready", "fascinating" and "delve".

QUESTION MAX 150 CHARACTERS.

Return ONLY valid JSON:
{{
  "topic": "...",
  "question": "...",
  "correct": "...",
  "wrong": ["...", "...", "..."],
  "intro": "...",
  "context": "...",
  "fact": "...",
  "hashtags": ["#...", "#...", "#..."]
}}"""

    feedback = ""
    for attempt in range(3):
        msg = client.messages.create(
            model=MODEL,
            max_tokens=4000,
            messages=[{"role": "user", "content": prompt + feedback}]
        )

        text = "".join(
            b.text for b in msg.content
            if getattr(b, "type", "") == "text"
        )
        text = text.strip().replace("```json", "").replace("```", "").strip()

        try:
            data = json.loads(text)

            assert len(data["wrong"]) == 3
            assert data["correct"] and data["question"]

            options = [
                o.strip() for o in data["wrong"] + [data["correct"]]
            ]

            assert all(len(o) <= 22 for o in options)
            assert len(set(options)) == 4

            correct = data["correct"].strip()

            # Hard history check: reject a quiz that repeats an old question or answer.
            dup = find_duplicate(data["question"], correct, history, lang, avoid_extra)
            if dup:
                feedback = (f"\n\nYour previous attempt was rejected: {dup}. "
                            f"Choose a clearly different fact and a different correct answer.")
                raise ValueError(f"duplicate, {dup}")

            random.shuffle(options)

            tags = [
                t if t.startswith("#") else "#" + t
                for t in data.get("hashtags", [])[:3]
            ]

            return {
                "lang": lang,
                "theme": THEME_OF.get(topic, "teal"),
                "topic": data.get("topic") or topic,
                "question": data["question"].strip(),
                "options": options,
                "correct_index": options.index(correct),
                "intro": data.get("intro", "").strip(),
                "context": data.get("context", "").strip(),
                "fact": data.get("fact", "").strip(),
                "box_style": random.choice(["outline", "filled"]),
                "hashtags": tags
            }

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


def slide_base(quiz):
    theme = quiz["theme"]
    img = background(FEED_H, theme)
    return img, ImageDraw.Draw(img), PALETTES[theme][2], 80


def draw_header(d, quiz, accent, m, y=80):
    d.text((m, y), quiz["topic"].upper()[:28], font=font(SANS_BOLD, 38), fill=accent)
    d.line([(m, y + 58), (m + 90, y + 58)], fill=accent, width=4)
    d.text((m, y + 75), LANGS[quiz["lang"]]["label"], font=font(SANS_REG, 28), fill=(215, 215, 225))


def draw_footer(d, text, m):
    d.text((m, FEED_H - 70), text, font=font(SANS_REG, 28), fill=(215, 215, 225))


def question_font(quiz, size):
    return font(SERIF_BOLD if quiz["theme"] in SERIF_THEMES else SANS_BOLD, size)


def draw_options(d, quiz, y, m, accent):
    theme, o_font, box_h = quiz["theme"], font(SANS_BOLD, 38), 118
    for i, option in enumerate(quiz["options"]):
        if quiz["box_style"] == "outline":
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
    return y


def render_single(quiz, path):
    """One image: question + 4 options."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    y, q_font = 240, question_font(quiz, 56)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m):
        d.text((m, y), line, font=q_font, fill="white")
        y += 72
    draw_options(d, quiz, y + 36, m, accent)
    draw_footer(d, LANGS[quiz["lang"]]["pick"], m)
    img.save(path, "JPEG", quality=92)


def render_question_slide(quiz, path):
    """Slide 1: just the question, big."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    q_font = question_font(quiz, 76)
    lines = wrap(d, quiz["question"], q_font, W - 2 * m)
    y = max(300, (FEED_H - len(lines) * 100) // 2 - 20)
    for line in lines:
        d.text((m, y), line, font=q_font, fill="white")
        y += 100
    draw_footer(d, LANGS[quiz["lang"]]["swipe"] + "  >", m)
    img.save(path, "JPEG", quality=92)


def render_options_slide(quiz, path):
    """Slide 2: the 4 answers (the question repeated small so the slide stands on its own)."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    y, q_font = 250, question_font(quiz, 42)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m)[:3]:
        d.text((m, y), line, font=q_font, fill="white")
        y += 56
    draw_options(d, quiz, max(y + 40, 450), m, accent)
    draw_footer(d, LANGS[quiz["lang"]]["pick"], m)
    img.save(path, "JPEG", quality=92)


def render_context_slide(quiz, path):
    """Slide 3: the backstory. Written without giving the answer away."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    cfg = LANGS[quiz["lang"]]
    d.text((m, 270), cfg["backstory"], font=font(SANS_BOLD, 34), fill=accent)
    body = font(SERIF_BOLD if quiz["theme"] in SERIF_THEMES else SANS_REG, 44)
    y = 350
    for line in wrap(d, quiz["context"], body, W - 2 * m)[:11]:
        d.text((m, y), line, font=body, fill="white")
        y += 64
    draw_footer(d, cfg["story"], m)
    img.save(path, "JPEG", quality=92)


def render_slides(quiz, prefix):
    """Returns the list of image files for one quiz, depending on SLIDES."""
    if SLIDES <= 1:
        render_single(quiz, f"{prefix}_1.jpg")
        return [f"{prefix}_1.jpg"]
    render_question_slide(quiz, f"{prefix}_1.jpg")
    render_options_slide(quiz, f"{prefix}_2.jpg")
    files = [f"{prefix}_1.jpg", f"{prefix}_2.jpg"]
    if SLIDES >= 3 and quiz.get("context"):
        render_context_slide(quiz, f"{prefix}_3.jpg")
        files.append(f"{prefix}_3.jpg")
    return files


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


def create_container(params):
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    r = requests.post(f"{GRAPH}/{ig_id}/media", data={**params, "access_token": token}, timeout=60)
    check(r)
    cid = r.json()["id"]
    wait_until_ready(cid, token)
    return cid


def publish_container(params):
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    cid = create_container(params)
    r = requests.post(f"{GRAPH}/{ig_id}/media_publish",
                      data={"creation_id": cid, "access_token": token}, timeout=60)
    check(r)
    return r.json()["id"]


def publish_post(image_urls, caption, extra=None):
    """One image -> single post. Several images -> carousel."""
    extra = extra or {}
    if len(image_urls) == 1:
        return publish_container({"image_url": image_urls[0], "caption": caption, **extra})
    children = [create_container({"image_url": u, "is_carousel_item": "true"}) for u in image_urls]
    return publish_container({"media_type": "CAROUSEL", "children": ",".join(children),
                              "caption": caption, **extra})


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


def post_quiz(image_urls, quiz):
    if NATIVE_POLL:
        poll = {f"option_{'abcd'[i]}": o for i, o in enumerate(quiz["options"])}
        try:
            return publish_post(image_urls, quiz["caption"],
                                {"poll_attachment": json.dumps(poll, ensure_ascii=False)})
        except RuntimeError as e:
            print(f"Poll was rejected, posting without it. Reason: {e}")
    return publish_post(image_urls, build_caption(quiz, False))


def post_story(image_url):
    return publish_container({"image_url": image_url, "media_type": "STORIES"})


# ---------- Daily run ----------
def main():
    history = load_json(HISTORY_FILE)
    print(f"History: {len(history)} quizzes already asked.")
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
            quiz["caption"] = build_caption(quiz, NATIVE_POLL)
            print(f"[{lang}] caption:\n{quiz['caption']}\n")
            files = render_slides(quiz, f"out/{lang}")
            if not DRY_RUN:
                quiz["media_id"] = post_quiz([upload_image(f) for f in files], quiz)
                print(f"[{lang}] post id:", quiz["media_id"])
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
        # The history also keeps the answer options, so repeated ANSWERS can be caught later.
        history += [{"lang": q["lang"], "question": q["question"], "topic": q["topic"],
                     "options": q["options"], "correct_index": q["correct_index"],
                     "media_id": q.get("media_id")} for q in done]
        save_json(HISTORY_FILE, history[-400:])
    if errors:
        raise RuntimeError("; ".join(errors))


if __name__ == "__main__":
    main()
