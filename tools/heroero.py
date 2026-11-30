# -*- coding: utf-8 -*-
# HeroEro.com (Kernel Tube) -> TVBox py source
#
# 站点结构（2026-11-30 实测）:
#   列表  /latest-updates/{pg}/ , /most-popular/ , /top-rated/   每页 40 条
#   卡片  <a class="excpop" href="https://heroero.com/videos/<id>/<slug>/" title="...">
#         <img data-original="https://media.heroero.com/...">   <span class="duration">01:36</span>
#   详情  页面里没有播放地址，只有 <iframe src="https://heroero.com/embed/<vid>?skin=black">
#   embed 有 kt_player 的 flashvars:
#         video_url:     '.../get_file/1/<hash>/<a>/<vid>/<vid>.mp4/?v-acctoken=...'
#         video_alt_url: '.../get_file/1/<hash>/<a>/<vid>/<vid>_480p.mp4/?v-acctoken=...'
#         两条都是 206 + video/mp4（ftyp），不校验 Referer
#
# 说明：站点域名在部分 ISP 上被 DNS 污染（解析到 175.139.142.25）。
#      这里带 DoH 兜底：正常请求失败时用 Cloudflare DoH 取真实 IP 再重试。

import json
import re
import socket
import ssl
import sys

try:
    sys.path.append('..')
    from base.spider import Spider as _Base
except Exception:
    class _Base(object):
        def __init__(self):
            pass

import requests
import urllib3
urllib3.disable_warnings()

VER = "v1"
SITE = "https://heroero.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
# 站点 /categories/ 里实测存在的分类（2026-11-30 抓取，22 个）
SUBCATS = [
    ("nude-tv-shows", "电视裸戏"),
    ("celebrity-sex-scenes", "明星性爱"),
    ("nude-movie-scenes", "电影裸戏"),
    ("explicit-sex-scenes", "露骨性爱"),
    ("full-frontal-nudity", "全正面裸体"),
    ("hot-sexy-scenes", "香艳场面"),
    ("lesbian-scenes", "女女"),
    ("group-sex-scenes", "群交场面"),
    ("masturbation-scenes", "自慰场面"),
    ("shower-scenes", "淋浴场面"),
    ("retro-sex-scenes", "复古性爱"),
    ("sexy-banned-comercial", "禁播广告"),
    ("porn-music-videos-new", "色情 MV"),
    ("celebrity-blowjob-scenes", "明星口交"),
    ("naked-nude-model-on-stage", "舞台裸模"),
    ("asian", "亚洲"),
    ("big-boobs", "大胸"),
    ("bdsm-videos", "BDSM"),
    ("hentai-xxx-sartoons", "成人动画"),
]

CATS = [
    ("latest", "最近更新", "/latest-updates/%d/"),
    ("popular", "最热门", "/most-popular/%d/"),
    ("toprated", "评分最高", "/top-rated/%d/"),
] + [(slug, name, "/categories/%s/%%d/" % slug) for slug, name in SUBCATS]
DOH_HOSTS = ("heroero.com", "www.heroero.com", "media.heroero.com", "media1.heroero.com")
DOH_FALLBACK = {
    "heroero.com": "185.183.35.165",
    "www.heroero.com": "185.183.35.165",
    "media.heroero.com": "185.183.35.161",
    "media1.heroero.com": "185.183.35.161",
}

ITEM_RE = re.compile(
    r'<a class="excpop" href="(https://heroero\.com/videos/(\d+)/[^"]+/)"\s+title="([^"]*)"', re.I)
PIC_RE = re.compile(r'data-original="([^"]+)"')
DUR_RE = re.compile(r'<(?:span|div)[^>]*class="[^"]*duration[^"]*"[^>]*>\s*([\d:]+)\s*<', re.I)


def _clean(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    s = (s.replace("&amp;", "&").replace("&#039;", "'").replace("&quot;", '"')
          .replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", s).strip()


class Spider(_Base):
    def __init__(self):
        try:
            super().__init__()
        except Exception:
            pass
        self.h = {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        self._patched = False
        self._rows = {}

    # ----------------------------------------------------------- DoH 兜底
    def _doh(self, host):
        try:
            r = requests.get(
                "https://cloudflare-dns.com/dns-query",
                params={"name": host, "type": "A"},
                headers={"accept": "application/dns-json", "User-Agent": UA},
                timeout=8, verify=False)
            for a in (r.json().get("Answer") or []):
                if a.get("type") == 1:
                    return a.get("data")
        except Exception:
            pass
        return DOH_FALLBACK.get(host)

    def _install_doh(self):
        if self._patched:
            return
        ips = {}
        for h in DOH_HOSTS:
            ip = self._doh(h)
            if ip:
                ips[h] = ip
        if not ips:
            return
        orig = socket.getaddrinfo

        def gai(host, *a, **kw):
            if host in ips:
                return orig(ips[host], *a, **kw)
            return orig(host, *a, **kw)

        socket.getaddrinfo = gai
        self._patched = True

    def _get(self, url, timeout=25):
        try:
            # 第一次用短连接超时：域名被污染时能立刻失败，不必等满 25 秒
            return requests.get(url, headers=self.h, timeout=(4, timeout), verify=False)
        except Exception:
            self._install_doh()
            return requests.get(url, headers=self.h, timeout=(8, timeout), verify=False)

    # ------------------------------------------------------------- 解析
    def _cards(self, html):
        rows = []
        marks = [m.start() for m in ITEM_RE.finditer(html)] + [len(html)]
        for i, m in enumerate(ITEM_RE.finditer(html)):
            block = html[m.start():marks[i + 1]]
            pic = PIC_RE.search(block)
            dur = DUR_RE.search(block)
            rows.append({
                "vod_id": m.group(2),
                "vod_name": _clean(m.group(3)) or ("视频 " + m.group(2)),
                "vod_pic": pic.group(1) if pic else "",
                "vod_remarks": dur.group(1) if dur else "",
            })
        return rows

    # ---------------------------------------------------------- TVBox API
    def init(self, extend=""):
        return None

    def homeContent(self, filter=True):
        rows = []
        try:
            r = self._get(SITE + "/latest-updates/")
            rows = self._cards(r.text)
        except Exception as e:
            self._rows["err"] = "%s: %s" % (type(e).__name__, e)
        for it in rows:
            self._rows[it["vod_id"]] = it
        return {
            "class": [{"type_id": k, "type_name": n} for k, n, _ in CATS],
            "filters": {},
            "list": rows,
        }

    def homeVideoContent(self):
        try:
            r = self._get(SITE + "/latest-updates/")
            return {"list": self._cards(r.text)}
        except Exception:
            return {"list": []}

    def categoryContent(self, tid, pg, filter=False, extend=""):
        pg = int(pg or 1)
        path = None
        for k, n, tmpl in CATS:
            if tid == k:
                path = tmpl % pg
                break
        if path is None:
            path = CATS[0][2] % pg
        try:
            r = self._get(SITE + path)
            rows = self._cards(r.text)
        except Exception:
            rows = []
        return {"list": rows, "page": pg, "pagecount": 999, "limit": 40, "total": 999999}

    def searchContent(self, key, quick=False, pg="1"):
        pg = int(pg or 1)
        url = "%s/search/%s/%s" % (SITE, requests.utils.quote(key), "" if pg <= 1 else "%d/" % pg)
        try:
            r = self._get(url)
            rows = self._cards(r.text)
        except Exception:
            rows = []
        return {"list": rows, "page": pg, "pagecount": 999, "limit": 40, "total": 999999}

    def detailContent(self, ids):
        vid = ""
        if isinstance(ids, (list, tuple)):
            vid = str(ids[0]) if ids else ""
        else:
            vid = str(ids)
        vid = re.sub(r"\D", "", vid) or vid
        row = self._rows.get(vid) or {}
        name, pic, content = row.get("vod_name", ""), row.get("vod_pic", ""), ""
        plays = {}
        try:
            r = self._get("%s/videos/%s/x/" % (SITE, vid))
            html = r.text
            if "/embed/" not in html:
                r = self._get("%s/videos/%s/" % (SITE, vid))
                html = r.text
            m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
            if m:
                name = _clean(m.group(1)) or name
            m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html, re.I)
            if m:
                pic = m.group(1) or pic
            m = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', html, re.I)
            if m:
                content = _clean(m.group(1))
            em = re.search(r"/embed/(\d+)", html)
            if em:
                try:
                    er = self._get("%s/embed/%s/?skin=black" % (SITE, em.group(1)))
                    plays = self._parse_embed(er.text)
                except Exception:
                    plays = {}
        except Exception as e:
            content = "[%s] %s" % (VER, e)

        froms, urls = [], []
        if plays.get("video_url"):
            froms.append("原画")
            urls.append("正片$" + plays["video_url"])
        if plays.get("video_alt_url"):
            froms.append("480p")
            urls.append("480p$" + plays["video_alt_url"])
        if not froms:
            froms, urls = ["无"], ["解析失败$"]

        return {"list": [{
            "vod_id": vid,
            "vod_name": name or ("视频 " + vid),
            "vod_pic": pic,
            "vod_content": ("[%s] " % VER) + (content or ""),
            "vod_play_from": "$$$".join(froms),
            "vod_play_url": "$$$".join(urls),
        }]}

    def _parse_embed(self, html):
        out = {}
        for key in ("video_url", "video_alt_url"):
            m = re.search(key + r":\s*'([^']+)'", html)
            if m:
                out[key] = m.group(1)
        m = re.search(r"video_alt_url_text:\s*'([^']*)'", html)
        if m:
            out["alt_text"] = _clean(m.group(1))
        return out

    def playerContent(self, flag, id, vipFlags=None):
        return {"parse": 0, "playUrl": "", "url": id, "header": {"User-Agent": UA}, "jx": 0, "time": 0}
