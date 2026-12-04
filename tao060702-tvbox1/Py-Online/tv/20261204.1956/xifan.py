# -*- coding: utf-8 -*-
# 稀饭动漫 Next (https://next.xifanacg.com) — TVBox / FongMi Python 蜘蛛
#
# 站点是 Next.js 动漫站，数据全在 Supabase：
#   REST  https://supa.xifanacg.com/rest/v1/animes
#   RPC   https://supa.xifanacg.com/rest/v1/rpc/search_animes
#   RPC   .../rpc/suggest_animes
# 列表、搜索、筛选都走接口，不解析列表页。
#
# 详情页的线路（播放源）是页面内嵌 JSON，接口没有公开读取权限，
# 所以详情只抓 /anime/{id} 里的 sources 数组（5 条线路都在里面）：
#   4  xfxf1  稀饭新番主线-1
#   1  AL     稀饭新番主线-2
#   2  CS     稀饭备用-1     （m3u8，最快最稳）
#   5  xfy2   稀饭旧番主线-1
#   3  no     默认线路        （个别剧场版用）
#
# 播放走：
#   POST https://api.xifanacg.com/functions/v1/issue-web-playback
#   body {"action":"fallback","episode_id":...,"source_id":...}
#   返回直链（m3u8 或 mp4，带签名和过期时间），无需登录。
#
# 说明：
#   - 默认把「稀饭备用-1」m3u8 排在第一条线路，起播最快；
#     ext 里写 "order":"site" 可恢复站点原顺序。
#   - 接口有频率限制（约 1 秒 1 次），脚本会自带节流和重试，
#     返回 rate_limited 时按 retry_after 等待后再试。
#   - 播放链接会缓存到过期前，反复点同一集不再请求接口。
#   - ext 可选：{"site":"...","supa":"...","play_api":"...","key":"...","order":"site"}

import json
import re
import time
import urllib.parse

import requests
from base.spider import Spider

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

SITE = 'https://next.xifanacg.com'
SUPA = 'https://supa.xifanacg.com'
PLAY_API = 'https://api.xifanacg.com/functions/v1/issue-web-playback'
PUBLIC_KEY = 'sb_publishable_OBIVAWACIX6lPXrO98_z24_HcsmalkA'

PAGE = 24
TIMEOUT = 12
LIST_TTL = 120
DETAIL_TTL = 300
PLAY_TTL = 900

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36')

VIDEO_RE = re.compile(r'\.(m3u8|mp4|mkv|flv|ts|mov|m4v|webm)(?:[?#]|$)', re.I)
SRC_RE = re.compile(r'\\"id\\":(\d+),\\"code\\":\\"([^"\\]*)\\",\\"name\\":\\"([^"\\]*)\\",\\"episodes\\":\[')
EP_RE = re.compile(
    r'\\"id\\":(\d+),\\"kind\\":\\"([^"\\]*)\\",'
    r'\\"title\\":(?:null|\\"([^"\\]*)\\"),'
    r'\\"available_at\\":(?:null|\\"[^"\\]*\\"),'
    r'\\"release_date\\":(?:null|\\"[^"\\]*\\"),'
    r'\\"episode_number\\":([0-9.]+)')
NUM_RE = re.compile(r'[0-9]+(?:\.[0-9]+)?')

PREF = {'CS': 0, 'no': 1, 'xfxf1': 2, 'AL': 3, 'xfy2': 4}
CATS = [
    ('latest', '最近更新'),
    ('hot', '热门榜'),
    ('rank', '高分榜'),
    ('ongoing', '连载新番'),
    ('finished', '完结旧番'),
    ('movie', '剧场版'),
    ('western', '美漫'),
    ('schedule', '新番周表'),
]
TYPE_ID = {'ongoing': 1, 'finished': 2, 'movie': 3, 'western': 4}
SORT = {
    'latest': ('updated_at', 'desc'),
    'hot': ('view_count', 'desc'),
    'rank': ('bangumi_score', 'desc'),
    'release': ('release_date', 'desc'),
}


def _t(v):
    return '' if v is None else str(v).strip()


def _num(v, default=0):
    try:
        return int(float(v))
    except Exception:
        return default


def _score(v):
    try:
        f = float(v)
    except Exception:
        return ''
    return ('%.1f' % f).rstrip('0').rstrip('.')


class Spider(Spider):
    def __init__(self):
        self.s = None
        self.site = SITE
        self.supa = SUPA
        self.play_api = PLAY_API
        self.key = PUBLIC_KEY
        self.order = 'm3u8'
        self._list = {}
        self._detail = {}
        self._play = {}
        self._anime = {}
        self._src = {}
        self._pace = 0.0
        self._last_play = 0.0

    # ---------------------------------------------------------- init

    @staticmethod
    def _cfg(extend):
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
            elif '=' in raw:
                try:
                    out = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
                except Exception:
                    out = {}
        return out

    def init(self, extend=''):
        cfg = self._cfg(extend)
        self.site = _t(cfg.get('site')) or SITE
        self.supa = (_t(cfg.get('supa')) or SUPA).rstrip('/')
        self.play_api = _t(cfg.get('play_api')) or PLAY_API
        self.key = _t(cfg.get('key')) or PUBLIC_KEY
        self.order = _t(cfg.get('order')) or 'm3u8'

        self.s = requests.Session()
        try:
            self.s.trust_env = False
            self.s.verify = False
        except Exception:
            pass
        try:
            adapter = requests.adapters.HTTPAdapter(pool_connections=8,
                                                    pool_maxsize=16, max_retries=0)
            self.s.mount('https://', adapter)
            self.s.mount('http://', adapter)
        except Exception:
            pass
        self.s.headers.update({
            'User-Agent': UA,
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'zh-CN,zh;q=0.9',
        })
        try:
            super().init(extend)
        except Exception:
            pass

    def getName(self):
        return '稀饭动漫'

    def isVideoFormat(self, url):
        return bool(VIDEO_RE.search(_t(url)))

    def manualVideoCheck(self):
        return False

    # ------------------------------------------------------- http

    def _pace_wait(self, gap=0.35):
        now = time.time()
        wait = gap - (now - self._pace)
        if wait > 0:
            time.sleep(wait)
        self._pace = time.time()

    def _headers(self, json_body=False):
        head = {
            'User-Agent': UA,
            'Accept': 'application/json, text/plain, */*',
            'apikey': self.key,
            'Authorization': 'Bearer ' + self.key,
        }
        if json_body:
            head['Content-Type'] = 'application/json'
        return head

    def _rpc(self, name, payload, timeout=TIMEOUT, retries=2):
        last = None
        for attempt in range(retries + 1):
            try:
                self._pace_wait()
                r = self.s.post('%s/rest/v1/rpc/%s' % (self.supa, name),
                                headers=self._headers(True),
                                data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                timeout=timeout)
                if r.status_code >= 500:
                    raise requests.HTTPError('HTTP %d' % r.status_code, response=r)
                r.raise_for_status()
                return r.json()
            except Exception as exc:
                last = exc
                if attempt < retries:
                    time.sleep(0.4 * (attempt + 1))
        raise last

    def _rest(self, path, params=None, timeout=TIMEOUT, retries=2, want_total=False):
        last = None
        url = '%s/rest/v1/%s' % (self.supa, path)
        for attempt in range(retries + 1):
            try:
                self._pace_wait()
                head = self._headers()
                head['Prefer'] = 'count=exact'
                r = self.s.get(url, params=params, headers=head, timeout=timeout)
                if r.status_code >= 500:
                    raise requests.HTTPError('HTTP %d' % r.status_code, response=r)
                r.raise_for_status()
                rows = r.json()
                if want_total:
                    total = 0
                    cr = r.headers.get('Content-Range') or ''
                    if '/' in cr:
                        try:
                            total = int(cr.rsplit('/', 1)[1])
                        except Exception:
                            total = 0
                    return rows, total
                return rows
            except Exception as exc:
                last = exc
                if attempt < retries:
                    time.sleep(0.4 * (attempt + 1))
        raise last

    def _page_html(self, anime_id):
        url = '%s/anime/%s' % (self.site, anime_id)
        head = {'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml'}
        r = self.s.get(url, headers=head, timeout=TIMEOUT)
        r.raise_for_status()
        return r.text

    # ------------------------------------------------------- model

    @staticmethod
    def _ep_name(num, kind='main'):
        if kind == 'movie':
            return '正片'
        if kind and kind != 'main':
            return 'SP'
        try:
            f = float(num)
        except Exception:
            return '正片'
        if abs(f - round(f)) < 0.01:
            return '第%02d集' % int(round(f))
        return '第%s集' % ('%.1f' % f).rstrip('0').rstrip('.')

    @staticmethod
    def _remark(item):
        total = _num(item.get('total_episodes'))
        cur = _num(item.get('current_episodes'))
        if item.get('is_finished'):
            if total > 0:
                return '全%d话' % total
            if cur > 0:
                return '全%d话' % cur
            return '已完结'
        if cur > 0:
            return '更新至第%d话' % cur
        return _t(item.get('remarks')) or '连载中'

    def _vod(self, item, mark=''):
        aid = _t(item.get('id'))
        name = _t(item.get('title')) or '未命名'
        pic = _t(item.get('cover_url'))
        remark = mark or self._remark(item)
        return {
            'vod_id': aid,
            'vod_name': name,
            'vod_pic': pic,
            'vod_remarks': remark,
            'vod_year': _t(item.get('release_year')),
            'vod_area': _t(item.get('region')),
            'vod_score': _score(item.get('bangumi_score')),
            'vod_content': _t(item.get('description')),
        }

    # ------------------------------------------------------- sources

    def _parse_sources(self, html):
        matches = list(SRC_RE.finditer(html or ''))
        out = []
        for idx, m in enumerate(matches):
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(html)
            seg = html[m.end():end]
            eps = []
            for eid, kind, title, num in EP_RE.findall(seg):
                eps.append({'id': _num(eid), 'kind': kind,
                            'title': title, 'num': float(num)})
            out.append({'sid': _num(m.group(1)), 'code': m.group(2),
                        'name': m.group(3), 'eps': eps})
        return out

    def _sources(self, aid):
        key = str(aid)
        hit = self._src.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        srcs = []
        try:
            html = self._page_html(key)
            srcs = self._parse_sources(html)
        except Exception:
            srcs = []
        if self.order != 'site':
            srcs.sort(key=lambda s: (PREF.get(s.get('code'), 9), s.get('sid') or 0))
        self._src[key] = (time.time() + DETAIL_TTL, srcs)
        return srcs

    def _episodes_table(self, aid):
        now = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime())
        rows = self._rest('episodes', {
            'anime_id': 'eq.' + str(aid),
            'kind': 'in.(main,movie)',
            'available_at': 'lte.' + now,
            'select': 'id,kind,episode_number,title',
            'order': 'episode_number.asc',
            'limit': '5000',
        })
        out = []
        for row in rows or []:
            out.append({'id': _num(row.get('id')),
                        'kind': _t(row.get('kind')) or 'main',
                        'title': _t(row.get('title')),
                        'num': float(row.get('episode_number') or 0)})
        return out

    def _lines(self, aid, item):
        """返回 [(线路名, [(集名, episode_id, source_id), ...]), ...]"""
        srcs = self._sources(aid)
        lines = []
        if not srcs:
            eps = self._episodes_table(aid)
            if eps:
                sid = 5 if _num(item.get('type_id')) in (2, 3) else 4
                name = '稀饭旧番主线-1' if sid == 5 else '稀饭新番主线-1'
                lines.append((name, eps, sid))
        else:
            for src in srcs:
                eps = src.get('eps') or self._episodes_table(aid)
                if eps:
                    lines.append((_t(src.get('name')) or '稀饭线路', eps, src.get('sid')))
        result = []
        seen = set()
        for name, eps, sid in lines:
            if name in seen:
                continue
            seen.add(name)
            items = []
            used = set()
            for ep in eps:
                eid = _num(ep.get('id'))
                if not eid or eid in used:
                    continue
                used.add(eid)
                label = self._ep_name(ep.get('num'), ep.get('kind'))
                items.append('%s$%d|%d' % (label, eid, sid))
            if items:
                result.append((name, items))
        return result

    # ------------------------------------------------------- home

    def homeContent(self, filter):
        result = {'class': [{'type_id': k, 'type_name': n} for k, n in CATS]}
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
                 'value': [{'n': '最新', 'v': 'latest'}, {'n': '最热', 'v': 'hot'},
                           {'n': '评分', 'v': 'rank'}, {'n': '首播', 'v': 'release'}]},
            ]
            result['filters'] = {
                k: [{'key': f['key'], 'name': f['name'],
                     'value': [dict(v) for v in f['value']]} for f in filters]
                for k, _ in CATS if k != 'schedule'
            }
        return result

    def homeVideoContent(self):
        key = 'home'
        hit = self._list.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        rows = self._rpc('search_animes', {
            'search_term': '', 'page_number': 1, 'items_per_page': PAGE,
            'sort_by': 'updated_at', 'sort_order': 'desc',
            'filter_only_published': True,
        })
        out = {'list': [self._vod(x) for x in (rows or [])]}
        self._list[key] = (time.time() + LIST_TTL, out)
        return out

    # --------------------------------------------------- category

    def categoryContent(self, tid, pg, filter, extend):
        tid = _t(tid) or 'latest'
        pg = max(1, _num(pg, 1))
        ext = extend or {}
        if not isinstance(ext, dict):
            ext = {}

        year = _t(ext.get('year'))
        status = _t(ext.get('status'))
        sort = _t(ext.get('sort'))
        if sort not in SORT:
            if tid in ('hot', 'rank'):
                sort = tid
            elif tid in ('finished', 'movie', 'western'):
                sort = 'release'
            else:
                sort = 'latest'
        sort_by, sort_order = SORT.get(sort, ('updated_at', 'desc'))

        if tid == 'schedule':
            return self._schedule(pg)

        key = 'cat:%s:%s:%s:%s:%s' % (tid, pg, year, status, sort)
        hit = self._list.get(key)
        if hit and hit[0] > time.time():
            return hit[1]

        payload = {
            'search_term': '', 'page_number': pg, 'items_per_page': PAGE,
            'sort_by': sort_by, 'sort_order': sort_order,
            'filter_only_published': True,
        }
        if tid in TYPE_ID:
            payload['filter_type_id'] = TYPE_ID[tid]
        if year:
            payload['filter_release_year'] = _num(year)
        if status in ('0', '1'):
            payload['filter_is_finished'] = (status == '1')

        try:
            rows = self._rpc('search_animes', payload)
        except Exception:
            rows = []
        rows = rows or []
        total = _num(rows[0].get('total_count')) if rows else 0
        pages = max(1, (total + PAGE - 1) // PAGE) if total else (pg if len(rows) >= PAGE else pg)
        out = {
            'page': pg,
            'pagecount': pages,
            'limit': PAGE,
            'total': total,
            'list': [self._vod(x) for x in rows],
        }
        self._list[key] = (time.time() + LIST_TTL, out)
        return out

    def _schedule(self, pg):
        key = 'schedule:%d' % pg
        hit = self._list.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        rows, total = self._rest('animes', {
            'select': 'id,title,cover_url,remarks,release_year,region,bangumi_score,'
                      'description,type_id,is_finished,current_episodes,total_episodes,'
                      'update_weekday,updated_at',
            'type_id': 'eq.1',
            'is_published': 'eq.true',
            'order': 'update_weekday.asc.nullslast,updated_at.desc',
            'limit': PAGE,
            'offset': (pg - 1) * PAGE,
        }, want_total=True)
        pages = max(1, (total + PAGE - 1) // PAGE) if total else pg
        out = {
            'page': pg, 'pagecount': pages, 'limit': PAGE, 'total': total or 0,
            'list': [self._vod(x) for x in (rows or [])],
        }
        self._list[key] = (time.time() + LIST_TTL, out)
        return out

    # ----------------------------------------------------- search

    def searchContent(self, key, quick, pg='1'):
        word = _t(key)
        pg = max(1, _num(pg, 1))
        if not word:
            return self.homeVideoContent()
        cache_key = 'search:%s:%d' % (word, pg)
        hit = self._list.get(cache_key)
        if hit and hit[0] > time.time():
            return hit[1]
        try:
            rows = self._rpc('search_animes', {
                'search_term': word, 'page_number': pg, 'items_per_page': PAGE,
                'sort_by': 'relevance', 'sort_order': 'desc',
                'filter_only_published': True,
            }, retries=1)
        except Exception:
            rows = []
        rows = rows or []
        total = _num(rows[0].get('total_count')) if rows else 0
        pages = max(1, (total + PAGE - 1) // PAGE) if total else pg
        out = {
            'page': pg, 'pagecount': pages, 'limit': PAGE, 'total': total,
            'list': [self._vod(x) for x in rows],
        }
        self._list[cache_key] = (time.time() + LIST_TTL, out)
        return out

    # ----------------------------------------------------- detail

    def _anime_info(self, aid):
        key = str(aid)
        hit = self._anime.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        rows = self._rest('animes', {
            'id': 'eq.' + key, 'select': '*', 'limit': 1,
        })
        item = rows[0] if rows else {}
        self._anime[key] = (time.time() + DETAIL_TTL, item)
        return item

    def detailContent(self, ids):
        raw = ids[0] if isinstance(ids, (list, tuple)) and ids else ids
        m = NUM_RE.search(_t(raw))
        if not m:
            return {'list': []}
        aid = _num(m.group(0))
        key = 'detail:%d' % aid
        hit = self._detail.get(key)
        if hit and hit[0] > time.time():
            return hit[1]

        item = self._anime_info(aid)
        if not item:
            return {'list': []}
        lines = self._lines(aid, item)
        play_from = '$$$'.join(n for n, _ in lines)
        play_url = '$$$'.join('#'.join(eps) for _, eps in lines)

        actors = item.get('actors') or []
        if isinstance(actors, list):
            actor = ' / '.join(_t(x) for x in actors if _t(x))
        else:
            actor = _t(actors)
        tags = item.get('meta_tags') or []
        content = _t(item.get('description'))
        if isinstance(tags, list) and tags:
            content = (content + '\n\n标签：' + '、'.join(_t(x) for x in tags)).strip()

        vod = {
            'vod_id': str(aid),
            'vod_name': _t(item.get('title')) or '未命名',
            'vod_pic': _t(item.get('cover_url')),
            'vod_year': _t(item.get('release_year')),
            'vod_area': _t(item.get('region')),
            'vod_remarks': self._remark(item),
            'vod_director': _t(item.get('director')),
            'vod_actor': actor,
            'vod_content': content,
            'vod_score': _score(item.get('bangumi_score')),
            'vod_play_from': play_from or '稀饭动漫',
            'vod_play_url': play_url,
        }
        out = {'list': [vod]}
        self._detail[key] = (time.time() + DETAIL_TTL, out)
        return out

    # ----------------------------------------------------- player

    def _play_url(self, episode, source):
        wait = 0.8 - (time.time() - self._last_play)
        if wait > 0:
            time.sleep(wait)
        self._last_play = time.time()
        payload = {'action': 'fallback', 'episode_id': episode,
                   'source_id': source}
        r = self.s.post(self.play_api, headers={
            'User-Agent': UA,
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/plain, */*',
        }, data=json.dumps(payload).encode('utf-8'), timeout=TIMEOUT)
        try:
            data = r.json()
        except Exception:
            data = {}
        return data if isinstance(data, dict) else {}

    def playerContent(self, flag, id, vipFlags):
        pid = _t(id)
        if '$' in pid:
            pid = pid.split('$')[-1]
        parts = pid.split('|')
        episode = _num(parts[0]) if parts else 0
        source = _num(parts[1]) if len(parts) > 1 else 2
        if not episode:
            return {'parse': 0, 'url': '', 'msg': '播放地址无效'}

        key = '%d|%d' % (episode, source)
        now = time.time()
        hit = self._play.get(key)
        if hit and hit[0] > now:
            return hit[1]

        data, message = {}, ''
        for attempt in range(4):
            try:
                data = self._play_url(episode, source)
            except Exception:
                data = {}
            url = _t(data.get('url'))
            if data.get('ok') and url:
                ttl = PLAY_TTL
                try:
                    exp = int(data.get('expires_at') or 0)
                    if exp > 0:
                        ttl = max(120, min(PLAY_TTL, exp - int(time.time()) - 120))
                except Exception:
                    pass
                if '.m3u8' in url.lower():
                    url = urllib.parse.quote(url, safe=':/?&=#%')
                result = {
                    'parse': 0,
                    'url': url,
                    'header': {
                        'User-Agent': UA,
                        'Referer': self.site + '/',
                    },
                }
                self._play[key] = (now + ttl, result)
                if len(self._play) > 100:
                    for old in list(self._play.keys())[:50]:
                        self._play.pop(old, None)
                return result
            error = _t(data.get('error'))
            if error == 'rate_limited':
                try:
                    wait = int(data.get('retry_after') or 5)
                except Exception:
                    wait = 5
                if wait > 20:
                    message = '站点限流了，约 %d 分钟后再试' % max(1, wait // 60)
                    break
                message = '站点限流了，等几秒再点播放'
                time.sleep(min(max(wait, 3), 10))
                continue
            if error:
                message = '接口返回：' + error
                break
            if attempt < 3:
                time.sleep(0.7 * (attempt + 1))
                continue

        if hit:
            return hit[1]
        if not message:
            message = '取播放地址失败，稍后重试'
        elif message == '接口返回：not_found':
            message = '这条线路没有这一集，换一条线路试试'
        elif message == '接口返回：rate_limited':
            message = '站点限流了，等几秒再点播放'
        return {'parse': 0, 'url': '', 'msg': message}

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
        self._anime = {}
        self._src = {}
