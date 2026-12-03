#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cinejoy gateway v2 (port 8083).

Strategy (verified 2026-11-30):
  * catalogue  : headless dump-dom on /movies, /series          (~10s, cached 10 min)
  * metadata   : TMDB API with the site's own api key           (~0.3s)
  * seasons    : TMDB /tv/{id} + /tv/{id}/season/{n}            (~0.3s, all seasons)
  * play url   : one headless Chrome + CDP capture per title    (~13-22s, cached forever)
  * streaming  : /hls proxy that adds Origin+Referer and rewrites every URI
"""

import json
import os
import re
import shutil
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
except Exception:  # pragma: no cover
    websocket = None

VER = "2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
SITE = "https://cinejoy.pk"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
TMDB = "https://api.themoviedb.org/3"
TMDB_KEY = ["8476a7ab80ad76f0936744df0430e67c"]

PLAY_PATH = os.path.join(HERE, "cinejoy_play.json")
PLAY = {}
PLAY_LOCK = threading.Lock()
PLAY_DIRTY = [False]

LIST_TTL = 600
LIST_CACHE = {}
LIST_LOCK = threading.Lock()

CAPTURE_TIMEOUT = 60
PREFETCH_ON_BOOT = [0]
CAPTURE_LOCK = threading.Lock()          # one capture at a time
CAPTURE_QUEUE = []
QUEUE_LOCK = threading.Lock()

CATS = [
    ("movie-popular", "电影·热门", "movie/popular"),
    ("movie-now", "电影·上映中", "movie/now_playing"),
    ("movie-top", "电影·高分", "movie/top_rated"),
    ("tv-popular", "剧集·热门", "tv/popular"),
    ("tv-onair", "剧集·在播", "tv/on_the_air"),
    ("tv-top", "剧集·高分", "tv/top_rated"),
]
CAT_PATH = {c[0]: c[2] for c in CATS}
CHUNK = 1 << 20


# ---------------------------------------------------------------- play cache
def load_play():
    try:
        with open(PLAY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            PLAY.update(data)
    except Exception:
        pass
    print("[play] loaded %d cached urls" % len(PLAY))


def save_play():
    with PLAY_LOCK:
        if not PLAY_DIRTY[0]:
            return
        tmp = PLAY_PATH + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(PLAY, f, ensure_ascii=False)
            os.replace(tmp, PLAY_PATH)
            PLAY_DIRTY[0] = False
        except Exception as e:
            print("[play] save failed: %s" % e)


def play_get(key):
    with PLAY_LOCK:
        rec = PLAY.get(key)
    return rec["m3u8"] if rec else None


def play_set(key, m3u8):
    with PLAY_LOCK:
        PLAY[key] = {"m3u8": m3u8, "ts": int(time.time())}
        PLAY_DIRTY[0] = True
    save_play()


# ---------------------------------------------------------------- http helper
def http_get(url, timeout=25, referer=None, origin=None, want_status=False):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "*/*")
    if referer:
        req.add_header("Referer", referer)
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return (r.status, body, dict(r.headers)) if want_status else body
    except Exception as e:
        if want_status:
            return (0, b"", {"error": str(e)})
        raise


def http_json(url, timeout=20):
    body = http_get(url, timeout=timeout)
    return json.loads(body.decode("utf-8", "ignore"))


# ---------------------------------------------------------------- chrome/cdp
def free_port(start=9500, end=9800):
    for p in range(start, end):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("no free port")


class Capture(object):
    """One headless Chrome kept alive; capture playlists through CDP events."""

    def __init__(self):
        self.proc = None
        self.ws = None
        self.port = None
        self.profile = None
        self.lock = threading.RLock()
        self.mid = 0

    # -- lifecycle
    def start(self):
        with self.lock:
            if self.ws is not None:
                return
            self.port = free_port()
            self.profile = tempfile.mkdtemp(prefix="cj_cap_")
            args = [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--mute-audio",
                "--disable-dev-shm-usage",
                "--disable-web-security",
                "--blink-settings=imagesEnabled=false",
                "--disable-session-crashed-bubble",
                "--hide-crash-restore-bubble",
                "--user-agent=" + UA,
                "--remote-debugging-port=%d" % self.port,
                "--user-data-dir=" + self.profile,
                "about:blank",
            ]
            self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            ws_url = None
            for _ in range(100):
                time.sleep(0.15)
                try:
                    with urllib.request.urlopen(
                            "http://127.0.0.1:%d/json/list" % self.port, timeout=2) as r:
                        tabs = json.load(r)
                    pages = [t for t in (tabs or [])
                             if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                    if pages:
                        ws_url = pages[0]["webSocketDebuggerUrl"]
                        break
                except Exception:
                    continue
            if not ws_url:
                raise RuntimeError("chrome cdp not ready")
            self.ws = websocket.create_connection(ws_url, timeout=8, suppress_origin=True)
            self.mid = 0
            self._send("Network.enable")
            self._send("Page.enable")
            print("[chrome] capture browser ready on %d" % self.port)

    def stop(self):
        with self.lock:
            try:
                if self.ws:
                    self.ws.close()
            except Exception:
                pass
            self.ws = None
            if self.proc:
                try:
                    subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                                   capture_output=True)
                except Exception:
                    pass
            self.proc = None
            if self.profile:
                shutil.rmtree(self.profile, ignore_errors=True)
                self.profile = None

    def alive(self):
        if self.ws is None or self.proc is None:
            return False
        return self.proc.poll() is None

    def kill_quiet(self):
        """抢占用：直接杀 Chrome，不取锁（抓取线程会自己收尾并释放槽位）。"""
        proc = self.proc
        if not proc:
            return
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True)
        except Exception:
            pass

    # -- cdp
    def _send(self, method, params=None):
        self.mid += 1
        self.ws.send(json.dumps({"id": self.mid, "method": method, "params": params or {}}))
        return self.mid

    def _wait(self, mid, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                self.ws.settimeout(1.0)
                raw = self.ws.recv()
            except Exception:
                continue
            if '"id"' not in raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("id") == mid:
                return msg
        return None

    # -- capture
    def _eval(self, expr, timeout=20):
        mid = self._send("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True,
        })
        msg = self._wait(mid, timeout=timeout) or {}
        res = (msg.get("result") or {}).get("result") or {}
        return res.get("value")

    def dom(self, url, max_wait=45, settle=0.6):
        """Navigate and return outerHTML as soon as the grid shows up."""
        with self.lock:
            if not self.alive():
                self.stop()
                self.start()
            t0 = time.time()
            mid = self._send("Page.navigate", {"url": url})
            self._wait(mid, timeout=20)
            deadline = t0 + max_wait
            last = ""
            while time.time() < deadline:
                time.sleep(settle)
                try:
                    n = self._eval(
                        "document.readyState==='complete' ? "
                        "document.querySelectorAll('a[href^=\"/movie/\"],a[href^=\"/series/\"]').length : -1",
                        timeout=8)
                except Exception:
                    n = -1
                if isinstance(n, int) and n > 0:
                    last = self._eval("document.documentElement.outerHTML", timeout=20) or ""
                    if len(last) > 5000:
                        print("[dom] %s %.1fs %d cards %d bytes" % (url, time.time() - t0, n, len(last)))
                        return last
            if not last:
                try:
                    last = self._eval("document.documentElement.outerHTML", timeout=15) or ""
                except Exception:
                    last = ""
            print("[dom] %s gave up after %.1fs (%d bytes)" % (url, time.time() - t0, len(last)))
            return last

    def capture(self, watch_url, timeout=CAPTURE_TIMEOUT, abort=None):
        t_start = time.time()
        with self.lock:
            if not self.alive():
                self.stop()
                self.start()
            left = max(5.0, timeout - (time.time() - t_start))
            mid = self._send("Page.navigate", {"url": watch_url})
            resp = self._wait(mid, timeout=min(20.0, left)) or {}
            loader = ((resp.get("result") or {}).get("loaderId")) or ""
            deadline = t_start + timeout
            best = None
            while time.time() < deadline:
                if abort and abort():
                    print("[cap] preempted")
                    return None
                try:
                    self.ws.settimeout(1.0)
                    raw = self.ws.recv()
                except Exception:
                    if abort and abort():
                        print("[cap] preempted")
                        return None
                    continue
                if '"method"' not in raw:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if msg.get("method") != "Network.requestWillBeSent":
                    continue
                p = msg.get("params") or {}
                if loader and p.get("loaderId") and p.get("loaderId") != loader:
                    continue
                u = (p.get("request") or {}).get("url") or ""
                if ".m3u8" not in u:
                    continue
                if "master.m3u8" in u:
                    return u
                if best is None and "/hls/" in u:
                    best = u
                if best and "playlist" not in u:
                    return best
            return best


CAP = Capture()
GEN = [0]
GEN_KEY = [""]
GEN_LOCK = threading.Lock()


def cleanup_orphan_browsers():
    """启动时清掉上一次残留的抓取浏览器（每个约 9-10 个进程，不清会越攒越多）。"""
    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
              "Where-Object { $_.CommandLine -like '*cj_cap_*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=30)
        print("[chrome] cleaned orphan capture browsers")
    except Exception as e:
        print("[chrome] cleanup skipped: %s" % e)
GEN_KEY = [""]
GEN_LOCK = threading.Lock()
FAIL = {}
FAIL_LOCK = threading.Lock()
FAIL_TTL = 120
TV_Q = [""]


def capture_play(key, watch_url, timeout=CAPTURE_TIMEOUT, force=False):
    """Capture (or reuse) the playlist for one title."""
    cached = play_get(key)
    if cached:
        return cached
    # 抓不到的片记住 10 分钟：否则播放器每重试一次就多烧 50s CPU（曾把整机拖死）
    with FAIL_LOCK:
        bad = FAIL.get(key)
    if (not force) and bad and time.time() - bad < FAIL_TTL:
        print("[cap] %s skip (failed %.0fs ago)" % (key, time.time() - bad))
        return None
    # 最新点击优先：正在抓别的片 → 抢占（杀掉那个 Chrome），只抓你现在点的这部
    with GEN_LOCK:
        GEN[0] += 1
        my_gen = GEN[0]
        prev_key = GEN_KEY[0]
        GEN_KEY[0] = key
    if not CAPTURE_LOCK.acquire(False):
        print("[cap] %s preempting %s" % (key, prev_key or "?"))
        CAP.kill_quiet()
        if not CAPTURE_LOCK.acquire(timeout=15):
            print("[cap] %s slot busy, skip" % key)
            return None
    with GEN_LOCK:
        stale = GEN[0] != my_gen
    if stale:
        CAPTURE_LOCK.release()
        print("[cap] %s superseded by a newer click, skip" % key)
        return None
    try:
        cached = play_get(key)
        if cached:
            return cached
        t0 = time.time()
        try:
            url = CAP.capture(watch_url, timeout=timeout,
                              abort=lambda: GEN[0] != my_gen)
        except Exception as e:
            print("[cap] %s failed: %s" % (key, e))
            url = None
        if url:
            play_set(key, url)
            print("[cap] %s %.1fs %s" % (key, time.time() - t0, url[:90]))
            if key.startswith("tv:"):
                try:
                    q = probe_quality(url)[2]
                    if q and q != TV_Q[0]:
                        TV_Q[0] = q
                        print("[q] tv top quality -> %sp" % q)
                except Exception as e:
                    print("[q] tv probe: %s" % e)
        elif GEN[0] != my_gen:
            print("[cap] %s preempted, not marking failed" % key)
        else:
            with FAIL_LOCK:
                FAIL[key] = time.time()
            print("[cap] %s %.1fs no m3u8 (muted 10min)" % (key, time.time() - t0))
        return url
    finally:
        CAPTURE_LOCK.release()


SLOW_JOBS = set()
SLOW_LOCK = threading.Lock()


def schedule_slow_retry(key, watch_url):
    """抓不到不一定没源：后台再用 120 秒抓一次，成了下次点播就秒开。"""
    with SLOW_LOCK:
        if key in SLOW_JOBS:
            return
        SLOW_JOBS.add(key)

    def run():
        try:
            print("[cap] %s slow retry (120s)" % key)
            url = capture_play(key, watch_url, timeout=120, force=True)
            print("[cap] %s slow retry -> %s" % (key, "ok" if url else "still nothing"))
        except Exception as e:
            print("[cap] %s slow retry failed: %s" % (key, e))
        finally:
            with SLOW_LOCK:
                SLOW_JOBS.discard(key)

    threading.Thread(target=run, daemon=True).start()


def prefetch(key, watch_url):
    def run():
        try:
            if not play_get(key):
                capture_play(key, watch_url)
        except Exception as e:
            print("[pre] %s %s" % (key, e))

    t = threading.Thread(target=run, daemon=True)
    t.start()


# ---------------------------------------------------------------- catalogue
CARD_RE = re.compile(
    r'<a[^>]+href="/(movie|series)/(\d+)-([^"#?]*)"[^>]*>(.*?)</a>', re.S)
IMG_RE = re.compile(r'<img[^>]+src="([^"]+)"', re.I)
ALT_RE = re.compile(r'alt="([^"]*)"', re.I)
YEAR_RE = re.compile(r'\b(19\d{2}|20\d{2})\b')


def dump_dom(path, budget=10000, timeout=40):
    """Headless dump-dom. NOTE: a dedicated --user-data-dir is mandatory -
    without it the new process just forwards to the already running Chrome
    and exits in 0.1s with empty output."""
    url = path if path.startswith("http") else SITE + path
    prof = tempfile.mkdtemp(prefix="cj_dom_")
    args = [
        CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--mute-audio",
        "--disable-dev-shm-usage", "--blink-settings=imagesEnabled=false",
        "--user-data-dir=" + prof,
        "--user-agent=" + UA,
        "--virtual-time-budget=%d" % budget,
        "--dump-dom", url,
    ]
    try:
        out = subprocess.run(args, capture_output=True, timeout=timeout).stdout
        return out.decode("utf-8", "ignore")
    except Exception as e:
        print("[dom] %s failed: %s" % (path, e))
        return ""
    finally:
        shutil.rmtree(prof, ignore_errors=True)


def parse_cards(dom):
    rows = []
    seen = set()
    for m in CARD_RE.finditer(dom or ""):
        kind, tid, slug, inner = m.group(1), m.group(2), m.group(3), m.group(4)
        if tid in seen:
            continue
        img = IMG_RE.search(inner)
        alt = ALT_RE.search(inner)
        name = (alt.group(1).strip() if alt else "") or slug.replace("-", " ").title()
        pic = img.group(1) if img else ""
        if pic.startswith("//"):
            pic = "https:" + pic
        year = YEAR_RE.search(slug)
        rows.append({
            "vod_id": ("m" if kind == "movie" else "t") + tid,
            "vod_name": name,
            "vod_pic": pic,
            "vod_year": year.group(1) if year else "",
            "vod_remarks": "电影" if kind == "movie" else "剧集",
        })
        seen.add(tid)
    return rows


LIST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cinejoy_list.json")
LIST_DISK = {}
LIST_DISK_LOCK = threading.Lock()
LIST_WARMING = set()


def load_lists():
    global LIST_DISK
    try:
        with open(LIST_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        with LIST_DISK_LOCK:
            LIST_DISK = {k: v for k, v in data.items() if isinstance(v, list) and v}
        print("[list] loaded %d cached pages" % len(LIST_DISK))
    except Exception:
        pass


def save_lists():
    try:
        with LIST_DISK_LOCK:
            data = dict(LIST_DISK)
        if not data:
            return
        tmp = LIST_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False)
        os.replace(tmp, LIST_PATH)
    except Exception as e:
        print("[list] save failed: %s" % e)


def listing(tid, pg, block=True):
    if tid in ("movie", "tv"):
        tid = "movie-popular" if tid == "movie" else "tv-popular"
    path = CAT_PATH.get(tid)
    if not path:
        tid, path = "movie-popular", CAT_PATH["movie-popular"]
    try:
        pg = int(pg or 1)
    except Exception:
        pg = 1
    ck = "list:%s:%s" % (tid, pg)
    now = time.time()
    with LIST_LOCK:
        hit = LIST_CACHE.get(ck)
    # 有缓存就立刻返回；过期了也在后台刷新（盒子端永不等待网络）
    if hit:
        if now - hit[0] >= LIST_TTL and ck not in LIST_WARMING:
            LIST_WARMING.add(ck)
            threading.Thread(target=warm_list, args=(tid, pg), daemon=True).start()
        return hit[1]
    with LIST_DISK_LOCK:
        disk = LIST_DISK.get(ck)
    if disk:
        if ck not in LIST_WARMING:
            LIST_WARMING.add(ck)
            threading.Thread(target=warm_list, args=(tid, pg), daemon=True).start()
        return disk
    # 完全没有缓存：分类来自 TMDB 接口（约 0.3–2s，不需要浏览器）
    try:
        rows = tmdb_rows(path, pg, tid.startswith("movie"))
    except Exception as e:
        print("[list] %s pg%s: %s" % (tid, pg, e))
        rows = []
    if rows:
        with LIST_LOCK:
            LIST_CACHE[ck] = (now, rows)
        with LIST_DISK_LOCK:
            LIST_DISK[ck] = rows
        save_lists()
    return rows


def tmdb_rows(path, pg, is_movie):
    d = tmdb(path, page=pg)
    rows = []
    for it in (d.get("results") or []):
        tid = it.get("id")
        if not tid:
            continue
        title = it.get("title") if is_movie else it.get("name")
        date = (it.get("release_date") if is_movie else it.get("first_air_date")) or ""
        vote = it.get("vote_average") or 0
        try:
            vote_txt = "%.1f" % float(vote)
        except Exception:
            vote_txt = str(vote)
        rows.append({
            "vod_id": ("m" if is_movie else "t") + str(tid),
            "vod_name": title or str(tid),
            "vod_pic": tmdb_poster(it.get("poster_path")),
            "vod_year": date[:4],
            "vod_remarks": vote_txt + (" · 电影" if is_movie else " · 剧集"),
            "vod_content": (it.get("overview") or "").strip(),
        })
    return rows


def warm_list(kind, pg):
    try:
        listing(kind, pg, block=True)
    except Exception as e:
        print("[warm] list %s/%s: %s" % (kind, pg, e))
    finally:
        LIST_WARMING.discard("list:%s:%s" % (kind, pg))


# ---------------------------------------------------------------- subtitles
SUBS = {}                 # (kind, tmdb) -> (ts, [items])
SUBS_LOCK = threading.Lock()
SUBS_TTL = 6 * 3600
SUBS_ON = [True]          # 是否在详情里给「带字幕」线路


def subs_for(kind, tmdb_id, season=None, episode=None):
    """List subtitle tracks for one title/episode (cached 6h)."""
    ck = (kind, str(tmdb_id), str(season or ""), str(episode or ""))
    with SUBS_LOCK:
        got = SUBS.get(ck)
    if got and time.time() - got[0] < SUBS_TTL:
        return got[1]
    url = "https://subs2.wing.st/subtitles?type=%s&tmdb=%s" % (kind, tmdb_id)
    if kind == "tv" and season and episode:
        url += "&season=%s&episode=%s" % (season, episode)
    items = []
    try:
        st, body, _h = http_get(url, timeout=20, referer=SITE + "/", origin=SITE,
                            want_status=True)
        if st == 200:
            items = json.loads(body.decode("utf-8", "ignore")).get("subtitles") or []
    except Exception as e:
        print("[sub] list %s/%s failed: %s" % (kind, tmdb_id, e))
    with SUBS_LOCK:
        SUBS[ck] = (time.time(), items)
    print("[sub] %s/%s s%s e%s -> %d tracks" % (kind, tmdb_id, season or "-", episode or "-", len(items)))
    return items


def pick_sub(items, lang="zh"):
    got = pick_subs(items, lang, limit=1)
    return got[0] if got else None


def pick_subs(items, lang="zh", limit=4, title=""):
    """所有匹配语种的字幕轨（去重 + 按与片名匹配度排序，最多 limit 条）。"""
    lang = (lang or "zh").lower()
    pool = [i for i in items if (i.get("language") or "").lower() == lang]
    if not pool and lang.startswith("zh"):
        pool = [i for i in items if "chinese" in (i.get("display") or "").lower()]
    tokens = [t for t in re.split(r"[^a-z0-9]+", (title or "").lower()) if len(t) >= 3][:3]

    def score(it):
        disp = (it.get("display") or "").lower()
        s = 0
        for t in tokens:
            if t in disp:
                s += 2
        if (it.get("source") or "").lower() == "opensubs":
            s += 1
        return s

    pool = sorted(pool, key=score, reverse=True)
    out, seen = [], set()
    for i in pool:
        k = ((i.get("display") or ""), (i.get("source") or ""))
        if k in seen:
            continue
        seen.add(k)
        out.append(i)
        if len(out) >= limit:
            break
    return out


def srt_to_vtt(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = ["WEBVTT", ""]
    for i, raw in enumerate(lines):
        s = raw.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if s.isdigit() and "-->" in nxt:      # 去掉 srt 的序号行
            continue
        if "-->" in s:
            out.append(s.replace(",", "."))
        else:
            out.append(raw)
    return "\n".join(out)


# ---------------------------------------------------------------- tmdb
def tmdb(path, **params):
    params["api_key"] = TMDB_KEY[0]
    params["language"] = "zh-CN"
    qs = urllib.parse.urlencode(params)
    return http_json("%s/%s?%s" % (TMDB, path, qs))


def tmdb_poster(p):
    return ("https://image.tmdb.org/t/p/w500" + p) if p else ""


def detail_movie(tid, host):
    d = tmdb("movie/%s" % tid)
    key = "movie:%s" % tid
    watch = "%s/watch/movie/%s" % (SITE, tid)
    cached = play_get(key)
    if not cached:
        prefetch(key, watch)
    plain = "正片$%s/play/%s.m3u8?k=%s" % (host, key.replace(":", "-"),
                                          urllib.parse.quote(key))
    from_line = "Cinejoy"
    play_url = plain
    try:
        w, h, label = probe_quality(cached) if cached else (0, 0, "")
        has_sub = False
        if SUBS_ON[0]:
            try:
                has_sub = bool(pick_sub(subs_for("movie", tid)))
            except Exception:
                has_sub = False
        if label:
            top_name = "4K" if int(label) >= 2000 else label + "P"
            if has_sub:
                from_line = "Cinejoy·%s+中文字幕$$$Cinejoy·自适应" % top_name
                play_url = ("原画(%s·中文字幕)$%s/play/%s.m3u8?k=%s&q=%s&subs=zh$$$自适应$%s/play/%s.m3u8?k=%s") % (
                    top_name, host, key.replace(":", "-"), urllib.parse.quote(key), label,
                    host, key.replace(":", "-"), urllib.parse.quote(key))
            else:
                from_line = "Cinejoy·%s$$$Cinejoy·自适应" % top_name
                play_url = ("原画(%s)$%s/play/%s.m3u8?k=%s&q=%s$$$自适应$%s/play/%s.m3u8?k=%s") % (
                    top_name, host, key.replace(":", "-"), urllib.parse.quote(key), label,
                    host, key.replace(":", "-"), urllib.parse.quote(key))
        elif has_sub:
            from_line = "Cinejoy·中文字幕$$$Cinejoy"
            play_url = ("正片(字幕)$%s/play/%s.m3u8?k=%s&subs=zh$$$正片$%s/play/%s.m3u8?k=%s") % (
                host, key.replace(":", "-"), urllib.parse.quote(key),
                host, key.replace(":", "-"), urllib.parse.quote(key))
    except Exception as e:
        print("[sub] detail_movie %s: %s" % (tid, e))
    return {
        "vod_id": "m" + tid,
        "vod_name": d.get("title") or d.get("original_title") or tid,
        "vod_pic": tmdb_poster(d.get("poster_path")),
        "vod_year": (d.get("release_date") or "")[:4],
        "vod_area": ",".join([c.get("name", "") for c in (d.get("production_countries") or [])][:2]),
        "vod_remarks": "电影 · %s" % ("已就绪" if cached else "首次播放需准备约 20 秒"),
        "vod_content": (d.get("overview") or "").strip(),
        "vod_play_from": from_line,
        "vod_play_url": play_url,
    }


def detail_tv(tid, host):
    d = tmdb("tv/%s" % tid)
    seasons = [s for s in (d.get("seasons") or [])
               if (s.get("season_number") or 0) > 0 and (s.get("episode_count") or 0) > 0]
    parts = []
    parts_auto = []
    if not TV_Q[0]:
        try:
            for ck in list(PLAY.keys()):
                if ck.startswith("tv:%s:" % tid):
                    rec = PLAY.get(ck) or {}
                    q = probe_quality(rec.get("m3u8") or "")[2]
                    if q:
                        TV_Q[0] = q
                        print("[q] tv top quality from cache -> %sp" % q)
                    break
        except Exception as e:
            print("[q] tv cache probe: %s" % e)
    sub_flag = ""
    try:
        if seasons:
            first = seasons[0]["season_number"]
            if pick_subs(subs_for("tv", tid, first, 1), "zh", limit=1):
                sub_flag = "&subs=zh"
    except Exception as e:
        print("[sub] tv %s probe: %s" % (tid, e))
    for s in seasons:
        n = s["season_number"]
        cnt = int(s["episode_count"])
        try:
            eps = tmdb("tv/%s/season/%s" % (tid, n)).get("episodes") or []
        except Exception:
            eps = []
        names = {int(e.get("episode_number") or 0): (e.get("name") or "") for e in eps}
        for e in range(1, cnt + 1):
            key = "tv:%s:%d:%d" % (tid, n, e)
            label = "S%02dE%02d" % (n, e)
            if names.get(e):
                label += " " + names[e][:24]
            slug = key.replace(":", "-")
            qk = urllib.parse.quote(key)
            parts.append("%s$%s/play/%s.m3u8?k=%s&q=%s%s" % (label, host, slug, qk, TV_Q[0] or "0", sub_flag))
            parts_auto.append("%s$%s/play/%s.m3u8?k=%s%s" % (label, host, slug, qk, sub_flag))
    if seasons:
        prefetch("tv:%s:%d:1" % (tid, seasons[0]["season_number"]),
                 "%s/watch/tv/%s/%d/1" % (SITE, tid, seasons[0]["season_number"]))
    total_eps = sum(int(s["episode_count"]) for s in seasons)
    play_from = "Cinejoy"
    play_url = "#".join(parts_auto) if parts_auto else ""
    if TV_Q[0]:
        play_from = "Cinejoy·最高画质$$$Cinejoy·自适应"
        play_url = "#".join(parts) + "$$$" + "#".join(parts_auto)
    return {
        "vod_id": "t" + tid,
        "vod_name": d.get("name") or d.get("original_name") or tid,
        "vod_pic": tmdb_poster(d.get("poster_path")),
        "vod_year": (d.get("first_air_date") or "")[:4],
        "vod_area": ",".join(d.get("origin_country") or []),
        "vod_remarks": "剧集 · %d 季 %d 集" % (len(seasons), total_eps),
        "vod_content": (d.get("overview") or "").strip(),
        "vod_play_from": play_from,
        "vod_play_url": play_url or "暂无$%s/play/tv-%s-1-1.m3u8?k=%s" % (
            host, tid, urllib.parse.quote("tv:%s:1:1" % tid)),
    }


# ---------------------------------------------------------------- hls proxy
def rewrite_playlist(body, base_url, host):
    out = []
    for line in body.splitlines():
        s = line.strip()
        if not s:
            out.append(line)
            continue
        if s.startswith("#"):
            if 'URI="' in s:
                def repl(m):
                    return 'URI="%s/hls?u=%s"' % (
                        host, urllib.parse.quote(urllib.parse.urljoin(base_url, m.group(1)),
                                                 safe=""))
                s = re.sub(r'URI="([^"]+)"', repl, s)
            out.append(s)
            continue
        out.append("%s/hls?u=%s" % (host, urllib.parse.quote(
            urllib.parse.urljoin(base_url, s), safe="")))
    return ("\n".join(out) + "\n").encode("utf-8")


def looks_like_playlist(body, url, ctype):
    if "mpegurl" in (ctype or ""):
        return True
    if url.split("?")[0].lower().endswith(".m3u8"):
        return True
    return body[:64].lstrip().startswith(b"#EXTM3U")


def filter_quality(text, want):
    """want=2160/4k 时保留分辨率最大的那条；否则按高度精确匹配。"""
    want = (want or "").lower().replace("p", "").strip()
    rows = []           # (w, h, uri)
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith("#EXT-X-STREAM-INF"):
            m = re.search(r"RESOLUTION=(\d+)x(\d+)", ln)
            uri = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if m:
                rows.append((int(m.group(1)), int(m.group(2)), uri))
    if not rows:
        return text
    if want in ("2160", "4k", "uhd") or (want.isdigit() and int(want) >= 2000):
        target = max(rows, key=lambda r: r[0])[2]
    else:
        labelled = [r for r in rows if ("%sp" % want) in r[2]]
        if labelled:
            target = labelled[0][2]
        else:
            exact = [r for r in rows if str(r[1]) == want or str(r[0]) == want]
            target = (exact[0][2] if exact else max(rows, key=lambda r: r[0])[2])
    out = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#EXT-X-STREAM-INF"):
            m = re.search(r"RESOLUTION=(\d+)x(\d+)", s)
            uri = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if m and uri == target:
                out.append(s)
                out.append(uri)
            continue
        if s.startswith(("#EXTM3U", "#EXT-X-VERSION", "#EXT-X-INDEPENDENT", "#EXT-X-MEDIA")):
            out.append(s)
    return "\n".join(x for x in out if x) + "\n"


QCACHE = {}
QCACHE_LOCK = threading.Lock()


def probe_quality(m3u8):
    """返回 (最大宽, 最大高, 清晰度标签如 '2160'/'1080')；拿不到返回 (0,0,'')。"""
    if not m3u8:
        return (0, 0, "")
    with QCACHE_LOCK:
        got = QCACHE.get(m3u8)
    if got is not None:
        return got
    res = (0, 0, "")
    try:
        st, body, _h = http_get(m3u8, timeout=15, referer=SITE + "/", origin=SITE,
                                want_status=True)
        if st == 200:
            text = body.decode("utf-8", "ignore")
            lines = text.splitlines()
            best = (0, 0, "")
            for i, ln in enumerate(lines):
                if not ln.strip().startswith("#EXT-X-STREAM-INF"):
                    continue
                m = re.search(r"RESOLUTION=(\d+)x(\d+)", ln)
                if not m:
                    continue
                uri = lines[i + 1].strip() if i + 1 < len(lines) else ""
                lm = re.search(r"(\d{3,4})p", uri)
                label = lm.group(1) if lm else ""
                cand = (int(m.group(1)), int(m.group(2)), label)
                if cand[0] > best[0]:
                    best = cand
            res = best
    except Exception as e:
        print("[q] probe %s: %s" % (m3u8[:60], e))
    with QCACHE_LOCK:
        QCACHE[m3u8] = res
    return res


def max_quality(m3u8):
    return probe_quality(m3u8)[2]


# ---------------------------------------------------------------- http server
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "cinejoy-gw/" + VER

    def log_message(self, fmt, *args):
        sys.stdout.write("[gw] %s %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()

    # -- helpers
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def host(self):
        h = self.headers.get("Host") or "127.0.0.1"
        return "http://" + h

    # -- routes
    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            print("[err] %s" % e)
            try:
                self._json({"code": 0, "msg": "error: %s" % e}, 500)
            except Exception:
                pass

    def do_HEAD(self):
        self.do_GET()

    def route(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path

        if p == "/":
            return self._json({"ok": True, "site": "cinejoy-gateway", "ver": VER,
                               "play_cached": len(PLAY)})
        if p == "/hls":
            return self.hls(q.get("u", [""])[0])
        if p.startswith("/play"):
            return self.play(q)
        if p == "/sub":
            return self.sub(q)
        if p == "/subs.m3u8":
            return self.subs_playlist(q)
        if p.startswith("/api.php/provide/vod"):
            return self.api(q)
        if p == "/debug":
            return self._json({"play": PLAY, "lists": list(LIST_CACHE.keys())})
        return self._json({"code": 0, "msg": "not found"}, 404)

    def api(self, q):
        ac = (q.get("ac", [""])[0] or "").lower()
        host = self.host()
        if ac == "list":
            # 首屏绝不能阻塞（盒子等 ~10s 就 ANR/崩溃）：先给缓存，没有就后台抓
            return self._json(self.pack(listing("movie-popular", 1, block=False)[:20],
                                        with_class=True))

        if ac in ("flitter", "filter", "filters"):
            return self._json({"class": self.class_list(), "filters": {}})

        if ac == "detail":
            ids = q.get("ids", [""])[0]
            if ids:
                items = []
                for vid in [x for x in ids.split(",") if x]:
                    items.append(self.detail(vid, host))
                return self._json(self.pack(items))
            t = q.get("t", ["movie"])[0]
            pg = q.get("pg", ["1"])[0]
            return self._json(self.pack(listing(t, pg, block=False), with_class=True))

        wd = q.get("wd", [""])[0]
        if wd:
            return self._json(self.pack([], with_class=True))
        return self._json(self.pack(listing("movie-popular", 1, block=False), with_class=True))

    def class_list(self):
        return [{"type_id": tid, "type_name": name} for tid, name, _ in CATS]

    def detail(self, vid, host):
        try:
            if vid.startswith("m"):
                return detail_movie(vid[1:], host)
            if vid.startswith("t"):
                return detail_tv(vid[1:], host)
        except Exception as e:
            print("[detail] %s %s" % (vid, e))
            return {"vod_id": vid, "vod_name": "错误", "vod_pic": "",
                    "vod_content": "取数据失败：%s" % e,
                    "vod_play_from": "Cinejoy", "vod_play_url": ""}
        return {"vod_id": vid, "vod_name": "未知", "vod_pic": "", "vod_play_from": "",
                "vod_play_url": ""}

    def pack(self, items, with_class=False):
        body = {"code": 1, "msg": "数据列表", "page": 1, "pagecount": 999,
                "limit": 20, "total": len(items), "list": items}
        if with_class:
            body["class"] = self.class_list()
            body["filters"] = {}
        return body

    def play(self, q):
        key = urllib.parse.unquote((q.get("k", [""])[0]) or "")
        subs = (q.get("subs", [""])[0] or "").strip().lower()
        if q.get("retry"):
            with FAIL_LOCK:
                FAIL.pop(key, None)
            print("[cap] %s manual retry" % key)
        if not key:
            return self._send(404, "missing k", "text/plain; charset=utf-8")
        if key.startswith("movie:"):
            tid = key.split(":")[1]
            watch = "%s/watch/movie/%s" % (SITE, tid)
        elif key.startswith("tv:"):
            _, tid, s, e = (key.split(":") + ["1", "1"])[:4]
            watch = "%s/watch/tv/%s/%s/%s" % (SITE, tid, s, e)
        else:
            return self._send(400, "bad k", "text/plain; charset=utf-8")

        m3u8 = play_get(key) or capture_play(key, watch)
        if not m3u8:
            schedule_slow_retry(key, watch)
            return self._send(502, "capture failed, retry in a few seconds",
                              "text/plain; charset=utf-8")
        st, body, hdr = http_get(m3u8, referer=SITE + "/", origin=SITE, want_status=True)
        if st != 200:
            with PLAY_LOCK:
                PLAY.pop(key, None)
                PLAY_DIRTY[0] = True
            save_play()
            return self._send(502, "playlist expired, retry", "text/plain; charset=utf-8")
        out = rewrite_playlist(body.decode("utf-8", "ignore"), m3u8, self.host())
        if subs:
            out = self.inject_subs(out.decode("utf-8", "ignore"), key, subs,
                                   self.host()).encode("utf-8")
        q_ = (q.get("q", [""])[0] or "").strip()
        if q_:
            out = filter_quality(out.decode("utf-8", "ignore"), q_).encode("utf-8")
        self._send(200, out, "application/vnd.apple.mpegurl")

    def inject_subs(self, text, key, lang, host):
        """挂多条 HLS 字幕轨（播放器的「字幕/Text」里可选不同来源，时间轴不对可换一条）。"""
        parts = key.split(":")
        kind = "movie" if key.startswith("movie:") else "tv"
        tid = parts[1] if len(parts) > 1 else ""
        season = parts[2] if len(parts) > 2 else None
        episode = parts[3] if len(parts) > 3 else None
        title = ""
        rec = PLAY.get(key) if isinstance(PLAY, dict) else None
        if isinstance(rec, dict):
            title = rec.get("title") or ""
        tracks = pick_subs(subs_for(kind, tid, season, episode), lang, limit=4, title=title)
        if not tracks:
            return text
        base = {"zh": "中文", "en": "English"}.get(lang, lang)
        media_lines = []
        for idx, item in enumerate(tracks, 1):
            name = base if len(tracks) == 1 else "%s%d" % (base, idx)
            sub_uri = "%s/subs.m3u8?k=%s&lang=%s&i=%d" % (
                host, urllib.parse.quote(key, safe=""), urllib.parse.quote(lang), idx - 1)
            default = "YES" if idx == 1 else "NO"
            media_lines.append(
                ('#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="%s",LANGUAGE="%s",'
                 'DEFAULT=%s,AUTOSELECT=YES,FORCED=NO,URI="%s"') % (name, lang, default, sub_uri))
        lines, inserted = [], False
        for ln in text.splitlines():
            s = ln.strip()
            if s.startswith("#EXT-X-STREAM-INF") and "SUBTITLES=" not in s:
                ln = s + ',SUBTITLES="subs"'
                s = ln
            lines.append(ln)
            if not inserted and s.startswith("#EXTM3U"):
                lines.extend(media_lines)
                inserted = True
        print("[sub] %s -> %d subtitle track(s)" % (key, len(tracks)))
        return "\n".join(lines) + "\n"

    def sub(self, q):
        key = urllib.parse.unquote((q.get("k", [""])[0]) or "")
        lang = (q.get("lang", ["zh"])[0] or "zh").lower()
        try:
            idx = int((q.get("i", ["0"])[0]) or 0)
        except Exception:
            idx = 0
        parts = key.split(":")
        if key.startswith("movie:"):
            kind, tid, season, episode = "movie", parts[1], None, None
        elif key.startswith("tv:"):
            kind, tid = "tv", parts[1]
            season = parts[2] if len(parts) > 2 else None
            episode = parts[3] if len(parts) > 3 else None
        else:
            return self._send(400, "bad k", "text/plain; charset=utf-8")
        tracks = pick_subs(subs_for(kind, tid, season, episode), lang, limit=4)
        if not tracks:
            return self._send(404, "no subtitle", "text/plain; charset=utf-8")
        item = tracks[min(idx, len(tracks) - 1)]
        try:
            st, body, _h = http_get(item["url"], timeout=30, referer=SITE + "/",
                                origin=SITE, want_status=True)
            if st != 200:
                return self._send(502, "sub fetch %s" % st, "text/plain; charset=utf-8")
            vtt = srt_to_vtt(body.decode("utf-8-sig", "ignore"))
        except Exception as e:
            return self._send(502, "sub error %s" % e, "text/plain; charset=utf-8")
        if len(vtt.strip().splitlines()) < 3:
            return self._send(502, "sub empty", "text/plain; charset=utf-8")
        print("[sub] %s %s#%d %.0f B (%s)" % (key, lang, idx, len(vtt), (item.get("display") or "")[:40]))
        self._send(200, vtt, "text/vtt; charset=utf-8")

    def subs_playlist(self, q):
        key = urllib.parse.unquote((q.get("k", [""])[0]) or "")
        lang = (q.get("lang", ["zh"])[0] or "zh").lower()
        idx = (q.get("i", ["0"])[0] or "0")
        url = "%s/sub?k=%s&lang=%s&i=%s" % (self.host(),
                                            urllib.parse.quote(key, safe=""),
                                            urllib.parse.quote(lang), idx)
        body = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:7200\n"
                "#EXT-X-MEDIA-SEQUENCE:0\n#EXT-X-PLAYLIST-TYPE:VOD\n"
                "#EXTINF:7200.0,\n%s\n#EXT-X-ENDLIST\n") % url
        self._send(200, body, "application/vnd.apple.mpegurl")

    def hls(self, url):
        url = urllib.parse.unquote(url or "")
        if not url.startswith("http"):
            return self._send(400, "bad u", "text/plain; charset=utf-8")
        st, body, hdr = http_get(url, timeout=60, referer=SITE + "/", origin=SITE,
                                 want_status=True)
        if st != 200:
            return self._send(st or 502, "upstream %s" % st, "text/plain; charset=utf-8")
        ctype = (hdr.get("Content-Type") or "").lower()
        if looks_like_playlist(body, url, ctype):
            out = rewrite_playlist(body.decode("utf-8", "ignore"), url, self.host())
            return self._send(200, out, "application/vnd.apple.mpegurl")
        if ctype.startswith("image/") or not ctype:
            ctype = "video/mp4"
        self._send(200, body, ctype, {"Accept-Ranges": "bytes"})


def idle_watch(stop_evt):
    while not stop_evt.wait(300):
        if CAP.ws is not None and not CAP.alive():
            print("[chrome] dead -> restart")
            try:
                CAP.stop()
                CAP.start()
            except Exception as e:
                print("[chrome] restart failed: %s" % e)


class Tee(object):
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8", buffering=1)
        self.out = sys.__stdout__

    def write(self, s):
        try:
            self.f.write(s)
        except Exception:
            pass
        try:
            self.out.write(s)
        except Exception:
            pass

    def flush(self):
        for x in (self.f, self.out):
            try:
                x.flush()
            except Exception:
                pass


def main():
    port = 8083
    log_path = ""
    for i, a in enumerate(sys.argv):
        if a == "--port" and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])
        if a == "--log" and i + 1 < len(sys.argv):
            log_path = sys.argv[i + 1]
    if log_path:
        sys.stdout = sys.stderr = Tee(log_path)
    try:
        if socket.create_connection(("127.0.0.1", port), timeout=1):
            print("[http] port %d already in use, another gateway is running" % port)
            return 100
    except Exception:
        pass
    print("cinejoy-gateway %s starting on 0.0.0.0:%d" % (VER, port))
    load_play()
    load_lists()
    stop_evt = threading.Event()
    threading.Thread(target=idle_watch, args=(stop_evt,), daemon=True).start()
    # 先开 HTTP：盒子连不上会让播放器直接把源判死 / 崩溃
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("[http] listening")

    def _boot():
        # 首屏分类走 TMDB（0.3s），先把缓存灌好
        for tid, _name, _p in CATS:
            try:
                rows = listing(tid, 1, block=True)
                print("[warm] %s %d rows" % (tid, len(rows)))
            except Exception as e:
                print("[warm] %s: %s" % (tid, e))
        # Chrome 只为「点播放后抓地址」而存在，后台慢慢起，别拖慢 HTTP
        cleanup_orphan_browsers()
        try:
            CAP.start()
        except Exception as e:
            print("[chrome] initial start failed: %s" % e)
        # 默认不在启动时预抓（抓一条要 20–50s，会把机器和盒子请求一起拖慢）
        if not PREFETCH_ON_BOOT[0]:
            return
        try:
            rows = listing("movie-popular", 1, block=True)[:5]
        except Exception:
            rows = []
        for r in rows:
            vid = r.get("vod_id") or ""
            if vid.startswith("m"):
                key = "movie:" + vid[1:]
                if not play_get(key):
                    prefetch(key, "%s/watch/movie/%s" % (SITE, vid[1:]))
                    time.sleep(1)

    threading.Thread(target=_boot, daemon=True).start()
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        save_play()
        save_lists()
        CAP.stop()


if __name__ == "__main__":
    main()
