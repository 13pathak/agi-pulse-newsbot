"""Shared helpers of the bot: settings, saved state, X's character count, Gemini and Telegram.

This file used to be the news bot, and every feature still imports it under that name. News
drafts were removed on 2 January 2027 (docs/PRODUCT.md): what goes out now is hot_posts.py,
debates.py and the video features. The story queue at the end serves only arena_watch.py,
which is off.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import os
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "state" / "state.json"
IST = timezone(timedelta(hours=5, minutes=30))
USER_AGENT = "Mozilla/5.0 (compatible; AGI-Pulse-NewsBot/1.0)"
X_LIMIT = 280
X_URL_LEN = 23  # X counts every link as 23 characters

log = logging.getLogger("newsbot")


# ───────────────────────── config & state ─────────────────────────

def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_state(path: Path = STATE_PATH) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.warning("state file unreadable, starting fresh")
            data = {}
    else:
        data = {}
    data.setdefault("seen", {})      # item_id -> ISO time first seen (Arena's stories)
    data.setdefault("covered", [])   # [{"headline", "ts"}] stories already sent
    data.setdefault("pending", [])   # Arena's queue
    return data


# Left in the file by the news run that was removed in January 2027; dropped at the next save.
NEWS_KEYS = ("pages", "triage", "daily", "details_queue", "details_done", "details_daily", "telegram_retry_at")


def save_state(state: dict, now: datetime, path: Path = STATE_PATH) -> None:
    week_ago = now - timedelta(days=7)
    two_days = now - timedelta(hours=48)
    state["seen"] = {k: v for k, v in state["seen"].items()
                     if datetime.fromisoformat(v) > week_ago}
    state["covered"] = [c for c in state["covered"]
                        if datetime.fromisoformat(c["ts"]) > two_days]
    for key in NEWS_KEYS:
        state.pop(key, None)
    if "x_drafts" in state:   # threads the X poster may still be asked to post (x_poster.py)
        state["x_drafts"] = {k: v for k, v in state["x_drafts"].items()
                             if datetime.fromisoformat(v["ts"]) > two_days}
    path.parent.mkdir(parents=True, exist_ok=True)
    # Queued article dates are datetimes in memory and ISO strings on disk.
    serialized = json.dumps(state, indent=1, ensure_ascii=False,
                            default=lambda value: value.isoformat())
    temporary = path.with_suffix(".tmp")
    temporary.write_text(serialized, encoding="utf-8")
    temporary.replace(path)


# ───────────────────────── helpers ─────────────────────────

def in_quiet_hours(now_ist: datetime, window: list[str] | None) -> bool:
    if not window:
        return False
    start, end = (datetime.strptime(t, "%H:%M").time() for t in window)
    t = now_ist.time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # window crosses midnight


TRACKING = re.compile(r"^(utm_|fbclid|gclid|mc_|ref$|cmp$|ito$)")


def normalize_url(url: str) -> str:
    p = urllib.parse.urlsplit(url.strip())
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not TRACKING.match(k)]
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"),
                                    urllib.parse.urlencode(q), ""))


def item_id(url: str, title: str) -> str:
    key = normalize_url(url) if url else title.lower().strip()
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def clean_text(raw: str, limit: int = 400) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")


def x_char_weight(ch: str) -> int:
    """X's counting: Latin, Devanagari etc. count 1; CJK and emoji count 2."""
    cp = ord(ch)
    if (cp <= 0x10FF or 0x2000 <= cp <= 0x200D or 0x2010 <= cp <= 0x201F
            or 0x2032 <= cp <= 0x2037):
        return 1
    if cp in (0xFE0F, 0x200D):  # emoji variation selector / joiner
        return 0
    return 2


URL_RE = re.compile(r"https?://\S+")


def x_len(text: str) -> int:
    total, last = 0, 0
    for m in URL_RE.finditer(text):
        total += sum(x_char_weight(c) for c in text[last:m.start()]) + X_URL_LEN
        last = m.end()
    return total + sum(x_char_weight(c) for c in text[last:])


def trim_to(text: str, budget: int) -> str:
    text = text.strip()
    if x_len(text) <= budget:
        return text
    while text and x_len(text + "…") > budget:
        cut = text.rsplit(" ", 1)[0] if " " in text else text[:-1]
        text = cut.rstrip(" ,;:-—")
    return text + "…"


# Words in a row a draft may share with its source before it counts as copied. X labels
# clusters of near-identical posts COPYPASTA_SPAM and downranks them (xai-org/x-algorithm,
# botmaker-rules/scarecrow/bot/BBQDuplicateTextProd.bot), and copying a press release's
# sentence is how many accounts end up posting the same words.
COPIED_RUN = 8
WORD_RE = re.compile(r"[\w$%]+(?:[.,'’][\w$%]+)*")
QUOTED_RE = re.compile(r'"[^"\n]*"|“[^”\n]*”')   # a quote or a quoted title is not copying


def word_grams(text: str, n: int = COPIED_RUN) -> set[tuple[str, ...]]:
    words = WORD_RE.findall(text.casefold())
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def copied_run(text: str, source: str | set, n: int = COPIED_RUN) -> int:
    """The longest run of consecutive words `text` shares with `source` (a text, or its
    word_grams), or 0 when no run of `n` words is shared. Words inside quotation marks
    are skipped: quoting someone, or naming a paper by its full title, is fine."""
    grams = source if isinstance(source, set) else word_grams(source, n)
    longest = 0
    for part in QUOTED_RE.split(text.casefold()):   # the text between quotes, piece by piece
        words, streak = WORD_RE.findall(part), 0
        for i in range(len(words) - n + 1):
            streak = streak + 1 if tuple(words[i:i + n]) in grams else 0
            longest = max(longest, streak + n - 1 if streak else 0)
    return longest


def copied_note(words: int) -> str:
    return f"✏️ reword: {words} words in a row copied from the source"


# ───────────────────────── reading a page ─────────────────────────


class PageHTML(HTMLParser):
    """Read public metadata and dated article cards, without executing scripts."""

    def __init__(self, page: str):
        super().__init__(convert_charrefs=True)
        self.meta, self.links, self.link_dates = {}, [], {}
        self.times, self.cards = [], []
        self.time_parts = None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            key = a.get("property") or a.get("name")
            if key and a.get("content"):
                self.meta.setdefault(key.lower(), a["content"].strip())
        elif tag == "article":
            self.cards.append({"links": [], "dates": []})
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
            if self.cards:
                self.cards[-1]["links"].append(a["href"])
        elif tag == "time":
            self.time_parts = [a.get("datetime", "")]

    def handle_data(self, data):
        if self.time_parts is not None:
            self.time_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "time" and self.time_parts is not None:
            value = self.time_parts[0] or "".join(self.time_parts[1:]).strip()
            self.times.append(value)
            if self.cards:
                self.cards[-1]["dates"].append(value)
            self.time_parts = None
        elif tag == "article" and self.cards:
            card = self.cards.pop()
            dates = set(card["dates"])
            if len(dates) == 1:
                for link in card["links"]:
                    self.link_dates[link] = next(iter(dates))


def parse_date(value: str) -> datetime | None:
    value = value.strip()
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (ValueError, TypeError):
            dt = None
            for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %B %Y"):
                try:
                    dt = datetime.strptime(value, fmt)
                    break
                except ValueError:
                    pass
            if dt is None:
                return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def article_metadata(page: str) -> dict:
    parsed = PageHTML(page)
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', page)
    dates = ([m.group(1)] if m else []) + [parsed.meta.get("article:published_time", "")] + parsed.times
    published = next((d for v in dates if (d := parse_date(v))), None)
    return {"title": parsed.meta.get("og:title") or parsed.meta.get("twitter:title", ""),
            "desc": parsed.meta.get("og:description") or parsed.meta.get("description", ""),
            "image": parsed.meta.get("og:image") or parsed.meta.get("twitter:image", ""),
            "published": published.isoformat() if published else ""}


# ───────────────────────── Gemini ─────────────────────────


TRANSIENT_STATUS = (429, 500, 502, 503, 504)


class GeminiUnavailable(Exception):
    """Gemini was slow or overloaded; safe to try again on the next run."""


def _post_gemini(url: str, body: dict, api_key: str, model: str, tries: int) -> requests.Response:
    """Up to `tries` attempts at one model. Raises GeminiUnavailable on timeouts / overload."""
    last = ""
    for attempt in range(tries):
        try:
            r = requests.post(url, json=body, timeout=(10, 90),
                              headers={"x-goog-api-key": api_key})
        except (requests.Timeout, requests.ConnectionError) as e:
            last = f"{type(e).__name__}"
        else:
            if r.status_code not in TRANSIENT_STATUS:
                return r
            last = f"HTTP {r.status_code}"
        if attempt < tries - 1:
            log.warning("Gemini %s (%s), retrying in 15s", model, last)
            time.sleep(15)
    raise GeminiUnavailable(f"{model}: {last}")


CEREBRAS_URL = "https://api.cerebras.ai/v1/chat/completions"
CEREBRAS_PREFIX = "cerebras:"       # a model name with this prefix is served by Cerebras
CEREBRAS_VISION = ("qwen",)         # Cerebras models that can read pictures
CEREBRAS_IMAGE_TYPES = ("image/jpeg", "image/png")


def call_cerebras(prompt: str, model: str, images: list[dict] | tuple = (), temperature: float = 0.8) -> dict:
    """One attempt at a Cerebras model ("cerebras:<id>"), used when every Gemini model is
    busy. `images` are {"label", "mime", "data"}. Returns the parsed JSON reply; raises
    GeminiUnavailable on any failure, so callers move on to the next model."""
    name = model.removeprefix(CEREBRAS_PREFIX)
    api_key = os.environ.get("CEREBRAS_API_KEY")
    if not api_key:
        raise GeminiUnavailable(f"{model}: CEREBRAS_API_KEY is not set")
    content = prompt
    if images:
        if not name.startswith(CEREBRAS_VISION):
            raise GeminiUnavailable(f"{model}: cannot read pictures")
        content = [{"type": "text", "text": prompt}]
        for image in images:
            if image["mime"] in CEREBRAS_IMAGE_TYPES:
                data = base64.b64encode(image["data"]).decode()
                content += [{"type": "text", "text": image["label"]},
                            {"type": "image_url", "image_url": {"url": f"data:{image['mime']};base64,{data}"}}]
    body = {"model": name, "messages": [{"role": "user", "content": content}],
            "response_format": {"type": "json_object"}, "temperature": temperature,
            "reasoning_effort": "low", "max_completion_tokens": 16000}
    try:
        r = requests.post(CEREBRAS_URL, json=body, timeout=(10, 60),
                          headers={"Authorization": f"Bearer {api_key}"})
    except (requests.Timeout, requests.ConnectionError) as e:
        raise GeminiUnavailable(f"{model}: {type(e).__name__}") from None
    if not r.ok:
        raise GeminiUnavailable(f"{model}: HTTP {r.status_code}")
    try:
        text = r.json()["choices"][0]["message"]["content"].strip()
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text))
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise GeminiUnavailable(f"{model}: incomplete response") from None
    if not isinstance(data, dict):
        raise GeminiUnavailable(f"{model}: unexpected JSON")
    log.warning("Gemini was unavailable; written by fallback model %s", model)
    data["written_by"] = model
    return data


def fallback_note(model: str) -> str:
    """A line for the editor when a draft did not come from Gemini; empty otherwise."""
    if not model:
        return ""
    name = model.removeprefix(CEREBRAS_PREFIX)
    return f"✍️ Written by the fallback model {name} because Gemini was busy. Read it closely."


def call_gemini(prompt: str, api_key: str, models: list[str]) -> dict:
    """Try each model in order. The first gets two tries, backups one each, so the
    worst case (~6 min) stays inside the workflow's 10-minute limit.
    A "cerebras:" model is a non-Gemini fallback; its reply carries "written_by"."""
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.8}}
    models = list(dict.fromkeys(m for m in models if m))  # drop blanks and repeats
    problems, missing = [], []
    for i, model in enumerate(models):
        if model.startswith(CEREBRAS_PREFIX):
            try:
                return call_cerebras(prompt, model)
            except GeminiUnavailable as e:
                problems.append(str(e))
                log.warning("%s; trying the next model", e)
                continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            r = _post_gemini(url, body, api_key, model, tries=2 if i == 0 else 1)
        except GeminiUnavailable as e:
            problems.append(str(e))
            log.warning("%s; trying the next model", e)
            continue
        if r.status_code == 404:
            missing.append(model)
            log.warning("Gemini model %s not found (retired or misspelled) — update config.yaml", model)
            continue
        r.raise_for_status()
        # A reply that isn't one JSON object (a backup model once sent a bare list) counts
        # as this model failing: try the next one rather than crash the run.
        try:
            parts = r.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts).strip()
            data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text))
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            problems.append(f"{model}: incomplete response")
        else:
            if isinstance(data, dict):
                return data
            problems.append(f"{model}: unexpected JSON ({type(data).__name__})")
        log.warning("%s; trying the next model", problems[-1])
    if missing and not problems:
        raise RuntimeError(f"none of the configured Gemini models exist: {', '.join(missing)}")
    raise GeminiUnavailable("; ".join(problems + [f"{m}: not found" for m in missing]))


DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
FACT_SUPPORT_MIN = 0.5   # below this probability a draft is flagged (news) or ranked last (takes)


def call_decisions(text: str | list, questions: dict, api_key: str, model: str) -> dict:
    """Ask a Gemini decision model (gemini-decision-2) many questions about one text.
    It writes nothing: every answer is a probability or a score. One attempt only,
    because every caller treats it as optional. Raises GeminiUnavailable on any failure."""
    body = {"model": model, "input": text, "questions": questions}
    r = _post_gemini(DECISIONS_URL, body, api_key, model, tries=1)
    if not r.ok:
        raise GeminiUnavailable(f"{model}: HTTP {r.status_code} {clean_text(r.text, 160)}")
    try:
        answers = r.json()["answers"]
        if set(questions) <= set(answers):
            return answers
    except (KeyError, TypeError, ValueError):
        pass
    raise GeminiUnavailable(f"{model}: incomplete response")


IMAGE_SIGNATURES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"),
                    (b"GIF8", "image/gif"))


def image_mime(data: bytes) -> str:
    """The picture's real format from its first bytes; empty when it is not one we send."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return next((mime for magic, mime in IMAGE_SIGNATURES if data.startswith(magic)), "")


# ───────────────────────── Telegram ─────────────────────────

def intent_url(text: str) -> str:
    return "https://x.com/intent/tweet?text=" + urllib.parse.quote(text, safe="")


TELEGRAM_TEXT_LIMIT = 4096


def copyable(text: str) -> str:
    """Text Telegram copies with one tap (monospace), escaped for its HTML."""
    return f"<code>{html.escape(text)}</code>"


def long_lines(text: str, copied: int = 0) -> list[str]:
    """A longer single post, offered instead of the thread for big stories."""
    if not text:
        return []
    note = f"; {copied_note(copied)}" if copied else ""
    return ["", "📝 <b>Long version</b> · one post instead of the thread. Over 280 characters needs "
                "X Premium; the first two lines show before \"Show more\".",
            copyable(text), f"<i>({x_len(text)} characters{note})</i>"]


def thread_buttons(post: str, takes: dict | None, lead: str, url: str,
                   queue_key: str = "", link_label: str = "📖 Read article") -> list[list[dict]]:
    """Post buttons for whatever is post 1, then Read article. An X posting link opens a
    new post, so only post 1 gets buttons; replies are copied from the message.
    With `queue_key` (X posting is on, X_POSTER.md), a first row of Queue buttons hands
    the thread to the X poster instead."""
    if takes and lead != "news":
        first = [{"text": f"✅ Post {letter} on X", "url": intent_url(t["text"])}
                 for letter, t in zip("ABCDEFGH", takes["posts"])]
    else:
        first = [{"text": "✅ Post 1/ on X" if takes else "✅ Post on X", "url": intent_url(post)}]
    rows = [first, [{"text": link_label, "url": url}]]
    if queue_key:
        rows.insert(0, queue_row(queue_key, queue_letters(takes)))
    return rows


def queue_letters(takes: dict | None) -> str:
    """One letter per take to choose from, or N (the news post alone) without takes."""
    return "ABCDEFGH"[:len(takes["posts"])] if takes and takes.get("posts") else "N"


def queue_row(key: str, letters: str) -> list[dict]:
    """The Queue buttons. relay/worker.js swaps this row for an Undo button when one is
    pressed and builds the same row again on Undo, so keep the labels in step with it."""
    return [{"text": "🤖 Queue for X" if letter == "N" else f"🤖 Queue {letter}",
             "callback_data": f"xa:{key}:{letter}"} for letter in letters]


class PhotoTimeout(requests.ReadTimeout):
    """sendPhoto timed out (often a slow image host); the outcome is unknown."""


class TelegramError(RuntimeError):
    """Only known content errors justify retiring a draft; unknown errors retain it."""

    def __init__(self, status: int, detail: str, parameters: dict | None = None):
        super().__init__(f"Telegram error {status}: {detail}")
        self.status = status
        self.detail = detail.casefold().removeprefix("bad request:").strip()
        self.parameters = parameters or {}

    @classmethod
    def from_response(cls, response: requests.Response) -> TelegramError:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        payload = payload if isinstance(payload, dict) else {}
        detail = payload.get("description")
        if not isinstance(detail, str):
            detail = response.text[:300]
        parameters = payload.get("parameters")
        return cls(response.status_code, detail, parameters if isinstance(parameters, dict) else {})

    @property
    def retry_after(self) -> int | None:
        delay = self.parameters.get("retry_after")
        return delay if type(delay) is int and delay >= 0 else None

    @property
    def destination_or_throttle(self) -> bool:
        return "migrate_to_chat_id" in self.parameters or "retry_after" in self.parameters

    @property
    def rejected(self) -> bool:
        if self.destination_or_throttle:
            return False
        if self.status == 413:
            return True  # the request body exceeds the server's size limit
        return self.status == 400 and self.detail.startswith((
            "can't parse entities", "can't find end of the entity", "message is too long",
            "message text is empty", "text must be non-empty", "reply markup is too long",
            "button_url_invalid", "inline keyboard button url", "can't parse inline keyboard button",
        ))

    @property
    def photo_rejected(self) -> bool:
        return not self.destination_or_throttle and self.status == 400 and self.detail.startswith((
            "failed to get http url content", "wrong type of the web page content",
            "wrong file identifier/http url specified", "wrong http url specified",
            "file must be non-empty", "photo_invalid", "image_process_failed",
            "can't upload file by url", "wrong remote file identifier specified",
        ))


TELEGRAM_CONNECT_WAITS = (2, 5)   # seconds before each new try when the connection couldn't be opened


def never_sent(error: requests.RequestException) -> bool:
    """True only if the connection itself couldn't be opened, so no request left this machine.
    requests reports a reset while connecting and a reset after sending as the same error;
    what tells them apart is whether urllib3 was still inside its connect() step."""
    if isinstance(error, requests.ConnectTimeout):
        return True
    cause: BaseException | None = error
    while cause is not None:
        tb = cause.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_name == "connect" and tb.tb_frame.f_globals.get("__name__") == "urllib3.connection":
                return True
            tb = tb.tb_next
        cause = cause.__cause__ or cause.__context__
    return False


def telegram_post(url: str, **kwargs) -> requests.Response:
    """requests.post, trying again when the connection couldn't be opened. Any later failure
    is raised at once: the message may have arrived, and a second try could send it twice."""
    for wait in (*TELEGRAM_CONNECT_WAITS, None):
        try:
            return requests.post(url, **kwargs)
        except requests.ConnectionError as e:
            if wait is None or not never_sent(e):
                raise
            log.warning("couldn't connect to Telegram (%s); retrying in %ds", type(e).__name__, wait)
            time.sleep(wait)


def send_telegram(token: str, chat_id: str, text: str, buttons: list[list[dict]],
                  photo: str = "") -> None:
    """Send the draft. With `photo`, include a source image for editorial reference;
    confirmed media rejections fall back to text.
    A transport timeout has an unknown delivery outcome, so don't immediately send twice.
    """
    api = f"https://api.telegram.org/bot{token}"
    if photo and len(text) > 1024:
        # Too long for a caption (a thread message): the picture is shown as a large
        # preview at the top of the same message, so each story is one message. Telegram
        # fetches the picture itself; if it can't, the text arrives without it.
        try:
            send_text(api, chat_id, text, buttons, preview=photo)
        except TelegramError as e:
            # Any other refusal may be the picture (Telegram's preview errors vary): try once
            # without it. If the text itself was the problem, that send fails the same way.
            if e.destination_or_throttle or e.status != 400:
                raise
            log.warning("Telegram refused the picture preview (%s); sending text only", e)
            send_text(api, chat_id, text, buttons)
        return
    if photo:
        try:
            r = telegram_post(f"{api}/sendPhoto", timeout=30, json={
                "chat_id": chat_id, "photo": photo, "caption": text, "parse_mode": "HTML",
                "reply_markup": {"inline_keyboard": buttons},
            })
        except requests.ReadTimeout as e:
            raise PhotoTimeout(str(e)) from e
        if r.ok:
            return
        error = TelegramError.from_response(r)
        if not (error.photo_rejected or error.rejected):
            raise error
        log.warning("Telegram rejected the picture (%s); sending text only", error)
    send_text(api, chat_id, text, buttons)


def send_text(api: str, chat_id: str, text: str, buttons: list[list[dict]], preview: str = "") -> None:
    """A text message. With `preview` (a picture's URL), that picture is shown large
    above the text; otherwise link previews are off."""
    options = ({"url": preview, "prefer_large_media": True, "show_above_text": True} if preview
               else {"is_disabled": True})
    r = telegram_post(f"{api}/sendMessage", timeout=20, json={
        "chat_id": chat_id, "text": text, "parse_mode": "HTML",
        "link_preview_options": options,
        "reply_markup": {"inline_keyboard": buttons},
    })
    if not r.ok:
        raise TelegramError.from_response(r)


# ───────────────────────── story queue (arena_watch.py only) ─────────────────────────

CATEGORY_ORDER = ("primary", "policy", "research", "model", "paper", "news")


def candidate_category(item: dict) -> str:
    category = item.get("category") or item.get("kind", "news")
    return category if category in CATEGORY_ORDER else "news"


DEFAULT_STORY_TTL = {"news": 36, "primary": 48, "research": 96,
                     "policy": 72, "paper": 96, "model": 168}


def article_date(value) -> datetime | None:
    return value if isinstance(value, datetime) else parse_date(value or "")


def date_string(value) -> str | None:
    date = article_date(value)
    return date.isoformat() if date else None


def story_items(pick: dict) -> list[dict]:
    return [pick["item"], *pick["related"]]


def remember_story(state: dict, pick: dict, now: datetime) -> None:
    for item in story_items(pick):
        state["seen"][item["id"]] = now.isoformat()


def decision_adjustment(pick: dict, settings: dict) -> float:
    """The decision model's 0-3 rating as a nudge of up to +/- `decision_weight` (default
    0.5), so drafts the writing model all rated 7 are not ordered by waiting time alone."""
    rating = pick.get("decision")
    if rating is None:
        return 0.0
    weight = max(0.0, float(settings.get("decision_weight", 0.5)))
    return weight * (min(3.0, max(0.0, float(rating))) - 1.5) / 1.5


def story_priority(pick: dict, now: datetime, settings: dict) -> tuple[float, str]:
    """Importance dominates; urgency fades, waiting is capped, and stale stories expire."""
    first_seen = article_date(pick["first_seen_at"])
    published = article_date(pick["published_at"])
    origin = min(published, first_seen) if published else first_seen
    age = max(0, (now - origin).total_seconds() / 3600)
    waiting = max(0, (now - first_seen).total_seconds() / 3600)
    lifetime = max(1, (article_date(pick["expires_at"]) - origin).total_seconds() / 3600)
    window = max(0, float(settings.get("breaking_window_hours", 6)))
    # Missing/future dates cannot establish that an announcement is breaking.
    dated = published is not None and published <= now
    urgent = 2.0 if dated and pick["urgency"] == "breaking" and age < window else 0.0
    if dated and not urgent and pick["urgency"] in ("timely", "breaking") and age < window * 2:
        urgent = 0.5
    wait_boost = 0.75 * min(1, waiting / max(1, float(settings.get("waiting_boost_hours", 12))))
    # Few accounts cover these regions, so a post about them faces less competition
    # from near-identical posts in readers' feeds (X spreads out similar posts).
    niche = pick.get("region") in (settings.get("niche_regions") or [])
    niche_boost = float(settings.get("niche_boost", 0)) if niche else 0.0
    score = (pick["importance"] + decision_adjustment(pick, settings) + urgent + wait_boost
             + niche_boost - min(1, age / lifetime))
    reason = "Breaking development" if urgent == 2 else "Time-sensitive story" if urgent else "Editorial importance"
    if niche_boost:
        reason += f"; {pick['region'].title()} story, few accounts cover it"
    if waiting >= 0.5:
        reason += f"; waiting {waiting:.1f}h"
    return round(score, 6), reason


def rank_pending(pending: list[dict], now: datetime, settings: dict) -> list[dict]:
    for pick in pending:
        pick["priority"], pick["selection_reason"] = story_priority(pick, now, settings)
    return sorted(pending, key=lambda p: (-p["priority"], -p["importance"],
                                         p["first_seen_at"], p["id"]))


def prune_pending(state: dict, now: datetime, settings: dict) -> None:
    kept = []
    verdicts = state.get("triage", {})
    for pick in state.get("pending", []):
        # The decision model's rating of the story: the highest among the outlets covering it.
        ratings = [verdicts[i["id"]]["imp"] for i in story_items(pick) if i["id"] in verdicts]
        if ratings:
            pick["decision"] = max(ratings)
        if article_date(pick["expires_at"]) <= now or pick["importance"] < settings["min_importance"]:
            remember_story(state, pick, now)
            log.info("queue retired: %s (expired or below threshold)", pick["headline"])
        else:
            kept.append(pick)
    ranked = rank_pending(kept, now, settings)
    maximum = max(1, int(settings.get("max_pending_stories", 40)))
    for pick in ranked[maximum:]:
        remember_story(state, pick, now)
        log.info("queue retired: %s (capacity)", pick["headline"])
    state["pending"] = ranked[:maximum]


def enqueue_picks(state: dict, picks: list[dict], now: datetime, settings: dict) -> None:
    """Cache drafts, merge aliases without renewing deadlines, replace explicit supersessions."""
    pending = state.setdefault("pending", [])
    known_pending_ids = {p["id"] for p in pending}
    ttls = {**DEFAULT_STORY_TTL, **settings.get("story_ttl_hours", {})}
    for pick in picks:
        # Duplicates are already flattened into related; don't persist nested copies.
        items = [{k: v for k, v in item.items() if k != "duplicates"} for item in story_items(pick)]
        item, related = items[0], items[1:]
        ids = {i["id"] for i in items}
        matches = [p for p in pending if p["id"] == pick.get("pending_id")
                   or ids.intersection(i["id"] for i in story_items(p))]
        if matches:
            existing = matches[0]
            aliases = {i["id"]: i for p in matches for i in story_items(p)}
            aliases.update({i["id"]: i for i in items})
            existing["importance"] = max(p["importance"] for p in [pick, *matches])
            existing["first_seen_at"] = min(p["first_seen_at"] for p in matches)
            existing["expires_at"] = min(p["expires_at"] for p in matches)
            dates = [article_date(p["published_at"]) for p in matches]
            dates += [article_date(i.get("published")) for i in items]
            existing["published_at"] = date_string(min(d for d in dates if d)) if any(dates) else None
            origin = min(article_date(existing["published_at"]) or now,
                         article_date(existing["first_seen_at"]))
            deadline = origin + timedelta(hours=max(1, float(ttls[candidate_category(existing["item"])])))
            existing["expires_at"] = min(article_date(existing["expires_at"]), deadline).isoformat()
            # Prefer a newly discovered primary source, while retaining the original clock.
            if candidate_category(item) == "primary" and candidate_category(existing["item"]) != "primary":
                existing.update(item=item, headline=pick["headline"], post=pick["post"],
                                editor_note=pick.get("editor_note", ""), tag=pick.get("tag", []),
                                region=pick.get("region", "global"))
                for key in ("support", "written_by"):   # these describe the replaced draft
                    existing.pop(key, None)
                    if key in pick:
                        existing[key] = pick[key]
            existing["related"] = [i for key, i in aliases.items() if key != existing["item"]["id"]]
            for duplicate in matches[1:]:
                pending.remove(duplicate)
            continue
        dates = [article_date(i.get("published")) for i in items]
        published = min(d for d in dates if d) if any(dates) else None
        origin = min(published, now) if published else now
        expires = origin + timedelta(hours=max(1, float(ttls[candidate_category(item)])))
        if expires <= now:
            remember_story(state, pick, now)
            continue
        for superseded in list(pending):
            if (superseded["id"] in known_pending_ids
                    and superseded["id"] in pick.get("supersedes_pending_ids", [])):
                remember_story(state, superseded, now)
                pending.remove(superseded)
                log.info("queue superseded: %s -> %s", superseded["headline"], pick["headline"])
        pending.append({"id": item["id"], "item": item, "related": related, "importance": pick["importance"],
                        "urgency": pick["urgency"], "headline": pick["headline"], "post": pick["post"],
                        "editor_note": pick.get("editor_note", ""), "tag": pick.get("tag", []),
                        "region": pick.get("region", "global"),
                        **{key: pick[key] for key in ("support", "written_by") if key in pick},
                        "published_at": date_string(published),
                        "first_seen_at": now.isoformat(), "expires_at": expires.isoformat()})
    prune_pending(state, now, settings)
