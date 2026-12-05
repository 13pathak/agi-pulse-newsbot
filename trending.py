#!/usr/bin/env python3
"""What's hot: once a day, the AI topics tech people are discussing, with posts to write.

The sources are free and need no key: Hacker News (most-discussed stories of the last
day) and Hugging Face (trending models). GitHub's new-repo search was tried and left
out: its top results were mostly star-farmed repos. These are not X trends: X's own data needs its paid API. But AI talk on X mostly follows
these places, so a topic hot here is usually being discussed there too.

Gemini picks the topics worth a post for this account, skipping what the news bot
already sent. Each topic's posts are then written from its full page, like the takes
(article_details.build_pack): the same number check, copied-wording check and voice.
Nothing is posted automatically. See TRENDING.md.

  python trending.py --due      exit 0 if the message is due now (used by the workflow)
  python trending.py            send it if due, then remember the day
  python trending.py --force    send one now (topics sent are still remembered)
  python trending.py --print    list today's candidates; no Gemini, no Telegram
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import newsbot as nb

log = logging.getLogger("trending")

ROOT = Path(__file__).resolve().parent
MARKER_PATH = ROOT / "state" / "trending.json"   # {"date", "tries", "done", "sent": {url: iso time}}
DEFAULTS = {"enabled": True, "at_ist": "18:00", "topics": 3, "hn_min_points": 60}
MAX_TRIES = 2          # runs per IST day that may try (and spend Gemini requests)
REMEMBER_DAYS = 7      # a topic sent is not offered again for this long
HTTP_TIMEOUT = 20
UA = {"User-Agent": "agi-pulse-newsbot (trending)"}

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

PICK_PROMPT = """You help an X account about AI news find what to post about today.

THE ACCOUNT
{profile}

Below is what tech people are discussing right now (Hacker News, Hugging Face trending),
with how much attention each has. Pick up to {topics} that
are worth a post from this account today:
- clearly about AI, and interesting to people who follow AI, not only to programmers;
- something people will have an opinion on, argue about or want to try;
- not already covered by the account. Already sent recently:
{covered}
- different from each other (not two items on the same thing).
Fewer picks are better than weak ones; none is fine.

CANDIDATES
{candidates}

Answer in JSON only:
{{"picks": [{{"n": 1, "topic": "a short label, max 8 words", "why": "one plain sentence on why people are talking about it"}}]}}
"""


def pick_topics(items: list[dict], covered: list[dict], cfg: dict, settings_: dict, api_key: str) -> list[dict]:
    import article_details as ad   # imported late: it imports newsbot
    lines = [f"{n}. [{item['source']}] {item['title']} ({item['signal']})" for n, item in enumerate(items, 1)]
    recent = "\n".join(f"  - {c.get('headline')}" for c in covered[-25:] if c.get("headline")) or "  (nothing)"
    prompt = PICK_PROMPT.format(profile=(settings_.get("account_profile") or "An X account about AI news.").strip(),
                                topics=int(cfg["topics"]), covered=recent, candidates="\n".join(lines))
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
    # A Hacker News title alone can be a rumour, so its story is skipped if unreadable.
    summary = None if pick["source"] == "Hacker News" else {"title": pick["title"], "text": pick["text"]}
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
    links = [f'<a href="{esc(pick["url"])}">{esc(pick["source"])}</a>']
    if pick.get("discussion"):
        links.append(f'<a href="{esc(pick["discussion"])}">discussion</a>')
    lines.append(f"<i>{esc(pick['signal'])}</i> · " + " · ".join(links))
    if pack.get("summary_only"):
        lines.append("⚠️ The page could not be read: posts written from its listing only. Check before posting.")
    for letter, post in zip("ABC", pack["posts"]):
        note = f"; {nb.copied_note(post['copied'])}" if post.get("copied") else ""
        lines.append(f"{letter}. {nb.copyable(post['text'])} <i>({nb.x_len(post['text'])}/280{note})</i>")
    if pack.get("check"):
        lines.append(f"🔎 <b>Check:</b> {esc(pack['check'])}")
    return lines


def message(topics: list[tuple[dict, dict]], now: datetime) -> tuple[str, list[list[dict]]]:
    """The message, dropping topics from the end until it fits Telegram's limit."""
    head = ["🔥 <b>What tech people are discussing</b> · " + now.astimezone(nb.IST).strftime("%d %b"),
            "<i>From Hacker News and Hugging Face (not X's own trends). "
            "Tap a post to copy it; read the link before posting.</i>"]
    for count in range(len(topics), 0, -1):
        lines = list(head)
        for n, (pick, pack) in enumerate(topics[:count], 1):
            lines += ["", *topic_lines(n, pick, pack)]
        text = "\n".join(lines)
        if len(text) <= nb.TELEGRAM_TEXT_LIMIT:
            buttons = [[{"text": f"✅ Post {n}{letter} on X", "url": nb.intent_url(post["text"])}
                        for letter, post in zip("ABC", pack["posts"])]
                       for n, (pick, pack) in enumerate(topics[:count], 1)]
            return text, buttons
    raise TrendingError("even one topic is too long for a Telegram message")


# ───────────────────────── main ─────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--due", action="store_true", help="exit 0 if the message is due now, else 1")
    ap.add_argument("--force", action="store_true", help="send one now")
    ap.add_argument("--print", dest="print_only", action="store_true", help="list candidates; no Gemini, no Telegram")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    config = nb.load_config()
    cfg, settings_ = settings(config), config.get("settings") or {}
    now = datetime.now(timezone.utc)
    marker = load_marker()
    if args.due:
        return 0 if time_has_come(cfg, marker, now) else 1
    if not (args.force or args.print_only or time_has_come(cfg, marker, now)):
        log.info("what's hot not due")
        return 0

    covered = nb.load_state(nb.STATE_PATH).get("covered") or []
    sent = recent_sent(marker, now)
    items = interleave(fresh(dedupe_models(gather(now, cfg)), covered, sent))
    if args.print_only:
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
        save_marker({**marker, "done": True})
        return 0
    try:
        picks = pick_topics(items[:30], covered, cfg, settings_, api_key)
    except Exception as e:   # Gemini busy or broken: a later run today may try again
        log.error("could not pick topics: %s", e)
        return 1
    topics = [(pick, pack) for pick in picks if (pack := write_posts(pick, settings_, api_key))]
    if not topics:
        log.info("no topic worth a post today (%d picked)", len(picks))
        save_marker({**marker, "done": not picks})
        return 0
    try:
        text, buttons = message(topics, now)
        nb.send_telegram(token, chat_id, text, buttons)
    except (TrendingError, nb.TelegramError, requests.RequestException) as e:
        log.error("what's hot not sent: %s", e)
        return 1
    sent.update({pick["url"]: now.isoformat() for pick, _ in topics})
    save_marker({**marker, "done": True, "sent": sent})
    log.info("what's hot sent: %d topics", len(topics))
    return 0


if __name__ == "__main__":
    sys.exit(main())
