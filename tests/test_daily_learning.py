import json
from datetime import UTC, datetime, timedelta

import pytest

import daily_learning as daily
import hot_posts as hp
import learning as ln
import monid_x as mx
import newsbot as nb
import trending as tr

NOW = datetime(2027, 1, 20, 2, 30, tzinfo=UTC)


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(ln, "PATH", tmp_path / "learning.json")
    monkeypatch.setattr(nb, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(ln, "POSTED_PATH", tmp_path / "x_posted.json")
    monkeypatch.setattr(ln.feedback, "FOLDER", tmp_path / "feedback")
    monkeypatch.setattr(mx, "LEDGER", tmp_path / "monid_x.json")
    return tmp_path


def test_recover_only_verified_deliveries_once(isolated):
    sent = {"topic": "Anthropic leadership changes", "ts": (NOW - timedelta(days=1)).isoformat()}
    draft = {"headline": sent["topic"], "ts": sent["ts"], "link_label": "💬 r/ClaudeAI"}
    tr.save_marker({"topics": [sent]}, isolated / "hot_posts.json")
    tr.save_marker({"x_drafts": {"a": draft, "other": {**draft, "ts": NOW.isoformat()}}}, nb.STATE_PATH)
    tr.save_marker(
        {"posts": {"a": {"id": "123", "status": "posted", "choice": "A", "at": sent["ts"]}}}, ln.POSTED_PATH
    )
    book = ln.update(NOW)
    assert list(book["topics"]) == ["a"] and ln.update(NOW) == book
    assert ln.table(book, NOW)[ln.FAVORITE][0] > 1.9
    assert not book["topics"]["a"]["posted"]["style"]


def test_specific_interest_and_related_slots():
    items = [{"title": "Anthropic board of directors", "signal": "20 replies", "place": "X", "from": "x"}]
    pick = hp.read_picks(
        {
            "picks": [
                {
                    "items": [1],
                    "topic": "Anthropic leadership",
                    "interests": ["corporate politics", "@user", {}, "unknown"],
                }
            ]
        },
        items,
    )[0]
    assert pick["interests"] == ["corporate politics"]
    pricing = {**pick, "interests": ["pricing"]}
    scores = {ln.FAVORITE: [2, 2], ("subject", "anthropic"): [1, 1]}
    assert ln.topic_score(pick, scores) > ln.topic_score(pricing, scores)
    ordered = ln.order_topics([pick, pricing], scores, 3)
    assert ordered[0]["pick"] == "related" and ordered[0]["interests"] == ["pricing"]
    assert ordered[1]["explore"] == "new"
    hot = {**pick, "items": [{**items[0], "heat": 75}]}
    assert ln.order_topics([pick, hot], scores, 9)[0]["explore"] == "rising"


def test_report_due_once_at_four_ist_and_never_queues(isolated, monkeypatch):
    monkeypatch.setattr(
        nb, "load_config", lambda: {"hot_posts": {"enabled": True, "learning": True, "daily_report": True}}
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "same")
    sent = []
    monkeypatch.setattr(daily.debates, "say", lambda *a, **kw: sent.append(a))
    ts = (NOW - timedelta(hours=10)).isoformat()
    tr.save_marker(
        {
            "topics": {
                "x": {"ts": ts, "pick": "learned", "tap_ts": ts, "tap": "skip", "about": [["subject", "A&B"]]}
            }
        },
        ln.PATH,
    )
    four = datetime(2027, 1, 20, 4, tzinfo=nb.IST).astimezone(UTC)
    daily.main(four - timedelta(minutes=1))
    assert daily.due(four)
    assert not sent
    daily.main(four)
    daily.main(four + timedelta(hours=1))
    assert len(sent) == 1 and sent[0][1] == "same"
    text = sent[0][2]
    assert "1 skipped" in text and "Down · A&amp;B" in text and "Waiting for two full weeks" in text


def test_settled_history_survives_expiration():
    book = {"topics": {}}
    for days in range(15, 1, -1):
        sent = NOW - timedelta(days=days)
        book["topics"][days] = {
            "ts": sent.isoformat(),
            "pick": "related",
            "about": [],
            "posted": {"at": sent.isoformat()} if days < 9 else None,
        }
        daily.snapshot(book, sent + timedelta(days=2))
    del book["topics"][15]
    assert "+100.0 percentage points" in daily.report(book, NOW.date(), daily.snapshot(book, NOW))


def test_all_profile_posts_join_by_id_without_saving_user_text():
    yesterday = NOW - timedelta(days=1)
    topic = {"posted": {"id": "2", "at": yesterday.isoformat()}, "about": [["interest", "pricing"]]}
    book = {"topics": {"a": topic}}
    counts = {"likes": 6, "reposts": 3, "replies": 1, "views": 900}
    rows = [(str(i), "private Claude leadership @name", counts) for i in range(25)]
    daily.summarize(book, rows + rows, NOW)
    day = book["audience"]["2027-01-19"]
    assert day["posts"] == 25 and day["matched"] == 1 and day["likes"] == 150
    assert day["usable"] == 25 and not day["partial"]
    assert "private" not in json.dumps(book) and "@name" not in json.dumps(book)
    assert ["interest", "pricing", 1, 0.01] in day["groups"]
    daily.summarize(book, [("1", "Claude", {"views": 0})], NOW)
    assert book["audience"]["2027-01-19"]["partial"] and not book["audience"]["2027-01-19"]["usable"]


def test_engagement_effect_is_small_and_requires_eight_measurements():
    topic = {
        "ts": NOW.isoformat(),
        "about": [["subject", "claude"]],
        "posted": {"id": "2", "at": NOW.isoformat()},
    }
    stats = {
        "checked": NOW.isoformat(),
        "usable": 7,
        "sum_rates": 0.4,
        "groups": [["subject", "claude", 1, 0.18]],
    }
    book = {"topics": {"a": topic}, "audience": {"2027-01-19": stats}}
    assert ln.score(("subject", "claude"), ln.table(book, NOW)) == 0.4
    stats["usable"] = 8
    assert 0.4 < ln.score(("subject", "claude"), ln.table(book, NOW)) < 0.5
    stats["groups"][0][3] = 0
    assert 0 < ln.score(("subject", "claude"), ln.table(book, NOW)) < 0.4


def test_preference_is_a_prior_not_a_fake_tap():
    book = {"topics": {}}
    assert ln.score(ln.FAVORITE, ln.ranking_scores(book, NOW)) == 0.4
    assert ln.table(book, NOW) == {}
    for i in range(4):
        book["topics"][i] = {"tap": "skip", "about": [ln.FAVORITE], "ts": NOW.isoformat()}
    assert ln.score(ln.FAVORITE, ln.ranking_scores(book, NOW)) < 0


def test_publication_and_interest_feedback_are_separate():
    book = {"topics": {}}
    counts = {"likes": 10, "replies": 3, "reposts": 2, "views": 300}
    daily.summarize(book, [(str(i), "Grok API pricing", counts) for i in range(9)], NOW)
    assert not book["topics"]
    text = daily.report(book, NOW.date())
    assert "9 posts" in text and "90 likes" in text and "0 matched" in text and "grok · pricing" in text
    assert "0 published through Queue" in text


def test_profile_outage_does_not_invent_zero_engagement_or_stop_report(isolated, monkeypatch):
    cfg = {"hot_posts": {"enabled": True, "learning": True, "daily_report": True, "profile_engagement": True}}
    monkeypatch.setattr(nb, "load_config", lambda: cfg)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "test")
    sent = []
    monkeypatch.setattr(daily.debates, "say", lambda *a, **kw: sent.append(a[2]))
    tr.save_marker(
        {"topics": {"a": {"ts": (NOW - timedelta(days=1)).isoformat(), "pick": "learned", "about": []}}},
        ln.PATH,
    )

    def broken(target):
        raise RuntimeError("private")

    monkeypatch.setattr(daily, "profile_posts", broken)
    daily.main(NOW)
    assert len(sent) == 1 and "profile unavailable" in sent[0] and "private" not in sent[0]
    assert not ln.load().get("audience")


def test_workflow_runs_report_only_on_normal_main_runs():
    import yaml

    steps = yaml.safe_load((nb.ROOT / ".github/workflows/newsbot.yml").read_text())["jobs"]["run"]["steps"]
    report = next(s for s in steps if s.get("name") == "Daily recommendation report")
    assert "refs/heads/main" in report["if"] and "normal" in report["if"]
    assert "live-test" not in report["if"] and "dry-run" not in report["if"]
    assert report["continue-on-error"] and "TELEGRAM_CHAT_ID" in report["env"]


def test_report_coverage_warning_on_missing_queue_id():
    book = {
        "topics": {
            "key": {
                "ts": (NOW - timedelta(days=1)).isoformat(),
                "pick": "learned",
                "about": [],
                "posted": {"id": "123", "at": (NOW - timedelta(days=1)).isoformat()},
            }
        }
    }
    daily.summarize(book, [], NOW)
    assert "partial coverage" in daily.report(book, NOW.date())


def test_monid_profiles_match_owner_across_pages(isolated, monkeypatch):
    stamp = "2027-01-20/engagement"
    monkeypatch.setenv("MONID_API_KEY", "test")
    monkeypatch.setenv("ENGAGEMENT_RESERVED", stamp)
    monkeypatch.delenv("PROFILE_USER", raising=False)
    monkeypatch.setattr(mx, "price_ok", lambda endpoint: True)
    tr.save_marker({"posts": {"x": {"id": "123", "status": "posted", "at": NOW.isoformat()}}}, ln.POSTED_PATH)
    tr.save_marker({"slots": {stamp: 41 * mx.CALL_MICROS}}, mx.LEDGER)

    def post(minutes, user="owner"):
        at = datetime(2027, 1, 18, 18, 30, tzinfo=UTC) + timedelta(minutes=minutes)
        return {
            "text": "test",
            "author_username": user,
            "id": str((int(at.timestamp() * 1000) - 1288834974657) << 22),
            "like_count": 7,
            "view_count": "1,000",
        }

    calls = []

    def read(endpoint, body, key, deadline, count=1):
        calls.append((endpoint, count))
        if endpoint == mx.POST:
            return {"data": {"text": "a", "id": "123", "author_username": "owner"}}
        assert body["username"] == "owner" and count == 20
        if "page_token" not in body:
            return {
                "posts": [dict(post(-4), is_pinned=True), post(1440), post(1439), post(300, "other")],
                "next_page_token": "next",
            }
        assert body["page_token"] == "next"
        return {"data": {"posts": [post(i) for i in range(10, -2, -1)]}}

    monkeypatch.setattr(mx, "read", read)
    rows, partial = daily.profile_posts(NOW.date() - timedelta(days=1))
    assert not partial and len(rows) == 12 and sum(n for _, n in calls) == 41
    assert rows[0][2] == {"views": 1000, "likes": 7}
    monkeypatch.delenv("ENGAGEMENT_RESERVED")
    with pytest.raises(ValueError):
        daily.profile_posts(NOW.date() - timedelta(days=1))
    assert len(calls) == 3


def test_profile_reservation_cannot_repeat_or_exceed_remaining_funds(isolated, monkeypatch, capsys):
    cfg = {
        "hot_posts": {
            "enabled": True,
            "learning": True,
            "daily_report": True,
            "profile_engagement": True,
            "monid_x": True,
        }
    }
    monkeypatch.setattr(nb, "load_config", lambda: cfg)
    monkeypatch.setenv("MONID_API_KEY", "not-real")
    monkeypatch.delenv("PROFILE_USER", raising=False)
    tr.save_marker({"posts": {"key": {"status": "posted", "id": "123"}}}, ln.POSTED_PATH)
    monkeypatch.setattr(mx, "MONTH_MICROS", mx.CALL_MICROS * 32)
    daily.reserve(NOW)
    daily.reserve(NOW)
    daily.reserve(NOW + timedelta(days=1))
    assert capsys.readouterr().out.strip() == "2027-01-20/engagement"
    assert tr.load_marker(mx.LEDGER)["slots"] == {"2027-01-20/engagement": 21 * mx.CALL_MICROS}


def test_monid_metered_profile_price_must_match_per_result(monkeypatch):
    from types import SimpleNamespace

    price = {"amount": "0.000556", "type": "metered", "currency": "USD", "unit": "result"}
    data = {"attributes": {"provider": "everyinfra", "endpoint": mx.PROFILE, "account_price": price}}
    monkeypatch.setattr(
        mx.requests, "get", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    )
    assert mx.price_ok(mx.PROFILE)
    price["amount"] = "0.000557"
    assert not mx.price_ok(mx.PROFILE)
    price.update(amount="0.000556", unit="second")
    assert not mx.price_ok(mx.PROFILE)


def test_discovery_budget_is_protected_before_profile_scans(isolated, monkeypatch):
    monkeypatch.setenv("MONID_API_KEY", "fake")
    monkeypatch.setenv("PROFILE_USER", "test")
    cfg = nb.load_config()["hot_posts"]
    assert cfg["profile_engagement"] and cfg["daily_report"]
    days_left = 31 - NOW.day
    future = days_left * 18 + sum(len(mx.plan(cfg, i)) for i in range(4, 11))
    monkeypatch.setattr(mx, "MONTH_MICROS", (future + 19) * mx.CALL_MICROS)
    daily.reserve(NOW)
    assert not mx.LEDGER.exists()
    monkeypatch.setattr(mx, "MONTH_MICROS", (future + 20) * mx.CALL_MICROS)
    daily.reserve(NOW)
    assert tr.load_marker(mx.LEDGER)["slots"] == {"2027-01-20/engagement": 20 * mx.CALL_MICROS}
