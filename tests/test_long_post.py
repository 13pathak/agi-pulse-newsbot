"""A longer single post for big stories, offered instead of the thread."""
from datetime import datetime, timezone

import article_details as ad
import newsbot as nb

NOW = datetime(2026, 11, 10, 6, 0, tzinfo=timezone.utc)
SOURCE = "Model 5.2 launch. It costs $8 per million tokens, is 30% faster and scores 69.9% on Coding v2."
GOOD = ("Model 5.2 costs $8 per million tokens and its maker says it is 30% faster. That is the headline "
        "number everyone will repeat today.\n\n"
        "The more useful figure is the 69.9% on Coding v2, because that test at least measures something "
        "a team would pay for. Nobody outside the company has run it yet, so treat it as a claim for now.\n\n"
        "What is missing is how it behaves on long tasks. A fast model that loses the thread after an hour "
        "of work is still a fast model that loses the thread. Until someone tests that, the price is the "
        "only part I would plan around.")


def test_the_first_clean_long_version_is_kept():
    assert ad.LONG_MIN <= nb.x_len(GOOD) <= ad.LONG_MAX
    too_short = "Model 5.2 costs $8. Fine."
    made_up = GOOD.replace("69.9%", "71.2%")
    machine = GOOD.replace("is still a fast model", "is not just a fast model")
    assert ad.pick_long_post({"long_posts": [too_short, made_up, machine, GOOD]}, SOURCE) == GOOD
    assert ad.pick_long_post({"long_posts": [too_short, made_up]}, SOURCE) == ""
    assert ad.pick_long_post({}, SOURCE) == ""
    messy = GOOD.replace("\n\n", "\n   \n\n")                       # blank lines tidied to one gap
    assert ad.pick_long_post({"long_posts": [messy]}, SOURCE) == GOOD


def test_long_version_is_asked_for_only_on_big_stories(monkeypatch):
    prompts = []

    def gemini(prompt, imgs, key, models, first_tries=2):
        prompts.append(prompt)
        return {"posts": [{"text": f"Model 5.2 costs $8. Not sure point {n} holds."} for n in "abc"],
                "check": "", "long_posts": [GOOD]}
    monkeypatch.setattr(ad, "fetch_article", lambda url: {
        "url": url, "title": "Model 5.2 launch", "desc": "", "preview": "", "images": [],
        "text": SOURCE.removeprefix("Model 5.2 launch. ")})
    monkeypatch.setattr(ad, "call_gemini", gemini)
    pack = ad.build_pack("https://x.test/a", "k", {"takes_judge": False}, light=True, long=True)
    assert pack["long_post"] == GOOD and ad.LONG_SECTION in prompts[-1]
    pack = ad.build_pack("https://x.test/a", "k", {"takes_judge": False}, light=True)
    assert "long_post" not in pack and ad.NO_LONG_SECTION in prompts[-1]


def test_big_stories_are_flagged_for_a_long_version():
    item = {"source": "The Verge", "title": "GPT-6", "url": "https://verge.test/gpt6", "category": "news"}
    settings = {"takes_for_all_stories": True, "long_post_min_importance": 8}
    story = {"item": item, "related": [], "importance": 8}
    assert nb.followup_entry(story, settings, NOW)["long"] is True
    assert "long" not in nb.followup_entry({**story, "importance": 7}, settings, NOW)
    assert "long" not in nb.followup_entry(story, {"takes_for_all_stories": True}, NOW)   # off by default


def takes(long_post=GOOD, details=None):
    return {"posts": [{"text": "Take one."}, {"text": "Take two."}], "details": details or [],
            "long_post": long_post, "url": "https://verge.test/gpt6"}


def pick():
    return {"item": {"source": "The Verge", "title": "GPT-6", "url": "https://verge.test/gpt6"},
            "related": [], "importance": 9, "headline": "GPT-6"}


def test_long_version_is_shown_and_dropped_after_the_facts_when_too_long():
    text = nb.telegram_message(pick(), "News.", takes=takes(details=[{"text": "A fact."}]))
    assert "📝 <b>Long version</b>" in text and "Model 5.2 costs $8 per million" in text
    assert text.index("Facts for another reply") < text.index("Long version")
    crowded = takes(details=[{"text": "x" * 1500}] * 2)
    text = nb.telegram_message(pick(), "News. " * 100, takes=crowded)
    assert len(text) <= nb.TELEGRAM_TEXT_LIMIT and "Facts for another reply" not in text
    assert "Long version" in text                                    # facts go first
    huge = takes(long_post="y" * 3000)
    text = nb.telegram_message(pick(), "News. " * 100, takes=huge)
    assert len(text) <= nb.TELEGRAM_TEXT_LIMIT and "Long version" not in text and "Take two." in text
    assert "Long version" not in nb.telegram_message(pick(), "News.", takes=takes(long_post=""))


def test_standalone_takes_message_shows_the_long_version():
    pack = {"source": "The Verge", "title": "GPT-6", "url": "https://verge.test/gpt6", "light": True,
            "posts": [{"text": "Take one.", "picture": None, "verify_chart": False}], "details": [],
            "check": "", "album": [], "dropped": 0, "long_post": GOOD}
    text, _ = ad.render(pack)
    assert "Long version" in text and "Model 5.2 costs $8 per million" in text
