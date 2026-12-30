"""
Get Video - home helper.

Runs on a computer at home. It downloads YouTube Shorts (and Instagram reels the
website couldn't get), joins picture and sound into one MP4, and sends the file to
your phone. It only listens on this computer; Tailscale gives your phone a private
https address for it. See the README.

  pip install -U "yt-dlp[default,deno]"     (ffmpeg must be installed too)
  python home/server.py
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import hashlib
import hmac
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time

import yt_dlp

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "api"))
from get import UserError, friendly_error, platform_of, prepare_link  # noqa: E402

PORT = int(os.environ.get("PORT", "8787"))
KEEP_SECONDS = 20 * 60          # finished files are deleted after this
MAX_MINUTES = 20
MAX_BYTES = 500 * 1024 * 1024

# H.264 picture + AAC sound is what iPhone Photos accepts.
FORMAT = "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*[ext=mp4]+ba[ext=m4a]"

locks = {}
locks_guard = threading.Lock()
download_slots = threading.Semaphore(2)


def access_key():
    """ACCESS_KEY from the environment, or one made up on first run and kept in a file."""
    key = os.environ.get("ACCESS_KEY", "").strip()
    path = HERE / "access-key.txt"
    if not key and path.exists():
        key = path.read_text(encoding="utf-8").strip()
    if not key:
        key = secrets.token_urlsafe(18)
        path.write_text(key, encoding="utf-8")
    if len(key) < 12:
        sys.exit("ACCESS_KEY is too short. Use at least 12 characters.")
    return key


def too_long(info, *, incomplete=False):
    if info.get("is_live"):
        return "Live videos can't be saved."
    if (info.get("duration") or 0) > MAX_MINUTES * 60:
        return f"That video is longer than {MAX_MINUTES} minutes."
    return None


def remove_old(folder):
    for d in folder.iterdir():
        done = d / "video.mp4"
        if done.exists() and time.time() - done.stat().st_mtime > KEEP_SECONDS:
            shutil.rmtree(d, ignore_errors=True)


def get_file(link, folder):
    """Download a link once; asking again soon after reuses the finished file."""
    name = hashlib.sha256(link.encode()).hexdigest()[:24]
    with locks_guard:
        lock = locks.setdefault(name, threading.Lock())
    with lock:
        done = folder / name / "video.mp4"
        if done.exists():
            os.utime(done)
            return done
        remove_old(folder)
        work = folder / name
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        opts = {
            "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
            "playlist_items": "1", "format": FORMAT, "merge_output_format": "mp4",
            "outtmpl": str(work / "part.%(ext)s"), "max_filesize": MAX_BYTES,
            "match_filter": too_long, "socket_timeout": 15, "cachedir": False,
        }
        try:
            with download_slots, yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(link, download=True)
            result = work / "part.mp4"
            if not result.exists():
                item = next((e for e in (info or {}).get("entries") or [] if e), info or {})
                raise UserError(too_long(item) or "No video that can be saved was found there.")
            result.rename(done)
            os.utime(done)
            return done
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise


def byte_range(header, size):
    """(start, end) for a Range header, None for no range, False if it can't be met."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "")
    if not m or not (m[1] or m[2]):
        return None
    if m[1]:
        start, end = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
    else:
        start, end = max(size - int(m[2]), 0), size - 1
    return (start, end) if start <= end else False


def make_handler(key, folder):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # the default log would show the key
            pass

        def _head(self, status, ctype, length, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            # The website's page reads files from here. The key is what protects them.
            self.send_header("Access-Control-Allow-Origin", "*")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def _text(self, status, msg):
            data = msg.encode()
            self._head(status, "text/plain; charset=utf-8", len(data))
            self.wfile.write(data)

        def do_GET(self):
            parsed = urlparse(self.path)
            q = parse_qs(parsed.query)
            if parsed.path != "/api/get":
                return self._text(200, "The home helper is running.")
            if not hmac.compare_digest(q.get("key", [""])[0].encode(), key.encode()):
                return self._text(401, "Wrong or missing key.")
            try:
                link = prepare_link(q.get("url", [""])[0])
                print(time.strftime("%H:%M:%S"), platform_of(link), "request", flush=True)
                path = get_file(link, folder)
            except Exception as e:  # noqa: BLE001
                msg = friendly_error(e)
                print("         failed:", msg, flush=True)
                return self._text(422, msg)
            self._file(path)

        def _file(self, path):
            size = path.stat().st_size
            rng = byte_range(self.headers.get("Range"), size)
            if rng is False:
                return self._head(416, "video/mp4", 0, {"Content-Range": f"bytes */{size}"})
            start, end = rng or (0, size - 1)
            extra = {"Accept-Ranges": "bytes",
                     "Content-Disposition": 'inline; filename="video.mp4"'}
            if rng:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._head(206 if rng else 200, "video/mp4", end - start + 1, extra)
            left = end - start + 1
            try:
                with open(path, "rb") as f:
                    f.seek(start)
                    while left > 0 and (chunk := f.read(min(256 * 1024, left))):
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except ConnectionError:  # phone stopped listening
                self.close_connection = True

    return Handler


def main():
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg isn't installed. The README explains how to add it.")
    key = access_key()
    with tempfile.TemporaryDirectory(prefix="get-video-", ignore_cleanup_errors=True) as tmp:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(key, Path(tmp)))
        server.daemon_threads = True
        print(f"Home helper is running on port {PORT}. Keep this window open.")
        print(f"The access key is in {HERE / 'access-key.txt'} unless you set ACCESS_KEY.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")


if __name__ == "__main__":
    main()
