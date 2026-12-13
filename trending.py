#!/usr/bin/env python3
"""What's hot: once a day, the AI topics tech people are discussing, with posts to write.

The sources are free and need no key: Hacker News (most-discussed stories of the last
day) and Hugging Face (trending models). GitHub's new-repo search was tried and left
out: its top results were mostly star-farmed repos. With the X reader set up on your PC
(x_signals.py, X_READER.md), the links shared on your own X timeline join them, and
your timeline's talk and X's AI trends tell Gemini what is hot there. Without it, or
when its data is stale, the message is made exactly as before. With a Monid key
(MONID_API_KEY), the hot posts in a few AI subreddits join too, through Monid's free
tier: they mark the models Reddit is discussing and tell Gemini what is hot there.

Gemini picks the topics worth a post for this account, skipping what the news bot
already sent. Each topic's posts are then written from its full page, like the takes
(article_details.build_pack): the same number check, copied-wording check and voice.
Nothing is posted automatically. With X posting on (X_POSTER.md), each topic also gets a
row of 🤖 Queue buttons that hand one of its posts to the X poster. See TRENDING.md.

  python trending.py --due      exit 0 if the message is due now (used by the workflow)
  python trending.py            send it if due, then remember the day
  python trending.py --force    send one now (topics sent are still remembered)
  python trending.py --print    list today's candidates; no Gemini, no Telegram
  python trending.py --reddit-check   test the Monid key and show what its Reddit endpoint returns
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import newsbot as nb

log = logging.getLogger("trending")

ROOT = Path(__file__).resolve().parent
MARKER_PATH = ROOT / "state" / "trending.json"   # {"date", "tries", "done", "sent": {url: iso time}}
DEFAULTS = {"enabled": True, "at_ist": "18:00", "topics": 3, "hn_min_points": 60,
            "x_signals": True, "x_max_age_hours": 14,
            "reddit": True, "reddit_min_score": 100,
            "reddit_subreddits": ["LocalLLaMA", "MachineLearning", "OpenAI", "ClaudeAI", "singularity"]}
MAX_TRIES = 2          # runs per IST day that may try (and spend Gemini requests)
REMEMBER_DAYS = 7      # a topic sent is not offered again for this long
HTTP_TIMEOUT = 20
UA = {"User-Agent": "agi-pulse-newsbot (trending)"}
# The X reader's last good read on the PC it runs on (x_signals.py). On GitHub Actions the
# same data arrives in the X_SIGNALS secret instead.
X_LOCAL_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "agi-pulse-newsbot" / "x_signals.json"
X_MAX_CANDIDATES = 12

# A Hacker News title must look like AI to be a candidate; Gemini judges the rest.
AI_WORDS = re.compile(
    r"\b(ai|a\.i\.|agi|llms?|gpt[\w.-]*|openai|anthropic|claude|gemini|deepmind|grok|xai|mistral|"
    r"llama|qwen|deepseek|kimi|chatbot|chatgpt|copilot|cursor|agents?|agentic|neural|transformers?|"
    r"machine learning|deep learning|inference|nvidia|gpus?|tokens?|prompts?|diffusion|robots?|"
    r"robotics|hugging ?face|fine-?tun\w*|rag|embeddings?|models?)\b", re.I)
# Never offered, whatever the stars: adult content and crude names.
BLOCKED = re.compile(r"nsfw|porn|hentai|uncensored|\bsex|fuck|shit|crack(ed)?\b|jailbreak", re.I)


class TrendingError(Exception):
    """A failure worth a one-line log; the news run carries on."""


# ───────────────────────── settings & state ─────────────────────────

def settings(config: dict) -> dict:
    return {**DEFAULTS, **(config.get("trending") or {})}


def load_marker(path: Path | None = None) -> dict:
    try:
        marker = json.loads((path or MARKER_PATH).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return marker if isinstance(marker, dict) else {}


def save_marker(marker: dict, path: Path | None = None) -> None:
    path = path or MARKER_PATH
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


def recent_sent(marker: dict, now: datetime) -> dict:
    """The topics sent in the last REMEMBER_DAYS, by URL."""
    keep = {}
    for url, when in (marker.get("sent") or {}).items():
        try:
            if now - datetime.fromisoformat(when) < timedelta(days=REMEMBER_DAYS):
                keep[url] = when
        except (TypeError, ValueError):
            continue
    return keep


# ───────────────────────── sources ─────────────────────────

def get_json(url: str, headers: dict | None = None):
    response = requests.get(url, headers={**UA, **(headers or {})}, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


def fetch_hn(now: datetime, min_points: int) -> list[dict]:
    """Hacker News stories of the last day with at least `min_points`, if the title
    looks like AI. Points and comments are how much people are talking about it."""
    since = int((now - timedelta(days=1)).timestamp())
    data = get_json("https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=100"
                    f"&numericFilters=created_at_i>{since},points>={min_points}")
    items = []
    for hit in data.get("hits") or []:
        title = nb.clean_text(hit.get("title") or "", 200)
        if not title or not hit.get("url") or not AI_WORDS.search(title) or BLOCKED.search(title):
            continue
        items.append({"source": "Hacker News", "title": title, "url": hit["url"],
                      "discussion": f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                      "signal": f"{hit.get('points', 0)} points, {hit.get('num_comments', 0)} comments on Hacker News",
                      "score": int(hit.get("points") or 0) + 2 * int(hit.get("num_comments") or 0),
                      "text": title})
    return items


# Re-packaged copies of a model (quantised, converted) are the same news as the model.
REPACK = re.compile(r"([-_.](gguf|fp8|fp16|bf16|awq|gptq|mlx|onnx|exl2|int[48]|[0-9]+bit|bnb.*|instruct|it))+$", re.I)


def base_model(model_id: str) -> str:
    """The model a Hugging Face repo is, without its owner or a re-packaging suffix:
    unsloth/Qwen4-35B-A3B-GGUF and Qwen/Qwen4-35B-A3B-FP8 are both Qwen4-35B-A3B."""
    return REPACK.sub("", model_id.split("/")[-1])


def dedupe_models(items: list[dict]) -> list[dict]:
    """One entry per base model, the most trending."""
    keep = {}
    for item in items:
        key = item.get("key") or item["url"]
        if key.casefold() not in keep or item["score"] > keep[key.casefold()]["score"]:
            keep[key.casefold()] = item
    return list(keep.values())


def fetch_hf(limit: int = 10) -> list[dict]:
    """The models trending on Hugging Face right now."""
    items = []
    for model in get_json(f"https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit={limit}"):
        model_id = str(model.get("id") or "")
        if not model_id or BLOCKED.search(model_id):
            continue
        task = model.get("pipeline_tag") or "unspecified task"
        items.append({"source": "Hugging Face", "title": f"{model_id} ({task})",
                      "url": f"https://huggingface.co/{model_id}",
                      "signal": f"trending on Hugging Face, {model.get('likes', 0)} likes",
                      "score": int(model.get("trendingScore") or 0), "key": base_model(model_id),
                      "text": f"Open model {model_id} on Hugging Face. Task: {task}. "
                              f"{model.get('likes', 0)} likes."})
    return items


def gather(now: datetime, cfg: dict) -> list[dict]:
    """Every source's candidates. One source failing leaves the others."""
    items = []
    for name, fetch in (("Hacker News", lambda: fetch_hn(now, int(cfg["hn_min_points"]))),
                        ("Hugging Face", fetch_hf)):
        try:
            found = fetch()
        except (requests.RequestException, ValueError, TypeError, AttributeError) as e:
            log.warning("%s skipped: %s", name, e)
            continue
        log.info("%s: %d candidates", name, len(found))
        items += found[:12]
    return items


# ───────────────────────── Reddit (through Monid's free tier) ─────────────────────────

MONID_API = "https://api.monid.ai/v1"
# Monid's free Reddit endpoint, run by its "Simple Free Tools" provider: up to 25 posts,
# 50 calls an hour and 200 a day shared with its other free social tools. Only endpoints
# under /free/ are ever called, so a wrong setting can never cost money.
MONID_PROVIDER = "sft"
MONID_ENDPOINT = "/free/reddit/subreddit-posts"
MONID_WAIT = 90        # seconds for all the subreddits together; Monid runs can take a while
MONID_POLL = 3
REDDIT_MAX_CANDIDATES = 12
# Links that aren't an article to write from: Reddit's own pages and media, images, videos, X.
NOT_ARTICLE = re.compile(r"(^|\.)(reddit\.com|redd\.it|imgur\.com|gfycat\.com|x\.com|twitter\.com|"
                         r"youtube\.com|youtu\.be)$", re.I)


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
        response = requests.get(f"{MONID_API}/runs/{urllib.parse.quote(str(run['runId']))}",
                                headers=monid_headers(key), timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        run = response.json()
    detail = json.dumps(run, ensure_ascii=False)[:1500]
    if run.get("status") != "COMPLETED":
        raise MonidError(f"Monid's run ended {run.get('status')}", detail=detail)
    code = (run.get("providerResponse") or {}).get("httpStatus")
    if isinstance(code, int) and not 200 <= code < 300:
        raise MonidError(f"Reddit's side answered {code}", detail=detail)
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


def reddit_items(posts: list[dict], subreddit: str, now: datetime, min_score: int) -> tuple[list[dict], list[dict]]:
    """A subreddit's posts of the last day with at least `min_score` upvotes: those linking
    to an article are candidates, the rest (text, images, videos) are talk."""
    items, talk = [], []
    for post in posts:
        title = nb.clean_text(str(post.get("title") or ""), 200)
        if not title or BLOCKED.search(title) or post.get("stickied") or post.get("over_18") or post.get("nsfw"):
            continue
        score = to_int(first_of(post, "likes", "score", "ups", "upvotes"))
        comments = to_int(first_of(post, "comments", "num_comments", "numComments"))
        age = age_hours(first_of(post, "postedAt", "created_utc", "createdUtc", "created_at", "createdAt",
                                 "created"), now)
        if score < min_score or (age is not None and age > 24):
            continue
        sub = str(first_of(post, "subreddit", "subreddit_name") or subreddit).removeprefix("r/")
        permalink = str(post.get("permalink") or "")
        discussion = (permalink if permalink.startswith("http")
                      else f"https://www.reddit.com{permalink}" if permalink.startswith("/") else "")
        url = str(first_of(post, "url_overridden_by_dest", "url", "link", "external_url") or "")
        host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.") if url.startswith("http") else ""
        signal = f"{compact(score)} upvotes, {compact(comments)} comments on r/{sub}"
        if host and not NOT_ARTICLE.search(host) and not post.get("is_self"):
            items.append({"source": "Reddit", "title": title, "url": url, "link_label": host,
                          "discussion": discussion, "discussion_label": f"r/{sub}", "signal": signal,
                          "score": score + 2 * comments, "text": title, "reddit": signal})
        else:
            talk.append({"subreddit": sub, "title": title, "score": score, "comments": comments,
                         "url": discussion or url})
    return items, talk


def load_reddit(now: datetime, cfg: dict) -> tuple[list[dict], list[dict]]:
    """The AI subreddits' link candidates and talk, or nothing without a Monid key. A
    failing subreddit leaves the others; Reddit failing leaves What's hot as it was."""
    key = os.environ.get("MONID_API_KEY", "").strip()
    if not cfg.get("reddit", True) or not key:
        return [], []
    deadline = time.monotonic() + MONID_WAIT
    items, talk = [], []
    for sub in cfg.get("reddit_subreddits") or []:
        if time.monotonic() > deadline:
            log.warning("Reddit: out of time before r/%s", sub)
            break
        try:
            output = monid_run(MONID_PROVIDER, MONID_ENDPOINT, reddit_input(sub), key, deadline)
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as e:
            log.warning("Reddit r/%s skipped: %s", sub, e)   # never Monid's answer: the logs are public
            if getattr(e, "stop", False):
                break
            continue
        found, said = reddit_items(reddit_posts(output), sub, now, int(cfg["reddit_min_score"]))
        items += found
        talk += said
    best = {}   # one entry per link, the most upvoted
    for item in items:
        key_ = normalize_url(item["url"])
        if key_ not in best or item["score"] > best[key_]["score"]:
            best[key_] = item
    items = sorted(best.values(), key=lambda item: -item["score"])[:REDDIT_MAX_CANDIDATES]
    talk = sorted({(p["subreddit"], p["title"]): p for p in talk}.values(), key=lambda post: -post["score"])
    log.info("Reddit: %d links, %d other posts", len(items), len(talk))
    return items, talk


def merge_reddit(items: list[dict], reddit: list[dict]) -> list[dict]:
    """A Reddit link that is already a candidate adds its upvotes to that one; the rest
    join as Reddit candidates."""
    by_url = {normalize_url(item["url"]): item for item in items}
    added = []
    for item in reddit:
        same = by_url.get(normalize_url(item["url"]))
        if same:
            same["signal"] += f" · {item['reddit']}"
            same["score"] += item["score"]
        else:
            added.append(item)
    return items + added


def apply_reddit_talk(items: list[dict], talk: list[dict]) -> list[dict]:
    """Marks the candidates whose model or repository a top Reddit post names. (Monid's free
    endpoint gives each post's Reddit page, not the article it links to, so this is how
    most of Reddit's attention reaches the candidates.)"""
    for item in items:
        name = (item.get("key") or "").casefold()
        if len(name) < 4:
            continue
        posts = [p for p in talk if name in p["title"].casefold()]
        if posts:
            subs = sorted({p["subreddit"] for p in posts})
            item["signal"] += f" · {len(posts)} top post{'s' if len(posts) > 1 else ''} on " + ", ".join(
                f"r/{s}" for s in subs)
            item["score"] += sum(p["score"] for p in posts)
    return items


def reddit_context(talk: list[dict]) -> str:
    """What the pick prompt is told about Reddit's text posts, or "" without any."""
    if not talk:
        return ""
    lines = [f"  - r/{p['subreddit']}: {p['title']} ({compact(p['score'])} upvotes, {compact(p['comments'])} comments)"
             for p in talk[:10]]
    return ("\nTOP POSTS IN AI SUBREDDITS TODAY (use them to judge what is hot,\n"
            "not as facts):\n" + "\n".join(lines) + "\n")


def reddit_check() -> int:
    """Tests the Monid key: what Monid lists for Reddit, the endpoint's inputs, and one
    real call. The key itself is never printed."""
    def out(text: str) -> None:
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))
        sys.stdout.flush()

    key = os.environ.get("MONID_API_KEY", "").strip()
    if not key:
        out("MONID_API_KEY is not set in this terminal.")
        return 1
    response = requests.post(f"{MONID_API}/discover", json={"query": "free reddit subreddit posts", "limit": 10},
                             headers=monid_headers(key), timeout=HTTP_TIMEOUT)
    out(f"discover: HTTP {response.status_code}")
    if response.status_code != 200:
        out(response.text[:500])
        return 1
    results = response.json().get("results") or []
    for result in results:
        out(f"  {result.get('provider')}  {result.get('endpoint')}  {json.dumps(result.get('price'))}")
    match = next((r for r in results if r.get("endpoint") == MONID_ENDPOINT), None)
    provider = str(match.get("provider")) if match else MONID_PROVIDER
    out(f"provider of {MONID_ENDPOINT}: {provider}" + ("" if match else " (not listed: trying the built-in one)"))
    response = requests.post(f"{MONID_API}/inspect", json={"provider": provider, "endpoint": MONID_ENDPOINT},
                             headers=monid_headers(key), timeout=HTTP_TIMEOUT)
    out(f"inspect: HTTP {response.status_code}")
    try:
        out(json.dumps(response.json(), indent=1, ensure_ascii=False)[:4000])
    except ValueError:
        out(response.text[:1000])
    cfg = settings(nb.load_config())
    sub = (cfg.get("reddit_subreddits") or ["LocalLLaMA"])[0]
    try:
        output = monid_run(provider, MONID_ENDPOINT, reddit_input(sub), key, time.monotonic() + MONID_WAIT)
    except (requests.RequestException, ValueError, TypeError, KeyError) as e:
        out(f"run r/{sub} with {json.dumps(reddit_input(sub))}: failed: {e}")
        if getattr(e, "detail", ""):
            out(e.detail)
        return 1
    posts = reddit_posts(output)
    out(f"run r/{sub}: {len(posts)} posts in the answer")
    out("answer starts: " + json.dumps(output, ensure_ascii=False)[:2500])
    if posts:
        out("fields of a post: " + ", ".join(sorted(posts[0])))
    items, talk = reddit_items(posts, sub, datetime.now(timezone.utc), int(cfg["reddit_min_score"]))
    out(f"after filtering: {len(items)} article links, {len(talk)} other posts")
    for item in items[:5]:
        out(f"  {item['title']} ({item['signal']})\n    {item['url']}")
    return 0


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


def x_text(signals: dict) -> str:
    """Everything the timeline and trends say, for spotting a model or topic in them."""
    parts = [link.get("snippet") or "" for link in signals.get("links") or []]
    parts += [post.get("snippet") or "" for post in signals.get("talk") or []]
    parts += [f"{trend.get('name') or ''} {trend.get('hook') or ''}" for trend in signals.get("trends") or []]
    return " ".join(parts).casefold()


def apply_x(items: list[dict], signals: dict) -> list[dict]:
    """Marks Hacker News and Hugging Face items that are also on your X timeline, and adds
    the other AI links shared there as X candidates."""
    links = {normalize_url(str(link.get("url") or "")): link for link in signals.get("links") or [] if link.get("url")}
    by_any = {normalize_url(str(also)): key for key, link in links.items() for also in link.get("also") or []}
    by_any.update({key: key for key in links})   # a post's other links find the same entry
    said = x_text(signals)
    used = set()
    for item in items:
        key = by_any.get(normalize_url(item["url"]))
        link = links.get(key) if key else None
        if link:
            used.add(key)
            who = f"{link['shares']} accounts" if int(link.get("shares") or 1) > 1 else "an account"
            item["signal"] += f" · shared by {who} on your X timeline"
            item["score"] += 200 * int(link.get("shares") or 1)
        elif item.get("key") and len(item["key"]) >= 4 and item["key"].casefold() in said:
            item["signal"] += " · talked about on your X timeline"
    added = []
    for key, link in links.items():
        text = str(link.get("snippet") or "")
        if key in used or BLOCKED.search(text + " " + link["url"]):
            continue
        shares, likes = int(link.get("shares") or 1), int(link.get("likes") or 0)
        handles = link.get("handles") or []
        who = f" by {shares} accounts" if shares > 1 else f" by @{handles[0]}" if handles else ""
        host = urllib.parse.urlsplit(link["url"]).netloc.removeprefix("www.")
        added.append({"source": "X", "title": nb.clean_text(text, 160) or link["url"], "url": link["url"],
                      "link_label": host or "link", "discussion": link.get("post") or "",
                      "discussion_label": "post on X",
                      "signal": f"shared{who} on your X timeline, {compact(likes)} likes",
                      "score": int(link.get("score") or likes), "text": text})
    added.sort(key=lambda item: -item["score"])
    return items + added[:X_MAX_CANDIDATES]


def x_context(signals: dict | None) -> str:
    """What the pick prompt is told about X, or "" without X data."""
    if not signals:
        return ""
    lines = []
    trends = [f"  - {t['name']}" + (f" ({t['posts']})" if t.get("posts") else "")
              + (f": {t['hook']}" if t.get("hook") else "") for t in (signals.get("trends") or [])[:12]]
    if trends:
        lines += ["Trending on X for this account (X's own summaries):", *trends]
    talk = [f"  - @{p.get('handle')}: {p.get('snippet')} ({compact(int(p.get('likes') or 0))} likes)"
            for p in (signals.get("talk") or [])[:8]]
    if talk:
        lines += ["Being discussed on its timeline without a link:", *talk]
    if not lines:
        return ""
    return ("\nON THE ACCOUNT'S OWN X TIMELINE TODAY (what the people it follows are talking about;\n"
            "use it to judge what is hot, not as facts):\n" + "\n".join(lines) + "\n")


def fresh(items: list[dict], covered: list[dict], sent: dict) -> list[dict]:
    """Leave out what was offered in the last week and what the news bot already sent:
    the same URL, or a model or repository named in a delivered story."""
    known_urls = {c.get("url") for c in covered} | set(sent)
    delivered = " ".join(" ".join([c.get("headline") or "", c.get("post") or "", c.get("url") or ""])
                         for c in covered).casefold()
    keep = []
    for item in items:
        if item["url"] in known_urls:
            continue
        if item.get("key") and len(item["key"]) >= 4 and item["key"].casefold() in delivered:
            continue
        keep.append(item)
    return keep


def interleave(items: list[dict]) -> list[dict]:
    """Each source's items by its own score, taken in turn: Hacker News points and
    Hugging Face's trending score are on different scales."""
    by_source = {}
    for item in sorted(items, key=lambda item: -item["score"]):
        by_source.setdefault(item["source"], []).append(item)
    queues = [by_source.pop("Hacker News", []), *by_source.values()]
    mixed = []
    while any(queues):
        mixed += [queue.pop(0) for queue in queues if queue]
    return mixed


# ───────────────────────── Gemini ─────────────────────────

def prompt_sources(x_used: bool, reddit_used: bool) -> str:
    return ", ".join(["Hacker News", "Hugging Face trending"]
                     + (["the top posts in AI subreddits"] if reddit_used else [])
                     + (["links shared on the account's own X timeline"] if x_used else []))


PICK_PROMPT = """You help an X account about AI news find what to post about today.

THE ACCOUNT
{profile}

Below is what tech people are discussing right now ({sources}),
with how much attention each has. Pick up to {topics} that
are worth a post from this account today:
- clearly about AI, and interesting to people who follow AI, not only to programmers;
- something people will have an opinion on, argue about or want to try;
- not already covered by the account. Already sent recently:
{covered}
- different from each other (not two items on the same thing).
Fewer picks are better than weak ones; none is fine.
{x_context}
CANDIDATES
{candidates}

Answer in JSON only:
{{"picks": [{{"n": 1, "topic": "a short label, max 8 words", "why": "one plain sentence on why people are talking about it"}}]}}
"""


def pick_topics(items: list[dict], covered: list[dict], cfg: dict, settings_: dict, api_key: str,
                x: dict | None = None, reddit_talk: list[dict] | None = None,
                reddit_used: bool = False) -> list[dict]:
    import article_details as ad   # imported late: it imports newsbot
    lines = [f"{n}. [{item['source']}] {item['title']} ({item['signal']})" for n, item in enumerate(items, 1)]
    recent = "\n".join(f"  - {c.get('headline')}" for c in covered[-25:] if c.get("headline")) or "  (nothing)"
    prompt = PICK_PROMPT.format(profile=(settings_.get("account_profile") or "An X account about AI news.").strip(),
                                topics=int(cfg["topics"]), covered=recent, candidates="\n".join(lines),
                                sources=prompt_sources(bool(x), reddit_used),
                                x_context=x_context(x) + reddit_context(reddit_talk or []))
    raw = ad.call_gemini(prompt, [], api_key, ad.gemini_models(settings_))
    picks, used = [], set()
    for entry in raw.get("picks") or []:
        if not isinstance(entry, dict) or type(entry.get("n")) is not int or not 1 <= entry["n"] <= len(items):
            continue
        if entry["n"] in used:
            continue
        used.add(entry["n"])
        picks.append({**items[entry["n"] - 1], "topic": nb.clean_text(str(entry.get("topic") or ""), 80),
                      "why": nb.clean_text(str(entry.get("why") or ""), 240)})
    return picks[:int(cfg["topics"])]


def write_posts(pick: dict, settings_: dict, api_key: str) -> dict | None:
    """Three takes written from the topic's page (a model's listing if its page can't be
    read), with every check the takes get. None if none came out."""
    import article_details as ad
    # A Hacker News or Reddit title or an X post alone can be a rumour, so its story is skipped if unreadable.
    summary = None if pick["source"] in ("Hacker News", "Reddit", "X") else {"title": pick["title"], "text": pick["text"]}
    try:
        pack = ad.build_pack(pick["url"], api_key, settings_, pick["source"], light=True, summary=summary)
    except Exception as e:   # one topic failing must not cost the others
        log.warning("no posts for %s: %s", pick["url"], e)
        return None
    return pack if pack.get("posts") else None


# ───────────────────────── Telegram ─────────────────────────

def topic_lines(n: int, pick: dict, pack: dict) -> list[str]:
    esc = html.escape
    lines = [f"<b>{n}. {esc(pick['topic'] or pick['title'])}</b>"]
    if pick.get("why"):
        lines.append(esc(pick["why"]))
    links = [f'<a href="{esc(pick["url"])}">{esc(pick.get("link_label") or pick["source"])}</a>']
    if pick.get("discussion"):
        links.append(f'<a href="{esc(pick["discussion"])}">{esc(pick.get("discussion_label") or "discussion")}</a>')
    lines.append(f"<i>{esc(pick['signal'])}</i> · " + " · ".join(links))
    if pack.get("summary_only"):
        lines.append("⚠️ The page could not be read: posts written from its listing only. Check before posting.")
    for letter, post in zip("ABC", pack["posts"]):
        note = f"; {nb.copied_note(post['copied'])}" if post.get("copied") else ""
        lines.append(f"{letter}. {nb.copyable(post['text'])} <i>({nb.x_len(post['text'])}/280{note})</i>")
    if pack.get("check"):
        lines.append(f"🔎 <b>Check:</b> {esc(pack['check'])}")
    return lines


def post_row(n: int, texts: list[str]) -> list[dict]:
    """A topic's Post on X buttons (x_poster.py builds the same row again after posting)."""
    return [{"text": f"✅ Post {n}{letter} on X", "url": nb.intent_url(text)} for letter, text in zip("ABC", texts)]


def x_key(url: str, now: datetime) -> str:
    """The X poster's key for one topic's posts. The day is part of it, so a topic that is
    still hot tomorrow can be queued again; "trend:" keeps it apart from other drafts' keys."""
    day = now.astimezone(nb.IST).date().isoformat()
    return hashlib.sha1(f"trend:{day}:{nb.normalize_url(url)}".encode()).hexdigest()[:16]


def x_draft(n: int, pick: dict, pack: dict, group: list[str], now: datetime) -> dict:
    """What the X poster needs to post one of a topic's posts on its own (x_poster.py).
    `group` is every topic key in the message, in order, so the poster can rebuild all
    of the message's buttons when it changes this topic's row."""
    return {"headline": pick.get("topic") or pick["title"], "url": pick["url"], "post": "", "kind": "trending",
            "n": n, "group": group, "takes": [post["text"] for post in pack["posts"]][:3], "lead": "take",
            "photo": "", "ts": now.isoformat()}


def message(topics: list[tuple[dict, dict]], now: datetime, x_used: bool = False,
            note: str = "", reddit_used: bool = False,
            keys: list[str] | None = None) -> tuple[str, list[list[dict]]]:
    """The message, dropping topics from the end until it fits Telegram's limit. With
    `keys` (X posting is on), each topic's Post row has a row of Queue buttons above it."""
    names = "Hacker News, Hugging Face and Reddit" if reddit_used else "Hacker News and Hugging Face"
    sources = (f"From your X timeline and X's trends, {names}." if x_used
               else f"From {names} (not X's own trends).")
    head = ["🔥 <b>What tech people are discussing</b> · " + now.astimezone(nb.IST).strftime("%d %b"),
            f"<i>{sources} Tap a post to copy it; read the link before posting.</i>"]
    if note:
        head.append(html.escape(note))
    for count in range(len(topics), 0, -1):
        lines = list(head)
        for n, (pick, pack) in enumerate(topics[:count], 1):
            lines += ["", *topic_lines(n, pick, pack)]
        text = "\n".join(lines)
        if len(text) <= nb.TELEGRAM_TEXT_LIMIT:
            buttons = []
            for n, (pick, pack) in enumerate(topics[:count], 1):
                texts = [post["text"] for post in pack["posts"]][:3]
                if keys:
                    buttons.append(nb.queue_row(keys[n - 1], "ABC"[:len(texts)]))
                buttons.append(post_row(n, texts))
            return text, buttons
    raise TrendingError("even one topic is too long for a Telegram message")


def warn(token: str, chat_id: str, note: str) -> None:
    """A problem with the X reader still reaches you on a day with no message."""
    if not note.startswith("⚠️"):
        return
    try:
        nb.send_telegram(token, chat_id, "🔥 <b>What's hot</b>: " + html.escape(note), [])
    except (nb.TelegramError, requests.RequestException) as e:
        log.warning("X reader warning not sent: %s", e)


# ───────────────────────── main ─────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--due", action="store_true", help="exit 0 if the message is due now, else 1")
    ap.add_argument("--force", action="store_true", help="send one now")
    ap.add_argument("--print", dest="print_only", action="store_true", help="list candidates; no Gemini, no Telegram")
    ap.add_argument("--reddit-check", action="store_true", help="test the Monid key and its Reddit endpoint")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.reddit_check:
        return reddit_check()

    config = nb.load_config()
    cfg, settings_ = settings(config), config.get("settings") or {}
    now = datetime.now(timezone.utc)
    marker = load_marker()
    if args.due:
        return 0 if time_has_come(cfg, marker, now) else 1
    if not (args.force or args.print_only or time_has_come(cfg, marker, now)):
        log.info("what's hot not due")
        return 0

    state = nb.load_state(nb.STATE_PATH)
    covered = state.get("covered") or []
    sent = recent_sent(marker, now)
    x, x_note = load_x(now, cfg)
    found = gather(now, cfg)
    reddit, reddit_talk = load_reddit(now, cfg)
    reddit_used = bool(reddit or reddit_talk)
    found = apply_reddit_talk(merge_reddit(found, reddit), reddit_talk)
    if x:   # counts only: the run logs of a public repo are public
        found = apply_x(found, x)
        log.info("X: %d links, %d trends, read %.1f hours ago", len(x.get("links") or []), len(x.get("trends") or []),
                 (now - datetime.fromisoformat(x["at"])).total_seconds() / 3600)
    elif x_note:
        log.warning("X data not used (the reason is in the Telegram message)")
    items = interleave(fresh(dedupe_models(found), covered, sent))
    if args.print_only:
        if x_note:
            sys.stdout.buffer.write(f"{x_note}\n".encode("utf-8"))
        for item in items:
            sys.stdout.buffer.write(f"[{item['source']}] {item['title']} ({item['signal']})\n  {item['url']}\n"
                                    .encode("utf-8"))
        return 0

    today = now.astimezone(nb.IST).date().isoformat()
    tries = int(marker.get("tries") or 0) + 1 if marker.get("date") == today else 1
    marker = {"date": today, "tries": tries, "done": False, "sent": sent}
    save_marker(marker)   # count the try first, so a crash can't make every run retry
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not (token and chat_id and api_key):
        log.error("TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID and GEMINI_API_KEY are needed")
        return 1
    if not items:
        log.info("nothing new to offer today")
        warn(token, chat_id, x_note)
        save_marker({**marker, "done": True})
        return 0
    try:
        picks = pick_topics(items[:30], covered, cfg, settings_, api_key, x, reddit_talk, reddit_used)
    except Exception as e:   # Gemini busy or broken: a later run today may try again
        log.error("could not pick topics: %s", e)
        return 1
    topics = [(pick, pack) for pick in picks if (pack := write_posts(pick, settings_, api_key))]
    if not topics:
        log.info("no topic worth a post today (%d picked)", len(picks))
        if not picks:
            warn(token, chat_id, x_note)
        save_marker({**marker, "done": not picks})
        return 0
    x_posting = bool((config.get("x_posting") or {}).get("enabled"))
    keys = [x_key(pick["url"], now) for pick, _ in topics] if x_posting else None
    try:
        text, buttons = message(topics, now, x_used=bool(x), note=x_note, reddit_used=reddit_used, keys=keys)
        nb.send_telegram(token, chat_id, text, buttons)
    except (TrendingError, nb.TelegramError, requests.RequestException) as e:
        log.error("what's hot not sent: %s", e)
        return 1
    sent.update({pick["url"]: now.isoformat() for pick, _ in topics})
    save_marker({**marker, "done": True, "sent": sent})
    log.info("what's hot sent: %d topics", len(topics))
    if keys:   # the X poster looks a topic's posts up here when its Queue button is pressed
        try:   # after the marker: Queue buttons that find nothing must never send the message twice
            shown = [key for key in keys if any(button.get("callback_data", "").startswith(f"xa:{key}:")
                                                for row in buttons for button in row)]
            drafts = state.setdefault("x_drafts", {})
            for n, ((pick, pack), key) in enumerate(zip(topics, keys), 1):
                if key in shown:
                    drafts[key] = x_draft(n, pick, pack, shown, now)
            nb.save_state(state, now, nb.STATE_PATH)
        except Exception as e:
            log.warning("What's hot drafts not saved for the X poster: %s", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
