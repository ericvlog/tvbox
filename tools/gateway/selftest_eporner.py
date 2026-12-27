# -*- coding: utf-8 -*-
"""Eporner 网关门面（type 1 / MacCMS JSON，登录态）端到端自检。

用法: python selftest_eporner.py [http://127.0.0.1:8088]
按 FongMi SiteApi 对 type 1 站点的真实请求顺序敲一遍：
  首页(无参) -> 稍后观看 / 收藏视频 -> 收藏播放列表(文件夹) -> 进播放列表翻页
  -> 搜索 -> 详情(多清晰度) -> /play Range 206 -> 封面 /img
"""
import json
import sys
import time
import urllib.parse

import requests
import urllib3

urllib3.disable_warnings()
sys.stdout.reconfigure(encoding="utf-8")
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8088").rstrip("/")
API = BASE + "/api.php/provide/vod/"
S = requests.Session()
S.headers.update({"User-Agent": "okhttp/3.15"})
try:
    VER = S.get(BASE + "/", timeout=10).json().get("ver", "")
except Exception:
    VER = ""

fails = []


def check(name, cond, detail=""):
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (" — " + detail if detail else ""))
    if not cond:
        fails.append(name)


def get_json(params=None):
    t0 = time.time()
    r = S.get(API, params=params or {}, timeout=120)
    dt = time.time() - t0
    r.raise_for_status()
    return r.json(), dt


print("== 0. 健康检查")
print("  ver:", VER)
check("GET / 返回 eporner-gateway", S.get(BASE + "/", timeout=10).json().get("site") == "eporner-gateway")

print("== 1. 首页 (无参) -> 稍后观看")
home, dt = get_json()
classes = home.get("class") or []
ids = [c.get("type_id") for c in classes]
print("  classes=%d list=%d dt=%.2fs" % (len(classes), len(home.get("list") or []), dt))
print("  class:", " | ".join("%s%s" % (c["type_name"], "(F)" if c.get("type_flag") == "1" else "") for c in classes))
check("class 三项且 type_id 唯一", len(classes) == 3 and len(set(ids)) == 3 and all(isinstance(i, str) and i for i in ids))
check("class type_name 非空", all(c.get("type_name") for c in classes))
check("只有 favourite-playlists 是文件夹 (type_flag=1)",
      [c["type_id"] for c in classes if c.get("type_flag") == "1"] == ["favourite-playlists"])
lst = home.get("list") or []
check("首页 list 非空", len(lst) >= 10, "%d 条" % len(lst))
check("list 项字段完整 (vod_id/vod_name/vod_pic/vod_remarks)", all(x.get("vod_id") and x.get("vod_name") and x.get("vod_pic") and x.get("vod_remarks") for x in lst))
check("vod_id 是绝对视频 URL", all(x["vod_id"].startswith("http") for x in lst))
check("vod_pic 指向本网关 /img", all(x["vod_pic"].startswith(BASE + "/img") for x in lst))
first = lst[0]
print("  first:", first["vod_name"][:50], "|", first["vod_remarks"])
print("  pic:", first["vod_pic"][:100])

print("== 2. 分类翻页 watch-later p2 / favourite-videos")
p2, dt = get_json({"ac": "list", "t": "watch-later", "pg": "2"})
ids2 = {x["vod_id"] for x in p2.get("list") or []}
check("watch-later p2 有内容且与 p1 不重复", len(ids2) >= 10 and not (ids2 & {x["vod_id"] for x in lst}),
      "%.2fs %d 条 pagecount=%s" % (dt, len(ids2), p2.get("pagecount")))
fav, dt = get_json({"ac": "list", "t": "favourite-videos", "pg": "1"})
rows = fav.get("list") or []
check("favourite-videos 出视频", len(rows) >= 1 and all(x["vod_id"].startswith("http") for x in rows),
      "%.2fs %d 条" % (dt, len(rows)))
if rows:
    print("  fav[0]:", rows[0]["vod_name"][:50], "|", rows[0]["vod_remarks"])

print("== 3. 收藏播放列表（文件夹）")
pl, dt = get_json({"ac": "list", "t": "favourite-playlists", "pg": "1"})
folders = pl.get("list") or []
check("favourite-playlists 出文件夹", len(folders) >= 1 and all(x.get("vod_tag") == "folder" and x["vod_id"].startswith("pl:/") for x in folders),
      "%.2fs %d 个" % (dt, len(folders)))
for f in folders[:3]:
    print("   ", f["vod_id"][:70], "|", f["vod_name"][:30], "|", f["vod_remarks"])
if folders:
    fid = folders[0]["vod_id"]
    sub1, dt1 = get_json({"ac": "detail", "t": fid, "pg": "1"})
    sub2, dt2 = get_json({"ac": "detail", "t": fid, "pg": "2"})
    r1 = [x for x in (sub1.get("list") or []) if x["vod_id"].startswith("http")]
    r2 = [x for x in (sub2.get("list") or []) if x["vod_id"].startswith("http")]
    check("进播放列表 %s 出视频" % folders[0]["vod_name"][:24], len(r1) >= 10, "%.2fs %d 条" % (dt1, len(r1)))
    check("播放列表 p2 与 p1 不重复", len(r2) >= 10 and not ({x["vod_id"] for x in r2} & {x["vod_id"] for x in r1}),
          "%.2fs %d 条" % (dt2, len(r2)))
    if r1:
        print("  pl[0]:", r1[0]["vod_name"][:50], "|", r1[0]["vod_remarks"])

print("== 4. 搜索")
for wd in ("lesbian",):
    j, dt = get_json({"ac": "videolist", "wd": wd, "pg": "1"})
    rows = j.get("list") or []
    check("搜索 %s 出视频" % wd, len(rows) >= 10 and all(x["vod_id"].startswith("http") for x in rows),
          "%.2fs %d 条 total=%s" % (dt, len(rows), j.get("total")))
    if rows:
        print("  top:", rows[0]["vod_name"][:50])

print("== 5. 详情（多清晰度）")
vid = first["vod_id"]
d, dt = get_json({"ac": "detail", "ids": vid})
rows = d.get("list") or []
check("detail 出 1 条", len(rows) == 1, "%.2fs" % dt)
if rows:
    row = rows[0]
    froms = (row.get("vod_play_from") or "").split("$$$")
    urls = (row.get("vod_play_url") or "").split("$$$")
    print("  name:", row["vod_name"][:60])
    print("  remarks:", row.get("vod_remarks"), "| duration:", row.get("vod_duration"))
    print("  from:", froms)
    print("  content:", row.get("vod_content", "")[:120])
    check("vod_play_from 多档清晰度", len(froms) >= 2 and all(x.startswith("Eporner-") for x in froms), str(froms))
    check("vod_play_url 档数一致且指向本网关 /play", len(urls) == len(froms) and all("$" + BASE + "/play/" in u for u in urls))
    check("vod_content 带网关版本号", ("[Eporner网关 %s]" % VER) in (row.get("vod_content") or ""))

    print("== 6. 播放代理 Range 206")
    play = urls[0].split("$", 1)[1]
    t0 = time.time()
    r = S.get(play, headers={"Range": "bytes=0-1023"}, timeout=60, stream=True)
    data = r.raw.read(1024)
    r.close()
    dt = time.time() - t0
    cr = r.headers.get("Content-Range", "")
    ct = r.headers.get("Content-Type", "")
    check("Range 0-1023 -> 206 且 1024 字节", r.status_code == 206 and len(data) == 1024,
          "status=%s len=%d %.2fs ctype=%s range=%s" % (r.status_code, len(data), dt, ct, cr))
    check("Content-Range 格式 bytes 0-1023/N", cr.startswith("bytes 0-1023/") and len(cr.split("/")[-1]) > 0, cr)
    check("Content-Type video/mp4", "video/mp4" in ct, ct)

    print("== 7. 封面 /img")
    img = row["vod_pic"]
    r = S.get(img, timeout=30)
    check("/img 200 且非空", r.status_code == 200 and len(r.content) > 1000,
          "status=%s len=%d ctype=%s" % (r.status_code, len(r.content), r.headers.get("Content-Type")))
else:
    fails.append("detail 无行，后续跳过")

print()
if fails:
    print("FAILED (%d): %s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("ALL PASS")
