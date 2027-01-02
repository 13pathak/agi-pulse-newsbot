"""Which Telegram refusals mean a message surely didn't go out; Telegram is faked."""
import pytest

from test_newsbot import Resp
import newsbot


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
    assert not error.rejected


@pytest.mark.parametrize("status,detail", [
    (400, "Bad Request: chat not found"), (400, "Unknown rejection"),
    (401, "Unauthorized"), (429, "Too Many Requests"), (503, "Unavailable"),
])
def test_a_refused_message_is_raised_and_sent_only_once(monkeypatch, status, detail):
    calls = []
    def post(url, **kw):
        calls.append(url)
        return Resp(status=status, payload={"description": detail})
    monkeypatch.setattr(newsbot.requests, "post", post)
    with pytest.raises(newsbot.TelegramError):
        newsbot.send_telegram("t", "1", "draft", [])
    assert len(calls) == 1 and calls[0].endswith("/sendMessage")


def test_a_timeout_does_not_send_a_second_message(monkeypatch):
    calls = []

    def post(url, **kw):
        calls.append(url)
        raise newsbot.requests.ReadTimeout("slow")
    monkeypatch.setattr(newsbot.requests, "post", post)
    with pytest.raises(newsbot.requests.ReadTimeout):
        newsbot.send_telegram("t", "1", "draft", [])
    assert len(calls) == 1
