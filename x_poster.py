#!/usr/bin/env python3
"""X poster: posts the threads you queue in Telegram to X, from GitHub Actions.

Tap 🤖 Queue under a news draft. relay/worker.js starts the "X poster" workflow
(.github/workflows/x_post.yml), which records the tap as one new file in
state/x_approvals/. Every 30 minutes, and right after each tap, this script posts the
oldest queued thread if enough time has passed since the last post (config.yaml,
x_posting). It posts through your own X login with twitter-cli
(github.com/public-clis/twitter-cli), not the paid X API. Setup and risks: X_POSTER.md.

A post can't be taken back, so it is never sent twice. Before posting, a "posting" mark
is pushed to the repo; a run that finds that mark without a result (the job died
mid-post) tells you to check X and doesn't try again. So does any error after which X may
have posted anyway (a timeout, an empty answer).

Files:
  state/x_approvals/<draft>.<ms>.json  one per Queue or Undo tap; written only by --record
  state/x_posted.json                  what was posted, the next post time, pauses
  state/state.json                     read only: the delivered threads ("x_drafts")
  state/debate_drafts/<key>.json       one per message of debate posts (debates.py); deleted here after 2 days
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import random
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import newsbot

log = logging.getLogger("x_poster")

ROOT = Path(__file__).resolve().parent
EVENTS_DIR = ROOT / "state" / "x_approvals"
POSTED_PATH = ROOT / "state" / "x_posted.json"
DEBATE_DRAFTS = "debate_drafts"              # folder next to state.json

KEY_RE = re.compile(r"^[0-9a-f]{16}$")      # newsbot.item_id
CHOICE_RE = re.compile(r"^[A-HN1-8]$")       # a take's letter, N for the news post alone, or a pack draft's number
EVENT_RE = re.compile(r"^([0-9a-f]{16})\.(\d{13})\.json$")

DEFAULTS = {"enabled": False, "min_gap_minutes": 15, "max_gap_minutes": 40, "max_per_day": 12,
            "max_age_hours": 12, "reply": True, "attach_picture": True, "quiet_hours_ist": []}
DRAFT_WAIT = timedelta(hours=2)      # a tap can arrive before the news run has saved its draft
UNDO_GRACE = timedelta(minutes=5)    # a thread waits this long after its tap, so Undo has time to land
LOGIN_PAUSE = timedelta(hours=6)     # after X refuses the login: one try per 6 hours, not every run
LIMIT_PAUSE = timedelta(hours=3)     # after a rate limit
KEEP_DONE = timedelta(days=3)        # tap files of finished threads are deleted after this
KEEP_RECORDS = timedelta(days=7)
KEEP_DRAFTS = timedelta(days=2)      # as newsbot.save_state keeps the news drafts
PICTURE_MAX_BYTES = 5_000_000        # X's limit for an image
PICTURE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def settings(config: dict) -> dict:
    return {**DEFAULTS, **(config.get("x_posting") or {})}


# ───────────────────────── taps ─────────────────────────

def record(action: str, key: str, choice: str, message_id: str, now: datetime,
           events_dir: Path = EVENTS_DIR) -> Path:
    """Save one Queue or Undo tap as a new file. A new file per tap never conflicts with
    any other writer of the repo, so taps need no queue of their own."""
    if action not in ("approve", "cancel"):
        raise ValueError(f"unknown action {action!r}")
    if not KEY_RE.match(key):
        raise ValueError("bad draft key")
    if action == "approve" and not CHOICE_RE.match(choice):
        raise ValueError("bad choice")
    if message_id and not message_id.isdigit():
        raise ValueError("bad message id")
    events_dir.mkdir(parents=True, exist_ok=True)
    path = events_dir / f"{key}.{int(now.timestamp() * 1000):013d}.json"
    event = {"action": action, "choice": choice if action == "approve" else "",
             "message_id": int(message_id) if message_id else None, "at": now.isoformat()}
    path.write_text(json.dumps(event), encoding="utf-8")
    return path


class NoDraft(Exception):
    """A reply that names no draft for sure; the message says why, for Telegram."""


def draft_letters(draft: dict) -> str:
    """A news draft's Queue letters, as newsbot.queue_letters gives them."""
    return "ABCDEFGH"[:len(draft["takes"])] if draft.get("takes") else "N"


def find_draft(choice: str, sent_at: datetime, now: datetime, config_path: Path = newsbot.CONFIG_PATH,
               state_path: Path = newsbot.STATE_PATH, book_path: Path = POSTED_PATH) -> str:
    """The news draft a bare reply means ("B", sent from the notification's Reply, which
    quotes nothing): the newest one delivered before the reply. Only news drafts have
    letters, so a What's hot message or a detail pack sent after it doesn't get in the
    way. A post can't be taken back, so anything less than certain is refused."""
    if not re.fullmatch(r"[A-HN]", choice):
        raise NoDraft("reply with a take's letter, like A (or N for a draft without takes).")
    drafts = load_drafts(state_path)
    news = {key: draft for key, draft in drafts.items()
            if not draft.get("kind") and datetime.fromisoformat(draft["ts"]) <= sent_at}
    if not news:
        raise NoDraft("no news draft to queue. Open the chat and tap 🤖 Queue.")
    newest = max(datetime.fromisoformat(draft["ts"]) for draft in news.values())
    max_age = timedelta(hours=float(settings(newsbot.load_config(config_path))["max_age_hours"]))
    if now - newest > max_age:
        raise NoDraft("the last news draft is too old to post.")
    keys = [key for key, draft in news.items() if datetime.fromisoformat(draft["ts"]) == newest]
    if len(keys) > 1:   # one news run's drafts share its start time: no way to tell which was meant
        names = "\n".join(f"• <i>{html.escape(news[key]['headline'])}</i>" for key in keys)
        raise NoDraft(f"{len(keys)} drafts arrived together:\n{names}\n"
                      "In the chat, swipe the one you mean to reply to it, or tap its 🤖 Queue button.")
    key = keys[0]
    draft = news[key]
    headline = html.escape(draft["headline"])
    # What's hot uses the same letters: after one arrives, a bare letter may mean its topics.
    if any(other.get("kind") == "trending" and newest < datetime.fromisoformat(other["ts"]) <= sent_at
           for other in drafts.values()):
        raise NoDraft(f"What's hot arrived after <i>{headline}</i>, so a letter could mean either. "
                      "In the chat, swipe the message you mean to reply to it, or tap its 🤖 Queue button.")
    letters = draft_letters(draft)
    if choice not in letters:
        has = "no takes: reply N" if letters == "N" else f"takes {letters[0]}–{letters[-1]}"
        raise NoDraft(f"<i>{headline}</i> has {has}.")
    if key in load_book(book_path)["posts"]:
        raise NoDraft(f"the X poster is already done with <i>{headline}</i>.")
    return key


def tell_reply(key: str, choice: str, telegram, now: datetime | None = None,
               config_path: Path = newsbot.CONFIG_PATH, state_path: Path = newsbot.STATE_PATH,
               book_path: Path = POSTED_PATH, events_dir: Path = EVENTS_DIR) -> None:
    """After a reply queued a draft: say which story and take, out loud (it is the only way
    to see what a notification reply picked), with an Undo button relay/worker.js handles."""
    now = now or datetime.now(timezone.utc)
    s = settings(newsbot.load_config(config_path))
    draft = load_drafts(state_path).get(key)
    if not draft:
        telegram.say(f"⏳ Queued {choice} for X\n{today_line(today_counts(now, s, book_path, events_dir))}")
        return
    first, _ = thread_for(draft, choice, False)
    letters = "12345678"[:len(draft["takes"])] if draft.get("kind") == "pack" else draft_letters(draft)
    what = "Queued for X" if choice == "N" else f"Queued {choice} for X"   # as undoRow in relay/worker.js
    preview = first if len(first) <= 200 else first[:200].rsplit(" ", 1)[0] + "…"
    telegram.say(f"⏳ <b>{what}</b>: <i>{html.escape(draft['headline'])}</i>\n{html.escape(preview)}\n\n"
                 f"{today_line(today_counts(now, s, book_path, events_dir))}",
                 buttons=[[{"text": f"⏳ {what} · tap to undo", "callback_data": f"xc:{key}:{letters}"}]])


def latest_taps(events_dir: Path = EVENTS_DIR) -> dict[str, dict]:
    """The last tap on each draft: a Queue, or an Undo that takes it back."""
    latest = {}
    for path in sorted(events_dir.glob("*.json")) if events_dir.exists() else []:
        match = EVENT_RE.match(path.name)
        if not match:
            continue
        try:
            event = json.loads(path.read_text(encoding="utf-8"))
            event["at"] = datetime.fromisoformat(event["at"])
        except (ValueError, KeyError, TypeError):
            log.warning("unreadable tap file %s; ignored", path.name)
            continue
        latest[match.group(1)] = event   # names sort by draft, then by time
    return latest


# ───────────────────────── drafts ─────────────────────────

def debate_drafts(folder: Path) -> dict[str, dict]:
    """The debate posts waiting to be queued, by key. They have a file each because the news run
    owns state.json: a second writer would clash with it."""
    drafts = {}
    for path in folder.glob("*.json") if folder.exists() else []:
        try:
            draft = json.loads(path.read_text(encoding="utf-8"))
            datetime.fromisoformat(draft["ts"])
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("unreadable draft file %s; ignored", path.name)
            continue
        if KEY_RE.match(path.stem):
            drafts[path.stem] = draft
    return drafts


def load_drafts(state_path: Path = newsbot.STATE_PATH) -> dict[str, dict]:
    """Every draft with Queue buttons: the news run's, and the debate posts."""
    return {**debate_drafts(state_path.parent / DEBATE_DRAFTS), **newsbot.load_state(state_path).get("x_drafts", {})}


# ───────────────────────── book of posts ─────────────────────────

def load_book(path: Path = POSTED_PATH) -> dict:
    book = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    book.setdefault("posts", {})
    book.setdefault("daily", {"date": "", "count": 0})
    return book


def save_book(book: dict, path: Path = POSTED_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(book, indent=1, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def git_push(message: str) -> bool:
    """Commit the poster's files and push them; False if the push did not succeed."""
    def git(*args: str) -> bool:
        return subprocess.run(["git", *args], cwd=ROOT).returncode == 0
    # The folder, not the two names: git refuses a path that doesn't exist yet (no tap so far).
    if not git("add", "-A", "--", "state/"):
        return False
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        return True
    if not git("commit", "--quiet", "-m", f"{message} [skip ci]"):
        return False
    for _ in range(4):
        if not git("pull", "--rebase", "--quiet"):
            git("rebase", "--abort")
            continue
        if git("push", "--quiet"):
            return True
    return False


# ───────────────────────── Telegram ─────────────────────────

class Telegram:
    """Messages to you. A failure here is logged and never stops posting."""

    def __init__(self, token: str, chat_id: str):
        self.api, self.chat_id = f"https://api.telegram.org/bot{token}", chat_id

    def call(self, method: str, **payload) -> None:
        try:
            r = newsbot.telegram_post(f"{self.api}/{method}", json={"chat_id": self.chat_id, **payload}, timeout=20)
            if not r.ok:
                log.warning("Telegram %s failed: %s", method, r.text[:200])
        except requests.RequestException as e:
            log.warning("Telegram %s failed: %s", method, e)

    def say(self, text: str, buttons: list[list[dict]] | None = None, quiet: bool = False) -> None:
        self.call("sendMessage", text=text, parse_mode="HTML", disable_notification=quiet,
                  link_preview_options={"is_disabled": True},
                  **({"reply_markup": {"inline_keyboard": buttons}} if buttons else {}))

    def buttons(self, message_id: int | None, rows: list[list[dict]]) -> None:
        if message_id:
            self.call("editMessageReplyMarkup", message_id=message_id, reply_markup={"inline_keyboard": rows})


class Silent:
    """Dry runs and tests without a bot: print instead of sending."""

    def __init__(self):
        self.sent, self.edits = [], []

    def say(self, text, buttons=None, quiet=False):
        self.sent.append(text)
        print("telegram:", text)

    def buttons(self, message_id, rows):
        self.edits.append((message_id, rows))


def manual_rows(draft: dict, status: list[dict]) -> list[list[dict]]:
    """A draft's buttons after the poster is done with it: a status row on top of the
    usual Post on X and Read article buttons, so you can still post it by hand."""
    if draft.get("kind") == "pack":
        posts = [{"text": f"✅ Post {n} on X", "url": newsbot.intent_url(text)}
                 for n, text in enumerate(draft["takes"], 1)]
        return [status, *[posts[i:i + 2] for i in range(0, len(posts), 2)],
                [{"text": "📖 Read article", "url": draft["url"]}]]
    takes = {"posts": [{"text": t} for t in draft["takes"]]} if draft.get("takes") else None
    return [status, *newsbot.thread_buttons(draft["post"], takes, draft.get("lead", "take"), draft["url"],
                                             link_label=draft.get("link_label") or "📖 Read article")]


# What a topic's row shows once the poster is done with it (labels as in run's finish calls).
DONE_LABELS = {"unknown": "⚠️ Check X", "posting": "⚠️ Check X", "expired": "⌛ Not posted: too old",
               "too_long": "✋ Not posted: over 280", "missing": "⚠️ Post it by hand"}


def trending_rows(key: str, status: list[dict], drafts: dict, posts: dict, taps: dict) -> list[list[dict]]:
    """All the buttons of a What's hot message (trending.py), which holds several topics,
    each with its own key. Telegram swaps a message's whole keyboard, so every topic's
    row is built again: `status` for this one, and for the others what they show now
    (done, queued with Undo as relay/worker.js shows it, or still to choose)."""
    import trending   # imported late: it imports newsbot, like this module
    rows = []
    for other in drafts[key].get("group") or [key]:
        draft = drafts.get(other)
        if not draft:
            continue
        letters = "ABC"[:len(draft["takes"])]
        tap = taps.get(other)
        if other == key:
            rows.append(status)
        elif other in posts and posts[other].get("status") == "posted":
            rows.append([{"text": "✅ On X ↗", "url": post_link(posts[other]["id"])}])
        elif other in posts:
            rows.append([{"text": DONE_LABELS.get(posts[other]["status"], "⚠️ Check X"), "callback_data": "x-done"}])
        elif tap and tap["action"] == "approve":   # keep in step with undoRow in relay/worker.js
            rows.append([{"text": f"⏳ Queued {tap['choice']} for X · tap to undo",
                          "callback_data": f"xc:{other}:{letters}"}])
        else:
            rows.append(newsbot.queue_row(other, letters))
        rows.append(trending.post_row(draft["n"], draft["takes"]))
    return rows


# ───────────────────────── the thread ─────────────────────────

def thread_for(draft: dict, choice: str, reply: bool) -> tuple[str, str]:
    """Post 1 and its reply for the letter you picked. With thread_lead "take" the take
    is post 1 and the news post the reply; with "news" the other way round."""
    takes = draft.get("takes") or []
    if choice.isdigit():   # a draft from a Takes or detail-pack message: one post on its own
        index = int(choice) - 1
        return (takes[index] if 0 <= index < len(takes) else ""), ""
    index = "ABCDEFGH".find(choice)
    take = takes[index] if 0 <= index < len(takes) else ""
    if not take:
        first, second = draft["post"], ""
    elif draft.get("lead", "take") == "news":
        first, second = draft["post"], take
    else:
        first, second = take, draft["post"]
    return first, (second if reply else "")


def fetch_picture(url: str, folder: str) -> str:
    """The draft's picture as a file twitter-cli can upload, or "" (posted without it)."""
    if not url:
        return ""
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": newsbot.USER_AGENT})
        r.raise_for_status()
    except requests.RequestException as e:
        log.warning("picture not fetched (%s); posting without it", e)
        return ""
    mime = newsbot.image_mime(r.content)
    if mime not in PICTURE_TYPES or len(r.content) > PICTURE_MAX_BYTES:
        log.warning("picture is not a JPEG/PNG/WebP/GIF under 5 MB; posting without it")
        return ""
    path = Path(folder) / f"picture{PICTURE_TYPES[mime]}"
    path.write_bytes(r.content)
    return str(path)


class NotPosted(Exception):
    """X refused before posting: nothing went out. `pause` is how long to wait."""

    def __init__(self, reason: str, pause: timedelta | None):
        super().__init__(reason)
        self.pause = pause


class MaybePosted(Exception):
    """The outcome is unknown: X may have posted. Never retried."""


def make_client():
    """twitter-cli with your X login from the TWITTER_AUTH_TOKEN and TWITTER_CT0 secrets.
    Only the environment is read: never a browser's cookie store."""
    logging.getLogger("twitter_cli").setLevel(logging.WARNING)   # keep request details out of public logs
    from twitter_cli.auth import load_from_env
    from twitter_cli.client import TwitterClient
    cookies = load_from_env()
    if not cookies:
        raise NotPosted("the TWITTER_AUTH_TOKEN and TWITTER_CT0 secrets are not set", LOGIN_PAUSE)
    client = TwitterClient(cookies["auth_token"], cookies["ct0"], cookie_string=cookies.get("cookie_string"))
    if getattr(client, "_client_transaction", "unknown") is None:
        # It couldn't read X's page to learn how to sign requests: every post would be refused.
        raise NotPosted("twitter-cli couldn't read x.com to sign requests (X may be blocking GitHub, "
                        "or changed its page)", LIMIT_PAUSE)
    return client


def send_post(client, text: str, reply_to: str = "", media_ids: list[str] | None = None) -> str:
    """One post; its ID. Errors that prove nothing was posted raise NotPosted, the rest
    MaybePosted."""
    from twitter_cli.exceptions import AuthenticationError, RateLimitError, TwitterAPIError
    try:
        tweet_id = client.create_tweet(text, reply_to_id=reply_to or None, media_ids=media_ids or None)
    except AuthenticationError as e:
        raise NotPosted(f"X refused the login: {e}", LOGIN_PAUSE) from e
    except RateLimitError as e:
        raise NotPosted(f"X rate limit: {e}", LIMIT_PAUSE) from e
    except TwitterAPIError as e:
        message = str(getattr(e, "message", "") or e)
        if e.status_code in (401, 403):
            raise NotPosted(f"X refused the login or the post (HTTP {e.status_code}): {message[:200]}",
                            LOGIN_PAUSE) from e
        if e.status_code == 429:
            raise NotPosted(f"X rate limit: {message[:200]}", LIMIT_PAUSE) from e
        if message.startswith("REFUSING unsigned write"):
            # twitter-cli itself stopped: it couldn't sign the request like X's page does.
            raise NotPosted("twitter-cli couldn't sign the request like X's own page does; "
                            "X may have changed its page", LIMIT_PAUSE) from e
        if message.startswith(("Twitter API returned errors", "Twitter API: ")):
            # X answered with an error instead of a post (e.g. "looks automated", duplicate).
            raise NotPosted(f"X refused the post: {message[:200]}", LOGIN_PAUSE) from e
        raise MaybePosted(message[:200]) from e
    except Exception as e:   # a network failure mid-request: X may have posted
        raise MaybePosted(f"{type(e).__name__}: {e}"[:200]) from e
    if not tweet_id:
        raise MaybePosted("X answered without a post ID")
    return str(tweet_id)


# ───────────────────────── one run ─────────────────────────

def random_gap(s: dict) -> float:
    """Minutes until the next post may go out: any value between the two settings, drawn
    fresh each time, so the posts don't keep a rhythm."""
    low = float(s["min_gap_minutes"])
    high = max(low, float(s.get("max_gap_minutes", low + float(s.get("gap_jitter_minutes", 0)))))
    return random.uniform(low, high)


def today_counts(now: datetime, s: dict, book_path: Path = POSTED_PATH,
                 events_dir: Path = EVENTS_DIR) -> dict:
    """Today's posts (IST day) against max_per_day: posted, still queued, and free slots."""
    book = load_book(book_path)
    today = now.astimezone(newsbot.IST).date().isoformat()
    posted = book["daily"]["count"] if book["daily"]["date"] == today else 0
    max_age = timedelta(hours=float(s["max_age_hours"]))
    queued = sum(1 for key, tap in latest_taps(events_dir).items()
                 if tap["action"] == "approve" and key not in book["posts"] and now - tap["at"] <= max_age)
    cap = int(s["max_per_day"])
    return {"posted": posted, "queued": queued, "cap": cap, "left": max(0, cap - posted - queued)}


def today_line(counts: dict) -> str:
    """One Telegram line with today's count, so you can keep the last slots for big news."""
    line = f"🐦 <b>X today:</b> {counts['posted']} of {counts['cap']} posted · {counts['queued']} queued · "
    if counts["left"] == 0:
        return line + "⛔ <b>no slots left</b>: more taps wait until after midnight IST (and may expire)"
    if counts["left"] == 1:
        return line + "⚠️ <b>1 slot left</b>"
    return line + f"{counts['left']} slots left"


def tell_today(action: str, key: str, telegram, now: datetime | None = None,
               config_path: Path = newsbot.CONFIG_PATH, state_path: Path = newsbot.STATE_PATH,
               book_path: Path = POSTED_PATH, events_dir: Path = EVENTS_DIR) -> None:
    """After a Queue or Undo tap: a quiet message with today's count."""
    now = now or datetime.now(timezone.utc)
    s = settings(newsbot.load_config(config_path))
    draft = load_drafts(state_path).get(key)
    what = "⏳ Queued for X" if action == "approve" else "↩️ Taken off the X queue"
    headline = f": <i>{html.escape(draft['headline'])}</i>" if draft else ""
    telegram.say(f"{what}{headline}\n{today_line(today_counts(now, s, book_path, events_dir))}", quiet=True)


def next_wait(now: datetime | None = None, config_path: Path = newsbot.CONFIG_PATH,
              book_path: Path = POSTED_PATH, events_dir: Path = EVENTS_DIR,
              state_path: Path = newsbot.STATE_PATH) -> int:
    """Seconds until the next queued thread is due, or -1 when nothing is queued (or the
    poster is paused or done for the day). The workflow sleeps this long and runs again,
    so a 15-minute gap is 15 minutes, not the next half-hourly run."""
    now = now or datetime.now(timezone.utc)
    s = settings(newsbot.load_config(config_path))
    book = load_book(book_path)
    today = now.astimezone(newsbot.IST).date().isoformat()
    done_today = book["daily"]["count"] if book["daily"]["date"] == today else 0
    if not s["enabled"] or done_today >= int(s["max_per_day"]):
        return -1
    if book.get("paused_until") and datetime.fromisoformat(book["paused_until"]) > now:
        return -1
    if newsbot.in_quiet_hours(now.astimezone(newsbot.IST), s.get("quiet_hours_ist")):
        return -1
    drafts = load_drafts(state_path)   # not saved yet: a later run posts it
    queued = [tap["at"] for key, tap in latest_taps(events_dir).items()
              if tap["action"] == "approve" and key not in book["posts"] and key in drafts]
    if not queued:
        return -1
    due = min(queued) + UNDO_GRACE
    if book.get("next_post_at"):
        due = max(due, datetime.fromisoformat(book["next_post_at"]))
    return max(0, int((due - now).total_seconds()) + 5)


def post_link(tweet_id: str) -> str:
    return f"https://x.com/i/status/{tweet_id}"


def run(now: datetime | None = None, config_path: Path = newsbot.CONFIG_PATH,
        state_path: Path = newsbot.STATE_PATH, book_path: Path = POSTED_PATH,
        events_dir: Path = EVENTS_DIR, telegram=None, client_factory=make_client,
        push=git_push, dry_run: bool = False) -> int:
    now = now or datetime.now(timezone.utc)
    s = settings(newsbot.load_config(config_path))
    if not s["enabled"]:
        log.info("X posting is off (x_posting.enabled in config.yaml)")
        return 0
    telegram = telegram or Silent()
    drafts = load_drafts(state_path)
    taps = latest_taps(events_dir)
    book = load_book(book_path)
    posts = book["posts"]
    esc = html.escape

    def finish(key: str, status: str, label: str, note: str, tap: dict | None = None, **extra) -> None:
        posts[key] = {"status": status, "at": now.isoformat(), **extra}
        draft = drafts.get(key)
        if draft and tap:
            status_row = [{"text": label, "callback_data": "x-done"}]
            telegram.buttons(tap.get("message_id"), trending_rows(key, status_row, drafts, posts, taps)
                             if draft.get("kind") == "trending" else manual_rows(draft, status_row))
        headline = esc(draft["headline"]) if draft else key
        telegram.say(f"{note}\n<i>{headline}</i>")

    # A run that died between the "posting" mark and the result: X may have the post.
    for key in [key for key, rec in posts.items() if rec["status"] == "posting"]:
        finish(key, "unknown", "⚠️ Check X", "⚠️ <b>X poster:</b> a run stopped while posting this thread. "
               "Check your X profile: if it isn't there, post it by hand. It won't be tried again.",
               taps.get(key))

    # The queue: drafts whose last tap is Queue and that the poster hasn't handled.
    ready = []
    for key, tap in sorted(taps.items(), key=lambda kv: kv[1]["at"]):
        if tap["action"] != "approve" or key in posts:
            continue
        age = now - tap["at"]
        if age > timedelta(hours=float(s["max_age_hours"])):
            finish(key, "expired", "⌛ Not posted: too old", f"⌛ <b>X poster:</b> queued for over "
                   f"{s['max_age_hours']} hours without a free slot, so it was dropped as stale.", tap)
        elif age < UNDO_GRACE:
            continue
        elif key not in drafts:
            if age > DRAFT_WAIT:
                finish(key, "missing", "", "⚠️ <b>X poster:</b> this thread's text was not found in the saved "
                       "state, so it can't be posted. Post it by hand.")
        else:
            ready.append((key, tap))
    log.info("X queue: %d ready", len(ready))

    today = now.astimezone(newsbot.IST).date().isoformat()
    if book["daily"]["date"] != today:
        book["daily"] = {"date": today, "count": 0}
    paused = book.get("paused_until") and datetime.fromisoformat(book["paused_until"]) > now
    next_at = book.get("next_post_at") and datetime.fromisoformat(book["next_post_at"])
    reason = ("paused until " + book["paused_until"] + " (" + book.get("paused_reason", "") + ")" if paused
              else f"next post not before {book['next_post_at']}" if next_at and next_at > now
              else f"{s['max_per_day']} posts today already" if book["daily"]["count"] >= int(s["max_per_day"])
              else "quiet hours" if newsbot.in_quiet_hours(now.astimezone(newsbot.IST), s.get("quiet_hours_ist"))
              else "")
    if not ready or reason:
        if ready:
            log.info("not posting now: %s", reason)
        return wrap_up(book, book_path, taps, events_dir, now, push, dry_run)

    key, tap = ready[0]
    draft = drafts[key]
    first, second = thread_for(draft, tap["choice"], bool(s["reply"]))
    too_long = [text for text in (first, second) if text and newsbot.x_len(text) > newsbot.X_LIMIT]
    if too_long:
        finish(key, "too_long", "✋ Not posted: over 280", "✋ <b>X poster:</b> a post in this thread is over "
               "280 characters, which needs X Premium. Post it by hand.", tap)
        return wrap_up(book, book_path, taps, events_dir, now, push, dry_run)
    if dry_run:
        print(f"would post {key} (choice {tap['choice']}):\n{first}\n--- reply ---\n{second or '(none)'}")
        return 0

    with tempfile.TemporaryDirectory() as folder:
        try:
            client = client_factory()   # nothing is posted before the "posting" mark is pushed
            media = []
            picture = fetch_picture(draft.get("photo", ""), folder) if s["attach_picture"] else ""
            if picture:
                try:
                    media = [client.upload_media(picture)]
                except Exception as e:   # an upload isn't a post: carry on without the picture
                    log.warning("picture upload failed (%s); posting without it", e)
        except NotPosted as e:
            return pause(book, e, telegram, now, book_path, taps, events_dir, push)
        except Exception as e:
            return pause(book, NotPosted(f"could not start twitter-cli: {e}", LOGIN_PAUSE),
                         telegram, now, book_path, taps, events_dir, push)

        posts[key] = {"status": "posting", "at": now.isoformat(), "choice": tap["choice"]}
        save_book(book, book_path)
        if not push(f"x poster: posting {key}"):
            log.error("could not save the posting mark; not posting this run")
            return 1
        try:
            tweet_id = send_post(client, first, media_ids=media)
        except NotPosted as e:
            del posts[key]   # nothing went out: it stays queued
            return pause(book, e, telegram, now, book_path, taps, events_dir, push)
        except MaybePosted as e:
            finish(key, "unknown", "⚠️ Check X", "⚠️ <b>X poster:</b> X gave an unclear answer "
                   f"({esc(str(e))}). It may have posted: check your profile before posting by hand. "
                   "It won't be tried again.", tap)
            return wrap_up(book, book_path, taps, events_dir, now, push, dry_run, failed=True)

    posts[key] = {"status": "posted", "at": now.isoformat(), "choice": tap["choice"], "id": tweet_id}
    book.pop("paused_until", None)
    book.pop("paused_reason", None)
    book["daily"]["count"] += 1
    book["next_post_at"] = (now + timedelta(minutes=random_gap(s))).isoformat()
    reply_note = ""
    if second:
        try:
            posts[key]["reply_id"] = send_post(client, second, reply_to=tweet_id)
        except (NotPosted, MaybePosted) as e:
            posts[key]["reply_failed"] = str(e)[:200]
            reply_note = (f"\n⚠️ The reply didn't go out ({esc(str(e)[:120])}). Add it by hand if you want it:\n"
                          + newsbot.copyable(second))
    save_book(book, book_path)
    pushed = push(f"x poster: posted {key}")
    on_x = [{"text": "✅ On X ↗", "url": post_link(tweet_id)}]
    telegram.buttons(tap.get("message_id"), trending_rows(key, on_x, drafts, posts, taps)
                     if draft.get("kind") == "trending" else
                     [on_x, [{"text": draft.get("link_label") or "📖 Read article", "url": draft["url"]}]])
    telegram.say(f"✅ <b>Posted on X</b>: <i>{esc(draft['headline'])}</i>{reply_note}\n"
                 + today_line(today_counts(now, s, book_path, events_dir)),
                 [[{"text": "Open on X ↗", "url": post_link(tweet_id)}]], quiet=not reply_note)
    log.info("posted %s as %s", key, tweet_id)
    if not pushed:
        log.error("posted, but the record could not be pushed: the next run would think the post "
                  "may have failed and ask you to check X")
    wrap_up(book, book_path, taps, events_dir, now, push, dry_run)
    return 0 if pushed else 1


def pause(book: dict, error: NotPosted, telegram, now: datetime, book_path: Path, taps: dict,
          events_dir: Path, push) -> int:
    """Stop posting for a while and say why, once per pause."""
    until = now + (error.pause or LOGIN_PAUSE)
    first_time = not book.get("paused_reason")
    book["paused_until"], book["paused_reason"] = until.isoformat(), str(error)[:300]
    log.error("not posted: %s; paused until %s", error, until.isoformat())
    if first_time:
        telegram.say(f"⏸ <b>X poster paused</b>: {html.escape(str(error)[:300])}\nYour queue is kept. "
                     f"It tries once more at {until.astimezone(newsbot.IST):%H:%M} IST. If X logged you out, "
                     "update the TWITTER_AUTH_TOKEN and TWITTER_CT0 secrets (X_POSTER.md), then run the "
                     "X poster workflow with check-login.")
    return wrap_up(book, book_path, taps, events_dir, now, push, False, failed=True)


def wrap_up(book: dict, book_path: Path, taps: dict, events_dir: Path, now: datetime, push,
            dry_run: bool, failed: bool = False) -> int:
    """Forget old threads, delete their tap files and save."""
    if dry_run:
        return 0
    old = {key for key, rec in book["posts"].items()
           if rec["status"] != "posting" and now - datetime.fromisoformat(rec["at"]) > KEEP_DONE}
    for path in events_dir.glob("*.json") if events_dir.exists() else []:
        match = EVENT_RE.match(path.name)
        tap = taps.get(match.group(1)) if match else None
        stale = tap and now - tap["at"] > KEEP_RECORDS   # an Undo nobody re-queued, long ago
        if match and (match.group(1) in old or stale):
            path.unlink()
    folder = events_dir.parent / DEBATE_DRAFTS
    for key, draft in debate_drafts(folder).items():
        if now - datetime.fromisoformat(draft["ts"]) > KEEP_DRAFTS:
            (folder / f"{key}.json").unlink()
    book["posts"] = {key: rec for key, rec in book["posts"].items()
                     if rec["status"] == "posting" or now - datetime.fromisoformat(rec["at"]) <= KEEP_RECORDS}
    save_book(book, book_path)
    ok = push("x poster: update queue")
    return 1 if failed or not ok else 0


def check_login(telegram, client_factory=make_client) -> int:
    """Ask X who the saved login belongs to, from where the poster runs, check that
    twitter-cli can sign posts from there too, and clear a pause."""
    from twitter_cli.auth import load_from_env, verify_cookies
    logging.getLogger("twitter_cli").setLevel(logging.WARNING)
    cookies = load_from_env()
    if not cookies:
        telegram.say("❌ <b>X login check</b>: the TWITTER_AUTH_TOKEN and TWITTER_CT0 secrets are not set.")
        return 1
    try:
        who = verify_cookies(cookies["auth_token"], cookies["ct0"], cookies.get("cookie_string"))
    except Exception as e:
        telegram.say(f"❌ <b>X login check</b>: X refused the login from GitHub ({html.escape(str(e)[:200])}). "
                     "Copy fresh cookies from Brave (X_POSTER.md).")
        return 1
    try:
        client = client_factory()   # reads x.com to learn how to sign posts, as a post run does
    except NotPosted as e:
        telegram.say(f"❌ <b>X login check</b>: the login works, but {html.escape(str(e))}. "
                     "Posts would be refused; try again later (X_POSTER.md).")
        return 1
    except Exception as e:
        telegram.say(f"❌ <b>X login check</b>: twitter-cli failed to start ({html.escape(str(e)[:200])}).")
        return 1
    name = who.get("screen_name")
    if not name:   # the quick check was inconclusive: ask X whose account this is
        try:
            name = client.fetch_me().screen_name
        except Exception as e:
            status = getattr(e, "status_code", None)
            refused = status in (401, 403) or type(e).__name__ == "AuthenticationError"
            telegram.say(f"❌ <b>X login check</b>: {'X refused the login' if refused else 'X could not say whose login this is'}"
                         f" ({html.escape(str(e)[:200])}). "
                         + ("Copy fresh cookies from Brave (X_POSTER.md)." if refused
                            else "Run the check again later; if it keeps failing, copy fresh cookies from Brave."))
            return 1
    if not name:
        telegram.say("❌ <b>X login check</b>: X answered, but without an account name. Run the check again later.")
        return 1
    telegram.say(f"✅ <b>X login check</b>: logged in as @{html.escape(name)} from GitHub. "
                 "Queued threads will be posted.")
    book = load_book()
    if book.pop("paused_until", None):
        book.pop("paused_reason", None)
        save_book(book)
        git_push("x poster: login checked, pause cleared")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--enabled", action="store_true", help="exit 0 if x_posting.enabled is true, else 1")
    ap.add_argument("--record", choices=["approve", "cancel"], help="save one Queue or Undo tap")
    ap.add_argument("--key", default="")
    ap.add_argument("--choice", default="")
    ap.add_argument("--message-id", default="")
    ap.add_argument("--sent-at", default="",
                    help="a reply's Telegram time (Unix seconds); with --key latest, the draft is the newest before it")
    ap.add_argument("--tell-reply", action="store_true",
                    help="after a reply queued a draft: say which one, with Undo (with --key and --choice)")
    ap.add_argument("--check-login", action="store_true", help="check the X login and tell Telegram")
    ap.add_argument("--dry-run", action="store_true", help="say what would be posted; post and save nothing")
    ap.add_argument("--tell-today", choices=["approve", "cancel"],
                    help="after a tap: tell Telegram today's count (with --key)")
    ap.add_argument("--next-wait", action="store_true",
                    help="print the seconds until the next queued thread is due, or -1")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.enabled:
        return 0 if settings(newsbot.load_config())["enabled"] else 1
    if args.next_wait:
        print(next_wait())
        return 0
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    telegram = Telegram(token, chat_id) if token and chat_id and not args.dry_run else Silent()
    if args.record:
        # The last line printed is the draft's key, for the workflow; nothing when no tap was saved.
        now, key = datetime.now(timezone.utc), args.key
        if key == "latest":
            if args.record != "approve" or not args.sent_at.isdigit():
                raise ValueError("--key latest needs approve and --sent-at")
            try:
                key = find_draft(args.choice, datetime.fromtimestamp(int(args.sent_at), timezone.utc), now)
            except NoDraft as e:
                log.info("reply not queued: %s", e)
                telegram.say(f"⚠️ Not queued: {e}")
                return 0
        path = record(args.record, key, args.choice, args.message_id, now)
        log.info("saved %s", path.name)
        print(key)
        return 0
    if args.tell_reply:
        if not KEY_RE.match(args.key) or not CHOICE_RE.match(args.choice):
            raise ValueError("bad draft key or choice")
        tell_reply(args.key, args.choice, telegram)
        return 0
    if args.check_login:
        return check_login(telegram)
    if args.tell_today:
        tell_today(args.tell_today, args.key, telegram)
        return 0
    return run(telegram=telegram, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
