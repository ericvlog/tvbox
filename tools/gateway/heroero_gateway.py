#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HeroEro (Kernel Tube) -> TVBox gateway.

Site facts (probed 2026-11-30):
  * heroero.com / media.heroero.com / media1.heroero.com are DNS-poisoned on the
    local ISP (resolve to 175.139.142.25), so every host we need goes through DoH
    and a getaddrinfo patch.
  * list pages: /latest-updates/{page}/ , /most-popular/ , /top-rated/
    items: <a class="excpop" href="https://heroero.com/videos/<id>/<slug>/" title="...">
           thumb: img[data-original]  duration: span.duration
  * detail page has no stream; it embeds <iframe src="https://heroero.com/embed/<vid>?skin=black">
  * embed page (301 -> /embed/<vid>/?skin=black) carries kt_player flashvars:
        video_url: '.../get_file/1/<hash>/<a>/<vid>/<vid>.mp4/?v-acctoken=...'
        video_alt_url: '.../get_file/1/<hash>/<a>/<vid>/<vid>_480p.mp4/?v-acctoken=...'
    both answer 206 + video/mp4 (ftyp) with no Referer requirement.
  * media1.heroero.com/contents/videos/<a>/<vid>/<vid>_480p.mp4 also works directly
    (only 480p exists for most titles).
"""

import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VER = "1.0"
SITE = "https://heroero.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HOST_FALLBACK = {
    "heroero.com": "185.183.35.165",
    "www.heroero.com": "185.183.35.165",
    "media.heroero.com": "185.183.35.161",
    "media1.heroero.com": "185.183.35.161",
}
CATS = [
    ("latest", "最近更新", "/latest-updates/%d/"),
    ("popular", "最热门", "/most-popular/%d/"),
    ("toprated", "评分最高", "/top-rated/%d/"),
]
CACHE_TTL = 300
CHUNK_MAX = 1536 * 1024

_ORIG_GAI = socket.getaddrinfo
IPS = dict(HOST_FALLBACK)
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


# ---------------------------------------------------------------- DNS (DoH)
def doh(host):
    url = "https://cloudflare-dns.com/dns-query?name=%s&type=A" % host
    try:
        req = urllib.request.Request(url, headers={"accept": "application/dns-json", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        ips = [a.get("data") for a in data.get("Answer", []) if a.get("type") == 1]
        return ips
    except Exception as e:
        log("[doh] %s failed: %s" % (host, e))
        return []


def resolve_all():
    for h in list(IPS):
        ips = doh(h)
        if ips:
            IPS[h] = ips[0]
            log("[dns] %s -> %s" % (h, ips[0]))


def install_resolver():
    def gai(host, *a, **kw):
        ip = IPS.get(host)
        if ip:
            return _ORIG_GAI(ip, *a, **kw)
        return _ORIG_GAI(host, *a, **kw)
    socket.getaddrinfo = gai


def http_get(url, headers=None, timeout=30, raw=False):
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
        data = r.read() if raw else r.read().decode("utf-8", "ignore")
        return r.status, r.headers, data


# ------------------------------------------------------------------ helpers
def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    try:
        print(line, flush=True)
    except Exception:
        pass


def clean(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    s = (s.replace("&amp;", "&").replace("&#039;", "'").replace("&quot;", '"')
          .replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", s).strip()


def secs(t):
    if not t:
        return 0
    p = [int(x) for x in t.split(":") if x.isdigit()]
    if len(p) == 3:
        return p[0] * 3600 + p[1] * 60 + p[2]
    if len(p) == 2:
        return p[0] * 60 + p[1]
    return p[0] if p else 0


def fmt(s):
    s = int(s or 0)
    if s >= 3600:
        return "%d:%02d:%02d" % (s // 3600, (s % 3600) // 60, s % 60)
    return "%d:%02d" % (s // 60, s % 60)


ITEM_RE = re.compile(r'<a class="excpop" href="(https://heroero\.com/videos/(\d+)/[^"]+/)"\s+title="([^"]*)"', re.I)
PIC_IN_ITEM = re.compile(r'data-original="([^"]+)"')
DUR_IN_ITEM = re.compile(r'<(?:span|div)[^>]*class="[^"]*duration[^"]*"[^>]*>\s*([\d:]+)\s*<', re.I)


def parse_list(html):
    rows = []
    marks = [m.start() for m in ITEM_RE.finditer(html)] + [len(html)]
    for i, m in enumerate(ITEM_RE.finditer(html)):
        block = html[m.start():marks[i + 1]]
        url, vid, title = m.group(1), m.group(2), clean(m.group(3))
        pic = PIC_IN_ITEM.search(block)
        dur = DUR_IN_ITEM.search(block)
        rows.append({
            "id": vid,
            "name": title or ("视频 " + vid),
            "pic": pic.group(1) if pic else "",
            "dur": dur.group(1) if dur else "",
        })
    return rows


def parse_detail(vid, html):
    title = ""
    m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S)
    if m:
        title = clean(m.group(1))
    if not title:
        m = re.search(r"<title>(.*?)</title>", html, re.S)
        title = clean(m.group(1)) if m else ("视频 " + vid)
    pic = ""
    m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html, re.I)
    if m:
        pic = m.group(1)
    if not pic:
        m = re.search(r'data-original="([^"]+)"', html)
        pic = m.group(1) if m else ""
    desc = ""
    m = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', html, re.I)
    if m:
        desc = clean(m.group(1))
    return {"name": title, "pic": pic, "desc": desc}


def embed_id(html):
    m = re.search(r'/embed/(\d+)', html)
    return m.group(1) if m else ""


def parse_embed(html):
    out = {}
    for key in ("video_url", "video_alt_url"):
        m = re.search(key + r":\s*'([^']+)'", html)
        if m:
            out[key] = m.group(1)
    m = re.search(r"video_url_text:\s*'([^']*)'", html)
    if m:
        out["url_text"] = m.group(1)
    m = re.search(r"video_alt_url_text:\s*'([^']*)'", html)
    if m:
        out["alt_text"] = clean(m.group(1))
    m = re.search(r"poster:\s*'([^']+)'", html)
    if m:
        out["poster"] = m.group(1)
    return out


# ------------------------------------------------------------ gateway logic
class Gateway(object):
    def __init__(self):
        self.cache = {}
        self.lock = threading.Lock()

    def memo(self, key, fn, ttl=CACHE_TTL):
        now = time.time()
        with self.lock:
            hit = self.cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        val = fn()
        with self.lock:
            self.cache[key] = (now, val)
        return val

    def list_page(self, tid, pg):
        path = None
        for key, name, tmpl in CATS:
            if tid == key:
                path = tmpl % pg
                break
        if path is None:
            path = CATS[0][2] % pg
        url = SITE + path
        st, _, body = http_get(url)
        rows = parse_list(body)
        log("[list] %s -> %d items (%d)" % (path, len(rows), st))
        return rows

    def search(self, wd, pg):
        q = urllib.parse.quote(wd)
        url = "%s/search/%s/%s" % (SITE, q, "" if pg <= 1 else "%d/" % pg)
        st, _, body = http_get(url)
        rows = parse_list(body)
        log("[search] %s -> %d items (%d)" % (wd, len(rows), st))
        return rows

    def detail(self, vid):
        key = "d:%s" % vid
        return self.memo(key, lambda: self._detail(vid))

    def _detail(self, vid):
        url = "%s/videos/%s/x/" % (SITE, vid)
        st, _, body = http_get(url)
        if "excpop" in body and "/embed/" not in body:
            url = "%s/videos/%s/" % (SITE, vid)
            st, _, body = http_get(url)
        info = parse_detail(vid, body)
        eid = embed_id(body)
        plays = {}
        if eid:
            try:
                st2, _, emb = http_get("%s/embed/%s/?skin=black" % (SITE, eid))
                plays = parse_embed(emb)
            except Exception as e:
                log("[embed] %s failed: %s" % (eid, e))
        info["plays"] = plays
        info["eid"] = eid
        log("[detail] %s eid=%s orig=%s alt=%s" % (vid, eid, bool(plays.get("video_url")), bool(plays.get("video_alt_url"))))
        return info


GW = Gateway()


def class_list(with_filter=False):
    items = [{"type_id": k, "type_name": n} for k, n, _ in CATS]
    return items


def pic_proxy(host, url):
    if not url:
        return ""
    return "http://%s/img?u=%s" % (host, urllib.parse.quote(url, safe=""))


def to_row(r, host):
    marks = []
    if r.get("dur"):
        marks.append(r["dur"])
    return {
        "vod_id": r["id"],
        "vod_name": r.get("name") or ("视频 " + r["id"]),
        "vod_pic": pic_proxy(host, r.get("pic") or ""),
        "vod_remarks": " · ".join(marks),
    }


def pack(items, page=1, pagecount=999, total=None, with_class=True):
    body = {
        "code": 1,
        "msg": "ok",
        "page": int(page),
        "pagecount": int(pagecount),
        "limit": len(items),
        "total": int(total or len(items)),
        "list": items,
    }
    if with_class:
        body["class"] = class_list()
        body["filters"] = {}
    return body


def play_url(host, url, label="video.mp4"):
    name = re.sub(r"[^0-9A-Za-z._-]", "_", label or "video.mp4")
    if not name.lower().endswith((".mp4", ".m3u8", ".ts")):
        name += ".mp4"
    return "http://%s/play/%s?u=%s" % (host, name, urllib.parse.quote(url, safe=""))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "heroero-gateway/" + VER

    def log_message(self, fmt, *args):
        log("[gw] %s %s" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False))

    def do_HEAD(self):
        self._route(head_only=True)

    def do_GET(self):
        self._route()

    # ---------------------------------------------------------------- routes
    def _route(self, head_only=False):
        try:
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query or "")
            host = self.headers.get("Host") or "127.0.0.1"
            p = u.path

            if p == "/" or p == "/index.html":
                return self._json({"ok": True, "site": "heroero-gateway", "ver": VER,
                                   "api": "/api.php/provide/vod/", "cats": [c[0] for c in CATS]})
            if p == "/img":
                return self._img(q.get("u", [""])[0], head_only)
            if p.startswith("/play"):
                return self._play(q.get("u", [""])[0], head_only)
            if p.endswith("/api.php/provide/vod/") or p.endswith("/api.php/provide/vod"):
                return self._api(q, host)
            return self._send(404, json.dumps({"ok": False, "err": "not found", "path": p}))
        except Exception as e:
            log("[err] %s: %s" % (type(e).__name__, e))
            try:
                self._send(500, json.dumps({"ok": False, "err": str(e)}))
            except Exception:
                pass

    def _api(self, q, host):
        ac = (q.get("ac", [""])[0] or "").lower()
        tid = q.get("t", [""])[0]
        pg = int(q.get("pg", ["1"])[0] or 1)
        ids = q.get("ids", [""])[0]
        wd = q.get("wd", [""])[0]

        if ids:
            items = []
            for vid in [x for x in ids.split(",") if x.strip()]:
                vid = vid.strip()
                d = GW.detail(vid)
                froms, urls = [], []
                plays = d.get("plays") or {}
                if plays.get("video_url"):
                    froms.append("原画")
                    urls.append("正片$" + play_url(host, plays["video_url"], vid + ".mp4"))
                if plays.get("video_alt_url"):
                    froms.append(plays.get("alt_text") or "480p")
                    urls.append("480p$" + play_url(host, plays["video_alt_url"], vid + "_480p.mp4"))
                if not froms:
                    froms, urls = ["无"], ["无法解析$"]
                items.append({
                    "vod_id": vid,
                    "vod_name": d["name"],
                    "vod_pic": pic_proxy(host, d.get("pic") or ""),
                    "vod_remarks": " · ".join([x for x in [d.get("eid") and ("id " + d["eid"])] if x]),
                    "vod_content": d.get("desc") or "",
                    "vod_play_from": "$$$".join(froms),
                    "vod_play_url": "$$$".join(urls),
                })
            return self._json(pack(items, with_class=True))

        if wd:
            rows = GW.search(wd, pg)
            return self._json(pack([to_row(r, host) for r in rows], page=pg, pagecount=999))

        if ac in ("flitter", "filter", "filters"):
            return self._json({"class": class_list(), "filters": {}})

        rows = GW.list_page(tid, pg)
        return self._json(pack([to_row(r, host) for r in rows], page=pg, pagecount=999))

    def _img(self, url, head_only=False):
        if not url:
            return self._send(400, b"", "text/plain")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": SITE + "/"})
            with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
                data = r.read()
                ctype = r.headers.get("Content-Type") or "image/jpeg"
            self._send(200, data, ctype)
        except Exception as e:
            log("[img] fail %s: %s" % (url[:80], e))
            self._send(404, b"", "text/plain")

    def _play(self, url, head_only=False):
        if not url:
            return self._send(400, b"", "text/plain")
        rng = self.headers.get("Range") or ""
        hdr = {"User-Agent": UA, "Referer": SITE + "/", "Accept": "*/*"}
        try:
            total = None
            start = end = None
            m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
            if (start is None) and (end is None):
                start, end = 0, CHUNK_MAX - 1
            elif end is None:
                end = start + CHUNK_MAX - 1

            def fetch(a, b):
                h = dict(hdr)
                h["Range"] = "bytes=%d-%d" % (a, b)
                return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=120, context=_CTX)

            r = fetch(start, end)
            if r.status == 206:
                cr = r.headers.get("Content-Range") or ""
                mm = re.search(r"/(\d+)$", cr)
                if mm:
                    total = int(mm.group(1))
            data = r.read()
            r.close()

            if total:
                end = min(end, total - 1)
            clen = len(data)
            extra = {
                "Accept-Ranges": "bytes",
                "Content-Disposition": 'inline; filename="video.mp4"',
            }
            if total:
                extra["Content-Range"] = "bytes %d-%d/%d" % (start, start + clen - 1, total)
            self.send_response(206 if (rng or total) else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(clen))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if not head_only:
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            log("[play] %s..%s/%s -> %d bytes" % (start, end, total, clen))
        except Exception as e:
            log("[play] fail: %s" % e)
            try:
                self._send(502, json.dumps({"ok": False, "err": str(e)}))
            except Exception:
                pass


def main():
    port = 8084
    args = sys.argv[1:]
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    resolve_all()
    install_resolver()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log("heroero-gateway v%s on 0.0.0.0:%d" % (VER, port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
