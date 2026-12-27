"""Arena leaderboards: a story when a model leads a board for the first time. Fake Hugging Face, fixed clock."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from test_newsbot import NOW as FEEDS_DAY, env  # noqa: F401  (also puts the repo on the path)
import arena_watch as aw
import article_details as ad
import newsbot as nb

NOW = datetime(2026, 12, 25, 5, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]
BOARDS = {"text_style_control": 8, "webdev": 8, "text_to_video": 7, "agent": 8}


def row(model, org, rating, spread=5.0, votes=2000):
    return {"model_name": model, "organization": org, "rating": rating, "rating_lower": rating - spread,
            "rating_upper": rating + spread, "vote_count": votes, "category": "overall"}


def agent_row(model, org, score, spread=0.05):
    return {"model_name": model, "organization": org, "score": score, "score_ci_lower": score - spread,
            "score_ci_upper": score + spread, "category": "overall"}


ASTRA = row("GPT-6.3 Astra (Max)", "openai", 1552)
CARBON = row("Gemini 4 Carbon (High)", "google", 1529)
ARGON = row("Gemini 4 Argon (High)", "google", 1523)


class Hub:
    """Hugging Face with one dataset: each board's published rankings by day."""

    def __init__(self):
        self.sha, self.served, self.calls, self.broken, self.down = "rev1", None, [], {}, False
        self.boards = {"text_style_control": {"2026-10-28": [CARBON, ARGON]},
                       "webdev": {"2026-10-28": [ARGON, CARBON]},
                       "text_to_video": {"2026-10-28": [CARBON, ARGON]},
                       "agent": {"2026-10-28": [agent_row("Claude Opus 5.5 (Max)", "anthropic", 0.29),
                                                agent_row("GPT-6.3 Astra (Max)", "openai", 0.28)]}}

    def publish(self, day, **boards):
        self.sha = f"rev-{day}"
        for board, rows in boards.items():
            self.boards[board][day] = rows

    def get(self, url, params=None, headers=None, timeout=None):
        if self.down:
            raise aw.requests.ConnectionError("down")
        if url == aw.INFO_URL:
            self.calls.append("info")
            return Reply({"sha": self.sha})
        assert url == aw.FILTER_URL
        board, days = params["config"], self.boards[params["config"]]
        self.calls.append((board, params["split"]))
        if self.broken.get(board, 0) > 0:
            self.broken[board] -= 1
            return Reply({"error": "the dataset index is loading"}, 503)
        if params["split"] == "latest":
            day = max(days)
            rows = [{**r, "rank": n, "leaderboard_publish_date": day} for n, r in enumerate(days[day], 1)][:3]
        else:
            until = re.search(r"<='([\d-]+)'", params["where"])[1]
            rows = [{**days[day][0], "rank": 1, "leaderboard_publish_date": day} for day in sorted(days) if day <= until]
        page = rows[params["offset"]:params["offset"] + params["length"]]
        return Reply({"rows": [{"row": r} for r in page], "num_rows_total": len(rows)},
                     headers={"X-Revision": self.served or self.sha})


class Reply:
    def __init__(self, payload, status=200, headers=None):
        self.payload, self.status_code, self.headers = payload, status, headers or {}

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise aw.requests.HTTPError(str(self.status_code))


@pytest.fixture
def hub(monkeypatch, tmp_path):
    hub = Hub()
    monkeypatch.setattr(aw.requests, "get", hub.get)
    monkeypatch.setattr(aw.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(aw, "MARKER_PATH", tmp_path / "arena.json")
    monkeypatch.setattr(nb, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(nb, "load_config", lambda *a: {"settings": {"min_importance": 7},
                                                       "arena": {"enabled": True, "boards": BOARDS}})
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    return hub


def pending():
    return nb.load_state(nb.STATE_PATH)["pending"]


def seeded(hub):
    assert aw.run(now=NOW) == 0
    hub.calls.clear()


# ───────────────────────── when there is a story ─────────────────────────

def test_the_first_look_only_remembers_who_leads(hub):
    seeded(hub)
    assert pending() == []
    assert aw.load_marker()["boards"]["webdev"] == {"leader": "Gemini 4 Argon (High)", "date": "2026-10-28",
                                                    "revision": "rev1"}


def test_an_unchanged_dataset_costs_one_request_and_writes_nothing(hub):
    seeded(hub)
    before = aw.MARKER_PATH.stat().st_mtime_ns
    aw.run(now=NOW)
    assert hub.calls == ["info"] and aw.MARKER_PATH.stat().st_mtime_ns == before


def test_a_new_leader_joins_the_news_queue_once(hub):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON, ARGON])
    aw.run(now=NOW)
    aw.run(now=NOW)
    [pick] = pending()
    assert pick["headline"] == "OpenAI's GPT-6.3 Astra (Max) takes first place on Arena's text leaderboard"
    assert pick["post"] == ("OpenAI's GPT-6.3 Astra (Max) now ranks first on Arena's text leaderboard, which scores AI "
                            "models by people's votes. It is 23 points ahead of Google's Gemini 4 Carbon (High), the "
                            "previous leader.")
    assert pick["importance"] == 8 and pick["tag"] == ["OpenAI"]
    assert "since 28 October 2026" in pick["item"]["snippet"]
    assert aw.load_marker()["boards"]["text_style_control"]["leader"] == "GPT-6.3 Astra (Max)"


def test_a_leader_that_comes_back_is_not_news(hub):
    hub.boards["text_style_control"] = {"2026-10-15": [ARGON, CARBON], "2026-10-28": [CARBON, ARGON]}
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ARGON, CARBON])
    aw.run(now=NOW)
    assert pending() == [] and aw.load_marker()["boards"]["text_style_control"]["leader"] == "Gemini 4 Argon (High)"


@pytest.mark.parametrize("old, new", [
    ("gemini-4-argon-high", "Gemini 4 Argon (High)"),                    # Arena renamed its models in October 2026
    ("claude-opus-4-6", "claude-opus-4-6-thinking"),
    ("Claude Fable 5.2 (xHigh)", "Claude Fable 5.2 (Max)"),
    ("gpt-5.6-sol-xhigh (codex-harness)", "GPT-5.6 Sol (xHigh)"),
    ("qwen3.8-max-0902", "Qwen3.8-Max"),
])
def test_the_same_model_under_another_name_is_not_news(old, new):
    assert aw.same_model(old, new) and aw.same_model(new, old)


@pytest.mark.parametrize("old, new", [
    ("Gemini 4 Argon (High)", "Gemini 4 Carbon (High)"), ("Claude Opus 5 (High)", "Claude Opus 5.5 (High)"),
    ("claude-opus-4-6-thinking", "claude-opus-4-7-thinking"), ("Qwen3.8-Max", "Qwen3.8-Plus"),
    ("GPT-Image-2.5 Sunburst", "GPT-Image-2.6 Sunburst (Medium)"),
])
def test_another_version_is_another_model(old, new):
    assert not aw.same_model(old, new)


def test_one_model_taking_several_boards_is_one_story(hub):
    seeded(hub)
    high = {**ASTRA, "model_name": "GPT-6.3 Astra (High)"}
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON], webdev=[high, ARGON], text_to_video=[ASTRA, CARBON])
    aw.run(now=NOW)
    [pick] = pending()
    # Two effort levels lead, so the story names the model without either.
    assert pick["post"].startswith("OpenAI's GPT-6.3 Astra now ranks first on three Arena leaderboards: "
                                   "text, code and text-to-video. On text, it is 23 points ahead of")


def test_two_models_are_two_stories(hub):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON], webdev=[row("Claude Opus 6", "anthropic", 1900), ARGON])
    aw.run(now=NOW)
    assert {pick["item"]["source"] for pick in pending()} == {"Arena"} and len(pending()) == 2


# ───────────────────────── what the post may claim ─────────────────────────

def test_a_narrow_lead_is_called_uncertain(hub):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[row("GPT-6.3 Astra (Max)", "openai", 1530.2, 9), CARBON])
    aw.run(now=NOW)
    [pick] = pending()
    assert "It is 1 point ahead of" in pick["post"]
    assert "Their score ranges overlap, so the order could still change." in pick["post"]
    assert "order uncertain" in pick["item"]["snippet"] and "check it still leads" in pick["editor_note"]


def test_the_agent_board_has_no_points_or_votes(hub):
    seeded(hub)
    hub.publish("2026-12-24", agent=[agent_row("Claude Fable 5.2 (Max)", "anthropic", 0.45),
                                     agent_row("Claude Opus 5.5 (Max)", "anthropic", 0.29)])
    aw.run(now=NOW)
    [pick] = pending()
    assert "real agent sessions" in pick["post"] and "It is ahead of Anthropic's Claude Opus 5.5 (Max)" in pick["post"]
    assert not re.search(r"vote|point", pick["post"] + pick["item"]["snippet"].replace("not votes", ""))


def test_a_company_already_in_the_name_is_not_repeated():
    assert aw.owned(row("Amazon-Web-Search-Agent", "amazon", 1)) == "Amazon-Web-Search-Agent"
    assert aw.owned(row("Kimi K3", "moonshot", 1)) == "Moonshot AI's Kimi K3"
    assert aw.owned(row("Mystery", "", 1)) == "Mystery"


def test_the_longest_names_still_fit_a_post_without_warnings(hub):
    seeded(hub)
    first = row("Gemini 3.1 Flash Image Preview (nano-banana-2) [web-search]", "google", 1600, 90)
    second = row("ChatGPT Image Latest High Fidelity (20251216)", "openai", 1590, 90)
    hub.publish("2026-12-24", text_style_control=[first, second], webdev=[first, second], text_to_video=[first, second])
    aw.run(now=NOW)
    [pick] = pending()
    assert nb.x_len(pick["post"]) <= 280 and not nb.news_tells(pick["post"])
    assert len(pick["item"]["snippet"]) <= 1500   # what the takes are given (newsbot.followup_entry)


# ───────────────────────── the message ─────────────────────────

def test_the_story_is_one_normal_news_message_with_takes_and_buttons(hub, monkeypatch):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON, ARGON])
    aw.run(now=NOW)
    [pick] = pending()

    def no_page(url):
        raise AssertionError("the story is its data: no page may be read")
    monkeypatch.setattr(ad, "fetch_article", no_page)
    prompts = []

    def gemini(prompt, images, api_key, models, **kw):
        prompts.append(prompt)
        return {"posts": [{"text": f"GPT-6.3 Astra leads Gemini by 23 points. Does take {word} matter to anyone?"}
                          for word in ("one", "two", "three")] + [{"text": "Astra is 99 points ahead."}]}
    monkeypatch.setattr(ad, "call_gemini", gemini)
    entry = nb.followup_entry(pick, {"takes_for_all_stories": True, "long_post_min_importance": 7}, NOW)
    pack = ad.build_for_entry(entry, "key", {"takes_judge": False}, True)
    assert len(prompts) == 1 and "2,000 comparisons" in prompts[0]
    assert len(pack["posts"]) == 3 and not any("99" in post["text"] for post in pack["posts"])   # number check

    text = nb.telegram_message(pick, pick["post"], takes=pack, handles={"OpenAI": "OpenAI"})
    assert "summary only" not in text and "reword" not in text
    assert nb.copyable(pick["post"]) in text and all(nb.copyable(post["text"]) in text for post in pack["posts"])
    assert "📰 <b>Arena</b> · importance 8/10" in text and "@OpenAI" in text
    buttons = nb.thread_buttons(pick["post"], pack, "take", pick["item"]["url"], pick["id"])
    assert [len(line) for line in buttons] == [3, 3, 1]


@pytest.mark.parametrize("other_news", [False, True])   # True: Gemini ranks other stories while this one waits
def test_the_news_bot_sends_the_queued_story_once_and_remembers_it(env, monkeypatch, other_news):
    config = yaml.safe_load(env["cfg"].read_text())
    config["settings"].update(quiet_hours_ist=[], takes_for_all_stories=True, takes_judge=False, include_link=False,
                              show_source=False)   # as in config.yaml
    config.update(feeds=config["feeds"] if other_news else [], x_posting={"enabled": True})
    env["cfg"].write_text(yaml.safe_dump(config))
    top = [{**r, "leaderboard_publish_date": "2026-11-05"} for r in (ASTRA, CARBON, ARGON)]
    event = {"board": "text_style_control", "top": top, "date": "2026-11-05", "previous": CARBON, "since": "2026-10-28"}
    [pick] = aw.make_picks([event], BOARDS)
    state = nb.load_state(env["state"])
    nb.enqueue_picks(state, [pick], FEEDS_DAY, config["settings"])
    nb.save_state(state, FEEDS_DAY, env["state"])
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **kw: {"posts": [
        {"text": f"GPT-6.3 Astra leads Gemini by 23 points. Does take {word} matter?"} for word in ("one", "two", "three")]})

    for minutes in (0, 15):   # the next run must not send it again
        assert nb.run(now=FEEDS_DAY + timedelta(minutes=minutes), config_path=env["cfg"], state_path=env["state"]) == 0
    [message] = [m for m in env["sent"] if "<b>Arena</b>" in m["text"]]
    assert len(env["sent"]) == (3 if other_news else 1)
    assert any("GPT-6.3 Astra (Max) takes first place" in prompt for prompt in env["prompts"]) == other_news
    assert nb.copyable(pick["post"]) in message["text"] and message["text"].count("Does take") == 3
    rows = message["reply_markup"]["inline_keyboard"]
    assert [b["text"] for b in rows[0]] == ["🤖 Queue A", "🤖 Queue B", "🤖 Queue C"]
    assert [b["text"] for b in rows[1]] == ["✅ Post A on X", "✅ Post B on X", "✅ Post C on X"]
    saved = nb.load_state(env["state"])
    assert saved["pending"] == [] and [c["source"] for c in saved["covered"]].count("Arena") == 1
    assert saved["x_drafts"][nb.item_id(pick["item"]["url"], "")]["post"] == pick["post"]


def test_every_story_has_its_own_link_so_each_gets_takes(hub):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON])
    aw.run(now=NOW)
    hub.publish("2026-12-26", text_style_control=[row("Claude Opus 6", "anthropic", 1600), ASTRA])
    aw.run(now=NOW + timedelta(days=1))
    links = {nb.normalize_url(pick["item"]["url"]) for pick in pending()}
    assert len(links) == 2 and all(link.startswith("https://arena.ai/leaderboard?") for link in links)


# ───────────────────────── when something goes wrong ─────────────────────────

def test_a_loading_board_is_asked_again(hub):
    hub.broken = {"webdev": 2}
    seeded(hub)
    assert "webdev" in aw.load_marker()["boards"]


def test_a_story_waits_for_a_board_that_failed_so_it_stays_one_story(hub):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON], webdev=[ASTRA, ARGON])
    hub.broken = {"webdev": 3}
    aw.run(now=NOW)
    assert pending() == [] and aw.load_marker()["boards"]["text_style_control"]["revision"] == "rev1"
    aw.run(now=NOW + timedelta(minutes=15))
    [pick] = pending()
    assert "two Arena leaderboards: text and code" in pick["post"] and "held_since" not in aw.load_marker()


def test_a_board_that_stays_broken_holds_a_story_for_two_hours_at_most(hub):
    seeded(hub)
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON])
    hub.broken = {"webdev": 1000}
    for minutes in (0, 60, 119):
        aw.run(now=NOW + timedelta(minutes=minutes))
        assert pending() == []
    aw.run(now=NOW + timedelta(minutes=121))
    assert len(pending()) == 1


def test_hugging_face_being_down_changes_nothing(hub):
    seeded(hub)
    before = aw.MARKER_PATH.read_text(encoding="utf-8")
    hub.down = True
    assert aw.run(now=NOW) == 0
    assert aw.MARKER_PATH.read_text(encoding="utf-8") == before


def test_boards_served_from_an_older_version_are_read_again(hub):
    seeded(hub)
    new = hub.boards["text_style_control"]
    hub.sha, hub.served = "rev2", "rev1"      # published, but the endpoint has not caught up
    aw.run(now=NOW)
    assert pending() == []
    new["2026-12-24"], hub.served = [ASTRA, CARBON], None
    aw.run(now=NOW)
    assert len(pending()) == 1


def test_a_story_already_sent_is_not_queued_again_if_the_marker_was_lost(hub):
    seeded(hub)
    marker = aw.MARKER_PATH.read_text(encoding="utf-8")
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON])
    aw.run(now=NOW)
    state = nb.load_state(nb.STATE_PATH)
    nb.remember_story(state, state["pending"].pop(), NOW)      # delivered by the news bot
    nb.save_state(state, NOW, nb.STATE_PATH)
    aw.MARKER_PATH.write_text(marker, encoding="utf-8")
    aw.run(now=NOW)
    assert pending() == []


def test_a_story_another_outlet_already_brought_is_left_out(hub, monkeypatch):
    import repeat_check
    seeded(hub)
    monkeypatch.setenv("GEMINI_API_KEY", "key")
    monkeypatch.setattr(nb, "load_config", lambda *a: {
        "settings": {"min_importance": 7, "repeat_check": True, "decision_model": "m"},
        "arena": {"enabled": True, "boards": BOARDS}})
    monkeypatch.setattr(repeat_check, "drop_repeats", lambda picks, covered, key, model: [])
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON])
    aw.run(now=NOW)
    assert pending() == [] and aw.load_marker()["boards"]["text_style_control"]["leader"] == "GPT-6.3 Astra (Max)"


def test_a_ranking_published_days_late_is_noted_but_not_sent(hub, caplog):
    seeded(hub)
    hub.publish("2026-12-20", text_style_control=[ASTRA, CARBON])
    aw.run(now=NOW)
    assert pending() == [] and "not queued, too old" in caplog.text
    assert aw.load_marker()["boards"]["text_style_control"]["leader"] == "GPT-6.3 Astra (Max)"


def test_a_long_history_is_read_page_by_page(hub, monkeypatch):
    monkeypatch.setattr(aw, "PAGE_SIZE", 2)
    hub.boards["webdev"] = {f"2026-10-{day:02}": [ARGON, CARBON] for day in range(1, 6)}
    assert len(aw.past_leaders("webdev", "2026-10-05", float("inf"))) == 5


def test_print_saves_nothing_and_off_means_off(hub, monkeypatch, capsysbinary):
    seeded(hub)
    before = aw.MARKER_PATH.read_text(encoding="utf-8")
    hub.publish("2026-12-24", text_style_control=[ASTRA, CARBON])
    aw.run(print_only=True, now=NOW)
    assert b"STORY 8/10: OpenAI's GPT-6.3 Astra (Max)" in capsysbinary.readouterr().out
    assert aw.MARKER_PATH.read_text(encoding="utf-8") == before and not nb.STATE_PATH.exists()
    monkeypatch.setattr(nb, "load_config", lambda *a: {"settings": {}, "arena": {"enabled": False}})
    hub.calls.clear()
    assert aw.run(now=NOW) == 0 and hub.calls == []


# ───────────────────────── set-up ─────────────────────────

def test_every_configured_board_has_a_name_and_can_reach_the_queue():
    config = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    boards = aw.settings(config)["boards"]
    assert boards and set(boards) <= set(aw.LABELS)
    assert all(config["settings"]["min_importance"] <= score <= 10 for score in boards.values())


def test_the_workflow_runs_it_before_the_news_bot_and_saves_its_state():
    steps = yaml.safe_load((ROOT / ".github/workflows/newsbot.yml").read_text(encoding="utf-8"))["jobs"]["run"]["steps"]
    by_name = {step.get("name"): n for n, step in enumerate(steps)}
    arena = steps[by_name["Arena leaderboards"]]
    assert by_name["Arena leaderboards"] < by_name["Run bot"]
    assert arena["continue-on-error"] is True and arena["timeout-minutes"] <= 5
    assert "state/arena.json" in steps[by_name["Save state"]]["run"]
    assert json.dumps(arena).count("TELEGRAM") == 0
