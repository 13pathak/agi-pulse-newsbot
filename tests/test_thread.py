"""Gemini backups."""
import article_details as ad
import newsbot


def test_a_slow_first_model_moves_on_to_a_backup_after_one_try(monkeypatch):
    tries = []

    def post(url, body, key, model, tries_):
        tries.append((model, tries_))
        if model == "slow":
            raise newsbot.GeminiUnavailable("slow: ReadTimeout")
        return type("R", (), {"ok": True, "json": lambda self: {"candidates": [
            {"content": {"parts": [{"text": '{"posts": []}'}]}}]}})()
    monkeypatch.setattr(newsbot, "_post_gemini", lambda url, body, key, model, tries: post(url, body, key, model, tries))
    ad.call_gemini("p", [], "k", ["slow", "backup"], first_tries=1)
    assert tries == [("slow", 1), ("backup", 1)]
    tries.clear()
    ad.call_gemini("p", [], "k", ["slow", "backup"])          # two tries by default
    assert tries[0] == ("slow", 2)
