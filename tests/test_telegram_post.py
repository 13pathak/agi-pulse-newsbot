"""Real sockets: a reset while connecting is retried, one after sending never is."""
import socket
import struct
import threading

import pytest
import requests

import newsbot

OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"


@pytest.fixture
def server(monkeypatch):
    """Hands each connection to `handle(conn, number)`, then resets it."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    waits = []
    monkeypatch.setattr(newsbot.time, "sleep", waits.append)
    listener = socket.create_server(("127.0.0.1", 0))
    seen = []

    def start(handle):
        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                seen.append(1)
                handle(conn, len(seen))
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                conn.close()   # linger 0: a reset, not a normal close
        threading.Thread(target=serve, daemon=True).start()
        return f"127.0.0.1:{listener.getsockname()[1]}"

    yield start, seen, waits
    listener.close()


def test_a_reset_during_the_tls_handshake_is_retried(server):
    start, seen, waits = server
    host = start(lambda conn, n: conn.recv(10))
    with pytest.raises(requests.ConnectionError):
        newsbot.telegram_post(f"https://{host}/sendMessage", json={}, timeout=5)
    assert len(seen) == 3 and waits == list(newsbot.TELEGRAM_CONNECT_WAITS)


def test_a_reset_after_the_message_was_sent_is_not_retried(server):
    start, seen, waits = server
    host = start(lambda conn, n: conn.recv(65536))
    with pytest.raises(requests.ConnectionError):
        newsbot.telegram_post(f"http://{host}/sendMessage", json={"text": "hi"}, timeout=5)
    assert len(seen) == 1 and waits == []


def test_a_refused_connection_then_success(server, monkeypatch):
    start, seen, waits = server
    host = start(lambda conn, n: (conn.recv(65536), conn.sendall(OK), conn.shutdown(socket.SHUT_WR), conn.recv(1)))
    with socket.create_server(("127.0.0.1", 0)) as spare:
        closed = f"127.0.0.1:{spare.getsockname()[1]}"
    post, tried = requests.post, []

    def first_refused(url, **kwargs):
        tried.append(url)
        return post(url.replace(host, closed) if len(tried) == 1 else url, **kwargs)

    monkeypatch.setattr(newsbot.requests, "post", first_refused)
    assert newsbot.telegram_post(f"http://{host}/sendMessage", json={}, timeout=5).ok
    assert len(tried) == 2 and waits == [2] and len(seen) == 1
