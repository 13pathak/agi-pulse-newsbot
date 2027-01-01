"""Reading Reddit, and the once-a-day marker files: shared by hot_posts.py, debates.py and monid_x.py.

Reddit is read through Monid's free tier (MONID_API_KEY): it often blocks GitHub's servers and
the owner's PC. X is read in monid_x.py. The name is from the daily What's hot message that
hot_posts.py replaced in January 2027.
"""
from __future__ import annotations

import json
import logging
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
    way (a bad key, the free limit). `detail` is Monid's answer. Never
    log it: the run logs of a public repo are public."""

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


def compact(n: int) -> str:
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.1f}K" if n >= 10_000 else str(n)
