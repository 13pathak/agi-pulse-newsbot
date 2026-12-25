"""Offline checks for the Cookie header -> cookies.txt converter."""
import http.cookiejar
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yt_cookies as yc


def test_parse_accepts_header_line_and_bare_value():
    want = [("SID", "abc"), ("YSC", "x=y"), ("PREF", "f6=40000000&tz=Asia.Calcutta")]
    for raw in ("cookie: SID=abc; YSC=x=y; PREF=f6=40000000&tz=Asia.Calcutta",
                "Cookie\tSID=abc; YSC=x=y; PREF=f6=40000000&tz=Asia.Calcutta\n",
                "'SID=abc; YSC=x=y; PREF=f6=40000000&tz=Asia.Calcutta'",
                "SID=abc;YSC=x=y;  PREF=f6=40000000&tz=Asia.Calcutta;"):
        assert yc.parse_header(raw) == want


def test_parse_skips_junk():
    assert yc.parse_header("") == []
    assert yc.parse_header("no cookies here") == []


def test_netscape_file_loads_in_cookiejar(tmp_path):
    pairs = [("SID", "abc"), ("__Secure-3PSID", "def"), ("__Host-3PLCT", "ghi")]
    path = tmp_path / "c.txt"
    path.write_text(yc.to_netscape(pairs, now=1_800_000_000))
    jar = http.cookiejar.MozillaCookieJar(str(path))
    jar.load()
    got = {c.name: c for c in jar}
    assert got["SID"].value == "abc" and got["SID"].domain == ".youtube.com"
    assert got["__Secure-3PSID"].secure
    assert got["__Host-3PLCT"].domain == "www.youtube.com"
    assert got["SID"].expires == 1_800_000_000 + yc.LIFETIME


def test_main_stdin_out_never_prints_values(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("cookie: SID=secretvalue; YSC=other"))
    out = tmp_path / "c.txt"
    assert yc.main(["--stdin", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "secretvalue" not in printed and "SID" in printed
    assert "secretvalue" in out.read_text()


def test_main_warns_without_login_cookies(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("YSC=a; VISITOR_INFO1_LIVE=b"))
    assert yc.main(["--stdin", "--out", str(tmp_path / "c.txt")]) == 0
    assert "no login cookies" in capsys.readouterr().out


def test_main_refuses_netscape_input(monkeypatch):
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("# Netscape HTTP Cookie File\n"))
    assert yc.main(["--stdin"]) == 1
