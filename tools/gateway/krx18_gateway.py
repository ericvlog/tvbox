#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""krx18.com -> TVBox CMS facade (port 8086).

Why a gateway: the player page needs a real browser (referrer check + encrypted
`data` POST to api-play-*.playkrx18.site/api/getplay). We resolve the HLS url
once in headless Chrome, cache it, and hand it to the box.
"""

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import websocket
except Exception:
    websocket = None

VER = "1.0"
SITE = "https://krx18.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CDP_PORT = 9370
HERE = os.path.dirname(os.path.abspath(__file__))
PLAY_PATH = os.path.join(HERE, "krx18_play.json")
PLAY_TTL = 3 * 3600
RESOLVE_TIMEOUT = 30

CATS = [
    ("latest", "最新"),
    ("genre/xxx", "XXX"),
    ("genre/eng-sub", "英文字幕"),
    ("genre/korea", "韩国"),
    ("genre/japan", "日本"),
    ("genre/usa", "欧美"),
    ("genre/lesbian", "女女"),
    ("top", "高评分"),
]

PLAY = {}
PLAY_LOCK = threading.Lock()
DETAIL_CACHE = {}
DETAIL_LOCK = threading.Lock()
RUN_LOCK = threading.Lock()
QUEUE = []
QUEUE_LOCK = threading.Lock()
QUEUE_EVT = threading.Event()


def log(msg):
    sys.stdout.write("[krx] %s\n" % msg)
    sys.stdout.flush()


# ---------------------------------------------------------------- http helpers
def http(url, data=None, referer=None, timeout=30, want_headers=False):
    headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        headers["Referer"] = referer
    if data is not None:
        headers["X-Requested-With"] = "XMLHttpRequest"
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        headers["Origin"] = SITE
        body = urllib.parse.urlencode(data).encode()
    else:
        body = None
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if want_headers:
            return r.status, raw, dict(r.headers)
        return r.status, raw


def text(url, referer=None, timeout=30):
    st, raw = http(url, referer=referer, timeout=timeout)
    return raw.decode("utf-8", "ignore")


# ---------------------------------------------------------------- cache file
def load_play():
    try:
        with open(PLAY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        now = time.time()
        for k, v in data.items():
            if isinstance(v, dict) and now - v.get("t", 0) < PLAY_TTL:
                PLAY[k] = v
        log("loaded %d cached play urls" % len(PLAY))
    except Exception:
        pass


def save_play():
    try:
        tmp = PLAY_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(PLAY, f, ensure_ascii=False)
        os.replace(tmp, PLAY_PATH)
    except Exception as e:
        log("save_play failed: %s" % e)


# ---------------------------------------------------------------- browser
class Browser(object):
    def __init__(self):
        self.ws = None
        self.proc = None
        self.n = 0
        self.lock = threading.RLock()
        self.prof = os.path.join(tempfile.gettempdir(), "krx18_cap_profile")

    def _wait_port(self, port, secs=25):
        end = time.time() + secs
        while time.time() < end:
            s = socket.socket()
            s.settimeout(0.4)
            try:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    s.close()
                    return True
            except Exception:
                pass
            s.close()
            time.sleep(0.25)
        return False

    def start(self):
        with self.lock:
            if self.ws is not None:
                return True
            if websocket is None:
                log("websocket-client missing")
                return False
            if not self._wait_port(CDP_PORT, 1):
                args = [
                    CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
                    "--mute-audio", "--disable-dev-shm-usage",
                    "--autoplay-policy=no-user-gesture-required",
                    "--disable-blink-features=AutomationControlled",
                    "--remote-debugging-port=%d" % CDP_PORT,
                    "--user-data-dir=" + self.prof,
                    "--user-agent=" + UA,
                    "--window-size=1280,800", "about:blank",
                ]
                try:
                    self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL)
                except Exception as e:
                    log("chrome start failed: %s" % e)
                    return False
                if not self._wait_port(CDP_PORT, 30):
                    log("chrome debug port did not come up")
                    return False
            ws_url = None
            for _ in range(40):
                try:
                    data = json.load(urllib.request.urlopen(
                        "http://127.0.0.1:%d/json/list" % CDP_PORT, timeout=3))
                    for t in data:
                        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                            ws_url = t["webSocketDebuggerUrl"]
                            break
                    if ws_url:
                        break
                except Exception:
                    pass
                time.sleep(0.25)
            if not ws_url:
                log("no page target")
                return False
            try:
                self.ws = websocket.create_connection(ws_url, timeout=15, suppress_origin=True)
                self.ws.settimeout(0.5)
            except Exception as e:
                log("ws connect failed: %s" % e)
                self.ws = None
                return False
            self.call("Page.enable", {})
            self.call("Network.enable", {})
            self.call("Runtime.enable", {})
            log("browser ready on %d" % CDP_PORT)
            return True

    def stop(self):
        with self.lock:
            try:
                if self.ws is not None:
                    self.ws.close()
            except Exception:
                pass
            self.ws = None
            try:
                if self.proc is not None:
                    subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                                   capture_output=True, timeout=20)
            except Exception:
                pass
            self.proc = None

    def call(self, method, params=None, timeout=25):
        with self.lock:
            if self.ws is None:
                raise RuntimeError("no ws")
            self.n += 1
            mid = self.n
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            end = time.time() + timeout
            while time.time() < end:
                try:
                    raw = self.ws.recv()
                except Exception:
                    continue
                if not raw:
                    continue
                if '"id"' not in raw:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"])[:200])
                    return msg.get("result") or {}
            raise RuntimeError("timeout %s" % method)

    def eval(self, expr, timeout=25):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                           "awaitPromise": True}, timeout=timeout)
        return (r.get("result") or {}).get("value")

    def navigate(self, url, referrer=None, settle=0.6):
        params = {"url": url}
        if referrer:
            params["referrer"] = referrer
        self.call("Page.navigate", params, timeout=20)
        time.sleep(settle)

    def drain(self, seconds=4.0):
        """collect network urls while page works"""
        urls = []
        end = time.time() + seconds
        with self.lock:
            if self.ws is None:
                return urls
            while time.time() < end:
                try:
                    raw = self.ws.recv()
                except Exception:
                    continue
                if not raw or '"Network.requestWillBeSent"' not in raw:
                    continue
                try:
                    m = json.loads(raw)
                except Exception:
                    continue
                u = ((m.get("params") or {}).get("request") or {}).get("url", "")
                if u and u not in urls:
                    urls.append(u)
        return urls


BROWSER = Browser()
JS_PLAYLIST = r"""
(function(){
  function pick(u){ return u && u.indexOf('blob:') !== 0 ? u : ''; }
  try{
    if (window.jwplayer){
      var p = jwplayer();
      if (p && p.getPlaylist){
        var l = p.getPlaylist();
        if (l && l.length && l[0] && l[0].file) return String(l[0].file);
        if (l && l.length && l[0] && l[0].sources && l[0].sources.length)
          return String(l[0].sources[0].file || '');
      }
    }
  }catch(e){}
  var v = document.querySelector('video');
  if (v) { var s = pick(v.currentSrc || v.getAttribute('src')); if (s) return s; }
  return '';
})()
"""


def resolve_play(embed_url, embed_id):
    """open embed page with krx referrer, click play, read HLS url"""
    with RUN_LOCK:
        key = embed_id
        with PLAY_LOCK:
            rec = PLAY.get(key)
            if rec and time.time() - rec.get("t", 0) < PLAY_TTL and rec.get("hls"):
                return rec["hls"]
        t0 = time.time()
        if not BROWSER.start():
            return None
        try:
            BROWSER.navigate(embed_url, referrer=SITE + "/")
            time.sleep(1.0)
            BROWSER.eval("(function(){try{if(window.jwplayer){var p=jwplayer();"
                         "if(p&&p.play)p.play(true);}}catch(e){}"
                         "var o=document.querySelector('#overlay');if(o)o.click();"
                         "var v=document.querySelector('video');if(v){v.muted=true;"
                         "var q=v.play();if(q&&q.catch)q.catch(function(){});}return 1;})()")
            hls = ""
            end = time.time() + RESOLVE_TIMEOUT
            while time.time() < end:
                try:
                    u = BROWSER.eval(JS_PLAYLIST, timeout=8)
                except Exception:
                    u = ""
                if u and (".m3u8" in u or "/hls/" in u):
                    hls = u
                    break
                time.sleep(0.4)
            if not hls:
                urls = BROWSER.drain(1.5)
                for u in urls:
                    if "/hls/" in u or ".m3u8" in u:
                        hls = u
                        break
            if hls:
                with PLAY_LOCK:
                    PLAY[key] = {"hls": hls, "t": time.time(), "src": embed_url}
                save_play()
                log("resolved %s -> %s (%.1fs)" % (key, hls[:80], time.time() - t0))
            else:
                log("resolve failed %s (%.1fs)" % (key, time.time() - t0))
            return hls or None
        except Exception as e:
            log("resolve error %s: %s" % (key, e))
            return None


def prefetch(rows, limit=10):
    """warm play urls so the box's detail request is instant"""
    n = 0
    with QUEUE_LOCK:
        if len(QUEUE) > 30:
            return 0
        have = set(QUEUE)
        for r in rows:
            vid = r.get("vod_id") or ""
            if not vid or vid in have:
                continue
            QUEUE.append(vid)
            have.add(vid)
            n += 1
            if n >= limit:
                break
    if n:
        QUEUE_EVT.set()
    return n


def warmup():
    """prefetch first pages so the box's first list request is fast"""
    time.sleep(3)
    for tid in ("latest", "genre/korea", "genre/eng-sub"):
        for pg in (1, 2):
            try:
                url = list_url(tid, pg)
                rows = rows_from_list(cached_page(url))
                log("[warm] %s pg%d %d rows" % (tid, pg, len(rows)))
                prefetch(rows, 6)
            except Exception as e:
                log("[warm] %s pg%d failed: %s" % (tid, pg, e))
    log("[warm] done")


def queue_worker():
    while True:
        QUEUE_EVT.wait(5.0)
        with QUEUE_LOCK:
            if not QUEUE:
                QUEUE_EVT.clear()
                continue
            vid = QUEUE.pop(0)
        try:
            detail(vid)
        except Exception as e:
            log("prefetch %s failed: %s" % (vid[:40], e))
        time.sleep(0.2)


# ---------------------------------------------------------------- scraping
ARTICLE_RE = re.compile(r"<article[^>]*>(.*?)</article>", re.S)
LINK_RE = re.compile(r'href="(https://krx18\.com/movies/[^"/]+/)"')
IMG_RE = re.compile(r'<img[^>]+src="([^"]+)"', re.I)
DATE_RE = re.compile(r'<span>([A-Z][a-z]{2}\.\s+\d{1,2},\s+\d{4})</span>')
QUALITY_RE = re.compile(r'class="quality">([^<]+)')
ALT_RE = re.compile(r'<img[^>]+alt="([^"]*)"', re.I)


def rows_from_list(html):
    out = []
    seen = set()
    for body in ARTICLE_RE.findall(html):
        m = LINK_RE.search(body)
        if not m:
            continue
        url = m.group(1)
        if url in seen:
            continue
        seen.add(url)
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        img = IMG_RE.search(body)
        title = ""
        h3 = re.search(r"<h3><a[^>]*>([^<]+)</a>", body)
        if h3:
            title = h3.group(1).strip()
        if not title:
            alt = ALT_RE.search(body)
            title = alt.group(1).strip() if alt else ""
        date = DATE_RE.search(body)
        q = QUALITY_RE.search(body)
        out.append({
            "vod_id": "mv|%s|%s" % (slug, url),
            "vod_name": title or slug,
            "vod_pic": img.group(1) if img else "",
            "vod_remarks": " ".join(x for x in [(q.group(1) if q else ""),
                                                (date.group(1) if date else "")] if x),
        })
    return out


LIST_CACHE = {}
LIST_LOCK = threading.Lock()
LIST_TTL = 300


def cached_page(url, ttl=LIST_TTL):
    """HTML page cache: serve fresh copy, refresh in background when stale."""
    now = time.time()
    with LIST_LOCK:
        rec = LIST_CACHE.get(url)
    if rec and now - rec[0] < ttl:
        return rec[1]
    try:
        html = text(url, timeout=12)
    except Exception as e:
        if rec:
            log("page %s failed, serving stale: %s" % (url[-40:], e))
            return rec[1]
        raise
    with LIST_LOCK:
        LIST_CACHE[url] = (now, html)
    return html


def list_url(tid, pg):
    pg = max(1, int(pg or 1))
    if tid in ("latest", ""):
        base = "/movies/"
    elif tid == "top":
        base = "/movies/?sort=rating"
    elif tid.startswith("genre/"):
        base = "/%s/" % tid
    else:
        base = "/movies/"
    if pg > 1:
        return SITE + base + "page/%d/" % pg
    return SITE + base


def search_rows(kw, pg=1):
    url = SITE + "/page/%d/?s=%s" % (max(1, int(pg)), urllib.parse.quote(kw)) if int(pg or 1) > 1 \
        else SITE + "/?s=" + urllib.parse.quote(kw)
    return rows_from_list(cached_page(url))


DOO_RE = re.compile(r"data-post='(\d+)'[^>]*data-nume='(\d+)'", re.S)
DOO_RE2 = re.compile(r'data-post="(\d+)"[^>]*data-nume="(\d+)"', re.S)


def detail(vod_id):
    """vod_id = mv|<slug>|<url>"""
    parts = vod_id.split("|")
    slug = parts[1] if len(parts) > 1 else ""
    url = parts[2] if len(parts) > 2 else ""
    if not url.startswith("http"):
        url = SITE + "/movies/%s/" % slug
    with DETAIL_LOCK:
        rec = DETAIL_CACHE.get(url)
        if rec and time.time() - rec["t"] < 1800:
            return rec["data"]
    html = text(url)
    post = ""
    m = re.search(r"data-post=['\"](\d+)['\"]", html)
    if m:
        post = m.group(1)
    if not post:
        m = re.search(r"postid-(\d+)", html)
        if m:
            post = m.group(1)
    title = ""
    m = re.search(r"<h1[^>]*>([^<]+)</h1>", html)
    if m:
        title = m.group(1).strip()
    if not title:
        m = re.search(r"<title>([^<|]+)", html)
        title = m.group(1).strip() if m else slug
    pic = ""
    m = re.search(r'property="og:image"\s+content="([^"]+)"', html)
    if m:
        pic = m.group(1)
    desc = ""
    m = re.search(r'<div class="wp-content"[^>]*>(.*?)</div>', html, re.S)
    if m:
        desc = re.sub(r"<[^>]+>", " ", m.group(1))
        desc = re.sub(r"\s+", " ", desc).strip()[:500]
    opts = DOO_RE.findall(html) or DOO_RE2.findall(html)
    if not opts and post:
        opts = [(post, "1")]
    episodes = []
    for pid, nume in opts[:2]:
        try:
            st, raw = http(SITE + "/wp-admin/admin-ajax.php",
                           data={"action": "doo_player_ajax", "post": pid,
                                 "nume": nume, "type": "movie"}, referer=url, timeout=25)
            info = json.loads(raw.decode("utf-8", "ignore"))
            embed = info.get("embed_url") or ""
        except Exception as e:
            log("ajax %s/%s failed: %s" % (pid, nume, e))
            continue
        if not embed:
            continue
        hls = resolve_play(embed, "%s-%s" % (pid, nume))
        if hls:
            episodes.append(("线路%s" % nume, hls))
            break
    if not episodes:
        return None
    data = {
        "vod_id": vod_id,
        "vod_name": title,
        "vod_pic": pic,
        "vod_remarks": "线路 %d" % len(episodes),
        "vod_content": desc or title,
        "vod_play_from": "KRX18",
        "vod_play_url": "#".join("%s$%s" % (n, u) for n, u in episodes),
    }
    with DETAIL_LOCK:
        DETAIL_CACHE[url] = {"t": time.time(), "data": data}
    return data


# ---------------------------------------------------------------- cms api
def class_items():
    return [{"type_id": k, "type_name": n} for k, n in CATS]


def pack(items, with_class=True, page=1, pagecount=999, total=None):
    body = {
        "code": 1,
        "msg": "ok",
        "page": page,
        "pagecount": pagecount,
        "limit": 20,
        "total": total if total is not None else 9999,
        "list": items,
    }
    if with_class:
        body["class"] = class_items()
        body["filters"] = {}
    return body


HLS_UA = UA


def _abs(base, uri):
    return urllib.parse.urljoin(base, uri)


def _proxy_path(u):
    ext = ".m3u8" if re.search(r"\.m3u8(\?|$)", u, re.I) else ".ts"
    return "/hls/v%s?u=%s" % (ext, urllib.parse.quote(u, safe=""))


def rewrite_playlist(base, body):
    """point every URI back at our /hls so we can fix content-type and referer"""
    out = []
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            if 'URI="' in s:
                def repl(m):
                    return 'URI="%s"' % _proxy_path(_abs(base, m.group(1)))
                s = re.sub(r'URI="([^"]+)"', repl, s)
            out.append(s)
            continue
        out.append(_proxy_path(_abs(base, s)))
    return "\n".join(out) + "\n"


def fetch_stream(url, rng=None):
    headers = {"User-Agent": HLS_UA}
    if rng:
        headers["Range"] = rng
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=60)


def hls_route(handler, u_param):
    """serve playlist (rewritten) or segment (content-type fixed, Range aware)"""
    if not u_param:
        return handler._send({"code": 0, "msg": "u required"}, 400)
    try:
        resp = fetch_stream(u_param, handler.headers.get("Range"))
        ctype = (resp.headers.get("Content-Type") or "").lower()
        cl_raw = resp.headers.get("Content-Length")
        try:
            total = int(cl_raw) if cl_raw else 0
        except Exception:
            total = 0
        head = resp.read(65536)
        is_playlist = ctype.startswith("application/vnd.apple.mpegurl") or \
            ctype.startswith("application/x-mpegurl") or head[:7] == b"#EXTM3U"
        if is_playlist:
            text_body = head.decode("utf-8", "ignore") + resp.read().decode("utf-8", "ignore")
            if not text_body.lstrip().startswith("#EXTM3U") or "error time check" in text_body.lower():
                log("[hls] expired/invalid playlist (%d bytes): %s" % (len(text_body), text_body[:80].replace("\n", " ")))
                with PLAY_LOCK:
                    PLAY.clear()
                save_play()
                handler._send({"code": 0, "msg": "play url expired, re-open the video"}, 502)
                return
            body = rewrite_playlist(u_param, text_body).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/vnd.apple.mpegurl")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.end_headers()
            handler.wfile.write(body)
            return
        seg_ctype = "video/mp2t" if head[:1] == b"\x47" else (ctype or "application/octet-stream")
        status = 206 if resp.status == 206 else 200
        handler.send_response(status)
        handler.send_header("Content-Type", seg_ctype)
        cr = resp.headers.get("Content-Range")
        if cr:
            handler.send_header("Content-Range", cr)
        if total:
            handler.send_header("Content-Length", str(total))
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.end_headers()
        written = 0
        try:
            chunk = head
            while chunk:
                if total and written + len(chunk) > total:
                    chunk = chunk[:total - written]
                if not chunk:
                    break
                handler.wfile.write(chunk)
                written += len(chunk)
                if total and written >= total:
                    break
                chunk = resp.read(262144)
        except Exception:
            pass
    except Exception as e:
        log("hls %s failed: %s" % (u_param[:90], e))
        try:
            handler._send({"code": 0, "msg": str(e)[:100]}, 502)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "krx18/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, obj, code=200, ctype="application/json; charset=utf-8"):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8") if not isinstance(obj, bytes) else obj
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(raw)
        except Exception:
            pass

    def do_GET(self):
        try:
            self.route()
        except Exception as e:
            log("GET %s error: %s" % (self.path, e))
            self._send({"code": 0, "msg": str(e)[:120], "list": []})

    def route(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path in ("/", "/status"):
            return self._send({"ok": True, "site": "krx18-gateway", "ver": VER,
                               "cats": [c[0] for c in CATS]})
        if u.path == "/hls" or u.path.startswith("/hls/"):
            return hls_route(self, (q.get("u") or [""])[0])
        if u.path != "/api.php/provide/vod/":
            return self._send({"code": 0, "msg": "not found", "list": []}, 404)
        ac = (q.get("ac") or [""])[0]
        ids = (q.get("ids") or [""])[0]
        wd = (q.get("wd") or [""])[0]
        tid = urllib.parse.unquote((q.get("t") or [""])[0])
        pg = (q.get("pg") or ["1"])[0]
        if ac in ("flitter", "filter", "filters"):
            return self._send({"class": class_items(), "filters": {}})
        if ids:
            data = detail(ids)
            if not data:
                return self._send(pack([], with_class=False))
            host = self.headers.get("Host") or "127.0.0.1:8086"
            item = dict(data)
            pl = []
            for seg in (item.get("vod_play_url") or "").split("#"):
                if "$" not in seg:
                    continue
                name, url = seg.split("$", 1)
                safe = re.sub(r"[^A-Za-z0-9_-]", "", name) or "v"
                prox = "http://%s/hls/%s.m3u8?u=%s" % (host, safe, urllib.parse.quote(url, safe=""))
                pl.append("%s$%s" % (name, prox))
            item["vod_play_url"] = "#".join(pl)
            item["vod_play_from"] = "KRX18(代理)"
            return self._send(pack([item], with_class=False))
        if wd:
            rows = search_rows(wd, pg)
            prefetch(rows, 6)
            return self._send(pack(rows))
        rows = rows_from_list(cached_page(list_url(tid, pg)))
        prefetch(rows, 8)
        return self._send(pack(rows))

    def do_HEAD(self):
        self._send({}, 200)


def main():
    port = 8086
    logfile = None
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--port" and i + 1 < len(args):
            port = int(args[i + 1])
            i += 2
        elif args[i] == "--log" and i + 1 < len(args):
            logfile = args[i + 1]
            i += 2
        else:
            i += 1
    if logfile:
        class Tee(object):
            def __init__(self, path):
                self.f = open(path, "a", encoding="utf-8", buffering=1)

            def write(self, s):
                sys.__stdout__.write(s)
                try:
                    self.f.write(s)
                except Exception:
                    pass

            def flush(self):
                try:
                    self.f.flush()
                except Exception:
                    pass

        sys.stdout = Tee(logfile)
        sys.stderr = sys.stdout
    s = socket.socket()
    s.settimeout(0.5)
    busy = s.connect_ex(("127.0.0.1", port)) == 0
    s.close()
    if busy:
        log("port %d already in use" % port)
        return 100
    load_play()
    log("krx18 gateway %s starting on 0.0.0.0:%d" % (VER, port))
    threading.Thread(target=BROWSER.start, daemon=True).start()
    threading.Thread(target=queue_worker, daemon=True).start()
    threading.Thread(target=warmup, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    srv.daemon_threads = True
    log("http listening")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        save_play()
        BROWSER.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
