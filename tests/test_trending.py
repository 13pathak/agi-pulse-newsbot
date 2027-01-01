"""What's hot: the daily message of AI topics from Hacker News and Hugging Face."""
from datetime import datetime, timedelta, timezone

import pytest

import newsbot as nb
import trending as tr

NOW = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)   # 18:30 IST
CFG = {"enabled": True, "at_ist": "18:00", "x_signals": True, "x_max_age_hours": 14}


def test_it_is_due_once_a_day_after_the_time_with_two_tries_at_most():
    today = "2026-12-05"
    assert tr.time_has_come(CFG, {}, NOW)
    assert not tr.time_has_come(CFG, {}, NOW - timedelta(hours=2))              # 16:30 IST
    assert not tr.time_has_come(CFG, {"date": today, "done": True}, NOW)
    assert tr.time_has_come(CFG, {"date": today, "tries": 1}, NOW)
    assert not tr.time_has_come(CFG, {"date": today, "tries": 2}, NOW)
    assert not tr.time_has_come({**CFG, "enabled": False}, {}, NOW)


# ───────── Reddit through Monid ─────────


def at(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def post(pid, title, likes, comments, hours_ago=3, **extra):
    return {"id": pid, "url": f"https://www.reddit.com/r/LocalLLaMA/comments/{pid}/",
            "author": {"handle": "someone", "displayName": None}, "title": title, "subreddit": "LocalLLaMA",
            "text": None, "likes": likes, "comments": comments, "postedAt": at(hours_ago), "thumbnailUrl": None, **extra}


REDDIT = {"subreddit": "LocalLLaMA", "posts": [
    post("a1", "Qwen4-35B-A3B was updated with a better MTP module", 480, 107),
    post("a2", "What do you run locally?", 400, 300, 5),
    post("a3", "An uncensored RP merge is out", 900, 100),        # blocked words
    post("a4", "Low score", 20, 1),
    post("a5", "Old news", 3000, 1, 30),
    post("a6", "Pinned rules", 3000, 1, stickied=True),
]}


class Answer:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, str(body)

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise nb.requests.HTTPError(str(self.status_code))


def test_a_monid_run_is_polled_until_done(monkeypatch):
    polls = [Answer(200, {"status": "RUNNING", "runId": "r1"}),
             Answer(200, {"status": "COMPLETED", "providerResponse": {"httpStatus": 200}, "output": REDDIT})]
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: Answer(202, {"status": "RUNNING", "runId": "r1"}))
    monkeypatch.setattr(tr.requests, "get", lambda *a, **k: polls.pop(0))
    monkeypatch.setattr(tr, "MONID_POLL", 0)
    assert tr.monid_run("p", "/free/reddit/x", {}, "k", tr.time.monotonic() + 10) == REDDIT


def test_only_free_endpoints_are_ever_called(monkeypatch):
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: pytest.fail("called a paid endpoint"))
    with pytest.raises(tr.MonidError):
        tr.monid_run("litescrape", "/reddit/subreddit-posts", {}, "k", tr.time.monotonic() + 10)


def test_a_provider_error_inside_a_completed_run_is_a_failure(monkeypatch):
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: Answer(200, {
        "status": "COMPLETED", "providerResponse": {"httpStatus": 404}, "output": {"error": "no such subreddit"}}))
    with pytest.raises(tr.MonidError) as e:
        tr.monid_run("p", "/free/reddit/x", {}, "k", tr.time.monotonic() + 10)
    assert "404" in str(e.value) and "no such subreddit" not in str(e.value)   # Monid's answer stays out of logs
