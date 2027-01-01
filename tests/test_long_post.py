"""A longer single post for big stories, offered instead of the thread."""

import article_details as ad
import newsbot as nb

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


def test_standalone_takes_message_shows_the_long_version():
    pack = {"source": "The Verge", "title": "GPT-6", "url": "https://verge.test/gpt6", "light": True,
            "posts": [{"text": "Take one.", "picture": None, "verify_chart": False}], "details": [],
            "check": "", "album": [], "dropped": 0, "long_post": GOOD}
    text, _ = ad.render(pack)
    assert "Long version" in text and "Model 5.2 costs $8 per million" in text
