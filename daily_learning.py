"""Daily Telegram learning report. Only the main scheduled workflow may reserve Monid reads."""

import calendar
import html
import os
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import requests

import debates
import learning as ln
import monid_x as mx
import newsbot as nb
import trending as tr


class NoReservation(ValueError):
    pass


def page_token(output):
    if isinstance(output, dict):
        if output.get("next_page_token"):
            return output["next_page_token"]
        for k in ("data", "result", "output", "meta"):
            token = page_token(output.get(k))
            if token:
                return token


def profile_posts(target):
    """Only call after a fresh reservation has been pushed. Never save the handle."""
    key = os.environ["MONID_API_KEY"]
    today = target + timedelta(days=1)
    stamp = f"{today}/engagement"
    if os.getenv("ENGAGEMENT_RESERVED") != stamp:
        raise NoReservation("No daily reservation")
    ledger = tr.load_marker(mx.LEDGER)
    budget = ledger["slots"][stamp] // mx.CALL_MICROS
    username = os.getenv("PROFILE_USER", "").lstrip("@")
    deadline = time.monotonic() + 85
    if not username:
        posts = tr.load_marker(ln.POSTED_PATH).get("posts", {}).values()
        confirmed = [
            p for p in posts if p.get("status") == "posted" and re.fullmatch("[0-9]{1,20}", str(p.get("id")))
        ]
        last = max(confirmed, key=lambda p: p["at"])
        ident = str(last["id"])
        if budget < 1 or not mx.price_ok(mx.POST):
            raise ValueError("Price unavailable")
        output = mx.read(mx.POST, {"id": ident}, key, deadline)
        username = next(r["author_username"] for r in mx.rows(output) if str(r.get("id")) == ident)
        budget -= 1
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", username) or not mx.price_ok(mx.PROFILE):
        raise ValueError("Profile unavailable")
    records, cursors = [], set()
    body = {"username": username, "limit": 20}
    while budget >= 20 and time.monotonic() < deadline:
        output = mx.read(mx.PROFILE, body, key, deadline, count=20)
        budget -= 20
        older = False
        for row in mx.rows(output):
            if (
                row.get("is_repost")
                or str(row.get("author_username", "")).lstrip("@").lower() != username.lower()
            ):
                continue
            ident = str(row.get("id") or "")
            if not re.fullmatch(r"[0-9]{1,20}", ident):
                continue
            day = datetime.fromtimestamp(((int(ident) >> 22) + 1288834974657) / 1000, nb.IST).date()
            if day < target and not row.get("is_pinned"):
                older = True
            if day == target:
                counts = {}
                for metric, field in (
                    ("views", "view_count"),
                    ("likes", "like_count"),
                    ("reposts", "retweet_count"),
                    ("replies", "reply_count"),
                ):
                    raw = str(row.get(field, "")).replace(",", "")
                    if raw.isdigit() and len(raw) <= 16:
                        counts[metric] = int(raw)
                records.append((ident, row.get("text") or "", counts))
        cursor = page_token(output)
        if older:
            # Only release pages we know were never requested. Failures stay reserved.
            if budget:
                ledger["slots"][stamp] -= budget * mx.CALL_MICROS
                tr.save_marker(ledger, mx.LEDGER)
            return records, False
        if not cursor or cursor in cursors:
            break
        cursors.add(cursor)
        body["page_token"] = cursor
    return records, True


def summarize(book, rows, now, partial=False):
    """Rows are yesterday's own posts. Keep totals and grouped rates, never a profile timeline."""
    target = now.astimezone(nb.IST).date() - timedelta(days=1)
    posted = {str(t["posted"]["id"]): t for t in book["topics"].values() if t.get("posted")}
    expected = {k for k, t in posted.items() if ln.when(t["posted"]["at"]).astimezone(nb.IST).date() == target}
    totals, groups, seen = Counter(), {}, set()
    for ident, text, counts in rows:
        if ident in seen:
            continue
        seen.add(ident)
        totals["posts"] += 1
        topic = posted.get(ident)
        if topic:
            totals["matched"] += 1
        for metric in ("likes", "replies", "reposts", "views"):
            if counts.get(metric) is not None:
                totals[metric] += counts[metric]
        if not counts.get("views") or any(counts.get(m) is None for m in ("likes", "replies", "reposts")):
            continue
        # Smooth tiny view counts and cap outliers before they affect the account baseline.
        rate = min(1, (counts["likes"] + counts["replies"] + counts["reposts"]) / (counts["views"] + 100))
        totals["usable"] += 1
        totals["sum_rates"] += rate
        features = (
            topic["about"]
            if topic
            else ln.features(
                {"subject": ln.infer_subject(text), "interests": ln.interests([], text), "items": []}
            )
        )
        for kind, value in features:
            if kind in ("subject", "interest", "focus"):
                group = groups.setdefault((kind, value), [0, 0.0])
                group[0] += 1
                group[1] += rate
    day = {
        k: totals[k]
        for k in ("posts", "matched", "likes", "replies", "reposts", "views", "usable", "sum_rates")
    }
    day.update(
        checked=now.isoformat(),
        partial=partial or bool(expected - seen),
        groups=[[kind, name, n, total] for (kind, name), (n, total) in sorted(groups.items())],
    )
    audience = book.setdefault("audience", {})
    audience[str(target)] = day
    book["audience"] = {k: v for k, v in audience.items() if k > str(target - timedelta(days=30))}


def snapshot(book, now):
    """Keep counts after ignored topics expire, without retaining individual records longer."""
    today = now.astimezone(nb.IST).date()
    history = book.setdefault("settled", {})
    for age in range(2, 14):
        target = today - timedelta(days=age)
        rows = [t for t in book["topics"].values() if ln.when(t["ts"]).astimezone(nb.IST).date() == target]
        if rows:
            history[str(target)] = [len(rows), sum(bool(t.get("posted")) for t in rows)]
    book["settled"] = {k: v for k, v in history.items() if k >= str(today - timedelta(days=15))}
    scores = ln.table(book, now)
    return {
        f"{kind}/{name}": round(ln.score((kind, name), scores), 3)
        for kind, name in scores
        if kind in ("interest", "focus", "style", "subject")
    }


def report(book, today, current=None):
    """Use delivery dates for conversion, and event dates for the feedback recap."""

    def day(ts):
        return ln.when(ts).astimezone(nb.IST).date()

    yesterday = today - timedelta(days=1)
    topics = list(book["topics"].values())
    sent = [t for t in topics if day(t["ts"]) == yesterday]
    published = [t for t in topics if t.get("posted") and day(t["posted"]["at"]) == yesterday]
    tapped = [t for t in topics if t.get("tap") and day(t.get("tap_ts")) == yesterday]
    taps = Counter(t["tap"] for t in tapped)
    lines = [
        f"🧠 <b>What your bot learned · {yesterday:%d %b} IST</b>",
        f"{len(sent)} cards delivered · {len(published)} published through Queue",
        f"{taps['more']} more · {taps['skip']} skipped · {taps['weak']} weak drafts",
    ]
    if sent:
        mix = Counter(t.get("explore") or t["pick"] for t in sent)
        lines.append("Mix · " + ", ".join(f"{n} {label}" for label, n in mix.items()))

    def labels(group):
        counts = Counter()
        for t in group:
            for kind in ("focus", "interest", "subject", "category", "source"):
                names = [v for k, v in t["about"] if k == kind]
                if names:
                    counts.update(names)
                    break
        return ", ".join(html.escape(name) for name, _ in counts.most_common(3))

    for title, group in (
        ("Published", published),
        ("Requested more", [t for t in tapped if t["tap"] == "more"]),
        ("Downranked by skips", [t for t in tapped if t["tap"] == "skip"]),
    ):
        names = labels(group)
        if names:
            lines.append(f"<b>{title}</b> · {names}")
    if not published and not taps["more"] and not taps["skip"]:
        lines.append("No new topic preferences yesterday. Ignored cards stay neutral.")

    # Compare similar maturity windows. Exclude yesterday as its queue may still be posting.
    def week(offset):
        return [t for t in topics if offset <= (today - day(t["ts"])).days < offset + 7]

    def settled_rate(start):
        counts = [
            book.get("settled", {}).get(str(today - timedelta(days=age))) for age in range(start, start + 7)
        ]
        if all(counts):
            return sum(pair[1] for pair in counts) / sum(pair[0] for pair in counts)

    if current:
        previous = book.get("previous_scores", {})
        changes = [(value - previous.get(name, 0), name.split("/", 1)[1]) for name, value in current.items()]
        lines += ["", "<b>Preference changes</b>" if previous else "<b>Initial preferences</b>"]
        before = len(lines)
        for direction, label in ((1, "Up"), (-1, "Down")):
            moved = sorted(
                ((direction * d, name) for d, name in changes if direction * d >= 0.03), reverse=True
            )
            if moved:
                lines.append(label + " · " + ", ".join(html.escape(name) for _, name in moved[:3]))
        if len(lines) == before:
            lines.append("No substantial movement.")
    recent = week(2)
    latest, prior = settled_rate(2), settled_rate(9)
    lines += ["", "<b>Cards published via Queue</b>"]
    if sent:
        lines.append(f"Yesterday’s cards so far · {sum(bool(t.get('posted')) for t in sent)}/{len(sent)}")
    if latest is not None and prior is not None:
        lines.append(
            f"Last 7 settled days {latest:.0%} vs previous 7 {prior:.0%} "
            f"({100 * (latest - prior):+.1f} percentage points)"
        )
    else:
        lines.append("Waiting for two full weeks of settled data to compare.")
    for label, kinds in (("Personalized", ("learned", "related")), ("Wildcard", ("wildcard",))):
        group = [t for t in recent if t["pick"] in kinds]
        if group:
            lines.append(f"{label} · {sum(bool(t.get('posted')) for t in group)}/{len(group)}")

    history = book.get("audience", {})
    day_stats = history.get(str(yesterday))
    if day_stats:
        coverage = " · partial coverage" if day_stats["partial"] else ""
        lines += [
            "",
            f"<b>X profile · {day_stats['posts']} posts{coverage}</b>",
            f"{day_stats['matched']} matched to Telegram · {day_stats['usable']} with complete metrics",
            (
                f"{day_stats['likes']} likes · {day_stats['replies']} replies · "
                f"{day_stats['reposts']} reposts · {day_stats['views']:,} views"
            ),
        ]
        groups = [
            (total / n, kind == "focus", name, n)
            for kind, name, n, total in day_stats["groups"]
            if kind in ("interest", "focus") and total
        ]
        if groups:
            _, _, name, n = max(groups)
            lines.append(f"Highest response per view (smoothed) · {html.escape(name)} ({n} posts)")
        usable = sum(day["usable"] for day in history.values())
        lines.append(
            f"Audience signal active · {usable} measurements"
            if usable >= 8
            else f"Audience baseline · {usable}/8 complete measurements"
        )
    elif book.get("profile_error") == "unreserved":
        lines += ["", "X metrics skipped · no budget reservation. Discovery scans take priority."]
    elif book.get("profile_error"):
        lines += ["", "X profile unavailable today. No engagement inferred."]
    return "\n".join(lines)


def reserve(now):
    cfg = nb.load_config()["hot_posts"]
    if not (due(now) and cfg.get("monid_x") and cfg.get("profile_engagement") and os.getenv("MONID_API_KEY")):
        return
    today = now.astimezone(nb.IST).date()
    if not os.getenv("PROFILE_USER") and not tr.load_marker(ln.POSTED_PATH).get("posts"):
        return
    extra = 0 if os.getenv("PROFILE_USER") else 1
    # Keep enough budget for the remaining scheduled discovery calls.
    remaining = calendar.monthrange(today.year, today.month)[1] - today.day
    pages = [len(mx.plan(cfg, i)) for i in range(1, len(cfg.get("times_ist", [])) + 1)]
    future = remaining * sum(pages) + sum(
        n
        for n, clock in zip(pages, cfg.get("times_ist", []))
        if clock > now.astimezone(nb.IST).strftime("%H:%M")
    )
    ledger = tr.load_marker(mx.LEDGER)
    used = sum(ledger.get("slots", {}).values()) if ledger.get("month") == str(today)[:7] else 0
    available = (mx.MONTH_MICROS - used) // mx.CALL_MICROS - future
    for n in (60, 40, 20):
        if n + extra > available:
            continue
        if mx.reserve_reads("engagement", n + extra, now, mx.LEDGER):
            print(f"{today}/engagement")
            break


def due(now):
    cfg = nb.load_config().get("hot_posts", {})
    local = now.astimezone(nb.IST)
    return bool(
        cfg.get("enabled")
        and cfg.get("learning")
        and cfg.get("daily_report")
        and local.hour >= 4
        and ln.load().get("reported") != str(local.date())
    )


def main(now):
    if not due(now):
        return
    today = now.astimezone(nb.IST).date()
    book = ln.update(now)
    book.pop("profile_error", None)
    if nb.load_config()["hot_posts"].get("profile_engagement"):
        try:
            rows, partial = profile_posts(today - timedelta(days=1))
            summarize(book, rows, now, partial)
        except Exception as exc:  # noqa: BLE001 - isolates provider failures and redacts payloads
            book["profile_error"] = "unreserved" if isinstance(exc, NoReservation) else "unavailable"
            print(f"Skipping profile update ({type(exc).__name__})")
    current = snapshot(book, now)
    yesterday = str(today - timedelta(days=1))
    if book.get("audience", {}).get(yesterday, {}).get("posts") or any(
        ln.when(t["ts"]).astimezone(nb.IST).date() < today for t in book["topics"].values()
    ):
        try:
            text = report(book, today, current)
            debates.say(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"], text, quiet=True)
        except (nb.TelegramError, requests.RequestException) as exc:
            if isinstance(exc, nb.TelegramError) or nb.never_sent(exc):
                tr.save_marker(book, ln.PATH)
                raise SystemExit("Daily report failed before delivery") from None
            print("Daily report delivery uncertain, avoiding duplicate")
        book["previous_scores"] = current
    book["reported"] = str(today)
    tr.save_marker(book, ln.PATH)


if __name__ == "__main__":
    now = datetime.now(UTC)
    if sys.argv[1:] == ["--reserve"]:
        reserve(now)
        raise SystemExit(0)
    if sys.argv[1:] == ["--due"]:
        raise SystemExit(0 if due(now) else 1)
    main(now)
