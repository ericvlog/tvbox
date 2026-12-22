# -*- coding: utf-8 -*-
# by @嗷呜
import json
import re
import sys
from urllib.parse import quote, urlparse
import requests
import urllib3
from pyquery import PyQuery as pq
sys.path.append('..')
from base.spider import Spider

urllib3.disable_warnings()


class Spider(Spider):

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
        'sec-ch-ua': '"Not(A:Brand";v="99", "Google Chrome";v="133", "Chromium";v="133"',
        'sec-ch-ua-full-version-list': '"Not(A:Brand";v="99.0.0.0", "Google Chrome";v="133.0.6943.98", "Chromium";v="133.0.6943.98"',
        'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }

    # 2026-12 实测：xhamster.com / *.xhamster*.desi 在本机 DNS 被污染成 175.139.142.25 直连超时；
    # zh.xhsocial.com 与 zh.xhchannel.com（会 302 到 zh.xhsocial.com）是同一套站点的国内可解析域名。
    HOSTS = [
        'https://zh.xhsocial.com',
        'https://zh.xhchannel.com',
        'https://zh.xhamster.com',
        'https://xhamster.com',
    ]

    def init(self, extend=""):
        # ext 可填本机网关前缀 http://<本机IP>:8087（页面/封面/播放全部经网关转发），
        # 或 JSON：{"gw":"http://<本机IP>:8087"}；不填则直连站点。
        ext = (extend or '').strip() if isinstance(extend, str) else ''
        self.gw = ''
        if ext.startswith('http'):
            self.gw = ext.rstrip('/')
        elif ext.startswith('{'):
            try:
                self.gw = str(json.loads(ext).get('gw') or '').rstrip('/')
            except Exception:
                self.gw = ''
        self.session = requests.Session()
        self.session.headers.update(self.headers)
        self.host = 'https://zh.xhsocial.com' if self.gw else self.gethost()
        self.session.headers['referer'] = f'{self.host}/'

    def _gw_url(self, path, url):
        return '%s%s?u=%s' % (self.gw, path, quote(str(url), safe=''))

    def _pic(self, url):
        if url and self.gw:
            return self._gw_url('/img', url)
        return url

    def _media(self, url):
        # 上游 master 只给 AV1（.av1.mp4.m3u8），部分盒子解不了 → 换同一路径的 H.264 master。
        if url and '.av1.' in url:
            url = url.replace('.av1.', '.h264.', 1)
        if url and self.gw:
            return self._gw_url('/hls', url)
        return url

    def getName(self):
        return 'xHamster'

    def isVideoFormat(self, url):
        u = (url or '').lower()
        return '.m3u8' in u or '.mp4' in u

    def manualVideoCheck(self):
        return False

    def destroy(self):
        pass

    def homeContent(self, filter):
        result = {}
        cateManual = {
            "4K": "/4k",
            "国产": "two_click_/categories/chinese",
            "最新": "/newest",
            "最佳": "/best",
            "频道": "/channels",
            "类别": "/categories",
            "明星": "/pornstars"
        }
        classes = []
        filters = {}
        for k in cateManual:
            classes.append({
                'type_name': k,
                'type_id': cateManual[k]
            })
            if k != '4K':
                filters[cateManual[k]] = [{'key': 'type', 'name': '类型', 'value': [{'n': '4K', 'v': '/4k'}]}]
        result['class'] = classes
        result['filters'] = filters
        return result

    def homeVideoContent(self):
        data = self.getpq()
        vlist = self._list_from_json()
        if not vlist:
            vlist = self.getlist(data(".thumb-list--sidebar .thumb-list__item"))
        return {'list': vlist}

    def categoryContent(self, tid, pg, filter, extend):
        extend = extend if isinstance(extend, dict) else {}
        try:
            pg = int(pg or 1)
        except Exception:
            pg = 1
        vdata = []
        result = {}
        result['page'] = pg
        result['pagecount'] = 9999
        result['limit'] = 90
        result['total'] = 999999
        if tid in ['/4k', '/newest', '/best'] or 'two_click_' in tid:
            if 'two_click_' in tid:
                tid = tid.split('click_')[-1]
            data = self.getpq(f'{tid}{extend.get("type", "")}/{pg}')
            vdata = self._list_from_json()
            if not vdata:
                vdata = self.getlist(data(".thumb-list--sidebar .thumb-list__item"))
        elif tid == '/channels':
            data = self.getpq(f'{tid}/{pg}')
            for i in self._channels(self.getjsdata(data)):
                vdata.append({
                    'vod_id': "two_click_" + str(i.get('channelURL') or ''),
                    'vod_name': i.get('channelName'),
                    'vod_pic': self._pic(i.get('siteLogoURL')),
                    'vod_year': f'videos:{i.get("videoCount")}',
                    'vod_tag': 'folder',
                    'vod_remarks': f'subscribers:{((i.get("subscriptionModel") or {}).get("subscribers"))}',
                    'style': {'ratio': 1.33, 'type': 'rect'}
                })
        elif tid == '/categories':
            result['pagecount'] = pg
            data = self.getpq(tid)
            self.cdata = self.getjsdata(data)
            for i in self._categories(self.cdata):
                vdata.append({
                    'vod_id': "one_click_" + str(i.get('id')),
                    'vod_name': i.get('name'),
                    'vod_pic': '',
                    'vod_tag': 'folder',
                    'style': {'ratio': 1.33, 'type': 'rect'}
                })
        elif tid == '/pornstars':
            data = self.getpq(f'{tid}/{pg}')
            for i in self._pornstars(self.getjsdata(data)):
                vdata.append({
                    'vod_id': "two_click_" + str(i.get('pageURL') or ''),
                    'vod_name': i.get('name'),
                    'vod_pic': self._pic(i.get('imageThumbUrl')),
                    'vod_remarks': i.get('translatedCountryName'),
                    'vod_tag': 'folder',
                    'style': {'ratio': 1.33, 'type': 'rect'}
                })
        elif 'one_click_' in tid:
            result['pagecount'] = pg
            key = tid.split('click_', 1)[-1]
            if not getattr(self, 'cdata', None):
                self.cdata = self.getjsdata(self.getpq('/categories'))
            for i in self._categories(self.cdata):
                if str(i.get('id')) == str(key):
                    for j in i.get('items') or []:
                        vdata.append({
                            'vod_id': "two_click_" + str(j.get('url') or ''),
                            'vod_name': j.get('name'),
                            'vod_pic': self._pic(j.get('thumb')),
                            'vod_tag': 'folder',
                            'style': {'ratio': 1.33, 'type': 'rect'}
                        })
        result['list'] = vdata
        return result

    def detailContent(self, ids):
        page_url = str(ids[0])
        if not page_url.startswith('http'):
            page_url = self.host + page_url
        data = self.getpq(page_url)
        link = data('link[rel="preload"][as="fetch"]').attr('href')
        if not link:
            for m in re.finditer(r'<link[^>]+>', self._last_text or ''):
                tag = m.group(0)
                if 'preload' in tag and '.m3u8' in tag:
                    mm = re.search(r'href=["\']([^"\']+\.m3u8[^"\']*)["\']', tag)
                    if mm:
                        link = mm.group(1)
                        break
        if link and '.av1.' in link:
            link = link.replace('.av1.', '.h264.', 1)
        if link:
            ggggx = f"爱优腾$666_{self._media(link)}"
        else:
            ggggx = f"嗅探${page_url}"
        vn = data('meta[property="og:title"]').attr('content')
        dtext = data('#video-tags-list-container')
        href = dtext('a').attr('href')
        title = dtext('span[class*="body-bold-"]').eq(0).text()
        pdtitle = ''
        if href and title:
            pdtitle = '[a=cr:' + json.dumps({'id': 'two_click_' + href, 'name': title}) + '/]' + title + '[/a]'
        vod = {
            'vod_id': page_url,
            'vod_name': vn,
            'vod_pic': self._pic(data('meta[property="og:image"]').attr('content') or ''),
            'vod_director': pdtitle,
            'vod_remarks': data('.rb-new__info').text(),
            'vod_play_from': '播放',
            'vod_play_url': ggggx
        }
        return {'list': [vod]}

    def searchContent(self, key, quick=False, pg=1, *args, **kwargs):
        try:
            pg = int(pg or 1)
        except Exception:
            pg = 1
        data = self.getpq(f'/search/{quote(str(key).strip(), safe="")}?page={pg}')
        vlist = self._list_from_json()
        if not vlist:
            vlist = self.getlist(data(".thumb-list--sidebar .thumb-list__item"))
        return {
            'list': vlist,
            'page': pg,
            'pagecount': pg + 1 if vlist else pg,
            'limit': len(vlist),
            'total': 999999
        }

    def playerContent(self, flag, id, vipFlags):
        p, url = 1, id
        headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/109.0.5410.0 Safari/537.36',
            'origin': self.host,
            'referer': f'{self.host}/',
        }
        if '$' in id and id.startswith('爱优腾$'):
            id = id.split('$', 1)[1]
        if id.startswith("666_"):
            p, url = 0, id[4:]
        return {'parse': p, 'url': url, 'header': headers}

    def localProxy(self, param):
        return [404, 'text/plain', '']

    def gethost(self):
        for base in self.HOSTS:
            try:
                r = requests.get(f'{base}/', headers=self.headers, timeout=(4, 12), verify=False, allow_redirects=True)
                if r.status_code == 200 and ('thumb-list' in r.text or 'xhcdn' in r.text):
                    u = urlparse(r.url)
                    return f'{u.scheme}://{u.netloc}'
            except Exception:
                continue
        return 'https://zh.xhsocial.com'

    def getpq(self, path='', timeout=(5, 25)):
        h = '' if str(path).startswith('http') else self.host
        url = f'{h}{path}'
        if self.gw:
            url = self._gw_url('/page', url)
        response = self.session.get(url, timeout=timeout, verify=False, allow_redirects=True)
        if not response.encoding or response.encoding.lower() in ('iso-8859-1', 'ascii'):
            response.encoding = response.apparent_encoding or 'utf-8'
        self._last_text = response.text
        return pq(response.text)

    def getlist(self, data):
        vlist = []
        for i in data.items():
            vlist.append({
                'vod_id': i('.role-pop').attr('href'),
                'vod_name': i('.video-thumb-info a').text(),
                'vod_pic': self._pic(i('.role-pop img').attr('src')),
                'vod_year': (i('.video-thumb-info .video-thumb-views').text() or '').split(' ')[0],
                'vod_remarks': i('.role-pop div[data-role="video-duration"]').text(),
                'style': {'ratio': 1.33, 'type': 'rect'}
            })
        return vlist

    def getjsdata(self, data):
        j = self._initials()
        if j:
            return j
        vhtml = data("script[id='initials-script']").text()
        return json.loads(vhtml.split('initials=', 1)[-1].rstrip().rstrip(';'))

    # 列表数据优先读页面内嵌的 window.initials JSON：服务端 HTML 里很多条目是骨架屏占位
    # （只有 <div class="... thumb-list__item"> 没有标题/封面），JSON 里字段齐全。
    def _initials(self):
        txt = self._last_text or ''
        i = txt.find('window.initials')
        if i >= 0:
            i = txt.find('=', i) + 1
        else:
            i = txt.find('initials=')
            if i < 0:
                return {}
            i += len('initials=')
        while i < len(txt) and txt[i] in ' \r\n\t':
            i += 1
        if i >= len(txt) or txt[i] != '{':
            return {}
        depth, in_str, esc, quote_ch = 0, False, False, ''
        j = i
        n = len(txt)
        while j < n:
            c = txt[j]
            if in_str:
                if esc:
                    esc = False
                elif c == '\\':
                    esc = True
                elif c == quote_ch:
                    in_str = False
            else:
                if c == '"' or c == "'":
                    in_str, quote_ch = True, c
                elif c == '{':
                    depth += 1
                elif c == '}':
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(txt[i:j + 1])
                        except Exception:
                            return {}
            j += 1
        return {}

    def _fmt_duration(self, sec):
        try:
            sec = int(sec)
        except Exception:
            return ''
        if sec <= 0:
            return ''
        h, r = divmod(sec, 3600)
        m, s = divmod(r, 60)
        return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'

    def _videos(self, j):
        if not isinstance(j, dict):
            return []
        lp = j.get('layoutPage') if isinstance(j.get('layoutPage'), dict) else {}
        cands = []
        for src in (lp, j):
            vlp = src.get('videoListProps')
            if isinstance(vlp, dict):
                cands.append(vlp.get('videoThumbProps'))
            sr = src.get('searchResult')
            if isinstance(sr, dict):
                cands.append(sr.get('videoThumbProps'))
            tv = src.get('trendingVideoListProps')
            if isinstance(tv, dict):
                cands.append(tv.get('videoThumbProps'))
        for c in cands:
            if c:
                return c
        return []

    def _list_from_json(self):
        try:
            j = self._initials()
        except Exception:
            return []
        vlist = []
        for it in self._videos(j):
            try:
                pic = it.get('thumbURL') or it.get('imageURL') or ''
                views = it.get('views')
                vlist.append({
                    'vod_id': it.get('pageURL') or '',
                    'vod_name': it.get('title') or '',
                    'vod_pic': self._pic(pic),
                    'vod_year': str(views) if views else '',
                    'vod_remarks': self._fmt_duration(it.get('duration')),
                    'style': {'ratio': 1.33, 'type': 'rect'}
                })
            except Exception:
                continue
        return vlist

    def _channels(self, j):
        lp = j.get('layoutPage') or {}
        return lp.get('channels') or j.get('channels') or []

    def _categories(self, j):
        lp = j.get('layoutPage') or {}
        popular = (lp.get('store') or {}).get('popular') or lp.get('popular') or {}
        return popular.get('assignable') or []

    def _pornstars(self, j):
        lp = j.get('layoutPage') or {}
        props = lp.get('pornstarListProps') or ((j.get('pagesPornstarsComponent') or {}).get('pornstarListProps') or {})
        return props.get('pornstars') or []
