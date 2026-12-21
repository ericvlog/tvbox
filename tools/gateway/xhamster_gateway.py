# -*- coding: utf-8 -*-
# xHamster 本机网关（页面 / 封面 / HLS 播放 全部中转）
#
# 为什么需要（2026-12-17）：
#   盒子能拿到页面（列表有标题），但盒子所在 DNS/网络拿不到 *.xhcdn.com：
#   封面 200 不了、m3u8 与分片也拉不下来 → "海报看不到 + 不能播放"。
#   本机 PC 能直连 zh.xhsocial.com 与 *.xhcdn.com，于是由 PC 中转：
#     /page?u=   抓页面 HTML（py 源所有页面请求都走这里）
#     /img?u=    抓封面，webp 统一转 JPEG（部分盒子解不了 webp）
#     /hls?u=    抓 m3u8 并改写里边的 URL；分片/视频直接流式转发（支持 Range）
#
# 用法：
#   python xhamster_gateway.py --port 8087 --log xhamster-gateway.log
#   tv18.json 的两个 xhamster py 条目 ext 填 http://<本机IP>:8087

import argparse
import io
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
import urllib3

urllib3.disable_warnings()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36")
HOME = "https://zh.xhsocial.com/"
VER = "1.1"
PAGE_TTL = 180
IMG_CACHE = {}
IMG_LOCK = threading.Lock()
PAGE_CACHE = {}
PAGE_LOCK = threading.Lock()

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
})


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "xhamster-gateway/" + VER

    def log_message(self, fmt, *args):
        log('[gw] %s "%s" %s' % (self.client_address[0], fmt % args, ""))

    # ------------------------------------------------------------------ util
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None, head=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Connection", "close")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body and not head:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj, head=False):
        self._send(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", {"Cache-Control": "no-store"}, head)

    def _host(self):
        return self.headers.get("Host") or ("127.0.0.1:%d" % self.server.server_port)

    # ------------------------------------------------------------------ page
    def _page(self, url, head=False):
        now = time.time()
        with PAGE_LOCK:
            hit = PAGE_CACHE.get(url)
            if hit and now - hit[0] < PAGE_TTL:
                return self._send(200, hit[1].encode("utf-8"), "text/html; charset=utf-8",
                                  {"Cache-Control": "no-store"}, head)
        try:
            r = SESSION.get(url, timeout=(8, 30), verify=False, allow_redirects=True)
            raw = r.content
            text = raw.decode("utf-8", "replace")
            if r.status_code != 200:
                log("[page] %s -> %d" % (url[:90], r.status_code))
                if r.status_code != 200:
                    return self._send(502, b"upstream %d" % r.status_code, "text/plain; charset=utf-8", head=head)
            else:
                with PAGE_LOCK:
                    if len(PAGE_CACHE) > 120:
                        PAGE_CACHE.clear()
                    PAGE_CACHE[url] = (now, text)
            return self._send(200, text.encode("utf-8"), "text/html; charset=utf-8",
                              {"Cache-Control": "no-store"}, head)
        except Exception as e:
            log("[page] 失败 %s: %s" % (url[:90], e))
            return self._send(502, b"upstream error", head=head)

    # ------------------------------------------------------------------ img
    def _img(self, url, head=False):
        hit = IMG_CACHE.get(url)
        if hit:
            return self._send(200, hit, "image/jpeg",
                              {"Cache-Control": "public, max-age=86400"}, head)
        try:
            r = SESSION.get(url, headers={"Referer": HOME}, timeout=(8, 30), verify=False)
            raw = r.content
            ctype = r.headers.get("Content-Type") or ""
        except Exception as e:
            log("[img] 失败 %s: %s" % (url[:90], e))
            return self._send(502, b"upstream error", head=head)
        if "webp" in ctype or url.lower().split("?")[0].endswith(".webp"):
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((720, 720))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=82)
                raw = out.getvalue()
            except Exception as e:
                log("[img] webp 转码失败 %s: %s" % (url[:70], e))
        with IMG_LOCK:
            if len(IMG_CACHE) > 600:
                IMG_CACHE.clear()
            IMG_CACHE[url] = raw
        return self._send(200, raw, "image/jpeg", {"Cache-Control": "public, max-age=86400"}, head)

    # ------------------------------------------------------------------ hls
    def _proxy_url(self, absu):
        return "http://%s/hls?u=%s" % (self._host(), urllib.parse.quote(absu, safe=""))

    def _rewrite_m3u8(self, text, base):
        out = []
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("#"):
                def rep(m):
                    return 'URI="%s"' % self._proxy_url(urllib.parse.urljoin(base, m.group(1)))
                out.append(re.sub(r'URI="([^"]+)"', rep, line))
            else:
                out.append(self._proxy_url(urllib.parse.urljoin(base, s)))
        return "\n".join(out) + "\n"

    def _hls(self, url, head=False):
        rng = self.headers.get("Range")
        hdr = {"User-Agent": UA, "Referer": HOME}
        if rng:
            hdr["Range"] = rng
        try:
            r = SESSION.get(url, headers=hdr, timeout=(8, 30), verify=False, stream=True)
        except Exception as e:
            log("[hls] 连接失败 %s: %s" % (url[:90], e))
            return self._send(502, b"upstream error", head=head)
        try:
            it = r.iter_content(65536)
            first = next(it, b"")
            ctype = r.headers.get("Content-Type") or ""
            is_playlist = ("mpegurl" in ctype.lower()
                           or url.split("?")[0].lower().endswith(".m3u8")
                           or first.lstrip().startswith(b"#EXTM3U"))
            if is_playlist:
                body = first + b"".join(it)
                text = body.decode("utf-8", "replace")
                if not text.lstrip().startswith("#EXTM3U"):
                    log("[hls] 上游不是 m3u8(%d): %s" % (r.status_code, url[:90]))
                    return self._send(502, text.encode("utf-8"), "text/plain; charset=utf-8", head=head)
                new = self._rewrite_m3u8(text, r.url)
                log("[hls] playlist %.1fs %s" % (time.time(), url[:80]))
                return self._send(200, new.encode("utf-8"),
                                  "application/vnd.apple.mpegurl; charset=utf-8",
                                  {"Cache-Control": "no-store"}, head)
            # 媒体分片
            code = r.status_code if r.status_code in (200, 206) else 502
            cl = r.headers.get("Content-Length")
            cr = r.headers.get("Content-Range")
            extra = {"Accept-Ranges": "bytes", "Cache-Control": "no-store",
                     "Content-Disposition": 'inline; filename="video.mp4"'}
            if cr:
                extra["Content-Range"] = cr
            if code == 206:
                self.send_response(206)
            else:
                self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            if cl:
                self.send_header("Content-Length", cl)
            self.send_header("Connection", "close")
            self.send_header("Access-Control-Allow-Origin", "*")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if head:
                return
            if first:
                self.wfile.write(first)
            for chunk in it:
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            log("[hls] 失败 %s: %s" % (url[:90], e))
        finally:
            try:
                r.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ 路由
    def do_HEAD(self):
        self._route(head=True)

    def do_GET(self):
        self._route(head=False)

    def _route(self, head=False):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path
        if p == "/":
            return self._json({"ok": True, "site": "xhamster-gateway", "ver": VER,
                               "usage": "/page?u= /img?u= /hls?u="}, head)
        if p.startswith("/page"):
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"need u", head=head)
            return self._page(src, head=head)
        if p.startswith("/img"):
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"need u", head=head)
            return self._img(src, head=head)
        if p.startswith("/hls"):
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"need u", head=head)
            return self._hls(src, head=head)
        return self._send(404, b"not found", head=head)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8087)
    ap.add_argument("--log", default="")
    args = ap.parse_args()
    if args.log:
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
                    sys.__stdout__.flush()
                    self.f.flush()
                except Exception:
                    pass

        sys.stdout = Tee(args.log)
        sys.stderr = sys.stdout
    log("xhamster-gateway v%s starting on 0.0.0.0:%d" % (VER, args.port))
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    except OSError as e:
        log("[http] 端口 %d 被占用: %s" % (args.port, e))
        sys.exit(100)
    srv.daemon_threads = True
    log("[http] listening")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
