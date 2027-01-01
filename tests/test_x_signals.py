"""The X reader (x_signals.py) and how What's hot uses what it saw (trending.py).

The responses below are made up but copy the shapes of X's real page data, as checked
against a live read in December 2026 (real data is never committed: the repo is public).
Both the older user shape (screen_name in `legacy`) and the current one (in `core`) are
covered, because the parser looks for what a post or trend looks like, not fixed paths.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

import article_details as ad
import newsbot as nb
import trending as tr
import x_signals as xs

NOW = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)   # 18:30 IST
X_TIME = "Sat Dec 05 10:00:00 +0000 2026"                 # three hours before NOW
OLD_TIME = "Wed Dec 02 10:00:00 +0000 2026"


def user(handle, new_shape=True, protected=False):
    if new_shape:
        return {"user_results": {"result": {"__typename": "User", "rest_id": "u-" + handle,
                                            "core": {"screen_name": handle, "name": handle.title()},
                                            "privacy": {"protected": protected}, "legacy": {"followers_count": 10}}}}
    return {"user_results": {"result": {"__typename": "User", "rest_id": "u-" + handle,
                                        "legacy": {"screen_name": handle, "protected": protected}}}}


def post(id_, handle, text, links=(), likes=0, reposts=0, at=X_TIME, new_shape=True, protected=False, **legacy):
    return {"__typename": "Tweet", "rest_id": id_, "core": user(handle, new_shape, protected),
            "views": {"count": str(likes * 40), "state": "EnabledWithCount"},
            "legacy": {"full_text": text, "created_at": at, "favorite_count": likes, "retweet_count": reposts,
                       "reply_count": 1, "quote_count": 0,
                       "entities": {"urls": [{"url": "https://t.co/x", "expanded_url": link} for link in links]},
                       **legacy}}


def entry(tweet, promoted=False):
    content = {"itemType": "TimelineTweet", "tweet_results": {"result": tweet}}
    if promoted:
        content["promotedMetadata"] = {"advertiser_results": {}}
    return {"entryId": "tweet-" + (tweet.get("rest_id") or tweet["tweet"]["rest_id"]), "content": {"itemContent": content}}


def home(*entries):
    return {"data": {"home": {"home_timeline_urt": {"instructions": [
        {"type": "TimelineAddEntries", "entries": list(entries)}]}}}}


LAUNCH = "https://openai.test/blog/new-model?utm_source=x&utm_medium=social"
TIMELINE = home(
    entry(post("1", "karpathy", "The new OpenAI model is a big step for agents https://t.co/x", [LAUNCH], likes=5000, reposts=400)),
    entry(post("2", "swyx", "Read this on the new model https://t.co/x", ["https://openai.test/blog/new-model/"], likes=800,
               new_shape=False)),
    # a repost by a third account adds a sharer to the original
    entry({"__typename": "Tweet", "rest_id": "3", "core": user("simonw"),
           "legacy": {"full_text": "RT @karpathy: The new OpenAI model", "created_at": X_TIME, "favorite_count": 0,
                      "retweet_count": 400, "retweeted_status_result": {"result": post(
                          "1", "karpathy", "The new OpenAI model is a big step for agents https://t.co/x", [LAUNCH],
                          likes=5000, reposts=400)}}}),
    entry(post("4", "someone", "Our AI platform is the best, buy now", ["https://ads.test/ai"], likes=50), promoted=True),
    entry(post("5", "private", "Leaked LLM benchmark numbers", ["https://leak.test/llm"], likes=900, protected=True)),
    entry(post("6", "chef", "Best pasta recipe I've made", ["https://food.test/pasta"], likes=7000)),
    entry(post("7", "ylecun", "LLMs alone will not reach human-level intelligence, again.", likes=3000)),
    entry(post("8", "old", "An old take on GPT models", ["https://old.test/gpt"], likes=9000, at=OLD_TIME)),
    entry(post("9", "x_quote", "This thread on AI agents", ["https://x.com/someone/status/1"], likes=100)),
    entry({**post("10", "jeffdean", "short", likes=2000),
           "note_tweet": {"note_tweet_results": {"result": {
               "text": "A long post about Gemini inference costs falling " + "very fast " * 40,
               "entity_set": {"urls": [{"expanded_url": "https://deepmind.test/inference"}]}}}}}),
    # one post, three links to the same release; a second post shares one of them
    entry(post("11", "dev", "Qwen model now runs on a 12 GB phone, fully offline",
               ["https://dev.test", "https://github.test/dev/phone-llm", "https://huggingface.co/dev/qwen-phone"], likes=117)),
    entry(post("12", "fan", "Wow, this LLM on a phone", ["https://huggingface.co/dev/qwen-phone"], likes=20)),
    # X's own wrapper around a post with limited media
    entry({"__typename": "TweetWithVisibilityResults", "mediaVisibilityResults": {},
           "tweet": post("13", "karpathy", "Tokens are getting cheap", likes=1500)}),
)
TRENDS_NEW = {"data": {"explore_page": {"body": {"timelines": [{"timeline": {"instructions": [{"entries": [
    {"content": {"itemContent": {"itemType": "TimelineTrend", "__typename": "TimelineTrend", "name": "GPT-6",
                                 "trend_metadata": {"meta_description": "52.1K posts",
                                                    "domain_context": "Trending in Technology"}}}},
    {"content": {"itemContent": {"itemType": "TimelineTrend", "__typename": "TimelineTrend", "name": "Robotaxi",
                                 "trend_metadata": {"domain_context": "Technology · Trending"}}}},
    {"content": {"itemContent": {"itemType": "TimelineTrend", "__typename": "TimelineTrend", "name": "#Cricket",
                                 "trend_metadata": {"meta_description": "90K posts", "domain_context": "Sports"}}}},
]}]}}]}}}}
# Explore's story cards (no metadata) and the AI-written stories behind them
STORY_CARD = {"content": {"itemContent": {"itemType": "TimelineTrend", "__typename": "TimelineTrend",
                                          "is_ai_trend": True, "name": "MiniMax M4 Delivers Strong Results at Low Cost",
                                          "social_context": {"contextImageUrls": []}}}}
STORIES = {"data": {"story_topic": {"stories": {"items": [
    {"trend_results": {"result": {"__typename": "AiTrend", "id": "QWlUcmVuZDox", "rest_id": "1", "post_count": "3497",
                                  "core": {"category": "News", "created_at_ms": 1796464828489,
                                           "name": "MiniMax M4 Delivers Strong Results at Low Cost",
                                           "hook": "A developer built a 3D racing game with AI opponents in 30 minutes."},
                                  "social_proof": []}}},
    {"trend_results": {"result": {"__typename": "AiTrend", "id": "QWlUcmVuZDoy", "rest_id": "2", "post_count": "900",
                                  "core": {"category": "News", "name": "Pop Star Tops Year-End Charts Again",
                                           "hook": "Fans celebrate a fifth win."}, "social_proof": []}}},
]}}}}
OLD_TREND = {"trend": {"name": "Claude 5", "trendMetadata": {"metaDescription": "12K posts",
                                                         "domainContext": "Trending"}}}
TRENDS_OLD = {"timeline": {"instructions": [{"addEntries": {"entries": [
    {"content": {"timelineModule": {"items": [{"item": {"content": OLD_TREND}}]}}}]}}]}}
TRENDS_NEW["data"]["explore_page"]["body"]["timelines"][0]["timeline"]["instructions"][0]["entries"].append(STORY_CARD)
RESPONSES = [{"op": "HomeLatestTimeline", "data": TIMELINE}, {"op": "ExplorePage", "data": TRENDS_NEW},
             {"op": "guide.json", "data": TRENDS_OLD}, {"op": "useStoryTopicQuery", "data": STORIES}]


# ───────────────────────── reading the page data ─────────────────────────

def test_posts_are_found_in_either_user_shape_with_long_text_and_links():
    posts = {p["id"]: p for p in xs.parse(RESPONSES)["posts"]}
    assert posts["1"]["handle"] == "karpathy" and posts["2"]["handle"] == "swyx"
    assert posts["10"]["text"].startswith("A long post about Gemini")
    assert posts["10"]["links"] == ["https://deepmind.test/inference"]
    assert posts["1"]["home"] and posts["1"]["likes"] == 5000 and posts["1"]["at"].startswith("2026-12-05T10:00")
    assert posts["13"]["handle"] == "karpathy"                 # found inside X's visibility wrapper


def test_ads_are_left_out_and_reposts_count_as_shares():
    parsed = xs.parse(RESPONSES)
    posts = {p["id"]: p for p in parsed["posts"]}
    assert "4" not in posts and parsed["ads"] == 1
    assert "3" not in posts and posts["1"]["sharers"] == {"simonw"}
    assert posts["5"]["protected"] is True


def test_trends_are_found_in_old_and_new_shapes_and_stories_add_their_hook():
    trends = {t["name"]: t for t in xs.parse(RESPONSES)["trends"]}
    assert list(trends) == ["GPT-6", "Robotaxi", "#Cricket", "MiniMax M4 Delivers Strong Results at Low Cost",
                            "Claude 5", "Pop Star Tops Year-End Charts Again"]
    story = trends["MiniMax M4 Delivers Strong Results at Low Cost"]   # the card and its story are one
    assert story["posts"] == "3,497 posts" and story["hook"].startswith("A developer built")


def test_the_summary_keeps_ai_links_talk_and_trends_only():
    signals = xs.distil(xs.parse(RESPONSES), NOW)
    assert signals["status"] == "ok"
    urls = [link["url"] for link in signals["links"]]
    assert urls[0] == "https://openai.test/blog/new-model"   # one link however it was shared, no tracking
    top = signals["links"][0]
    assert top["shares"] == 3 and top["handles"] == ["karpathy", "simonw", "swyx"]
    assert top["post"] == "https://x.com/karpathy/status/1" and "t.co" not in top["snippet"]
    assert "https://deepmind.test/inference" in urls
    for left_out in ("ads.test", "leak.test", "food.test", "old.test", "x.com/someone"):
        assert not any(left_out in url for url in urls), left_out
    assert [t["handle"] for t in signals["talk"]] == ["ylecun", "karpathy", "x_quote"]   # a quote of a post is talk
    assert [t["name"] for t in signals["trends"]] == ["GPT-6", "Robotaxi", "MiniMax M4 Delivers Strong Results at Low Cost",
                                                      "Claude 5"]   # the story is AI by its hook; the pop star isn't
    assert "leak" not in json.dumps(signals).casefold()   # nothing from a protected account


def test_a_posts_links_and_posts_sharing_one_of_them_are_one_entry():
    links = [link for link in xs.distil(xs.parse(RESPONSES), NOW)["links"] if "dev" in link["url"]]
    assert len(links) == 1
    assert links[0]["url"] == "https://dev.test/" and links[0]["shares"] == 2 and links[0]["likes"] == 137
    assert links[0]["also"] == ["https://github.test/dev/phone-llm", "https://huggingface.co/dev/qwen-phone"]


def test_pages_without_posts_are_reported_as_a_likely_x_change():
    signals = xs.distil(xs.parse([{"op": "HomeTimeline", "data": {"data": {"home": {}}}}]), NOW)
    assert signals["status"] == "empty" and "changed" in signals["note"]


def test_the_summary_is_trimmed_to_fit_a_github_secret():
    signals = xs.distil(xs.parse(RESPONSES), NOW)
    signals["links"] = signals["links"] * 200
    small = xs.fit(signals, limit=6000)
    assert len(xs.dumps(small).encode()) <= 6000 and small["links"] and small["trends"]


def test_a_failed_read_keeps_a_good_read_from_the_last_day():
    good = {"v": 1, "at": (NOW - timedelta(hours=5)).isoformat(), "status": "ok", "links": [{"url": "u"}]}
    kept = xs.failure("logged_out", "The X reader is logged out of X.", NOW, good)
    assert kept["status"] == "ok" and kept["warning"] == "logged_out" and kept["links"]
    stale = {**good, "at": (NOW - timedelta(days=2)).isoformat()}
    assert xs.failure("logged_out", "n", NOW, stale) == {"v": 1, "at": NOW.isoformat(), "status": "logged_out", "note": "n"}


@pytest.fixture
def reader(monkeypatch, tmp_path):
    uploads = []
    # The sample posts have fixed dates: read them at NOW, or they become too old to count.
    monkeypatch.setattr(xs, "datetime", type("D", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    monkeypatch.setattr(tr, "X_LOCAL_FILE", tmp_path / "x_signals.json")
    monkeypatch.setattr(xs, "LOCAL", tmp_path)
    monkeypatch.setattr(xs, "LOG_PATH", tmp_path / "x.log")
    monkeypatch.setattr(xs, "playwright_ready", lambda: True)
    monkeypatch.setattr(xs, "upload", lambda signals: uploads.append(signals) or True)
    return uploads


def test_a_good_read_is_saved_on_the_pc_and_uploaded(reader, monkeypatch):
    monkeypatch.setattr(xs, "collect", lambda visible=False: ("ok", RESPONSES))
    assert xs.main([]) == 0
    assert reader[0]["status"] == "ok" and json.loads(tr.X_LOCAL_FILE.read_text("utf-8"))["links"]


def test_a_logged_out_reader_says_so_and_keeps_the_last_good_read(reader, monkeypatch):
    monkeypatch.setattr(xs, "collect", lambda visible=False: ("ok", RESPONSES))
    xs.main([])
    monkeypatch.setattr(xs, "collect", lambda visible=False: ("logged_out", []))
    assert xs.main([]) == 1
    assert reader[-1]["warning"] == "logged_out" and reader[-1]["links"]


def test_nothing_captured_is_a_capture_problem_not_an_x_change(reader, monkeypatch):
    monkeypatch.setattr(xs, "collect", lambda visible=False: ("ok", []))
    assert xs.main([]) == 1
    assert reader[-1]["status"] == "no_data" and "--dump" in reader[-1]["note"]


def test_posts_without_trends_are_kept_with_a_note():
    signals = xs.distil(xs.parse(RESPONSES[:1]), NOW)
    assert signals["status"] == "ok" and signals["links"] and "No trends" in signals["note"]


def test_a_browser_failure_is_uploaded_as_a_problem(reader, monkeypatch):
    def broken(visible=False):
        raise RuntimeError("Executable doesn't exist")
    monkeypatch.setattr(xs, "collect", broken)
    assert xs.main([]) == 1
    assert reader[-1]["status"] == "error" and "Executable" in reader[-1]["note"]


def test_check_prints_and_uploads_nothing(reader, monkeypatch, capsysbinary):
    monkeypatch.setattr(xs, "collect", lambda visible=False: ("ok", RESPONSES))
    assert xs.main(["--check"]) == 0
    assert reader == [] and b"openai.test" in capsysbinary.readouterr().out


def post_2027(id_, handle, text, links=(), likes=0, **legacy):
    """A post as X's pages load it since December 2026: text in `details`, counts in `counts`."""
    return {"__typename": "Tweet", "rest_id": id_, "core": user(handle),
            "details": {"full_text": text, "created_at_ms": int((NOW - timedelta(hours=3)).timestamp() * 1000)},
            "counts": {"favorite_count": likes, "retweet_count": 12, "reply_count": 99, "quote_count": 3},
            "url_entities": [{"__typename": "UrlsEntity", "expanded_url": link} for link in links],
            "views": {"count": "43452"}, "legacy": {"lang": "en", "entities": {}, **legacy}}


def test_posts_in_xs_new_data_shape_are_read():
    original = post_2027("21", "maker", "Our new open LLM is out", ["https://lab.test/llm?utm_source=x"], likes=700)
    parsed = xs.parse([{"op": "HomeTimeline", "data": home(
        entry(original), entry(post_2027("22", "fan", "RT @maker", retweeted_status_results={"result": original})),
        entry(post_2027("23", "brand", "Buy our AI"), promoted=True))}])
    posts = {p["id"]: p for p in parsed["posts"]}
    assert list(posts) == ["21"] and parsed["ads"] == 1
    post_ = posts["21"]
    assert (post_["likes"], post_["replies"], post_["views"]) == (700, 99, 43452) and post_["sharers"] == {"fan"}
    assert post_["at"].startswith("2026-12-05T10:00") and post_["links"] == ["https://lab.test/llm?utm_source=x"]


def test_a_pinned_community_counts_as_your_timeline():
    talk = {"op": "communityTimelineRankedQuery", "data": home(entry(post_2027("31", "dev", "This LLM is slow", likes=5)))}
    follow = {"op": "whoToFollowListQuery", "data": home(entry(post_2027("32", "ad", "An LLM for you", likes=5)))}
    assert {p["id"]: p["home"] for p in xs.parse([talk, follow])["posts"]} == {"31": True, "32": False}


@pytest.mark.parametrize("url, ours", [
    ("https://api.x.com/graphql/AbC-1_d/HomeTimeline?variables=%7B%7D", True),
    ("https://x.com/i/api/graphql/AbC/HomeTimeline", True),
    ("https://api.x.com/1.1/hashflags.json", False),
    ("https://notx.com/graphql/AbC/HomeTimeline", False),
    ("https://grok.com/graphql/AbC/HomeTimeline", False)])
def test_only_xs_own_data_calls_are_kept(url, ours):
    assert xs.page_data(url) is ours


# ───────────────────────── What's hot ─────────────────────────

def signals(hours_ago=2, **extra):
    data = xs.distil(xs.parse(RESPONSES), NOW - timedelta(hours=hours_ago))
    data["at"] = (NOW - timedelta(hours=hours_ago)).isoformat()
    return {**data, **extra}


CFG = {**tr.DEFAULTS}


def test_urls_match_whatever_tracking_a_share_added():
    assert tr.normalize_url("http://www.OpenAI.test/blog/new-model/?utm_source=x&id=3#top") == \
        tr.normalize_url("https://openai.test/blog/new-model?id=3")
    shared = tr.normalize_url("https://bloomberg.test/news/a?accessToken=secret&leadSource=uverify")
    assert shared == "https://bloomberg.test/news/a"   # a share token must not leave the PC


def test_fresh_x_data_is_used_and_problems_become_a_note():
    raw = json.dumps(signals())
    data, note = tr.load_x(NOW, CFG, raw)
    assert data and note == ""
    assert tr.load_x(NOW, CFG, "") == (None, "")
    assert tr.load_x(NOW, {**CFG, "x_signals": False}, raw) == (None, "")
    stale = tr.load_x(NOW, CFG, json.dumps(signals(hours_ago=20)))
    assert stale[0] is None and "20 hours ago" in stale[1]
    out = tr.load_x(NOW, CFG, json.dumps({"v": 1, "at": NOW.isoformat(), "status": "logged_out"}))
    assert out[0] is None and "--login" in out[1] and out[1].startswith("⚠️")
    kept = tr.load_x(NOW, CFG, json.dumps(signals(warning="locked", note="n")))
    assert kept[0] and "prove" in kept[1]
    assert tr.load_x(NOW, CFG, "{not json")[1].startswith("⚠️")


def test_local_runs_read_the_pcs_file_but_actions_never_do(monkeypatch, tmp_path):
    monkeypatch.setattr(tr, "X_LOCAL_FILE", tmp_path / "x.json")
    tr.X_LOCAL_FILE.write_text(json.dumps(signals()), encoding="utf-8")
    monkeypatch.delenv("X_SIGNALS", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert tr.load_x(NOW, CFG)[0]
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert tr.load_x(NOW, CFG) == (None, "")


def test_x_marks_matching_items_and_adds_its_own_links():
    items = [{"source": "Hacker News", "title": "OpenAI's new model", "url": "https://openai.test/blog/new-model",
              "signal": "300 points", "score": 300},
             {"source": "Hugging Face", "title": "google/gemini-open", "url": "https://huggingface.co/google/gemini-open",
              "signal": "trending", "score": 10, "key": "gemini"}]
    out = tr.apply_x(items, signals())
    assert "shared by 3 accounts on your X timeline" in out[0]["signal"] and out[0]["score"] == 900
    assert "talked about on your X timeline" in out[1]["signal"]
    added = [i for i in out if i["source"] == "X"]
    assert [i["url"] for i in added] == ["https://deepmind.test/inference", "https://dev.test/"]
    assert added[0]["link_label"] == "deepmind.test" and added[0]["discussion"].startswith("https://x.com/jeffdean/")
    assert added[0]["signal"].startswith("shared by @jeffdean on your X timeline")


def test_a_hugging_face_item_finds_the_x_post_that_linked_it_among_other_links():
    item = {"source": "Hugging Face", "title": "dev/qwen-phone", "url": "https://huggingface.co/dev/qwen-phone",
            "signal": "trending", "score": 10, "key": "qwen-phone"}
    out = tr.apply_x([item], signals())
    assert "shared by 2 accounts on your X timeline" in out[0]["signal"]
    assert "https://dev.test/" not in [i["url"] for i in out[1:]]   # not offered twice


def test_the_pick_prompt_hears_about_x_only_when_there_is_x_data(monkeypatch):
    prompts = []
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models: prompts.append(prompt) or {"picks": []})
    item = {"source": "X", "title": "t", "url": "u", "signal": "s", "text": "t"}
    tr.pick_topics([item], [], CFG, {}, "k", signals())
    tr.pick_topics([item], [], CFG, {}, "k")
    assert "own X timeline" in prompts[0] and "GPT-6 (52.1K posts)" in prompts[0] and "@ylecun" in prompts[0]
    assert "(3,497 posts): A developer built" in prompts[0]
    assert "X timeline" not in prompts[1] and "Hacker News, Hugging Face trending)" in prompts[1]


def test_an_unreadable_page_from_x_is_skipped(monkeypatch):
    calls = []
    monkeypatch.setattr(ad, "build_pack", lambda url, key, s, source, light, summary: calls.append(summary) or {"posts": [1]})
    tr.write_posts({"source": "X", "title": "t", "url": "u", "text": "t"}, {}, "k")
    assert calls == [None]


def test_the_message_names_x_and_carries_the_readers_note():
    pick = {"topic": "T", "why": "w", "source": "X", "url": "https://deepmind.test/inference",
            "link_label": "deepmind.test", "discussion": "https://x.com/jeffdean/status/10",
            "discussion_label": "post on X", "signal": "shared by @jeffdean on your X timeline, 2000 likes"}
    text, _ = tr.message([(pick, {"posts": [{"text": "A."}], "check": ""})], NOW, x_used=True, note="⚠️ <logged out>")
    assert "From your X timeline" in text and "not X's own trends" not in text
    assert ">deepmind.test</a>" in text and ">post on X</a>" in text and "&lt;logged out&gt;" in text


@pytest.fixture
def run(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(tr, "MARKER_PATH", tmp_path / "trending.json")
    monkeypatch.setattr(tr, "X_LOCAL_FILE", tmp_path / "none.json")
    monkeypatch.setattr(tr, "gather", lambda now, cfg: [])
    monkeypatch.setattr(nb, "load_config", lambda: {"settings": {}, "trending": {}})
    monkeypatch.setattr(nb, "load_state", lambda path: {"covered": []})
    monkeypatch.setattr(nb, "send_telegram", lambda token, chat, text, buttons: sent.append(text))
    for name, value in (("TELEGRAM_BOT_TOKEN", "t"), ("TELEGRAM_CHAT_ID", "c"), ("GEMINI_API_KEY", "k")):
        monkeypatch.setenv(name, value)
    return sent


def test_a_logged_out_reader_is_reported_even_on_a_day_with_nothing_to_send(run, monkeypatch):
    monkeypatch.setenv("X_SIGNALS", json.dumps({"v": 1, "at": datetime.now(timezone.utc).isoformat(),
                                                "status": "logged_out"}))
    assert tr.main(["--force"]) == 0
    assert len(run) == 1 and "logged out" in run[0]


def test_stale_x_data_alone_sends_nothing(run, monkeypatch):
    monkeypatch.setenv("X_SIGNALS", json.dumps(signals(hours_ago=24 * 30)))
    assert tr.main(["--force"]) == 0
    assert run == []
