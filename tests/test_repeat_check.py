"""Offline checks: a reworded repeat is left out, a new development or a failed check is not."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import newsbot as nb
import repeat_check as rc

NOW = datetime(2026, 12, 26, 3, 45, tzinfo=timezone.utc)
SENT = {"headline": "SoftBank halts SB Energy IPO plan", "ts": "2026-12-25T02:31:06+00:00",
        "post": "SoftBank Group has suspended the IPO plan for data center developer SB Energy."}
AGAIN = {"headline": "SoftBank pauses SB Energy unit IPO plan", "post": "SoftBank has paused plans to list SB Energy."}


def answer(monkeypatch, chance):
    asked = []

    def decide(text, questions, api_key, model):
        asked.append(text)
        if isinstance(chance, Exception):
            raise chance
        return {q: {"noul": chance} for q in questions}
    monkeypatch.setattr(nb, "call_decisions", decide)
    return asked


def test_a_reworded_repeat_is_left_out(monkeypatch):
    asked = answer(monkeypatch, 0.95)
    other = {"headline": "Tencent releases open-weight Hy4.1 Flash model", "post": "p"}
    assert rc.drop_repeats([AGAIN, other], [SENT], "k", "m") == [other]
    assert len(asked) == 1 and SENT["post"] in asked[0] and "Tencent" not in asked[0]


def test_the_same_launch_with_an_extra_detail_is_left_out(monkeypatch):
    # 30 Dec 2026: this pair scored 0.68 and went out twice, two days apart.
    sent = {"headline": "Andhra Pradesh launches AI Living Labs to boost tech skills", "post": "p"}
    again = {"headline": "Andhra Pradesh launches AI Living Labs with GPU access", "post": "p"}
    answer(monkeypatch, 0.68)
    assert rc.drop_repeats([again], [sent], "k", "m") == []


# 31 Dec 2026: both went out, three hours apart, with only "Tencent" shared by the headlines.
LETTER = {"headline": "Tencent letter outlines corporate AI strategy adjustments",
          "post": "Tencent management outlined an internal strategy directing all core business units "
                  "to operate at the forefront of AI development."}
OVERHAUL = {"headline": "Tencent announces company-wide AI overhaul for core businesses",
            "post": "Tencent plans to move all core businesses to AI operations in 2027. The Shenzhen-based "
                    "company aims to remove internal operational silos to match industry developments."}


@pytest.mark.parametrize("chance, kept", [(0.9, False), (0.7, True)])
def test_a_repeat_with_another_headline_is_found_by_its_post(monkeypatch, chance, kept):
    asked = answer(monkeypatch, chance)   # weaker evidence than a shared headline: 0.7 is not enough
    assert rc.drop_repeats([OVERHAUL], [SENT, LETTER], "k", "m") == ([OVERHAUL] if kept else [])
    assert len(asked) == 1 and LETTER["post"] in asked[0] and "SoftBank" not in asked[0]


def test_words_most_stories_share_do_not_make_a_pair(monkeypatch):
    asked = answer(monkeypatch, 1.0)
    covered = [{"headline": f"Startup{n} raises funding", "post": "The startup raises million yuan."} for n in range(5)]
    pick = {"headline": "Manifold secures Series A1", "post": "The startup raises million yuan."}
    assert rc.drop_repeats([pick], covered, "k", "m") == [pick] and asked == []


@pytest.mark.parametrize("chance", [0.3, nb.GeminiUnavailable("HTTP 503")])
def test_a_new_development_or_a_failed_check_keeps_the_draft(monkeypatch, chance):
    answer(monkeypatch, chance)
    assert rc.drop_repeats([AGAIN], [SENT], "k", "m") == [AGAIN]


def test_nothing_similar_asks_nothing(monkeypatch):
    asked = answer(monkeypatch, 1.0)
    pick = {"headline": "SoftBank invests in robotics", "post": "p"}
    assert rc.drop_repeats([pick], [SENT], "k", "m") == [pick] and asked == []
    assert rc.drop_repeats([AGAIN], [SENT], "k", "") == [AGAIN] and asked == []


@pytest.mark.parametrize("on, messages", [(True, 0), (False, 1)])
def test_a_repeat_is_not_sent_or_looked_at_again(tmp_path, monkeypatch, on, messages):
    item = {"id": "a1", "source": "ET", "title": "IPO pause", "url": "https://et.test/a", "snippet": "s",
            "published": NOW, "image": ""}
    config = {"settings": {"max_drafts_per_run": 1, "min_importance": 7, "decision_model": "m",
                           "repeat_check": on}, "persona": "p", "keywords": [], "feeds": []}
    cfg, state = tmp_path / "config.yaml", tmp_path / "state.json"
    cfg.write_text(yaml.safe_dump(config))
    state.write_text(json.dumps({"seen": {}, "covered": [SENT]}))
    sent = []
    answer(monkeypatch, 0.95)
    monkeypatch.setattr(nb, "collect_candidates", lambda *a, **k: [item])
    monkeypatch.setattr(nb, "call_gemini", lambda *a, **k: {"picks": [
        {"primary_id": "c0", "importance": 7, "urgency": "timely", **AGAIN}]})
    monkeypatch.setattr(nb, "send_telegram", lambda *a, **k: sent.append(a))
    for name in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(name, "x")
    assert nb.run(now=NOW, config_path=cfg, state_path=state) == 0
    saved = json.loads(state.read_text())
    assert len(sent) == messages and "a1" in saved["seen"] and saved["pending"] == []
