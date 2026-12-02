# -*- coding: utf-8 -*-
"""EroticMV (WordPress) -> TVBox py source.

列表 / 分类 / 搜索走 WordPress REST API；播放地址在文章页里是 base64 包着的 m3u8
（形如 http://<base64>.m3u8），解码后直连 data.eroticmvs.com（无防盗链）。

注意：本站 WAF 按 TLS 指纹拦 python-requests（403），必须用 urllib。
"""
import base64
import json
import re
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
BASE = "https://eroticmv.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE = 20

CATS = [
    ("latest", "最新"),
    ("124", "欧美"),
    ("100", "亚洲"),
    ("110", "经典情色"),
    ("108", "出轨"),
    ("94", "70年代"),
    ("135", "经典成人"),
    ("116", "80年代"),
    ("117", "90年代"),
    ("109", "新情色"),
    ("130", "00年代"),
    ("101", "10年代"),
    ("157", "20年代"),
    ("123", "女女"),
    ("97", "剥削片"),
    ("168", "三人行"),
    ("99", "日本"),
    ("102", "韩国"),
    ("126", "中国"),
    ("154", "印度"),
    ("115", "意大利"),
    ("107", "法国"),
    ("141", "熟女"),
    ("150", "群交"),
    ("143", "束缚"),
    ("158", "偷窥"),
]

B64_RE = re.compile(r"http://([A-Za-z0-9+/=]{40,})\.m3u8")
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
DESC_RE = re.compile(r'<meta name="description" content="([^"]*)"')
TAG_RE = re.compile(r"<[^>]+>")


def _clean(s):
    return (TAG_RE.sub("", s or "")
            .replace("&amp;", "&").replace("&#8217;", "'")
            .replace("&#8220;", '"').replace("&#8221;", '"').strip())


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
            "Referer": BASE + "/",
        }
        self._pics = {}
        self._posts = {}

    def init(self, extend=""):
        return None

    # ---------------------------------------------------------------- helpers
    def _read(self, url, timeout=20):
        req = urllib.request.Request(url, headers=self.h)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def _json(self, path):
        return json.loads(self._read(BASE + path).decode("utf-8", "ignore"))

    def _pics_of(self, ids):
        """一次批量取封面：WP 的 _fields 会丢掉 _embedded，只能二次查 media。"""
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
        year = m.group(1) if m else ""
        return {
            "vod_id": str(p.get("id")),
            "vod_name": title,
            "vod_pic": pics.get(p.get("featured_media")) or "",
            "vod_year": year,
            "vod_remarks": year,
        }

    def _posts_of(self, tid, pg):
        page = max(1, int(pg or 1))
        base = ("/wp-json/wp/v2/posts?per_page=%d&page=%d"
                "&_fields=id,link,title,featured_media,date" % (PAGE, page))
        if tid not in ("", "latest", None):
            base += "&categories=%s" % tid
        data = self._json(base)
        pics = self._pics_of([p.get("featured_media") for p in data])
        for p in data:
            self._posts[str(p.get("id"))] = p
        return [self._row(p, pics) for p in data]

    # ---------------------------------------------------------------- contract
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
        link = p.get("link") or "%s/?p=%s" % (BASE, vid)
        name = _clean(p.get("title", {}).get("rendered", ""))
        fm = p.get("featured_media")
        pic = self._pics_of([fm]).get(fm) or ""
        play = ""
        content = ""
        try:
            html = self._read(link).decode("utf-8", "ignore")
            m = B64_RE.search(html)
            if m:
                play = base64.b64decode(m.group(1)).decode("utf-8", "ignore")
            if not name:
                t = TITLE_RE.search(html)
                if t:
                    name = _clean(t.group(1)).replace(" - Erotic Movies", "")
            d = DESC_RE.search(html)
            if d:
                content = _clean(d.group(1))
        except Exception as e:
            print("[detail] %s: %s" % (vid, e))
        m2 = re.search(r"\((\d{4})\)", name)
        year = m2.group(1) if m2 else ""
        return {"list": [{
            "vod_id": vid,
            "vod_name": name or vid,
            "vod_pic": pic,
            "vod_year": year,
            "vod_remarks": "情色电影 " + VER,
            "vod_content": content,
            "vod_play_from": "EroticMV",
            "vod_play_url": ("正片$" + play) if play else "",
        }]}

    def playerContent(self, flag, id, vipFlags=None):
        return {"parse": 0, "playUrl": "", "url": id,
                "header": {"User-Agent": UA, "Referer": BASE + "/"},
                "jx": 0, "time": 0}
