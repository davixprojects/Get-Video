"""
Get Video - finds the direct video address for a Pinterest / Instagram / YouTube link.

  GET /api/get?url=<link>               -> JSON { url, title, ext, thumbnail, platform }
  GET /api/get?url=<link>&redirect=1    -> 302 redirect straight to the video file
                                           (this is what the iPhone Shortcut uses)

Optional env vars (set in Vercel > Project > Settings > Environment Variables):
  ACCESS_KEY          if set, every request must include &key=<ACCESS_KEY>
  PROXY_URL           optional residential proxy, http://user:pass@host:port -
                      makes requests look like they come from a normal home connection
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


def url_works(u):
    """Quick check that a video address really exists."""
    try:
        req = urllib.request.Request(u, headers={"User-Agent": UA, "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status in (200, 206)
    except Exception:  # noqa: BLE001
        return False


def pinterest_mp4_from_hls(info):
    """Pinterest often only lists a streaming playlist (.m3u8), but keeps a
    plain .mp4 copy at a matching address. Build those addresses and test them."""
    playlists = []
    for f in info.get("formats") or []:
        for key in ("manifest_url", "url"):
            u = f.get(key) or ""
            if ".m3u8" in u and u not in playlists:
                playlists.append(u)
    candidates = []
    for u in playlists:
        base = re.sub(r"_\d+w\.m3u8$", ".m3u8", u.split("?")[0])
        if "/hls/" not in base:
            continue
        for folder in ("720p", "expMp4", "540p", "480p", "360p"):
            mp4 = base.replace("/hls/", f"/{folder}/").replace(".m3u8", ".mp4")
            stem = mp4[:-4]
            for c in (mp4, stem + "_720w.mp4", stem + "_t3.mp4", stem + "_t2.mp4",
                      stem + "_t1.mp4", stem + "_t4.mp4", stem + "_t5.mp4"):
                for c2 in (c, c.replace("/iht/", "/mc/")):
                    if c2 not in candidates:
                        candidates.append(c2)
    if not candidates:
        return None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(url_works, candidates[:80]))
    for c, ok in zip(candidates, results):
        if ok:
            return c
    return None


def best_image(info):
    """Largest picture in the pin, preferring Pinterest's original upload."""
    thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    if not thumbs:
        return info.get("thumbnail")
    for t in thumbs:
        if "/originals/" in t["url"]:
            return t["url"]
    return max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))["url"]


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
    proxy = os.environ.get("PROXY_URL")
    if proxy:  # e.g. http://user:pass@host:port from a residential proxy service
        opts["proxy"] = proxy
    cookies = cookie_file()
    if cookies and "instagram.com" in url:
        opts["cookiefile"] = cookies

    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as e:
            msg = str(e).lower()
            if "pinterest" not in msg or not (
                "format is not available" in msg or "no video formats" in msg
            ):
                raise
            raw = ydl.extract_info(url, download=False, process=False)
            if raw.get("entries"):
                raw = next((x for x in raw["entries"] if x), raw)
            base = {"title": raw.get("title") or "pin", "thumbnail": raw.get("thumbnail"),
                    "platform": "Pinterest"}
            if "no video formats" in msg:  # photo pin - save the full-size picture
                image = best_image(raw)
                if image:
                    return {**base, "url": image, "ext": image.rsplit(".", 1)[-1][:4] or "jpg"}
                raise ValueError("Couldn't find a video or picture in this pin.")
            mp4 = pinterest_mp4_from_hls(raw)
            if mp4:
                return {**base, "url": mp4, "ext": "mp4"}
            raise ValueError("This Pinterest video only comes as a stream (no MP4 copy found).")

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


VERSION = "5"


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

        if "version" in q:
            return self._send(200, json.dumps({"version": VERSION}))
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

