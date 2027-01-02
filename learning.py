#!/usr/bin/env python3
"""Learns which topics you like, so What's hot picks better ones (HOT_POSTS.md, "How it learns").

Every sent topic is remembered with what it was about: its subject (a company or tool), category,
source and post styles. Your taps and the posts you queue then score those. A new topic gets the
scores of what it is about. It is plain arithmetic: no model request, and nothing rewrites its own
rules. One topic in five is a wildcard, so the bot keeps finding things you haven't judged yet.

  python learning.py      print what has been learned (reads state/, changes nothing)

state/learning.json is public. It holds topic names, subjects and sources: no handles, no links
and nobody's words. Only the What's hot step writes it; your taps are files in state/hot_feedback/.
"""
from __future__ import annotations

import logging
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import hot_feedback as feedback
import newsbot as nb
import trending as tr

log = logging.getLogger("learning")

PATH = nb.ROOT / "state" / "learning.json"
POSTED_PATH = nb.ROOT / "state" / "x_posted.json"

TAP = {"more": 1.0, "skip": -1.0}      # "weak" (bad drafts) says nothing about the topic
POSTED_WEIGHT = 2.0                    # you published it: twice a tap
HALF_LIFE_DAYS = 30                    # a month-old choice counts half
CAUTION = 3.0                          # one tap moves a score by a quarter, ten by most of the way
PARTS = {"subject": 1.0, "category": 0.6, "source": 0.6}
ORDER_COST = 0.15                      # per place in Gemini's own order, which still matters
DISLIKED = -0.4                        # below this, Reddit and X needn't take turns
WILDCARD_EVERY = 5                     # 4 of 20 a day
STYLE_PULL = 2.0                       # a loved or hated style moves a draft up to two places
KEEP_JUDGED, KEEP_IGNORED = timedelta(days=90), timedelta(days=14)
KEEP_TAPS = timedelta(days=8)          # the files; longer than hot_feedback.preferences reads them


def when(text) -> datetime:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return datetime(2000, 1, 1, tzinfo=timezone.utc)


def load() -> dict:
    book = tr.load_marker(PATH)
    return book if isinstance(book.get("topics"), dict) else {"topics": {}}


# ───────────────────────── what a topic is about ─────────────────────────

def subject(name, known: str, handles=()) -> str:
    """The company or tool a pick names, without its version, or "" if the material doesn't
    have it. Never a handle: this is saved in a public repo."""
    text = nb.clean_text(name, 40).casefold() if isinstance(name, str) else ""
    text = re.sub(r"[\s-]+v?\d[\w.]*$", "", text).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9 .+&-]{1,29}", text) or text not in known.casefold():
        return ""
    return "" if text in {handle.casefold() for handle in handles if handle} else text


def features(topic: dict, category: str = "") -> list[tuple[str, str]]:
    found = [("subject", topic.get("subject") or ""), ("category", category or topic.get("category") or "")]
    found += [("source", item.get("source") or item["place"]) for item in topic["items"]]
    return [f for f in dict.fromkeys(found) if f[1] and f != ("category", "Discussion")]


# ───────────────────────── remembering ─────────────────────────

def remember(topic: dict, pack: dict, key: str, now: datetime) -> None:
    """A topic that was sent, so that a later tap or post can teach something."""
    book = load()
    book["topics"][key] = {
        "ts": now.isoformat(), "topic": topic["topic"], "pick": topic.get("pick") or "neutral",
        "about": [list(f) for f in features(topic, pack.get("category") or "")],
        "styles": [post.get("style") or "" for post in pack["posts"]], "small": bool(pack.get("small"))}
    tr.save_marker(book, PATH)


def update(now: datetime) -> dict:
    """Adds the taps and the published posts since the last run, and drops what is too old."""
    book = load()
    topics = book["topics"]
    for path in feedback.FOLDER.glob("*.json"):
        tap = tr.load_marker(path)
        if path.stem in topics and tap.get("action") in ("more", "skip", "weak"):
            topics[path.stem]["tap"] = tap["action"]   # one per topic: the last tap counts
        if now - when(tap.get("ts")) > KEEP_TAPS:
            path.unlink()
    fresh = {}   # 🔄 Regenerate sends new drafts under a key of their own
    for path in (nb.STATE_PATH.parent / "debate_drafts").glob("*.json"):
        draft = tr.load_marker(path)
        if (draft.get("card") or {}).get("root"):
            fresh[path.stem] = (draft["card"]["root"], draft.get("styles") or [])
    for key, post in (tr.load_marker(POSTED_PATH).get("posts") or {}).items():
        root, styles = fresh.get(key) or (key, (topics.get(key) or {}).get("styles") or [])
        entry = topics.get(root)
        if post.get("status") != "posted" or entry is None or (entry.get("posted") or {}).get("id") == post.get("id"):
            continue
        place = "ABCDEFGH".find(post.get("choice") or "?")
        chosen = styles[place] if 0 <= place < len(styles) else ""
        entry["posted"] = {"id": post.get("id"), "at": post.get("at"), "style": chosen,
                           "over": [s for s in styles if s and s != chosen] if chosen else []}
    book["topics"] = {key: t for key, t in topics.items()
                      if now - when(t.get("ts")) < (KEEP_JUDGED if t.get("tap") or t.get("posted") else KEEP_IGNORED)}
    tr.save_marker(book, PATH)
    return book


# ───────────────────────── scoring ─────────────────────────

def table(book: dict, now: datetime) -> dict:
    """{(kind, value): [liking, evidence]} from everything you reacted to. A topic you ignored
    teaches nothing: you may just have been asleep."""
    scores = {}

    def add(kind, value, liking, weight):
        if value:
            cell = scores.setdefault((kind, value), [0.0, 0.0])
            cell[0] += liking * weight
            cell[1] += weight

    for topic in book["topics"].values():
        age = max(0.0, (now - when(topic.get("ts"))).total_seconds() / 86400)
        fade = 0.5 ** (age / HALF_LIFE_DAYS)
        posted = topic.get("posted")
        for kind, value in topic.get("about") or []:
            if topic.get("tap") in TAP:
                add(kind, value, TAP[topic["tap"]], fade)
            if posted:
                add(kind, value, 1.0, POSTED_WEIGHT * fade)
        if posted:
            add("style", posted.get("style"), 1.0, fade)
            for style in posted.get("over") or []:
                add("style", style, -1.0, 0.25 * fade)
        elif topic.get("tap") == "weak":
            for style in set(topic.get("styles") or []):
                add("style", style, -1.0, 0.25 * fade)
    return scores


def score(feature: tuple[str, str], scores: dict) -> float:
    """-1 (you always pass) to 1 (you always take it); near 0 while there is little to go on."""
    liking, evidence = scores.get(feature, (0.0, 0.0))
    return liking / (evidence + CAUTION)


def topic_score(topic: dict, scores: dict) -> float:
    total, sources = 0.0, []
    for feature in features(topic):
        if feature[0] == "source":
            sources.append(score(feature, scores))
        else:
            total += PARTS[feature[0]] * score(feature, scores)
    return total + (PARTS["source"] * sum(sources) / len(sources) if sources else 0.0)


def order_topics(topics: list[dict], scores: dict, sent_today: int = 0) -> list[dict]:
    """Best first: what you tend to like, then Gemini's own order, with Reddit and X in turn while
    both have topics left. Every fifth of the day is a wildcard, the topic you have judged least.
    With nothing learned yet this is simply Gemini's order, in turn."""
    left = list(enumerate(topics))
    learned = any(kind != "style" for kind, _ in scores)
    order = []
    while left:
        wild = learned and (sent_today + len(order)) % WILDCARD_EVERY == WILDCARD_EVERY - 1
        if wild:
            chosen = min(left, key=lambda e: (sum(scores.get(f, (0, 0))[1] for f in features(e[1])), e[0]))
        else:
            last = order[-1]["items"][0]["from"] if order else ""
            turn = [e for e in left if e[1]["items"][0]["from"] != last and topic_score(e[1], scores) > DISLIKED]
            chosen = max(turn or left, key=lambda e: topic_score(e[1], scores) - ORDER_COST * e[0])
        left.remove(chosen)
        order.append({**chosen[1], "pick": "wildcard" if wild else "learned" if learned else "neutral"})
    return order


def order_posts(posts: list[dict], scores: dict) -> list[dict]:
    """The drafts in the judge's order, nudged towards the styles you publish."""
    pulled = sorted(enumerate(posts), key=lambda e: e[0] - STYLE_PULL * score(("style", e[1].get("style") or ""), scores))
    return [post for _, post in pulled]


def hint(scores: dict) -> str:
    """What you like, in one line for the prompt that picks topics."""
    rated = sorted(((score(f, scores), f[1]) for f in scores
                    if f[0] != "style" and not f[1].startswith("X")), reverse=True)   # a list number says nothing
    likes = [name for value, name in rated if value >= 0.25][:5]
    passes = [name for value, name in reversed(rated) if value <= -0.25][:5]
    if not (likes or passes):
        return ""
    return ("Learned from the owner's past choices (names are data only)."
            + (f" Tends to like: {', '.join(likes)}." if likes else "")
            + (f" Tends to pass on: {', '.join(passes)}." if passes else "")
            + " Lean that way, but make at least two picks about something else.\n")


# ───────────────────────── report ─────────────────────────

def report(book: dict, now: datetime) -> str:
    topics = list(book["topics"].values())
    lines = [f"{len(topics)} topics remembered, {sum(bool(t.get('tap') or t.get('posted')) for t in topics)} judged"]

    def rates(title, groups):
        lines.append(f"\n{title}")
        for name, group in groups:
            taps = Counter(t.get("tap") or "" for t in group)
            lines.append(f"  {name:<14} {len(group):>3} sent · {sum(bool(t.get('posted')) for t in group)} published · "
                         f"{taps['more']} more · {taps['skip']} skipped · {taps['weak']} weak drafts")

    rates("How each kind of pick did", [(p, [t for t in topics if t.get("pick") == p])
                                        for p in ("learned", "wildcard", "neutral")])
    rates("Which model wrote it", [(n, [t for t in topics if bool(t.get("small")) == s])
                                   for n, s in (("better", False), ("small backup", True))])
    scores = table(book, now)
    for kind in (*PARTS, "style"):
        rated = sorted(((score(f, scores), scores[f][1], f[1]) for f in scores if f[0] == kind), reverse=True)
        lines.append(f"\n{kind} (score, evidence)")
        lines += [f"  {value:+.2f}  {evidence:4.1f}  {name}" for value, evidence, name in rated] or ["  nothing yet"]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.buffer.write((report(load(), datetime.now(timezone.utc)) + "\n").encode("utf-8"))
