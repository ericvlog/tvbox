# -*- coding: utf-8 -*-
# xHamster 本机网关（页面 / 封面 / HLS 播放 全部中转 + CMS 门面 API）
#
# 为什么需要（2026-12-17）：
#   盒子能拿到页面（列表有标题），但盒子所在 DNS/网络拿不到 *.xhcdn.com：
#   封面 200 不了、m3u8 与分片也拉不下来 → "海报看不到 + 不能播放"。
#   本机 PC 能直连 zh.xhsocial.com 与 *.xhcdn.com，于是由 PC 中转：
#     /page?u=   抓页面 HTML（py 源所有页面请求都走这里）
#     /img?u=    抓封面，webp 统一转 JPEG（部分盒子解不了 webp）
#     /hls?u=    抓 m3u8 并改写里边的 URL；分片/视频直接流式转发（支持 Range）
#     /api.php/provide/vod/  MacCMS 门面（v1.4）：TVBox type 1 直接吃 JSON，
#                 盒子不需要跑 py，也不直接碰 *.xhcdn.com
#
# 用法：
#   python xhamster_gateway.py --port 8087 --log xhamster-gateway.log
#   tv18.json 的两个 xhamster 条目 api 填 http://<本机IP>:8087/api.php/provide/vod/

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
import html as _html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
import urllib3

urllib3.disable_warnings()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36")
HOME = "https://zh.xhsocial.com/"
# 1.3: 上游详情页 preload 只给 AV1 master；部分盒子（X96/X10 Android 11）解不了 av1 → 黑屏/卡住。
#      网关统一把 `.av1.` 换成 `.h264.`（同一签名路径，上游 200，H.264 master 有 144p~1080p 全档）。
# 1.4: 分类改成 spankbang 那种「主分类 tab → 筛选条里选副分类」：
#      13 个类别组（cg:<组id>）不再回 folder 列表，而是各自带一个 filters[key=cat] 的子分类下拉
#      （选项来自 /categories 的 popular.assignable，组内全部条目）；客户端发来的 f={"cat":"<slug>"}
#      直接映射到上游 `/categories/<slug>/<pg>` 拉真实视频列表。不带 f 时默认取组内第一个子分类。
#      旧的 t=cat:<slug> 写法继续兼容。
# 1.5: 筛选条加「排序 / 时间范围」（上游 categoryInfoProps.videoFiltersProps）：
#      cg:<组id> / chinese / 4k / best 在子分类之外再带 sort、range 两个下拉，客户端以
#      f={"cat":"milf","sort":"newest","range":"weekly"} 发回。上游排序是路径段：
#      /categories/<slug>/<sort>[/<range>]/<pg>，根页 /<sort>[/<range>]/<pg>；
#      featured(趋势) 不带排序段，range=any 不带范围段；newest 上游不吃 range（忽略）。
VER = "1.5"
PAGE_TTL = 180
IMG_CACHE = {}
IMG_LOCK = threading.Lock()
PAGE_CACHE = {}
PAGE_LOCK = threading.Lock()
INITIALS_CACHE = {}
INITIALS_LOCK = threading.Lock()
DETAIL_CACHE = {}
DETAIL_LOCK = threading.Lock()
INITIALS_TTL = 120
CATEGORIES_TTL = 1800
DETAIL_TTL = 900
BLANK_PIC = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
             "2mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
SAFE_SLUG = re.compile(r"^[A-Za-z0-9_\-.~%]+$")
# 排序：值 = 上游路径段，n = 给用户看的中文。第一个是默认（与上游默认一致）。
SORT_OPTS = [("featured", "趋势"), ("newest", "最新"), ("best", "最佳"),
             ("most-viewed", "浏览量"), ("most-commented", "评论")]
# 根页「最佳」上游只有 评级/浏览量/评论 三种排序（/best、/most-viewed、/most-commented），没有 newest。
BEST_SORT_OPTS = [("best", "按评级"), ("most-viewed", "浏览量"), ("most-commented", "评论")]
RANGE_OPTS = [("any", "全部"), ("daily", "1天"), ("weekly", "7天"), ("monthly", "30天"),
              ("year-2026", "2026年"), ("year-2025", "2025年"), ("year-2024", "2024年"),
              ("year-2023", "2023年"), ("year-2022", "2022年")]
SORT_VALUES = {v for v, _ in SORT_OPTS}
RANGE_VALUES = {v for v, _ in RANGE_OPTS}

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
})


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


# ====================================================================== CMS 门面
def extract_initials(text):
    """页面 script#initials-script 里的 window.initials = {...} 转 dict。"""
    i = text.find("window.initials")
    if i < 0:
        return None
    i = text.find("=", i) + 1
    n = len(text)
    while i < n and text[i] in " \r\n\t":
        i += 1
    if i >= n or text[i] != "{":
        return None
    depth = 0
    ins = False
    esc = False
    q = ""
    j = i
    while j < n:
        c = text[j]
        if ins:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == q:
                ins = False
        else:
            if c in "\"'":
                ins = True
                q = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(text[i:j + 1])
        j += 1
    return None


def fetch_initials(url, ttl=INITIALS_TTL):
    now = time.time()
    with INITIALS_LOCK:
        hit = INITIALS_CACHE.get(url)
        if hit and now - hit[0] < hit[2]:
            return hit[1]
    r = SESSION.get(url, timeout=(8, 30), verify=False, allow_redirects=True)
    if r.status_code != 200:
        raise RuntimeError("upstream %d for %s" % (r.status_code, url))
    data = extract_initials(r.text)
    if not isinstance(data, dict):
        raise RuntimeError("initials not found in %s" % url)
    with INITIALS_LOCK:
        if len(INITIALS_CACHE) > 300:
            INITIALS_CACHE.clear()
        INITIALS_CACHE[url] = (now, data, ttl)
    return data


def fmt_duration(sec):
    try:
        sec = int(sec or 0)
    except Exception:
        sec = 0
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%02d:%02d" % (m, s)


def _abs_url(src):
    if not src:
        return ""
    return urllib.parse.urljoin(HOME, src)


def _slug(url):
    path = urllib.parse.urlparse(url or "").path.rstrip("/")
    return path.rsplit("/", 1)[-1] if path else ""


def _img_url(host, src):
    if not src:
        return ""
    src = _abs_url(src)
    return "http://%s/img?u=%s" % (host, urllib.parse.quote(src, safe=""))


def _safe_int(v, default=1):
    try:
        return max(1, int(str(v).strip() or default))
    except Exception:
        return default


def _cat_groups():
    data = fetch_initials(HOME + "categories", ttl=CATEGORIES_TTL)
    lp = data.get("layoutPage") or {}
    pop = lp.get("popular") or (lp.get("store") or {}).get("popular") or {}
    return [g for g in (pop.get("assignable") or []) if isinstance(g, dict) and g.get("items")]


def facade_classes():
    out = [
        {"type_id": "newest", "type_name": "最新"},
        {"type_id": "best", "type_name": "最佳"},
        {"type_id": "4k", "type_name": "4K"},
        {"type_id": "chinese", "type_name": "国产"},
        {"type_id": "channels", "type_name": "频道", "type_flag": "1"},
        {"type_id": "pornstars", "type_name": "明星", "type_flag": "1"},
    ]
    for g in _cat_groups():
        # 不再标 type_flag=1：这是普通分类 tab，列表里直接是视频，子分类走筛选条
        out.append({"type_id": "cg:%s" % g.get("id"), "type_name": g.get("name") or str(g.get("id"))})
    return out


def _group_items(g):
    """组内子分类 → [{"n": 中文名, "v": slug}]（按上游顺序、去重）。"""
    vals = []
    seen = set()
    for it in g.get("items") or []:
        if not isinstance(it, dict):
            continue
        slug = _slug(it.get("url"))
        if not slug or slug in seen or not SAFE_SLUG.match(slug):
            continue
        seen.add(slug)
        vals.append({"n": it.get("name") or slug, "v": slug})
    return vals


def facade_filters(classes=None):
    """filters：cg:<组id> 带 子分类(cat)+排序(sort)+时间范围(range)，chinese/4k/best 带 sort(+range)。
    客户端选完会以 f={"cat":"<slug>","sort":"newest","range":"weekly"} 带回来（key 与客户端默认值保持一致）。"""
    sort_v = [{"n": n, "v": v} for v, n in SORT_OPTS]
    best_v = [{"n": n, "v": v} for v, n in BEST_SORT_OPTS]
    range_v = [{"n": n, "v": v} for v, n in RANGE_OPTS]
    out = {}
    for g in _cat_groups():
        gid = str(g.get("id") or "")
        vals = _group_items(g)
        if gid and vals:
            out["cg:" + gid] = [{"key": "cat", "name": "子分类", "value": vals},
                                {"key": "sort", "name": "排序", "value": sort_v},
                                {"key": "range", "name": "时间", "value": range_v}]
    out["chinese"] = [{"key": "sort", "name": "排序", "value": sort_v},
                      {"key": "range", "name": "时间", "value": range_v}]
    out["4k"] = [{"key": "sort", "name": "排序", "value": sort_v},
                 {"key": "range", "name": "时间", "value": range_v}]
    out["best"] = [{"key": "sort", "name": "排序", "value": best_v},
                   {"key": "range", "name": "时间", "value": range_v}]
    return out


def facade_group(gid, host):
    rows = []
    seen = set()
    for g in _cat_groups():
        if str(g.get("id")) != str(gid):
            continue
        for it in g.get("items") or []:
            slug = _slug(it.get("url"))
            if not slug or not SAFE_SLUG.match(slug):
                continue
            tid = "cat:" + slug
            if tid in seen:
                continue
            seen.add(tid)
            rows.append({"vod_id": tid, "vod_name": it.get("name") or slug,
                         "vod_pic": _img_url(host, it.get("thumb")) or BLANK_PIC,
                         "vod_tag": "folder", "vod_remarks": "分类"})
    return rows


def _folder_channels(pg, host):
    data = fetch_initials(HOME + "channels/%d" % pg)
    lp = data.get("layoutPage") or {}
    rows = []
    for ch in lp.get("channels") or []:
        slug = _slug(ch.get("channelURL"))
        if not slug or not SAFE_SLUG.match(slug):
            continue
        cnt = ch.get("videoCount")
        rows.append({"vod_id": "ch:" + slug, "vod_name": ch.get("channelName") or slug,
                     "vod_pic": _img_url(host, ch.get("thumbURL") or ch.get("siteLogoURL")) or BLANK_PIC,
                     "vod_tag": "folder", "vod_remarks": ("%s 部" % cnt) if cnt else "频道"})
    return rows


def _folder_pornstars(pg, host):
    data = fetch_initials(HOME + "pornstars/%d" % pg)
    lp = data.get("layoutPage") or {}
    rows = []
    for ps in (lp.get("pornstarListProps") or {}).get("pornstars") or []:
        slug = _slug(ps.get("pageURL"))
        if not slug or not SAFE_SLUG.match(slug):
            continue
        remarks = []
        if ps.get("translatedCountryName"):
            remarks.append(str(ps.get("translatedCountryName")))
        if ps.get("videoCount"):
            remarks.append("%s 部" % ps.get("videoCount"))
        rows.append({"vod_id": "ps:" + slug, "vod_name": ps.get("name") or slug,
                     "vod_pic": _img_url(host, ps.get("imageThumbUrl") or ps.get("logoThumbUrl")) or BLANK_PIC,
                     "vod_tag": "folder", "vod_remarks": " · ".join(remarks) or "明星"})
    return rows


def _videos_from_page(url, kind, host):
    data = fetch_initials(url)
    items = []
    last = 1
    if kind in ("newest", "best", "channel"):
        lp = data.get("layoutPage") or {}
        items = (lp.get("videoListProps") or {}).get("videoThumbProps") or []
        if not items:
            # 4k 的默认排序（featured）把片子放在 trendingVideoListProps 里，其他排序在 videoListProps
            items = (lp.get("trendingVideoListProps") or {}).get("videoThumbProps") or []
        last = (lp.get("paginationProps") or {}).get("lastPageNumber") or 1
    elif kind == "4k":
        lp = data.get("layoutPage") or {}
        items = (lp.get("trendingVideoListProps") or {}).get("videoThumbProps") or []
        if not items:
            items = (lp.get("videoListProps") or {}).get("videoThumbProps") or []
        last = (lp.get("paginationProps") or {}).get("lastPageNumber") or 1
    elif kind == "category":
        pc = data.get("pagesCategoryComponent") or {}
        items = (pc.get("trendingVideoListProps") or {}).get("videoThumbProps") or []
        last = (pc.get("paginationProps") or {}).get("lastPageNumber") or 1
    elif kind == "pornstar":
        ts = data.get("trendingVideoSectionComponent") or {}
        items = (ts.get("videoListProps") or {}).get("videoThumbProps") or []
        last = (data.get("paginationComponent") or {}).get("lastPageNumber") or 1
    elif kind == "search":
        items = (data.get("searchResult") or {}).get("videoThumbProps") or []
        last = (data.get("pagination") or {}).get("maxPage") or 1
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        purl = it.get("pageURL") or ""
        title = it.get("title") or ""
        if not purl or not title:
            continue
        rows.append({
            "vod_id": _abs_url(purl),
            "vod_name": _html.unescape(str(title)),
            "vod_pic": _img_url(host, it.get("thumbURL") or it.get("imageURL")) or BLANK_PIC,
            "vod_remarks": fmt_duration(it.get("duration")),
        })
    try:
        last = int(last)
    except Exception:
        last = 1
    return rows, max(last, 1)


def _group_default_slug(gid):
    for g in _cat_groups():
        if str(g.get("id")) == str(gid):
            vals = _group_items(g)
            return vals[0]["v"] if vals else ""
    return ""


def _sort_url(prefix, pg, sort="", rng=""):
    """拼上游排序/范围 URL。prefix 形如 'categories/milf'、'4k'、'best'、''（根页）。
    规则（实测）：
      featured/空 → 不带排序段（默认页）；newest → 只有 /newest/<pg>（上游不吃 range）；
      其余 sort 段后可选 range 段（any/空 不带）。"""
    sort = (sort or "").strip()
    rng = (rng or "").strip()
    if sort == "featured":
        sort = ""
    if sort not in SORT_VALUES:
        sort = ""
    if rng not in RANGE_VALUES or rng == "any":
        rng = ""
    base = (HOME + prefix + "/") if prefix else HOME
    if not sort:
        return base + "%d" % pg
    segs = [sort]
    if rng and sort != "newest":
        segs.append(rng)
    return base + "/".join(segs) + "/%d" % pg


def facade_category(tid, pg, host, sub="", sort="", rng=""):
    tid = (tid or "").strip()
    pg = _safe_int(pg)
    q = lambda s: urllib.parse.quote(s, safe="")
    if tid in ("", "newest"):
        return _videos_from_page(HOME + "newest/%d" % pg, "newest", host)
    if tid == "best":
        s = sort if sort in ("most-viewed", "most-commented") else "best"
        r = rng if (rng in RANGE_VALUES and rng != "any") else ""
        return _videos_from_page(HOME + s + "/" + (r + "/" if r else "") + "%d" % pg, "best", host)
    if tid == "4k":
        return _videos_from_page(_sort_url("4k", pg, sort, rng), "4k", host)
    if tid == "chinese":
        return _videos_from_page(_sort_url("categories/chinese", pg, sort, rng), "category", host)
    if tid == "channels":
        return _folder_channels(pg, host), 1
    if tid == "pornstars":
        return _folder_pornstars(pg, host), 1
    if tid.startswith("cg:"):
        slug = (sub or "").strip()
        if not slug or not SAFE_SLUG.match(slug):
            slug = _group_default_slug(tid[3:])
        if slug:
            return _videos_from_page(_sort_url("categories/" + q(slug), pg, sort, rng), "category", host)
        return facade_group(tid[3:], host), 1
    if tid.startswith("cat:"):
        slug = tid[4:]
        if SAFE_SLUG.match(slug):
            return _videos_from_page(HOME + "categories/%s/%d" % (q(slug), pg), "category", host)
    elif tid.startswith("ch:"):
        slug = tid[3:]
        if SAFE_SLUG.match(slug):
            return _videos_from_page(HOME + "channels/%s/%d" % (q(slug), pg), "channel", host)
    elif tid.startswith("ps:"):
        slug = tid[3:]
        if SAFE_SLUG.match(slug):
            return _videos_from_page(HOME + "pornstars/%s/%d" % (q(slug), pg), "pornstar", host)
    return _videos_from_page(HOME + "newest/%d" % pg, "newest", host)


def facade_search(key, pg, host):
    pg = _safe_int(pg)
    url = HOME + "search/%s?page=%d" % (urllib.parse.quote(key, safe=""), pg)
    return _videos_from_page(url, "search", host)


def _meta(html, prop):
    for pat in (r'<meta[^>]+(?:property|name|itemprop)=["\']%s["\'][^>]+content=["\']([^"\']*)["\']' % re.escape(prop),
                r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name|itemprop)=["\']%s["\']' % re.escape(prop)):
        m = re.search(pat, html, re.S)
        if m:
            return _html.unescape(m.group(1)).strip()
    return ""


def _find_m3u8(html):
    for tag in re.findall(r"<link\b[^>]*>", html):
        if "preload" in tag and "m3u8" in tag:
            m = re.search(r'href=["\']([^"\']+)["\']', tag)
            if m:
                return _prefer_h264(_html.unescape(m.group(1)))
    m = re.search(r'https?://[^"\'\s<>\\]+?\.m3u8[^"\'\s<>\\]*', html)
    return _prefer_h264(_html.unescape(m.group(0))) if m else ""


def _prefer_h264(m3u8):
    """AV1 master 换成同路径的 H.264 master（`.av1.mp4.m3u8` -> `.h264.mp4.m3u8`）。"""
    if not m3u8:
        return m3u8
    if ".av1." in m3u8:
        return m3u8.replace(".av1.", ".h264.", 1)
    return m3u8


def _token_ttl(m3u8):
    m = re.search(r",(\d{10})/", m3u8)
    if not m:
        return DETAIL_TTL
    exp = int(m.group(1))
    if exp < 1700000000:
        return DETAIL_TTL
    remain = exp - time.time() - 120
    if remain < 30:
        return 30
    return int(min(DETAIL_TTL, remain))


def facade_detail(url, host):
    url = _abs_url(url)
    now = time.time()
    d = None
    with DETAIL_LOCK:
        hit = DETAIL_CACHE.get(url)
        if hit and now - hit[0] < hit[2]:
            d = hit[1]
    if d is None:
        r = SESSION.get(url, headers={"Referer": HOME}, timeout=(8, 30), verify=False)
        if r.status_code != 200:
            raise RuntimeError("detail upstream %d" % r.status_code)
        html = r.text
        m3 = _prefer_h264(_find_m3u8(html))
        if not m3:
            raise RuntimeError("no m3u8 found")
        title = _meta(html, "og:title")
        if not title:
            m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
            title = re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else url.rstrip("/").rsplit("/", 1)[-1]
        pic = _meta(html, "og:image")
        desc = _meta(html, "description")
        m = re.search(r'"duration"\s*:\s*(\d+)', html)
        dur = int(m.group(1)) if m else 0
        d = {"url": url, "title": _html.unescape(title), "pic": pic, "desc": desc, "dur": dur, "m3u8": m3}
        with DETAIL_LOCK:
            if len(DETAIL_CACHE) > 200:
                DETAIL_CACHE.clear()
            DETAIL_CACHE[url] = (now, d, _token_ttl(m3))
    play = "http://%s/hls.m3u8?u=%s" % (host, urllib.parse.quote(d["m3u8"], safe=""))
    return {
        "vod_id": url,
        "vod_name": d["title"],
        "vod_pic": _img_url(host, d["pic"]) or BLANK_PIC,
        "vod_remarks": fmt_duration(d["dur"]),
        "vod_duration": fmt_duration(d["dur"]),
        "vod_content": (d["desc"] or d["title"]) + " [xHamster网关 v%s]" % VER,
        "vod_play_from": "xHamster",
        "vod_play_url": "正片$" + play,
    }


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

    # ------------------------------------------------------------------ CMS 门面
    def _cms(self, q, head=False):
        host = self._host()
        one = lambda name, dft="": (q.get(name) or [dft])[0]
        ac = (one("ac", "list") or "list").lower()
        tid = one("t")
        pg_raw = one("pg", "1")
        wd = one("wd")
        ids = one("ids")
        # TVBox 筛选条：客户端把选中的筛选键值以 JSON 放在 f=（type 1 站点；见 FongMi SiteApi）。
        # 例：f={"cat":"milf"} → 用 milf 这个子分类去拉 /categories/milf/<pg>
        _fobj = {}
        _fraw = (one("f") or "").strip()
        if _fraw:
            try:
                _parsed = json.loads(_fraw)
                if isinstance(_parsed, dict):
                    _fobj = _parsed
            except Exception:
                _fobj = {}

        def pick_cat():
            v = _fobj.get("cat")
            if isinstance(v, dict):
                v = v.get("v") or v.get("value")
            if not v:
                v = one("cat")
            return v.strip() if isinstance(v, str) else ""

        def pick_f(key, allowed):
            v = _fobj.get(key)
            if isinstance(v, dict):
                v = v.get("v") or v.get("value")
            if not isinstance(v, str):
                v = one(key)
            v = (v or "").strip()
            return v if v in allowed else ""

        def pack(rows, page, last, classes, code=1, msg="数据列表"):
            out = {"code": code, "msg": msg, "page": page, "pagecount": max(1, last),
                   "limit": len(rows), "total": max(len(rows), last * 20), "list": rows}
            if classes is not None:
                out["class"] = classes
                out["filters"] = facade_filters(classes)
            return out

        try:
            # 注意：type 1 客户端分类翻页也发 ac=detail，只有带 ids 才是详情
            if ids:
                rows = []
                for vid in [x.strip() for x in ids.split(",") if x.strip()][:30]:
                    if not re.match(r"^https?://", vid):
                        continue
                    try:
                        rows.append(facade_detail(vid, host))
                    except Exception as e:
                        log("[cms] detail fail %s: %s" % (vid[:90], e))
                return self._json(pack(rows, 1, 1, None), head)
            classes = facade_classes()
            if ac in ("flitter", "filter") or one("filter").lower() == "true":
                return self._json(pack([], 1, 1, classes), head)
            if wd:
                rows, last = facade_search(wd, pg_raw, host)
                return self._json(pack(rows, _safe_int(pg_raw), last, classes), head)
            if not tid:
                rows, last = facade_category("newest", "1", host)
                return self._json(pack(rows, 1, last, classes), head)
            rows, last = facade_category(tid, pg_raw, host,
                                         sub=pick_cat() if tid.startswith("cg:") else "",
                                         sort=pick_f("sort", SORT_VALUES),
                                         rng=pick_f("range", RANGE_VALUES))
            return self._json(pack(rows, _safe_int(pg_raw), last, classes), head)
        except Exception as e:
            log("[cms] fail %s: %s" % (self.path[:140], e))
            try:
                classes = facade_classes()
            except Exception:
                classes = []
            return self._json(pack([], 1, 1, classes, code=0, msg="error: %s" % e), head)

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
                               "usage": "/api.php/provide/vod/ /page?u= /img?u= /hls?u="}, head)
        if p.startswith("/api.php/provide/vod") or p.startswith("/provide/vod"):
            return self._cms(q, head=head)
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
