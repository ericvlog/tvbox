#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eporner-gateway — Eporner 登录态 CMS 门面网关（TVBox / FongMi type 1）

为什么要有它：Eporner 官方只有公开搜索 API，没有「稍后观看 / 收藏视频 / 收藏播放列表」
的公开接口——这些只在登录态的个人主页 HTML 里。本网关挂在已登录的 Chrome（CDP 9339，
profile=%TEMP%\\eporner-login-profile）上，在页面内同源 fetch 那些页面并解析成 CMS JSON；
播放走本机 /play 代理（补 Referer/UA，透传 Range 206）。

路由：
  /                         自检信息（site/ver）
  /api.php/provide/vod/     CMS 门面
      ac=list / ac=detail&t=<tid>&pg=<n>      分类 / 播放列表翻页
      ac=detail&ids=<url>                     视频详情（多清晰度线路）
      ac=detail&wd=<词>&pg=<n>                搜索（/api/v2/video/search/）
  分类：
      watch-later           稍后观看（个人主页，42 条/页）
      favourite-videos      收藏视频
      favourite-playlists   收藏播放列表（海报卡 + vod_tag=folder 行；**不要**给 tab 加 type_flag=1）
      pl:<path>             某个播放列表内的视频（点击 folder 行后由客户端带回来；
                            支持筛选 f={"sort":"newest|oldest|views"} → 上游 ?sort=）
      page:/cat:/tag: 前缀   13 个浏览页（见 BROWSE_PAGES 表），都在 class 里各占一个 tab：
                              cat/tag 页上游有 6 种排序 → filters 下发 sort（recent/top-weekly/
                              top-monthly/most-viewed/top-rated/longest）；
                              flat 页（best-videos / country-top / recommendations）上游没有排序入口
                              → 不下发 filters，只给默认顺序 + 分页
  上游 URL 规则（2027-01-03 实测）：
      cat 页：/cat/<slug>[/PROD-home]/SORT-<slug>/<pg>/     （SORT- 前缀，pg 在排序段之后）
      tag 页：/tag/<slug>/<pg>/<sort>/                     （无前缀，pg 在排序段之前；写在后面会回到 p1）
      flat 页：<path><pg>/                                  （任何排序段/参数都被上游忽略，逐条 data-id 相同）
  筛选条（filters，key=tab type_id）：favourite-playlists 带 sort（newest/oldest/views），
  内页 pl:<path> 由 FongMi 从父 tab 继承筛选条；cat/tag 浏览页各自带 sort（6 个值）。
   /play/<name>.mp4?u=       CDN 播放代理（Range）
  /img?u=                  封面代理
"""
import argparse
import html as _html
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VER = "v1.2"
SITE = "https://www.eporner.com"
PROFILE = os.path.join(tempfile.gettempdir(), "eporner-login-profile")
CDP_PORT = 9339
ME = os.environ.get("EPORNER_USER", "plsharevme")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
]

_CTX = ssl.create_default_context()
IMG_CACHE = {}
IMG_LOCK = threading.Lock()
CACHE_TTL = 90          # 列表页缓存秒数（稍后观看会变，别太长）
DETAIL_TTL = 900        # 详情缓存上限（实际按 CDN token 过期时间再收窄）

# 分类：目录/子目录一律「普通 tab + 行内 vod_tag=folder」—— 不要写 type_flag=1。
# FongMi 的 Class.isFolder() 就是 type_flag=="1"：带了会让整个 tab 强制 Style.list()，且
# FolderFragment.openFolder 把 isFolder 传给子页 → 进到目录里面也永远是 list。
# 不写 type_flag、只让行带 vod_tag:"folder"，父页与子页都走站点 style（config 里的 rect 海报）。
CATS = [
    ("watch-later", "稍后观看", ""),
    ("favourite-videos", "收藏视频", ""),
    ("favourite-playlists", "收藏播放列表", ""),
]

# 排序选项（收藏播放列表内页上游 nav.pf-sort 实测支持三种；值 = 上游 ?sort= 参数，newest 是默认不带参）
SORT_OPTS = [("newest", "最新添加"), ("oldest", "最早添加"), ("views", "最多浏览")]
SORT_VALUES = {v for v, _ in SORT_OPTS}

# 浏览页排序（cat/tag 上游实测支持六种；值 = 上游 slug，recent 是默认不带段）
PAGE_SORT_OPTS = [
    ("recent", "Most recent"),
    ("top-weekly", "Weekly Top"),
    ("top-monthly", "Monthly Top"),
    ("most-viewed", "Most viewed"),
    ("top-rated", "Top rated"),
    ("longest", "Longest"),
]
PAGE_SORT_VALUES = {v for v, _ in PAGE_SORT_OPTS}

# 浏览页 tab（type_id, 显示名, 上游基础路径, 类型）
#   cat/tag：上游有排序条 → filters 下发 PAGE_SORT_OPTS 六个值
#   flat：/best-videos/、/country-top/my/、/recommendations/ 上游没有任何排序入口，
#         SORT-*/?sort=/?order=/?period= 等全试过，返回的视频 data-id 与默认页逐条相同 →
#         不下发排序下拉（上游不支持的排序不发），只保留默认顺序 + 分页
BROWSE_PAGES = [
    {"tid": "page:best-videos", "name": "最佳视频", "path": "/best-videos/", "kind": "flat"},
    {"tid": "page:country-top-my", "name": "马来西亚热门", "path": "/country-top/my/", "kind": "flat"},
    {"tid": "page:recommendations", "name": "为你推荐", "path": "/recommendations/", "kind": "flat"},
    {"tid": "cat:indonesia", "name": "印度尼西亚", "path": "/cat/indonesia/PROD-home/", "kind": "cat"},
    {"tid": "cat:pinay", "name": "菲律宾 Pinay", "path": "/cat/pinay/", "kind": "cat"},
    {"tid": "cat:webcam", "name": "摄像头 Webcam", "path": "/cat/webcam/", "kind": "cat"},
    {"tid": "cat:vintage", "name": "复古 Vintage", "path": "/cat/vintage/PROD-home/", "kind": "cat"},
    {"tid": "cat:asian", "name": "亚洲 Asian", "path": "/cat/asian/", "kind": "cat"},
    {"tid": "tag:asian-homemade", "name": "亚洲自拍 Asian Homemade", "path": "/tag/asian-homemade/", "kind": "tag"},
    {"tid": "tag:chinese-cam-girl", "name": "中国直播女 Chinese Cam", "path": "/tag/chinese-cam-girl/", "kind": "tag"},
    {"tid": "tag:chinese", "name": "中国 Chinese", "path": "/tag/chinese/", "kind": "tag"},
    {"tid": "cat:squirt", "name": "潮吹 Squirt", "path": "/cat/squirt/", "kind": "cat"},
    {"tid": "cat:japanese", "name": "日本 Japanese", "path": "/cat/japanese/", "kind": "cat"},
]
BROWSE_BY_TID = {b["tid"]: b for b in BROWSE_PAGES}


def log(*parts):
    s = " ".join(str(p) for p in parts)
    try:
        print("[%s] %s" % (time.strftime("%H:%M:%S"), s), flush=True)
    except Exception:
        pass


def clean(s):
    s = _html.unescape(s or "")
    return re.sub(r"\s+", " ", s).strip()


def fmt_dur(sec):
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


def doh_ip(host):
    """Cloudflare DoH 拿真实 IP（本机 DNS 对 eporner 主域被污染）。"""
    try:
        req = urllib.request.Request(
            "https://cloudflare-dns.com/dns-query?name=%s&type=A" % host,
            headers={"accept": "application/dns-json"})
        data = json.loads(urllib.request.urlopen(req, timeout=6, context=_CTX).read().decode())
        for a in data.get("Answer") or []:
            if a.get("type") == 1 and re.match(r"^\d+\.\d+\.\d+\.\d+$", a.get("data") or ""):
                return a["data"]
    except Exception:
        pass
    return None


def _abs(url):
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("http"):
        return url
    return urllib.parse.urljoin(SITE + "/", url)


def _res_of(v):
    m = re.search(r"(\d{3,4})p", (v.get("k") or "") + " " + (v.get("label") or ""))
    return int(m.group(1)) if m else 0


def img_url(host, src):
    if not src or src.startswith("data:"):
        return ""
    return "http://%s/img?u=%s" % (host, urllib.parse.quote(_abs(src), safe=""))


def proxy_url(host, src):
    """播放地址带 .mp4 后缀：不少盒子的播放器靠扩展名挑解码器。"""
    tail = src.split("?")[0].rstrip("/").split("/")[-1] or "video"
    if not tail.lower().endswith((".mp4", ".m4v")):
        tail = "video.mp4"
    return "http://%s/play/%s?u=%s" % (host, urllib.parse.quote(tail, safe=""),
                                       urllib.parse.quote(src, safe=""))


# ====================================================================== Browser
class Browser:
    """有头 Chrome + CDP。挂在已登录的 profile（9339）上，页面内 fetch 同源页面。"""

    def __init__(self):
        self.proc = None
        self.ws = None
        self._id = 0
        self.lock = threading.RLock()        # CDP 单通道：多线程必须排队
        self.connect_lock = threading.Lock()
        self.cache = {}                      # path -> (ts, rows)
        self.detail_cache = {}               # url -> (ts, ttl, data)
        self.detail_lock = threading.Lock()
        self.last_good = {}

    # ---- CDP 底层 ----
    def _http_json(self, path, timeout=5):
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (CDP_PORT, path), timeout=timeout) as r:
            return json.loads(r.read().decode())

    def _pick_page(self):
        targets = self._http_json("/json")
        pages = [t for t in targets if t.get("type") == "page"]
        if not pages:
            raise RuntimeError("no page target")
        for t in pages:
            if "eporner" in (t.get("url") or ""):
                return t
        return pages[0]

    def start(self):
        import websocket  # noqa: F401
        if self.alive():
            # 9339 已经在跑（登录态 Chrome），直接挂上去，不要抢 profile
            self._connect()
            return
        chrome = next((p for p in CHROME_CANDIDATES if p and os.path.exists(p)), None)
        if not chrome:
            raise RuntimeError("chrome not found")
        ip = doh_ip("www.eporner.com")
        log("[chrome] DoH www.eporner.com ->", ip)
        os.makedirs(PROFILE, exist_ok=True)
        args = [chrome,
                "--remote-debugging-port=%d" % CDP_PORT,
                "--user-data-dir=%s" % PROFILE,
                "--no-first-run", "--no-default-browser-check",
                "--disable-session-crashed-bubble", "--hide-crash-restore-bubble",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--disable-features=CalculateNativeWinOcclusion",
                "--window-position=-2400,-2400",
                "--window-size=1280,900"]
        if ip:
            args.append("--host-resolver-rules=MAP www.eporner.com %s" % ip)
        args.append(SITE + "/")
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            try:
                self._pick_page()
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("chrome debug port not up")
        self._connect()

    def _connect(self):
        import websocket
        page = self._pick_page()
        self.ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=120,
                                              suppress_origin=True)
        self._hide()
        self._block()
        log("[chrome] attached", (page.get("url") or "")[:80])

    def _call(self, method, **params):
        if self.ws is None:
            raise RuntimeError("no ws")
        with self.lock:
            self._id += 1
            mid = self._id
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            end = time.time() + 120
            while time.time() < end:
                try:
                    raw = self.ws.recv()
                except Exception as e:
                    self.ws = None
                    raise RuntimeError("ws broken: %s" % e)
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
            self.ws = None
            raise TimeoutError(method)

    def alive(self):
        try:
            return bool(self._http_json("/json/version", timeout=3))
        except Exception:
            return False

    def ensure(self):
        if self.ws is not None and self._ws_ok():
            return
        with self.connect_lock:
            if self.ws is not None and self._ws_ok():
                return
            log("[chrome] (re)connect")
            try:
                if self.alive():
                    self._connect()
                    return
            except Exception as e:
                log("[chrome] reconnect failed:", e)
            self.stop()
            self.start()

    def _ws_ok(self):
        try:
            self._call("Browser.getVersion")
            return True
        except Exception:
            return False

    def _hide(self):
        if not self.proc:
            return                      # 挂的是外部已启动的 Chrome，不动它的窗口
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000
            hwnds = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def cb(hwnd, _):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == self.proc.pid:
                    cls = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, cls, 256)
                    if cls.value.startswith("Chrome_WidgetWin"):
                        hwnds.append(hwnd)
                return True

            user32.EnumWindows(cb, 0)
            for h in hwnds:
                style = user32.GetWindowLongW(h, GWL_EXSTYLE)
                user32.SetWindowLongW(h, GWL_EXSTYLE,
                                      (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
                user32.SetWindowPos(h, 0, -2400, -2400, 0, 0, 0x0001 | 0x0004)
                user32.ShowWindow(h, 0)
            if hwnds:
                log("[chrome] window hidden (%d)" % len(hwnds))
        except Exception as e:
            log("[chrome] hide failed:", e)

    def _block(self):
        try:
            self._call("Network.enable")
            self._call("Network.setBlockedURLs", urls=[
                "*.jpg*", "*.jpeg*", "*.png*", "*.webp*", "*.gif*", "*.svg*",
                "*.woff*", "*.ttf*", "*.otf*", "*.mp4*", "*.m3u8*",
                "*doubleclick*", "*googlesyndication*", "*google-analytics*",
                "*exoclick*", "*juicyads*", "*trafficjunky*", "*popads*",
            ])
        except Exception:
            pass

    def stop(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws = None
        if self.proc:
            try:
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
            self.proc = None

    def eval_json(self, js):
        res = self._call("Runtime.evaluate", expression=js,
                         returnByValue=True, awaitPromise=True)
        val = (res.get("result") or {}).get("value")
        if not val:
            return None
        try:
            return json.loads(val)
        except Exception:
            return None

    def _ensure_ready(self, timeout_s=25):
        """当前标签页必须停在 eporner 且加载完，否则页面内 fetch 报 Failed to fetch。"""
        end = time.time() + timeout_s
        while time.time() < end:
            try:
                r = self._call("Runtime.evaluate", expression=(
                    "JSON.stringify({href:location.href,ready:document.readyState})"),
                    returnByValue=True)
                info = json.loads((r.get("result") or {}).get("value") or "{}")
            except Exception:
                info = {}
            href = info.get("href") or ""
            if "eporner.com" in href and info.get("ready") == "complete":
                return True
            if "eporner.com" not in href:
                try:
                    self._call("Page.navigate", url=SITE + "/")
                except Exception:
                    pass
            time.sleep(1.0)
        return False

    # ---- 列表：视频卡 ----
    def list_rows(self, path):
        key = path
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        js = r"""(async () => {
  try {
    const ctl = new AbortController();
    const to = setTimeout(() => ctl.abort(), 45000);
    const r = await fetch(%s, {credentials:'include', cache:'no-store', signal: ctl.signal});
    clearTimeout(to);
    if (r.status !== 200) return JSON.stringify({status:r.status, rows:[]});
    const t = await r.text();
    const d = new DOMParser().parseFromString(t, 'text/html');
    const out = []; const seen = new Set();
    d.querySelectorAll('div.mb').forEach(card => {
      if (card.classList.contains('mbplaylist')) return;
      const a = card.querySelector('a[href*="/video-"]');
      if (!a) return;
      const href = a.getAttribute('href') || '';
      if (!href || seen.has(href)) return;
      seen.add(href);
      const img = card.querySelector('img');
      let pic = img ? (img.getAttribute('src') || '') : '';
      if ((!pic || pic.startsWith('data:')) && img) pic = img.getAttribute('data-src') || '';
      const tEl = card.querySelector('.mbtit a') || card.querySelector('.mbtit');
      const dur = card.querySelector('.mbtim');
      const q = card.querySelector('.mvhdico span');
      const up = card.querySelector('.mb-uploader a');
      out.push({
        href: href,
        name: ((tEl && tEl.textContent) || (img && img.getAttribute('alt')) || '').trim(),
        pic: pic,
        dur: dur ? dur.textContent.trim() : '',
        q: q ? q.textContent.trim() : '',
        up: up ? up.textContent.trim() : ''
      });
    });
    return JSON.stringify({status:r.status, rows:out});
  } catch(e) { return JSON.stringify({error:String(e)}); }
})()""" % json.dumps(SITE + path)
        data = None
        for attempt in range(2):
            try:
                self.ensure()
                self._ensure_ready()
                data = self.eval_json(js)
            except Exception as e:
                log("[list] %s 第 %d 次异常: %s" % (path, attempt + 1, e))
                data = None
            if data and data.get("rows"):
                break
            if data and data.get("status") in (404, 410):
                return []
            log("[list] %s 第 %d 次失败: %s" % (path, attempt + 1, (data or {}).get("error")))
            time.sleep(0.5)
        if data and data.get("rows"):
            self.cache[key] = (time.time(), data["rows"])
            self.last_good[key] = data["rows"]
            return data["rows"]
        stale = self.last_good.get(key)
        if stale:
            log("[list] %s 用上次缓存顶替（%d 条）" % (path, len(stale)))
            return stale
        return []

    # ---- 收藏播放列表卡 ----
    def playlist_rows(self, path):
        key = "plist:" + path
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        js = r"""(async () => {
  try {
    const ctl = new AbortController();
    const to = setTimeout(() => ctl.abort(), 45000);
    const r = await fetch(%s, {credentials:'include', cache:'no-store', signal: ctl.signal});
    clearTimeout(to);
    if (r.status !== 200) return JSON.stringify({status:r.status, rows:[]});
    const t = await r.text();
    const d = new DOMParser().parseFromString(t, 'text/html');
    const out = []; const seen = new Set();
    d.querySelectorAll('div.mbplaylist').forEach(card => {
      const a = card.querySelector('a[href*="/playlist/"]');
      if (!a) return;
      const href = a.getAttribute('href') || '';
      if (!href || seen.has(href)) return;
      seen.add(href);
      let img = null;
      card.querySelectorAll('img').forEach(im => {
        if (!img) { const s = im.getAttribute('src') || ''; if (s && !s.startsWith('data:')) img = im; }
      });
      if (!img) img = card.querySelector('img');
      const titleEl = card.querySelector('.mbtitphoto2');
      const cntEl = card.querySelector('.mbphoto2_playlistico');
      out.push({
        href: href,
        name: ((img && img.getAttribute('alt')) || (titleEl && titleEl.textContent) || href).trim(),
        pic: img ? (img.getAttribute('src') || '') : '',
        count: cntEl ? cntEl.textContent.trim() : ''
      });
    });
    return JSON.stringify({status:r.status, rows:out});
  } catch(e) { return JSON.stringify({error:String(e)}); }
})()""" % json.dumps(SITE + path)
        data = None
        for attempt in range(2):
            try:
                self.ensure()
                self._ensure_ready()
                data = self.eval_json(js)
            except Exception as e:
                log("[plist] %s 第 %d 次异常: %s" % (path, attempt + 1, e))
                data = None
            if data and data.get("rows"):
                break
            if data and data.get("status") in (404, 410):
                return []
            time.sleep(0.5)
        if data and data.get("rows"):
            self.cache[key] = (time.time(), data["rows"])
            self.last_good[key] = data["rows"]
            return data["rows"]
        stale = self.last_good.get(key)
        if stale:
            log("[plist] %s 用上次缓存顶替（%d 条）" % (path, len(stale)))
            return stale
        return []

    # ---- 详情：页面拿 vid/hash → xhr 拿 mp4 源 ----
    def _detail_ttl(self, d):
        exp = 0
        for v in d.get("mp4") or []:
            m = re.search(r"/(\d{10})_\d+\.\d+\.\d+\.\d+_\d+/", v.get("src") or "")
            if m:
                exp = max(exp, int(m.group(1)))
        if exp and exp > 1700000000:
            remain = exp - time.time() - 120
            if remain < 30:
                return 30
            return int(min(DETAIL_TTL, remain))
        return DETAIL_TTL

    def detail_rows(self, url):
        with self.detail_lock:
            hit = self.detail_cache.get(url)
            if hit and time.time() - hit[0] < hit[1]:
                return hit[2]
        js = r"""(async () => {
  try {
    const ctl = new AbortController();
    const to = setTimeout(() => ctl.abort(), 45000);
    const r = await fetch(__VIDEO_URL__, {credentials:'include', cache:'no-store', signal: ctl.signal});
    clearTimeout(to);
    const t = await r.text();
    if (r.status !== 200) return JSON.stringify({error: 'status ' + r.status});
    const m = t.match(/vid\s*=\s*'([^']+)';\s*[\w*\.]+hash\s*=\s*['"]([\da-fA-F]{32})/);
    if (!m) return JSON.stringify({error: 'no vid/hash'});
    const vid = m[1], hash = m[2];
    const B = "0123456789abcdefghijklmnopqrstuvwxyz";
    function enc(n, base) { n = parseInt(n, 16); if (n === 0) return "0"; let s = ""; while (n > 0) { s = B[n % base] + s; n = Math.floor(n / base); } return s; }
    let hc = ""; for (let i = 0; i < 32; i += 8) hc += enc(hash.slice(i, i + 8), 36);
    const x = await fetch(`/xhr/video/${vid}?hash=${hc}&device=generic&domain=www.eporner.com&fallback=false&embed=false&supportedFormats=mp4`, {credentials:'include', headers:{'X-Requested-With':'XMLHttpRequest'}});
    const tx = await x.text();
    let d = null; try { d = JSON.parse(tx); } catch(e) {}
    const d0 = new DOMParser().parseFromString(t, 'text/html');
    const og = (p) => { const el = d0.querySelector(`meta[property="${p}"]`); return el ? el.getAttribute('content') : ''; };
    const title = (og('og:title') || (d0.title || '').split(' - ')[0] || '').trim();
    const poster = og('og:image');
    const mp4 = [];
    if (d && d.sources && d.sources.mp4) {
      for (const [k, v] of Object.entries(d.sources.mp4)) {
        if (v && v.src) mp4.push({k: k, label: v.labelShort || k, src: v.src, def: !!v.default});
      }
    }
    return JSON.stringify({vid: vid, status: x.status, title: title, poster: poster,
      duration: d ? (d.duration || 0) : 0, mp4: mp4,
      err: (d && d.code ? (d.message || ('code ' + d.code)) : '')});
  } catch(e) { return JSON.stringify({error:String(e)}); }
})()""".replace("__VIDEO_URL__", json.dumps(url))
        data = None
        for attempt in range(2):
            try:
                self.ensure()
                self._ensure_ready()
                data = self.eval_json(js)
            except Exception as e:
                log("[detail] %s 第 %d 次异常: %s" % (url[:90], attempt + 1, e))
                data = None
            if data and not data.get("error") and data.get("mp4"):
                break
            time.sleep(0.5)
        if data and not data.get("error") and data.get("mp4"):
            ttl = self._detail_ttl(data)
            with self.detail_lock:
                if len(self.detail_cache) > 300:
                    self.detail_cache.clear()
                self.detail_cache[url] = (time.time(), ttl, data)
            return data
        with self.detail_lock:
            hit = self.detail_cache.get(url)
        if hit:
            log("[detail] %s 用缓存顶替" % url[:90])
            return hit[2]
        return data

    # ---- 搜索（公开 API，同源 fetch） ----
    def search_rows(self, wd, pg):
        try:
            self.ensure()
            self._ensure_ready()
            js = r"""(async () => {
  try {
    const u = "/api/v2/video/search/?query=" + encodeURIComponent(%s) + "&per_page=42&page=%d&order=latest";
    const r = await fetch(u, {credentials:'include', cache:'no-store'});
    const j = await r.json().catch(() => null);
    if (!j) return JSON.stringify({error:'bad json', status:r.status});
    const rows = (j.videos || []).map(v => ({
      href: v.url || '', name: v.title || '',
      pic: (v.default_thumb && v.default_thumb.src) || '',
      dur: v.length_min || '', q: '', up: ''
    }));
    return JSON.stringify({rows: rows, count: j.count || 0});
  } catch(e) { return JSON.stringify({error:String(e)}); }
})()""" % (json.dumps(wd), int(pg))
            data = self.eval_json(js)
            if data and not data.get("error"):
                return data
        except Exception as e:
            log("[search] fail:", e)
        return {"rows": [], "count": 0}


BROWSER = Browser()


# ====================================================================== 解析/门面
def to_video_row(raw, host):
    href = raw.get("href") or ""
    if "/video-" not in href:
        return None
    absu = _abs(href)
    marks = []
    for k in ("dur", "q", "up"):
        v = clean(raw.get(k) or "")
        if v:
            marks.append(v)
    return {"vod_id": absu, "vod_name": clean(raw.get("name")) or absu,
            "vod_pic": img_url(host, raw.get("pic") or ""), "vod_remarks": " · ".join(marks)}


def to_playlist_row(raw, host):
    href = raw.get("href") or ""
    if "/playlist/" not in href:
        return None
    if href.startswith("http"):
        href = urllib.parse.urlsplit(href).path
    if not href.startswith("/"):
        href = "/" + href
    if not href.endswith("/"):
        href += "/"
    marks = []
    cnt = clean(raw.get("count") or "")
    if cnt:
        marks.append("%s 部" % cnt)
    return {"vod_id": "pl:" + href, "vod_name": clean(raw.get("name")) or href,
            "vod_pic": img_url(host, raw.get("pic") or ""), "vod_tag": "folder",
            "vod_remarks": " · ".join(marks) or "播放列表"}


def facade_classes():
    out = []
    for tid, name, flag in CATS:
        d = {"type_id": tid, "type_name": name}
        if flag:
            d["type_flag"] = flag
        out.append(d)
    for b in BROWSE_PAGES:
        out.append({"type_id": b["tid"], "type_name": b["name"]})
    return out


def facade_filters(classes=None):
    """TVBox 筛选条（type 1 站点）：客户端选完以 f={"sort":"views"} 带回来（见 FongMi SiteApi.categoryContent）。
    - favourite-playlists：收藏播放列表内页上游有排序（Newest added / Oldest added / Most viewed）；收藏页本身
      不支持排序，筛选条挂在该 tab 下是为了让客户端把 sort 默认值/选项继承给子页 pl:<path>
      （FongMi TypeFragment.getFilter）。
    - cat/tag 浏览页：上游有六种排序 → 每个 tab 带一份 sort 下拉。
    - flat 浏览页：上游没有排序入口 → 不下发（发了也只是假选项）。"""
    sort_v = [{"n": n, "v": v} for v, n in SORT_OPTS]
    out = {"favourite-playlists": [{"key": "sort", "name": "排序", "init": "newest", "value": sort_v}]}
    page_sort_v = [{"n": n, "v": v} for v, n in PAGE_SORT_OPTS]
    for b in BROWSE_PAGES:
        if b["kind"] in ("cat", "tag"):
            out[b["tid"]] = [{"key": "sort", "name": "排序", "init": "recent", "value": page_sort_v}]
    return out


def _list_path(kind, pg):
    if kind == "favourite-videos":
        base = "/profile/%s/favourite-videos/" % ME
    elif kind == "favourite-playlists":
        base = "/profile/%s/playlists/favourites/" % ME
    else:
        base = "/profile/%s/watch-later/" % ME
    if pg and pg > 1:
        return base + "%d/" % pg
    return base


def facade_category(tid, pg, host, sort=""):
    tid = (tid or "").strip()
    try:
        pg = max(1, int(pg or 1))
    except Exception:
        pg = 1
    b = BROWSE_BY_TID.get(tid)
    if b:
        path = _browse_path(b, pg, sort)
        raw = BROWSER.list_rows(path)
        rows = [r for r in (to_video_row(x, host) for x in raw) if r]
        return rows, 999
    if sort not in SORT_VALUES:
        sort = ""
    if tid == "favourite-playlists":
        raw = BROWSER.playlist_rows(_list_path("favourite-playlists", pg))
        rows = [r for r in (to_playlist_row(x, host) for x in raw) if r]
        return rows, 1
    if tid.startswith("pl:"):
        path = tid[3:]
        if not path.startswith("/"):
            path = "/" + path
        if not path.endswith("/"):
            path += "/"
        if ".." in path or "/playlist/" not in path:
            return [], 1
        url = path if pg <= 1 else path + "%d/" % pg
        if sort in ("oldest", "views"):
            url += "?sort=" + sort
        raw = BROWSER.list_rows(url)
        rows = [r for r in (to_video_row(x, host) for x in raw) if r]
        return rows, 999
    if tid == "favourite-videos":
        raw = BROWSER.list_rows(_list_path("favourite-videos", pg))
    else:
        raw = BROWSER.list_rows(_list_path("watch-later", pg))
    rows = [r for r in (to_video_row(x, host) for x in raw) if r]
    return rows, 99


def _browse_path(b, pg, sort):
    """按上游实测规则拼浏览页 URL（不要在 tag 页把页码写在排序段后面）。"""
    base = b["path"]
    kind = b["kind"]
    if kind == "flat":
        return base if pg <= 1 else base + "%d/" % pg
    s = sort if (sort in PAGE_SORT_VALUES and sort != "recent") else ""
    if kind == "cat":
        return base + ("SORT-%s/" % s if s else "") + ("%d/" % pg if pg > 1 else "")
    return base + ("%d/" % pg if pg > 1 else "") + ("%s/" % s if s else "")


def facade_search(wd, pg, host):
    try:
        pg = max(1, int(pg or 1))
    except Exception:
        pg = 1
    d = BROWSER.search_rows(wd, pg)
    rows = [r for r in (to_video_row(x, host) for x in (d.get("rows") or [])) if r]
    count = int(d.get("count") or 0)
    last = max(1, min(999, (count + 41) // 42)) if count else 99
    return rows, last


def facade_detail(video_url, host):
    video_url = _abs(video_url)
    d = BROWSER.detail_rows(video_url)
    if not d or d.get("error") or not d.get("mp4"):
        raise RuntimeError("detail fail: %s" % ((d or {}).get("error") or "no mp4"))
    mp4 = list(d["mp4"])
    mp4.sort(key=lambda v: (_res_of(v), 1 if v.get("def") else 0), reverse=True)
    dur = int(d.get("duration") or 0)
    ds = fmt_dur(dur)
    froms, urls = [], []
    for v in mp4[:5]:
        froms.append("Eporner-" + (v.get("k") or v.get("label") or "video"))
        urls.append("正片$" + proxy_url(host, v["src"]))
    marks = [ds] if ds else []
    if mp4:
        marks.append(mp4[0].get("k") or "")
    title = clean(d.get("title")) or video_url.rstrip("/").rsplit("/", 1)[-1]
    return {
        "vod_id": video_url,
        "vod_name": title,
        "vod_pic": img_url(host, d.get("poster") or ""),
        "vod_remarks": " · ".join([m for m in marks if m]),
        "vod_duration": ds,
        "vod_content": "[Eporner网关 %s] %s · %s" % (
            VER, d.get("vid") or "", " / ".join(v.get("k") or "" for v in mp4[:5])),
        "vod_play_from": "$$$".join(froms),
        "vod_play_url": "$$$".join(urls),
    }


# ====================================================================== 播放/图片代理
def proxy_play(handler, url):
    """转发 Eporner CDN 视频，补 Referer/UA，透传 Range（206）。"""
    if not url.startswith("http"):
        handler.send_error(400, "bad u")
        return
    rng = handler.headers.get("Range")
    headers = {"User-Agent": UA, "Referer": SITE + "/", "Accept": "*/*", "Origin": SITE}
    if rng:
        headers["Range"] = rng
    req = urllib.request.Request(url, headers=headers,
                                 method=("HEAD" if handler.command == "HEAD" else "GET"))
    try:
        resp = urllib.request.urlopen(req, timeout=90, context=_CTX)
    except Exception as e:
        log("[play] open failed: %s (%s)" % (e, url.split("?")[0][-50:]))
        try:
            handler.send_error(502, "bad gateway")
        except Exception:
            pass
        return
    sent = 0
    try:
        handler.send_response(resp.status)
        for k in ("Content-Type", "Content-Length", "Content-Range"):
            v = resp.headers.get(k)
            if v:
                handler.send_header(k, v)
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header("Content-Disposition", 'inline; filename="video.mp4"')
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command == "HEAD":
            log("[play] HEAD %s -> %s" % (url.split("?")[0][-50:], resp.status))
            return
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            handler.wfile.write(chunk)
            sent += len(chunk)
    except Exception as e:
        log("[play] stopped after %d bytes: %s" % (sent, e))
    finally:
        try:
            handler.wfile.flush()
        except Exception:
            pass
    log("[play] %s range=%s -> %s, %d bytes" % (
        url.split("?")[0][-50:], rng or "-", resp.status, sent))


# ====================================================================== HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "eporner-gateway/" + VER

    def log_message(self, fmt, *args):
        return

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

    def do_GET(self):
        self._route(head=False)

    def do_HEAD(self):
        self._route(head=True)

    def _route(self, head=False):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        if path == "/" or path == "":
            return self._json({"ok": True, "site": "eporner-gateway", "ver": VER,
                               "usage": "/api.php/provide/vod/ /play/<name>.mp4?u= /img?u="}, head)
        if path == "/play" or path.startswith("/play/"):
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"missing u", head=head)
            return proxy_play(self, src)
        if path == "/img":
            src = (q.get("u") or [""])[0]
            if not src:
                return self._send(400, b"missing u", head=head)
            return self._img(src, head)
        if path.rstrip("/") in ("/api.php/provide/vod", "/api.php/provide/vod/index.php"):
            return self._cms(q, head)
        return self._send(404, b"not found", head=head)

    def _img(self, url, head=False):
        hit = IMG_CACHE.get(url)
        if hit:
            return self._send(200, hit, "image/jpeg",
                              {"Cache-Control": "public, max-age=86400"}, head)
        if not url.startswith("http"):
            return self._send(400, b"bad url", head=head)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": SITE + "/"})
            r = urllib.request.urlopen(req, timeout=20, context=_CTX)
            raw = r.read()
            ctype = r.headers.get("Content-Type") or "image/jpeg"
        except Exception as e:
            log("[img] fail: %s (%s)" % (e, url[-50:]))
            return self._send(502, b"upstream error", head=head)
        with IMG_LOCK:
            if len(IMG_CACHE) > 600:
                IMG_CACHE.clear()
            IMG_CACHE[url] = raw
        return self._send(200, raw, ctype, {"Cache-Control": "public, max-age=86400"}, head)

    def _cms(self, q, head=False):
        host = self._host()
        one = lambda name, dft="": (q.get(name) or [dft])[0]
        ac = (one("ac", "list") or "list").lower()
        tid = one("t")
        pg_raw = one("pg", "1")
        wd = one("wd")
        ids = one("ids")
        # TVBox 筛选条：客户端把选中的筛选键值 JSON 放在 f=（type 1 站点；见 FongMi SiteApi）。
        # 例：f={"sort":"views"} → 播放列表内页拼 ?sort=views
        _fobj = {}
        _fraw = (one("f") or "").strip()
        if _fraw:
            try:
                _parsed = json.loads(_fraw)
                if isinstance(_parsed, dict):
                    _fobj = _parsed
            except Exception:
                _fobj = {}

        def pick_sort():
            v = _fobj.get("sort")
            if isinstance(v, dict):
                v = v.get("v") or v.get("value")
            if not isinstance(v, str):
                v = one("sort")
            return (v or "").strip()

        def pack(rows, page, last, classes, code=1, msg="数据列表"):
            out = {"code": code, "msg": msg, "page": page, "pagecount": max(1, last),
                   "limit": len(rows), "total": max(len(rows), last * 20), "list": rows}
            if classes is not None:
                out["class"] = classes
                out["filters"] = facade_filters(classes)
            return out

        try:
            # type 1 客户端分类翻页也发 ac=detail，只有带 ids 才是详情
            if ids:
                rows = []
                for vid in [x.strip() for x in ids.split(",") if x.strip()][:30]:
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
                tid = "watch-later"
            rows, last = facade_category(tid, pg_raw, host, sort=pick_sort())
            return self._json(pack(rows, _safe_int(pg_raw), last, classes), head)
        except Exception as e:
            log("[cms] fail %s: %s" % (self.path[:140], e))
            try:
                classes = facade_classes()
            except Exception:
                classes = []
            return self._json(pack([], 1, 1, classes, code=0, msg="error: %s" % e), head)


def _safe_int(v, default=1):
    try:
        return max(1, int(str(v).strip() or default))
    except Exception:
        return default


class Tee(object):
    def __init__(self, fh):
        self.fh = fh

    def write(self, s):
        try:
            self.fh.write(s)
            self.fh.flush()
        except Exception:
            pass
        return len(s)

    def flush(self):
        try:
            self.fh.flush()
        except Exception:
            pass


def watchdog(stop_evt, interval=60):
    while not stop_evt.wait(interval):
        try:
            if not BROWSER.alive():
                log("[watch] chrome down, restarting")
                BROWSER.ws = None
                BROWSER.start()
            elif BROWSER.ws is None:
                log("[watch] ws missing, reconnecting")
                BROWSER._connect()
        except Exception as e:
            log("[watch] failed:", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8088)
    ap.add_argument("--log", default="")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if args.log:
        fh = open(args.log, "a", encoding="utf-8")
        sys.stdout = Tee(fh)
        sys.stderr = Tee(fh)

    # 单实例
    s = socket.socket()
    try:
        if s.connect_ex(("127.0.0.1", args.port)) == 0:
            log("[http] port %d already in use, another gateway is running" % args.port)
            return 100
    finally:
        s.close()

    log("eporner-gateway %s starting on 0.0.0.0:%d" % (VER, args.port))
    BROWSER.start()

    def warm():
        try:
            rows = BROWSER.list_rows(_list_path("watch-later", 1))
            log("[warm] watch-later %d 条" % len(rows))
            if not rows:
                log("[warm] 为空：可能登录态失效（Chrome 9339 profile 里的 eporner 登录）")
        except Exception as e:
            log("[warm] failed:", e)

    threading.Thread(target=warm, daemon=True).start()
    stop_evt = threading.Event()
    threading.Thread(target=watchdog, args=(stop_evt,), daemon=True).start()

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    log("[http] listening")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_evt.set()
        BROWSER.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
