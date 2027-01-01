"""Public list scans, billing boundaries and fallback. No network or credentials."""
import json
import os
import subprocess
from datetime import datetime, timedelta

import pytest
import requests
import yaml

import hot_posts as hp
import monid_x as mx
import newsbot as nb
import trending as tr

NOW = datetime(2027, 1, 2, 11, 5, tzinfo=nb.IST)
CFG = hp.settings(nb.load_config())


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(mx, "LEDGER", tmp_path / "monid_x.json")
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("unexpected request"))
    monkeypatch.setenv("MONID_API_KEY", "fake")
    monkeypatch.delenv("MONID_X_RESERVED", raising=False)


def test_schedule_and_monthly_ceiling():
    calls = [mx.plan(CFG, n) for n in range(1, 11)]
    assert [len(batch) for batch in calls] == [2,2,2,2,1,2,2,2,2,1]
    for ident in CFG["x_lists"]:
        assert sum((mx.LIST, {"list_id": ident}) in batch for batch in calls) == 3
    assert sum((mx.TRENDS, {"limit": 50}) in batch for batch in calls) == 3
    assert 18 * 31 * mx.CALL_MICROS <= mx.MONTH_MICROS <= 400000
    assert not mx.plan({**CFG, "monid_x": False}, 1)
    assert not mx.plan({**CFG, "x_lists": ["private", "https://bad"]}, 2)


def test_ledger_counts_failures_and_cannot_repeat_or_exceed_cap(monkeypatch):
    monkeypatch.setattr(mx, "MONTH_MICROS", 3 * mx.CALL_MICROS)
    assert mx.reserve(CFG, 2, NOW, mx.LEDGER)
    assert not mx.reserve(CFG, 2, NOW, mx.LEDGER)
    assert not mx.reserve(CFG, 3, NOW, mx.LEDGER)
    assert not mx.reserve(CFG, 1, NOW + timedelta(days=1), mx.LEDGER)
    assert mx.reserve(CFG, 1, NOW.replace(month=2), mx.LEDGER)
    assert json.loads(mx.LEDGER.read_text())["slots"] == {"2027-02-02/1": 1112}
    mx.LEDGER.write_text("invalid")
    with pytest.raises(ValueError):
        mx.reserve(CFG, 2, NOW.replace(month=2), mx.LEDGER)


def resp(body, status=200):
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body).encode()
    return r


def price(endpoint, amount="0.000556"):
    return resp({"attributes": {"provider": "everyinfra", "endpoint": endpoint,
                                "account_price": {"currency": "USD", "type": "fixed", "amount": amount}}})


def post(**kw):
    return {"text": "Where do local LLMs have an advantage over Claude?", "id": "123",
            "author_username": "writer", "posted_at": NOW.isoformat(), "like_count": 100,
            "reply_count": 12, "retweet_count": 3, **kw}


def test_cloud_batch_uses_only_reserved_calls_and_redacts_authors(monkeypatch, caplog):
    assert mx.reserve(CFG, 2, NOW, mx.LEDGER)
    monkeypatch.setenv("MONID_X_RESERVED", "2027-01-02/2")
    monkeypatch.setattr(hp, "load_reddit", lambda *a: ([], ""))
    calls = []

    def get(url, **kwargs):
        assert url.startswith("https://api.monid.ai/odp/offerings/everyinfra--")
        return price(mx.TRENDS if url.endswith("trending") else mx.LIST)

    def submit(url, json, headers, **kwargs):
        assert url == "https://api.monid.ai/v1/run"
        assert headers["Authorization"] == "Bearer fake" and not kwargs["allow_redirects"]
        assert json["maxCost"] == 0.000556 and json["provider"] == "everyinfra"
        calls.append((json["endpoint"], json["input"]["body"]))
        if json["endpoint"] == mx.LIST:
            output = {"data": {"posts": [post(), post(id="45", text="Sports"), post(is_repost=True)]}}
        else:
            output = {"trends": [{"name": "Claude"}, {"name": "Football"}]}
        return resp({"status": "COMPLETED", "output": output})

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests, "post", submit)
    items, note = hp.gather(NOW, CFG, set(), paid_slot=2)
    assert calls == mx.plan(CFG, 2) and not note
    assert len(items) == 2 and items[0]["trend"] and items[0]["title"] == "Claude"
    assert items[1]["url"] == "https://x.com/i/status/123" and items[1]["handle"] == "writer"
    assert "12 replies" in items[1]["signal"]
    assert "writer" not in caplog.text + mx.LEDGER.read_text()
    assert post()["text"] not in caplog.text + mx.LEDGER.read_text()


@pytest.mark.parametrize("changes", [
    {"posted_at": (NOW - timedelta(hours=25)).isoformat()}, {"is_pinned": True},
    {"protected": True}, {"possibly_sensitive": True}, {"text": "Soccer"},
    {"id": "1/../2"}, {"author_username": "bad/user"}, {"posted_at": (NOW + timedelta(hours=1)).isoformat()},
    {"like_count": 1, "retweet_count": 0, "reply_count": 0}])
def test_filters(changes):
    assert mx.parse_post(post(**changes), NOW) is None


def test_no_charge_on_preview_missing_or_old_reservation(monkeypatch):
    monkeypatch.setattr(hp, "load_reddit", lambda *a: ([{"key": "ok"}], ""))
    assert mx.load(NOW, CFG, 2)[0] is None
    monkeypatch.setenv("MONID_X_RESERVED", "2027-01-02/2")
    assert mx.load(NOW, CFG, 2)[0] is None
    assert mx.reserve(CFG, 2, NOW, mx.LEDGER)
    assert mx.load(NOW, CFG, 3)[0] is None
    assert hp.gather(NOW, CFG, set()) == ([{"key": "ok"}], "")
    monkeypatch.delenv("MONID_API_KEY")
    assert mx.load(NOW, CFG, 2)[0] is None


def test_price_increase_or_unexpected_endpoint_prevents_post(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: price(mx.LIST, "0.000557"))
    assert not mx.price_ok("/twitter/search")
    assert not mx.fetch(mx.plan(CFG, 1), "fake", NOW)["talk"]


def test_redacted_payment_failure_leaves_reddit(monkeypatch, caplog):
    assert mx.reserve(CFG, 1, NOW, mx.LEDGER)
    monkeypatch.setenv("MONID_X_RESERVED", "2027-01-02/1")
    monkeypatch.setattr(hp, "load_reddit", lambda *a: ([{"key": "thread"}], ""))
    monkeypatch.setattr(requests, "get", lambda *a, **k: price(mx.LIST))
    calls = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: calls.append(1) or resp({"error": "private-detail"}, 402))
    items, note = hp.gather(NOW, CFG, set(), paid_slot=1)
    assert items == [{"key": "thread"}] and note and calls == [1]
    assert "private-detail" not in caplog.text


def test_actions_publishes_reservation_before_granting_reads(tmp_path):
    job = yaml.safe_load((hp.ROOT / ".github/workflows/newsbot.yml").read_text())["jobs"]["run"]
    step = next(s for s in job["steps"] if s.get("id") == "reserve_x")
    assert "refs/heads/main" in step["if"] and "normal" in step["if"]
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    checkout = tmp_path / "bot"
    subprocess.run(["git", "clone", "-q", str(origin), str(checkout)], check=True)
    (checkout / "state").mkdir()
    (checkout / "monid_x.py").write_text('open("state/monid_x.json", "w").write("{}")\nprint("2027-01-02/2")')
    output = tmp_path / "step"
    env = {**os.environ, "GITHUB_OUTPUT": str(output), "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=checkout, env=env, check=True)
    assert output.read_text().strip() == "stamp=2027-01-02/2"
    assert subprocess.check_output(["git", "show", "main:state/monid_x.json"], cwd=origin) == b"{}"


def test_live_check_once_per_day_and_never_delivers(monkeypatch, capsys):
    assert mx.reserve(CFG, "check", NOW, mx.LEDGER)
    assert not mx.reserve(CFG, "check", NOW, mx.LEDGER)
    assert json.loads(mx.LEDGER.read_text())["slots"]["2027-01-02/check"] == 3336
    monkeypatch.setenv("MONID_X_RESERVED", "2027-01-02/check")
    monkeypatch.setattr(hp, "load_reddit", lambda *a: ([{"title": "private"}], ""))
    monkeypatch.setattr(mx, "fetch", lambda calls, *a: {"talk": [post()]} if len(calls) == 6 else {})
    assert mx.check(NOW, CFG) == 0
    output = capsys.readouterr().out
    assert "1 eligible X" in output and "private" not in output and "writer" not in output
