"""The story queue Arena leaderboards use; all external services are faked."""
from copy import deepcopy
from datetime import timedelta

import pytest

from test_newsbot import CONFIG, NOW, Resp, candidate
import newsbot


def pick(number, importance=8, urgency="routine", age=0, category="news", **extra):
    item = candidate("Publisher", number, category, published=NOW - timedelta(hours=age))
    return {"item": item, "related": [], "importance": importance, "urgency": urgency,
            "headline": item["title"], "post": f"Factual announcement {number}.", **extra}


def state():
    return {"seen": {}, "covered": [], "pending": []}


def test_important_backlog_beats_routine_new_story_but_breaking_news_wins():
    queue = state()
    settings = CONFIG["settings"]
    newsbot.enqueue_picks(queue, [pick(1, importance=9, age=10, category="research")], NOW, settings)
    later = NOW + timedelta(hours=2)
    newsbot.enqueue_picks(queue, [pick(2, importance=7)], later, settings)
    assert queue["pending"][0]["headline"].endswith("1")
    newsbot.enqueue_picks(queue, [pick(3, importance=9, urgency="breaking")], later, settings)
    assert queue["pending"][0]["headline"].endswith("3")
    assert "Breaking" in queue["pending"][0]["selection_reason"]
    assert len(queue["pending"]) == 3  # lower-priority stories remain available


def test_waiting_helps_similar_stories_but_never_outweighs_large_importance_gap():
    queue = state()
    settings = CONFIG["settings"]
    newsbot.enqueue_picks(queue, [pick(1, age=2), pick(2, importance=6)], NOW, settings)
    later = NOW + timedelta(hours=12)
    fresh = pick(3)
    fresh["item"]["published"] = later
    newsbot.enqueue_picks(queue, [fresh], later, settings)
    assert [p["headline"].split()[-1] for p in queue["pending"]] == ["1", "3", "2"]


def test_urgency_expires_and_unknown_or_future_dates_get_no_breaking_boost():
    settings = CONFIG["settings"]
    queue = state()
    newsbot.enqueue_picks(queue, [pick(1, urgency="breaking", category="research")], NOW, settings)
    cached = queue["pending"][0]
    assert newsbot.story_priority(cached, NOW, settings)[0] == 10
    assert "Breaking" not in newsbot.story_priority(cached, NOW + timedelta(hours=6), settings)[1]
    assert "Time-sensitive" not in newsbot.story_priority(cached, NOW + timedelta(hours=12), settings)[1]
    for date in (None, NOW + timedelta(hours=1)):
        cached["published_at"] = newsbot.date_string(date)
        assert newsbot.story_priority(cached, NOW, settings)[0] == 8


def test_expired_stories_and_their_aliases_are_retired():
    queue = state()
    old = pick(1, age=35)
    old["related"] = [candidate("Other publisher", 2)]
    newsbot.enqueue_picks(queue, [old], NOW, CONFIG["settings"])
    newsbot.prune_pending(queue, NOW + timedelta(hours=1), CONFIG["settings"])
    assert queue["pending"] == []
    assert set(queue["seen"]) == {i["id"] for i in newsbot.story_items(old)}


def test_duplicate_coverage_keeps_clock_and_prefers_primary_source():
    queue = state()
    settings = CONFIG["settings"]
    newsbot.enqueue_picks(queue, [pick(1, age=5, editor_note="Check the reporting.")], NOW, settings)
    original = deepcopy(queue["pending"][0])
    duplicate = pick(2, urgency="breaking", category="primary", pending_id=original["item"]["id"],
                     editor_note="Check the release license.")
    newsbot.enqueue_picks(queue, [duplicate], NOW + timedelta(hours=3), settings)
    assert len(queue["pending"]) == 1
    merged = queue["pending"][0]
    assert merged["item"]["id"] == duplicate["item"]["id"]
    assert merged["item"]["published"] == duplicate["item"]["published"]
    assert merged["editor_note"] == duplicate["editor_note"]
    for field in ("first_seen_at", "expires_at", "urgency", "published_at"):
        assert merged[field] == original[field]
    assert merged["related"][0]["id"] == original["item"]["id"]
    another = pick(3, pending_id=original["id"])
    newsbot.enqueue_picks(queue, [another], NOW + timedelta(hours=4), settings)
    assert len(queue["pending"]) == 1  # source changes cannot invalidate pending references
    assert len(queue["pending"][0]["related"]) == 2
    assert queue["pending"][0]["editor_note"] == duplicate["editor_note"]
    assert queue["pending"][0]["id"] == original["id"]


def test_older_duplicate_evidence_shortens_deadline_without_changing_article_dates():
    queue = state()
    newsbot.enqueue_picks(queue, [pick(1)], NOW, CONFIG["settings"])
    original = deepcopy(queue["pending"][0])
    earlier = pick(2, age=10, pending_id=original["id"])
    newsbot.enqueue_picks(queue, [earlier], NOW, CONFIG["settings"])
    merged = queue["pending"][0]
    assert newsbot.article_date(merged["expires_at"]) == NOW + timedelta(hours=26)
    assert merged["item"]["published"] == NOW
    assert newsbot.article_date(merged["published_at"]) == NOW - timedelta(hours=10)


def test_overlapping_model_picks_merge_and_invalid_references_cannot_drop_queue():
    queue = state()
    first, second = pick(1), pick(2)
    second["related"] = [first["item"]]
    second["pending_id"] = "invented"
    second["supersedes_pending_ids"] = ["also-invented"]
    newsbot.enqueue_picks(queue, [first, second], NOW, CONFIG["settings"])
    assert len(queue["pending"]) == 1
    assert len(queue["pending"][0]["related"]) == 1


def test_valid_replacement_retires_superseded_story_but_expired_replacement_does_not():
    queue = state()
    old = pick(1)
    newsbot.enqueue_picks(queue, [old], NOW, CONFIG["settings"])
    stale = pick(2, age=40, supersedes_pending_ids=[old["item"]["id"]])
    newsbot.enqueue_picks(queue, [stale], NOW, CONFIG["settings"])
    assert queue["pending"][0]["item"]["id"] == old["item"]["id"]
    replacement = pick(3, supersedes_pending_ids=[old["item"]["id"]])
    newsbot.enqueue_picks(queue, [replacement], NOW, CONFIG["settings"])
    assert len(queue["pending"]) == 1
    assert queue["pending"][0]["item"]["id"] == replacement["item"]["id"]
    assert old["item"]["id"] in queue["seen"]


def test_queue_capacity_retains_highest_priority_and_remembers_evictions():
    queue = state()
    settings = {**CONFIG["settings"], "max_pending_stories": 2}
    newsbot.enqueue_picks(queue, [pick(1, importance=6), pick(2, importance=9), pick(3)], NOW, settings)
    assert [p["importance"] for p in queue["pending"]] == [9, 8]
    assert pick(1)["item"]["id"] in queue["seen"]


@pytest.mark.parametrize("status,detail", [
    (400, "Bad Request: can't parse entities: unsupported start tag"),
    (400, "Bad Request: message is too long"),
    (400, "Bad Request: inline keyboard button URL 'x' is invalid: URL host is empty"),
    (413, "Request Entity Too Large"),
])
def test_only_confirmed_content_rejections_can_retire_drafts(status, detail):
    assert newsbot.TelegramError.from_response(Resp(status=status, payload={"description": detail})).rejected


def test_unparseable_telegram_error_is_retained_conservatively():
    response = Resp(status=400, content=b"<html>Unknown proxy error</html>")
    response.json = lambda: (_ for _ in ()).throw(ValueError("not JSON"))
    error = newsbot.TelegramError.from_response(response)
    assert not error.rejected and not error.photo_rejected


def test_picture_timeout_does_not_immediately_send_a_second_message(monkeypatch):
    calls = []

    def post(url, json=None, **kw):
        calls.append(url.rsplit("/", 1)[1])
        if url.endswith("sendPhoto"):
            raise newsbot.requests.ReadTimeout("slow image host")
        return type("R", (), {"ok": True})()

    monkeypatch.setattr(newsbot.requests, "post", post)
    with pytest.raises(newsbot.requests.ReadTimeout):
        newsbot.send_telegram("t", "1", "draft", [], photo="https://slow.test/x.png")
    assert calls == ["sendPhoto"]


@pytest.mark.parametrize("status,detail", [
    (400, "Bad Request: chat not found"), (400, "Unknown rejection"),
    (401, "Unauthorized"), (429, "Too Many Requests"), (503, "Unavailable"),
])
def test_photo_destination_and_service_errors_do_not_attempt_text(monkeypatch, status, detail):
    calls = []
    def post(url, **kw):
        calls.append(url)
        return Resp(status=status, payload={"description": detail})
    monkeypatch.setattr(newsbot.requests, "post", post)
    with pytest.raises(newsbot.TelegramError):
        newsbot.send_telegram("t", "1", "draft", [], photo="https://example.test/x.png")
    assert len(calls) == 1 and calls[0].endswith("/sendPhoto")
