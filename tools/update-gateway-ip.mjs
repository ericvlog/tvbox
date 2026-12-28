#!/usr/bin/env node
/**
 * update-gateway-ip.mjs — 网关换了内网 IP 时，自动改配置并（可选）推送。
 *
 * 现在有两个本机网关源：
 *   spankbang-lan  -> http://<IP>:8080/api.php/provide/vod/
 *   sexkbj-lan     -> http://<IP>:8081/api.php/provide/vod/
 *   xhamster-lan   -> http://<IP>:8087/api.php/provide/vod/   （v1.2 起是 CMS 门面，type 1）
 *   eporner-lan    -> http://<IP>:8088/api.php/provide/vod/   （登录态 CMS 门面，type 1）
 *
 * 用手机热点上网，IP 每次都不一样，手改容易漏。
 *
 * 用法：
 *   node tools/update-gateway-ip.mjs                     # 只检测 + 改本地文件
 *   node tools/update-gateway-ip.mjs --push              # 改完自动 commit + push
 *   node tools/update-gateway-ip.mjs --set 192.168.43.7  # 跳过探测，直接指定 IP
 *   node tools/update-gateway-ip.mjs --only sexkbj-lan   # 只处理一个源
 *
 * 退出码：0 = 无需改动或已更新；1 = 找不到可用 IP / 出错。
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const TARGETS = [
  { key: 'spankbang-lan', port: 8080, site: 'spankbang-gateway' },
  { key: 'sexkbj-lan', port: 8081, site: 'sexkbj-gateway' },
  { key: 'erome-lan', port: 8082, site: 'erome-gateway' },
  // heroero: 2026-11-30 (aa76613) 起配置里没有 heroero-lan 了——HeroEro 改成 py 源 heroero-py（api 直指 raw github），
  // 8084 网关仍在跑（检测/启动脚本的 9 端口里保留），但它不再被任何配置引用，所以这里不再是同步目标。
  { key: 'cinejoy-lan', port: 8083, site: 'cinejoy-gateway' },
  // py 源不换 api，只把网关前缀塞进 ext（列表仍由 py 自己在盒子里抓）
  { key: 'fullx-py', port: 8085, site: 'fullx-gateway', field: 'ext' },
  { key: 'krx18-lan', port: 8086, site: 'krx18-gateway' },
  // xHamster 2026-12-22 起改为 type 1 直吃网关门面 API（不再走 py/ext）
  { key: 'xhamster-lan', keys: ['Xhamster/嗷', 'csp_XYQHiker_xHamster'], port: 8087, site: 'xhamster-gateway' },
  // Eporner 登录态门面（稍后观看 / 收藏视频 / 收藏播放列表），2026-12-28 起 type 1
  { key: 'eporner-lan', keys: ['eporner/嗷'], port: 8088, site: 'eporner-gateway' },
];
const CONFIGS = ['tv18.json', 'tv18-standalone.json'];

const argv = process.argv.slice(2);
const flag = (name) => argv.includes(name);
const value = (name, dflt) => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt;
};

const done = (code) => { process.exitCode = code; setTimeout(() => process.exit(code), 250); };

const PUSH = flag('--push');
const SET = value('--set', null);
const ONLY = value('--only', null);
const root = path.resolve(path.dirname(new URL(import.meta.url).pathname.replace(/^\//, '')), '..');
const BOX_FILE = process.env.TVBOX_BOX_FILE || 'C:\\Users\\plsharevme\\tvbox-gateway\\tvbox-box.txt';

function lastBoxIp() {
  try {
    const t = fs.readFileSync(BOX_FILE, 'utf8').trim();
    const m = t.match(/\b(\d{1,3}(?:\.\d{1,3}){3})\b/);
    return m ? m[1] : null;
  } catch {
    return null;
  }
}

function sameSubnet(a, b) {
  const pa = a.split('.');
  const pb = b.split('.');
  return pa.length === 4 && pb.length === 4 && pa[0] === pb[0] && pa[1] === pb[1] && pa[2] === pb[2];
}

function candidates() {
  const out = [];
  for (const [name, addrs] of Object.entries(os.networkInterfaces())) {
    for (const a of addrs || []) {
      if (a.family !== 'IPv4' || a.internal) continue;
      if (a.address.startsWith('169.254.')) continue;
      out.push({ iface: name, ip: a.address });
    }
  }
  return out;
}

async function probe(ip, port, site, timeoutMs = 2500) {
  try {
    const res = await fetch(`http://${ip}:${port}/`, { signal: AbortSignal.timeout(timeoutMs) });
    if (!res.ok) return false;
    const body = await res.json().catch(() => null);
    return !!body && body.site === site;
  } catch {
    return false;
  }
}

async function findIp(t) {
  if (SET) {
    if (!(await probe(SET, t.port, t.site))) {
      console.error(`[!] ${t.key}: 指定的 ${SET}:${t.port} 打不通（网关没启动？防火墙没放行？）`);
      return null;
    }
    return SET;
  }
  const list = candidates();
  if (!list.length) {
    console.error('[!] 没有任何非回环 IPv4 地址');
    return null;
  }
  const box = lastBoxIp();
  const ordered = box
    ? [...list.filter((c) => sameSubnet(c.ip, box)), ...list.filter((c) => !sameSubnet(c.ip, box))]
    : list;
  if (box) console.log(`[*] 盒子 IP ${box}（优先选同网段网卡）`);
  for (const { ip, iface } of ordered) {
    if (await probe(ip, t.port, t.site)) {
      if (box && !sameSubnet(ip, box)) {
        console.warn(`[!] ${t.key}: 选中的 ${ip}(${iface}) 与盒子 ${box} 不同网段，盒子可能打不开网关源`);
      }
      return ip;
    }
  }
  console.error(`[!] ${t.key}: 没有地址能在 ${t.port} 上应答。先启动网关，并确认防火墙放行 ${t.port}。`);
  return null;
}

function rewrite(t, ip) {
  const api = `http://${ip}:${t.port}/api.php/provide/vod/`;
  const field = t.field || 'api';
  const value = field === 'ext' ? `http://${ip}:${t.port}` : api;
  const changed = [];
  for (const file of CONFIGS) {
    const p = path.join(root, file);
    if (!fs.existsSync(p)) {
      console.warn(`[!] 跳过（不存在）：${file}`);
      continue;
    }
    const raw = fs.readFileSync(p);
    if (raw[0] === 0xef) throw new Error(`${file} 带 BOM，拒绝处理`);
    const text = raw.toString('utf8');
    const obj = JSON.parse(text);
    // 允许文件末尾多/少一个换行：只校验主体是 2 空格缩进
    const body = text.replace(/\n+$/, '');
    if (JSON.stringify(obj, null, 2) !== body) {
      throw new Error(`${file} 不是 2 空格缩进的规范 JSON，拒绝重写（会放大 diff）`);
    }
    const trailing = text.endsWith('\n') ? '\n' : '';
    const keys = t.keys || [t.key];
    const sites = (obj.sites || []).filter((s) => s && keys.includes(s.key));
    if (!sites.length) {
      console.warn(`[!] ${file}: none of ${keys.join(', ')}`);
      continue;
    }
    let touched = false;
    for (const site of sites) {
      if (site[field] === value) {
        console.log(`[=] ${site.key} ${file}: already ${value}`);
        continue;
      }
      console.log(`[~] ${site.key} ${file}: ${site[field]} -> ${value}`);
      site[field] = value;
      touched = true;
    }
    if (touched) {
      fs.writeFileSync(p, JSON.stringify(obj, null, 2) + trailing, 'utf8');
      changed.push(file);
    }
  }
  return { api, changed };
}

function gitPush(changed, summary) {
  if (!changed.length) return null;
  const run = (args) => execFileSync('git', args, { cwd: root, stdio: 'pipe' }).toString().trim();
  const dirty = run(['status', '--porcelain', '--', ...new Set(changed)]);
  if (!dirty) {
    console.log('[=] 文件内容与已提交版本一致，无需提交');
    return null;
  }
  run(['add', ...new Set(changed)]);
  run(['commit', '-m', `Point gateway sites at ${summary}\n\n本机网关内网 IP 变了（手机热点 DHCP），自动更新。`]);
  execFileSync('git', ['push', 'origin', 'HEAD'], { cwd: root, stdio: 'pipe' });
  console.log('[>] 提交:', run(['log', '--oneline', '-1']));
  return run(['log', '--oneline', '-1']);
}

const targets = ONLY ? TARGETS.filter((t) => t.key === ONLY) : TARGETS;
if (!targets.length) {
  console.error(`[!] 未知的 --only 值，可选：${TARGETS.map((t) => t.key).join(', ')}`);
  done(1);
}

const changed = [];
const hosts = [];
let failed = false;

for (const t of targets) {
  const ip = await findIp(t);
  if (!ip) {
    failed = true;
    continue;
  }
  console.log(`[*] ${t.key} -> ${ip}:${t.port}`);
  const { api, changed: files } = rewrite(t, ip);
  changed.push(...files);
  hosts.push(`${t.key}=${new URL(api).host}`);
}

if (!changed.length) {
  // 之前这里缺 else：done() 后继续落到 gitPush([])，`git status -- --` 变成无 pathspec、
  // `git add` 无路径抛错，打印假的「push 失败」。必须停在这里。
  console.log(failed ? '[!] 有网关没应答，但配置无需改动。' : '[=] 配置无需改动。');
  done(failed ? 1 : 0);
} else if (PUSH) {
  try {
    const pushed = gitPush(changed, hosts.join(' '));
    console.log(pushed ? '\n[✓] 已推送。App 里刷新订阅（或删配置重加）即可生效。' : '\n[=] 内容未变，无需推送。');
  } catch (e) {
    console.error('[!] push 失败：', e.stderr ? e.stderr.toString() : e.message);
    done(1);
  }
} else {
  console.log('\n[✓] 本地已改。要发布请加 --push。');
}
