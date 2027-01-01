"""Launch demos: the best 20-60 seconds of a lab's new demo video, cut for X.

Two halves, both off until launch_demos.enabled in config.yaml:

1. The watcher runs as a step of every main run. It asks the YouTube Data API for the latest
   uploads of the channels in config.yaml, and Gemini judges from the titles which ones show
   something new working. The best one starts the "Telegram requests" workflow.
2. That workflow has Gemini watch the video and choose the stretch that shows the thing
   working. The clip is cut at up to 1080p, with subtitles only when someone speaks English
   in it and the video has none of its own, and sent to Telegram as one message with a post.

  python launch_demos.py                      check the channels, start a clip run, save state
  python launch_demos.py --dry-run            show what would be started; save nothing
  python launch_demos.py --check              resolve every channel and list its latest upload
  python launch_demos.py --url URL            make one clip and send it to Telegram
  python launch_demos.py --url URL --print    same, but print the message and send nothing
  python launch_demos.py --url URL --claims   exit 0 if this link should be treated as a demo

Nothing is posted automatically. To remove the feature, see LAUNCH_DEMOS.md.
"""
import argparse
import html
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import article_details as ad
import newsbot as nb
import pc_downloads
import podcast_clips as pc
import podcast_moments as pm
import podcast_watch as pw

log = logging.getLogger("launch_demos")

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state" / "demos.json"
DEFAULTS = {"enabled": False, "max_minutes": 15, "link_minutes": 8, "max_age_hours": 48, "min_score": 7,
            "max_per_day": 6, "max_per_channel": 2, "min_gap_minutes": 45, "uploads_per_channel": 5,
            "model": "gemini-3.6-flash",
            "channels": []}
PENDING_DAYS = 2             # a demo nobody has seen for two days is old news
MIN_CLIP, MAX_CLIP = 20, 60  # seconds
SLACK = 5                    # a clip may run this much over to finish its sentence
SHORT_SIDE = 1080            # pixels: 1080p, or 1080 x 1920 for a vertical video
MARGIN = 8                   # seconds transcribed either side of the clip, to find sentence edges
SPEECH_REACH = 4             # how far an edge may move to a sentence boundary
SHOT_REACH = 1.5             # how far an edge may move to a shot change, when nobody speaks
TALKING = 1.0                # words a second that prove someone speaks, whatever Gemini says
CREDIT = "\n\nVideo: {channel}"


class DemoError(Exception):
    """A failure whose message is safe to show in Telegram."""


def load_settings(config: dict | None = None) -> dict:
    config = nb.load_config() if config is None else config
    settings = {**DEFAULTS, **(config.get("launch_demos") or {})}
    settings["channels"] = [{"handle": c} for c in settings["channels"] or [] if isinstance(c, str)]
    return settings


# ───────────────────────── the watcher: which uploads are demos ─────────────────────────

TRIAGE_PROMPT = """You choose YouTube videos from AI labs and robotics companies. One 20-60 second clip
is cut from each video you choose, for an X (Twitter) account that covers AI news.

A good video SHOWS something new working: a new model, product, feature or robot doing something
a viewer can see on screen and find impressive without any background. "Introducing ..." videos
and robots doing a real task are typical.

Not good, whatever the title promises: customer stories and testimonials, adverts and brand films,
holiday greetings, hiring or office life, event recaps, talks, panels and interviews, step-by-step
tutorials, showreels of what users made, partnerships, and anything that isn't about AI or robots.

For each video, from its title, channel, length and description only:
- "id": the video id as given
- "demo": true if it fits the description of a good video
- "score": 1-10, how much AI followers would want to watch it. 9-10: a major new model or a robot
  doing something not seen before. 7-8: a real new product or feature with something to see.
  5-6: a small update. Below 5: the rest.
- "reason": one short line

Return JSON only: {{"videos": [{{"id": "", "demo": false, "score": 0, "reason": ""}}]}}

VIDEOS:
{videos}
"""


def right_length(videos: list[dict], settings: dict) -> list[dict]:
    """Longer uploads belong to the podcast watchlist, which starts at 20 minutes."""
    return [v for v in videos if v["live"] == "none" and 10 <= v["duration"] <= settings["max_minutes"] * 60]


def triage(videos: list[dict], api_key: str, models: list[str]) -> dict[str, dict]:
    """Gemini's verdict per video id, from title, channel, length and description."""
    listing = json.dumps([{"id": v["id"], "title": v["title"], "channel": v["channel"],
                           "length": pm.clock(v["duration"]), "description": v["description"]} for v in videos],
                         ensure_ascii=False, indent=1)
    raw = nb.call_gemini(TRIAGE_PROMPT.format(videos=listing), api_key, models)
    verdicts = {}
    for item in raw.get("videos") if isinstance(raw.get("videos"), list) else []:
        if isinstance(item, dict) and item.get("id"):
            verdicts[str(item["id"])] = {"ok": item.get("demo") is True, "score": score_of(item),
                                         "reason": pm.clean(item.get("reason"), 200)}
    return verdicts


def score_of(item: dict) -> int:
    try:
        return max(0, min(10, int(item.get("score", 0))))
    except (TypeError, ValueError):
        return 0


def queue(state: dict, videos: list[dict], verdicts: dict, settings: dict, now: datetime) -> None:
    """Mark every judged video seen; queue the ones that qualify."""
    for video in videos:
        verdict = verdicts.get(video["id"])
        if verdict is None:        # Gemini skipped it: judge it again next run
            continue
        state["seen"][video["id"]] = now.isoformat()
        log.info("%s | %s | %s/10 %s | %s", video["channel"], video["title"][:70], verdict["score"],
                 "ok" if verdict["ok"] else "no", verdict["reason"][:90])
        if verdict["ok"] and verdict["score"] >= settings["min_score"]:
            state["pending"].append({"id": video["id"], "title": video["title"], "channel": video["channel"],
                                     "score": verdict["score"], "queued": now.isoformat()})


def take_next(state: dict, settings: dict, now: datetime) -> dict | None:
    """The best queued demo, if today's limits and the gap since the last one allow it.
    The gap matters: YouTube blocks the shared cookies after a burst of downloads."""
    today = now.astimezone(nb.IST).date().isoformat()
    if state["daily"].get("date") != today:
        state["daily"] = {"date": today, "count": 0}
    per_channel = state["daily"].setdefault("channels", {})
    cutoff = now - timedelta(days=PENDING_DAYS)
    state["pending"] = [p for p in state["pending"] if datetime.fromisoformat(p["queued"]) > cutoff]
    last = pw.parse_time(state.get("last_started"))
    if last and now - last < timedelta(minutes=settings["min_gap_minutes"]):
        return None
    if state["daily"]["count"] >= settings["max_per_day"]:
        return None
    ready = [p for p in state["pending"] if per_channel.get(p["channel"], 0) < settings["max_per_channel"]]
    return min(ready, key=lambda p: (-p["score"], p["queued"]), default=None)


def mark_started(state: dict, demo: dict, now: datetime) -> None:
    state["pending"].remove(demo)
    state["daily"]["count"] += 1
    counts = state["daily"]["channels"]
    counts[demo["channel"]] = counts.get(demo["channel"], 0) + 1
    state["last_started"] = now.isoformat()


def start_run(video_id: str, token: str, repo: str, ref: str = "main", post=requests.post) -> bool:
    """Start the "Telegram requests" workflow in demo mode. True if it may have started: after an
    unclear network failure, one missed demo is better than the same clip arriving twice."""
    try:
        r = post(f"https://api.github.com/repos/{repo}/actions/workflows/telegram.yml/dispatches", timeout=20,
                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                 json={"ref": ref, "inputs": {"url": pm.youtube_url(video_id), "mode": "demo"}})
    except requests.RequestException as e:
        log.warning("no clear answer from GitHub for %s (%s)", video_id, type(e).__name__)
        return not nb.never_sent(e)
    if r.status_code != 204:
        log.warning("could not start the demo run for %s: HTTP %s", video_id, r.status_code)
    return r.status_code == 204


def watch(dry_run: bool = False, now: datetime | None = None, state_path: Path = STATE_PATH) -> int:
    now = now or datetime.now(timezone.utc)
    config = nb.load_config()
    settings = load_settings(config)
    if not (settings["enabled"] or dry_run):
        log.info("launch demos are turned off in config.yaml")
        return 0
    youtube_key, gemini_key = os.environ.get("YOUTUBE_API_KEY"), os.environ.get("GEMINI_API_KEY")
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (youtube_key and gemini_key) or not (dry_run or (token and repo)):
        log.error("Set YOUTUBE_API_KEY and GEMINI_API_KEY (and GITHUB_TOKEN, GITHUB_REPOSITORY to start runs)")
        return 1
    state = pw.load_state(state_path)
    try:
        fresh = pw.fresh_uploads(state, settings["channels"], settings, now, youtube_key)
        details = pw.video_details([u["id"] for u in fresh], youtube_key) if fresh else []
    except (requests.RequestException, RuntimeError) as e:
        log.warning("YouTube couldn't be checked (%s); trying again next run", type(e).__name__)
        details = []
    candidates = right_length(details, settings)
    for video in details:
        if video not in candidates and video["live"] == "none":   # a premiere is looked at again later
            state["seen"][video["id"]] = now.isoformat()
    log.info("%d new upload(s), %d to judge, %d queued", len(details), len(candidates), len(state["pending"]))
    if candidates:
        try:
            verdicts = triage(candidates, gemini_key, pw.triage_models(settings, config["settings"]))
        except (nb.GeminiUnavailable, RuntimeError, ValueError, KeyError, requests.RequestException) as e:
            log.warning("Gemini couldn't judge the new videos (%s); trying again next run", e)
            verdicts = {}
        queue(state, candidates, verdicts, settings, now)
    demo = take_next(state, settings, now)
    if demo:
        log.info("starting a clip of %s: %s (%s/10)", demo["channel"], demo["title"][:80], demo["score"])
        if not dry_run and start_run(demo["id"], token, repo):
            mark_started(state, demo, now)
    if not dry_run:
        pw.save_state(state, now, state_path)
    return 0


def check() -> int:
    """Resolve every channel and show its latest upload: run after editing the channel list."""
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        log.error("Set YOUTUBE_API_KEY")
        return 1
    problems = 0
    for channel in load_settings()["channels"]:
        try:
            found = pw.resolve_channel(channel["handle"], key)
            latest = pw.latest_uploads(found["uploads"], 1, key) if found else []
            detail = (pw.video_details([latest[0]["id"]], key) or [None])[0] if latest else None
        except (requests.RequestException, RuntimeError) as e:
            found, detail = None, None
            log.warning("%s: %s", channel["handle"], type(e).__name__)
        problems += not found
        print(f"{channel['handle']:24} " + (f"{found['title'][:26]:26} " if found else "NOT FOUND ")
              + (f"{detail['published'][:10]} {pm.clock(detail['duration']):>7}  {detail['title'][:60]}" if detail else ""))
    print(f"{problems} channel(s) need fixing" if problems else "all channels found")
    return 1 if problems else 0


# ───────────────────────── choosing the clip ─────────────────────────

WATCH_PROMPT = """You are watching a video that {channel} published on YouTube, to cut ONE clip from it for
an X (Twitter) account that covers AI news.

Title: "{title}". Length: {length}.
Description, in the company's own words (it may contain marketing):
{description}

Choose the one continuous stretch of {shortest} to {longest} seconds that best SHOWS the thing working:
the robot doing the task, the model producing its result, the feature being used on screen.
- Someone scrolling past sees the first two seconds, so open on something already happening. Never
  open on a logo, a title card, a black screen, a greeting or someone explaining what comes next.
- End once the result is visible, before any end card, logo or call to action.
- If someone is talking over it, start at the beginning of a sentence and end at the end of one.
- Prefer the most surprising result over the most complete explanation.

Return these fields:
- "found": false if no stretch shows anything working (only people talking, slides, logos or an advert)
- "start", "end": M:SS from the start of the video
- "shows": one plain sentence on what the viewer sees in the clip
- "caveat": anything the video itself says on screen or aloud that a viewer must know to judge the
  clip fairly, such as "4x speed", "sequences shortened", "simulated", "teleoperated" or "available
  later this year". A clock or timer on screen that jumps or races counts: say how much time it
  covers. "" if there is nothing
- "speech": "english" if someone speaks English in the clip, "other" if they speak another
  language, "none" if nobody speaks. Singing and background chatter count as "none".
- "captions": true only if the video itself subtitles the speech word for word. Titles, feature names,
  labels and prompts typed on screen are not captions
- "score": 1-10, how strongly this clip would hold an AI follower who knows nothing about it
- "post": the post to go with the clip, under 230 characters. Straight news: name the company and
  the product, spelled exactly as in the title, say what it does in the clip, and give one concrete detail from the video or the
  description. Give the company's claims as claims ("OpenAI says"). If there is a caveat about
  speed, editing or simulation, include it. No opinion, praise, questions, hashtags, emoji or
  links, and no number that isn't in the video or the description. Don't add a credit line.

Return JSON only: {{"found": true, "start": "", "end": "", "shows": "", "caveat": "", "speech": "none", "captions": false, "score": 0, "post": ""}}
"""


def answer_shape(**fields: str) -> dict:
    """The JSON Gemini must return. Without it, gemini-3.6-flash sometimes sends a list, which
    counts as a failure and hands the job to a weaker model."""
    return {"type": "OBJECT", "properties": {name: {"type": kind} for name, kind in fields.items()},
            "required": list(fields)}


CLIP_SHAPE = answer_shape(found="BOOLEAN", start="STRING", end="STRING", shows="STRING", caveat="STRING",
                          speech="STRING", captions="BOOLEAN", score="INTEGER", post="STRING")
CHECK_SHAPE = answer_shape(accurate="BOOLEAN", problem="STRING", caveat="STRING", post="STRING")


def watch_settings(duration: int) -> tuple[float, str]:
    """Frames per second and resolution. Demos are about what is on screen, unlike podcasts,
    but a long one at full detail would use up the free tier's tokens for the minute."""
    if duration <= 150:
        return 2, "MEDIA_RESOLUTION_MEDIUM"
    if duration <= 300:
        return 1, "MEDIA_RESOLUTION_MEDIUM"
    return (1 if duration <= 600 else 0.5), "MEDIA_RESOLUTION_LOW"


def fit(start: float, end: float, duration: float) -> tuple[float, float]:
    """Bring a choice to 20-60 seconds: a short one is widened, mostly after the action."""
    if duration <= MIN_CLIP + SLACK:
        return 0.0, float(duration)
    if end - start < MIN_CLIP:
        end = min(duration, start + MIN_CLIP)
        start = max(0, end - MIN_CLIP)
    return float(start), float(min(end, start + MAX_CLIP))


def whole_sentences(text: str, budget: int) -> str:
    """As many whole sentences as fit; a single too-long one is trimmed at a word."""
    if nb.x_len(text) <= budget:
        return text
    kept = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        longer = f"{kept} {sentence}".strip()
        if nb.x_len(longer) > budget:
            break
        kept = longer
    return kept or nb.trim_to(text, budget)


def read_pick(raw: dict, video: dict) -> dict | None:
    """Gemini's answer as a clip to make, or None when it found nothing worth showing."""
    if raw.get("found") is not True:
        return None
    start, end = pm.parse_clock(raw.get("start")), pm.parse_clock(raw.get("end"))
    if start is None or end is None or not start < end or start >= video["duration"]:
        raise DemoError("Gemini gave times that aren't in the video.")
    start, end = fit(start, min(end, video["duration"]), video["duration"])
    body = pm.clean(raw.get("post"), 600)
    if not body:
        raise DemoError("Gemini wrote no post for the clip.")
    credit = CREDIT.format(channel=video["channel"])
    speech = str(raw.get("speech", "")).strip().lower()
    return {"start": start, "end": end,
            "caveat": nb.trim_to(pm.clean(raw.get("caveat"), 400), 120), "speech": speech if speech in ("english", "other") else "none",
            "captions": raw.get("captions") is True, "score": score_of(raw),
            "post": whole_sentences(body, nb.X_LIMIT - nb.x_len(credit)) + credit}


CHECK_PROMPT = """You check a post before it is published with a video clip. You see only the clip: {start} to
{end} of "{title}", published by {channel}.

Description of the full video, in the company's own words:
{description}

What is said in the clip (automatic, names may be misheard):
{transcript}

DRAFT POST: {post}

Watch the whole clip closely, then answer:
- "accurate": false only for a clear mistake: the post names a wrong action, object, name, number or
  result, or claims something the clip, the speech, the title and the description all fail to
  support. Something seen or said at any point in the clip is supported. When unsure, answer true
- "problem": what is wrong, in one short line; "" if accurate
- "caveat": only something you can point to that would mislead a viewer about how fast or how real
  this is: a label such as "4x speed" or "simulated", a clock or timer on screen that jumps or
  races (read it at the start and at the end, and give the real time the clip covers, such as
  "about 12 minutes shown in 34 seconds"), or a person steering the robot. Software on a screen
  and pictures the model made are the product itself, not a caveat. "" if there is none
- "post": the draft, changed only to fix a clear mistake and to work in the caveat if there is one,
  as part of a sentence and not as a note in brackets. Under 230 characters, plain words, no
  opinion, hashtags, emoji or links. Otherwise the same text, word for word.

Return JSON only: {{"accurate": true, "problem": "", "caveat": "", "post": ""}}
"""


def counted_post(*args, **kwargs) -> requests.Response:
    """requests.post that logs what a video cost, so watch_settings can be tuned."""
    r = requests.post(*args, **kwargs)
    if r.ok:
        try:
            log.info("Gemini read %s tokens", r.json()["usageMetadata"]["promptTokenCount"])
        except (KeyError, TypeError, ValueError):
            pass
    return r


def choose_clip(video: dict, gemini_key: str, models: list[str], post=counted_post, **kwargs) -> dict | None:
    prompt = WATCH_PROMPT.format(channel=video["channel"], title=video["title"], length=pm.clock(video["duration"]),
                                 description=video["description"] or "(none)", shortest=MIN_CLIP, longest=MAX_CLIP)
    fps, resolution = watch_settings(video["duration"])
    body = pm.request_body(prompt, video["id"], 0, video["duration"], fps=fps)
    body["generationConfig"].update(mediaResolution=resolution, responseSchema=CLIP_SHAPE)
    raw, model = pm.watch_part(body, gemini_key, models, post, **kwargs)
    log.info("%s chose: %s", model, json.dumps(raw, ensure_ascii=False)[:900])
    return read_pick(raw, video)


def second_look(video: dict, pick: dict, transcript: str, gemini_key: str, models: list[str], post=counted_post,
                **kwargs) -> dict:
    """Gemini rewatches only the chosen clip, in more detail, with the post and the speech beside it. A text
    check can't do this: what a demo shows is rarely in its title or description."""
    credit = CREDIT.format(channel=video["channel"])
    prompt = CHECK_PROMPT.format(start=pm.clock(pick["start"]), end=pm.clock(pick["end"]), title=video["title"],
                                 channel=video["channel"], description=video["description"] or "(none)",
                                 transcript=transcript or "(nothing, or not known)",
                                 post=pick["post"].removesuffix(credit))
    body = pm.request_body(prompt, video["id"], int(pick["start"]), round(pick["end"]), fps=2, temperature=0)
    body["generationConfig"].update(mediaResolution="MEDIA_RESOLUTION_MEDIUM", responseSchema=CHECK_SHAPE)
    try:
        raw, model = pm.watch_part(body, gemini_key, models, post, **kwargs)
    except pm.MomentsError as e:
        log.warning("no second look (%s)", e)
        return {**pick, "check": "Not checked against the clip (Gemini was busy). Watch it before you post."}
    log.info("%s checked: %s", model, json.dumps(raw, ensure_ascii=False)[:700])
    problem, text = nb.trim_to(pm.clean(raw.get("problem"), 400), 100), pm.clean(raw.get("post"), 600)
    checked = {**pick, "caveat": nb.trim_to(pm.clean(raw.get("caveat"), 400), 120) or pick["caveat"], "check": ""}
    if text:
        checked["post"] = whole_sentences(text, nb.X_LIMIT - nb.x_len(credit)) + credit
    if raw.get("accurate") is not True:
        checked["check"] = f"Corrected on a second look ({problem or 'no reason given'}). Read it against the clip."
    return checked


# ───────────────────────── cutting ─────────────────────────

def frame_size(width: int, height: int) -> tuple[int, int]:
    """The clip's size: the video's own, scaled down (never up) to 1080p, in even numbers."""
    scale = min(1.0, SHORT_SIDE / min(width, height))
    return round(width * scale / 2) * 2, round(height * scale / 2) * 2


def spoken_words(source: Path, start: float, end: float, workdir: Path, run=subprocess.run) -> list[dict]:
    """The words said around the clip, with times in the full video."""
    begin = max(0.0, start - MARGIN)
    audio = workdir / "speech.wav"
    done = run(["ffmpeg", "-y", "-v", "error", "-ss", f"{begin:.2f}", "-i", str(source), "-t",
                f"{end + MARGIN - begin:.2f}", "-vn", "-ac", "1", "-ar", "16000", str(audio)], capture_output=True)
    if done.returncode != 0 or not audio.exists():
        log.warning("no sound to transcribe")
        return []
    return [{**w, "start": w["start"] + begin, "end": w["end"] + begin} for w in pc.transcribe(audio)]


def shot_changes(source: Path, start: float, end: float, run=subprocess.run) -> list[float]:
    """Times where the picture cuts to another shot near the clip's edges."""
    found = []
    for edge in (start, end):
        begin = max(0.0, edge - SHOT_REACH)
        done = run(["ffmpeg", "-v", "info", "-ss", f"{begin:.2f}", "-i", str(source), "-t", f"{2 * SHOT_REACH:.2f}",
                    "-an", "-vf", "scale=320:-2,select='gt(scene,0.3)',showinfo", "-f", "null", "-"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
        found += [begin + float(t) for t in re.findall(r"pts_time:([\d.]+)", done.stderr or "")]
    return found


def snap_to_shots(changes: list[float], start: float, end: float) -> tuple[float, float]:
    """Move each edge to the nearest shot change, so the clip doesn't open or close on a
    sliver of another shot. The end stops just before the change."""
    def nearest(target: float) -> float | None:
        return min((t for t in changes if abs(t - target) <= SHOT_REACH), key=lambda t: abs(t - target), default=None)

    new_start, new_end = nearest(start), nearest(end)
    s = start if new_start is None else new_start
    e = end if new_end is None else new_end - 0.05
    return (s, e) if MIN_CLIP - SLACK <= e - s <= MAX_CLIP + SLACK else (start, end)


def encode(source: Path, start: float, end: float, size: tuple[int, int], subtitles: Path | None, out: Path,
           run=subprocess.run) -> Path:
    length = end - start
    filters = f"scale={size[0]}:{size[1]}:flags=lanczos"
    if subtitles:
        # Escape the path for ffmpeg's filter syntax (matters on Windows: C\:/...).
        escaped = str(subtitles).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        filters += f",ass='{escaped}'"
    # The rate cap keeps a 65-second clip under Telegram's 50 MB. Short fades stop music from
    # starting and ending with a click.
    done = run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(source), "-t", f"{length:.2f}",
                "-vf", filters, "-af", f"afade=t=in:d=0.15,afade=t=out:st={max(0, length - 0.4):.2f}:d=0.4",
                "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-maxrate", "5500k", "-bufsize", "8000k",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
               capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode != 0 or not out.exists():
        raise pc.ClipError(f"ffmpeg failed: {(done.stderr or '').strip()[-200:]}")
    if out.stat().st_size > pc.TELEGRAM_VIDEO_LIMIT:
        raise pc.ClipError("the clip is too big for Telegram")
    return out


def make_clip(video: dict, pick: dict, workdir: Path, cookies: str | None) -> dict:
    """Download the video, tidy the edges, add subtitles if they help, and cut. The whole video
    is downloaded: a partial one starts at a keyframe, which can be seconds away from the cut."""
    source = pc.download(video["id"], 0, video["duration"], workdir, cookies, whole=True)
    info = pc.probe(source)
    if not (info["width"] and info["height"]):
        raise pc.ClipError("the download has no picture")
    length = info["duration"] or video["duration"]
    start, end = min(pick["start"], max(0, length - MIN_CLIP)), min(pick["end"], length)
    size = frame_size(info["width"], info["height"])
    words, subtitles = [], None
    if pick["speech"] != "other":
        words = spoken_words(source, start, end, workdir)
        # Speech recognition invents a few words over music, but never a steady stream of them,
        # and Gemini sometimes misses a narrator. So "none" is believed only when few were heard.
        heard = sum(start <= w["start"] <= end for w in words)
        if pick["speech"] == "none" and heard < TALKING * (end - start):
            words = []
    if words:
        start, end = pc.snap(words, start, end, MIN_CLIP - SLACK, MAX_CLIP + SLACK, SPEECH_REACH)
        end = min(end, length)
        lines = pc.caption_lines(words, start, end, max_words=7)
        if lines and not pick["captions"]:
            subtitles = workdir / "subs.ass"
            subtitles.write_text(pc.ass_file(lines, *size, size=min(size) // 22), encoding="utf-8")
    else:
        start, end = snap_to_shots(shot_changes(source, start, end), start, end)
    out = encode(source, start, end, size, subtitles, workdir / f"demo-{video['id']}.mp4")
    log.info("clip %s-%s, %dx%d, %.1f MB, %s", pm.clock(start), pm.clock(end), *size, out.stat().st_size / 1e6,
             "subtitled" if subtitles else "no subtitles added")
    return {"path": out, "start": start, "end": end, "width": size[0], "height": size[1],
            "subtitled": bool(subtitles),
            "transcript": " ".join(w["text"] for w in words if start <= w["start"] <= end)}


# ───────────────────────── checking the post ─────────────────────────

def warnings(video: dict, pick: dict, transcript: str) -> list[str]:
    """What the editor should look at before posting."""
    # NFKC turns the ₁ of "π₁" into a plain 1, so a post that says "pi1" isn't flagged.
    said = unicodedata.normalize("NFKC", "\n".join((video["title"], video["description"], transcript, pick["caveat"])))
    body = pick["post"].removesuffix(CREDIT.format(channel=video["channel"]))
    notes = [pick["check"]] if pick.get("check") else []
    if missing := ad.unsupported_numbers(unicodedata.normalize("NFKC", body), said):
        notes.append(f"Not in the title, description or speech: {', '.join(missing)}. Check it in the video.")
    return notes


# ───────────────────────── Telegram ─────────────────────────

def tag_for(channel: str, handles: dict) -> str:
    return next((f"@{h}" for name, h in handles.items() if str(name).lower() == channel.lower()), "")


def message(video: dict, pick: dict, times: tuple[float, float], notes: list[str], tag: str = "",
            no_video: str = "", subtitled: bool = False) -> tuple[str, list[list[dict]]]:
    """The one message a demo gets: a caption under the clip, or a text if it couldn't be cut."""
    esc = html.escape
    start, end = times
    lines = [f"🚀 <b>Launch demo</b> · {esc(video['channel'][:35])} · {pm.clock(start)}–{pm.clock(end)} "
             f"({end - start:.0f}s)", f"<i>{esc(video['title'][:80])}</i>", "", nb.copyable(pick["post"]), ""]
    if tag:
        lines.append(f"🏷 Tag: {nb.copyable(tag)}")
    if pick["caveat"]:
        lines.append(f"⚠️ About the footage: {esc(pick['caveat'])}")
    lines += [f"⚠️ {esc(note)}" for note in notes]
    if subtitled:
        lines.append("⚠️ The subtitles are automatic: check names in them.")
    if no_video:
        lines.append(f"⚠️ No clip: {esc(no_video)}. The button below opens the video at the right moment.")
    else:
        lines.append("<i>Keep the credit line. The button fills in the text only: attach the clip yourself.</i>")
    buttons = [[{"text": "✅ Post on X", "url": nb.intent_url(pick["post"])},
                {"text": "▶ Original video", "url": pm.youtube_url(video["id"], start if no_video else None)}]]
    return "\n".join(lines), buttons


def clip_problem(error: Exception) -> str:
    if isinstance(error, pc.SignInRequired):
        return "YouTube asked to sign in, so refresh the YT_COOKIES secret (PODCAST_MOMENTS.md)"
    return str(error).strip().rstrip(".")[:200] or type(error).__name__


def run_one(url: str, asked: bool = False, print_only: bool = False, out_dir: Path | None = None) -> int:
    """Watch one demo and choose the clip; then cut and send it, or leave the download to the
    owner's PC. `asked`: the owner sent the link, so always answer."""
    config = nb.load_config()
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    gemini_key, youtube_key = os.environ.get("GEMINI_API_KEY"), os.environ.get("YOUTUBE_API_KEY")
    send = bool(token and chat_id) and not print_only

    def tell(text: str) -> None:
        log.warning("%s", text)
        if send:
            nb.send_telegram(token, chat_id, text, [[{"text": "▶ Original video", "url": url}]])

    video_id = pm.find_video_id(url)
    title = ""
    try:
        if not video_id:
            raise DemoError("that doesn't look like a YouTube video link")
        if not gemini_key:
            raise DemoError("GEMINI_API_KEY is not set")
        video = pm.episode_info(video_id, youtube_key)
        title = video["title"]
        pick = choose_clip(video, gemini_key, demo_models(config))
    except (DemoError, pm.MomentsError) as e:
        tell(f"⚠️ No clip of the demo {html.escape(title or url)}: {html.escape(str(e))} "
             "Send me the link again later to retry.")
        return 2
    if not pick:
        log.info("nothing in this video shows the product working")
        if asked:
            tell(f"No demo to clip in {html.escape(title)}: nothing in it shows the product working.")
        return 0
    if send and pc_downloads.enabled(config):
        try:
            pc_downloads.ask("demo", video_id, [(0, video["duration"])], {"video": video, "pick": pick}, whole=True)
            return 0
        except pc_downloads.StoreError as e:
            log.warning("couldn't leave the job for the PC (%s); downloading here", e)
    return finish(video, pick, print_only, out_dir)


def demo_models(config: dict) -> list[str]:
    """Not the podcasts' model first: the lite one misread clips in testing, and a demo is two calls."""
    return list(dict.fromkeys([load_settings(config)["model"], *pm.video_models(config["settings"])]))


def finish(video: dict, pick: dict, print_only: bool = False, out_dir: Path | None = None, problem: str = "") -> int:
    """Cut the chosen clip, check the post against it and send it. With `problem` (why there is
    no video), or when the cut fails, the post and the link go out as text."""
    config = nb.load_config()
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    send = bool(token and chat_id) and not print_only
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    tag = tag_for(video["channel"], config.get("x_handles") or {})
    with tempfile.TemporaryDirectory(prefix="demo-") as tmp:
        clip = None
        if not problem and (missing := pc.tools_ready()):
            problem = f"this machine is missing {missing}"
        if not problem:
            try:
                clip = make_clip(video, pick, Path(tmp), os.environ.get("YT_COOKIES_FILE"))
            except pc.ClipError as e:
                problem = clip_problem(e)
            except Exception as e:   # the draft and the link are still useful without the clip
                log.exception("the clip failed unexpectedly")
                problem = f"unexpected {type(e).__name__}"
        transcript = clip["transcript"] if clip else ""
        if clip:   # after the cut, so the clip that is checked is the one that is sent
            pick = {**pick, "start": clip["start"], "end": clip["end"]}
        pick = second_look(video, pick, transcript, gemini_key, demo_models(config))
        notes = warnings(video, pick, transcript)
        if clip and send:
            caption, buttons = message(video, pick, (clip["start"], clip["end"]), notes, tag,
                                       subtitled=clip["subtitled"])
            try:
                pc.send_video(token, chat_id, clip, caption, buttons)
                log.info("demo sent")
                return 0
            except pc.ClipError as e:   # Telegram refused it, so nothing arrived: send the text instead
                problem = clip_problem(e)
        times = (clip["start"], clip["end"]) if clip else (pick["start"], pick["end"])
        text, buttons = message(video, pick, times, notes, tag, no_video=problem)
        if send:
            nb.send_telegram(token, chat_id, text, buttons)
            log.warning("sent without a clip: %s", problem)
            return 0
        print(text)
        if clip:
            print("TRANSCRIPT:", clip["transcript"] or "(nobody speaks)")
            if out_dir:
                (out_dir / clip["path"].name).write_bytes(clip["path"].read_bytes())
    return 0


def claims(url: str) -> bool:
    """Should a link the owner sent be treated as a demo? Yes for short videos; longer ones
    are podcasts and talks, which podcast_moments.py handles."""
    settings = load_settings()
    video_id = pm.find_video_id(url)
    if not (settings["enabled"] and video_id):
        return False
    try:
        return pm.episode_info(video_id, os.environ.get("YOUTUBE_API_KEY"))["duration"] <= settings["link_minutes"] * 60
    except pm.MomentsError:
        return False         # podcast_moments.py reports what is wrong with the link


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="watcher: start and save nothing")
    ap.add_argument("--check", action="store_true", help="resolve every channel")
    ap.add_argument("--url", help="make one clip from this YouTube link")
    ap.add_argument("--asked", action="store_true", help="with --url: the owner sent this link, always answer")
    ap.add_argument("--print", action="store_true", dest="print_only", help="with --url: send nothing")
    ap.add_argument("--out", type=Path, help="with --print: also save the clip in this folder")
    ap.add_argument("--claims", action="store_true", help="with --url: exit 0 if the link should be a demo")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.url and args.claims:
        return 0 if claims(args.url) else 1
    if args.url:
        return run_one(args.url, args.asked, args.print_only, args.out)
    return check() if args.check else watch(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
