"""Budgeted public X reads via Monid. The Actions job pushes a reservation before spending."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

import newsbot as nb
import trending as tr

log = logging.getLogger("monid_x")
LEDGER = Path(__file__).resolve().parent / "state" / "monid_x.json"
CALL_MICROS = 556         # USD millionths. No floating-point budget arithmetic.
MONTH_MICROS = 400_000    # $0.40, equivalent to ₹50 at ₹125/USD
POST = "/twitter/post"
PROFILE = "/twitter/user_posts"
LIST = "/twitter/list_posts"
TRENDS = "/twitter/trending"
AI_EXTRA = re.compile(r"\b(codex|ollama|vllm|artificial intelligence|langchain|openrouter)\b", re.I)


def plan(cfg, slot):
    ids = list(dict.fromkeys(str(x) for x in cfg.get("x_lists", []) if re.fullmatch(r"[0-9]{1,20}", str(x))))[:5]
    if not ids or not cfg.get("monid_x"):
        return []
    if slot in ("check", "live", "retry"):
        return [(LIST, {"list_id": i}) for i in ids] + [(TRENDS, {"limit": 50})]
    if slot < 1:
        return []
    # Each list appears three times in ten slots, with three trend checks.
    pages = [(0, 1), (2,), (3, 4), (0, 1), (2,), (3,), (4, 0), (1, 2), (3,), (4,)]
    indices = pages[(slot - 1) % len(pages)]
    chosen = dict.fromkeys(ids[i % len(ids)] for i in indices)
    calls = [(LIST, {"list_id": value}) for value in chosen]
    if slot in (2, 6, 9):
        calls.append((TRENDS, {"limit": 50}))
    return calls


def reserve(cfg, slot, now, path):
    """Charge the whole slot to the local budget even when a later call times out."""
    calls = plan(cfg, slot)
    return reserve_reads(slot, len(calls), now, path)


def reserve_reads(slot, count, now, path):
    if count <= 0:
        return False
    day = now.astimezone(nb.IST).date().isoformat()
    month, stamp = day[:7], f"{day}/{slot}"
    ledger = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if ledger is None or ledger["month"] < month:
        ledger = {"month": month, "slots": {}}
    if ledger["month"] != month or stamp in ledger["slots"]:
        return False
    used = sum(ledger["slots"].values())
    charge = count * CALL_MICROS
    if used + charge > MONTH_MICROS:
        log.warning("Monid X monthly budget reached")
        return False
    ledger["slots"][stamp] = charge
    path.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    return True


def price_ok(endpoint):
    if endpoint not in (LIST, TRENDS, POST, PROFILE):
        return False
    offering = "everyinfra--" + endpoint.replace("/", "~")
    r = requests.get(f"https://api.monid.ai/odp/offerings/{offering}", timeout=10)
    r.raise_for_status()
    attrs = r.json()["attributes"]
    price = attrs["account_price"]
    shape_ok = (price["type"] == "metered" and price.get("unit") == "result"
                if endpoint == PROFILE else price["type"] == "fixed")
    return (attrs["provider"] == "everyinfra" and attrs["endpoint"] == endpoint
            and shape_ok and price["currency"] == "USD"
            and 0 <= Decimal(price["amount"]) * 1_000_000 <= CALL_MICROS)


def rows(value):
    """Unwrap provider response envelopes without treating embedded quotes as separate posts."""
    if isinstance(value, list):
        for row in value:
            if isinstance(row, dict):
                yield row
    elif isinstance(value, dict):
        if "text" in value or ("name" in value and not any(k in value for k in ("posts", "data", "trends", "items"))):
            yield value
            return
        for key in ("data", "post", "posts", "tweets", "trends", "results", "items", "result", "output"):
            if key in value:
                yield from rows(value[key])


def parse_post(row, now):
    text = nb.clean_text(str(row.get("text") or ""), 2000)
    if (not (tr.AI_WORDS.search(text) or AI_EXTRA.search(text)) or tr.BLOCKED.search(text)
            or any(row.get(k) for k in ("is_repost", "is_pinned", "possibly_sensitive", "protected"))):
        return None
    ident = str(row.get("id") or "")
    handle = str(row.get("author_username") or "").lstrip("@")
    if not re.fullmatch(r"[0-9]{1,20}", ident) or not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", handle):
        return None
    when = row.get("posted_at")
    age = tr.age_hours(when, now)
    if age is None:  # Some providers return a display date. The X post ID encodes UTC milliseconds.
        age = tr.age_hours((int(ident) >> 22) + 1288834974657, now)
    if age is None or not 0 <= age <= 24:
        return None
    likes, replies, reposts = (max(0, tr.to_int(row.get(k))) for k in ("like_count", "reply_count", "retweet_count"))
    score = likes + 4 * replies + 3 * reposts
    if score < 30:
        return None
    return {"snippet": text, "post": f"https://x.com/{handle}/status/{ident}", "likes": likes,
            "replies": replies, "reposts": reposts, "age": f"{round(age)}h old" if age >= 1 else "under 1h old",
            "heat": score / (age + 4) ** 0.6}


def read(endpoint, body, key, deadline, count=1):
    """Submit one reserved, price-checked read. Polling never submits a second order."""
    response = requests.post(f"{tr.MONID_API}/run", headers=tr.monid_headers(key),
                             json={"provider": "everyinfra", "endpoint": endpoint,
                                   "input": {"body": body}, "maxCost": count * CALL_MICROS / 1_000_000},
                             timeout=tr.HTTP_TIMEOUT, allow_redirects=False)
    return tr.monid_output(response, key, deadline)


def fetch(calls, key, now):
    """One request per reserved page. Never forward X credentials, log responses or retry a POST."""
    deadline = time.monotonic() + 75
    posts, trends = {}, {}
    checked = {}
    for endpoint, body in calls:
        if time.monotonic() >= deadline:
            break
        try:
            if endpoint not in checked:
                checked[endpoint] = price_ok(endpoint)
            if not checked[endpoint]:
                log.warning("Monid X price or endpoint changed, skipping %s", endpoint)
                continue
            output = read(endpoint, body, key, deadline)
            for row in rows(output):
                if endpoint == LIST:
                    post = parse_post(row, now)
                    if post:
                        posts[post["post"]] = {**post, "list": str(body["list_id"])}
                else:
                    name = nb.clean_text(str(row.get("name") or ""), 100)
                    if (tr.AI_WORDS.search(name) or AI_EXTRA.search(name)) and not tr.BLOCKED.search(name):
                        trends[name.casefold()] = {"name": name}
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError,
                InvalidOperation, OverflowError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            log.warning("Monid X %s unavailable (%s)", endpoint, status or type(exc).__name__)
            if getattr(exc, "stop", False):
                break
    log.info("Monid X: %d qualifying posts, %d AI trends", len(posts), len(trends))
    return {"talk": list(posts.values()), "trends": list(trends.values())[:5]}


def load(now, cfg, slot):
    key = os.environ.get("MONID_API_KEY", "").strip()
    if not key:
        return None, "⚠️ Monid needs MONID_API_KEY to read X."
    stamp = f"{now.astimezone(nb.IST).date()}/{slot}"
    calls = plan(cfg, slot)
    # Only the Actions step that successfully saved a NEW reservation gets this value.
    if not calls or os.environ.get("MONID_X_RESERVED") != stamp:
        log.info("No new Monid X reservation for this run. Skipping paid reads.")
        return None, ""
    ledger = tr.load_marker(LEDGER)
    if ledger.get("slots", {}).get(stamp) != len(calls) * CALL_MICROS:
        return None, "⚠️ Monid X budget reservation unavailable."
    signals = fetch(calls, key, now)
    return signals, "" if signals["talk"] else "⚠️ No qualifying X posts from Monid this batch."


def check(now, cfg):
    """Manual Actions diagnostic. Expose only counts and successful HTTP operations."""
    import hot_posts as hp
    reddit, _ = hp.load_reddit(now, cfg)
    signals, _ = load(now, cfg, "check")
    count = len((signals or {}).get("talk", []))
    print(f"::notice::Monid returned {len(reddit)} eligible Reddit threads and {count} eligible X posts.")
    if not reddit or not count:
        print("::error::Check the Monid key, balance, public lists, price checks and budget reservation.")
        return 1
    return 0


def prepare():
    import hot_posts as hp
    now = datetime.now(timezone.utc)
    cfg = hp.settings(nb.load_config())
    if sys.argv[1:] == ["--check"]:
        return check(now, cfg)
    if os.getenv("MODE") == "live-test":
        count, slot = 1, "live"
        day = now.astimezone(nb.IST).date().isoformat()
        marker = tr.load_marker(hp.MARKER_PATH)
        if f"{day}/live" in tr.load_marker(LEDGER).get("slots", {}) and marker.get("date") == day and marker.get("count") == 0:
            slot = "retry"
    elif os.getenv("MODE") == "monid-check":
        count, slot = 1, "check"
    else:
        count, slot = hp.posts_due(cfg, tr.load_marker(hp.MARKER_PATH), now)
    if count and os.getenv("MONID_API_KEY") and reserve(cfg, slot, now, LEDGER):
        print(f"{now.astimezone(nb.IST).date()}/{slot}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(prepare())
