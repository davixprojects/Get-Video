"""
Get Video - finds the direct video address for a Pinterest / Instagram / YouTube link.

  GET /api/get?url=<link>               -> JSON { url, title, ext, thumbnail, platform }
  GET /api/get?url=<link>&redirect=1    -> 302 redirect straight to the video file
                                           (this is what the iPhone Shortcut uses)

Optional env vars (set in Vercel > Project > Settings > Environment Variables):
  ACCESS_KEY          if set, every request must include &key=<ACCESS_KEY>
  INSTAGRAM_COOKIES   contents of a cookies.txt (Netscape format) from a logged-in
                      Instagram browser session - helps when Instagram blocks requests
"""

from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
import json
import os
import re
import urllib.request

import yt_dlp

UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
URL_RE = re.compile(r"https?://[^\s<>\"']+")
BARE_RE = re.compile(
    r"(?:www\.|[a-z]{2}\.)?(?:pin\.it|pinterest\.[a-z.]+|instagram\.com|youtu\.be|youtube\.com)/[^\s<>\"']+",
    re.I,
)

# One file with both picture and sound, over plain https (no streaming playlists),
# preferring mp4 so iPhone Photos accepts it.
FORMAT = (
    "best[ext=mp4][protocol^=http][vcodec!=none][acodec!=none]"
    "/best[protocol^=http][vcodec!=none][acodec!=none]"
    "/best[ext=mp4][protocol^=http]"
    "/best[protocol^=http]"
    "/best"
)


def pick_url(text):
    """Pull the video link out of whatever was sent (handles double-encoded links)."""
    text = text or ""
    for _ in range(3):  # Shortcuts sometimes encodes the link twice
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    m = URL_RE.search(text)
    if m:
        return m.group(0).rstrip(".,)")
    m = BARE_RE.search(text)  # e.g. "pin.it/abc" with no https://
    return "https://" + m.group(0).rstrip(".,)") if m else None


def expand_short_link(url):
    """pin.it/xxxx short links -> full pinterest.com/pin/... link."""
    if urlparse(url).netloc.lower().endswith("pin.it"):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.geturl()
    return url


def cookie_file():
    data = os.environ.get("INSTAGRAM_COOKIES")
    if not data:
        return None
    path = "/tmp/ig_cookies.txt"
    with open(path, "w") as f:
        f.write(data)
    return path


def find_video(url):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": FORMAT,
        "cachedir": False,
        "socket_timeout": 15,
        "http_headers": {"User-Agent": UA},
    }
    cookies = cookie_file()
    if cookies and "instagram.com" in url:
        opts["cookiefile"] = cookies

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if info.get("entries"):  # carousel / playlist - take the first video
        info = next((e for e in info["entries"] if e), info)

    video_url = info.get("url")
    if not video_url and info.get("requested_formats"):
        video_url = info["requested_formats"][0].get("url")
    if not video_url:
        raise ValueError("Found the post, but no downloadable video in it.")

    return {
        "url": video_url,
        "title": info.get("title") or "video",
        "ext": info.get("ext") or "mp4",
        "thumbnail": info.get("thumbnail"),
        "platform": info.get("extractor_key"),
    }


def friendly_error(msg):
    m = msg.lower()
    if "youtube" in m and ("bot" in m or "sign in" in m):
        return "YouTube blocked the server. Shorts need the extra server we talked about."
    if "instagram" in m and ("login" in m or "rate" in m or "cookies" in m):
        return "Instagram blocked the request. Try again in a bit, or add INSTAGRAM_COOKIES."
    if "unsupported url" in m:
        return "That link isn't supported. Use a Pinterest, Instagram or YouTube link."
    return msg.replace("ERROR: ", "")[:300]


class handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status, msg, redirect):
        if redirect:  # Shortcut shows plain text nicely
            self._send(status, msg, "text/plain; charset=utf-8")
        else:
            self._send(status, json.dumps({"error": msg}))

    def _page(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (os.path.join(here, "..", "public", "index.html"), "public/index.html"):
            if os.path.exists(path):
                with open(path, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
        self._send(404, "Page not found", "text/plain")

    def do_OPTIONS(self):
        self._send(204, b"", extra={"Access-Control-Allow-Methods": "GET"})

    def do_GET(self):
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            return self._page()
        q = parse_qs(parsed.query)
        redirect = q.get("redirect", ["0"])[0] in ("1", "true", "yes")

        key = os.environ.get("ACCESS_KEY")
        if key and q.get("key", [""])[0] != key:
            return self._error(401, "Wrong or missing key.", redirect)

        raw = q.get("url", [""])[0]
        link = pick_url(raw)
        if not link:
            got = raw.strip()[:120] or "nothing"
            return self._error(400, f"No link found. The site received: {got}", redirect)

        try:
            link = expand_short_link(link)
            result = find_video(link)
        except Exception as e:  # noqa: BLE001
            return self._error(422, friendly_error(str(e)), redirect)

        if redirect:
            self._send(302, b"", extra={"Location": result["url"]})
        else:
            self._send(200, json.dumps(result))

