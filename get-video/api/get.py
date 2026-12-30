"""
Get Video - finds the direct video address for a Pinterest / Instagram / YouTube link.

  GET /api/get?url=<link>               -> JSON { url, title, ext, thumbnail, platform, kind }
                                           or JSON { error }
  GET /api/get?url=<link>&redirect=1    -> 302 redirect straight to the video file
  GET /api/get?part=<file>&start=<n>    -> a slice of a Pinterest / Instagram file, for the
                                           page (those sites don't let web pages read them)

Optional env vars (set in Vercel > Project > Settings > Environment Variables):
  ACCESS_KEY          if set, every request must include the key, either as
                      &key=<ACCESS_KEY> or in an "X-Access-Key" header
  HOME_URL            https address of the home helper (home/server.py). YouTube links,
                      and Instagram links that get blocked, are handed over to it.
                      Only used when ACCESS_KEY is set too.
  PROXY_URL           optional residential proxy, http://user:pass@host:port
  INSTAGRAM_COOKIES   cookies.txt contents from a logged-in Instagram browser session.
                      Puts that account at risk - don't use your main account.
"""

from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote, urlencode
import hmac
import json
import os
import re
import urllib.error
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
PLAIN = "[protocol^=http][protocol!*=dash]"
FORMAT = (
    f"best[ext=mp4]{PLAIN}[vcodec!=none][acodec!=none]"
    f"/best{PLAIN}[vcodec!=none][acodec!=none]"
    f"/best[ext=mp4]{PLAIN}"
    f"/best{PLAIN}"
)

# File servers the page may read through this site.
FILE_HOSTS = ("pinimg.com", "cdninstagram.com", "fbcdn.net")
PART_SIZE = 3 * 1024 * 1024  # Vercel refuses replies over 4.5 MB


class UserError(Exception):
    """A problem whose message is written for the person using the site."""


def host_in(url, domains):
    """True if the address is https/http on one of these domains or a subdomain."""
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
    except ValueError:
        return False
    return p.scheme in ("http", "https") and any(
        host == d or host.endswith("." + d) for d in domains
    )


def platform_of(url):
    """Pinterest / Instagram / YouTube, or None for anything else."""
    if host_in(url, ("youtube.com", "youtu.be")):
        return "YouTube"
    if host_in(url, ("instagram.com",)):
        return "Instagram"
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return None
    if host == "pin.it" or re.fullmatch(
        r"(?:[a-z0-9-]+\.)?pinterest\.(?:com(?:\.[a-z]{2})?|co\.[a-z]{2}|[a-z]{2})", host
    ):
        return "Pinterest"
    return None


def clean_link(url):
    """Drop tracking codes (?igsh=..., ?utm_source=..., ?si=...) that can show who shared it."""
    p = urlparse(url)
    query = ""
    if platform_of(url) == "YouTube":
        v = parse_qs(p.query).get("v")
        query = urlencode({"v": v[0]}) if v else ""
    return p._replace(scheme="https", query=query, fragment="").geturl()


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
    if (urlparse(url).hostname or "").lower() == "pin.it":
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            url = r.geturl()
        if platform_of(url) != "Pinterest":
            raise UserError("That short link doesn't lead to a Pinterest pin.")
    return url


def prepare_link(text):
    """Turn whatever was shared into a clean, supported link."""
    link = pick_url(text)
    if not link:
        got = (text or "").strip()[:120] or "nothing"
        raise UserError(f"No link found. The site received: {got}")
    if not platform_of(link):
        raise UserError("That link isn't supported. Use a Pinterest, Instagram or YouTube link.")
    return clean_link(expand_short_link(clean_link(link)))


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
    if cookies and platform_of(url) == "Instagram":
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
                    "platform": "Pinterest", "kind": "video"}
            if "no video formats" in msg:  # photo pin - save the full-size picture
                image = best_image(raw)
                if image:
                    ext = os.path.splitext(urlparse(image).path)[1].lstrip(".").lower()
                    return {**base, "url": image, "ext": ext or "jpg", "kind": "image"}
                raise UserError("Couldn't find a video or picture in this pin.")
            mp4 = pinterest_mp4_from_hls(raw)
            if mp4:
                return {**base, "url": mp4, "ext": "mp4"}
            raise UserError("This Pinterest video only comes as a stream (no MP4 copy found).")

    if info.get("entries"):  # carousel / playlist - take the first video
        info = next((e for e in info["entries"] if e), info)

    video_url = info.get("url")
    if not video_url and info.get("requested_formats"):
        video_url = info["requested_formats"][0].get("url")
    if not video_url:
        raise UserError("Found the post, but no downloadable video in it.")

    return {
        "url": video_url,
        "title": info.get("title") or "video",
        "ext": info.get("ext") or "mp4",
        "thumbnail": info.get("thumbnail"),
        "platform": info.get("extractor_key"),
        "kind": "video",
    }


VERSION = "6"


def friendly_error(e):
    if isinstance(e, UserError):
        return str(e)
    m = str(e).lower()
    if "youtube" in m and ("bot" in m or "sign in" in m):
        return "YouTube asked for a sign-in. Try again later."
    if "instagram" in m and any(w in m for w in ("login", "rate", "cookies", "empty media")):
        return "Instagram blocked the request. Try again later, or use the home helper."
    if "format is not available" in m:
        return "Found the post, but it has no video file that can be saved."
    if "unsupported url" in m:
        return "That link isn't supported. Use a Pinterest, Instagram or YouTube link."
    return str(e).replace("ERROR: ", "")[:300]


def home_result(link, platform):
    """Hand a link over to the home helper, or None if there isn't one."""
    home = os.environ.get("HOME_URL", "").strip().rstrip("/")
    key = os.environ.get("ACCESS_KEY")
    if not (home and key):
        return None
    # The caller has already proved it knows the key, so it's fine to include it.
    query = urlencode({"redirect": "1", "url": link, "key": key})
    return {"url": f"{home}/api/get?{query}", "title": f"{platform} video", "ext": "mp4",
            "thumbnail": None, "platform": platform, "kind": "video", "home": True}


def find_any(link):
    platform = platform_of(link)
    if platform == "YouTube":
        # YouTube blocks data centres and ties each file to whoever asked for it,
        # so the phone could never open an address found here.
        home = home_result(link, platform)
        if not home:
            raise UserError("YouTube only works through the home helper. See the README to set it up.")
        return home
    try:
        return find_video(link)
    except Exception:
        home = home_result(link, platform) if platform == "Instagram" else None
        if not home:
            raise
        return home


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_part(url, start):
    """Read one slice of a Pinterest / Instagram file. Returns (bytes, total size, type)."""
    if not (url.startswith("https://") and host_in(url, FILE_HOSTS)):
        raise UserError("That file can't be opened through this site.")
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Range": f"bytes={start}-{start + PART_SIZE - 1}"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=20) as r:
        ctype = r.headers.get("Content-Type", "")
        if not ctype.startswith(("video/", "image/")):
            raise UserError("That file isn't a video or picture.")
        m = re.search(r"/(\d+)$", r.headers.get("Content-Range", ""))
        if r.status == 206 and m:
            return r.read(PART_SIZE), int(m.group(1)), ctype
        data = r.read(PART_SIZE + 1)  # server ignored the range, so this is the whole file
        if start or len(data) > PART_SIZE:
            raise UserError("That file can't be downloaded in parts.")
        return data, len(data), ctype


def key_ok(given):
    key = os.environ.get("ACCESS_KEY")
    return not key or hmac.compare_digest(given.encode(), key.encode())


class handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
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

    def do_GET(self):
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            return self._page()
        q = parse_qs(parsed.query)
        redirect = q.get("redirect", ["0"])[0] in ("1", "true", "yes")

        if not key_ok(self.headers.get("X-Access-Key") or q.get("key", [""])[0]):
            return self._error(401, "Wrong or missing key.", redirect)

        if "version" in q:
            return self._send(200, json.dumps({"version": VERSION}))

        try:
            if "part" in q:
                start = q.get("start", ["0"])[0]
                data, total, ctype = fetch_part(q["part"][0], int(start) if start.isdigit() else 0)
                return self._send(200, data, ctype, {"X-Total-Size": str(total)})
            result = find_any(prepare_link(q.get("url", [""])[0]))
        except Exception as e:  # noqa: BLE001
            return self._error(422, friendly_error(e), redirect)

        if redirect:
            self._send(302, b"", extra={"Location": result["url"]})
        else:
            self._send(200, json.dumps(result))
