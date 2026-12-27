#!/usr/bin/env python3
"""Arena leaderboards: a news story when a model takes first place for the first time.

Arena (arena.ai) ranks AI models by people's votes and publishes every leaderboard as a
free dataset on Hugging Face (CC BY 4.0), so nothing is scraped. This runs as a step just
before the news bot. It asks Hugging Face whether the dataset changed since the last look
(one request) and, if so, reads the top of each board in config.yaml.

A story is made only when a model leads a board it has never led before. The same model
under a new name or at another effort level, and an old leader coming back, are not news:
those were most of the changes in 2026. One model taking several boards is one story.

The story joins the news bot's queue, which adds the takes, checks, buttons and safe
sending. This file never talks to Telegram and writes the news post without Gemini.
See ARENA.md.

  python arena_watch.py            queue a story for each new leader, then remember it
  python arena_watch.py --print    show every board's leader and any story; save nothing
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import newsbot as nb

log = logging.getLogger("arena_watch")

ROOT = Path(__file__).resolve().parent
MARKER_PATH = ROOT / "state" / "arena.json"   # {"boards": {board: {"leader", "date", "revision"}}, "held_since"}
DATASET = "lmarena-ai/leaderboard-dataset"
INFO_URL = f"https://huggingface.co/api/datasets/{DATASET}"
FILTER_URL = "https://datasets-server.huggingface.co/filter"
PAGE_URL = "https://arena.ai/leaderboard"
UA = {"User-Agent": "agi-pulse-newsbot (arena)"}
DEFAULTS = {"enabled": False, "boards": {"text_style_control": 8, "webdev": 8}}

HTTP_TIMEOUT = 30
RETRY_WAITS = (5, 15)    # Hugging Face answers 503 while it loads a board nobody asked for lately
RUN_BUDGET = 100         # seconds of reading per run; boards not reached wait for the next run
PAGE_SIZE = 100          # the endpoint's maximum
HOLD_HOURS = 2           # a story waits this long for boards that could not be read, which it may include

# What each board is called in a post. A board not listed here uses its own name.
LABELS = {"text": "text", "text_style_control": "text", "webdev": "code", "vision": "vision",
          "vision_style_control": "vision", "text_to_image": "text-to-image", "image_edit": "image editing",
          "text_to_video": "text-to-video", "image_to_video": "image-to-video", "video_edit": "video editing",
          "search": "search", "document": "document", "agent": "agent"}
# Arena writes companies in lower case; any not listed here is capitalised.
COMPANIES = {"openai": "OpenAI", "xai": "xAI", "bytedance": "ByteDance", "minimax": "MiniMax", "nvidia": "NVIDIA",
             "deepseek": "DeepSeek", "moonshot": "Moonshot AI", "zai": "Z.ai", "microsoft-ai": "Microsoft",
             "bfl": "Black Forest Labs", "luma-ai": "Luma AI", "hidream": "HiDream", "thinky": "Thinking Machines"}
# Arena's older names end in the model's settings: claude-opus-4-6-thinking, veo-3.1-audio-1080p.
OLD_SETTING = re.compile(r"[-_ ](thinking|xhigh|high|medium|low|minimal|max|audio|preview|\d+k|\d{3,4}p|\d{4}|20\d{6})$")


class ArenaError(Exception):
    """A board that could not be read this time; the next run tries again."""


# ───────────────────────── settings & state ─────────────────────────

def settings(config: dict) -> dict:
    return {**DEFAULTS, **(config.get("arena") or {})}


def load_marker(path: Path | None = None) -> dict:
    try:
        marker = json.loads((path or MARKER_PATH).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        marker = {}
    marker = marker if isinstance(marker, dict) else {}
    marker.setdefault("boards", {})
    return marker


def save_marker(marker: dict, path: Path | None = None) -> None:
    path = path or MARKER_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


# ───────────────────────── Hugging Face ─────────────────────────

def current_revision() -> str:
    response = requests.get(INFO_URL, headers=UA, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return str(response.json()["sha"])


def query(board: str, split: str, where: str, order: str, deadline: float, length: int,
          offset: int = 0) -> tuple[list[dict], int, str]:
    """Rows of one board's overall ranking, how many match in all, and the dataset version
    they come from (Hugging Face can be some minutes behind the dataset itself)."""
    params = {"dataset": DATASET, "config": board, "split": split, "orderby": order,
              "where": f"\"category\"='overall' AND {where}", "offset": offset, "length": length}
    for wait in (*RETRY_WAITS, None):
        if time.monotonic() > deadline:
            raise ArenaError("no time left in this run")
        response = requests.get(FILTER_URL, params=params, headers=UA, timeout=HTTP_TIMEOUT)
        if response.status_code < 500 or wait is None:
            break
        time.sleep(wait)
    response.raise_for_status()
    data = response.json()
    return [entry["row"] for entry in data["rows"]], int(data["num_rows_total"]), response.headers.get("X-Revision", "")


def past_leaders(board: str, until: str, deadline: float) -> list[dict]:
    """Every published first place up to and including the day `until`, oldest first."""
    rows, total = [], 1
    while len(rows) < total:
        page, total, _ = query(board, "full", f"\"rank\"=1 AND \"leaderboard_publish_date\"<='{until}'",
                               '"leaderboard_publish_date"', deadline, PAGE_SIZE, len(rows))
        if not page:
            break
        rows += page
    return rows


# ───────────────────────── who is new at the top ─────────────────────────

def names(model: str) -> set[str]:
    """The ways a model may be written, without its settings: "Gemini 4 Argon (High)" and
    "gemini-4-argon-high" are the same model, so their names overlap."""
    base = re.sub(r"[(\[][^)\]]*[)\]]", " ", model).strip()
    found = {re.sub(r"[^a-z0-9]", "", base.lower())}
    if base == base.lower():
        while (shorter := OLD_SETTING.sub("", base)) != base:
            base = shorter
            found.add(re.sub(r"[^a-z0-9]", "", base))
    return found - {""}


def same_model(a: str, b: str) -> bool:
    return bool(names(a) & names(b))


def look(board: str, known: dict | None, deadline: float) -> dict:
    """One board's leader as {"record", "top", "event"}; "event" only for a model's first
    time at the top. A board seen for the first time is only remembered."""
    top, _, revision = query(board, "latest", '"rank"<=3', '"rank"', deadline, length=10)
    if not top:
        raise ArenaError("no overall ranking")
    leader, day = top[0]["model_name"], top[0]["leaderboard_publish_date"]
    result = {"record": {"leader": leader, "date": day, "revision": revision}, "top": top, "event": None}
    if not known or same_model(leader, known["leader"]):
        return result
    past = past_leaders(board, known["date"], deadline)
    if any(same_model(leader, row["model_name"]) for row in past):
        log.info("%s: %s is back in first place (not news)", board, leader)
        return result
    previous, since = past[-1] if past else None, ""
    for row in reversed(past):   # how long the last leader had held first place
        if not same_model(row["model_name"], previous["model_name"]):
            break
        since = row["leaderboard_publish_date"]
    result["event"] = {"board": board, "top": top, "date": day, "previous": previous, "since": since}
    return result


# ───────────────────────── the story ─────────────────────────

def label(board: str) -> str:
    return LABELS.get(board, board.replace("_", " "))


def company(row: dict) -> str:
    raw = str(row.get("organization") or "").strip()
    return COMPANIES.get(raw.lower(), raw.title() if raw == raw.lower() else raw)


def owned(row: dict) -> str:
    """OpenAI's GPT-6.3 Astra (Max), or just the model if its name starts with the company."""
    maker, model = company(row), row["model_name"]
    return model if not maker or model.lower().startswith(maker.lower()) else f"{maker}'s {model}"


def count(n: int) -> str:
    return dict(enumerate("two three four five six seven eight nine".split(), 2)).get(n, str(n))


def join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def day_text(day: str) -> str:
    date = datetime.strptime(day, "%Y-%m-%d")
    return f"{date.day} {date:%B %Y}"


def lead(top: list[dict]) -> tuple[int | None, bool]:
    """The points between first and second (None on the agent board, whose scores are not
    points), and whether their score ranges overlap, which makes the order uncertain."""
    first, second = top[0], top[1]
    if first.get("rating") is None or second.get("rating") is None:
        return None, first["score_ci_lower"] <= second["score_ci_upper"]
    return round(first["rating"] - second["rating"]), first["rating_lower"] <= second["rating_upper"]


def write_post(events: list[dict]) -> str:
    """The news post: who leads what, by how much, and whether that is certain."""
    main = events[0]
    top, boards = main["top"], [label(event["board"]) for event in events]
    if len(events) == 1:
        method = ("scores AI models on real agent sessions" if main["board"] == "agent"
                  else "scores AI models by people's votes")
        post = f"{owned(top[0])} now ranks first on Arena's {boards[0]} leaderboard, which {method}."
        subject = "It"
    else:
        post = f"{owned(top[0])} now ranks first on {count(len(boards))} Arena leaderboards: {join(boards)}."
        subject = f"On {boards[0]}, it"
    extra = []
    previous = main["previous"]
    if len(top) > 1:
        points, overlap = lead(top)
        replaced = bool(previous) and same_model(previous["model_name"], top[1]["model_name"])
        gap = ("just ahead of" if points is None and overlap else "ahead of" if points is None
               else "less than a point ahead of" if points < 1
               else f"{points:,} point{'s' if points > 1 else ''} ahead of")
        extra.append(f"{subject} is {gap} {owned(top[1])}" + (", the previous leader." if replaced else "."))
        if overlap:
            extra.append("Their score ranges overlap, so the order could still change.")
        if previous and not replaced:
            extra.append(f"The previous leader was {owned(previous)}.")
    for sentence in extra:
        if nb.x_len(f"{post} {sentence}") <= nb.X_LIMIT:
            post += f" {sentence}"
    return post


def facts(events: list[dict]) -> str:
    """Everything the takes may use. Written as notes, so a take can't copy a sentence."""
    lines = []
    if any(event["board"] != "agent" for event in events):
        lines.append("How Arena works: users see two models' answers side by side and vote; votes become a score.")
    if any(event["board"] == "agent" for event in events):
        lines.append("How the agent board works: scores come from what happened in real agent sessions, not votes.")
    lines.append(f"New at number one: {events[0]['top'][0]['model_name']}, never number one on "
                 f"{'these boards' if len(events) > 1 else 'this board'} before.")
    for event in events:
        places = []
        for place, row in enumerate(event["top"][:3], 1):
            note = company(row)
            if row.get("rating") is not None:
                note += f"; score {round(row['rating']):,}"
                if row.get("vote_count"):
                    note += f"; {round(row['vote_count']):,} comparisons"
            places.append(f"#{place} {row['model_name']} ({note})")
        text = f"{label(event['board']).capitalize()} board, {day_text(event['date'])}: " + ", ".join(places) + "."
        if len(event["top"]) > 1:
            points, overlap = lead(event["top"])
            text += f" Gap between #1 and #2: {points} points;" if points is not None else " #1 against #2:"
            text += " ranges overlap, order uncertain." if overlap else " ranges do not overlap, clear gap."
        if event["previous"]:
            text += (f" Number one until now: {event['previous']['model_name']} ({company(event['previous'])}), "
                     f"since {day_text(event['since'])}.")
        lines.append(text)
    return " ".join(lines)


def make_pick(events: list[dict], importance: dict) -> dict:
    """The story as the news bot's queue wants it. Its link is different every time: the bot
    remembers links, and would write no takes for one it has seen before."""
    leader, boards = events[0]["top"][0], [event["board"] for event in events]
    day = max(event["date"] for event in events)
    url = f"{PAGE_URL}?update={day}-{'-'.join(boards)}-{sorted(names(leader['model_name']))[0]}"
    title = f"{owned(leader)} takes first place on " + (
        f"Arena's {label(boards[0])} leaderboard" if len(boards) == 1
        else f"{count(len(boards))} Arena leaderboards, including {label(boards[0])}")
    uncertain = len(events[0]["top"]) > 1 and lead(events[0]["top"])[1]
    note = ("The lead is within the score ranges: open the leaderboard and check it still leads." if uncertain
            else "Rankings move with new votes: open the leaderboard and check it still leads.")
    item = {"id": nb.item_id(url, title), "title": title, "url": url, "source": "Arena", "image": "",
            "snippet": facts(events), "published": datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc),
            "category": "research", "facts_only": True}
    return {"item": item, "related": [], "importance": max(int(importance[board]) for board in boards),
            "urgency": "timely", "headline": title, "post": write_post(events), "editor_note": note,
            "tag": [company(leader)] if company(leader) else [], "region": "global"}


def make_picks(events: list[dict], importance: dict) -> list[dict]:
    """One story per model, however many boards it took and at whichever effort levels."""
    groups = []
    for event in events:
        model = event["top"][0]["model_name"]
        group = next((g for g in groups if same_model(g[0]["top"][0]["model_name"], model)), None)
        if group is None:
            groups.append([event])
            continue
        if group[0]["top"][0]["model_name"] != model:   # (Max) here, (High) there: name the model alone
            first = group[0]["top"]
            plain = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", first[0]["model_name"]).strip()
            group[0] = {**group[0], "top": [{**first[0], "model_name": plain}, *first[1:]]}
        group.append(event)
    return [make_pick(group, importance) for group in groups]


# ───────────────────────── main ─────────────────────────

def read_boards(boards: list[str], known: dict) -> tuple[dict, list[str]]:
    """Every board's look() that worked, in the order of config.yaml, and those that failed."""
    deadline = time.monotonic() + RUN_BUDGET

    def one(board: str) -> dict | None:
        try:
            return look(board, known.get(board), deadline)
        except (ArenaError, requests.RequestException, ValueError, KeyError, TypeError, IndexError) as e:
            log.warning("Arena board %s not read, trying again next run: %s", board, e)
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        looks = dict(zip(boards, pool.map(one, boards)))
    return {b: found for b, found in looks.items() if found}, [b for b, found in looks.items() if not found]


def held(marker: dict, now: datetime) -> bool:
    """Whether new stories should wait for the boards that could not be read: the same model
    often takes several boards at once, and that is one story."""
    since = marker.setdefault("held_since", now.isoformat())
    return now - datetime.fromisoformat(since) < timedelta(hours=HOLD_HOURS)


def queue_stories(picks: list[dict], config: dict, now: datetime) -> None:
    state, settings_ = nb.load_state(nb.STATE_PATH), config["settings"]
    picks = [pick for pick in picks if pick["item"]["id"] not in state["seen"]]
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if picks and api_key and settings_.get("repeat_check"):   # another outlet may have reported it already
        import repeat_check   # imported late, as in newsbot.py
        picks = repeat_check.drop_repeats(picks, state["covered"], api_key, settings_.get("decision_model") or "")
    if picks:
        nb.enqueue_picks(state, picks, now, settings_)
        nb.save_state(state, now, nb.STATE_PATH)
    waiting = {pick["id"] for pick in state["pending"]}
    for pick in picks:
        if pick["item"]["id"] in waiting:
            log.info("queued: %s", pick["headline"])
        else:   # Arena's ranking was already days old, or the queue is full
            log.warning("not queued, too old or not important enough: %s", pick["headline"])


def show(looks: dict, failed: list[str], picks: list[dict]) -> None:
    def out(text: str) -> None:
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))

    for board, found in looks.items():
        out(f"{board}: {found['top'][0]['model_name']} ({found['record']['date']})")
    for board in failed:
        out(f"{board}: could not be read")
    for pick in picks:
        out(f"\nSTORY {pick['importance']}/10: {pick['headline']}\n{pick['post']}\n({nb.x_len(pick['post'])}/280)\n"
            f"Facts for the takes: {pick['item']['snippet']}")
    if not picks:
        out("\nNo model is in first place for the first time.")


def run(print_only: bool = False, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    config = nb.load_config()
    cfg, marker = settings(config), load_marker()
    if not (cfg["enabled"] or print_only):
        log.info("Arena watcher is off")
        return 0
    try:
        revision = current_revision()
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        log.warning("Arena not checked: %s", e)
        return 0
    boards, known = list(cfg["boards"]), marker["boards"]
    due = boards if print_only else [b for b in boards if known.get(b, {}).get("revision") != revision]
    if not due:
        log.info("Arena: nothing published since the last look")
        return 0
    looks, failed = read_boards(due, known)
    events = [found["event"] for found in looks.values() if found["event"]]
    picks = make_picks(events, cfg["boards"])
    if print_only:
        show(looks, failed, picks)
        return 0
    if events and failed and held(marker, now):
        log.info("Arena: %d new leaders wait for %s", len(events), ", ".join(failed))
        looks = {board: found for board, found in looks.items() if not found["event"]}
    else:
        marker.pop("held_since", None)
        if picks:   # before the marker: a crash in between must not lose the story
            queue_stories(picks, config, now)
    known.update({board: found["record"] for board, found in looks.items()})
    save_marker(marker)
    log.info("Arena: %d boards read, %d new leaders", len(looks), len(events))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print", dest="print_only", action="store_true", help="show the boards and any story; save nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return run(print_only=args.print_only)


if __name__ == "__main__":
    sys.exit(main())
