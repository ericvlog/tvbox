const fs = require('fs');
const path = require('path');
const REPO = 'C:\\Users\\plsharevme\\tvbox-repo';
const API = 'https://raw.githubusercontent.com/ericvlog/tvbox/main/tools/fullx.py';
const ENTRY = { key: 'fullx-py', name: 'FullX[py]', type: 3, api: API, searchable: 1, quickSearch: 1 };
const AFTER = 'eroticmv-py';

for (const f of ['tv18.json', 'tv18-standalone.json']) {
  const p = path.join(REPO, f);
  let text = fs.readFileSync(p, 'utf8');
  if (text.charCodeAt(0) === 0xfeff) throw new Error(f + ' 带 BOM');
  const obj = JSON.parse(text);
  const before = obj.sites.length;
  const idx = obj.sites.findIndex((s) => s.key === ENTRY.key);
  if (idx >= 0) obj.sites.splice(idx, 1);
  const at = obj.sites.findIndex((s) => s.key === AFTER);
  if (at < 0) throw new Error('找不到锚点 ' + AFTER);
  obj.sites.splice(at + 1, 0, ENTRY);
  const out = JSON.stringify(obj, null, 2);
  if (JSON.stringify(JSON.parse(out), null, 2) !== out) throw new Error('格式不稳定');
  fs.writeFileSync(p, out, 'utf8');
  console.log(f, before, '->', obj.sites.length, '| 第', at + 2, '条 =', ENTRY.key);
}
