"""Daily Instagram quiz bot v7.

One run per day: an English and a Bulgarian quiz. POST_FORMAT decides what is posted:
  carousel (default): 4 slides = question / answers + vote reminder / backstory / answer
  reel:               a ~16 second video = question, answers with a 5 second countdown, then the answer
  both:               the carousel and the reel
A native Instagram poll is attached to each post (it shows under the post, not on a slide).
Reels need ffmpeg installed on the machine that runs this script.
"""
import hashlib
import json
import os
import random
import re
import subprocess
import time
from difflib import SequenceMatcher

import anthropic
import requests
from PIL import Image, ImageDraw, ImageFont
import sys
import reel_plus

# ---------- Settings you can edit ----------
GRAPH = os.environ.get("IG_GRAPH_URL", "https://graph.facebook.com/v21.0")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
DRY_RUN = os.environ.get("DRY_RUN") == "1"  # make images only, post nothing
SLIDES = int(os.environ.get("SLIDES", "4"))  # 1 = one image, 2 = question + answers, 3 = + backstory, 4 = + answer
NATIVE_POLL = os.environ.get("NATIVE_POLL", "1") == "1"  # attach a votable poll (shown under the post)
POLL_DURATION_EXTENDED = os.environ.get("POLL_DURATION_EXTENDED", "0") == "1"  # keep poll open indefinitely
POST_FORMAT = os.environ.get("POST_FORMAT", "reel")  # carousel | reel | both
POST_FORMAT = os.environ.get("POST_FORMAT", "reel")  # carousel | reel | both
# Which quizzes to make each run, one per entry. "en,en" = two English, "en,bg" = one English + one Bulgarian.
QUIZ_LANGS = [x.strip() for x in os.environ.get("QUIZ_LANGS", "en,en").split(",") if x.strip() in ("en", "bg")]
REEL_QUESTION_S = int(os.environ.get("REEL_QUESTION_S", "4"))  # seconds the question is shown
REEL_THINK_S = int(os.environ.get("REEL_THINK_S", "5"))  # seconds the answers + countdown are shown
REEL_ANSWER_S = int(os.environ.get("REEL_ANSWER_S", "7"))  # seconds the answer is shown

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
    "en": {"name": "English", "label": "DAILY QUIZ",
           "opener": "Vote in the poll below 👇",
           "ctas": ["Pick one, then swipe to the last slide for the answer.",
                    "No googling!",
                    "Swipe to the end to see if you got it.",
                    "The answer and the story behind it are on the last slide."],
           "nopoll": "Drop your answer in the comments: A, B, C or D. The answer is on the last slide.",
           "reel_ctas": ["Think fast, the answer comes at the end of the video.",
                         "No googling! Watch to the end for the answer.",
                         "Vote in the poll while the timer runs."],
           "reel_nopoll": "Drop your answer in the comments: A, B, C or D. Watch to the end for the answer.",
           "fact": "Fact",
           "swipe": "Swipe for the answers", "pick": "What's your pick?",
           "vote_below": "Vote in the poll below  ↓",
           "remind": "Haven't voted yet? The poll is below the post  ↓",
           "comment_below": "Comment your answer: A, B, C or D",
           "next_answer": "Answer on the next slide  >",
           "answer_label": "THE ANSWER", "follow": "New quiz every day",
           "backstory": "THE BACKSTORY",
           "tags": ["#quiz", "#trivia", "#dailyquiz", "#generalknowledge", "#didyouknow"]},
    "bg": {"name": "Bulgarian", "label": "ДНЕВНА ВИКТОРИНА",
           "opener": "Гласувай в анкетата отдолу 👇",
           "ctas": ["Избери един, после плъзни до последния слайд за отговора.",
                    "Без Google!",
                    "Плъзни до края и виж дали си познал.",
                    "Отговорът и историята зад него са на последния слайд."],
           "nopoll": "Напиши отговора в коментар: A, B, C или D. Отговорът е на последния слайд.",
           "reel_ctas": ["Мисли бързо, отговорът е в края на видеото.",
                         "Без Google! Гледай до края за отговора.",
                         "Гласувай в анкетата, докато върви таймерът."],
           "reel_nopoll": "Напиши отговора в коментар: A, B, C или D. Гледай до края за отговора.",
           "fact": "Факт",
           "swipe": "Плъзни за отговорите", "pick": "Кой е твоят избор?",
           "vote_below": "Гласувай в анкетата отдолу  ↓",
           "remind": "Не си гласувал? Анкетата е под публикацията  ↓",
           "comment_below": "Напиши отговора в коментар: A, B, C или D",
           "next_answer": "Отговорът е на следващия слайд  >",
           "answer_label": "ОТГОВОРЪТ", "follow": "Нова викторина всеки ден",
           "backstory": "ИСТОРИЯТА ОТЗАД",
           "tags": ["#викторина", "#общакултура", "#любопитно", "#знаешличе", "#quiz"]},
}

HISTORY_FILE = "history.json"
SERIF_BOLD = ["/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"]
SANS_BOLD = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
SANS_REG = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
W = 1080
FEED_H = 1350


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
# Hard duplicate check: a new quiz is rejected (and regenerated) if it is too close to an old one.
SIMILARITY_LIMIT = 0.72   # 0-1, how alike two questions are as text
WORD_OVERLAP_LIMIT = 0.6  # 0-1, share of the same words
ANSWER_MEMORY = 60        # a correct answer may not repeat within the last N quizzes of that language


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
    ][-50:] + list(avoid_extra)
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

CONTEXT (shown BEFORE the answer, on the backstory slide):
- 2-3 short sentences, max 280 characters.
- Give interesting background about the subject.
- Do NOT reveal, directly identify or strongly hint at the answer.
- Make people want to guess.

FACT (shown on the answer slide):
- Reveal the correct answer and explain WHY it is interesting.
- Include one memorable detail.
- Maximum 110 characters.

BACKGROUND (shown on the answer slide, AFTER the answer is known):
- 2-3 short sentences, max 260 characters.
- Tell the story or science behind the answer.
- Add something NEW: do not repeat the FACT or the CONTEXT.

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
  "background": "...",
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
                "background": data.get("background", "").strip(),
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


def draw_banner(d, text, m, accent, y=FEED_H - 215):
    """A highlighted pill that points people to the poll. Shrinks the text if it is too long."""
    size = 32
    f = font(SANS_BOLD, size)
    while d.textlength(text, font=f) > W - 2 * m - 60 and size > 20:
        size -= 2
        f = font(SANS_BOLD, size)
    d.rounded_rectangle([m, y, W - m, y + 84], radius=42, outline=accent, width=3)
    tw = d.textlength(text, font=f)
    d.text(((W - tw) / 2, y + 42 - size * 0.62), text, font=f, fill=accent)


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


def render_options_slide(quiz, path, poll):
    """Slide 2: the 4 answers + a pill pointing to the poll below the post."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    cfg = LANGS[quiz["lang"]]
    y, q_font = 250, question_font(quiz, 42)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m)[:3]:
        d.text((m, y), line, font=q_font, fill="white")
        y += 56
    draw_options(d, quiz, max(y + 40, 450), m, accent)
    draw_banner(d, cfg["vote_below"] if poll else cfg["comment_below"], m, accent)
    draw_footer(d, cfg["pick"], m)
    img.save(path, "JPEG", quality=92)


def render_context_slide(quiz, path, poll):
    """Slide 3: the backstory (no spoilers) + a kind reminder to vote."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    cfg = LANGS[quiz["lang"]]
    d.text((m, 270), cfg["backstory"], font=font(SANS_BOLD, 34), fill=accent)
    body = font(SERIF_BOLD if quiz["theme"] in SERIF_THEMES else SANS_REG, 44)
    y = 350
    for line in wrap(d, quiz["context"], body, W - 2 * m)[:11]:
        d.text((m, y), line, font=body, fill="white")
        y += 64
    draw_banner(d, cfg["remind"] if poll else cfg["comment_below"], m, accent)
    draw_footer(d, cfg["next_answer"], m)
    img.save(path, "JPEG", quality=92)


def draw_answer_body(d, quiz, accent, m, top):
    """Answer label, small question, green/red options, fact and background, starting at y=top."""
    cfg = LANGS[quiz["lang"]]
    d.text((m, top), cfg["answer_label"], font=font(SANS_BOLD, 34), fill=accent)

    y, q_font = top + 55, question_font(quiz, 38)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m)[:3]:
        d.text((m, y), line, font=q_font, fill="white")
        y += 50
    y += 20

    o_font, mark_font = font(SANS_BOLD, 34), font(SANS_BOLD, 40)
    for i, option in enumerate(quiz["options"]):
        ok = i == quiz["correct_index"]
        d.rounded_rectangle([m, y, W - m, y + 68], radius=18, fill=(46, 160, 90) if ok else (190, 58, 68))
        d.text((m + 24, y + 14), "ABCD"[i], font=o_font, fill="white")
        d.text((m + 84, y + 14), option, font=o_font, fill="white")
        d.text((W - m - 56, y + 10), "✓" if ok else "✗", font=mark_font, fill="white")
        y += 80
    y += 24

    if quiz.get("fact"):
        f_font = font(SANS_BOLD, 34)
        for line in wrap(d, f"{cfg['fact']}: {quiz['fact']}", f_font, W - 2 * m)[:3]:
            d.text((m, y), line, font=f_font, fill=accent)
            y += 46
        y += 18

    extra = quiz.get("background") or quiz.get("context")
    if extra:
        b_font = font(SANS_REG, 30)
        for line in wrap(d, extra, b_font, W - 2 * m)[:6]:
            d.text((m, y), line, font=b_font, fill=(230, 230, 238))
            y += 42


def render_answer_slide(quiz, path):
    """Slide 4: the answer (green = correct, red = wrong), the fact and some background."""
    img, d, accent, m = slide_base(quiz)
    draw_header(d, quiz, accent, m)
    draw_answer_body(d, quiz, accent, m, 250)
    draw_footer(d, LANGS[quiz["lang"]]["follow"], m)
    img.save(path, "JPEG", quality=92)


def render_slides(quiz, prefix, poll):
    """Returns the list of image files for one quiz, depending on SLIDES.
    poll=False changes the 'vote in the poll' texts to 'comment your answer'."""
    if SLIDES <= 1:
        render_single(quiz, f"{prefix}_1.jpg")
        return [f"{prefix}_1.jpg"]

    files = []

    def next_path():
        files.append(f"{prefix}_{len(files) + 1}.jpg")
        return files[-1]

    render_question_slide(quiz, next_path())
    render_options_slide(quiz, next_path(), poll)
    if SLIDES >= 3 and quiz.get("context"):
        render_context_slide(quiz, next_path(), poll)
    if SLIDES >= 4:
        render_answer_slide(quiz, next_path())
    return files


# ---------- 2b. Reel (video) ----------
REEL_H = 1080 * 16 // 9  # 1920, 9:16
REEL_TOP = 280           # the Reels interface covers roughly the top 250px and bottom 340px


def reel_base(quiz):
    theme = quiz["theme"]
    img = background(REEL_H, theme)
    return img, ImageDraw.Draw(img), PALETTES[theme][2], 80


def render_reel_question(quiz, path):
    img, d, accent, m = reel_base(quiz)
    draw_header(d, quiz, accent, m, y=REEL_TOP)
    q_font = question_font(quiz, 80)
    lines = wrap(d, quiz["question"], q_font, W - 2 * m)
    y = max(620, (REEL_H - len(lines) * 104) // 2 - 60)
    for line in lines:
        d.text((m, y), line, font=q_font, fill="white")
        y += 104
    img.save(path, "JPEG", quality=92)


def render_reel_options(quiz, path, seconds_left):
    """The 4 answers plus a countdown circle."""
    img, d, accent, m = reel_base(quiz)
    draw_header(d, quiz, accent, m, y=REEL_TOP)
    y, q_font = REEL_TOP + 190, question_font(quiz, 44)
    for line in wrap(d, quiz["question"], q_font, W - 2 * m)[:3]:
        d.text((m, y), line, font=q_font, fill="white")
        y += 58
    y = draw_options(d, quiz, y + 40, m, accent)
    cx, cy, r = W // 2, y + 110, 72
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=accent, width=6)
    d.text((cx, cy), str(seconds_left), font=font(SANS_BOLD, 84), fill=accent, anchor="mm")
    img.save(path, "JPEG", quality=92)


def render_reel_answer(quiz, path):
    img, d, accent, m = reel_base(quiz)
    draw_header(d, quiz, accent, m, y=REEL_TOP)
    draw_answer_body(d, quiz, accent, m, REEL_TOP + 190)
    img.save(path, "JPEG", quality=92)


def render_reel_frames(quiz, prefix):
    """Returns [(image_path, seconds_on_screen), ...] for the reel."""
    frames = []
    path = f"{prefix}_reel_q.jpg"
    render_reel_question(quiz, path)
    frames.append((path, REEL_QUESTION_S))
    for n in range(REEL_THINK_S, 0, -1):
        path = f"{prefix}_reel_o{n}.jpg"
        render_reel_options(quiz, path, n)
        frames.append((path, 1))
    path = f"{prefix}_reel_a.jpg"
    render_reel_answer(quiz, path)
    frames.append((path, REEL_ANSWER_S))
    return frames


def make_video(frames, out_path):
    """Turns the frames into an Instagram-ready MP4 (H.264 + silent AAC track, 30 fps, 1080x1920)."""
    list_path = out_path + ".txt"
    with open(list_path, "w", encoding="utf-8") as f:
        for path, secs in frames:
            f.write(f"file '{os.path.abspath(path)}'\nduration {secs}\n")
        f.write(f"file '{os.path.abspath(frames[-1][0])}'\n")  # last frame repeated so its duration counts
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", list_path,
           "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
           "-vf", "fps=30,format=yuv420p",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-g", "60",
           "-c:a", "aac", "-b:a", "128k", "-shortest",
           "-movflags", "+faststart", "-use_editlist", "0", out_path]
    subprocess.run(cmd, check=True)
    return out_path


# ---------- 3. Public hosting (Cloudinary) ----------
def upload_file(path, kind="image"):
    cloud = os.environ["CLOUDINARY_CLOUD_NAME"]
    key = os.environ["CLOUDINARY_API_KEY"]
    secret = os.environ["CLOUDINARY_API_SECRET"]
    ts = str(int(time.time()))
    signature = hashlib.sha1(f"timestamp={ts}{secret}".encode()).hexdigest()
    with open(path, "rb") as f:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/{kind}/upload",
                          data={"api_key": key, "timestamp": ts, "signature": signature},
                          files={"file": f}, timeout=300)
    check(r)
    return r.json()["secure_url"]


def upload_image(path):
    return upload_file(path, "image")


def upload_video(path):
    return upload_file(path, "video")


# ---------- 4. Instagram ----------
def check(r):
    if not r.ok:
        raise RuntimeError(f"{r.request.method} {r.url.split('?')[0]} -> {r.status_code}: {r.text}")


def wait_until_ready(container_id, token, tries=30):
    for _ in range(tries):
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


class ContainerCreationError(RuntimeError):
    """Raised before media_publish, so a safe no-poll fallback can be attempted."""


def create_container(params):
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    try:
        r = requests.post(f"{GRAPH}/{ig_id}/media", data={**params, "access_token": token}, timeout=60)
        check(r)
        cid = r.json()["id"]
        wait_until_ready(cid, token, tries=90 if params.get("media_type") == "REELS" else 30)
        return cid
    except Exception as e:
        # This happens before media_publish. No Instagram post has gone live yet.
        raise ContainerCreationError(str(e)) from e


def publish_container(params):
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    cid = create_container(params)

    # Do not retry/repost if this call errors: the publish outcome may be ambiguous.
    r = requests.post(f"{GRAPH}/{ig_id}/media_publish",
                      data={"creation_id": cid, "access_token": token}, timeout=60)
    check(r)
    result = r.json()

    # Meta can publish the post but report that the poll add-on was not attached.
    add_on_status = result.get("caption_add_on_attachment_status")
    if add_on_status:
        print(f"WARNING: Instagram poll attachment status: {add_on_status}")
    if result.get("config_issue"):
        print(f"Instagram publish warning: {result['config_issue']}")

    return result["id"]


def publish_post(image_urls, caption, extra=None):
    """One image -> single post. Several images -> carousel."""
    extra = extra or {}
    if len(image_urls) == 1:
        return publish_container({"image_url": image_urls[0], "caption": caption, **extra})
    children = [create_container({"image_url": u, "is_carousel_item": "true"}) for u in image_urls]
    return publish_container({"media_type": "CAROUSEL", "children": ",".join(children),
                              "caption": caption, **extra})


def publish_reel(video_url, caption, extra=None):
    return publish_container({"media_type": "REELS", "video_url": video_url, "caption": caption,
                              "share_to_feed": "true", **(extra or {})})


def build_caption(quiz, with_poll, reel=False):
    """Caption layout varies from day to day. With a poll, it opens with a 'vote below' line."""
    cfg = LANGS[quiz["lang"]]
    if reel:
        cta = random.choice(cfg["reel_ctas"]) if with_poll else cfg["reel_nopoll"]
    else:
        cta = random.choice(cfg["ctas"]) if with_poll else cfg["nopoll"]
    intro, question = quiz["intro"], quiz["question"]
    layout = random.choice(["intro_first", "question_first", "short"])
    if layout == "question_first":
        parts = [question, intro, cta]
    elif layout == "short":
        parts = [intro or question, cta]
    else:
        parts = [intro, question, cta]
    if with_poll:
        parts.insert(0, cfg["opener"])
    tags = quiz["hashtags"] + random.sample(cfg["tags"], 2)
    return "\n\n".join(p for p in parts if p) + "\n\n" + " ".join(tags)


def make_poll_params(quiz):
    """Build and validate Meta's option_a..option_d poll payload."""
    options = [str(o).strip() for o in quiz["options"]]
    if not 2 <= len(options) <= 4:
        raise ValueError(f"Instagram polls need 2-4 options; got {len(options)}")
    if any(not o or len(o) > 25 for o in options):
        raise ValueError("Each Instagram poll option must be 1-25 characters.")
    poll = {f"option_{'abcd'[i]}": o for i, o in enumerate(options)}
    payload = json.dumps(poll, ensure_ascii=False)
    if len(payload) > 200:
        raise ValueError(f"Poll payload is {len(payload)} characters; Meta allows 200.")
    params = {"poll_attachment": payload}
    if POLL_DURATION_EXTENDED:
        params["is_poll_duration_extended"] = "true"
    return params


def post_carousel(quiz, prefix):
    """Renders, uploads and publishes one carousel. Falls back to a no-poll post if the poll is rejected."""
    if NATIVE_POLL:
        try:
            caption = build_caption(quiz, True)
            print(f"[{quiz['lang']}] caption:\n{caption}\n")
            urls = [upload_image(f) for f in render_slides(quiz, prefix, poll=True)]
            return publish_post(urls, caption, make_poll_params(quiz))
        except (ContainerCreationError, ValueError) as e:
            # Rejected before publishing, so no post went live. Retry once without the poll.
            print(f"Poll rejected; posting without a poll (slides re-rendered). Reason: {e}")

    caption = build_caption(quiz, False)
    print(f"[{quiz['lang']}] caption:\n{caption}\n")
    urls = [upload_image(f) for f in render_slides(quiz, prefix, poll=False)]
    return publish_post(urls, caption)


def post_reel(quiz, prefix):
    """Renders the video, uploads it and publishes it as a reel. Falls back to no poll if the poll is rejected."""
    video_path = make_video(render_reel_frames(quiz, prefix), f"{prefix}_reel.mp4")
    video_url = upload_video(video_path)
    if NATIVE_POLL:
        try:
            caption = build_caption(quiz, True, reel=True)
            print(f"[{quiz['lang']}] reel caption:\n{caption}\n")
            return publish_reel(video_url, caption, make_poll_params(quiz))
        except (ContainerCreationError, ValueError) as e:
            print(f"Poll rejected; posting the reel without a poll. Reason: {e}")
    caption = build_caption(quiz, False, reel=True)
    print(f"[{quiz['lang']}] reel caption:\n{caption}\n")
    return publish_reel(video_url, caption)


# ---------- Daily run ----------
def main():
    history = load_json(HISTORY_FILE)
    topics = random.sample(TOPICS, len(QUIZ_LANGS))
    os.makedirs("out", exist_ok=True)
    done, errors, asked = [], [], []
    want_carousel = POST_FORMAT in ("carousel", "both")
    want_reel = POST_FORMAT in ("reel", "both")

    #for lang, topic in zip(LANGS, topics):
    for n, (lang, topic) in enumerate(zip(QUIZ_LANGS, topics), start=1):
        try:
            quiz = generate_quiz(lang, topic, history, asked)
            asked.append(quiz["question"])
            print(f"[{lang}] {quiz['question']} | {quiz['options']} | correct: {'ABCD'[quiz['correct_index']]}")
            #prefix = f"out/{lang}"
            prefix = f"out/{n}_{lang}"
            if DRY_RUN:
                if want_carousel:
                    render_slides(quiz, prefix, poll=NATIVE_POLL)
                    print(f"[{lang}] caption:\n{build_caption(quiz, NATIVE_POLL)}\n")
                if want_reel:
                    make_video(render_reel_frames(quiz, prefix), f"{prefix}_reel.mp4")
                    print(f"[{lang}] reel caption:\n{build_caption(quiz, NATIVE_POLL, reel=True)}\n")
                done.append(quiz)
                continue
            for wanted, name, poster, key in ((want_carousel, "carousel", post_carousel, "media_id"),
                                              (want_reel, "reel", post_reel, "reel_id")):
                if not wanted:
                    continue
                try:
                    quiz[key] = poster(quiz, prefix)
                    print(f"[{lang}] {name} id:", quiz[key])
                except Exception as e:
                    print(f"[{lang}] {name} FAILED: {e}")
                    errors.append(f"{lang} {name}: {e}")
            if quiz.get("media_id") or quiz.get("reel_id"):
                done.append(quiz)  # recorded in history so it is not asked again
        except Exception as e:
            print(f"[{lang}] FAILED: {e}")
            errors.append(str(e))

    if DRY_RUN:
        print("DRY RUN: files saved in out/, nothing posted.")
    else:
        history += [{"lang": q["lang"], "question": q["question"], "topic": q["topic"],
                     "options": q["options"], "correct_index": q["correct_index"],
                     "media_id": q.get("media_id"), "reel_id": q.get("reel_id")} for q in done]
        save_json(HISTORY_FILE, history[-400:])
    if errors:
        raise RuntimeError("; ".join(errors))


if __name__ == "__main__":
    main()
