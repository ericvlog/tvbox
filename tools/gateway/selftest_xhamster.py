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

print("== 5. 类别组（v1.4 起：主分类 tab + filters 子分类下拉，不再回 folder 列表）")
groups = [c for c in classes if c["type_id"].startswith("cg:")]
home_filters = home.get("filters") or {}
print("  groups:", len(groups), "| with filters:", len(home_filters))
check("13 个类别组都带 filters", all(g["type_id"] in home_filters for g in groups), "%d/%d" % (sum(1 for g in groups if g["type_id"] in home_filters), len(groups)))
check("类别组不是 folder tab (无 type_flag=1)", all(g.get("type_flag") != "1" for g in groups))
check("filters 每个组是 key=cat 的下拉且选项非空", all(
    isinstance(home_filters.get(g["type_id"]), list) and home_filters[g["type_id"]][0].get("key") == "cat"
    and len(home_filters[g["type_id"]][0].get("value") or []) >= 2
    and all(v.get("n") and v.get("v") for v in home_filters[g["type_id"]][0]["value"])
    for g in groups))
for g in groups[:3]:
    j, dt = get_json({"ac": "detail", "t": g["type_id"], "pg": "1"})
    rows = j.get("list") or []
    ok = len(rows) >= 10 and rows[0]["vod_id"].startswith("http") and all("vod_tag" not in x for x in rows)
    check("组 %s(%s) 默认子分类出视频" % (g["type_name"], g["type_id"]), ok, "%.2fs %d 条 pagecount=%s" % (dt, len(rows), j.get("pagecount")))
    check("组 %s 翻页响应仍带 filters" % g["type_id"], g["type_id"] in (j.get("filters") or {}))

# FongMi type 1：filters 选中的项以 f=<JSON> 发回来（extend）
vals = home_filters["cg:age"][0]["value"]
slug = next(v["v"] for v in vals if v["v"] == "milf")
f = json.dumps({"cat": slug}, ensure_ascii=False)
j, dt = get_json({"ac": "detail", "t": "cg:age", "pg": "1", "f": f})
rows = j.get("list") or []
check("cg:age + f={cat:milf} 出视频", len(rows) >= 20 and rows[0]["vod_id"].startswith("http"), "%.2fs %d 条 pagecount=%s" % (dt, len(rows), j.get("pagecount")))
print("   top:", (rows[0]["vod_name"][:50] if rows else ""))
j2, dt = get_json({"ac": "detail", "t": "cg:age", "pg": "2", "f": f})
ids1 = {x["vod_id"] for x in rows}
ids2 = {x["vod_id"] for x in j2.get("list") or []}
check("cg:age + f 翻第 2 页不重复", len(ids2) >= 20 and len(ids1 & ids2) == 0, "%.2fs %d 条" % (dt, len(ids2)))

# 每个组的第一个子分类都能出片（逐组冒烟；网络抖动允许重试一次）
for g in groups:
    first_v = home_filters[g["type_id"]][0]["value"][0]
    ff = json.dumps({"cat": first_v["v"]}, ensure_ascii=False)
    okk, dtt, n = False, 0.0, 0
    for attempt in range(2):
        try:
            jj, dtt = get_json({"ac": "detail", "t": g["type_id"], "pg": "1", "f": ff})
            rr = jj.get("list") or []
            n = len(rr)
            okk = n >= 10 and rr[0]["vod_id"].startswith("http")
            if okk:
                break
        except Exception as e:
            print("   retry %s: %s" % (g["type_id"], e))
    check("组 %s 首项 %s(%s) 出视频" % (g["type_id"], first_v["n"], first_v["v"]), okk, "%.2fs %d 条" % (dtt, n))

j, dt = get_json({"ac": "detail", "t": "cat:milf", "pg": "1"})
check("旧写法 cat:milf 仍兼容出视频", len(j.get("list") or []) >= 10 and j["list"][0]["vod_id"].startswith("http"), "%.2fs %d 条" % (dt, len(j.get("list") or [])))

print("== 5b. 排序 / 时间范围筛选（v1.5）")
def fkeys(tid):
    return [x.get("key") for x in (home_filters.get(tid) or [])]
def fvals(tid, key):
    for x in home_filters.get(tid) or []:
        if x.get("key") == key:
            return [v["v"] for v in x.get("value") or []]
    return []
for tid in ("chinese", "4k", "best"):
    check("filters 含 %s 的 sort/range" % tid, "sort" in fkeys(tid) and "range" in fkeys(tid), str(fkeys(tid)))
check("cg:age 三个筛选 cat/sort/range 且 cat 仍第一", fkeys("cg:age")[:3] == ["cat", "sort", "range"], str(fkeys("cg:age")))
sort_v = fvals("cg:age", "sort")
range_v = fvals("cg:age", "range")
for v in ("featured", "newest", "best", "most-viewed", "most-commented"):
    check("排序选项含 %s" % v, v in sort_v)
check("范围选项 9 个（全部/1天/7天/30天/2026..2022）", range_v == ["any", "daily", "weekly", "monthly", "year-2026", "year-2025", "year-2024", "year-2023", "year-2022"], str(range_v))
check("best 排序不含 newest（上游根页没有）", "newest" not in fvals("best", "sort") and "best" in fvals("best", "sort"), str(fvals("best", "sort")))

def first_ids(tid, fobj, pg="1"):
    params = {"ac": "detail", "t": tid, "pg": pg}
    if fobj is not None:
        params["f"] = json.dumps(fobj, ensure_ascii=False)
    jj, dtt = get_json(params)
    rr = jj.get("list") or []
    return jj, [x["vod_id"] for x in rr], dtt

j_feat, ids_feat, _ = first_ids("cg:age", {"cat": "milf"})
j_new, ids_new, dt = first_ids("cg:age", {"cat": "milf", "sort": "newest"})
check("cg:age 最新 出视频且与趋势不同", len(ids_new) >= 20 and ids_new[0].startswith("http") and ids_new[0] != ids_feat[0], "%.2fs %d 条 pagecount=%s" % (dt, len(ids_new), j_new.get("pagecount")))
j_new2, ids_new2, dt = first_ids("cg:age", {"cat": "milf", "sort": "newest"}, pg="2")
check("cg:age 最新 p2 与 p1 不重复", len(ids_new2) >= 20 and not (set(ids_new2) & set(ids_new)), "%.2fs %d 条" % (dt, len(ids_new2)))
# 默认（featured/any）与不带 f 的默认子分类结果一致
j_def, ids_def, _ = first_ids("cg:age", {"cat": "milf", "sort": "featured", "range": "any"})
check("featured/any 等价于默认页（未拼排序段）", ids_def == ids_feat, "%d vs %d" % (len(ids_def), len(ids_feat)))
j_bad, ids_bad, _ = first_ids("cg:age", {"cat": "milf", "sort": "<bad>", "range": "bad"})
check("非法 sort/range 回退默认页", ids_bad == ids_feat)

seen_first = {}
for tid, fobj, name in [
    ("cg:age", {"cat": "milf", "sort": "most-viewed", "range": "weekly"}, "cg:age milf 浏览量/7天"),
    ("cg:age", {"cat": "milf", "sort": "most-commented", "range": "monthly"}, "cg:age milf 评论/30天"),
    ("cg:age", {"cat": "milf", "sort": "best", "range": "year-2025"}, "cg:age milf 最佳/2025年"),
    ("chinese", {"sort": "newest"}, "chinese 最新"),
    ("chinese", {"sort": "most-viewed", "range": "weekly"}, "chinese 浏览量/7天"),
    ("chinese", {"sort": "most-commented", "range": "monthly"}, "chinese 评论/30天"),
    ("4k", {"sort": "newest"}, "4k 最新"),
    ("4k", {"sort": "best", "range": "weekly"}, "4k 最佳/7天"),
    ("4k", {"sort": "most-viewed", "range": "year-2024"}, "4k 浏览量/2024年"),
    ("best", {"sort": "best", "range": "weekly"}, "best 评级/7天"),
    ("best", {"sort": "most-viewed", "range": "monthly"}, "best 浏览量/30天"),
    ("best", {"sort": "most-commented", "range": "daily"}, "best 评论/1天"),
]:
    jj, ids, dtt = first_ids(tid, fobj)
    ok = jj.get("code") == 1 and len(ids) >= 5 and ids[0].startswith("http")
    check("筛选 %s" % name, ok, "%.2fs %d 条 pagecount=%s first=%s" % (dtt, len(ids), jj.get("pagecount"), (ids[0].rsplit("/", 1)[-1][:36] if ids else "")))
    seen_first[name] = ids[0] if ids else ""
check("同组三种排序首条互不相同", len({seen_first.get("cg:age milf 浏览量/7天"), seen_first.get("cg:age milf 评论/30天")}) == 2)
check("4k 默认(featured) 与最新首条不同", ids_def and first_ids("4k", None)[1][0] != seen_first.get("4k 最新"))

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
check("详情字段", bool(row.get("vod_name") and row.get("vod_pic") and row.get("vod_content", "").endswith("[xHamster网关 v%s]" % VER)))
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
