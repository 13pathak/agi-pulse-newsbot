#!/usr/bin/env python3
"""X reader: what the AI people on your X timeline are sharing, and the AI trends X shows you.

It runs on your own PC, never on GitHub Actions. It drives your installed Brave with a
browser profile of its own that you log in to once (`--login`). It opens X the way a
person would (Home, both tabs, then Explore), scrolls a little and keeps what X's own
pages load. It sends no requests of its own to X, signs nothing and never posts, likes
or follows. So when X changes its private API, nothing here breaks: only the reading of
the page data (`parse`) might need a look, and the run says so when it finds nothing.

It keeps little: the links shared on your timeline with how much attention they got,
short snippets of the most-discussed AI posts and the AI trends X shows you. Protected
accounts' posts and ads are left out. That goes to a file on this PC and to the
X_SIGNALS repository secret, which What's hot reads (trending.py). Secrets are encrypted
and masked in the public run logs; nothing is committed to the public repo. See X_READER.md.

  python x_signals.py --login     open the reader's browser to log in to X (once)
  python x_signals.py             read X, save the signals and upload them
  python x_signals.py --check     read X and print what was found; uploads nothing
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit


def crash() -> None:
    """Writes a crash to the reader's log: the scheduled run has no window to show it in."""
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "agi-pulse-newsbot"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "x_signals.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} CRASH\n{traceback.format_exc()}")


try:
    import trending as tr
except Exception:
    if __name__ == "__main__":
        crash()
    raise

log = logging.getLogger("x_signals")

ROOT = Path(__file__).resolve().parent
LOCAL = tr.X_LOCAL_FILE.parent          # outside OneDrive: the login must not sync to the cloud
PROFILE = LOCAL / "x-profile"           # the reader's own browser profile (its X session lives here)
LOG_PATH = LOCAL / "x_signals.log"
DUMP_DIR = LOCAL / "dump"
SECRET = "X_SIGNALS"
VERSION = 1
MAX_POST_AGE = timedelta(hours=36)      # older posts aren't "what people are talking about"
MAX_BYTES = 40_000                      # GitHub secrets hold at most 48 KB
TEXT_CHARS = 700                        # of a post's text: hot_posts.py writes from it
TALK = 30                               # posts without a link that are kept
LOGIN_WAIT = 600                        # seconds the login window waits for you
NON_LINKS = re.compile(r"^(?:[\w-]+\.)*(?:x\.com|twitter\.com|t\.co|pic\.twitter\.com|pbs\.twimg\.com)$", re.I)
TECH_CONTEXT = re.compile(r"\b(tech\w*|science|ai|artificial intelligence|computing|programming|software)\b", re.I)


# ───────────────────────── reading X's page data ─────────────────────────
# Walks the JSON for objects that look like posts or trends instead of following fixed
# paths, because the paths are what X keeps moving.

def walk(node):
    """Every dict inside `node`, depth first."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


def first(node, key: str):
    """The first value of `key` anywhere inside `node`, or None."""
    for d in walk(node):
        if key in d:
            return d[key]
    return None


# A post's text, time and counts are in `legacy` in X's older page data, and since December 2026
# in `details` and `counts` (X then renamed a few more keys). Both are read.

def is_post(d: dict) -> bool:
    return bool(d.get("rest_id")) and any(isinstance(d.get(part), dict) and "full_text" in d[part]
                                          for part in ("details", "legacy"))


def to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def post_time(raw) -> str:
    try:
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):   # milliseconds
            return datetime.fromtimestamp(raw / 1000, timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return ""
    try:
        return datetime.strptime(str(raw), "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc).isoformat()
    except ValueError:
        return ""


def read_post(d: dict) -> dict:
    legacy, details, user_node = d.get("legacy") or {}, d.get("details") or {}, d.get("core") or {}
    counts = {**legacy, **(d.get("counts") or {})}
    user = next((u for u in walk(user_node) if u.get("screen_name")), {})
    note = d.get("note_tweet") or {}    # long posts keep their full text here
    text = first(note, "text") if note else None
    links = [u["expanded_url"] for u in walk([legacy.get("entities"), d.get("url_entities"), note])
             if isinstance(u.get("expanded_url"), str)]
    return {"id": str(d["rest_id"]), "handle": str(user.get("screen_name") or ""),
            "protected": first(user_node, "protected") is True,
            "text": str(text if isinstance(text, str) else details.get("full_text") or legacy.get("full_text") or ""),
            "links": list(dict.fromkeys(links)),
            "likes": to_int(counts.get("favorite_count")), "reposts": to_int(counts.get("retweet_count")),
            "replies": to_int(counts.get("reply_count")), "quotes": to_int(counts.get("quote_count")),
            "views": to_int((d.get("views") or {}).get("count")),
            "at": post_time(details.get("created_at_ms") or legacy.get("created_at")), "sharers": set()}


def is_trend(d: dict) -> bool:
    if not isinstance(d.get("name"), str) or not d["name"].strip():
        return False
    return ("trend_metadata" in d or "trendMetadata" in d
            or "TimelineTrend" in (d.get("itemType"), d.get("__typename")))


def read_trend(d: dict) -> dict:
    meta = d.get("trend_metadata") or d.get("trendMetadata") or {}
    posts = meta.get("meta_description") or meta.get("metaDescription") or ""
    context = meta.get("domain_context") or meta.get("domainContext") or ""
    return {"name": d["name"].strip(), "posts": str(posts), "context": str(context), "hook": "", "id": ""}


def is_story(d: dict) -> bool:
    """One of X's own AI-written topic stories ("AiTrend"): a headline, a one-line hook
    and how many posts it draws on."""
    core = d.get("core")
    return d.get("__typename") == "AiTrend" and isinstance(core, dict) and isinstance(core.get("name"), str)


def read_story(d: dict) -> dict:
    core, count = d["core"], to_int(d.get("post_count"))
    return {"name": core["name"].strip(), "posts": f"{count:,} posts" if count else "",
            "context": str(core.get("category") or ""), "hook": snippet(str(core.get("hook") or ""), 240),
            "id": str(d.get("rest_id") or "")}


def add_trend(trends: dict, trend: dict) -> None:
    """The same trend seen twice (a story card on Explore and its story) is one, with
    whatever either one said."""
    if not trend["name"]:
        return
    known = trends.setdefault(trend["name"].casefold(), trend)
    for key, value in trend.items():
        if value and not known.get(key):
            known[key] = value


def parse(responses: list[dict]) -> dict:
    """Posts and trends from captured responses ({"op": name, "data": json}). A post
    seen on a Home timeline or a list or community pinned there is marked `home`; reposts add the reposter as a sharer."""
    posts, trends, ads = {}, {}, set()
    for response in responses:
        op = str(response.get("op") or "").casefold()
        home = "home" in op or ("timeline" in op and ("list" in op or "community" in op))
        for d in walk(response.get("data")):
            if "promotedMetadata" in d:        # an ad and everything inside it
                ads.update(str(p["rest_id"]) for p in walk(d) if is_post(p))
            if is_trend(d):
                add_trend(trends, read_trend(d))
            elif is_story(d):
                add_trend(trends, read_story(d))
            if not is_post(d):
                continue
            post = read_post(d)
            legacy = d.get("legacy") or {}
            repost_of = legacy.get("retweeted_status_results") or legacy.get("retweeted_status_result")
            if repost_of:                       # the original is walked on its own
                original = next((p for p in walk(repost_of) if is_post(p)), None)
                if original and post["handle"]:
                    posts.setdefault(str(original["rest_id"]), {"sharers": set(), "home": False})
                    posts[str(original["rest_id"])]["sharers"].add(post["handle"])
                continue
            known = posts.get(post["id"]) or {}
            post["sharers"] |= known.get("sharers") or set()
            post["home"] = home or bool(known.get("home"))
            for key in ("likes", "reposts", "replies", "quotes", "views"):
                post[key] = max(post[key], to_int(known.get(key)))
            posts[post["id"]] = post
    found = [p for p in posts.values() if p.get("text") and p["id"] not in ads]
    return {"posts": found, "trends": list(trends.values()), "ads": len(ads)}


# ───────────────────────── what to keep ─────────────────────────

def snippet(text: str, limit: int = 200) -> str:
    text = re.sub(r"https?://\S+", "", html.unescape(text))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def outside_links(post: dict) -> list[str]:
    keep = []
    for url in post["links"]:
        host = urlsplit(url).netloc.split("@")[-1].split(":")[0]
        if url.startswith(("http://", "https://")) and host and not NON_LINKS.match(host):
            keep.append(url)
    return keep


def attention(post: dict) -> int:
    return post["likes"] + 3 * post["reposts"] + 2 * post["replies"] + 2 * post["quotes"]


def distil(parsed: dict, now: datetime) -> dict:
    """The small summary What's hot reads: shared links, AI talk and AI trends."""
    posts = [p for p in parsed["posts"] if not p["protected"] and p["handle"]]
    fresh = [p for p in posts
             if not p["at"] or now - datetime.fromisoformat(p["at"]) <= MAX_POST_AGE]
    timeline = [p for p in fresh if p.get("home")] or fresh   # Home pages only, if they were read

    def about_ai(text: str) -> bool:
        return bool(tr.AI_WORDS.search(text)) and not tr.BLOCKED.search(text)

    # One entry per thing shared: a post's links (a repo, its model and a demo) belong
    # together, and so do posts sharing any of the same links. Links are kept without
    # tracking parameters (tr.normalize_url), so no share token leaves the PC.
    links: dict[str, dict] = {}
    alias: dict[str, str] = {}
    for post in timeline:
        keys = list(dict.fromkeys(tr.normalize_url(url) for url in outside_links(post)))
        if not keys:
            continue
        home_key = next((alias[k] for k in keys if k in alias), keys[0])
        group = links.setdefault(home_key, {"url": home_key, "also": [], "posts": [], "sharers": set()})
        for key in keys:
            alias.setdefault(key, home_key)
            if key != group["url"] and key not in group["also"]:
                group["also"].append(key)
        if all(p["id"] != post["id"] for p in group["posts"]):
            group["posts"].append(post)
        group["sharers"] |= {post["handle"], *post["sharers"]}
    shared = []
    for group in links.values():
        texts = " ".join([group["url"], *(p["text"] for p in group["posts"])])
        if not about_ai(texts):
            continue
        top = max(group["posts"], key=attention)
        shares = len(group["sharers"])
        shared.append({"url": group["url"], "also": group["also"][:4], "shares": shares,
                       "handles": sorted(group["sharers"])[:3],
                       "likes": sum(p["likes"] for p in group["posts"]),
                       "reposts": sum(p["reposts"] for p in group["posts"]),
                       "replies": sum(p["replies"] for p in group["posts"]),
                       "snippet": snippet(top["text"], TEXT_CHARS), "post": f"https://x.com/{top['handle']}/status/{top['id']}",
                       "at": max((p["at"] for p in group["posts"]), default=""),
                       "score": sum(attention(p) for p in group["posts"]) + 300 * (shares - 1)})
    shared.sort(key=lambda item: -item["score"])

    talk = sorted((p for p in timeline if not outside_links(p) and about_ai(p["text"])), key=lambda p: -attention(p))
    trends = [t for t in parsed["trends"]
              if about_ai(f"{t['name']} {t.get('hook') or ''}") or TECH_CONTEXT.search(t["context"])]
    note = ("" if not posts else "" if parsed["trends"] else
            "No trends were found on Explore: X may have changed that page.")
    return {"v": VERSION, "at": now.isoformat(), "status": "ok" if posts else "empty",
            "note": note if posts else "X's pages loaded but no posts were found in them: X may have changed its page data.",
            "links": shared[:25],
            "talk": [{"handle": p["handle"], "snippet": snippet(p["text"], TEXT_CHARS), "likes": p["likes"],
                      "reposts": p["reposts"], "replies": p["replies"], "at": p["at"],
                      "post": f"https://x.com/{p['handle']}/status/{p['id']}"}
                     for p in talk[:TALK]],
            "trends": trends[:15],
            "counts": {"posts": len(posts), "timeline": len(timeline), "trends_seen": len(parsed["trends"]),
                       "ads_left_out": parsed.get("ads", 0)}}


def fit(signals: dict, limit: int = MAX_BYTES) -> dict:
    """Drops the least-discussed entries until the JSON fits a GitHub secret."""
    signals = json.loads(json.dumps(signals))
    while len(dumps(signals).encode("utf-8")) > limit:
        longest = max(("talk", "links", "trends"), key=lambda key: len(signals.get(key) or []))
        if not signals.get(longest):
            break
        signals[longest].pop()
    return signals


def dumps(signals: dict) -> str:
    return json.dumps(signals, ensure_ascii=False, separators=(",", ":"))


def failure(status: str, note: str, now: datetime, previous: dict | None) -> dict:
    """What to upload when a read failed. Keeps a good read from the last day, with the
    problem noted, so one bad run doesn't cost the day's X data."""
    if previous and previous.get("status") == "ok":
        try:
            if now - datetime.fromisoformat(previous["at"]) < timedelta(days=1):
                return {**previous, "warning": status, "note": note}
        except (KeyError, TypeError, ValueError):
            pass
    return {"v": VERSION, "at": now.isoformat(), "status": status, "note": note}


# ───────────────────────── the browser ─────────────────────────

def browser_path() -> str | None:
    """Brave, wherever it is installed (or X_READER_BROWSER); None means Microsoft Edge."""
    for path in [os.environ.get("X_READER_BROWSER") or "",
                 *(str(Path(base) / "BraveSoftware/Brave-Browser/Application/brave.exe")
                   for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                                os.environ.get("LOCALAPPDATA")) if base),
                 "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", "/usr/bin/brave-browser"]:
        if path and Path(path).is_file():
            return path
    return None


def open_browser(playwright, visible: bool):
    """The reader's own profile in a normal, visible browser window (off screen unless
    `visible`): a headless browser is easier for a site to tell apart from a person."""
    PROFILE.mkdir(parents=True, exist_ok=True)
    args = ["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check",
            "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling", "--window-size=1280,900"]
    if not visible:
        args.append("--window-position=-32000,-32000")
    options = {"user_data_dir": str(PROFILE), "headless": False, "no_viewport": True,
               "ignore_default_args": ["--enable-automation"], "args": args}
    path = browser_path()
    if path:
        options["executable_path"] = path
    else:
        options["channel"] = "msedge"
    return playwright.chromium.launch_persistent_context(**options)


def has_session(context) -> bool:
    """Logged in to X? Looks only at cookie names, never their values."""
    return any(cookie["name"] == "auth_token" for cookie in context.cookies("https://x.com"))


def pause(page, low: float = 1.5, high: float = 3.5) -> None:
    """Waits like a reader would. Playwright's own wait, so the page's responses keep
    arriving meanwhile (time.sleep would hold them up)."""
    page.wait_for_timeout(random.uniform(low, high) * 1000)


def scroll(page, times: int) -> None:
    page.mouse.move(random.randint(560, 720), random.randint(380, 520))   # over the timeline, not the menu
    for _ in range(times):
        page.mouse.wheel(0, random.randint(650, 1100))
        pause(page, 1.2, 3.2)


def page_data(url: str) -> bool:
    """Is this one of X's own data calls (and not one that hands out a login token)? X moved them from x.com/i/api/... to api.x.com by
    12 December 2026, and the reader, which knew only the old address, found nothing for weeks."""
    parts = urlsplit(url)
    host = parts.netloc.casefold()
    ours = host in ("x.com", "twitter.com") or host.endswith((".x.com", ".twitter.com"))
    return ours and ("/graphql/" in parts.path or "/i/api/" in parts.path) and "jwt" not in parts.path.casefold()


def op_name(url: str) -> str:
    """"HomeLatestTimeline" from .../graphql/<id>/HomeLatestTimeline?variables=..."""
    path = urlsplit(url).path
    return path.rstrip("/").rsplit("/", 1)[-1]


def blocked(page) -> str:
    """"logged_out" or "locked" when X shows a login or verification page instead."""
    url = page.url
    if "/account/access" in url or "/i/palm-liveness" in url or "/account/suspended" in url:
        return "locked"
    if "/login" in url or "/i/flow/" in url or "/logout" in url:
        return "logged_out"
    return ""


def click_tab(page, name: str) -> bool:
    tab = page.get_by_role("tab", name=re.compile(rf"^\s*{re.escape(name)}\s*$", re.I))
    try:
        if tab.count():
            tab.first.click(timeout=5000)
            return True
    except Exception as e:   # a missing or renamed tab only means fewer posts
        log.info("no %r tab: %s", name, type(e).__name__)
    return False


def pinned_tabs(page) -> list[str]:
    """The names of the lists (or communities) pinned next to For you and Following, at most two."""
    try:
        names = [name.strip() for name in page.get_by_role("tab").all_inner_texts()]
    except Exception as e:
        log.info("no tabs read: %s", type(e).__name__)
        return []
    return [name for name in names if name and name.casefold() not in ("for you", "following")][:2]


def collect(visible: bool = False) -> tuple[str, list[dict]]:
    """Reads Home (For you, Following and pinned tabs) and Explore. Returns a status ("ok",
    "logged_out" or "locked") and the captured responses."""
    from playwright.sync_api import sync_playwright

    captured: list[dict] = []

    def keep(response):
        try:
            if page_data(response.url) and response.request.resource_type in ("xhr", "fetch"):
                captured.append({"op": op_name(response.url), "data": response.json()})
        except Exception:     # not JSON, or the page moved on: nothing to keep
            pass

    with sync_playwright() as playwright:
        context = open_browser(playwright, visible)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.on("response", keep)
            if not has_session(context):
                return "logged_out", []
            page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=45_000)
            pause(page, 4, 7)
            if status := blocked(page):
                return status, []
            log.info("navigator.webdriver: %s", page.evaluate("navigator.webdriver"))
            scroll(page, random.randint(4, 6))
            # Following, then the lists or communities pinned to Home; without one, For you again.
            for tab in ("Following", *(pinned_tabs(page) or ["For you"])):
                if click_tab(page, tab):
                    pause(page, 3, 5)
                    scroll(page, random.randint(4, 6))
            for explore in ("for-you", "trending"):
                page.goto(f"https://x.com/explore/tabs/{explore}", wait_until="domcontentloaded", timeout=45_000)
                pause(page, 4, 6)
                scroll(page, 2)
            return blocked(page) or "ok", captured
        finally:
            context.close()


def login() -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        context = open_browser(playwright, visible=True)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            if has_session(context):
                page.goto("https://x.com/home")
                print("The reader is already logged in to X. Close the window when you're done.")
            else:
                page.goto("https://x.com/login")
                print("Log in to X in the window that opened. It waits up to 10 minutes.")
            deadline = time.time() + LOGIN_WAIT
            while time.time() < deadline and not has_session(context):
                page.wait_for_timeout(2000)
            if not has_session(context):
                print("Not logged in. Run this again when you're ready.")
                return 1
            page.wait_for_timeout(5000)   # let X finish setting up the session
            print("Logged in. The reader will use this session from now on.")
            return 0
        except Exception as e:   # the window was closed mid-way
            if "closed" in str(e).lower():
                return 0
            raise
        finally:
            try:
                context.close()
            except Exception:
                pass


# ───────────────────────── saving ─────────────────────────

def load_previous() -> dict | None:
    try:
        return json.loads(tr.X_LOCAL_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_local(signals: dict) -> None:
    LOCAL.mkdir(parents=True, exist_ok=True)
    tr.X_LOCAL_FILE.write_text(json.dumps(signals, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def upload(signals: dict) -> bool:
    """Stores the signals as the repository's X_SIGNALS secret with the GitHub CLI."""
    try:
        done = subprocess.run(["gh", "secret", "set", SECRET], input=dumps(signals).encode("utf-8"),
                              cwd=ROOT, capture_output=True, timeout=90,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # no console flash
    except (OSError, subprocess.TimeoutExpired) as e:
        log.error("upload failed: %s (is the GitHub CLI installed and logged in?)", e)
        return False
    if done.returncode:
        log.error("upload failed: %s", done.stderr.decode("utf-8", "replace").strip()[:300])
        return False
    return True


def dump(responses: list[dict]) -> None:
    """Raw responses for checking the parser, kept on this PC only."""
    DUMP_DIR.mkdir(parents=True, exist_ok=True)
    for n, response in enumerate(responses):
        (DUMP_DIR / f"{n:02d}-{response['op'][:60]}.json").write_text(
            json.dumps(response["data"], ensure_ascii=False), encoding="utf-8")
    log.info("raw responses saved in %s", DUMP_DIR)


def report(signals: dict) -> str:
    lines = [f"status: {signals['status']}" + (f" ({signals.get('warning')})" if signals.get("warning") else ""),
             *([f"note: {signals['note']}"] if signals.get("note") else []),
             f"counts: {signals.get('counts')}", "", "Links shared on your timeline:"]
    lines += [f"  {item['shares']} sharer(s), {item['likes']} likes  {item['url']}\n    {item['snippet']}"
              for item in signals.get("links") or []] or ["  (none)"]
    lines += ["", "AI talk without a link:"]
    lines += [f"  @{item['handle']} ({item['likes']} likes): {item['snippet']}"
              for item in signals.get("talk") or []] or ["  (none)"]
    lines += ["", "AI trends:"]
    lines += [f"  {item['name']}  {item['posts']}  {item['context']}" + (f"\n    {item['hook']}" if item.get("hook") else "")
              for item in signals.get("trends") or []] or ["  (none)"]
    return "\n".join(lines)


def setup_logging() -> None:
    LOCAL.mkdir(parents=True, exist_ok=True)
    if LOG_PATH.exists() and LOG_PATH.stat().st_size > 1_000_000:
        LOG_PATH.replace(LOG_PATH.with_suffix(".old.log"))
    handlers: list[logging.Handler] = [logging.FileHandler(LOG_PATH, encoding="utf-8")]
    if sys.stderr:   # pythonw (the scheduled task) has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def playwright_ready() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--login", action="store_true", help="open the reader's browser to log in to X")
    ap.add_argument("--check", action="store_true", help="read X and print what was found; upload nothing")
    ap.add_argument("--dump", action="store_true", help=f"also save X's raw responses in {DUMP_DIR}")
    ap.add_argument("--visible", action="store_true", help="show the browser window while reading")
    ap.add_argument("--no-upload", action="store_true", help="save on this PC only")
    args = ap.parse_args(argv)
    setup_logging()
    if not playwright_ready():
        log.error("Playwright is missing: pip install -r requirements-x.txt")
        return 2
    if args.login:
        return login()

    now = datetime.now(timezone.utc)
    started = time.time()
    try:
        status, responses = collect(visible=args.visible or args.check)
    except Exception as e:   # the browser wouldn't start, X didn't load, ...
        status, responses = "error", []
        log.error("reading X failed: %s", e)
        note = f"The X reader failed: {type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}"
    else:
        note = {"logged_out": "The X reader is logged out of X.",
                "locked": "X wants the reader's account to prove it's a person."}.get(status, "")
    if args.dump and responses:
        dump(responses)
    if status == "ok" and not responses:   # pages opened but nothing came through: the capture, not X's data
        status, note = "no_data", ("X's pages opened but the reader captured nothing from them: "
                                   "run python x_signals.py --check --dump to look.")
    if status == "ok":
        signals = fit(distil(parse(responses), now))
    else:
        signals = failure(status, note, now, load_previous())
    log.info("read X in %.0fs: status %s, %d responses, counts %s", time.time() - started,
             signals.get("warning") or signals["status"], len(responses), signals.get("counts"))
    if args.check:
        sys.stdout.buffer.write((report(signals) + "\n").encode("utf-8"))
        return 0 if status == "ok" else 1
    if status == "ok":   # the last good read, kept for a failed run to fall back on
        save_local(signals)
    if not args.no_upload and upload(signals):
        log.info("uploaded as the %s secret", SECRET)
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        crash()
        sys.exit(1)
