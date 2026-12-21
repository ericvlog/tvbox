# -*- coding: utf-8 -*-
"""xHamster 网关门面（type 1 / MacCMS JSON）端到端自检。
用法: python selftest_xhamster.py [http://127.0.0.1:8087]
按 FongMi SiteApi 对 type 1 站点的真实请求顺序敲一遍：
  首页(无参) -> 分类翻页 -> 文件夹下拉(channels/pornstars/类别组) -> 子分类翻页
  -> 搜索 -> 详情 -> master m3u8 -> variant -> 分片 Range -> 封面 /img
"""
import json
import sys
import time
import urllib.parse

import requests
import urllib3

urllib3.disable_warnings()
sys.stdout.reconfigure(encoding="utf-8")
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8087").rstrip("/")
API = BASE + "/api.php/provide/vod/"
S = requests.Session()
S.headers.update({"User-Agent": "okhttp/3.15"})

fails = []


def check(name, cond, detail=""):
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (" — " + detail if detail else ""))
    if not cond:
        fails.append(name)


def get_json(params=None):
    t0 = time.time()
    r = S.get(API, params=params or {}, timeout=60)
    dt = time.time() - t0
    r.raise_for_status()
    return r.json(), dt


print("== 1. 首页 (无参)")
home, dt = get_json()
classes = home.get("class") or []
ids = [c.get("type_id") for c in classes]
print("  classes=%d list=%d dt=%.2fs" % (len(classes), len(home.get("list") or []), dt))
print("  class:", " | ".join("%s%s" % (c["type_name"], "(F)" if c.get("type_flag") == "1" else "") for c in classes))
check("class 数量 >= 5", len(classes) >= 5)
check("class type_id 唯一且为字符串", len(set(ids)) == len(ids) and all(isinstance(i, str) and i for i in ids))
check("class type_name 非空", all(c.get("type_name") for c in classes))
lst = home.get("list") or []
check("首页 list 非空", len(lst) >= 20, "%d 条" % len(lst))
check("list 项字段完整 (vod_id/vod_name/vod_pic/vod_remarks)", all(x.get("vod_id") and x.get("vod_name") and x.get("vod_pic") and x.get("vod_remarks") for x in lst))
check("filters 为 dict", isinstance(home.get("filters"), dict))
first = lst[0]
print("  first:", first["vod_id"][-40:], "|", first["vod_name"][:40], "|", first["vod_remarks"])
print("  pic:", first["vod_pic"][:80])

print("== 2. 分类翻页 newest p2 / best / 4k / chinese")
p2, dt = get_json({"ac": "detail", "t": "newest", "pg": "2"})
ids2 = {x["vod_id"] for x in p2.get("list") or []}
check("newest p2 有内容且与 p1 不同", len(ids2) >= 20 and not (ids2 & {x["vod_id"] for x in lst}), "%.2fs %d 条 pagecount=%s" % (dt, len(ids2), p2.get("pagecount")))
for tid in ("best", "4k", "chinese"):
    j, dt = get_json({"ac": "detail", "t": tid, "pg": "1"})
    check("分类 %s" % tid, len(j.get("list") or []) >= 10 and all("vod_pic" in x and x["vod_id"].startswith("http") for x in j["list"]),
          "%.2fs %d 条 pagecount=%s" % (dt, len(j.get("list") or []), j.get("pagecount")))

print("== 3. 文件夹: channels")
j, dt = get_json({"ac": "detail", "t": "channels", "pg": "1"})
rows = j.get("list") or []
check("channels 文件夹列表", len(rows) >= 10 and all(x.get("vod_tag") == "folder" and x.get("vod_id", "").startswith("ch:") for x in rows), "%.2fs %d 个" % (dt, len(rows)))
print("   e.g.", rows[0]["vod_id"], rows[0]["vod_name"], rows[0]["vod_remarks"])
sub, dt = get_json({"ac": "detail", "t": rows[0]["vod_id"], "pg": "1"})
check("进频道 %s 出视频" % rows[0]["vod_id"], len(sub.get("list") or []) >= 10 and sub["list"][0]["vod_id"].startswith("http"), "%.2fs %d 条" % (dt, len(sub.get("list") or [])))

print("== 4. 文件夹: pornstars")
j, dt = get_json({"ac": "detail", "t": "pornstars", "pg": "1"})
rows = j.get("list") or []
check("pornstars 文件夹列表", len(rows) >= 10 and all(x.get("vod_tag") == "folder" and x.get("vod_id", "").startswith("ps:") for x in rows), "%.2fs %d 个" % (dt, len(rows)))
sub, dt = get_json({"ac": "detail", "t": rows[0]["vod_id"], "pg": "1"})
check("进明星 %s 出视频" % rows[0]["vod_id"], len(sub.get("list") or []) >= 5 and sub["list"][0]["vod_id"].startswith("http"), "%.2fs %d 条" % (dt, len(sub.get("list") or [])))

print("== 5. 文件夹: 类别组")
groups = [c for c in classes if c["type_id"].startswith("cg:")]
print("  groups:", len(groups))
for g in groups[:3]:
    j, dt = get_json({"ac": "detail", "t": g["type_id"], "pg": "1"})
    rows = j.get("list") or []
    ok = len(rows) >= 3 and all(x.get("vod_tag") == "folder" and x.get("vod_id", "").startswith("cat:") for x in rows)
    check("组 %s(%s)" % (g["type_name"], g["type_id"]), ok, "%.2fs %d 个子分类" % (dt, len(rows)))
j, dt = get_json({"ac": "detail", "t": "cat:milf", "pg": "1"})
check("cat:milf 出视频", len(j.get("list") or []) >= 10 and j["list"][0]["vod_id"].startswith("http"), "%.2fs %d 条" % (dt, len(j.get("list") or [])))

print("== 6. 搜索")
key = "milf"
j, dt = get_json({"wd": key})
rows = j.get("list") or []
check("搜索 %s" % key, len(rows) >= 5 and rows[0]["vod_id"].startswith("http"), "%.2fs %d 条" % (dt, len(rows)))
if rows:
    print("   top:", rows[0]["vod_name"][:60])
j2, dt = get_json({"wd": key, "pg": "2"})
check("搜索 p2", len({x["vod_id"] for x in j2.get("list") or []} - {x["vod_id"] for x in rows}) >= 1, "%.2fs %d 条 pagecount=%s" % (dt, len(j2.get("list") or []), j2.get("pagecount")))
j3, dt = get_json({"wd": "zzzqqq不存在的词xyz"})
# 站点自身对无匹配词会回 46 条兜底推荐（上游行为，非网关错误）；这里只要求请求成功、不报错
check("无匹配词不报错（上游兜底推荐）", j3.get("code") == 1 and isinstance(j3.get("list"), list), "%.2fs %d 条" % (dt, len(j3.get("list") or [])))

print("== 7. 筛选/空 ac=flitter")
j, dt = get_json({"ac": "flitter", "filter": "true"})
check("ac=flitter 回 class", len(j.get("class") or []) >= 5)

print("== 8. 详情 + 播放链")
vid = first["vod_id"]
d, dt = get_json({"ac": "detail", "ids": vid})
row = (d.get("list") or [{}])[0]
check("详情返回 1 条", len(d.get("list") or []) == 1, "%.2fs" % dt)
print("   name:", row.get("vod_name"), "| remarks:", row.get("vod_remarks"), "| content tail:", str(row.get("vod_content"))[-30:])
check("详情字段", bool(row.get("vod_name") and row.get("vod_pic") and row.get("vod_content", "").endswith("[xHamster网关 v%s]" % "1.2")))
check("vod_play_from/url 分隔符", row.get("vod_play_from") == "xHamster" and "$" in row.get("vod_play_url", ""))
play = row["vod_play_url"].split("$")[1]
print("   play:", play[:110])
t0 = time.time()
r = S.get(play, timeout=60)
body = r.text
check("master m3u8 200 + #EXTM3U", r.status_code == 200 and body.lstrip().startswith("#EXTM3U"), "%.2fs %d B" % (time.time() - t0, len(body)))
check("master 至少 2 档", body.count("#EXT-X-STREAM-INF") >= 2, "%d 档" % body.count("#EXT-X-STREAM-INF"))
check("所有地址已改为走网关", "xhcdn.com" not in body.replace("%2F%2Fx", "").split("?u=")[0] and "/hls?u=" in body)
m = [l for l in body.splitlines() if l.strip().endswith("/hls?u=" + urllib.parse.quote("https://", safe="") ) or (l.strip() and not l.startswith("#"))]
variant = None
for i, l in enumerate(body.splitlines()):
    if l.startswith("#EXT-X-STREAM-INF"):
        variant = body.splitlines()[i + 1].strip()
        break
print("   variant:", variant[:100])
t0 = time.time()
rv = S.get(variant, timeout=60)
check("variant 200", rv.status_code == 200 and rv.text.lstrip().startswith("#EXTM3U"), "%.2fs %d B" % (time.time() - t0, len(rv.text)))
segs = [l.strip() for l in rv.text.splitlines() if l.strip() and not l.startswith("#")]
check("variant 有分片且指向网关", len(segs) >= 10 and all(s.startswith(BASE + "/hls?u=") for s in segs), "%d 片" % len(segs))
t0 = time.time()
rs = S.get(segs[0], timeout=120, headers={"Range": "bytes=0-262143"})
check("分片 Range 206 video/mp4", rs.status_code == 206, "%.2fs code=%s len=%d type=%s range=%s" % (time.time() - t0, rs.status_code, len(rs.content), rs.headers.get("Content-Type"), rs.headers.get("Content-Range")))
check("分片是视频容器魔数", rs.content[4:8] in (b"ftyp", b"styp", b"moof", b"moov", b"mdat") or rs.content[:1] == b"\x47", str(rs.content[:12]))

print("== 9. 封面 /img")
t0 = time.time()
ri = S.get(first["vod_pic"], timeout=60)
check("/img 200 image/*", ri.status_code == 200 and ri.headers.get("Content-Type", "").startswith("image/"), "%.2fs %d B %s" % (time.time() - t0, len(ri.content), ri.headers.get("Content-Type")))

print()
if fails:
    print("FAILED (%d): %s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("ALL PASS")
