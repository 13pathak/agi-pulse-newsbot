"""Reading Reddit and X, and the once-a-day marker files: shared by hot_posts.py, debates.py
and x_signals.py.

Reddit is read through Monid's free tier (MONID_API_KEY): it often blocks GitHub's servers and
the owner's PC. Scheduled X reads live in monid_x.py. The optional local X reader leaves a summary in the
X_SIGNALS secret; `load_x` reads it and says what is wrong when it is missing or old. The name is
from the daily What's hot message that hot_posts.py replaced in January 2027.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import requests

import newsbot as nb

log = logging.getLogger("trending")

MAX_TRIES = 2          # runs per IST day that may try (and spend Gemini requests)
HTTP_TIMEOUT = 20
UA = {"User-Agent": "agi-pulse-newsbot"}
# The X reader's last good read on the PC it runs on (x_signals.py). On GitHub Actions the
# same data arrives in the X_SIGNALS secret instead.
X_LOCAL_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "agi-pulse-newsbot" / "x_signals.json"

# A Hacker News title must look like AI to be a candidate; Gemini judges the rest.
AI_WORDS = re.compile(
    r"\b(ai|a\.i\.|agi|llms?|gpt[\w.-]*|openai|anthropic|claude|gemini|deepmind|grok|xai|mistral|"
    r"llama|qwen|deepseek|kimi|chatbot|chatgpt|copilot|cursor|agents?|agentic|neural|transformers?|"
    r"machine learning|deep learning|inference|nvidia|gpus?|tokens?|prompts?|diffusion|robots?|"
    r"robotics|hugging ?face|fine-?tun\w*|rag|embeddings?|models?)\b", re.I)
# Never offered, whatever the stars: adult content and crude names.
BLOCKED = re.compile(r"nsfw|porn|hentai|uncensored|\bsex|fuck|shit|crack(ed)?\b|jailbreak", re.I)


# ───────────────────────── settings & state ─────────────────────────


def load_marker(path: Path) -> dict:
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return marker if isinstance(marker, dict) else {}


def save_marker(marker: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def time_has_come(cfg: dict, marker: dict, now: datetime) -> bool:
    """At or after `at_ist`, not sent yet this IST day, and fewer than MAX_TRIES tries
    today. Runs are sometimes skipped, so any later run that day still counts."""
    if not cfg["enabled"]:
        return False
    now_ist = now.astimezone(nb.IST)
    hour, minute = (int(part) for part in str(cfg["at_ist"]).split(":"))
    if (now_ist.hour, now_ist.minute) < (hour, minute):
        return False
    if marker.get("date") != now_ist.date().isoformat():
        return True
    return not marker.get("done") and int(marker.get("tries") or 0) < MAX_TRIES


# ───────────────────────── sources ─────────────────────────

def get_json(url: str, headers: dict | None = None):
    response = requests.get(url, headers={**UA, **(headers or {})}, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


# ───────────────────────── Reddit (through Monid's free tier) ─────────────────────────

MONID_API = "https://api.monid.ai/v1"
# Monid's free Reddit endpoint, run by its "Simple Free Tools" provider: up to 25 posts,
# 50 calls an hour and 200 a day shared with its other free social tools. This entry point
# accepts only /free/ endpoints. Paid X reads have a separate budget and allowlist.
MONID_PROVIDER = "sft"
MONID_ENDPOINT = "/free/reddit/subreddit-posts"
MONID_POLL = 3


def reddit_input(subreddit: str) -> dict:
    """One subreddit's hot posts: mostly from the last day, ranked by votes and age. (The
    endpoint takes only subreddit, sort and limit; "top" has no time window to pick.)"""
    return {"body": {"subreddit": subreddit, "sort": "hot", "limit": 25}}


class MonidError(requests.RequestException):
    """Monid refused or failed a call. `stop` means the other subreddits would fail the same
    way (a bad key, the free limit). `detail` is Monid's answer, shown only by --reddit-check:
    the run logs of a public repo are public."""

    def __init__(self, message: str, stop: bool = False, detail: str = ""):
        super().__init__(message)
        self.stop, self.detail = stop, detail


def monid_headers(key: str) -> dict:
    return {**UA, "Authorization": f"Bearer {key}"}


def monid_run(provider: str, endpoint: str, input_: dict, key: str, deadline: float):
    """One Monid run's output. Monid answers 200 with the output, or 202 with a run id to
    poll until it is done."""
    if not endpoint.startswith("/free/"):
        raise MonidError(f"{endpoint} is not one of Monid's free endpoints", stop=True)
    response = requests.post(f"{MONID_API}/run", json={"provider": provider, "endpoint": endpoint, "input": input_},
                             headers=monid_headers(key), timeout=HTTP_TIMEOUT)
    return monid_output(response, key, deadline)


def monid_output(response, key: str, deadline: float):
    """Poll an existing run only. A timeout must never resubmit the original request."""
    if response.status_code >= 400:
        hint = {401: "Monid refused the key (MONID_API_KEY)", 402: "Monid wants payment: is the free limit used up?",
                429: "Monid's free limit is used up for now"}.get(response.status_code)
        raise MonidError(hint or f"Monid answered {response.status_code}",
                         stop=response.status_code in (401, 402, 403, 429), detail=response.text[:1500])
    run = response.json()
    while run.get("status") == "RUNNING":
        if time.monotonic() > deadline:
            raise MonidError("Monid took too long", stop=True)
        time.sleep(MONID_POLL)
        response = requests.get(f"{MONID_API}/runs/{urllib.parse.quote(str(run['runId']), safe='')}",
                                headers=monid_headers(key), timeout=HTTP_TIMEOUT, allow_redirects=False)
        response.raise_for_status()
        run = response.json()
    detail = json.dumps(run, ensure_ascii=False)[:1500]
    if run.get("status") != "COMPLETED":
        raise MonidError(f"Monid's run ended {run.get('status')}", detail=detail)
    code = (run.get("providerResponse") or {}).get("httpStatus")
    if isinstance(code, int) and not 200 <= code < 300:
        raise MonidError(f"Monid provider answered {code}", detail=detail)
    return run.get("output")


def reddit_posts(output) -> list[dict]:
    """Everything in Monid's answer shaped like a Reddit post, whatever it is wrapped in."""
    found = []

    def visit(node):
        if isinstance(node, dict):
            if node.get("title") and any(k in node for k in ("permalink", "subreddit", "likes", "score", "ups",
                                                               "upvotes", "num_comments", "numComments")):
                found.append(node)
                return
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(output)
    return found


def first_of(post: dict, *keys: str):
    """The first of these fields that has a value. A true/false is no value here: Reddit's
    own "likes" is the reader's vote, not a count."""
    for key in keys:
        if post.get(key) not in (None, "") and not isinstance(post.get(key), bool):
            return post[key]
    return None


def to_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def age_hours(raw, now: datetime) -> float | None:
    """How old a post is, from a Unix time (seconds or milliseconds) or an ISO date."""
    try:
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            when = datetime.fromtimestamp(raw / 1000 if raw > 1e11 else raw, timezone.utc)
        elif isinstance(raw, str):
            when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    return (now - when).total_seconds() / 3600


# ───────────────────────── X (from the reader on your PC) ─────────────────────────

# Tracking and personal share tokens (a gift link's accessToken works for anyone who has it).
TRACKING = re.compile(r"^(utm_\w+|ref|ref_src|s|t|fbclid|gclid|mc_cid|mc_eid|cmpid|smid|source|leadsource|srnd|"
                      r"accesstoken|share_token|sharetoken|gift|giftcode|unlocked_article_code|sh|si|igshid)$", re.I)


def normalize_url(url: str) -> str:
    """The same page whatever tracking a share added: no fragment, tracking parameters,
    "www." or trailing slash, and a lower-case host."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return url
    query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                                    if not TRACKING.match(k)])
    host = parts.netloc.lower().removeprefix("www.")
    return urllib.parse.urlunsplit(("https" if parts.scheme in ("http", "https") else parts.scheme,
                                    host, parts.path.rstrip("/") or "/", query, ""))


def load_x(now: datetime, cfg: dict, raw: str | None = None) -> tuple[dict | None, str]:
    """The X reader's signals if they are fresh, and a note for the message when
    something is wrong with the reader. (None, "") when it isn't set up."""
    if not cfg.get("x_signals", True):
        return None, ""
    if raw is None:
        raw = os.environ.get("X_SIGNALS") or ""
        if not raw and not os.environ.get("GITHUB_ACTIONS"):
            try:
                raw = X_LOCAL_FILE.read_text(encoding="utf-8")
            except OSError:
                raw = ""
    if not raw.strip():
        return None, ""
    try:
        signals = json.loads(raw)
        age = now - datetime.fromisoformat(signals["at"])
    except (ValueError, TypeError, KeyError):
        return None, "⚠️ The X reader's data could not be read."
    status = signals.get("status")
    fix = "On your PC, run: python x_signals.py --login"
    if status == "logged_out":
        return None, f"⚠️ The X reader on your PC is logged out of X. {fix}"
    if status == "locked":
        return None, f"⚠️ X wants the X reader's account to prove it's a person. {fix} and follow X's steps."
    if status != "ok":
        return None, f"⚠️ X reader: {signals.get('note') or status}"
    hours = age.total_seconds() / 3600
    if hours > float(cfg.get("x_max_age_hours") or 14):
        return None, f"ℹ️ No fresh X data: the X reader last read X {hours:.0f} hours ago. Is the PC on?"
    if signals.get("warning"):   # an earlier good read, kept after the latest one failed
        note = {"logged_out": f"⚠️ The X reader on your PC is logged out of X. {fix}",
                "locked": f"⚠️ X wants the X reader's account to prove it's a person. {fix}"}
        return signals, note.get(signals["warning"], f"⚠️ X reader: {signals.get('note') or signals['warning']}")
    return signals, ""


def compact(n: int) -> str:
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.1f}K" if n >= 10_000 else str(n)
