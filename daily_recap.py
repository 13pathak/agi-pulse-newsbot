#!/usr/bin/env python3
"""Daily recap video: the day's strongest AI stories as one short captioned video for X.

Once a day, the first news run at or after `recap.at_ist` (config.yaml) turns the best
stories delivered since the last recap into a silent, captioned video and sends it to
Telegram with a ready-made X post. Pillow draws the cards and ffmpeg encodes them. The
text on screen is the reviewed headline and a sentence of the reviewed draft, so no extra
Gemini call is made. Nothing is posted automatically. See DAILY_RECAP.md.

  python daily_recap.py --due            exit 0 if a recap is due now (used by the workflow)
  python daily_recap.py                  send the recap if it is due, then remember the day
  python daily_recap.py --force          send a recap of the last 24 hours now; remembers nothing
  python daily_recap.py --out FILE.mp4   only render it to FILE: no Telegram, no state change
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import newsbot as nb

log = logging.getLogger("daily_recap")

ROOT = Path(__file__).resolve().parent
RECAP_PATH = ROOT / "state" / "recap.json"   # {"date", "sent_at", "stories"} of the last recap sent
DEFAULTS = {"enabled": True, "at_ist": "21:00", "stories": 5, "min_stories": 3,
            "width": 1080, "height": 1350, "brand": "AI NEWS TODAY", "handle": ""}
FIRST_WINDOW_HOURS = 24   # with no earlier recap (or --force / --out), look back this far
MAX_WINDOW_HOURS = 36     # never reach further back than this, even after missed days
FPS = 30
INTRO_SECONDS, OUTRO_SECONDS = 2.5, 3.0
FADE_IN, FADE_OUT = 0.4, 0.2   # seconds
CAPTION_LIMIT = 1024
X_LIMIT = 280

CATEGORY_LABELS = {"primary": "ANNOUNCEMENT", "research": "RESEARCH", "policy": "POLICY",
                   "paper": "PAPER", "model": "OPEN MODEL", "news": "NEWS"}
ACCENTS = {"primary": (167, 139, 250), "research": (45, 212, 191), "policy": (251, 191, 36),
           "paper": (56, 189, 248), "model": (74, 222, 128), "news": (96, 165, 250)}
BG_TOP, BG_BOTTOM = (10, 14, 28), (22, 27, 52)
WHITE, MUTED, FAINT = (245, 247, 252), (176, 186, 208), (120, 130, 155)


class RecapError(Exception):
    """A failure worth a one-line log; the news run carries on."""


# ───────────────────────── settings & state ─────────────────────────

def settings(config: dict) -> dict:
    return {**DEFAULTS, **(config.get("recap") or {})}


def load_marker(path: Path | None = None) -> dict:
    try:
        return json.loads((path or RECAP_PATH).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_marker(marker: dict, path: Path | None = None) -> None:
    path = path or RECAP_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker, indent=1) + "\n", encoding="utf-8")


def time_has_come(cfg: dict, marker: dict, now: datetime) -> bool:
    """At or after the recap time (IST), and no recap sent yet this IST day. Runs are
    sometimes skipped, so any later run that day still counts."""
    if not cfg["enabled"]:
        return False
    now_ist = now.astimezone(nb.IST)
    hour, minute = (int(part) for part in str(cfg["at_ist"]).split(":"))
    return (marker.get("date") != now_ist.date().isoformat()
            and (now_ist.hour, now_ist.minute) >= (hour, minute))


def window_start(marker: dict, now: datetime) -> datetime:
    """Since the last recap, so stories delivered after it aren't lost, but never more
    than MAX_WINDOW_HOURS back."""
    try:
        last = datetime.fromisoformat(marker["sent_at"])
    except (KeyError, TypeError, ValueError):
        return now - timedelta(hours=FIRST_WINDOW_HOURS)
    return max(last, now - timedelta(hours=MAX_WINDOW_HOURS))


def pick_stories(covered: list[dict], since: datetime, limit: int) -> list[dict]:
    """The strongest stories delivered since `since`, best first. Drafts the fact check
    doubted are left out: text burned into a video can't be corrected after posting.
    Entries saved before the recap existed carry only a headline; they rank last."""
    seen, chosen = set(), []
    for story in covered:
        try:
            when = datetime.fromisoformat(story["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        headline = (story.get("headline") or "").strip()
        support = story.get("support")
        if (when <= since or not headline or headline.lower() in seen
                or (support is not None and support < nb.FACT_SUPPORT_MIN)):
            continue
        seen.add(headline.lower())
        chosen.append({**story, "headline": headline, "when": when})
    chosen.sort(key=lambda s: (-(s.get("importance") or 0), -(s.get("decision") or 0), s["when"]))
    return chosen[:limit]


# ───────────────────────── words on screen ─────────────────────────

def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9$₹€£%.]+", text.lower()) if len(w) > 2}


def detail_line(story: dict, limit: int = 240) -> str:
    """The sentence of the reviewed draft that adds most to the headline, or '' if every
    sentence only repeats it."""
    post = re.sub(r"\s+", " ", story.get("post") or "").strip()
    head = _words(story["headline"])
    best, best_overlap = "", 0.6   # a sentence must be at least 40% new words
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“$₹])", post):
        sentence = sentence.strip()
        words = _words(sentence)
        if not words or not 25 <= len(sentence) <= limit:
            continue
        overlap = len(words & head) / len(words)
        if overlap < best_overlap:
            best, best_overlap = sentence, overlap
    return best


def card_seconds(text: str) -> float:
    """Long enough to read at about 3.3 words a second, within 5-12 s."""
    return round(min(12.0, max(5.0, 2.0 + len(text.split()) / 3.3)), 2)


def plan(stories: list[dict]) -> list[dict]:
    """One card per story, with its on-screen text and how long it stays."""
    cards = []
    for n, story in enumerate(stories, 1):
        detail = detail_line(story)
        category = story.get("category") if story.get("category") in CATEGORY_LABELS else "news"
        cards.append({"n": n, "headline": story["headline"], "detail": detail,
                      "source": story.get("source") or "", "category": category,
                      "seconds": card_seconds(f"{story['headline']} {detail}")})
    return cards


def total_seconds(cards: list[dict]) -> float:
    return INTRO_SECONDS + sum(c["seconds"] for c in cards) + OUTRO_SECONDS


def x_draft(stories: list[dict], seconds: float) -> str:
    """An X post that lists as many headlines as fit in 280 characters."""
    head = f"Today in AI: {len(stories)} stories in {round(seconds)} seconds 🎬"
    lines: list[str] = []
    for n, story in enumerate(stories, 1):
        rest = len(stories) - n
        tail = [f"+ {rest} more in the video"] if rest else []
        trial = head + "\n\n" + "\n".join([*lines, f"{n}. {story['headline']}", *tail])
        if nb.x_len(trial) > X_LIMIT:
            break
        lines.append(f"{n}. {story['headline']}")
    rest = len(stories) - len(lines)
    if rest:
        lines.append(f"+ {rest} more in the video")
    return head + "\n\n" + "\n".join(lines)


# ───────────────────────── drawing ─────────────────────────

def font_path(bold: bool) -> str:
    """DejaVu Sans, from the runner's fonts-dejavu-core or a local matplotlib, so text
    wraps the same in both places."""
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    folders = [os.environ.get("RECAP_FONT_DIR", ""), "/usr/share/fonts/truetype/dejavu"]
    try:
        import matplotlib
        folders.append(str(Path(matplotlib.get_data_path()) / "fonts" / "ttf"))
    except ImportError:
        pass
    for folder in folders:
        if folder and (Path(folder) / name).exists():
            return str(Path(folder) / name)
    raise RecapError(f"{name} not found: install fonts-dejavu-core or set RECAP_FONT_DIR")


class Painter:
    def __init__(self, width: int, height: int, brand: str, date_label: str):
        from PIL import ImageFont   # only needed when a video is made
        self.W, self.H, self.u = width, height, width / 1080
        self.brand, self.date_label = brand, date_label
        self._fonts: dict = {}
        self._paths = {True: font_path(True), False: font_path(False)}
        self._font_type = ImageFont

    def font(self, size: float, bold: bool = True):
        key = (round(size * self.u), bold)
        if key not in self._fonts:
            self._fonts[key] = self._font_type.truetype(self._paths[bold], key[0])
        return self._fonts[key]

    def background(self, accent: tuple) -> "Image":
        from PIL import Image, ImageDraw, ImageFilter
        W, H, u = self.W, self.H, self.u
        top = Image.new("RGB", (1, 2))
        top.putpixel((0, 0), BG_TOP)
        top.putpixel((0, 1), BG_BOTTOM)
        image = top.resize((W, H), Image.BILINEAR).convert("RGBA")
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        r = int(420 * u)
        ImageDraw.Draw(glow).ellipse((W - r * 1.3, -r * 0.7, W + r * 0.7, r * 1.3), fill=(*accent, 70))
        image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(int(160 * u))))
        draw = ImageDraw.Draw(image)
        m = 80 * u
        draw.text((m, 62 * u), self.brand, font=self.font(28), fill=(*WHITE, 200))
        draw.text((W - m, 62 * u), self.date_label, font=self.font(28, False), fill=(*FAINT, 255), anchor="ra")
        return image

    def wrap(self, text: str, font, width: float) -> list[str]:
        lines, line = [], ""
        for word in text.split():
            trial = f"{line} {word}".strip()
            if line and font.getlength(trial) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        return [*lines, line] if line else lines

    def story_layer(self, card: dict) -> "Image":
        """The card's words on a transparent layer, laid out to fit the frame."""
        from PIL import Image, ImageDraw
        W, H, u = self.W, self.H, self.u
        accent, m = ACCENTS[card["category"]], 80 * u
        width, top, bottom = W - 2 * m, 0.16 * H, H - 190 * u
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        number, chip = self.font(150), self.font(26)
        size = 74
        while True:   # shrink the headline until everything fits
            head_font, detail_font = self.font(size), self.font(max(30, size * 0.54), False)
            head = self.wrap(card["headline"], head_font, width)
            detail = self.wrap(card["detail"], detail_font, width) if card["detail"] else []
            head_lh, detail_lh = head_font.size * 1.18, detail_font.size * 1.38
            height = (number.size + 34 * u + chip.size + 40 * u + 44 * u + len(head) * head_lh
                      + (36 * u + len(detail) * detail_lh if detail else 0))
            if top + height <= bottom or size <= 46:
                break
            size -= 3
        if top + height > bottom and detail:   # still too tall at the smallest size: drop the detail
            height -= 36 * u + len(detail) * detail_lh
            detail = []
        y = top + max(0, (bottom - top - height) * 0.35)
        draw.text((m - 6 * u, y), f"{card['n']:02d}", font=number, fill=(*accent, 255))
        y += number.size + 34 * u
        label = CATEGORY_LABELS[card["category"]]
        pad = 18 * u
        draw.rounded_rectangle((m, y, m + chip.getlength(label) + 2 * pad, y + chip.size + 2 * pad - 4 * u),
                               radius=12 * u, fill=(*accent, 46), outline=(*accent, 160), width=max(1, int(2 * u)))
        draw.text((m + pad, y + pad - 2 * u), label, font=chip, fill=(*accent, 255))
        y += chip.size + 40 * u + 44 * u
        for line in head:
            draw.text((m, y), line, font=head_font, fill=(*WHITE, 255))
            y += head_lh
        if detail:
            y += 36 * u
            for line in detail:
                draw.text((m, y), line, font=detail_font, fill=(*MUTED, 255))
                y += detail_lh
        if card["source"]:
            draw.line((m, H - 140 * u, m + 60 * u, H - 140 * u), fill=(*accent, 255), width=max(2, int(4 * u)))
            draw.text((m, H - 118 * u), f"Source: {card['source']}", font=self.font(30, False), fill=(*MUTED, 255))
        return layer

    def title_layer(self, lines: list[tuple[str, float, bool, tuple]]) -> "Image":
        """Centered lines of (text, size, bold, colour), as the opening and closing cards."""
        from PIL import Image, ImageDraw
        W, H, u = self.W, self.H, self.u
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        blocks = []
        for text, size, bold, colour in lines:
            font = self.font(size, bold)
            blocks.append((self.wrap(text, font, W - 200 * u), font, colour))
        height = sum(len(rows) * font.size * 1.25 for rows, font, _ in blocks) + 36 * u * (len(blocks) - 1)
        y = (H - height) / 2
        for rows, font, colour in blocks:
            for row in rows:
                draw.text((W / 2, y), row, font=font, fill=(*colour, 255), anchor="ma")
                y += font.size * 1.25
            y += 36 * u
        return layer

    def progress(self, image, count: int, current: int, share: float) -> None:
        """Story-style segments under the top line: done, filling, still to come."""
        from PIL import ImageDraw
        W, u = self.W, self.u
        draw = ImageDraw.Draw(image)
        m, gap, y, h = 80 * u, 10 * u, 118 * u, 7 * u
        seg = (W - 2 * m - gap * (count - 1)) / count
        for i in range(count):
            x = m + i * (seg + gap)
            draw.rounded_rectangle((x, y, x + seg, y + h), radius=h / 2, fill=(70, 78, 104))
            fill = 1.0 if i < current else share if i == current else 0.0
            if fill > 0:
                draw.rounded_rectangle((x, y, x + max(h, seg * fill), y + h), radius=h / 2, fill=WHITE)


def scenes(cards: list[dict], painter: Painter, handle: str) -> list[dict]:
    """Opening card, one card per story, closing card: background, words, seconds."""
    neutral = (129, 140, 248)
    seconds = total_seconds(cards)
    opening = painter.title_layer([
        ("Today in AI", 104, True, WHITE),
        (f"{len(cards)} stories in {round(seconds)} seconds", 44, False, neutral)])
    follow = f"Follow {handle} for the day's AI news" if handle else "Follow for the day's AI news"
    closing = painter.title_layer([("That's the day in AI.", 70, True, WHITE), (follow, 42, False, MUTED)])
    out = [{"bg": painter.background(neutral), "layer": opening, "seconds": INTRO_SECONDS, "story": None}]
    for i, card in enumerate(cards):
        out.append({"bg": painter.background(ACCENTS[card["category"]]), "layer": painter.story_layer(card),
                    "seconds": card["seconds"], "story": i})
    out.append({"bg": painter.background(neutral), "layer": closing, "seconds": OUTRO_SECONDS, "story": None})
    return out


def frames(scene_list: list[dict], painter: Painter, count: int):
    """Raw RGB frames: words slide up and fade in, then fade out before the next card."""
    shift = 40 * painter.u
    for scene in scene_list:
        bg, layer = scene["bg"], scene["layer"]
        full = bg.copy()
        full.alpha_composite(layer)
        total = max(1, round(scene["seconds"] * FPS))
        fade_in, fade_out = round(FADE_IN * FPS), round(FADE_OUT * FPS)
        alpha = layer.getchannel("A")
        for f in range(total):
            if f < fade_in or f >= total - fade_out:
                t = (f + 1) / fade_in if f < fade_in else (total - f) / (fade_out + 1)
                ease = 1 - (1 - t) ** 3
                moving = layer.copy()
                moving.putalpha(alpha.point(lambda a, k=ease: int(a * k)))
                frame = bg.copy()
                offset = int(shift * (1 - ease)) if f < fade_in else 0
                frame.alpha_composite(moving, (0, offset))
            else:
                frame = full.copy()
            frame = frame.convert("RGB")
            if scene["story"] is not None:
                painter.progress(frame, count, scene["story"], (f + 1) / total)
            yield frame.tobytes()


def ffmpeg_exe() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg   # local testing on a machine without ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise RecapError("ffmpeg is not installed") from None


def render(cards: list[dict], cfg: dict, date_label: str, out: Path) -> dict:
    """Draw and encode the video. Same encoder settings as the podcast clips, with a
    silent sound track so players treat it like any other video."""
    W, H = int(cfg["width"]) // 2 * 2, int(cfg["height"]) // 2 * 2
    painter = Painter(W, H, str(cfg["brand"]), date_label)
    scene_list = scenes(cards, painter, str(cfg.get("handle") or ""))
    cmd = [ffmpeg_exe(), "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100", "-shortest",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for frame in frames(scene_list, painter, len(cards)):
            proc.stdin.write(frame)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    error = proc.stderr.read().decode(errors="replace")
    if proc.wait() != 0 or not out.exists():
        raise RecapError(f"ffmpeg failed: {error.strip()[-200:]}")
    return {"path": out, "width": W, "height": H, "start": 0, "end": total_seconds(cards)}


# ───────────────────────── Telegram ─────────────────────────

def video_caption(stories: list[dict], seconds: float) -> str:
    esc = html.escape
    lines = [f"🎬 <b>Daily recap</b> · {len(stories)} stories · {round(seconds)}s"]
    for n, story in enumerate(stories, 1):
        source = f" <i>({esc(story['source'])})</i>" if story.get("source") else ""
        lines.append(f"{n}. {esc(story['headline'])}{source}")
    lines.append("⚠️ <i>The words are burned into the video: check every line before you post. "
                 "The X post is in the next message.</i>")
    text = "\n".join(lines)
    return text if len(text) <= CAPTION_LIMIT else "\n".join([lines[0], lines[-1]])


def draft_message(draft: str, stories: list[dict]) -> str:
    esc = html.escape
    links = [f"{n}. <a href=\"{esc(s['url'], quote=True)}\">{esc(s.get('source') or 'article')}</a>"
             for n, s in enumerate(stories, 1) if s.get("url")]
    parts = ["📝 <b>X post for the recap video</b>", esc(draft),
             "<i>The button fills in the text only: attach the video above yourself.</i>"]
    if links:
        parts.append("Sources: " + " · ".join(links))
    return "\n\n".join(parts)


def send(video: dict, stories: list[dict], draft: str, token: str, chat_id: str) -> None:
    import podcast_clips as pc
    if video["path"].stat().st_size > pc.TELEGRAM_VIDEO_LIMIT:
        raise RecapError("the video is too big for Telegram")
    buttons = [[{"text": "✅ Post on X", "url": nb.intent_url(draft)}]]
    try:
        pc.send_video(token, chat_id, video, video_caption(stories, video["end"]), buttons)
    except pc.ClipError as e:
        raise RecapError(str(e)) from None
    try:
        nb.send_telegram(token, chat_id, draft_message(draft, stories), buttons)
    except Exception as e:   # the video arrived; a missing draft message isn't worth a resend
        log.warning("recap video sent, but the X post message failed: %s", e)


# ───────────────────────── main ─────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--due", action="store_true", help="exit 0 if a recap is due now, else 1")
    ap.add_argument("--force", action="store_true", help="send a recap of the last 24 hours now")
    ap.add_argument("--out", type=Path, help="only render the video to this file")
    ap.add_argument("--state", type=Path, default=nb.STATE_PATH, help="state file to read stories from")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = settings(nb.load_config())
    now = datetime.now(timezone.utc)
    marker = load_marker()
    scheduled = not (args.force or args.out)
    if scheduled and not time_has_come(cfg, marker, now):
        if not args.due:
            log.info("recap not due")
        return 1 if args.due else 0
    since = window_start(marker if scheduled else {}, now)
    stories = pick_stories(nb.load_state(args.state)["covered"], since, int(cfg["stories"]))
    if len(stories) < int(cfg["min_stories"]):
        log.info("recap waits: %d stories since %s, needs %s", len(stories),
                 since.astimezone(nb.IST).strftime("%d %b %H:%M IST"), cfg["min_stories"])
        return 1 if args.due else 0
    if args.due:
        return 0

    cards = plan(stories)
    now_ist = now.astimezone(nb.IST)
    date_label = f"{now_ist.strftime('%A')}, {now_ist.day} {now_ist.strftime('%B %Y')}"
    draft = x_draft(stories, total_seconds(cards))
    with tempfile.TemporaryDirectory(prefix="recap-") as tmp:
        out = args.out or Path(tmp) / f"ai-recap-{now_ist.date().isoformat()}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            video = render(cards, cfg, date_label, out)
        except RecapError as e:
            log.error("recap video failed: %s", e)
            return 1
        log.info("recap video: %d stories, %.0fs, %.1f MB", len(cards), video["end"],
                 out.stat().st_size / 1e6)
        if args.out:
            sys.stdout.buffer.write((draft + "\n").encode("utf-8"))
            return 0
        token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if not (token and chat_id):
            log.error("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")
            return 1
        try:
            send(video, stories, draft, token, chat_id)
        except (RecapError, OSError) as e:
            log.error("recap not sent: %s", e)
            return 1
    log.info("recap sent")
    if scheduled:
        save_marker({"date": now_ist.date().isoformat(), "sent_at": now.isoformat(), "stories": len(stories)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
