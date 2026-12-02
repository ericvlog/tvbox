# -*- coding: utf-8 -*-
# FullXCinema.com (WordPress) -> TVBox py source
#
# 站点结构（2026-12-02 实测）:
#   列表   /wp-json/wp/v2/posts?per_page=20&page=N&categories=<id>
#   分类   /wp-json/wp/v2/categories  -> 只有 7 个（912 / 439 / 241 / 115 / 71 / 37 / 0）
#   封面   featured_media + /wp-json/wp/v2/media?include=...&_fields=id,source_url
#   详情   文章页里直接有 <video-js> + 一条直链：
#          https://cdn.freevidco.com/<片名>.mp4   （206 video/mp4，不校验 Referer）
#   其它   player-x.php?q=<base64> 是 clean-tube-player 的壳，参数只是 post_id/type/tag，
#          tag 里就是那个 <video> 标签本身 —— 不需要解它，直链就在页面里。
#
# 域名说明：fullxcinema.com 在部分 ISP 上被 DNS 污染（本地解析到 175.139.142.25），
#           这里带 Cloudflare DoH 兜底：第一次连接 4 秒失败就换真实 IP 重试。

import json
import re
import socket
import sys
import urllib.parse
import urllib.request

try:
    sys.path.append('..')
    from base.spider import Spider as _Base
except Exception:
    class _Base(object):
        def __init__(self):
            pass

VER = "v1"
SITE = "https://fullxcinema.com"
HOST = "fullxcinema.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE = 20

CATS = [
    ("latest", "最新"),
    ("1297", "在线色情电影"),
    ("47", "明星色情电影"),
    ("48", "明星色情视频"),
    ("658", "电视剧性爱"),
    ("3001", "裸体电影"),
    ("236", "明星性爱录像"),
]

MP4_RE = re.compile(r"https?://[^\s\"'<>]+\.mp4[^\s\"'<>]*")
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
DESC_RE = re.compile(r'<meta name="description" content="([^"]*)"')
OGIMG_RE = re.compile(r'<meta property="og:image" content="([^"]*)"')
TAG_RE = re.compile(r"<[^>]+>")


def _clean(s):
    return (TAG_RE.sub("", s or "")
            .replace("&amp;", "&").replace("&#8217;", "'")
            .replace("&#8220;", '"').replace("&#8221;", '"')
            .replace("&quot;", '"').strip())


class Spider(_Base):
    def __init__(self):
        try:
            super().__init__()
        except Exception:
            pass
        self.h = {
            "User-Agent": UA,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": SITE + "/",
        }
        self._patched = False
        self._pics = {}
        self._posts = {}
        self.gw = ""

    def init(self, extend=""):
        # ext 里填本机网关前缀（http://10.x.x.x:8085）：
        #   播放 → 走网关做 moov 前置（CDN 的 mp4 是 moov 在尾部，盒子会一直转圈）
        #   封面 → 站点只有 webp，走网关转 jpeg
        ext = (extend or "").strip()
        if ext.startswith("http"):
            self.gw = ext.rstrip("/")
        return None

    def _pub_pic(self, url):
        if url and self.gw:
            return "%s/img?u=%s" % (self.gw, urllib.parse.quote(url, safe=""))
        return url

    # ------------------------------------------------------------------ net
    def _doh(self, host):
        try:
            u = ("https://cloudflare-dns.com/dns-query?name=%s&type=A"
                 % urllib.parse.quote(host))
            req = urllib.request.Request(u, headers={"accept": "application/dns-json",
                                                     "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            for a in (d.get("Answer") or []):
                if a.get("type") == 1:
                    return a.get("data")
        except Exception as e:
            print("[doh] %s: %s" % (host, e))
        return None

    def _install_doh(self):
        if self._patched:
            return
        ip = self._doh(HOST)
        if not ip:
            return
        orig = socket.getaddrinfo

        def gai(host, *a, **kw):
            if host in (HOST, "www." + HOST):
                return orig(ip, *a, **kw)
            return orig(host, *a, **kw)

        socket.getaddrinfo = gai
        self._patched = True
        print("[doh] %s -> %s" % (HOST, ip))

    def _ensure_net(self):
        # 域名被污染时，直连会一直挂着等到超时（实测 20s）。先用 3 秒 TCP 探测，
        # 探不通就直接换 DoH 真实 IP，别让第一屏等满超时。
        if self._patched:
            return
        try:
            socket.create_connection((HOST, 443), timeout=3).close()
        except Exception:
            self._install_doh()

    def _read(self, url, timeout=20):
        self._ensure_net()
        try:
            req = urllib.request.Request(url, headers=self.h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            self._install_doh()
            req = urllib.request.Request(url, headers=self.h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()

    def _json(self, path):
        return json.loads(self._read(SITE + path).decode("utf-8", "ignore"))

    # --------------------------------------------------------------- helpers
    def _pics_of(self, ids):
        todo = [i for i in ids if i and i not in self._pics]
        if todo:
            q = ",".join(str(i) for i in todo[:100])
            try:
                for m in self._json("/wp-json/wp/v2/media?include=%s&per_page=100"
                                    "&_fields=id,source_url" % q):
                    self._pics[m["id"]] = m.get("source_url") or ""
            except Exception as e:
                print("[pic] %s" % e)
        return self._pics

    def _row(self, p, pics):
        title = _clean(p.get("title", {}).get("rendered", ""))
        m = re.search(r"\((\d{4})\)", title)
        return {
            "vod_id": str(p.get("id")),
            "vod_name": title,
            "vod_pic": self._pub_pic(pics.get(p.get("featured_media")) or ""),
            "vod_year": m.group(1) if m else "",
            "vod_remarks": "FullX",
        }

    def _posts_of(self, tid, pg):
        page = max(1, int(pg or 1))
        path = ("/wp-json/wp/v2/posts?per_page=%d&page=%d"
                "&_fields=id,link,title,featured_media,date" % (PAGE, page))
        if tid not in ("", "latest", None):
            path += "&categories=%s" % tid
        data = self._json(path)
        pics = self._pics_of([p.get("featured_media") for p in data])
        for p in data:
            self._posts[str(p.get("id"))] = p
        return [self._row(p, pics) for p in data]

    # -------------------------------------------------------------- contract
    def homeContent(self, filter=True):
        return {"class": [{"type_id": c[0], "type_name": c[1]} for c in CATS],
                "filters": {}}

    def homeVideoContent(self):
        try:
            return {"list": self._posts_of("latest", 1)}
        except Exception as e:
            print("[home] %s" % e)
            return {"list": []}

    def categoryContent(self, tid, pg, filter=False, extend=""):
        try:
            rows = self._posts_of(tid, pg)
        except Exception as e:
            print("[cat] %s %s: %s" % (tid, pg, e))
            rows = []
        return {"list": rows, "page": int(pg or 1), "pagecount": 999,
                "limit": PAGE, "total": 999999}

    def searchContent(self, key, quick=False, pg="1"):
        try:
            page = max(1, int(pg or 1))
            path = ("/wp-json/wp/v2/posts?search=%s&per_page=%d&page=%d"
                    "&_fields=id,link,title,featured_media,date"
                    % (urllib.parse.quote(key), PAGE, page))
            data = self._json(path)
            pics = self._pics_of([p.get("featured_media") for p in data])
            for p in data:
                self._posts[str(p.get("id"))] = p
            rows = [self._row(p, pics) for p in data]
        except Exception as e:
            print("[search] %s: %s" % (key, e))
            rows = []
        return {"list": rows, "page": int(pg or 1), "pagecount": 999,
                "limit": PAGE, "total": 999999}

    def detailContent(self, ids):
        vid = str(ids[0] if isinstance(ids, (list, tuple)) else ids)
        p = self._posts.get(vid) or {}
        link = (p.get("link") or ("%s/?p=%s" % (SITE, vid)))
        link = link.replace("https://www." + HOST, SITE)
        name = _clean(p.get("title", {}).get("rendered", ""))
        fm = p.get("featured_media")
        pic = self._pics_of([fm]).get(fm) or ""
        urls = []
        content = ""
        try:
            html = self._read(link).decode("utf-8", "ignore")
            seen = []
            for u in MP4_RE.findall(html):
                if u not in seen:
                    seen.append(u)
            urls = seen
            if not name:
                t = TITLE_RE.search(html)
                if t:
                    name = _clean(t.group(1)).split("|")[0].strip()
            if not pic:
                g = OGIMG_RE.search(html)
                if g:
                    pic = g.group(1)
            d = DESC_RE.search(html)
            if d:
                content = _clean(d.group(1))
        except Exception as e:
            print("[detail] %s: %s" % (vid, e))
        m = re.search(r"\((\d{4})\)", name)
        year = m.group(1) if m else ""
        if len(urls) > 1:
            parts = ["第%02d集$%s" % (i + 1, u) for i, u in enumerate(urls)]
        else:
            parts = ["正片$%s" % urls[0]] if urls else []
        return {"list": [{
            "vod_id": vid,
            "vod_name": name or vid,
            "vod_pic": self._pub_pic(pic),
            "vod_year": year,
            "vod_remarks": "FullX " + VER,
            "vod_content": content,
            "vod_play_from": "FullX",
            "vod_play_url": "#".join(parts),
        }]}

    def playerContent(self, flag, id, vipFlags=None):
        url = id
        if self.gw and id.startswith("http"):
            name = re.sub(r"[^A-Za-z0-9_.-]", "_", id.rsplit("/", 1)[-1]) or "video.mp4"
            if not name.lower().endswith(".mp4"):
                name += ".mp4"
            url = "%s/play/%s?u=%s" % (self.gw, name, urllib.parse.quote(id, safe=""))
        return {"parse": 0, "playUrl": "", "url": url,
                "header": {"User-Agent": UA, "Referer": SITE + "/"},
                "jx": 0, "time": 0}
