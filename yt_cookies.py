"""Turn a copied YouTube Cookie header into the cookies.txt the YT_COOKIES secret needs.

No browser extension needed: copy the `cookie` request header from DevTools (see
"YouTube cookies" in PODCAST_MOMENTS.md), then run

  python yt_cookies.py                 read the clipboard, put cookies.txt back on it
  python yt_cookies.py --out FILE      also write it to FILE (keep it out of the repo)
  python yt_cookies.py --stdin         read the header from stdin instead

Paste the result straight into the YT_COOKIES secret on GitHub. Cookie values are
never printed: only their names, so you can see the login cookies are there.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

DOMAIN = ".youtube.com"
HOST = "www.youtube.com"        # __Host- cookies may not be set for subdomains
LIFETIME = 365 * 24 * 3600      # the header carries no expiry; Google decides the real one
# Any one of these means the copy came from a signed-in session.
LOGIN_COOKIES = ("SID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO", "SAPISID")


def parse_header(text: str) -> list[tuple[str, str]]:
    """'cookie: a=1; b=2' (or just 'a=1; b=2', or quoted) -> [('a', '1'), ('b', '2')]."""
    text = text.strip().strip("'\"").strip()
    if text.lower().startswith("cookie"):
        text = text[len("cookie"):].lstrip(" \t:").strip()
    pairs = []
    for part in text.replace("\r", "").replace("\n", "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip():
            pairs.append((name.strip(), value.strip()))
    return pairs


def to_netscape(pairs: list[tuple[str, str]], now: float | None = None) -> str:
    expires = int((time.time() if now is None else now) + LIFETIME)
    lines = ["# Netscape HTTP Cookie File", ""]
    for name, value in pairs:
        domain, subdomains = (HOST, "FALSE") if name.startswith("__Host-") else (DOMAIN, "TRUE")
        lines.append("\t".join([domain, subdomains, "/", "TRUE", str(expires), name, value]))
    return "\n".join(lines) + "\n"


def read_clipboard() -> str:
    done = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                          capture_output=True, text=True, check=True)
    return done.stdout


def write_clipboard(text: str) -> None:
    # Cookie values are plain ASCII, which clip.exe takes as is.
    subprocess.run(["clip"], input=text.encode("ascii", "replace"), check=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stdin", action="store_true", help="read the header from stdin, not the clipboard")
    ap.add_argument("--out", type=Path, help="also write cookies.txt to this file")
    args = ap.parse_args(argv)

    raw = sys.stdin.read() if args.stdin else read_clipboard()
    if raw.lstrip().startswith("# Netscape"):
        print("The clipboard already holds a cookies.txt: nothing to convert.")
        return 1
    pairs = parse_header(raw)
    if not pairs:
        print("No cookies found. Copy the value of the `cookie` request header first.")
        return 1

    names = [name for name, _ in pairs]
    print(f"{len(pairs)} cookies: {', '.join(names)}")
    if not any(name in LOGIN_COOKIES for name in names):
        print("Warning: no login cookies (SID, __Secure-3PSID, LOGIN_INFO...). "
              "Was the window signed in to YouTube?")

    text = to_netscape(pairs)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"Wrote {args.out}. Delete it once the secret is saved.")
    if not args.stdin:
        write_clipboard(text)
        print("cookies.txt is on the clipboard: paste it into the YT_COOKIES secret.")
    elif not args.out:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
