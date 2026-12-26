"""Podcast watchlist (stage 3): new AI podcast episodes from chosen channels, clipped automatically.

Runs as a step of the half-hourly news run. For each channel in podcasts.yaml it
asks the YouTube Data API for the latest uploads (YouTube's robots.txt disallows
the public channel feeds), keeps long new videos, and has Gemini judge from the
title and description whether each is an AI interview with a notable guest. A
qualifying episode starts the "Telegram requests" workflow with its link, which
sends the moments and the clips exactly as if you had sent the link yourself.

  python podcast_watch.py              check the channels, start runs, save state
  python podcast_watch.py --dry-run    show what would be started; save nothing
  python podcast_watch.py --check      resolve every channel and list its latest upload

To remove the feature, see PODCAST_MOMENTS.md.
"""
import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

import newsbot as nb
import podcast_moments as pm

log = logging.getLogger("podcast_watch")

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "podcasts.yaml"
STATE_PATH = ROOT / "state" / "podcasts.json"
API = "https://www.googleapis.com/youtube/v3"
SEEN_DAYS = 30
PENDING_DAYS = 3
DEFAULTS = {"enabled": True, "min_minutes": 20, "max_age_hours": 48, "min_score": 7,
            "max_per_run": 1, "max_per_day": 3, "uploads_per_channel": 5}

TRIAGE_PROMPT = """You choose YouTube episodes to cut into short clips for an X (Twitter) account
that covers AI. A good episode is a long-form interview, podcast or talk where a notable AI
person speaks at length: a researcher, scientist, lab founder or leader, or someone working
at a top AI lab (OpenAI, Anthropic, Google DeepMind, Meta, xAI, Mistral, etc.).

Not good: product demos, trailers, news recaps without a guest, ads, compilations of old
clips, and general-interest episodes whose guest isn't an AI person.

For each video, from its title, channel and description only:
- "id": the video id as given
- "ai_interview": true if it fits the description above
- "guest": the main AI guest's name and affiliation, "" if none
- "score": 1-10, how worth clipping it is for that account (10 = a top researcher saying new things)
- "reason": one short line

Return JSON only: {{"videos": [{{"id": "", "ai_interview": false, "guest": "", "score": 0, "reason": ""}}]}}

VIDEOS:
{videos}
"""


# ───────────────────────── config and state ─────────────────────────

def load_config(path: Path = CONFIG_PATH) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = {**DEFAULTS, **(data.get("settings") or {})}
    channels = [c for c in data.get("channels") or [] if isinstance(c, dict) and c.get("handle")]
    return {"settings": settings, "channels": channels}


def load_state(path: Path = STATE_PATH) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state.setdefault("channels", {})   # handle -> {"id", "uploads", "title"} or {"missing": date}
    state.setdefault("seen", {})       # video id -> ISO time it was judged
    state.setdefault("pending", [])    # qualifying episodes waiting for a free slot
    state.setdefault("daily", {"date": "", "count": 0})
    return state


def save_state(state: dict, now: datetime, path: Path = STATE_PATH) -> None:
    cutoff = now - timedelta(days=SEEN_DAYS)
    state["seen"] = {k: v for k, v in state["seen"].items() if datetime.fromisoformat(v) > cutoff}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


# ───────────────────────── YouTube ─────────────────────────

def api_get(endpoint: str, params: dict, key: str, get=requests.get) -> dict:
    try:
        r = get(f"{API}/{endpoint}", params={**params, "key": key}, timeout=(5, 20))
    except requests.RequestException as e:
        # Callers skip the channel on RuntimeError. Only the error's name: its text holds the key.
        raise RuntimeError(f"YouTube API {endpoint}: {type(e).__name__}") from None
    if not r.ok:
        raise RuntimeError(f"YouTube API {endpoint}: HTTP {r.status_code}")
    return r.json()


def resolve_channel(handle: str, key: str, get=requests.get) -> dict | None:
    """'@DwarkeshPatel' -> {"id", "uploads", "title"}, or None if no such channel."""
    items = api_get("channels", {"forHandle": handle.lstrip("@"), "part": "snippet,contentDetails"},
                    key, get).get("items") or []
    if not items:
        return None
    item = items[0]
    return {"id": item["id"], "title": item.get("snippet", {}).get("title", handle),
            "uploads": item.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads", "")}


def latest_uploads(playlist: str, count: int, key: str, get=requests.get) -> list[dict]:
    items = api_get("playlistItems", {"playlistId": playlist, "part": "contentDetails",
                                      "maxResults": count}, key, get).get("items") or []
    return [{"id": i["contentDetails"]["videoId"], "published": i["contentDetails"].get("videoPublishedAt", "")}
            for i in items if i.get("contentDetails", {}).get("videoId")]


def video_details(ids: list[str], key: str, get=requests.get) -> list[dict]:
    out = []
    for start in range(0, len(ids), 50):
        data = api_get("videos", {"id": ",".join(ids[start:start + 50]), "part": "snippet,contentDetails"}, key, get)
        for item in data.get("items") or []:
            snippet = item.get("snippet", {})
            out.append({"id": item["id"], "title": snippet.get("title", ""), "channel": snippet.get("channelTitle", ""),
                        "description": (snippet.get("description") or "")[:800],
                        "published": snippet.get("publishedAt", ""),
                        "live": snippet.get("liveBroadcastContent", "none"),
                        "duration": pm.iso_duration(item.get("contentDetails", {}).get("duration", "")) or 0})
    return out


def parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


# ───────────────────────── choosing episodes ─────────────────────────

def fresh_uploads(state: dict, channels: list[dict], settings: dict, now: datetime, key: str,
                  get=requests.get) -> list[dict]:
    """Recent uploads not judged before, from every channel that resolves."""
    found = []
    for channel in channels:
        handle = channel["handle"]
        known = state["channels"].get(handle)
        if not known or "missing" in known:
            try:
                resolved = resolve_channel(handle, key, get)
            except RuntimeError as e:
                log.warning("%s: %s", handle, e)
                continue
            state["channels"][handle] = resolved or {"missing": now.date().isoformat()}
            if not resolved:
                log.warning("%s: no such YouTube channel; fix it in the channel list", handle)
                continue
            known = resolved
        try:
            uploads = latest_uploads(known["uploads"], settings["uploads_per_channel"], key, get)
        except RuntimeError as e:
            log.warning("%s: %s", handle, e)
            continue
        oldest = now - timedelta(hours=settings["max_age_hours"])
        for upload in uploads:
            published = parse_time(upload["published"])
            if upload["id"] in state["seen"] or not published or published < oldest:
                continue
            found.append({**upload, "handle": handle})
    return found


def long_enough(videos: list[dict], settings: dict) -> list[dict]:
    return [v for v in videos if v["live"] == "none" and v["duration"] >= settings["min_minutes"] * 60]


def triage(videos: list[dict], api_key: str, models: list[str]) -> dict[str, dict]:
    """Gemini's verdict per video id, from title, channel and description."""
    listing = json.dumps([{"id": v["id"], "title": v["title"], "channel": v["channel"],
                           "minutes": v["duration"] // 60, "description": v["description"]} for v in videos],
                         ensure_ascii=False, indent=1)
    raw = nb.call_gemini(TRIAGE_PROMPT.format(videos=listing), api_key, models)
    verdicts = {}
    for item in raw.get("videos") or [] if isinstance(raw, dict) else []:
        if isinstance(item, dict) and item.get("id"):
            try:
                score = max(0, min(10, int(item.get("score", 0))))
            except (TypeError, ValueError):
                score = 0
            verdicts[str(item["id"])] = {"ok": item.get("ai_interview") is True, "score": score,
                                         "guest": pm.clean(item.get("guest"), 100),
                                         "reason": pm.clean(item.get("reason"), 200)}
    return verdicts


def triage_models(settings: dict, news_settings: dict) -> list[str]:
    models = [os.environ.get("VIDEO_GEMINI_MODEL"), settings.get("triage_model")]
    models += news_settings.get("gemini_fallback_models") or []
    models += [os.environ.get("GEMINI_MODEL"), news_settings.get("gemini_model")]
    return list(dict.fromkeys(m for m in models if m))


def queue(state: dict, videos: list[dict], verdicts: dict, settings: dict, now: datetime) -> None:
    """Mark every judged video seen; queue the ones that qualify."""
    stamp = now.isoformat()
    for video in videos:
        verdict = verdicts.get(video["id"])
        if verdict is None:        # Gemini skipped it: judge it again next run
            continue
        state["seen"][video["id"]] = stamp
        log.info("%s | %s | %s/10 %s | %s", video["channel"], video["title"][:70], verdict["score"],
                 "ok" if verdict["ok"] else "no", verdict["reason"][:90])
        if verdict["ok"] and verdict["score"] >= settings["min_score"]:
            state["pending"].append({"id": video["id"], "title": video["title"], "channel": video["channel"],
                                     "guest": verdict["guest"], "score": verdict["score"], "queued": stamp})


def take_next(state: dict, settings: dict, now: datetime) -> list[dict]:
    """The best queued episodes that fit today's and this run's limits; drops stale ones."""
    today = now.astimezone(nb.IST).date().isoformat()
    if state["daily"].get("date") != today:
        state["daily"] = {"date": today, "count": 0}
    cutoff = now - timedelta(days=PENDING_DAYS)
    state["pending"] = [p for p in state["pending"] if datetime.fromisoformat(p["queued"]) > cutoff]
    room = min(settings["max_per_run"], settings["max_per_day"] - state["daily"]["count"])
    if room <= 0:
        return []
    state["pending"].sort(key=lambda p: (-p["score"], p["queued"]))
    return state["pending"][:room]


def start_run(video_id: str, token: str, repo: str, ref: str = "main", post=requests.post) -> bool:
    """Start the "Telegram requests" workflow for this episode, as a sent link would."""
    r = post(f"https://api.github.com/repos/{repo}/actions/workflows/telegram.yml/dispatches", timeout=20,
             headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
             json={"ref": ref, "inputs": {"url": pm.youtube_url(video_id)}})
    if r.status_code != 204:
        log.warning("could not start the clip run for %s: HTTP %s", video_id, r.status_code)
    return r.status_code == 204


# ───────────────────────── command line ─────────────────────────

def run(dry_run: bool = False, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    config = load_config()
    settings = config["settings"]
    if not settings["enabled"]:
        log.info("podcast watchlist is turned off in podcasts.yaml")
        return 0
    youtube_key, gemini_key = os.environ.get("YOUTUBE_API_KEY"), os.environ.get("GEMINI_API_KEY")
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (youtube_key and gemini_key) or not (dry_run or (token and repo)):
        log.error("Set YOUTUBE_API_KEY and GEMINI_API_KEY (and GITHUB_TOKEN, GITHUB_REPOSITORY to start runs)")
        return 1
    state = load_state()
    fresh = fresh_uploads(state, config["channels"], settings, now, youtube_key)
    try:
        details = video_details([u["id"] for u in fresh], youtube_key) if fresh else []
    except RuntimeError as e:
        log.warning("%s; trying again next run", e)
        details = []
    candidates = long_enough(details, settings)
    for video in details:          # short or live: no need to ask Gemini, and no need to look again
        if video not in candidates:
            state["seen"][video["id"]] = now.isoformat()
    log.info("%d new upload(s), %d long enough to judge, %d queued", len(fresh), len(candidates),
             len(state["pending"]))
    if candidates:
        try:
            verdicts = triage(candidates, gemini_key, triage_models(settings, nb.load_config()["settings"]))
        except (nb.GeminiUnavailable, RuntimeError, ValueError, KeyError, requests.RequestException) as e:
            log.warning("Gemini couldn't judge the new episodes (%s); trying again next run", e)
            verdicts = {}
        queue(state, candidates, verdicts, settings, now)
    for episode in take_next(state, settings, now):
        log.info("starting clips for %s (%s, %s/10)", episode["title"][:80], episode["guest"], episode["score"])
        if dry_run:
            continue
        if start_run(episode["id"], token, repo):
            state["pending"].remove(episode)
            state["daily"]["count"] += 1
    if not dry_run:
        save_state(state, now)
    return 0


def check() -> int:
    """Resolve every channel and show its latest upload: run after editing podcasts.yaml."""
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        log.error("Set YOUTUBE_API_KEY")
        return 1
    problems = 0
    for channel in load_config()["channels"]:
        try:
            resolved = resolve_channel(channel["handle"], key)
            latest = latest_uploads(resolved["uploads"], 1, key) if resolved else []
        except RuntimeError as e:
            print(f"{channel['handle']:32} ERROR {e}")
            problems += 1
            continue
        if not resolved:
            print(f"{channel['handle']:32} NOT FOUND")
            problems += 1
            continue
        detail = video_details([latest[0]["id"]], key)[0] if latest else None
        print(f"{channel['handle']:32} {resolved['title'][:28]:28} latest: "
              + (f"{detail['published'][:10]} {detail['title'][:60]}" if detail else "(no uploads)"))
    print(f"{problems} channel(s) need fixing" if problems else "all channels found")
    return 1 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return check() if args.check else run(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
