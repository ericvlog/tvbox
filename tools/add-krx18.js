const fs = require('fs');
const path = require('path');

const REPO = 'C:\\Users\\plsharevme\\tvbox-repo';
const IP = process.argv[2] || '10.116.214.223';
const ENTRY = {
  key: 'krx18-lan',
  name: 'KRX18[网关]',
  type: 1,
  api: `http://${IP}:8086/api.php/provide/vod/`,
  searchable: 1,
  quickSearch: 1,
};

for (const f of ['tv18.json', 'tv18-standalone.json']) {
  const p = path.join(REPO, f);
  const text = fs.readFileSync(p, 'utf8');
  if (text.charCodeAt(0) === 0xfeff) throw new Error(f + ' has BOM');
  const obj = JSON.parse(text);
  const before = obj.sites.length;
  obj.sites = obj.sites.filter((s) => s.key !== ENTRY.key);
  const idx = obj.sites.findIndex((s) => s.key === 'fullx-py');
  const at = idx >= 0 ? idx + 1 : obj.sites.length;
  obj.sites.splice(at, 0, ENTRY);
  if (JSON.stringify(obj, null, 2) !== text) {
    fs.writeFileSync(p, JSON.stringify(obj, null, 2), 'utf8');
  }
  console.log(`${f}: ${before} -> ${obj.sites.length} sites; krx18-lan at index ${at}`);
  console.log('   first 7:', obj.sites.slice(0, 7).map((s) => s.key).join(', '));
}
