"""Podcast clips (stage 2): cut each podcast moment into an X-ready video with subtitles.

For every moment podcast_moments.py found, this downloads just that part of the
YouTube video (with a margin), transcribes it with word timings, moves the edges
to sentence boundaries, burns in subtitles and sends the MP4 to Telegram with its
draft post. The text message with all moments is always sent first, so a failed
clip never loses them.

  python podcast_clips.py --url URL --start 1053 --end 1090      cut one clip locally
                                                                 (prints the file path)

Needs yt-dlp, ffmpeg/ffprobe and faster-whisper (requirements-clips.txt). YouTube
blocks downloads from GitHub's servers unless the request carries cookies from a
signed-in account: set YT_COOKIES_FILE to a cookies.txt (see PODCAST_MOMENTS.md).
"""
import argparse
import difflib
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

log = logging.getLogger("podcast_clips")

MARGIN = 15                 # seconds downloaded either side of a moment, for snapping
SNAP_RANGE = 10             # how far an edge may move to reach a sentence boundary
MIN_LEN, MAX_LEN = 25, 100  # seconds, after snapping
HEIGHT = 720
TELEGRAM_VIDEO_LIMIT = 49_000_000   # bots may upload up to 50 MB
CAPTION_LIMIT = 1024
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base.en")
QUOTE_MATCH_MIN = 0.6       # share of the quote's words found in the clip's transcript
PROVIDED: Path | None = None   # folder of sections the PC already downloaded (pc_downloads.py)
DOWNLOAD_TIMEOUT = 240     # a stalled download is retried once; a normal one takes 1-2 min


class ClipError(Exception):
    """A failure whose message is safe to show in Telegram."""


class SignInRequired(ClipError):
    """YouTube refused the download without (valid) cookies."""


class RateLimited(ClipError):
    """YouTube is refusing downloads for a while: HTTP 429, or "This content isn't available"
    (with HTTP 403) for a video that downloaded fine minutes earlier, which is YouTube's
    newer way of saying the same. Seen 2026-12-16 after three runs within an hour."""


# ───────────────────────── download ─────────────────────────

def yt_dlp_command(video_id: str, start: float, end: float, out: Path, cookies: str | None,
                   whole: bool = False) -> list[str]:
    """One section at 720p, or with `whole` the full video at up to 1080p (launch_demos.py)."""
    cmd = [sys.executable, "-m", "yt_dlp", "--no-progress", "--no-playlist",
           "--js-runtimes", "node", "--merge-output-format", "mp4", "-o", str(out)]
    if cookies:
        cmd += ["--cookies", cookies]
    link = f"https://www.youtube.com/watch?v={video_id}"
    if whole:   # res counts the shorter side, so vertical videos get 1080 x 1920
        return cmd + ["-S", "res:1080,ext:mp4:m4a", link]
    cmd += ["-f", f"bv*[height<={HEIGHT}][ext=mp4]+ba[ext=m4a]/bv*[height<={HEIGHT}]+ba/b[height<={HEIGHT}]/b",
           # No --force-keyframes-at-cuts: it re-encodes during the download (slow on a runner).
           # The section may then start a few seconds early; snapping to sentences absorbs that.
           "--download-sections", f"*{start:.0f}-{end:.0f}"]
    return cmd + [link]


def download(video_id: str, start: float, end: float, workdir: Path, cookies: str | None, run=subprocess.run,
             whole: bool = False) -> Path:
    """Download one section. Downloads sometimes stall (in testing, the same section took 67 s
    in one run and over 7 minutes in another), so a stalled one is started again once."""
    if PROVIDED:
        ready = PROVIDED / f"section-{int(start)}.mp4"
        if not ready.exists():
            raise ClipError("Your PC couldn't download this part.")
        return Path(shutil.copy(ready, workdir))
    try:
        return download_once(video_id, start, end, workdir, cookies, run, whole)
    except DownloadStalled:
        log.warning("download stalled; trying once more")
        for leftover in workdir.glob(f"section-{int(start)}*"):
            leftover.unlink(missing_ok=True)
        try:
            return download_once(video_id, start, end, workdir, cookies, run, whole)
        except DownloadStalled as e:
            raise ClipError("The download stalled twice.") from e


class DownloadStalled(ClipError):
    pass


def download_once(video_id: str, start: float, end: float, workdir: Path, cookies: str | None, run,
                  whole: bool = False) -> Path:
    out = workdir / f"section-{int(start)}.mp4"
    began = time.monotonic()
    try:
        done = run(yt_dlp_command(video_id, start, end, out, cookies, whole), capture_output=True, text=True,
                   timeout=DOWNLOAD_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        output = (e.stderr or e.output or b"")
        output = output.decode(errors="replace") if isinstance(output, bytes) else output
        log.warning("yt-dlp timed out; last output: %s", " | ".join(output.strip().splitlines()[-6:])[:600])
        raise DownloadStalled("The download took too long.") from e
    notes = [line for line in (done.stderr or "").splitlines() if "WARNING" in line or "challenge" in line]
    log.info("yt-dlp finished in %.0fs (exit %s)%s", time.monotonic() - began, done.returncode,
             "; " + " | ".join(notes)[:600] if notes else "")
    if done.returncode != 0 or not out.exists():
        output = (done.stderr or done.stdout or "")
        if re.search(r"HTTP Error 429|Too Many Requests", output):
            raise RateLimited("YouTube is rate-limiting downloads right now (HTTP 429)")
        if re.search(r"content isn.t available", output, re.I):
            raise RateLimited("YouTube is blocking downloads for now (\"This content isn't available\")")
        error = output.strip().splitlines()
        last = next((line for line in reversed(error) if "ERROR" in line), error[-1] if error else "no output")
        log.warning("yt-dlp failed: %s", last[:300])
        if re.search(r"sign in|not a bot|cookies", last, re.I):
            raise SignInRequired("YouTube asked to sign in" + (" (the cookies may have expired)" if cookies else ""))
        raise ClipError(f"The download failed: {last[:200]}")
    return out


def probe(path: Path, run=subprocess.run) -> dict:
    done = run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                "-of", "json", str(path)], capture_output=True, text=True)
    data = json.loads(done.stdout or "{}")
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    return {"duration": float(data.get("format", {}).get("duration", 0) or 0),
            "width": int(video.get("width", 0) or 0), "height": int(video.get("height", 0) or 0)}


# ───────────────────────── words, edges and quote ─────────────────────────

_model = None


def audio_samples(path: Path, run=subprocess.run):
    """16 kHz mono float samples, decoded by ffmpeg. (faster-whisper's own decoder breaks
    whenever its PyAV dependency changes its API, as it did in November 2026.)"""
    import numpy as np
    done = run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
               capture_output=True)
    if done.returncode != 0 or not done.stdout:
        raise ClipError("Couldn't read the clip's audio.")
    return np.frombuffer(done.stdout, dtype=np.float32)


def transcribe(path: Path) -> list[dict]:
    """Words with times (seconds from the start of the file). Don't give the model the title as
    an initial_prompt to help with names: in testing that silently lost 24 s of narration."""
    global _model
    if _model is None:
        from faster_whisper import WhisperModel   # heavy import; only on the clip path
        _model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    segments, _ = _model.transcribe(audio_samples(path), word_timestamps=True, vad_filter=True, beam_size=1)
    return [{"start": w.start, "end": w.end, "text": w.word.strip()}
            for segment in segments for w in (segment.words or []) if w.word.strip()]


SENTENCE_END = re.compile(r"[.?!][\"'”’)]*$")


def snap(words: list[dict], start: float, end: float, min_len: float = MIN_LEN, max_len: float = MAX_LEN,
         reach: float = SNAP_RANGE) -> tuple[float, float]:
    """Move start to the first word of a sentence and end to the last word of one,
    each within `reach` seconds; keep the clip min_len-max_len long."""
    if not words:
        return start, end
    starts = [w["start"] for i, w in enumerate(words) if i == 0 or SENTENCE_END.search(words[i - 1]["text"])]
    ends = [w["end"] for w in words if SENTENCE_END.search(w["text"])]

    def nearest(options, target):
        near = [t for t in options if abs(t - target) <= reach]
        return min(near, key=lambda t: abs(t - target)) if near else None

    new_start = nearest(starts, start)
    new_end = nearest([t for t in ends if t > (new_start if new_start is not None else start) + min_len], end)
    s = start if new_start is None else max(0.0, new_start - 0.15)
    e = end if new_end is None else new_end + 0.35
    if not min_len <= e - s <= max_len:
        return start, end
    return s, e


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().replace("’", "'"))


FILLERS = {"uh", "um", "like", "you", "know", "i", "mean", "so", "yeah", "the", "a", "and"}


def quote_match(quote: str, words: list[dict], start: float, end: float) -> float:
    """Share of the quote's meaningful words that are said, in order, inside the clip."""
    said = [t for w in words if start - 1 <= w["start"] <= end + 1 for t in tokens(w["text"])]
    wanted = [t for t in tokens(quote) if t not in FILLERS]
    if not wanted:
        return 1.0
    said = [t for t in said if t not in FILLERS]
    matcher = difflib.SequenceMatcher(None, wanted, said, autojunk=False)
    return sum(block.size for block in matcher.get_matching_blocks()) / len(wanted)


# ───────────────────────── subtitles and cutting ─────────────────────────

def caption_lines(words: list[dict], start: float, end: float, max_words: int = 4, max_gap: float = 0.6) -> list[dict]:
    """Short caption chunks with times relative to the clip start."""
    chunks, current = [], []
    for w in (w for w in words if w["end"] > start and w["start"] < end):
        if current and (len(current) == max_words or w["start"] - current[-1]["end"] > max_gap
                        or SENTENCE_END.search(current[-1]["text"])):
            chunks.append(current)
            current = []
        current.append(w)
    if current:
        chunks.append(current)
    lines = []
    for n, chunk in enumerate(chunks):
        s = max(0.0, chunk[0]["start"] - start)
        e = min(end, chunk[-1]["end"]) - start
        if n + 1 < len(chunks):   # hold the line until the next one starts, if that's soon
            e = max(e, min(chunks[n + 1][0]["start"] - start, e + 0.5))
        lines.append({"start": s, "end": max(e, s + 0.3), "text": " ".join(w["text"] for w in chunk)})
    return lines


def ass_time(t: float) -> str:
    cs = int(round(t * 100))
    h, rest = divmod(cs, 360000)
    m, rest = divmod(rest, 6000)
    s, cs = divmod(rest, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_file(lines: list[dict], width: int, height: int, size: int = 0) -> str:
    size = size or max(28, height // 14)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,{max(2, size // 12)},1,2,40,40,{height // 9},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = [f"Dialogue: 0,{ass_time(l['start'])},{ass_time(l['end'])},Default,,0,0,0,,"
              + l["text"].replace("\\", "").replace("{", "(").replace("}", ")") for l in lines]
    return head + "\n".join(events) + "\n"


def cut(section: Path, start: float, end: float, subtitles: Path, out: Path, crf: int = 23,
        run=subprocess.run) -> Path:
    # Escape the path for ffmpeg's filter syntax (matters on Windows: C\:/...).
    sub = str(subtitles).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(section), "-t", f"{end - start:.2f}",
           "-vf", f"scale=-2:{HEIGHT}:flags=lanczos,ass='{sub}'",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
    done = run(cmd, capture_output=True, text=True)
    if done.returncode != 0 or not out.exists():
        raise ClipError(f"ffmpeg failed: {(done.stderr or '').strip()[-200:]}")
    return out


def section_of(moment: dict) -> tuple[float, float]:
    """The part of the video to download for a moment."""
    return max(0, moment["start"] - MARGIN), moment["end"] + MARGIN


def make_clip(video_id: str, moment: dict, workdir: Path, cookies: str | None) -> dict:
    """Download, snap, subtitle and cut one moment. Returns the clip's details."""
    section_start, section_end = section_of(moment)
    section = download(video_id, section_start, section_end, workdir, cookies)
    info = probe(section)
    words = transcribe(section)
    target = (moment["start"] - section_start, min(moment["end"] - section_start, info["duration"]))
    start, end = snap(words, *target)
    match = quote_match(moment["quote"], words, start, end)
    lines = caption_lines(words, start, end)
    width = round(info["width"] * HEIGHT / info["height"] / 2) * 2 if info["height"] else 1280
    subtitles = workdir / f"subs-{int(section_start)}.ass"
    subtitles.write_text(ass_file(lines, width, HEIGHT), encoding="utf-8")
    out = cut(section, start, end, subtitles, workdir / f"clip-{int(moment['start'])}.mp4")
    if out.stat().st_size > TELEGRAM_VIDEO_LIMIT:
        out = cut(section, start, end, subtitles, out.with_name(out.stem + "-small.mp4"), crf=30)
    if out.stat().st_size > TELEGRAM_VIDEO_LIMIT:
        raise ClipError("The clip is too big for Telegram even at lower quality.")
    return {"path": out, "start": section_start + start, "end": section_start + end, "width": width,
            "height": HEIGHT, "quote_match": match, "transcript": " ".join(w["text"] for w in words
                                                                          if start <= w["start"] <= end)}


# ───────────────────────── Telegram ─────────────────────────

def clip_caption(n: int, moment: dict, clip: dict, episode: dict, clock) -> str:
    esc = html.escape
    who = esc(moment["speaker"]) if moment["speaker"] else "Speaker unknown"
    lines = [f"🎬 <b>{n}.</b> {who} · {clock(clip['start'])}–{clock(clip['end'])} "
             f"({clip['end'] - clip['start']:.0f}s)",
             f"💭 {esc(moment['post'])}",
             f"<i>Credit: {esc(episode['channel'])}, full episode linked below.</i>",
             "⚠️ <i>Check who is speaking before you post.</i>"]
    if clip["quote_match"] < QUOTE_MATCH_MIN:
        lines.append("⚠️ <i>The quote wasn't clearly heard in this clip; watch it first.</i>")
    return "\n".join(lines)[:CAPTION_LIMIT]


def send_video(token: str, chat_id: str, clip: dict, caption: str, buttons: list[list[dict]]) -> None:
    import newsbot as nb
    with open(clip["path"], "rb") as video:
        r = nb.telegram_post(f"https://api.telegram.org/bot{token}/sendVideo", timeout=180, data={
            "chat_id": chat_id, "caption": caption, "parse_mode": "HTML", "supports_streaming": "true",
            "width": clip["width"], "height": clip["height"], "duration": int(clip["end"] - clip["start"]),
            "reply_markup": json.dumps({"inline_keyboard": buttons})},
            files={"video": (clip["path"].name, video, "video/mp4")})
    if not r.ok:
        raise ClipError(f"Telegram didn't accept the video (HTTP {r.status_code}).")


def send_clips(result: dict, token: str, chat_id: str, cookies: str | None, notify) -> int:
    """Make and send a clip per moment. Returns how many were sent. A sign-in refusal stops
    early (every clip would fail the same way) and is reported once."""
    import podcast_moments as pm
    import newsbot as nb
    sent, problems = 0, []
    with tempfile.TemporaryDirectory(prefix="clips-") as tmp:
        for n, moment in enumerate(result["moments"], 1):
            try:
                clip = make_clip(result["id"], moment, Path(tmp), cookies)
                buttons = [[{"text": "✅ Post on X", "url": nb.intent_url(moment["post"])},
                            {"text": "▶ At this point", "url": pm.youtube_url(result["id"], clip["start"])}]]
                send_video(token, chat_id, clip, clip_caption(n, moment, clip, result, pm.clock), buttons)
                sent += 1
                log.info("clip %d sent: %s-%s, quote match %.2f", n, pm.clock(clip["start"]),
                         pm.clock(clip["end"]), clip["quote_match"])
            except SignInRequired as e:
                notify(f"⚠️ No video clips: {e}. Add or refresh the YT_COOKIES secret "
                       "(see PODCAST_MOMENTS.md). The moments above are still usable.")
                return sent
            except RateLimited as e:
                # Every further download would fail too, and retrying makes the limit worse.
                notify(f"⚠️ Clips stopped after {sent} of {len(result['moments'])}: {e}. "
                       "Send the episode link to the bot again in an hour or two to get them.")
                return sent
            except ClipError as e:
                problems.append(f"{n}: {e}")
                log.warning("clip %d failed: %s", n, e)
            except Exception as e:   # one broken clip must not lose the others
                problems.append(f"{n}: unexpected {type(e).__name__}")
                log.exception("clip %d failed unexpectedly", n)
            finally:
                for leftover in Path(tmp).glob("*"):
                    leftover.unlink(missing_ok=True)
    if problems:
        notify("⚠️ Some clips couldn't be made: " + "; ".join(problems)[:500])
    return sent


def tools_ready() -> str:
    """'' when everything needed is installed, else what's missing."""
    missing = [tool for tool in ("ffmpeg", "ffprobe", "node") if not shutil.which(tool)]
    for module in ("yt_dlp", "faster_whisper"):
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
    return ", ".join(missing)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--start", type=float, required=True)
    ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--quote", default="")
    ap.add_argument("--out", default=".", help="folder for the finished clip")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    import podcast_moments as pm
    video_id = pm.find_video_id(args.url)
    if not video_id:
        ap.error("not a YouTube link")
    if missing := tools_ready():
        log.error("missing: %s", missing)
        return 1
    workdir = Path(tempfile.mkdtemp(prefix="clip-"))
    clip = make_clip(video_id, {"start": args.start, "end": args.end, "quote": args.quote}, workdir,
                     os.environ.get("YT_COOKIES_FILE"))
    final = Path(args.out) / clip["path"].name
    shutil.move(clip["path"], final)
    print(f"{final}  {pm.clock(clip['start'])}-{pm.clock(clip['end'])}  quote match {clip['quote_match']:.2f}  "
          f"{final.stat().st_size / 1e6:.1f} MB")
    print(clip["transcript"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
