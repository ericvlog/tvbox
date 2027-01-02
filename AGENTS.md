# AGENTS.md — TVBox 项目

> 给接手的 AI 看。这份文件把「这个项目是什么、坑在哪、怎么验证」讲清楚，
> 让另一个 AI 不用重新踩一遍。

## 先读这条：技能是唯一入口

任何 TVBox / 影视源相关的改动（改站点、改网关、改 `tvbox.json` 配置、修播放/搜索/列表），
**动手前先加载 `tvbox-spider-forge` 技能**（`C:\Users\plsharevme\.dsh\skills\tvbox-spider-forge\SKILL.md`），
按它的判定顺序和已知坑来做；不要靠记忆直接改。

改完收尾必须：
1. 实测（本地 selftest + 真机日志或真实请求），记下关键数字；
2. 把这次的新发现/新坑写回技能对应章节（过时内容直接替换，不要追加矛盾的旧说法）；
3. 同步更新本文件里受影响的源数、版本、端口等数字。

## 项目是什么

一份 **TVBox（电视端播放器）的 18+ 内容订阅配置**，已修复并托管在
[ericvlog/tvbox](https://github.com/ericvlog/tvbox) 的 `main` 分支。

- **`tv18.json`** —— 主配置（364 站点，153 KB，合法 JSON，无 BOM）。脚本从**上游 `tvbw/18-`** 加载
- **`tv18-standalone.json`** —— **自托管版**。站点内容完全相同，但 316 处脚本/jar 引用
  改为指向**本仓库 `resources/`**，上游删库也不受影响
- **`resources/`** —— 316 个上游文件副本（14.6 MB）：3 个 jar + 229 个 py 脚本 +
  XYQHiker/XBPQ 的 json 定义 + `tv/做爱大全.txt`（7.8 MB 直播列表）
- **`README.md`** —— 人类可读的说明

## 配置结构（tv18.json 顶层字段）

| 字段 | 内容 |
|---|---|
| `wallpaper` / `spider` / `logo` / `warningText` | 元信息。**`spider` 是加载全部站点用的 jar 包地址**，TVBox 加载配置时先下它，下不到就报 `configure 404` |
| `sites` | **364** 个站点（type 0: 1 / type 1: 51 / type 3: 312）。193 个 `api` 是 http 地址（其中 **只有 52 个是真正的采集站**，其余是 type 3 指向 spider 的代理地址）、5 个带 `jar`、177 个带 `ext`（其中 4 个 ext 是对象） |
| `lives` | 1 组直播，走 `redirect` 代理 |
| `parses` | 26 个解析器（本地 + 第三方聚合） |
| `flags` | 22 个播放器标记 |
| `ijk` | 2 组播放器参数（软解 / 硬解） |
| `ads` | 63 个广告域名黑名单 |
| `rules` | 8 条 m3u8 广告剔除规则 |

站点分两类：
- **type 1**：直接指向采集站的 `api.php` 接口（如 `https://xxzyapi.com/api.php/provide/vod/`）
- **type 3**：走 XYQHiker / XBPQ 等本地爬虫框架，`api` 是框架名、`ext` 指向一个 json 定义文件

## 订阅地址（给 App 用）

**优先推自托管版**，上游删库不影响：

| 用途 | 地址 |
|---|---|
| **自托管 · 推荐** | `https://gh-proxy.org/https://raw.githubusercontent.com/ericvlog/tvbox/main/tv18-standalone.json` |
| **自托管 · 锁版本** | `https://cdn.jsdelivr.net/gh/ericvlog/tvbox@main/tv18-standalone.json`（⚠️ 2026-12-28 实测：jsDelivr 回 Cloudflare 403 质询页；此前还曾回旧缓存 IP `10.67.42.88` 且无 8088。盒子用它会连不上网关，改用 raw / gh-proxy 地址） |
| 上游版（跟 `tvbw/18-` 更新） | `https://gh-proxy.org/https://raw.githubusercontent.com/ericvlog/tvbox/main/tv18.json` |

**两者取舍**：自托管版扛得住上游删库，但**上游修 bug 你拿不到**，要手动同步；
上游版自动跟进，但上游一删就全废。

## 怎么同步上游更新（自托管版专用）

上游 `tvbw/18-` 改了脚本后，重跑这三步：

```powershell
# 1. 拉上游最新（稀疏克隆，只拉 jar/ 和 tv/）
git clone --depth 1 --filter=blob:none --sparse https://github.com/tvbw/18- $env:TEMP\tvbw-src
git -C $env:TEMP\tvbw-src sparse-checkout set jar tv

# 2. 重建 resources/（按配置里的完整路径名复制，脚本会保持上游原文件名）
node tools\build-resources.mjs $env:TEMP\tvbw-src resources

# 3. 重新生成自托管版
node tools\make-standalone.mjs
```

同步完**必须重跑 URL 实测**（见下面「验证」），确认还是 632/632 通过。

## 历史修复（为什么这份配置长这样）

原配置的 372 处外部引用里，**319 处指向一个已消失的仓库 `wanganni/yinshiyuan`**
（该仓库、该用户本身、gitee / gitcode 镜像**全部 404**），导致 App 加载时报 `configure 404`。

修复方式：
1. 把全部 **325 处**死源引用重定向到同作者仍存活的 `tvbw/18-` 仓库
   （同一套目录结构，1222 个文件 / 229 个 py 脚本，实测 312 个引用全部可达）
2. 修正 `gm.jar` → `GM.jar` 的大小写（上游实际文件名是大写）
3. 删除上游已彻底缺失脚本的 2 个站点（`p115.py`、`Javdb.py`）

**验证方法**：
```powershell
# 1. 死源引用应为 0
(Select-String -Path tv18.json -Pattern "wanganni" -AllMatches).Matches.Count   # → 0
(Select-String -Path tv18-standalone.json -Pattern "tvbw" -AllMatches).Matches.Count   # → 0

# 2. JSON 合法性 + 无 BOM + 纯 LF
node -e "const b=require('fs').readFileSync('tv18-standalone.json');
console.log('BOM:', b[0]===239, 'CR:', b.includes(13), 'valid:', !!JSON.parse(b.toString('utf8')))"

# 3. 全量 URL 实测（最关键，中文/emoji/空格文件名只有实测才算数）
node tools\verify-urls.mjs tv18-standalone.json   # → 可达 632 | 失败 0
```

## 🔧 做这类改动必踩的 8 个坑（本次真实踩过）

1. **「URL 能下载」和「站点能用」是两件不同的事，不要混着讲。**
   `verify-urls.mjs` 测的是本仓库文件能不能下载（632/632 通过），**只等于配置能加载**。
   站点能不能播要跑 `diag-sites.mjs`（364 站点里当下只有 233 个连得上）。
   混着汇报会让人以为「全部都能用」。

1. **用正则从配置里提 URL 会在空格/括号处截断**。
   `[^"'\s\\)]+` 这种模式遇到 `JAV36 (1).py` 只取到 `JAV36`。
   **正确做法**：遍历 JSON 的**完整字符串值**，再用 `lastIndexOf(prefix)` 取后缀。
   本次 12 个文件因此复制成短名，推送后 404，只能再发一次改名 commit。

2. **嵌套 URL 会被漏掉**。直播列表藏在
   `proxy://do=live&type=txt&ext=https://.../tv/做爱大全.txt` 里，
   用 `^https?://` 锚定开头匹配不到，7.8 MB 的直播列表就漏了。

3. **PowerShell `Set-Content -Encoding UTF8` 会写 BOM**（EF BB BF），
   之后 `ConvertFrom-Json` 直接抛异常。**要写无 BOM 文件用
   `[IO.File]::WriteAllBytes()` 或 node 的 `fs.writeFileSync`**。

4. **PowerShell 读文件会加 `\r\n`，写文件会留尾部换行**，导致「明明同一份文件却比对不同」。
   比对要用**字节级**比较，别用字符串。

5. **URL 不能二次编码**。GitHub raw 的中文路径要**按原样**送进 `https.get`，
   手动 `encodeURIComponent` 会把已有的 `%E9%A3%9E` 变成 `%25E9...`，全变 404 假报。
   `gh-proxy.org` 对已编码 URL 还会返回 301。

6. **node 的 `lookup` 覆盖要处理 `all: true`**。`https.get` 内部用 `all: true` 调 lookup，
   直接 `cb(null, ip, 4)` 会抛 `ERR_INVALID_IP_ADDRESS`，看起来像「站连不上」其实是脚本坏了。
   正确写法：`cb(null, o.all ? [{ address: ip, family: 4 }] : ip, 4)`。

7. **TIMEOUT ≠ 死**。马来 ISP 的 DNS 污染会批量制造假 TIMEOUT（见「关键警告」第 1 条）；
   单次超时也可能只是抖动（一个 343 KB 文件首测超时，重测 4 条通道全 200）。
   **删源前必须换真 IP 复测。**

## ⚠️ 关键警告

1. **用户在马来西亚，ISP 做 DNS 污染 —— 这条最容易把判断带错。**
   Time/Unifi/Maxis 等按 MCMC 清单把大量成人域名统一解析到**同一个屏蔽 IP**
   （实测 59 个不相关域名全指向 `175.139.142.25`）。所以「连不上」**大概率不是站死了**。
   判别方法（`tools/diag-sites.mjs` 已实现）：本机 DNS 结果 vs `1.1.1.1` 结果不一致
   → 拿真 IP 直连复测 → 通就是 DNS 污染。**实测证据：同网络换 DNS 后 12/12 全部 200。**
   解法是盒子设私人 DNS `1dot1dot1.cloudflare-dns.com`，值约 45 个源，别去改配置。
   **绝不因为一次 TIMEOUT 就删源。**
2. **自托管 ≠ 什么都能自己维护。** 你**能**维护的是「框架侧」：jar、py 脚本、
   爬虫规则、直播列表（都在 `resources/` 里）。你**不能**维护的是
   **52 个采集站接口**（`xxzyapi.com` 这类 `api.php` 地址）和 312 个爬虫站的**目标站**
   ——它们是第三方站点，挂了只能改配置换源，没法让它们复活。
3. **「配置能加载」≠「每个源都能播放」**。实测（马来西亚本机，2026-11）：
   现在可用 233/364 = 64%，改 DNS 后 278/364 = 76%。**76% 是上限**——只测到目标域连得上，
   爬虫规则是否还匹配当前网页结构测不出来，而「网站改版导致脚本失效」才是爬虫站最常见的死法。
4. **App 内必须先删掉旧配置**（不是覆盖），再**清缓存**，最后重新粘贴订阅地址。
   TVBox 会缓存旧配置和旧 jar，光换地址不够。
5. **版权风险**：`resources/` 里是成人内容的采集脚本与爬虫 jar。GitHub 内容政策
   有可能处理这类内容，公开仓库请自行评估。

## 本机环境（如果你是被 AI 接手）

- **Windows**，PowerShell
- **Python 3.11.4**（注意：低于 3.11 装不了很多现代包）
- **Node v24.12.0**
- **内存 7.9 GB**（装不了 Docker Desktop / torch，别在这台机器上折腾服务端）
- **本机无 `gh` CLI**，用 `curl.exe`（PowerShell 里 `curl` 是 `Invoke-WebRequest` 别名）
- **本地网关 127.0.0.1:8326 活着但要鉴权**（返 401）；10000 端口的 Go 版没启动
- 本机 git credential 里有 `ericvlog` 的 token（`gho_...`），GitHub API 匿名请求会 403 rate limit，
  要用认证请求

## 环境事实（先读这一节）

这些是**用户设备的真实能力**，和"我这边测不通"是两件事，别混。

- **电视盒子（FongMi 影视）能直连被 ISP DNS 污染的站点**：`heroero.com`、`media.heroero.com`
  在本机 PC 上解析到黑洞 `175.139.142.25`，但盒子上能正常解析并直接播放 CDN 直链。
  → **优先给 py 源 + 直链**（`type 3`，`playerContent` 返回 `parse:0` 的原始 mp4/m3u8）。
  网关只在三种情况下才用：CF 托管质询、需要登录态 cookie、必须切片代理长视频。
- **PC 侧 DNS 被污染**：`erome.com` / `spankbang.com` / `heroero.com` 等一批成人域名在本机都指向
  `175.139.142.25`。在本机验证站点必须走 DoH（`cloudflare-dns.com/dns-query`）拿真实 IP，
  再用 `curl --resolve host:443:IP`，否则会得到假的"站点已死"结论。
- **内网 IP 会变**（手机热点）：配置里 4 条 `*-lan` 的 `http://<IP>:port/...` 由
  `tools/update-gateway-ip.mjs --push` 自动同步；内容没变就不提交。
- **本机网关端口约定**：8080 spankbang（CF 质询）、8081 sexkbj（WordPress）、8082 erome（登录态）、
  8084 heroero（备用，DNS 兜底）。8083 cinejoy 已从配置摘除（冷启动 30–90s 超过播放器超时）。
- **播放器约 10 秒就放弃且不重试**：任何"点播时才现抓播放地址"的方案（>10s）都必然失败，
  必须预解析 + 落盘缓存，或者干脆只做直链源。

## 判定「做不了」之前必须先做这三件事（2026-11-30 教训）

1. **搜别人做过没有**：GitHub 搜 \<站点名> downloader\ / \scraper\ / \<域名> yt-dlp\。
   cinejoy 曾被我判死，实际 \ilyassyounes23/cinejoy-downloader\ 早就用「headless + CDP 抓 m3u8」解决。
2. **测播放地址是否稳定**：同一片抓两次比 uuid；隔 30 分钟再请求一次。稳定 → 一次性抓取 + 永缓存。
3. **看元数据能不能外包**：页面请求的第三方 API（如 TMDB \pi_key=\）能从网络事件里捞，季/集/简介 0.3s。

只有「uuid 每次都变 + TTL < 5 分钟」或「抓取 > 60s 且成功率 < 50%」才可以把站点标为不可用。

## 浏览器工具坑（都已实测）

- \/json/list\ 取调试目标必须挑 \	ype == "page"\，否则连到扩展 background_page，\Page.navigate\ 报
  \
et::ERR_ABORTED\、零事件，看起来像被反调试封了。
- \--dump-dom\ 必须带独立 \--user-data-dir\（否则秒退 0 字节）；SPA 上 \--headless=new\ 会挂 >90s，
  老 \--headless\ 要 70s → **列表页改用已开的 CDP 浏览器读 outerHTML**（cinejoy 11.9s）。
- 抓 m3u8 必须用 \Page.navigate\ 返回的 \loaderId\ 过滤事件，否则会读到上一页残留地址（假 0–1.4s 命中）。

## 当前端口与源

8080 spankbang / 8081 sexkbj / 8082 erome / **8083 cinejoy(v2)** / 8084 heroero / 8085 fullx-py / 8086 krx18 / **8087 xhamster（网关 v1.5，CMS 门面 type 1）** / **8088 eporner（网关 v1.2，登录态 CMS 门面 type 1）**；
配置 374 源，第一条是 `eporner/嗷`（🔍Eporner[网关直连]，2027-01-03 起放到 `sites[0]`），其后是 Xhamster/嗷, csp_XYQHiker_xHamster, 91porn/py, 九色-py。
cinejoy 的播放地址缓存写在 \	box-gateway\cinejoy_play.json\（抓一次永久有效，失效自动重抓）。

**当前网关内网 IP（2026-12-29 02:09 实测）：`192.168.1.12`**（Ethernet，与盒子 192.168.1.16 同网段；Wi-Fi 10.67.42.88 盒子不可达，已被弃用）。DHCP 会变；`node tools\update-gateway-ip.mjs --push` 自动选「与盒子 `tvbox-box.txt` 同网段」的电脑 IP 并同步 8 个网关引用到两份配置（`--set <IP>` 可强制指定）；8084 heroero 网关仍在跑但配置不引用。
**别用 jsDelivr 订阅地址**：2026-12-28 实测 `cdn.jsdelivr.net/gh/ericvlog/tvbox@main/tv18-standalone.json` 返回 Cloudflare 403 质询页（此前还曾回旧缓存 IP `10.67.42.88` 且无 8088），盒子会因此连不上网关；raw / gh-proxy 两份实测都已是 `192.168.1.12` 且含 8088。真机验证：盒子 `toybox nc` 直连 `192.168.1.12:8080-8088` 全部 HTTP 200，gateway.log 里能看到来自 `192.168.1.16` 的请求。
9 个网关（8080–8088）由 `C:\Users\plsharevme\tvbox-gateway\start-all-hidden.vbs` 一次性拉起，约 50 秒全部就绪；`update-gateway-ip.mjs` 只认「该端口返回 `site` 正确」的地址，网关没起时会跳过（exit 1）但已应答的仍会改并 push。
erome 网关（8082 v1.2）要求登录态：若 feed/liked/saved 空、导航只有 login → 在网关专用 Chrome（CDP 9338）`Page.navigate` 到 `https://www.erome.com/login/google` 借用 profile 里已存的 Google 账号自动恢复，然后 `Network.getAllCookies` 备份到 `C:\Users\plsharevme\tvbox-gateway\erome_cookie.txt`（只做保险，主路径仍是网关 profile）。实测 feed 35 条 / detail 0.4–3.9s / 11 集。

Eporner（8088，`tools/gateway/eporner_gateway.py` ↔ 部署目录 `C:\Users\plsharevme\tvbox-gateway\eporner_gateway.py`，由 `start-eporner.cmd` 守护）：
- 原 py 源 `eporner/嗷`（type 3，`resources/tv/py/eporner.py`）已改为 `type:1` 网关直连，`name` 改成 `🔍Eporner[网关直连]`，`api = http://<本机IP>:8088/api.php/provide/vod/`，并带 `"style":{"type":"rect","ratio":1.6}`（竖海报网格，v1.1 起加回）；
  `update-gateway-ip.mjs` 的 TARGETS 里是 `{key:'eporner-lan', keys:['eporner/嗷'], port:8088, site:'eporner-gateway'}`。
- 登录态复用专用 Chrome profile `%TEMP%\eporner-login-profile`（CDP 9339，`--host-resolver-rules=MAP www.eporner.com 94.75.220.5`），页面已登录 `plsharevme`；cookie 只在 profile 里，不进代码/仓库。
- 门面接口：`/`（ver v1.2）、`/api.php/provide/vod/`（ac=list 分类 / ac=list&t=<tid>&pg=&f=<json> / ac=videolist&wd= 搜索 / ac=detail&ids= 详情）、`/play/<name>.mp4?u=`（透传 Range，实测 206）、`/img?u=`（封面缓存）。
- 分类 16 项（全部普通 tab，不带 `type_flag`）：3 个账号 tab + 13 个浏览页 tab（v1.2 新增，2027-01-03 实测）：
  - `watch-later` 稍后观看（默认首页，无参即它，41 条）、`favourite-videos` 收藏视频（2 条）、`favourite-playlists` 收藏播放列表（目录靠行内 `vod_tag:"folder"`，19 个）。
  - `cat:` 7 个：`cat:indonesia`（`/cat/indonesia/PROD-home/`）、`cat:pinay`、`cat:webcam`、`cat:vintage`（`/cat/vintage/PROD-home/`）、`cat:asian`、`cat:squirt`、`cat:japanese`。
  - `tag:` 3 个：`tag:asian-homemade`、`tag:chinese-cam-girl`、`tag:chinese`。
  - `page:` 3 个：`page:best-videos`（`/best-videos/`）、`page:country-top-my`（`/country-top/my/`）、`page:recommendations`（`/recommendations/`）。
- `filters` 共 11 个键：`favourite-playlists` 带 `sort`（`init:"newest"`：最新添加 `newest` / 最早添加 `oldest` / 最多浏览 `views`，上游 `?sort=oldest|views`）；每个 `cat:`/`tag:` tab 带 `sort`（`init:"recent"`，6 项：`recent` Most recent / `top-weekly` Weekly Top / `top-monthly` Monthly Top / `most-viewed` Most viewed / `top-rated` Top rated / `longest` Longest）；3 个 `page:` tab 不下发排序（上游根页没有排序导航）。客户端回 `f={"sort":"..."}`，非法值回落默认。
- 上游排序 URL 规律（照抄 xHamster 会错）：分类 `/cat/<slug>[/PROD-home]/SORT-<sort>/<pg>/`（默认 recent 不带段、第 1 页不带页码）；标签没有 `SORT-` 前缀且页码在排序段前面 `/tag/<slug>/<pg>/<sort>/`（p1 是 `/tag/<slug>/<sort>/`，`/tag/x/top-weekly/2/` 会重复 p1，`/tag/x/2/top-weekly/` 才对）；三个根页 `SORT-*`/`top-weekly`/`?sort=` 全被忽略，只有 `/xxx/2/` 纯页码翻页有效。
- 排序是真实数据：most-viewed 与 top-rated 首条常是同一部头部片、weekly/monthly 也可能重合，自检断言写「至少 3 种不同首条且 recent/top-weekly/longest 互不相同」，翻页上游偶有少量重叠。
  列表项 `vod_id` 是绝对视频 URL，`vod_pic` 走本网关 `/img?u=`，`vod_remarks` 形如 `15:26 · 1080p · jackftw`。
- 播放列表文件夹行：`vod_id="pl:/profile/<owner>/playlist/<code>/<slug>/"`、`vod_tag:"folder"`、`vod_pic:"<host>/img?u=…"`（封面图，不能漏）、`vod_remarks:"544 部"`；点进去客户端发 `ac=detail&t=<该 vod_id>&pg=N`，网关拼 `/profile/<owner>/playlist/<code>/<slug>/<pg>/` 抓视频卡（实测 newest p1 40 条 0.95s、p2 42 条 0.60s、零重复；oldest 37/38、views 32/39 也零重复；`pg<=1` 不拼页码段，`sort=oldest|views` 追加 `?sort=`，`..` 或路径不含 `/playlist/` 返回空）。
- 详情 `ac=detail&ids=<视频URL>` 0.8–1.7s，`vod_play_from` 多档（`Eporner-1080p@60fps HD$$$...-240p`），`vod_play_url` 每档 `正片$http://<host>/play/<fid>-<res>.mp4?u=<encoded CDN>`；`vod_content` 尾标 `[Eporner网关 v1.2]`。
- 版本号看 `GET http://127.0.0.1:8088/` 的 `ver`（当前 v1.2）；自检 `python tools/gateway/selftest_eporner.py http://127.0.0.1:8088`，2027-01-03 实测 **ALL PASS（132 项 PASS）**：首页 16 个 class / 41 条 1.67s / filters 11 键 / 收藏视频 2 条 / 收藏播放列表 19 个 / 13 个浏览页默认全部 ≥20 条 / cat+tag 每档 6 种排序全部出片、非法 sort 回退 recent、top-weekly p2 首条不同 / 3 个 page 纯翻页 p2 不重复 / 搜索 42 条 / 详情 5 档 / Range 206 1024 字节 1.68s / 封面 19867 字节；抽测真实请求 cat:japanese longest 59 条 1.26s、tag:chinese-cam-girl longest 35 条 0.81s、page:best-videos 59 条 0.71s。
- 坑：detail 的 JS 里带 `%` 字符，别用 Python `%` 格式化拼 JS，改成 `__VIDEO_URL__` 占位符 + `.replace(json.dumps(url))`，否则报 `not enough arguments for format string`。

xHamster（8087，`tools/gateway/xhamster_gateway.py` ↔ 部署目录 `C:\Users\plsharevme\tvbox-gateway\xhamster_gateway.py`，由 `start-xhamster.cmd` 守护）：
- 两条源 `Xhamster/嗷`、`csp_XYQHiker_xHamster` 均为 `type:1`，`api = http://<本机IP>:8087/api.php/provide/vod/`（`filterable:0` 是上游遗留字段，FongMi 不读）；
  `update-gateway-ip.mjs` 的 TARGETS 里是 `{key:'xhamster-lan', keys:[…], port:8087, site:'xhamster-gateway'}`（改 `api` 字段）。旧版「py 源 + ext」写法已废弃。
- 门面接口：`/`（ver）、`/api.php/provide/vod/`（ac=list 分类 / ac=videolist&t=<tid>&pg=&f=<json> / ac=detail&ids= / wd= 搜索）、`/page`、`/img`、`/hls`。
  `ac=list` 返回的 `filters` 里 13 个 `cg:<组id>`（production/actions/fetish/orientation/age/ethnicity/body/hair/numberOfPeople/sexToys/apparel/scenario/location）
  各带三个下拉：`cat` 子分类（全量 409 项，来自上游 `/categories` 的 `layoutPage.popular.assignable`）、`sort` 排序（featured 趋势/newest 最新/best 最佳/most-viewed 浏览量/most-commented 评论）、`range` 时间（any 全部/daily 1天/weekly 7天/monthly 30天/year-2026…year-2022）；选中后客户端发 `f={"cat":"<slug>","sort":"newest","range":"weekly"}`（只发选中的键），网关拼上游 `/categories/<slug>/<sort>[/<range>]/<pg>`（默认 featured/any 不带段，newest 不带 range），无 f 用组内首项。`chinese`、`4k` 带 `sort`+`range`；`best` 带 `sort`（按评级/浏览量/评论，上游根页无 newest）+`range`（走 `/best|/most-viewed|/most-commented/<range>/<pg>`）。
  v1.5 已用 `selftest_xhamster.py` 第 5b 节 + 全量实测 ALL PASS（`filters` 16 个键；`cg:age milf newest` 46 条/100 页、p1/p2 零重复；非法值回退默认页；4K 默认 50 条在 trending、排序后 46 条在 videoList）。
  `channels`/`pornstars` 仍是 `type_flag:"1"` 文件夹 tab。视频详情 master m3u8 已从 AV1 强制换成 H.264。
- 版本号看 `GET http://127.0.0.1:8087/` 的 `ver`，当前 1.5（详情 `vod_content` 尾标同版本）；自检 `python tools/gateway/selftest_xhamster.py http://127.0.0.1:8087`，当前 ALL PASS。
- 2026-12-22 已实测：13 组筛选条全出视频、翻页零重复、详情/播放/Range/封面均通；盒子侧 adb（10.187.72.1:5555）当次不在线，真机 logcat 未取到。

## 桌面启动自动检测 TVBox（2026-12-28 新增）

桌面快捷方式「TVBox 网关」→ `C:\Users\plsharevme\tvbox-gateway\tvbox-gateway.cmd`（默认 auto 模式）。
启动 / 重启 / 保持运行后都会自动跑一次 `tvbox-detect.ps1 -Gui`，**弹出一个置顶的「TVBox 连接检测」窗口**（WinForms，约 6-10 秒出结果，看完手动关即可，不再在控制台打印 8 秒后自动关窗）；点 launcher 对话框的「取消」也一样只弹报告、不改任何网关进程。输出四节报告：
1. 本机 127.0.0.1:8080-8088 TCP + GET / JSON `site` 校验（9/9）；
2. ADB 找盒子（已连设备 → `tvbox-box.txt` 缓存 → 同网段邻居 :5555 自动 `adb connect`；`-BoxIp` 可指定），读型号 / FongMi 版本 / 运行状态 / 盒子 IP / 订阅 `config_*`；
3. 电脑侧拉订阅 URL：HTTP 码、配置里的 LAN IP 是否等于本机 IP、本机实际被引用的端口是否齐全（按 `tv18.json` 里实际出现的端口算，不要求 8084）；
4. 在盒子里用 `toybox nc -w 2 -W 2` 对 PC IP 的 8080-8088 逐个发 `GET /`，数 HTTP 200 个数（9/9）。
末行【结论】给 ok / warn / err；完整结果末尾存 `last-detect.log`（GUI 模式也会落盘）。

用法：`tvbox-gateway.cmd detect`（纯控制台，跑完退出；`detect <盒子IP>` 指定盒子）、`-Gui`（WinForms 窗口「TVBox 连接检测」，可重新检测 / 复制 / 关闭）、菜单 [8] 打开 GUI 报告。
实测（2026-12-28 10:44，当时热点 IP 192.168.1.12）：本机网关 9/9 正常；ADB 192.168.1.16:5555 X96_X10Pro FongMi 5.6.4 运行中；订阅 config_0 = raw tv18.json（HTTP 200，端口 8080/81/82/83/85/86/87/88）；盒子→网关 9/9 全 200。
坑：Windows PowerShell 5.1 读无 BOM 的 UTF-8 中文脚本会按 GBK 解码直接语法错误（`Unexpected token ':')[0]`）→ `tvbox-detect.ps1` 必须保存为 UTF-8 带 BOM；`tvbox-gateway.cmd` 保持无 BOM + CRLF。

2026-12-28 15:29 改版：双击桌面图标直接打开置顶「TVBox 连接检测」窗口（无 launcher 对话框），窗口内按钮：启动全部/重启全部/关闭全部进程/保持运行/同步IP/打开日志目录/关闭网关Chrome + 重新检测/复制结果/关闭。修了两个 bug：① `Start-Process -PassThru` 后先 `[void]$p.Handle` 否则 PS 5.1 退出后 `ExitCode` 为 $null，GUI 把同步成功误报成 `[!] IP 同步失败（exit ）`；② `update-gateway-ip.mjs` 去掉已不存在的 `heroero-lan` 目标（8084 网关仍跑但不被配置引用），无改动分支不再落入 `gitPush([])` 而误报 `push 失败`。实测 GUI 同步后显示 `[OK] 网关 IP 已同步 · [=] 配置无需改动。`，本机 9/9 正常，ADB 当次无设备。

当前 IP：`192.168.1.12`（Ethernet，2026-12-29 02:09 实测，与盒子同网段），8 个网关引用已全部同步为该 IP（commit f73b0da，远端 raw 校验 9 处引用）；`node tools\update-gateway-ip.mjs --push` 输出全 already、exit 0。
多网卡坑（2026-12-29 已修，commit c004253）：PC 同时有 Wi-Fi `10.67.42.88` 和 Ethernet `192.168.1.12`，网关监听 `0.0.0.0` 两个都能 probe 通，旧逻辑取第一个通的就选了 Wi-Fi → 盒子只有 192.168.1.0/24 路由到不了 10.67.42.88。现在 `update-gateway-ip.mjs` 读 `tvbox-box.txt` 优先同网段 IP 并 warn 不同网段；`tvbox-detect.ps1` 第 3 节也会把「订阅 IP 与盒子实测能通 IP 不同网段」判 warn。另：若盒子当前订阅是第三方（如 `https://clun.top/fun.json`，87 源、无本机网关引用，含 127.0.0.1:10079 的 EPG），检测窗口不再 FAIL，而是 WARN「盒子当前订阅不是本套 tv18 网关配置，里面没有本机网关源」；要用网关源需在盒子换回 raw/gh-proxy 的 tv18.json（先删旧配置→清缓存→重贴）。
