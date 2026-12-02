const fs = require('fs');
const path = require('path');
const REPO = 'C:\\Users\\plsharevme\\tvbox-repo';
const GW = process.argv[2];
if (!GW || !/^http:\/\/\d+\.\d+\.\d+\.\d+:\d+$/.test(GW)) throw new Error('need http://ip:port');
for (const f of ['tv18.json', 'tv18-standalone.json']) {
  const p = path.join(REPO, f);
  const raw = fs.readFileSync(p);
  if (raw[0] === 0xef) throw new Error(f + ' BOM');
  const text = raw.toString('utf8');
  const obj = JSON.parse(text);
  const body = text.replace(/\n+$/, '');
  if (JSON.stringify(obj, null, 2) !== body) throw new Error(f + ' 非规范缩进');
  const s = obj.sites.find((x) => x.key === 'fullx-py');
  if (!s) throw new Error(f + ' 缺 fullx-py');
  const trailing = text.endsWith('\n') ? '\n' : '';
  if (s.ext === GW) { console.log('[=]', f, 'ext 已是', GW); continue; }
  console.log('[~]', f, s.ext || '(none)', '->', GW);
  s.ext = GW;
  fs.writeFileSync(p, JSON.stringify(obj, null, 2) + trailing, 'utf8');
}
console.log('done');
