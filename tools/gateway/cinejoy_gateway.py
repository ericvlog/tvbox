#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cinejoy -> TVBox CMS gateway (headless Chrome dump-dom + netlog capture).

Why this design:
  * the site is a SvelteKit SPA with obfuscated bundles; attaching DevTools
    (CDP) makes its anti-debug code wipe the page, so we never use CDP.
  * `chrome --headless=new --dump-dom` renders the page fine -> we parse HTML.
  * the playable HLS url only exists after the watch page runs, so we launch
    Chrome with a small NetLog, poll the log for the lightspeed.st m3u8, kill it.
  * that m3u8 (and every segment) requires  Origin: https://cinejoy.pk
    + Referer: https://cinejoy.pk/  -> everything is re-served through /hls
    with those headers added and every segment uri rewritten.
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VER = "1.0"
SITE = "https://cinejoy.pk"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ORIGIN = {"Origin": SITE, "Referer": SITE + "/", "User-Agent": UA}

CATS = [
    ("movies", "电影"),
    ("series", "剧集"),
]
LIST_PATH = {"movies": "/movies", "series": "/series"}

DOM_TTL = 600
PLAY_TTL = 1800
CACHE = {}
CACHE_LOCK = threading.Lock()
PLAY = {}
PLAY_LOCK = threading.Lock()
RUN_LOCK = threading.Lock()          # one headless chrome at a time


def _now():
    return time.time()


def cache_get(key, ttl):
    with CACHE_LOCK:
        v = CACHE.get(key)
        if v and _now() - v[0] < ttl:
            return v[1]
    return None


def cache_put(key, val):
    with CACHE_LOCK:
        CACHE[key] = (_now(), val)


# ---------------------------------------------------------------- headless ----

def dump_dom(path, budget_ms=20000, timeout=75, use_netlog=False):
    """Render one URL with headless Chrome, return (html, netlog_path)."""
    prof = os.path.join(tempfile.gettempdir(), "cj-gw-profile")
    os.makedirs(prof, exist_ok=True)
    netlog = None
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
           "--no-default-browser-check", "--disable-extensions",
           "--user-data-dir=" + prof, "--virtual-time-budget=%d" % budget_ms]
    if use_netlog:
        fd, netlog = tempfile.mkstemp(prefix="cj-net-", suffix=".json")
        os.close(fd)
        cmd += ["--log-net-log=" + netlog, "--net-log-capture-mode=Default"]
    cmd += ["--dump-dom", SITE + path]
    with RUN_LOCK:
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout)
            out = p.stdout or b""
        except subprocess.TimeoutExpired as e:
            out = e.stdout or b""
    return out.decode("utf-8", "ignore"), netlog


# ------------------------------------------------------------------ parsing ---

CARD_RE = re.compile(
    r'<a[^>]+href="(/(?:movie|series)/[^"]+)"[^>]*>(.*?)</a>', re.S)
IMG_RE = re.compile(r'<img[^>]+(?:src|data-src)="([^"]+)"[^>]*>', re.I)
ALT_RE = re.compile(r'alt="([^"]*)"', re.I)
YEAR_RE = re.compile(r'/((?:19|20)\d{2})$')


def _clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def parse_cards(dom):
    rows, seen = [], set()
    for m in CARD_RE.finditer(dom):
        href, inner = m.group(1), m.group(2)
        img = IMG_RE.search(inner)
        alt = ALT_RE.search(inner)
        title = _clean(alt.group(1) if alt else "") or _clean(inner)[:80]
        if not title or not img:
            continue
        vid = href.strip("/")
        if vid in seen:
            continue
        seen.add(vid)
        year = ""
        ym = YEAR_RE.search(href)
        if ym:
            year = ym.group(1)
        rows.append({
            "vod_id": vid,
            "vod_name": title,
            "vod_pic": html.unescape(img.group(1)),
            "vod_year": year,
            "vod_remarks": "",
            "vod_play_from": "Cinejoy",
        })
    return rows


def parse_detail(vid, dom):
    # the SPA keeps site-wide og:* tags, so trust <title> first
    title = ""
    m = re.search(r"<title>([^<]*)</title>", dom, re.I)
    if m:
        title = _clean(m.group(1))
        title = re.sub(r"\s*[-|]\s*Watch Free.*$", "", title, flags=re.I)
        title = re.sub(r"\s*[-|]\s*Cinejoy.*$", "", title, flags=re.I)
    if not title:
        m = re.search(r'<h1[^>]*>([\s\S]{0,200}?)</h1>', dom)
        if m:
            title = _clean(m.group(1))

    # description: longest real paragraph beats the site-wide meta description
    desc = ""
    junk = ("you might also like", "try again", "watch free movies", "top movies", "trending")
    paras = [_clean(p) for p in re.findall(r"<p[^>]*>([\s\S]*?)</p>", dom)]
    paras = [p for p in paras if len(p) >= 80 and not any(j in p.lower() for j in junk)]
    if paras:
        desc = max(paras, key=len)
    if not desc:
        m = re.search(r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"', dom, re.I)
        if m:
            desc = _clean(m.group(1))

    # poster: skip the site placeholder
    pic = ""
    for cand in re.findall(r'<meta[^>]+property="og:image"[^>]+content="([^"]*)"', dom, re.I):
        cand = html.unescape(cand)
        if cand.startswith("http") and "meta.png" not in cand and "logo" not in cand.lower():
            pic = cand
            if "image.tmdb.org" in cand:
                break

    year = ""
    m = re.search(r"/(?:movie|series)/\d+-[^/]*?-((?:19|20)\d{2})", vid)
    if m:
        year = m.group(1)
    if not year:
        m = re.search(r"\(((?:19|20)\d{2})\)", title)
        if m:
            year = m.group(1)
        title = re.sub(r"\s*\(((?:19|20)\d{2})\)\s*$", "", title).strip()

    return {
        "vod_id": vid,
        "vod_name": title,
        "vod_pic": pic,
        "vod_year": year,
        "vod_content": desc,
        "vod_remarks": "",
        "vod_play_from": "Cinejoy",
    }


M3U8_RE = re.compile(r'https://[a-z0-9.\-]+/[^"\\\s]*?\.m3u8[^"\\\s]*')
TV_LINK_RE = re.compile(r"/watch/tv/(\d+)/(\d+)/(\d+)")


def _capture_once(rel_path, budget, max_wait, prof):
    os.makedirs(prof, exist_ok=True)
    fd, netlog = tempfile.mkstemp(prefix="cj-net-", suffix=".json")
    os.close(fd)
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
           "--no-default-browser-check", "--user-data-dir=" + prof,
           "--log-net-log=" + netlog, "--net-log-capture-mode=Default",
           "--virtual-time-budget=%d" % budget, "--dump-dom", SITE + rel_path]
    txt = ""
    with RUN_LOCK:
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=max_wait)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.6)
        try:
            with open(netlog, "r", encoding="utf-8", errors="ignore") as f:
                txt = f.read()
        except Exception as e:
            print("[play] netlog read failed: %s" % e, flush=True)
    try:
        os.remove(netlog)
    except Exception:
        pass
    urls = [m.group(0) for m in M3U8_RE.finditer(txt)]
    if not urls:
        print("[play] no m3u8 in netlog (%d bytes)" % len(txt), flush=True)
        return None
    for u in urls:
        if u.endswith("master.m3u8"):
            return u
    return urls[0]


def capture_m3u8(rel_path, max_wait=75, budget=20000):
    """Render one watch page to completion, then read the NetLog for the m3u8.

    Chrome only flushes the NetLog when it exits, so we let the headless run
    finish.  Movies finish around 10 s, TV episodes need ~20 s (other CDN).
    A leftover Chrome holding the shared profile makes the run exit instantly
    with an empty NetLog, so a failure retries once with a throw-away profile.
    """
    shared = os.path.join(tempfile.gettempdir(), "cj-gw-profile")
    url = _capture_once(rel_path, budget, max_wait, shared)
    if url:
        return url
    alt = os.path.join(tempfile.gettempdir(), "cj-gw-profile-%d" % os.getpid())
    print("[play] retry with a fresh profile: %s" % alt, flush=True)
    shutil.rmtree(alt, ignore_errors=True)
    return _capture_once(rel_path, budget, max_wait, alt)


# ------------------------------------------------------------------ proxying --

def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers=ORIGIN)
    return urllib.request.urlopen(req, timeout=timeout)


def proxy_playlist(url):
    """Fetch an m3u8 and rewrite every uri through /hls?u="""
    with fetch(url) as r:
        raw = r.read()
    text = raw.decode("utf-8", "ignore")
    base = url.rsplit("/", 1)[0] + "/"
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            out.append(line)
            continue
        if s.startswith("#"):
            m = re.match(r'(#EXT-X-MAP:URI=")([^"]+)(".*)$', s)
            if m:
                out.append(m.group(1) + wrap(base, m.group(2)) + m.group(3))
                continue
            # EXT-X-MEDIA / EXT-X-I-FRAME-STREAM-INF / EXT-X-KEY may carry URI=""
            def _uri(mm):
                return mm.group(1) + wrap(base, mm.group(2)) + mm.group(3)
            if 'URI="' in s:
                out.append(re.sub(r'(URI=")([^"]+)(")', _uri, s))
            else:
                out.append(line)
            continue
        out.append(wrap(base, s))
    return "\n".join(out) + "\n"


def wrap(base, uri):
    full = urllib.parse.urljoin(base, uri)
    return "/hls?u=" + urllib.parse.quote(full, safe="")


# ------------------------------------------------------------------- handler --

BASE_PATH = "/api.php/provide/vod/"


class Handler(BaseHTTPRequestHandler):
    server_version = "CinejoyGateway/" + VER
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        print("[gw] %s %s" % (self.address_string(), fmt % a), flush=True)

    # ---- helpers
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def class_pack(self, items, page=1, pagecount=999, total=None):
        return {
            "class": [{"type_id": k, "type_name": n} for k, n in CATS],
            "filters": {},
            "list": items,
            "page": page,
            "pagecount": pagecount,
            "limit": len(items),
            "total": total if total is not None else len(items),
            "code": 1,
            "msg": "数据列表",
        }

    # ---- routes
    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print("[err] %s" % e, flush=True)
            try:
                self.send_json({"code": 0, "msg": "gateway error: %s" % e}, 500)
            except Exception:
                pass

    do_HEAD = do_GET

    def route(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path.rstrip("/")

        if p == "" or p == "/index.php":
            return self.send_json({
                "ok": True, "site": "cinejoy-gateway", "ver": VER,
                "via": "headless chrome dump-dom + netlog",
                "api": BASE_PATH, "cats": [k for k, _ in CATS],
            })

        if p == "/hls":
            return self.hls(q.get("u", [""])[0])

        if p.startswith("/play"):
            return self.play(q)

        if p == BASE_PATH.rstrip("/") or p.endswith("/provide/vod"):
            return self.api(q)

        return self.send_json({"code": 0, "msg": "not found"}, 404)

    # ---- HLS proxy
    def hls(self, target):
        if not target or not target.startswith("http"):
            return self.send_json({"code": 0, "msg": "missing u"}, 400)
        try:
            with fetch(target) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                body = r.read()
            head = body[:64]
            # upstream disguises playlists as .jpg/.png and sends image/* types,
            # so the only reliable signal is the body itself
            is_playlist = ("mpegurl" in ctype) or target.split("?")[0].endswith(".m3u8") \
                or head.lstrip()[:7] == b"#EXTM3U"
            if is_playlist:
                text = body.decode("utf-8", "ignore")
                out = []
                base = target.rsplit("/", 1)[0] + "/"
                for line in text.splitlines():
                    s = line.strip()
                    if not s:
                        out.append(line)
                        continue
                    if s.startswith("#"):
                        m = re.match(r'(#EXT-X-MAP:URI=")([^"]+)(".*)$', s)
                        if m:
                            out.append(m.group(1) + wrap(base, m.group(2)) + m.group(3))
                            continue
                        if 'URI="' in s:
                            out.append(re.sub(r'(URI=")([^"]+)(")',
                                              lambda mm: mm.group(1) + wrap(base, mm.group(2)) + mm.group(3), s))
                        else:
                            out.append(line)
                        continue
                    out.append(wrap(base, s))
                payload = ("\n".join(out) + "\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)
                return
            # media segment (fMP4 disguised as .png/.jpg) -> serve as mp4
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except urllib.error.HTTPError as e:
            self.send_json({"code": 0, "msg": "upstream %s" % e.code}, 502)
        except Exception as e:
            self.send_json({"code": 0, "msg": "proxy error: %s" % e}, 502)

    # ---- play entry: /play/<vid>.m3u8?id=<tmdb>[&s=1&e=2]
    def play(self, q):
        vid = q.get("id", [""])[0]
        season = q.get("s", [""])[0]
        ep = q.get("e", [""])[0]
        m = re.search(r"(\d{3,})", vid)
        tmdb = m.group(1) if m else ""
        if not tmdb:
            return self.send_json({"code": 0, "msg": "bad id"}, 400)
        is_tv = bool(season and ep)
        rel = ("/watch/tv/%s/%s/%s" % (tmdb, season, ep)) if is_tv else ("/watch/movie/%s" % tmdb)
        ck = "%s|%s|%s" % (tmdb, season, ep)
        with PLAY_LOCK:
            v = PLAY.get(ck)
            url = v[1] if (v and _now() - v[0] < PLAY_TTL) else None
        if not url:
            url = capture_m3u8(rel, budget=(22000 if is_tv else 10000))
            if not url:
                return self.send_json({"code": 0, "msg": "无法解析播放地址（站点可能已改版）"}, 502)
            with PLAY_LOCK:
                PLAY[ck] = (_now(), url)
        target = url
        if "master.m3u8" not in target:
            target = target.rsplit("/", 1)[0] + "/master.m3u8"
        body = proxy_playlist(target).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ---- CMS api
    def api(self, q):
        ac = (q.get("ac", [""])[0] or "").lower()
        tid = q.get("t", [""])[0]
        pg = q.get("pg", ["1"])[0]
        ids = q.get("ids", [""])[0]
        wd = q.get("wd", [""])[0]

        if ac in ("flitter", "filter", "filters"):
            return self.send_json({"class": [{"type_id": k, "type_name": n} for k, n in CATS],
                                   "filters": {}})

        if ac == "detail" and ids:
            return self.send_json(self.class_pack(self.details(ids)))

        if wd:
            rows = self.search(wd)
            return self.send_json(self.class_pack(rows))

        key = tid or "movies"
        if key.isdigit():
            idx = int(key)
            key = CATS[idx - 1][0] if 1 <= idx <= len(CATS) else CATS[0][0]
        if key not in LIST_PATH:
            key = "movies"
        rows = self.listing(key)
        return self.send_json(self.class_pack(rows, page=int(pg or 1),
                                              pagecount=1, total=len(rows)))

    # ---- data access
    def listing(self, key):
        ck = "list:" + key
        hit = cache_get(ck, DOM_TTL)
        if hit is not None:
            return hit
        dom, _ = dump_dom(LIST_PATH[key], budget_ms=10000, timeout=60)
        rows = parse_cards(dom)
        if rows:
            cache_put(ck, rows)
        return rows

    def search(self, wd):
        ck = "search:" + wd
        hit = cache_get(ck, DOM_TTL)
        if hit is not None:
            return hit
        dom, _ = dump_dom("/search/" + urllib.parse.quote(wd), budget_ms=10000, timeout=60)
        rows = parse_cards(dom)
        if rows:
            cache_put(ck, rows)
        return rows

    def details(self, ids):
        out = []
        for vid in [x for x in ids.split(",") if x.strip()][:6]:
            vid = vid.strip().strip("/")
            ck = "det:" + vid
            hit = cache_get(ck, DOM_TTL)
            if hit is not None:
                out.append(hit)
                continue
            dom, _ = dump_dom("/" + vid, budget_ms=10000, timeout=60)
            item = parse_detail(vid, dom)
            if item.get("vod_name") in ("", "Cinejoy"):
                dom, _ = dump_dom("/" + vid, budget_ms=16000, timeout=75)
                item = parse_detail(vid, dom)
            host = self.headers.get("Host") or "127.0.0.1:8083"
            eps = sorted({(int(s), int(e)) for _, s, e in TV_LINK_RE.findall(dom)})
            if eps:
                parts = []
                for s, e in eps:
                    tid = TV_LINK_RE.search(dom).group(1)
                    parts.append("S%02dE%02d$http://%s/play/tv.m3u8?id=%s&s=%d&e=%d"
                                 % (s, e, host, tid, s, e))
                item["vod_play_url"] = "#".join(parts)
                item["vod_remarks"] = "剧集 · 已找到 %d 集" % len(parts)
                item["vod_play_from"] = "Cinejoy"
            else:
                tmdb = re.search(r"(\d{3,})-", vid)
                if tmdb:
                    item["vod_play_url"] = "第1集$http://%s/play/%s.m3u8?id=%s" % (host, vid, tmdb.group(1))
            cache_put(ck, item)
            out.append(item)
        return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8083)
    ap.add_argument("--log")
    args = ap.parse_args()

    if not os.path.exists(CHROME):
        print("[fatal] chrome not found: %s" % CHROME, flush=True)
        return 1

    httpd = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print("cinejoy-gateway v%s listening on 0.0.0.0:%d" % (VER, args.port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
