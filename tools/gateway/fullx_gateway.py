# -*- coding: utf-8 -*-
# FullXCinema CDN faststart 代理 + 封面转码网关
#
# 为什么需要它（2026-12-02 实测）：
#   cdn.freevidco.com 上的 mp4 都是 moov 在文件尾部（ftyp / free / mdat / ... / moov），
#   播放器必须先拿 moov 才能出画面；而若顺序下载要 566MB，盒子 10 秒就超时。
#   本网关把 moov 搬到前面、把 moov 里 stco 的绝对偏移整体 +M，
#   再把播放器的 Range 请求映射回原文件（new_offset - M）。
#   于是播放器读几秒就能开始播，CDN 单连接 0.33MB/s 也够（片码率约 0.1MB/s）。
#
# 另外提供 /img?u= ：站点封面全是 image/webp，部分盒子解不了，
#   这里用 Pillow 转成 JPEG 再回。
#
# 用法：
#   python fullx_gateway.py --port 8085 --log fullx-gateway.log
#   TVBox 条目：type=1 api=http://<本机IP>:8085/api.php/provide/vod/  （列表也可走这里）
#   或者 py 源把 ext 填 http://<本机IP>:8085，py 源自己出列表、播放走 /play

import argparse
import io
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CHUNK = 262144
MOOV_CACHE = {}
IMG_CACHE = {}
IMG_LOCK = threading.Lock()
MOOV_LOCK = threading.Lock()
VER = "1.0"


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


DOH_HOSTS = ("fullxcinema.com", "www.fullxcinema.com")


def doh_lookup(host):
    try:
        u = ("https://cloudflare-dns.com/dns-query?name=%s&type=A"
             % urllib.parse.quote(host))
        r = urllib.request.urlopen(urllib.request.Request(
            u, headers={"accept": "application/dns-json", "User-Agent": UA}), timeout=8)
        d = json.loads(r.read().decode("utf-8", "ignore"))
        for a in (d.get("Answer") or []):
            if a.get("type") == 1:
                return a.get("data")
    except Exception as e:
        log("[doh] %s 失败: %s" % (host, e))
    return None


def install_doh():
    """站点域名在本机被 ISP 污染（解析到 175.139.142.25），封面只能走 DoH 真实 IP。"""
    ips = {}
    for h in DOH_HOSTS:
        ip = doh_lookup(h)
        if ip:
            ips[h] = ip
    if not ips:
        return
    orig = socket.getaddrinfo

    def gai(host, *a, **k):
        if host in ips:
            return orig(ips[host], *a, **k)
        return orig(host, *a, **k)

    socket.getaddrinfo = gai
    log("[doh] %s" % ", ".join("%s=%s" % kv for kv in ips.items()))


def fetch(url, headers=None, timeout=60):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout)


def total_size(url):
    r = fetch(url, {"Range": "bytes=0-0"})
    try:
        cr = r.headers.get("Content-Range") or ""
        if "/" in cr:
            return int(cr.split("/")[1])
        cl = r.headers.get("Content-Length")
        return int(cl) if cl else None
    finally:
        r.close()


def build_header(url, total, tail_bytes=8 * 1024 * 1024):
    """返回 (header_bytes, M, total_new)；header = ftyp + 已修正偏移的 moov"""
    with MOOV_LOCK:
        if url in MOOV_CACHE:
            return MOOV_CACHE[url]
    tail_start = max(0, total - tail_bytes)
    r = fetch(url, {"Range": "bytes=%d-%d" % (tail_start, total - 1)}, timeout=120)
    tail = r.read()
    r.close()
    base = total - len(tail)
    pos, size = None, None
    idx = tail.rfind(b"moov")
    while idx > 3:
        p = idx - 4
        sz = int.from_bytes(tail[p:p + 4], "big")
        if 8 <= sz <= len(tail) - p:
            pos, size = base + p, sz
            break
        idx = tail.rfind(b"moov", 0, idx)
    if pos is None:
        raise RuntimeError("找不到 moov")
    r = fetch(url, {"Range": "bytes=%d-%d" % (pos, pos + size - 1)}, timeout=120)
    moov = bytearray(r.read())
    r.close()
    if len(moov) != size:
        raise RuntimeError("moov 读取不完整 %d/%d" % (len(moov), size))
    M = len(moov)
    # stco：绝对偏移整体 +M（文件头插入了 M 字节的 moov）
    patched = 0
    i = 0
    while True:
        i = moov.find(b"stco", i)
        if i < 0:
            break
        cnt = int.from_bytes(moov[i + 8:i + 12], "big")
        p = i + 12
        for k in range(cnt):
            v = int.from_bytes(moov[p:p + 4], "big") + M
            moov[p:p + 4] = v.to_bytes(4, "big")
            p += 4
            patched += 1
        i += 12 + cnt * 4
    # co64（有就一起修）
    i = 0
    while True:
        i = moov.find(b"co64", i)
        if i < 0:
            break
        cnt = int.from_bytes(moov[i + 8:i + 12], "big")
        p = i + 12
        for k in range(cnt):
            v = int.from_bytes(moov[p:p + 8], "big") + M
            moov[p:p + 8] = v.to_bytes(8, "big")
            p += 8
            patched += 1
        i += 12 + cnt * 8
    r = fetch(url, {"Range": "bytes=0-31"}, timeout=60)
    ftyp = r.read()
    r.close()
    if ftyp[4:8] != b"ftyp":
        raise RuntimeError("首原子不是 ftyp: %r" % ftyp[4:8])
    header = ftyp + bytes(moov)
    info = (header, M, total + M, patched)
    with MOOV_LOCK:
        MOOV_CACHE[url] = info
    log("[moov] %s M=%d 总量=%d 修偏移=%d 条" % (url.rsplit("/", 1)[-1], M, total + M, patched))
    return info


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "fullx-gateway/" + VER

    def log_message(self, fmt, *args):
        log('[gw] %s "%s" %s' % (self.client_address[0], fmt % args, ""))

    # ------------------------------------------------------------------ util
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None, head=False):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body and not head:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj, head=False):
        self._send(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", head=head)

    def _parse_range(self):
        h = self.headers.get("Range") or ""
        if not h.startswith("bytes="):
            return None
        spec = h.split("=", 1)[1].split(",")[0]
        if "-" not in spec:
            return None
        a, b = spec.split("-", 1)
        a = int(a) if a else 0
        b = int(b) if b else None
        return a, b

    # ------------------------------------------------------------------ 播放
    def _play(self, url, head=False, max_bytes=None):
        try:
            total = total_size(url)
        except Exception as e:
            log("[play] HEAD 失败 %s: %s" % (url[:80], e))
            return self._send(502, b"upstream", head=head)
        try:
            header, M, total_new, _ = build_header(url, total)
        except Exception as e:
            log("[play] moov 失败 %s: %s" % (url[:80], e))
            return self._send(502, b"no moov", head=head)

        rng = self._parse_range()
        if rng is None:
            start, end = 0, total_new - 1
        else:
            start = rng[0]
            end = (total_new - 1) if rng[1] is None else min(rng[1], total_new - 1)
        if max_bytes:
            end = min(end, start + max_bytes - 1)
        if start > end:
            return self._send(416, b"", head=head)
        length = end - start + 1
        code = 200 if rng is None else 206
        extra = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": 'inline; filename="video.mp4"',
            "Cache-Control": "no-store",
        }
        if code == 206:
            extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, total_new)
        try:
            self.send_response(code)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(length))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if head:
                return
            self._pipe(start, end, header, M, url, total)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as e:
            log("[play] 客户端断开 %s" % type(e).__name__)

    def _pipe(self, start, end, header, M, url, total):
        hm = len(header)
        pos = start
        sent = 0
        try:
            if pos < hm:
                buf = header[pos:min(end + 1, hm)]
                self.wfile.write(buf)
                sent += len(buf)
                pos += len(buf)
            while pos <= end:
                o_start = pos - M
                o_end = min(end - M, total - 1)
                if o_end < o_start:
                    break
                r = fetch(url, {"Range": "bytes=%d-%d" % (o_start, o_end)}, timeout=120)
                try:
                    while pos <= end:
                        chunk = r.read(min(CHUNK, end - pos + 1))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        pos += len(chunk)
                        sent += len(chunk)
                finally:
                    r.close()
            log("[play] 完成 %d 字节 %s" % (sent, url.rsplit("/", 1)[-1]))
        except Exception as e:
            log("[play] 中断 %d/%d 字节: %s" % (sent, end - start + 1, e))

    # -------------------------------------------------------------------- 封面
    def _img(self, url, head=False):
        hit = IMG_CACHE.get(url)
        if hit:
            return self._send(200, hit, "image/jpeg", {"Cache-Control": "public, max-age=86400"}, head)
        try:
            r = fetch(url, timeout=30)
            raw = r.read()
            ctype = r.headers.get("Content-Type") or ""
            r.close()
        except Exception as e:
            log("[img] 取图失败 %s: %s" % (url[:80], e))
            return self._send(502, b"upstream", head=head)
        if "webp" in ctype or url.lower().endswith(".webp"):
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((600, 600))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=82)
                raw = out.getvalue()
                ctype = "image/jpeg"
            except Exception as e:
                log("[img] 转码失败 %s: %s" % (url[:60], e))
                ctype = "image/webp"
        else:
            ctype = ctype or "image/jpeg"
        with IMG_LOCK:
            if len(IMG_CACHE) > 800:
                IMG_CACHE.clear()
            IMG_CACHE[url] = raw
        self._send(200, raw, ctype, {"Cache-Control": "public, max-age=86400"}, head)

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
            return self._json({"ok": True, "site": "fullx-gateway", "ver": VER,
                               "usage": "/play/<name>.mp4?u=<cdn url> ; /img?u=<pic url>"}, head)
        if p.startswith("/play"):
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"need u", head=head)
            return self._play(src, head=head)
        if p.startswith("/img"):
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"need u", head=head)
            return self._img(src, head=head)
        return self._send(404, b"not found", head)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8085)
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
    install_doh()
    log("fullx-gateway v%s starting on 0.0.0.0:%d" % (VER, args.port))
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    log("[http] listening")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
