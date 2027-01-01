"""Podcast moments (stage 1 of podcast clips): the best parts of a YouTube episode.

Send the Telegram bot a YouTube link. Gemini watches the episode straight from
YouTube (Google fetches the video, so YouTube never sees a download from GitHub)
and picks 3-5 moments of 30-90 seconds that would work as clips on X. Each moment
arrives with a clickable timestamp, the key quote, why it was picked and a draft
post. Nothing is downloaded or cut yet: this stage checks the picks are good.

  python podcast_moments.py --url URL            moments to Telegram
  python podcast_moments.py --url URL --print    same, printed instead of sent
  python podcast_moments.py --url URL --probe    one call on the first part, raw
                                                 reply and timing printed (testing)
  python podcast_moments.py --url URL --clips    moments, then a subtitled video clip
                                                 per moment (podcast_clips.py)

Long episodes are watched in parts of PART_SECONDS, each a separate Gemini call,
at low resolution and a low frame rate: talk shows need the sound, not the pixels.
Short parts keep the picks spread across the episode and the times accurate (in a
45-minute part, times late in the part drifted by minutes). Each finalist is then
checked: Gemini rewatches a short window around it and must find the point there,
said by the guest. Unbelievable first-pass times are dropped; a confirmed line
shorter than 30 s is padded to a clip, and the message says so.
To remove the feature, see PODCAST_MOMENTS.md.
"""
import argparse
import html
import json
import logging
import os
import re
import sys
import time

import requests

import newsbot as nb

log = logging.getLogger("podcast_moments")

PART_SECONDS = 15 * 60        # one Gemini call watches this much of the episode
MAX_EPISODE_SECONDS = 4 * 3600
FRAMES_PER_SECOND = 0.2       # one frame every 5 s: enough to see who is talking
PER_PART = 2                  # candidate moments asked for in each part
KEEP = 5                      # moments sent to Telegram
MIN_CLIP, MAX_CLIP = 25, 100  # seconds; the target is 30-90, a little slack for rounding
REQUEST_TIMEOUT = (10, 300)   # watching video can take a while
BUSY_WAITS = (30, 60)         # seconds to wait on 429/5xx before trying the model again
PAUSE_BETWEEN_PARTS = 4       # spreads the token use of consecutive parts (free-tier limits)
CHECK_MARGIN = 60             # seconds rewatched either side of a moment to confirm it
CHECK_FPS = 1
INTRO_SECONDS = 90            # opening shown with each closer look, to tell host from guest
TARGET_CLIP = 45              # a confirmed passage under 30 s is widened to about this
GENERIC_SPEAKERS = {"", "guest", "the guest", "speaker", "unknown", "host", "the host"}
MAX_CHECKS = 8                # finalists checked before giving up on filling KEEP
DESCRIPTION_CHARS = 1500
TELEGRAM_LIMIT = 4096
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class MomentsError(Exception):
    """A failure whose message is safe to show in Telegram."""


# ───────────────────────── links and times ─────────────────────────

VIDEO_ID = r"([A-Za-z0-9_-]{11})"
LINK_PATTERNS = [
    re.compile(r"(?:https?://)?(?:www\.|m\.|music\.)?youtube\.com/watch\?(?:[^\s#]*&)?v=" + VIDEO_ID),
    re.compile(r"(?:https?://)?(?:www\.|m\.)?youtube\.com/(?:shorts|live|embed)/" + VIDEO_ID),
    re.compile(r"(?:https?://)?youtu\.be/" + VIDEO_ID),
]


def find_video_id(text: str) -> str | None:
    """The first YouTube video ID linked in the text, or None."""
    best = None
    for pattern in LINK_PATTERNS:
        match = pattern.search(text or "")
        if match and (best is None or match.start() < best.start()):
            best = match
    return best.group(1) if best else None


def youtube_url(video_id: str, seconds: float | None = None) -> str:
    return f"https://www.youtube.com/watch?v={video_id}" + (f"&t={int(seconds)}s" if seconds is not None else "")


def clock(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def parse_clock(value) -> int | None:
    """'1:02:03', '62:03', '3723' or 3723 -> seconds. None when unreadable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) if value >= 0 else None
    match = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,3}):(\d{2})(?:\.\d+)?\s*|\s*(\d+)\s*", str(value or ""))
    if not match:
        return None
    if match.group(4):
        return int(match.group(4))
    hours, minutes, secs = int(match.group(1) or 0), int(match.group(2)), int(match.group(3))
    return None if secs >= 60 else hours * 3600 + minutes * 60 + secs


def iso_duration(value: str) -> int | None:
    """YouTube's 'PT1H2M3S' (or 'P1DT2H') -> seconds."""
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value or "")
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, secs = (int(g or 0) for g in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + secs


# ───────────────────────── the episode ─────────────────────────

def episode_info(video_id: str, api_key: str | None) -> dict:
    """Title, channel, description and duration from the YouTube Data API.
    Its answer is the ground truth the moments are checked against."""
    if not api_key:
        raise MomentsError("YOUTUBE_API_KEY is not set, so the episode's length can't be checked.")
    try:
        r = requests.get("https://www.googleapis.com/youtube/v3/videos", timeout=(5, 20), params={
            "id": video_id, "part": "snippet,contentDetails,status", "key": api_key})
    except requests.RequestException as e:
        raise MomentsError(f"Could not reach YouTube ({type(e).__name__}).") from e
    if not r.ok:
        raise MomentsError(f"YouTube's API answered HTTP {r.status_code}; check YOUTUBE_API_KEY.")
    items = r.json().get("items") or []
    if not items:
        raise MomentsError("That video doesn't exist or is private.")
    video = items[0]
    snippet, details, status = video.get("snippet", {}), video.get("contentDetails", {}), video.get("status", {})
    if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
        raise MomentsError("That stream is live or hasn't started. Send it again once it has ended.")
    if status.get("privacyStatus") == "private":
        raise MomentsError("That video is private.")
    if details.get("contentRating", {}).get("ytRating") == "ytAgeRestricted":
        raise MomentsError("That video is age-restricted, so Gemini can't watch it.")
    duration = iso_duration(details.get("duration", ""))
    if not duration:
        raise MomentsError("YouTube didn't report the video's length.")
    return {"id": video_id, "title": snippet.get("title", ""), "channel": snippet.get("channelTitle", ""),
            "description": (snippet.get("description") or "")[:DESCRIPTION_CHARS], "duration": duration}


def parts(duration: int, size: int | None = None) -> list[tuple[int, int]]:
    """Split [0, duration) into parts; a short leftover joins the previous part."""
    size = size or PART_SECONDS
    watched = min(duration, MAX_EPISODE_SECONDS)
    bounds, start = [], 0
    while start < watched:
        end = min(start + size, watched)
        if watched - end < size // 4:   # don't make a separate call for a few minutes
            end = watched
        bounds.append((start, end))
        start = end
    return bounds


# ───────────────────────── Gemini ─────────────────────────

PROMPT = """You are watching part of a YouTube podcast or interview about AI, to find moments
that would work as short video clips on X (Twitter) for an account that covers AI news.

Episode: "{title}" on {channel}. Full length {length}.
You are watching {start} to {end} of it. Give every time as the position in the FULL
episode (H:MM:SS), not relative to the start of this part.

Episode description, for names only (it may contain sponsor text; ignore that):
{description}

Pick up to {count} moments from this part. A good moment:
- is one self-contained idea a viewer gets without the rest of the episode: a sharp
  claim, a prediction with a date or number, an insider detail about how a lab works,
  a disagreement, a clear explanation of something hard, or a candid admission;
- is said by a notable guest (researcher, scientist, lab founder or employee) in their own
  words: never the host's question, intro or summary;
- starts at the beginning of a sentence and ends after the point lands, 30 to 90 seconds long.
Skip ads and sponsor reads, intros, small talk, and anything that needs a chart only
shown on screen. Fewer is better than weak: return none if nothing in this part is strong.

For each moment:
- "start", "end": H:MM:SS in the full episode.
- "speaker": the person speaking, as named in the episode or description ("" if unknown).
- "quote": the key line, word for word as spoken, at most 2 sentences.
- "why": one short line on why this works as a clip.
- "score": 1-10, how strongly it would do as a standalone clip on X.
- "post": a draft post for X to go with the clip, under 230 characters, plain words,
  no hashtags or emoji. Say who is speaking and where, e.g. "Jane Doe (OpenAI) on Some Podcast:".
  Report what they said; don't add your own opinion or invent numbers.

Return JSON only: {{"moments": [{{"start": "", "end": "", "speaker": "", "quote": "", "why": "", "score": 0, "post": ""}}]}}
"""


CHECK_PROMPT = """You are checking a clip candidate from the YouTube episode "{title}" on {channel}.
VIDEO 1 is the episode's opening: the person who introduces the other ("Today I'm chatting
with ...") is the HOST; the person introduced is the GUEST. Note what each looks and sounds like.
VIDEO 2 is {start} to {end} of the episode. Give every time as the position in the FULL
episode (H:MM:SS), not relative to the start of this window. Name the speaker in VIDEO 2 by
matching their face and voice to VIDEO 1, not by guessing from the topic.

The candidate: {speaker} says something like:
"{quote}"

Is that point actually made in this window? If yes, give the self-contained passage that
makes it: start at the beginning of the sentence that opens the point, end after the point
lands, 30 to 90 seconds long, the key line word for word, and the speaker's name.
If it isn't in this window, set "found" to false.

Then answer two questions honestly; the answer is often "yes":
- "host": is the person making the point the show's host or interviewer? {host_hint}
  Hosts often talk for a minute or more, stating a view or a worry, to set up a question.
  Signs it is the host: the passage ends in a question to the guest, it says "as you were
  saying" or "a concern I have is", or the other person then replies to it.
- "ad": is the passage a sponsor read or advertisement (a product pitch, "try it at", a
  discount code, "this episode is brought to you by")?

Return JSON only: {{"found": true, "host": false, "ad": false, "start": "", "end": "", "speaker": "", "quote": ""}}
"""


def video_models(settings: dict) -> list[str]:
    """Gemini models only: a text fallback such as Cerebras can't see the video and
    would invent moments from the link alone."""
    # The bot's main writing model goes last, so a long episode doesn't use up its quota.
    models = [os.environ.get("VIDEO_GEMINI_MODEL"), settings.get("podcast_model")]
    models += settings.get("gemini_fallback_models") or []
    models += [os.environ.get("GEMINI_MODEL"), settings.get("gemini_model")]
    return list(dict.fromkeys(m for m in models if m and not m.startswith(nb.CEREBRAS_PREFIX)))


def request_body(prompt: str, video_id: str, start: int, end: int, fps: float = FRAMES_PER_SECOND,
                 temperature: float = 0.3, intro: int = 0) -> dict:
    """One window of the video and the prompt. With `intro`, the episode's opening comes
    first, so Gemini can see who introduces whom (the host) before judging the window."""
    generation = {"responseMimeType": "application/json", "temperature": temperature,
                  "maxOutputTokens": 8192, "mediaResolution": "MEDIA_RESOLUTION_LOW"}
    video = lambda s, e: {"fileData": {"fileUri": youtube_url(video_id)},
                          "videoMetadata": {"startOffset": f"{s}s", "endOffset": f"{e}s", "fps": fps}}
    parts = []
    if intro:
        parts += [{"text": "VIDEO 1: the episode's opening, where the host introduces the guest."},
                  video(0, intro), {"text": "VIDEO 2: the part to check."}]
    parts += [video(start, end), {"text": prompt}]
    return {"contents": [{"role": "user", "parts": parts}], "generationConfig": generation}


def thinking_config(model: str) -> dict:
    # Without low thinking the model's reasoning can use up the output budget and cut the JSON short.
    if model.startswith("gemini-3") or model.endswith("-latest"):
        return {"thinkingConfig": {"thinkingLevel": "LOW"}}
    return {}


def reply_json(response: requests.Response) -> dict:
    candidate = response.json()["candidates"][0]
    if candidate.get("finishReason") not in (None, "STOP"):
        raise ValueError(f"stopped early ({candidate.get('finishReason')})")
    text = "".join(p.get("text", "") for p in candidate["content"]["parts"] if not p.get("thought"))
    data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()))
    if not isinstance(data, dict):
        raise ValueError("unexpected JSON")
    return data


def watch_part(body: dict, api_key: str, models: list[str], post=requests.post, sleep=time.sleep) -> tuple[dict, str]:
    """One part of the episode -> (Gemini's JSON, model used). Waits out brief overloads."""
    problems = []
    for model in models:
        payload = {**body, "generationConfig": {**body["generationConfig"], **thinking_config(model)}}
        for wait in (*BUSY_WAITS, None):
            try:
                r = post(GEMINI_URL.format(model=model), json=payload, timeout=REQUEST_TIMEOUT,
                         headers={"x-goog-api-key": api_key})
            except requests.RequestException as e:
                problem = type(e).__name__
            else:
                if r.ok:
                    try:
                        return reply_json(r), model
                    except (KeyError, IndexError, TypeError, ValueError) as e:
                        problems.append(f"{model}: {e or 'incomplete response'}")
                        break
                problem = f"HTTP {r.status_code}"
                if r.status_code in (401, 403):
                    raise MomentsError("Gemini refused the API key.")
                if r.status_code not in nb.TRANSIENT_STATUS:
                    detail = ""
                    try:
                        detail = r.json().get("error", {}).get("message", "")[:200]
                    except ValueError:
                        pass
                    problems.append(f"{model}: {problem} {detail}".strip())
                    break   # 400 can be model-specific (unsupported setting), so try the next model
            if wait is None:
                problems.append(f"{model}: {problem}")
                break
            log.warning("Gemini %s busy (%s), retrying in %ss", model, problem, wait)
            sleep(wait)
    log.warning("Gemini failed: %s", "; ".join(problems))
    raise MomentsError("Gemini couldn't watch the episode right now (" + "; ".join(problems)[:300]
                       + "). Send the link again later.")


# ───────────────────────── checking the answer ─────────────────────────

def clean(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def check_moments(raw: dict, part: tuple[int, int], duration: int,
                  min_clip: int = MIN_CLIP, max_clip: int = MAX_CLIP) -> list[dict]:
    """Keep moments whose times are believable; drop the rest rather than guess."""
    start_part, end_part = part
    kept = []

    def reject(reason: str, item) -> None:
        log.info("rejected in %s-%s: %s (%s)", clock(start_part), clock(end_part), reason,
                 json.dumps(item, ensure_ascii=False)[:200])

    for item in (raw.get("moments") if isinstance(raw.get("moments"), list) else []):
        if not isinstance(item, dict):
            continue
        start, end = parse_clock(item.get("start")), parse_clock(item.get("end"))
        if start is None or end is None:
            reject("unreadable time", item)
            continue
        # Times given relative to the part instead of the full episode: shift them.
        if start_part and end < start_part and start + start_part < end_part:
            start, end = start + start_part, end + start_part
        if not (start_part - 30 <= start and end <= min(end_part + 60, duration) and start < end):
            reject("time outside the part", item)
            continue
        if not min_clip <= end - start <= max_clip:
            reject(f"{end - start} s long", item)
            continue
        quote, post = clean(item.get("quote"), 400), clean(item.get("post"), 400)
        if not quote or not post or nb.x_len(post) > nb.X_LIMIT:
            reject("missing quote or post, or post too long", item)
            continue
        if looks_like_ad(quote):
            reject("sponsor read", item)
            continue
        try:
            score = max(1, min(10, int(item.get("score", 0))))
        except (TypeError, ValueError):
            score = 1
        kept.append({"start": start, "end": end, "speaker": clean(item.get("speaker"), 80),
                     "quote": quote, "why": clean(item.get("why"), 200), "score": score, "post": post})
    return kept


def choose(moments: list[dict], keep: int = KEEP, in_order: bool = True) -> list[dict]:
    """The best-scoring moments that don't overlap, in episode order (or best first)."""
    chosen = []
    for moment in sorted(moments, key=lambda m: (-m["score"], m["start"])):
        if all(moment["end"] <= c["start"] or moment["start"] >= c["end"] for c in chosen):
            chosen.append(moment)
        if len(chosen) == keep:
            break
    return sorted(chosen, key=lambda m: m["start"]) if in_order else chosen


def credits(post: str, speaker: str) -> bool:
    """Does the draft name the person who actually speaks? (Surname match; unknown speaker passes.)"""
    surname = speaker.split()[-1].lower() if speaker.split() else ""
    return not surname or surname in GENERIC_SPEAKERS or surname in post.lower()


AD_WORDS = re.compile(r"\b(?:sponsor\w*|brought to you by|promo code|discount code|use code|"
                      r"try (?:it|\w+(?: \w+)?) (?:at|for free)|sign up at|free trial)\b"
                      r"|\b[a-z0-9-]+\.(?:com|ai|io|co)/[a-z0-9/-]*", re.I)


def looks_like_ad(text: str) -> bool:
    return bool(AD_WORDS.search(text))


def host_hint(episode: dict) -> str:
    """For a channel that looks like a person's name, tell Gemini that person is the host."""
    channel = episode.get("channel", "")
    words = channel.split()
    if 2 <= len(words) <= 3 and all(w[:1].isupper() for w in words) and not re.search(
            r"podcast|show|tv|media|news|space|labs?\b|ai\b|deepmind|research", channel, re.I):
        return f"The channel is named after its host, {channel}: what {words[0]} says is the host."
    return ""


def speaker_listed(speaker: str, episode: dict) -> bool:
    """Is the speaker's surname in the title or description? Unknown speakers pass."""
    surname = speaker.split()[-1].lower() if speaker.split() else ""
    if not surname or surname in GENERIC_SPEAKERS:
        return True
    return surname in (episode.get("title", "") + " " + episode.get("description", "")).lower()


def is_host(speaker: str, episode: dict) -> bool:
    """Shows named after their host (Dwarkesh Patel, Lex Fridman): that name is the host."""
    name = speaker.lower().strip()
    channel = re.sub(r"^the |\s+(podcast|show)$", "", episode.get("channel", "").lower().strip())
    return len(name) > 3 and name == channel


def fit_length(start: int, end: int, window: tuple[int, int]) -> tuple[int, int]:
    """Widen a short passage (often just the key line) to a clip of about TARGET_CLIP seconds,
    mostly after the line so the clip opens on it; cap a long one at MAX_CLIP - 10."""
    if end - start < 30:
        lead = 5
        start = max(window[0], start - lead)
        end = min(window[1], max(end, start + TARGET_CLIP))
        start = max(window[0], min(start, end - TARGET_CLIP))
    if end - start > MAX_CLIP - 10:
        end = start + MAX_CLIP - 10
    return start, end


def confirm(moment: dict, episode: dict, gemini_key: str, models: list[str], post, sleep) -> dict | None:
    """Rewatch a short window around the moment. The moment survives only if Gemini finds
    the point there, said by the guest; its times and quote are replaced by the closer look."""
    window = (max(0, moment["start"] - CHECK_MARGIN), min(episode["duration"], moment["end"] + CHECK_MARGIN))
    prompt = CHECK_PROMPT.format(title=episode["title"], channel=episode["channel"] or "YouTube",
                                 start=clock(window[0]), end=clock(window[1]),
                                 speaker=moment["speaker"] or "the guest", quote=moment["quote"],
                                 host_hint=host_hint(episode))
    intro = min(INTRO_SECONDS, episode["duration"])
    raw, _ = watch_part(request_body(prompt, episode["id"], *window, fps=CHECK_FPS, temperature=0,
                                     intro=intro if window[0] > intro else 0),
                        gemini_key, models, post, sleep)
    if raw.get("found") is not True:
        log.info("closer look at %s: not found (%s)", clock(moment["start"]), json.dumps(raw, ensure_ascii=False)[:300])
        return None
    speaker = clean(raw.get("speaker"), 80)
    if speaker.lower() in GENERIC_SPEAKERS:
        speaker = moment["speaker"]
    if speaker.lower() in GENERIC_SPEAKERS:
        # A guest worth clipping can be named; an unnamed speaker was the host in testing.
        log.info("closer look at %s: speaker can't be named", clock(moment["start"]))
        return None
    if raw.get("ad") is True or looks_like_ad(str(raw.get("quote", "")) + " " + moment["quote"]):
        log.info("closer look at %s: a sponsor read", clock(moment["start"]))
        return None
    if raw.get("host") is True or is_host(speaker, episode) or is_host(moment["speaker"], episode):
        log.info("closer look at %s: said by the host (%s)", clock(moment["start"]), speaker or "unnamed")
        return None
    found = check_moments({"moments": [{**raw, "speaker": speaker,
                                        "score": moment["score"], "post": moment["post"]}]},
                          window, episode["duration"], min_clip=1, max_clip=10**6)
    checked = []
    if found:
        start, end = fit_length(found[0]["start"], found[0]["end"], (window[0], min(window[1], episode["duration"])))
        padded = (start, end) != (found[0]["start"], found[0]["end"])
        checked = [{**found[0], "start": start, "end": end, "why": moment["why"], "padded": padded,
                    "credit_mismatch": not credits(moment["post"], found[0]["speaker"]),
                    "unlisted_speaker": not speaker_listed(found[0]["speaker"], episode)}] \
            if end - start >= MIN_CLIP else []
    if not checked:
        log.info("closer look at %s: unusable answer for window %s-%s (%s)", clock(moment["start"]),
                 clock(window[0]), clock(window[1]), json.dumps(raw, ensure_ascii=False)[:300])
    return checked[0] if checked else None


def find_moments(video_id: str, gemini_key: str, youtube_key: str | None, settings: dict,
                 post=requests.post, sleep=time.sleep) -> dict:
    episode = episode_info(video_id, youtube_key)
    models = video_models(settings)
    if not models:
        raise MomentsError("No Gemini model is configured.")
    found, used, failed = [], set(), 0
    bounds = parts(episode["duration"])
    for n, part in enumerate(bounds):
        if n:
            sleep(PAUSE_BETWEEN_PARTS)
        prompt = PROMPT.format(title=episode["title"], channel=episode["channel"] or "YouTube",
                               length=clock(episode["duration"]), start=clock(part[0]), end=clock(part[1]),
                               description=episode["description"] or "(none)", count=PER_PART)
        try:
            raw, model = watch_part(request_body(prompt, video_id, *part), gemini_key, models, post, sleep)
        except MomentsError:
            if len(bounds) == 1:
                raise
            failed += 1   # one busy part shouldn't throw away the others
            log.warning("part %s-%s failed; continuing", clock(part[0]), clock(part[1]))
            continue
        used.add(model)
        checked = check_moments(raw, part, episode["duration"], min_clip=15)   # the closer look widens short ones
        log.info("part %s-%s: %d moment(s) from %s, %d usable", clock(part[0]), clock(part[1]),
                 len(raw.get("moments") or []), model, len(checked))
        found += checked
    if failed == len(bounds):
        raise MomentsError("Gemini couldn't watch any part of the episode. Send the link again later.")
    confirmed, dropped = [], 0
    for moment in choose(found, keep=MAX_CHECKS, in_order=False):
        if len(confirmed) == KEEP:
            break
        sleep(PAUSE_BETWEEN_PARTS)
        try:
            checked = confirm(moment, episode, gemini_key, models, post, sleep)
        except MomentsError:
            checked = None
        if checked and all(checked["end"] <= c["start"] or checked["start"] >= c["end"] for c in confirmed):
            log.info("confirmed %s -> %s-%s", clock(moment["start"]), clock(checked["start"]), clock(checked["end"]))
            confirmed.append(checked)
        else:
            dropped += 1
            log.info("dropped %s-%s (%s): not confirmed on a closer look", clock(moment["start"]),
                     clock(moment["end"]), moment["quote"][:120])
    return {**episode, "moments": sorted(confirmed, key=lambda m: m["start"]), "models": sorted(used),
            "failed_parts": failed, "unconfirmed": dropped,
            "parts": len(bounds), "trimmed": episode["duration"] > MAX_EPISODE_SECONDS}


# ───────────────────────── Telegram ─────────────────────────

def render(result: dict) -> tuple[str, list[list[dict]]]:
    esc = html.escape
    vid = result["id"]
    lines = [f"🎙 <b>Podcast moments</b> · {esc(result['channel'])}",
             f"<i>{esc(result['title'])}</i> ({clock(result['duration'])})"]
    if result["trimmed"]:
        lines.append(f"⚠️ Only the first {clock(MAX_EPISODE_SECONDS)} were watched.")
    if result["failed_parts"]:
        lines.append(f"⚠️ {result['failed_parts']} of {result['parts']} part(s) couldn't be watched (Gemini busy).")
    if result.get("unconfirmed"):
        lines.append(f"{result['unconfirmed']} candidate(s) dropped: not found on a closer look.")
    if not result["moments"]:
        lines.append("\nNo strong clip-worthy moments found.")
    buttons = []
    for n, m in enumerate(result["moments"], 1):
        stamp = f'<a href="{esc(youtube_url(vid, m["start"]), quote=True)}">{clock(m["start"])}–{clock(m["end"])}</a>'
        who = f" · {esc(m['speaker'])}" if m["speaker"] else ""
        block = [f"\n<b>{n}.</b> {stamp} ({m['end'] - m['start']}s){who} · {m['score']}/10",
                 f"“{esc(m['quote'])}”"]
        if m["why"]:
            block.append(f"<i>{esc(m['why'])}</i>")
        if m.get("padded"):
            block.append("<i>Clip edges padded around the line: trim when you cut.</i>")
        if m.get("unlisted_speaker"):
            block.append(f"⚠️ <i>{esc(m['speaker'])} isn't named in the title or description; check who is speaking.</i>")
        if m.get("credit_mismatch"):
            block.append(f"⚠️ <i>The draft doesn't name {esc(m['speaker'])}; check who it credits.</i>")
        block.append(f"💭 {esc(m['post'])} <i>({nb.x_len(m['post'])}/280)</i>")
        if len("\n".join(lines + block)) > TELEGRAM_LIMIT - 300:
            break
        lines += block
        buttons.append({"text": f"✅ Post {n} on X", "url": nb.intent_url(m["post"])})
    lines.append("\n<i>Times and quotes are Gemini's reading of the video: tap a time to check "
                 "before you clip. Credit the show and link the full episode.</i>")
    keyboard = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    keyboard.append([{"text": "▶ Full episode", "url": youtube_url(vid)}])
    return "\n".join(lines)[:TELEGRAM_LIMIT], keyboard


# ───────────────────────── command line ─────────────────────────

def probe(video_id: str, gemini_key: str, youtube_key: str | None, settings: dict) -> int:
    """Watch only the first part and print the raw reply: checks the model, the
    request settings and how long a part takes, without sending anything."""
    episode = episode_info(video_id, youtube_key)
    part = parts(episode["duration"])[0]
    print(f"{episode['title']} | {episode['channel']} | {clock(episode['duration'])} | "
          f"{len(parts(episode['duration']))} part(s); watching {clock(part[0])}-{clock(part[1])}")
    prompt = PROMPT.format(title=episode["title"], channel=episode["channel"], length=clock(episode["duration"]),
                           start=clock(part[0]), end=clock(part[1]),
                           description=episode["description"] or "(none)", count=PER_PART)
    started = time.monotonic()
    raw, model = watch_part(request_body(prompt, video_id, *part), gemini_key, video_models(settings))
    print(f"model {model}, {time.monotonic() - started:.0f}s")
    print(json.dumps(raw, indent=2, ensure_ascii=False))
    for m in check_moments(raw, part, episode["duration"]):
        print(f"kept {clock(m['start'])}-{clock(m['end'])} {youtube_url(video_id, m['start'])}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="YouTube link to the episode")
    ap.add_argument("--print", action="store_true", dest="print_only", help="print; do not send")
    ap.add_argument("--probe", action="store_true", help="watch the first part only and print the raw reply")
    ap.add_argument("--clips", action="store_true", help="also cut and send a video clip per moment (stage 2)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = nb.load_config()
    settings = config["settings"]
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    gemini_key, youtube_key = os.environ.get("GEMINI_API_KEY"), os.environ.get("YOUTUBE_API_KEY")
    send = bool(token and chat_id) and not (args.print_only or args.probe)
    try:
        video_id = find_video_id(args.url)
        if not video_id:
            raise MomentsError("That doesn't look like a YouTube video link.")
        if not gemini_key:
            raise MomentsError("GEMINI_API_KEY is not set.")
        if args.probe:
            return probe(video_id, gemini_key, youtube_key, settings)
        result = find_moments(video_id, gemini_key, youtube_key, settings)
    except MomentsError as e:
        log.error("%s", e)
        if send:
            nb.send_telegram(token, chat_id, f"⚠️ No podcast moments for {html.escape(args.url)}: "
                                             f"{html.escape(str(e))}", [])
        return 2
    text, keyboard = render(result)
    if not send:
        print(text)
        return 0
    nb.send_telegram(token, chat_id, text, keyboard)
    log.info("podcast moments sent")
    if args.clips and result["moments"]:
        import pc_downloads
        import podcast_clips as pc
        if pc_downloads.enabled(config):      # the owner's PC downloads; a later run cuts and sends
            try:
                pc_downloads.ask("podcast", video_id, [pc.section_of(m) for m in result["moments"]], {"result": result})
                return 0
            except pc_downloads.StoreError as e:
                log.warning("couldn't leave the job for the PC (%s); downloading here", e)
        notify = lambda message: nb.send_telegram(token, chat_id, html.escape(message), [])
        if missing := pc.tools_ready():
            log.warning("no clips: missing %s", missing)
            notify(f"⚠️ No video clips: this machine is missing {missing}.")
        else:
            sent = pc.send_clips(result, token, chat_id, os.environ.get("YT_COOKIES_FILE"), notify)
            log.info("%d of %d clip(s) sent", sent, len(result["moments"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
