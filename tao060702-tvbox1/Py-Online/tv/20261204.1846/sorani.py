# -*- coding: utf-8 -*-
# 青空次元 (sorani.net) — TVBox / FongMi Python 蜘蛛
#
# 站点是 SvelteKit 动漫站，官方源为 HLS(m3u8) 在线流，不是网盘，不需要转存/扫码。
# 页面里内嵌 PUBLIC_API_BASE，默认：
#   https://api.sorani.cc/sorani-cms
#
# 接口：
#   GET /api/video?page=&size=24&categoryId=&keyword=&year=&status=&sortMode=&sortDesc=
#        -> {records,total,size,current,pages}
#   GET /api/video/latest?limit=24              -> [record]
#   GET /api/video/free?limit=100               -> [record]（免费观看）
#   GET /api/video?weeklySchedule=true&sizePerDay=20 -> {buckets:{"1":[...]}}
#   GET /api/video/{id}                         -> record + episodes[]
#   GET /api/video/{id}/play-lines              -> [{code,name,...}]
#   GET /api/video/episode/{episodeId}/play?lineCode=anime_jp_m3u8
#        -> {canPlay,playUrl,hls,message}
#
# 播放：
#   接口返回 m3u8（AES-128）。m3u8、分片、key 都校验
#   Referer=https://www.sorani.net/ ，所以把 Referer/Origin 放进
#   playerContent 的 header，交给 ExoPlayer 直连；不额外走本地代理，
#   省盒子内存，起播也最快。
#
# 账号（重要）：
#   站点约九成内容是「登录可见」（level=3），免费注册（QQ/163 邮箱）即可看，
#   不需要 VIP。登录接口有验证码，脚本不做自动登录，改为读取浏览器里的 token：
#     1. 电脑浏览器打开 https://www.sorani.net 注册并登录；
#     2. F12 -> Console 执行：
#          localStorage.getItem('sorani_auth_token')
#     3. 复制输出的整段 JSON，填到本源的 ext，例如：
#          {"token":"eyJ...","refresh":"eyJ..."}
#        也可以把整段 JSON 原样粘进 ext（脚本自动取 accessToken/refreshToken）；
#        只填 accessToken 也行： ext 直接写 token=eyJ...
#   免费观看（level=0）的片子不需要 token。
#   注意：refreshToken 是一次性的，每次刷新都会换新的，旧的立即作废。
#   脚本刷新成功后会把新 token 写到本机（FongMi 私有目录），下次启动优先用
#   较新的那份，所以正常情况下填一次就够了；如果重新登录了站点，把新的整段
#   JSON 再填回 ext 即可（新的过期时间更晚，会自动覆盖旧的）。
#
# ext 其它可选项（JSON 或 token=...&refresh=... 形式都支持）：
#   api=https://api.sorani.cc/sorani-cms   接口地址（默认自动发现）
#   site=https://www.sorani.net            站点地址（Referer/Origin）
#   line=anime_jp_m3u8                     默认线路 code
#
# 说明：
#   - 列表/搜索/详情全走官方 JSON 接口，不解析网页，快；
#   - 播放失败自动重试；限流会等一会儿再试；登录过期自动刷新一次；
#   - 只收站点官方 HLS 线路，不含磁力/网盘；
#   - 若盒子播放器不支持 playerContent 的 header，可在播放器设置里打开
#     ExoPlayer（影视默认就是），否则 m3u8 会 403。

import base64
import json
import os
import re
import tempfile
import time
import urllib.parse

import requests
from base.spider import Spider

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

DEFAULT_API = 'https://api.sorani.cc/sorani-cms'
DEFAULT_SITE = 'https://www.sorani.net'
DEFAULT_LINE = 'anime_jp_m3u8'
TOKEN_FILE = 'sorani_token.json'

# 本副本已内置一份登录凭证（access 到 2026-12-05 10:22，refresh 到 2026-12-11）。
# ext 里填了新 token 会优先用 ext；不想内置就把下面两行清空。
# 注意：这等于把账号凭证写进了文件，别把本文件发给别人。
DEFAULT_TOKEN = ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJuYW5uYW4iLCJjcmVhdGVkIjoxNzk2Mzc5NzIyODcxLCJ0b2tl'
                 'bkZhbWlseSI6IjEzMGIwZTU0LTliOTctNDVhOS04ZmE2LWJlYWY4YjNiYzQ4MyIsInRva2VuQ2xpZW50Ijoi'
                 'ZnJvbnQiLCJ0b2tlblR5cGUiOiJhY2Nlc3MiLCJ1c2VySWQiOjgwMzk3LCJqdGkiOiJhZDg2MDQ5YS0xMGVl'
                 'LTRmYTctYTE0My1lYTIwNjhmNjc2OWQiLCJpYXQiOjE3OTYzNzk3MjIsImV4cCI6MTc5NjQ2NjEyMn0.ZtqH'
                 '0wuNzWdAnG2PJ3LqE4ERd8Y4e-kyJ0z-pcYKWM8')
DEFAULT_REFRESH = ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJuYW5uYW4iLCJjcmVhdGVkIjoxNzk2Mzc5NzIyODcxLCJ0b2tl'
                   'bkZhbWlseSI6IjEzMGIwZTU0LTliOTctNDVhOS04ZmE2LWJlYWY4YjNiYzQ4MyIsInRva2VuQ2xpZW50Ijoi'
                   'ZnJvbnQiLCJ0b2tlblR5cGUiOiJyZWZyZXNoIiwidXNlcklkIjo4MDM5NywianRpIjoiZmIxMTdjMmEtYjJm'
                   'Yy00MjJjLTlkYzgtMjU5MTdhOWI0ZmE5IiwiaWF0IjoxNzk2Mzc5NzIyLCJleHAiOjE3OTY5ODQ1MjJ9.ZvPT'
                   'kiOWMf_IpQ7V2ywODoswq1tlDEMnYZbdF_3BTHk')

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')

PAGE = 24
TIMEOUT = 10
LIST_TTL = 120
DETAIL_TTL = 300
PLAY_TTL = 120

VIDEO_RE = re.compile(r'\.(m3u8|mp4|mkv|flv|ts|mov|m4v|webm)(?:[?#]|$)', re.I)
API_RE = re.compile(r'PUBLIC_API_BASE"\s*:\s*"([^"]+)"')
WEEKDAYS = {'1': '周一', '2': '周二', '3': '周三', '4': '周四',
            '5': '周五', '6': '周六', '7': '周日'}


def _t(value):
    return '' if value is None else str(value).strip()


def _num(value):
    try:
        return int(float(value))
    except Exception:
        return 0


def _b64e(text):
    raw = _t(text).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64d(text):
    text = _t(text)
    if not text:
        return ''
    try:
        text += '=' * (-len(text) % 4)
        return base64.urlsafe_b64decode(text.encode('ascii')).decode('utf-8', 'ignore')
    except Exception:
        return ''


def _safe(text):
    return re.sub(r'[\r\n]+', ' ', _t(text)).replace('$', '＄').replace('#', '＃')


def _records(data):
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get('records')
    else:
        rows = None
    if not isinstance(rows, list):
        return []
    return [x for x in rows if isinstance(x, dict) and x.get('enable') is not False]


class Spider(Spider):
    def __init__(self):
        self.s = None
        self.api = DEFAULT_API
        self.site = DEFAULT_SITE
        self.token = ''
        self.refresh = ''
        self.line = DEFAULT_LINE
        self._list = {}
        self._detail = {}
        self._play = {}
        self._discovered = False
        self._refreshing = False
        self._auth_dead = False
        self._tk_saved = ('', '')

    # ---------------------------------------------------------- init

    @staticmethod
    def _cfg(extend):
        """兼容 JSON / a=b&c=d / 纯 token / 浏览器 localStorage 整段 JSON。"""
        out = {}
        if isinstance(extend, dict):
            out = dict(extend)
        else:
            raw = _t(extend)
            if raw.startswith('{'):
                try:
                    obj = json.loads(raw)
                    out = obj if isinstance(obj, dict) else {}
                except Exception:
                    out = {}
            elif '=' in raw and not raw.startswith('eyJ'):
                try:
                    out = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
                except Exception:
                    out = {}
            elif raw:
                out = {'token': raw}

        token = _t(out.get('token') or out.get('accessToken') or
                   out.get('access_token') or out.get('auth'))
        refresh = _t(out.get('refresh') or out.get('refreshToken') or
                     out.get('refresh_token'))
        if token.startswith('{'):
            try:
                blob = json.loads(token)
                token = _t(blob.get('accessToken') or blob.get('token'))
                refresh = refresh or _t(blob.get('refreshToken'))
            except Exception:
                pass
        return {
            'token': token,
            'refresh': refresh,
            'api': _t(out.get('api')),
            'site': _t(out.get('site')),
            'line': _t(out.get('line')),
        }

    # ---------------------------------------------------- token 持久化

    @staticmethod
    def _jwt_exp(tok):
        try:
            p = tok.split('.')[1]
            p += '=' * (-len(p) % 4)
            return int(json.loads(base64.urlsafe_b64decode(p)).get('exp') or 0)
        except Exception:
            return 0

    def _token_paths(self):
        paths = []
        try:
            act = self.getActivity()
            if act is not None:
                d = str(act.getFilesDir().getAbsolutePath())
                if d:
                    paths.append(os.path.join(d, TOKEN_FILE))
        except Exception:
            pass
        for d in (os.path.expanduser('~'), os.getcwd(), tempfile.gettempdir()):
            try:
                if d:
                    p = os.path.join(d, TOKEN_FILE)
                    if p not in paths:
                        paths.append(p)
            except Exception:
                continue
        return paths

    def _load_token(self):
        for p in self._token_paths():
            try:
                if os.path.isfile(p):
                    with open(p, 'r', encoding='utf-8') as f:
                        obj = json.load(f)
                    token = _t(obj.get('token'))
                    refresh = _t(obj.get('refresh'))
                    if token or refresh:
                        return token, refresh
            except Exception:
                continue
        return '', ''

    def _save_token(self):
        if not (self.token or self.refresh):
            return
        blob = json.dumps({'token': self.token, 'refresh': self.refresh})
        for p in self._token_paths():
            try:
                with open(p, 'w', encoding='utf-8') as f:
                    f.write(blob)
                self._tk_saved = (self.token, self.refresh)
                return
            except Exception:
                continue

    def init(self, extend=''):
        cfg = self._cfg(extend)
        self.api = (cfg['api'] or DEFAULT_API).rstrip('/')
        self.site = (cfg['site'] or DEFAULT_SITE).rstrip('/')
        token, refresh = cfg['token'] or DEFAULT_TOKEN, cfg['refresh'] or DEFAULT_REFRESH
        saved_t, saved_r = self._load_token()
        if self._jwt_exp(saved_r or saved_t) > self._jwt_exp(refresh or token):
            token, refresh = saved_t or token, saved_r or refresh
        else:
            token, refresh = token or saved_t, refresh or saved_r
        self.token, self.refresh = token, refresh
        self._tk_saved = (saved_t, saved_r)
        self._auth_dead = False
        if (self.token, self.refresh) != (saved_t, saved_r):
            self._save_token()
        self.line = cfg['line'] or DEFAULT_LINE

        self.s = requests.Session()
        try:
            self.s.trust_env = False
            self.s.verify = False
        except Exception:
            pass
        try:
            adapter = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=16, max_retries=0)
            self.s.mount('https://', adapter)
            self.s.mount('http://', adapter)
        except Exception:
            pass
        try:
            super().init(extend)
        except Exception:
            pass

    # ---------------------------------------------------------- http

    def _headers(self, auth=False, origin=False):
        head = {
            'User-Agent': UA,
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        }
        if origin:
            head['Origin'] = self.site
            head['Referer'] = self.site + '/'
        if auth and self.token:
            head['Authorization'] = 'Bearer ' + self.token
        return head

    def _discover(self):
        if self._discovered:
            return False
        self._discovered = True
        try:
            r = self.s.get(self.site + '/', headers={'User-Agent': UA}, timeout=8)
            m = API_RE.search(r.text or '')
            if m:
                api = m.group(1).replace('\\/', '/').replace('\\u002F', '/').strip().rstrip('/')
                if api.startswith('http') and api != self.api:
                    self.api = api
                    return True
        except Exception:
            pass
        return False

    def _get_json(self, path, params=None, timeout=TIMEOUT, auth=False,
                  origin=False, retries=2):
        url = self.api + path
        last = None
        for attempt in range(retries + 1):
            try:
                r = self.s.get(url, params=params, headers=self._headers(auth, origin),
                               timeout=timeout)
                if r.status_code == 404 and self._discover():
                    url = self.api + path
                    continue
                r.raise_for_status()
                data = r.json()
                code = data.get('code')
                if (code is not None and code != 200) or data.get('success') is False:
                    raise RuntimeError(_t(data.get('message') or data.get('msg') or '接口错误'))
                return data.get('data')
            except Exception as exc:
                last = exc
                if isinstance(exc, requests.HTTPError) and exc.response is not None:
                    if exc.response.status_code in (401, 403):
                        break
                if attempt < retries:
                    time.sleep(0.25 * (attempt + 1))
        raise last

    def _refresh(self):
        if not self.refresh or self._refreshing or self._auth_dead:
            return False
        self._refreshing = True
        try:
            r = self.s.post(self.api + '/api/auth/refresh', headers={
                'User-Agent': UA,
                'Accept': 'application/json, text/plain, */*',
                'Authorization': 'Bearer ' + self.refresh,
                'Origin': self.site,
                'Referer': self.site + '/',
            }, timeout=10)
            if r.status_code in (401, 403):
                self._auth_dead = True
                return False
            r.raise_for_status()
            body = r.json()
            if body.get('code') not in (None, 200) or body.get('success') is False:
                if body.get('code') in (401, 403):
                    self._auth_dead = True
                return False
            data = body.get('data') or {}
            token = _t(data.get('token') or data.get('accessToken'))
            if token:
                self.token = token
                self.refresh = _t(data.get('refreshToken')) or self.refresh
                self._auth_dead = False
                self._play.clear()
                self._save_token()
                return True
        except Exception:
            pass
        finally:
            self._refreshing = False
        return False

    # ---------------------------------------------------------- list

    @staticmethod
    def _vod(item, remark=''):
        vid = _t(item.get('id'))
        name = _t(item.get('title'))
        pic = _t(item.get('cover') or item.get('coverSmall') or item.get('coverLarge'))
        level = _num(item.get('level'))
        mark = _t(item.get('latestEpisodeLabel'))
        if level == 0:
            mark = (mark + ' · 免费') if mark else '免费'
        if remark:
            mark = (remark + ' · ' + mark) if mark else remark
        return {
            'vod_id': '%s|%s|%s' % (vid, _b64e(name), _b64e(pic)),
            'vod_name': name or '未命名',
            'vod_pic': pic,
            'vod_remarks': mark,
            'vod_year': _t(item.get('year')),
            'vod_area': _t(item.get('area')),
            'type_name': _t(item.get('categoryName')),
        }

    def _list_api(self, params, timeout=TIMEOUT):
        key = json.dumps(params, ensure_ascii=False, sort_keys=True)
        now = time.time()
        hit = self._list.get(key)
        if hit and hit[0] > now:
            return hit[1]
        data = self._get_json('/api/video', params, timeout=timeout)
        self._list[key] = (now + LIST_TTL, data)
        if len(self._list) > 200:
            for old in list(self._list.keys())[:100]:
                self._list.pop(old, None)
        return data

    def _free_list(self):
        now = time.time()
        hit = self._list.get('free')
        if hit and hit[0] > now:
            return hit[1]
        data = self._get_json('/api/video/free', {'limit': 100}, timeout=12)
        rows = _records(data)
        self._list['free'] = (now + LIST_TTL, rows)
        return rows

    def _schedule(self):
        now = time.time()
        hit = self._list.get('schedule')
        if hit and hit[0] > now:
            return hit[1]
        data = self._get_json('/api/video', {'weeklySchedule': 'true', 'sizePerDay': 24}, timeout=12)
        buckets = data.get('buckets') if isinstance(data, dict) else {}
        rows = []
        if isinstance(buckets, dict):
            for day in ('1', '2', '3', '4', '5', '6', '7'):
                for item in buckets.get(day) or []:
                    if isinstance(item, dict):
                        rows.append((item, WEEKDAYS.get(day, '')))
        self._list['schedule'] = (now + LIST_TTL, rows)
        return rows

    # ---------------------------------------------------------- entries

    def getName(self):
        return '青空次元'

    def isVideoFormat(self, url):
        return bool(VIDEO_RE.search(_t(url)))

    def manualVideoCheck(self):
        return False

    def homeContent(self, filter):
        classes = [
            ('latest', '最新更新'),
            ('hot', '热门'),
            ('rank', '高分'),
            ('free', '免费观看'),
            ('cat1', 'TV番剧'),
            ('cat2', '剧场动画'),
            ('cat5', '特摄剧场'),
            ('cat7', '国漫'),
            ('schedule', '新番放送表'),
        ]
        result = {'class': [{'type_id': k, 'type_name': n} for k, n in classes]}
        if filter:
            start_year = max(time.localtime().tm_year, 2026)
            filters = [
                {'key': 'year', 'name': '年份',
                 'value': [{'n': '全部', 'v': ''}] +
                          [{'n': str(y), 'v': str(y)}
                           for y in range(start_year, 1989, -1)]},
                {'key': 'status', 'name': '状态',
                 'value': [{'n': '全部', 'v': ''}, {'n': '连载中', 'v': '0'},
                           {'n': '已完结', 'v': '1'}]},
                {'key': 'sort', 'name': '排序',
                 'value': [{'n': '最新', 'v': 'latest'}, {'n': '最热', 'v': 'trending'},
                           {'n': '评分', 'v': 'rating'}]},
            ]
            result['filters'] = {
                k: [{'key': f['key'], 'name': f['name'],
                     'value': [dict(v) for v in f['value']]} for f in filters]
                for k in ('latest', 'hot', 'rank', 'cat1', 'cat2', 'cat5', 'cat7')
            }
        return result

    def homeVideoContent(self):
        try:
            rows = _records(self._get_json('/api/video/latest', {'limit': PAGE}, timeout=12))
        except Exception:
            rows = []
        return {'list': [self._vod(x) for x in rows]}

    def categoryContent(self, tid, pg, filter, extend):
        tid = _t(tid)
        page = max(1, _num(pg) or 1)
        if isinstance(extend, str):
            try:
                extend = json.loads(extend) if extend else {}
            except Exception:
                extend = {}
        if not isinstance(extend, dict):
            extend = {}

        if tid == 'free':
            rows = self._free_list()
            out = [self._vod(x) for x in rows]
            return {'page': 1, 'pagecount': 1, 'limit': len(out),
                    'total': len(out), 'list': out}

        if tid == 'schedule':
            rows = self._schedule()
            out = [self._vod(x, mark) for x, mark in rows]
            return {'page': 1, 'pagecount': 1, 'limit': len(out),
                    'total': len(out), 'list': out}

        params = {'page': page, 'size': PAGE, 'enabled': 'true'}
        if tid.startswith('cat'):
            cat = re.sub(r'\D', '', tid)
            if cat:
                params['categoryId'] = cat
        default_sort = 'rating' if tid == 'rank' else ('trending' if tid == 'hot' else 'latest')
        sort = _t(extend.get('sort')) or default_sort
        if sort not in ('latest', 'trending', 'rating'):
            sort = default_sort
        params['sortMode'] = sort
        params['sortDesc'] = 'true'
        year = _t(extend.get('year'))
        if year and year not in ('all', '全部'):
            params['year'] = year
        status = _t(extend.get('status'))
        if status in ('0', '1'):
            params['status'] = status

        try:
            data = self._list_api(params, timeout=12)
        except Exception:
            data = {}
        rows = _records(data)
        pages = _num(data.get('pages')) if isinstance(data, dict) else 0
        pages = max(pages, page if rows else 1)
        total = _num(data.get('total')) if isinstance(data, dict) else 0
        return {'page': page, 'pagecount': pages, 'limit': PAGE,
                'total': total or len(rows), 'list': [self._vod(x) for x in rows]}

    def searchContent(self, key, quick, pg='1'):
        word = _t(key)
        page = max(1, _num(pg) or 1)
        if not word:
            return {'page': 1, 'pagecount': 1, 'limit': 0, 'total': 0, 'list': []}
        try:
            data = self._get_json('/api/video', {
                'page': page, 'size': PAGE, 'keyword': word,
                'sortMode': 'relevance_popular', 'enabled': 'true',
            }, timeout=12)
        except Exception:
            data = {}
        rows = _records(data)
        pages = _num(data.get('pages')) if isinstance(data, dict) else 0
        pages = max(pages, page if rows else 1)
        total = _num(data.get('total')) if isinstance(data, dict) else 0
        return {'page': page, 'pagecount': pages, 'limit': PAGE,
                'total': total or len(rows), 'list': [self._vod(x) for x in rows]}

    # ---------------------------------------------------------- detail

    @staticmethod
    def _none(raw, name, pic, why):
        return {
            'vod_id': raw,
            'vod_name': name or '未命名',
            'vod_pic': pic or '',
            'vod_content': why,
            'vod_play_from': '提示',
            'vod_play_url': (why or '没有可用资源') + '$none',
        }

    def _detail_one(self, raw):
        parts = _t(raw).split('|')
        vid = parts[0] if parts else ''
        name = _b64d(parts[1]) if len(parts) > 1 else ''
        pic = _b64d(parts[2]) if len(parts) > 2 else ''
        if not vid:
            return self._none(raw, name, pic, '资源 id 为空')

        now = time.time()
        hit = self._detail.get(vid)
        if hit and hit[0] > now:
            return hit[1]

        data = None
        lines = None
        try:
            data = self._get_json('/api/video/%s' % urllib.parse.quote(vid), timeout=12)
        except Exception:
            data = None
        try:
            lines = self._get_json('/api/video/%s/play-lines' % urllib.parse.quote(vid), timeout=10)
        except Exception:
            lines = None

        if not isinstance(data, dict) or not _t(data.get('id')):
            return self._none(raw, name, pic, '详情接口请求失败，稍后重试')

        title = _t(data.get('title')) or name
        cover = _t(data.get('coverLarge') or data.get('cover') or data.get('coverOg')) or pic
        level = _num(data.get('level'))
        level_text = _t(data.get('levelText'))

        episodes = []
        for ep in data.get('episodes') or []:
            if not isinstance(ep, dict):
                continue
            if ep.get('enabled') is False or ep.get('enable') is False:
                continue
            if _num(ep.get('episodeId')) <= 0:
                continue
            episodes.append(ep)
        episodes.sort(key=lambda e: _num(e.get('episodeOrder')) or 0)
        single = len(episodes) == 1

        def ep_name(ep):
            label = _t(ep.get('episodeLabel')) or _t(ep.get('title'))
            if not label:
                label = '第%s集' % (_num(ep.get('episodeOrder')) or 1)
            if single and not re.match(r'^(第|正片|EP|Ep|ep)', label):
                label = '正片'
            return _safe(label)

        play_lines = []
        if isinstance(lines, list):
            seen = set()
            for line in lines:
                if not isinstance(line, dict) or line.get('enable') is False:
                    continue
                code = _t(line.get('code'))
                if not code or code in seen:
                    continue
                seen.add(code)
                play_lines.append((code, _t(line.get('name')) or '青空次元'))
        if not play_lines:
            play_lines = [(self.line, '青空次元')]

        froms = []
        groups = []
        if episodes:
            for code, line_name in play_lines:
                label = _safe(line_name)
                if level > 0 and not self.token:
                    label += '·需登录'
                froms.append(label)
                groups.append('#'.join(
                    '%s$%s|%s' % (ep_name(ep), _num(ep.get('episodeId')), code)
                    for ep in episodes))
        else:
            froms = ['提示']
            groups = ['暂无剧集$none']

        alias = _t(data.get('alias'))
        tags = data.get('tagList') or data.get('tags') or []
        if isinstance(tags, str):
            tags = [x.strip() for x in tags.split(',') if x.strip()]
        actors = data.get('actors') or []
        names = []
        if isinstance(actors, list):
            for actor in actors:
                if isinstance(actor, dict):
                    actor_name = _t(actor.get('actorName'))
                else:
                    actor_name = _t(actor)
                if actor_name:
                    names.append(actor_name)
        rating = data.get('rating') or data.get('bangumiRating') or data.get('score')
        rating_text = ''
        try:
            value = float(rating)
            if value > 0:
                rating_text = ('%.1f' % value)
        except Exception:
            pass

        extra = []
        if alias:
            extra.append('别名：' + alias)
        area_line = ' / '.join(x for x in (_t(data.get('year')), _t(data.get('area'))) if x)
        if area_line:
            extra.append('年份地区：' + area_line)
        if _t(data.get('director')):
            extra.append('导演：' + _t(data.get('director')))
        if names:
            extra.append('声优：' + '、'.join(names[:20]))
        if rating_text:
            extra.append('评分：' + rating_text)
        if tags:
            extra.append('标签：' + '、'.join(_t(x) for x in tags[:12]))
        if level_text:
            extra.append('观看权限：' + level_text)
        if level > 0:
            if self.token:
                extra.append('登录状态：已配置 token')
            else:
                extra.append('提示：本片需要登录（免费注册即可），'
                             '请在源 ext 里配置 token；方法见脚本头部说明。')
        summary = _t(data.get('summary'))
        content = summary
        if extra:
            content = (content + '\n\n' if content else '') + '\n'.join(extra)

        remark = _t(data.get('latestEpisodeLabel')) or level_text
        if level == 0:
            remark = (remark + ' · 免费') if remark else '免费'

        vod = {
            'vod_id': raw,
            'vod_name': title or '未命名',
            'vod_pic': cover,
            'vod_year': _t(data.get('year')),
            'vod_area': _t(data.get('area')),
            'vod_remarks': remark,
            'vod_director': _t(data.get('director')),
            'vod_actor': '、'.join(names[:30]),
            'vod_content': content,
            'vod_score': rating_text,
            'vod_play_from': '$$$'.join(froms),
            'vod_play_url': '$$$'.join(groups),
        }
        self._detail[vid] = (now + DETAIL_TTL, vod)
        if len(self._detail) > 120:
            for old in list(self._detail.keys())[:60]:
                self._detail.pop(old, None)
        return vod

    def detailContent(self, ids):
        if not isinstance(ids, (list, tuple)):
            ids = [ids]
        out = []
        for raw in ids:
            raw = _t(raw)
            if not raw:
                continue
            try:
                out.append(self._detail_one(raw))
            except Exception:
                out.append(self._none(raw, '', '', '解析出错'))
        return {'list': out}

    # ---------------------------------------------------------- play

    def _play_headers(self):
        return {
            'User-Agent': UA,
            'Referer': self.site + '/',
            'Origin': self.site,
            'Accept': '*/*',
        }

    def _play_api(self, episode, line):
        params = {'lineCode': line} if line else None
        try:
            data = self._get_json('/api/video/episode/%s/play' % episode, params=params,
                                  timeout=12, auth=True, origin=True, retries=1)
            return data if isinstance(data, dict) else {}
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if status in (401, 403) and self.refresh and not self._auth_dead and self._refresh():
                data = self._get_json('/api/video/episode/%s/play' % episode,
                                      params=params, timeout=12, auth=True,
                                      origin=True, retries=0)
                return data if isinstance(data, dict) else {}
            raise

    def playerContent(self, flag, id, vipFlags):
        pid = _t(id)
        if '$' in pid:
            pid = pid.split('$')[-1]
        parts = pid.split('|')
        episode = re.sub(r'\D', '', parts[0]) if parts else ''
        line = _t(parts[1]) if len(parts) > 1 else self.line
        if not episode:
            return {'parse': 0, 'url': '', 'msg': '播放地址无效'}

        key = '%s|%s' % (episode, line)
        now = time.time()
        hit = self._play.get(key)
        if hit and hit[0] > now:
            return hit[1]

        data = None
        message = ''
        for attempt in range(3):
            try:
                data = self._play_api(episode, line)
                message = _t(data.get('message'))
                if data.get('canPlay') and _t(data.get('playUrl')):
                    break
                if ('登录' in message or '过期' in message) and self.refresh and not self._auth_dead:
                    if self._refresh():
                        continue
                if '频繁' in message and attempt < 2:
                    time.sleep(0.9 * (attempt + 1))
                    continue
                break
            except Exception:
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                data = None

        url = _t(data.get('playUrl')) if isinstance(data, dict) else ''
        if url:
            result = {'parse': 0, 'url': url, 'header': self._play_headers()}
            self._play[key] = (now + PLAY_TTL, result)
            if len(self._play) > 80:
                for old in list(self._play.keys())[:40]:
                    self._play.pop(old, None)
            return result

        if hit:
            return hit[1]
        if '频繁' in message:
            message = '站点限流了，等几秒再点播放'
        elif '来源' in message or '签名' in message:
            message = '播放请求被站点拒绝：' + message
        elif not self.token and '登录' in message:
            message = '本片需要登录：请在源 ext 里配置 token（免费注册即可，方法见脚本说明）'
        elif '登录' in message or '过期' in message:
            message = ('登录已失效：请重新登录 sorani.net，复制新的 sorani_auth_token 填到 ext'
                       '（refreshToken 只能用一次，别重复使用旧值）')
        elif not message:
            message = '取播放地址失败，稍后重试'
        return {'parse': 0, 'url': '', 'header': self._play_headers(), 'msg': message}

    def destroy(self):
        try:
            if self.s is not None:
                self.s.close()
        except Exception:
            pass
        self.s = None
        self._list = {}
        self._detail = {}
        self._play = {}
