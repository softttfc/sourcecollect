# -*- coding: utf-8 -*-
import base64
import json
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

try:
    from base.spider import Spider
except ImportError:
    import sys
    sys.path.append('..')
    from base.spider import Spider

KEY = 'yingtan4k'
HOST = 'http://cms.lyyytv.cn'
CMS_KEY = 'wP5bvxoc3yv7FoBQENFZuAF0EUYr4LTy'
SOURCES = (
    ('影探', 'http://cms.lyyytv.cn'),
)  
SOURCE_KEYS = {}
PARSE_API = 'http://fys.lyyytv.cn/api/index?appid=10001&videoUrl='
PARSE_ID_WEB = 7
PARSE_ID_4K = 8

# CHAIN_API = "http://jwh.lcytv.cn/api/index?parsesId=6&appid=10001&videoUrl=" 4K
# PARSE_API = "http://jwh.lcytv.cn/api/index?parsesId=5&appid=10001&videoUrl="

# PARSE_API = 'http://4kzj.lyyytv.cn/api/index?appid=10001&videoUrl='
# PARSE_ID_WEB = 1
# PARSE_ID_4K = 2

# PARSE_API = 'http://jwh.lcytv.cn/api/index?parsesId=2&appid=10001&videoUrl='

PARSE_FALLBACK_WEB = (7, 5, 8)
PARSE_FALLBACK_4K = (16, 8, 6, 7)
PARSE_PID_MIN = 1
PARSE_PID_MAX = 20          
PARSE_SCAN_STOP = 5         
PARSE_SCAN_HARD_CAP = 200   
SCAN_COOLDOWN = 1800        
APPID_SCAN_BASE = 20
APPID_SCAN_STOP = 50   
APPID_SCAN_CAP = 300   
PARSE_MAX_TRIES = 6
PARSE_BUDGET = 15
_tls = threading.local()
_timeout_cap = 30.0


def _set_deadline(seconds):
    _tls.deadline = (time.time() + seconds) if seconds else 0.0


def _budget_left():

    deadline = getattr(_tls, 'deadline', 0.0)
    if not deadline:
        return 999.0
    return deadline - time.time()

PARSE_WORKERS = 8

_PID_STATS_TTL = 2 * 3600
_pid_stats = {}
HEADERS = {'User-Agent': 'okhttp/4.12.0'}
PARSE_HEADERS = {'User-Agent': 'okhttp/4.12.0', 'Accept-Encoding': 'identity'}
DEC_PREFIX = 'https://baidu.con/'
PARSE_ROUNDS = 3
PARSE_BACKOFF = 0.35
PLAY_CACHE_TTL = 120

PAGE_LIMIT = 20
FILTER_NAMES = {
    'class': '类型', 'area': '地区', 'lang': '语言', 'year': '年份',
    'letter': '字母', 'by': '排序', 'sort': '顺序',
}
HOME_CACHE_TTL = 6 * 3600

_BASE64_RE = re.compile(r'(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?')
_LDMAX_RE = re.compile(r'^https?://ldmax\.cooom/', re.I)
_MEDIA_RE = re.compile(r'\.(?:mp4|m3u8?|flv|avi|mkv|ts|mov|wmv|webm|m4v|mpd)$', re.I)
_STREAM_RE = re.compile(r'\.(?:m3u8?|mpd)$', re.I)
_4K_HOST_RE = re.compile(r'(?:^|\.)(?:ym4kjx|hd4kjx|sd4kjx|mm4kjx|mv4kjx|vk4kjx)\.lyyytv\.cn$', re.I)

_home_cache = {}
_play_cache = {}



PROXY_POOL_ENABLE = 1         
PROXY_POOL_SIZE = 0          
PROXY_POOL_MAX = 0           
PROXY_CHECK_TIMEOUT = 6       
PROXY_TOPUP_INTERVAL = 60     
PROXY_PAGES = 12             
PROXY_SOURCES = (
    ('geonode', 'https://proxylist.geonode.com/api/proxy-list?country=CN&protocols=http%2Chttps'
                '&limit=200&page={page}&sort_by=lastChecked&sort_type=desc'),
    ('ip3366', 'https://proxy.ip3366.net/free/?action=china&page={page}'),
)


class _ProxyPool:


    def __init__(self):
        self.lock = threading.Lock()
        self.alive = []            
        self.dead = set()          
        self.checked = set()       
        self.index = 0
        self.building = False
        self.topup = False

    # -- 抓取 -- #
    def _candidates(self):
        out = []
        for _name, tpl in PROXY_SOURCES:
            for page in range(1, PROXY_PAGES + 1):
                try:

                    rsp = requests.get(tpl.replace('{page}', str(page)), timeout=12,
                                       headers={'User-Agent': 'Mozilla/5.0'})
                    if rsp.status_code != 200 or not rsp.text:
                        break
                except Exception:
                    break
                found = self._parse_proxies(rsp.text)
                out.extend(found)
                if not found:
                    break
        # 去重并保持顺序
        seen = set()
        uniq = []
        for p in out:
            if p not in seen:
                seen.add(p)
                uniq.append(p)
        return uniq

    @staticmethod
    def _parse_proxies(body):

        found = []

        try:
            data = json.loads(body)
            if isinstance(data, dict) and isinstance(data.get('data'), list):
                for it in data['data']:
                    if not isinstance(it, dict):
                        continue
                    ip = str(it.get('ip') or '').strip()
                    port = str(it.get('port') or '').strip()
                    if ip and port:
                        found.append('%s:%s' % (ip, port))
        except Exception:
            pass

        if not found:
            for m in re.finditer(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})[:|\s](\d{2,5})',
                                 body):
                found.append('%s:%s' % (m.group(1), m.group(2)))

        if not found:
            ips = re.findall(r'"ip"\s*:\s*"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})"', body)
            ports = re.findall(r'"port"\s*:\s*"?(\d{2,5})"?', body)
            for ip, port in zip(ips, ports):
                found.append('%s:%s' % (ip, port))
        return [p for p in found
                if not p.startswith('0.') and not p.startswith('127.')]

    def _probe(self, proxy, url):
        try:
            pr = {'http': 'http://' + proxy, 'https': 'http://' + proxy}
            rsp = requests.get(url, proxies=pr, timeout=PROXY_CHECK_TIMEOUT,
                               headers={'User-Agent': 'okhttp/4.12.0',
                                        'Range': 'bytes=0-511'},
                               stream=True, allow_redirects=True)
            try:
                return rsp.status_code in (200, 206)
            finally:
                rsp.close()
        except Exception:
            return False

    # -- 建池 / 补池 -- #
    def build(self, probe_url):

        with self.lock:
            if self.building:
                return list(self.alive)
            self.building = True
        try:
            cands = self._candidates()
            if PROXY_POOL_MAX:
                cands = cands[:PROXY_POOL_MAX]
            fresh = []
            for c in cands:
                if c in self.checked or c in self.dead:
                    continue
                self.checked.add(c)
                fresh.append(c)
            alive = []
            if fresh:
                workers = min(32, len(fresh))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for p, ok in zip(fresh, pool.map(lambda c: self._probe(c, probe_url), fresh)):
                        if ok:
                            alive.append(p)
                        else:
                            self.dead.add(p)
            with self.lock:
                for p in alive:
                    if p not in self.alive:
                        self.alive.append(p)
                if PROXY_POOL_SIZE and len(self.alive) > PROXY_POOL_SIZE:
                    self.alive = self.alive[-PROXY_POOL_SIZE:]
                return list(self.alive)
        finally:
            with self.lock:
                self.building = False

    def acquire(self, probe_url):

        if not PROXY_POOL_ENABLE:
            return ''
        with self.lock:
            if self.alive:
                self.index = (self.index + 1) % len(self.alive)
                return self.alive[self.index]
        alive = self.build(probe_url)
        if not alive:
            return ''
        with self.lock:
            self.index = 1 % len(alive)
            return alive[self.index]

    def drop(self, proxy):

        if not proxy:
            return
        with self.lock:
            self.dead.add(proxy)
            if proxy in self.alive:
                self.alive.remove(proxy)

    # -- 后台常驻补充 --#
    def start_topup(self, probe_url):

        if self.topup:
            return
        self.topup = True

        def loop():
            while True:
                time.sleep(PROXY_TOPUP_INTERVAL)
                try:
                    self.build(probe_url)
                except Exception:
                    pass
        threading.Thread(target=loop, daemon=True).start()


_proxy_pool = _ProxyPool()


PROXY_CHECK_URL = 'http://cms.lyyytv.cn/api.php/app/nav?token='   
PROXY_ROUND_TRY = 0           


def _is_ip_block(status, err=None):

    if status in (403, 405, 429):
        return True
    if err and ('ConnectionError' in err or 'Timeout' in err
                or 'ProxyError' in err or 'reset by peer' in err):
        return True
    return False


def _http_get(url, headers=None, timeout=15, expect=(200,), max_proxy_try=0, **kw):
 
    headers = headers if headers is not None else HEADERS
    expect = tuple(expect or ())
    rsp = None
    try:
        rsp = requests.get(url, headers=headers, timeout=timeout, **kw)
        if not expect or rsp.status_code in expect:
            return rsp
    except Exception as e:
        if not _is_ip_block(None, type(e).__name__ + str(e)):
            raise
        rsp = None

    _proxy_pool.start_topup(PROXY_CHECK_URL)

    hard = rsp is None or rsp.status_code in (403, 405, 429)
    tries = 0
    while True:
        proxy = _proxy_pool.acquire(PROXY_CHECK_URL)
        if not proxy:
            break
        tries += 1
        try:
            pr = {'http': 'http://' + proxy, 'https': 'http://' + proxy}
            tmo = timeout if hard else max(3, min(timeout, 6))
            rsp2 = requests.get(url, headers=headers, timeout=tmo,
                                proxies=pr, **kw)
            if not expect or rsp2.status_code in expect:
                return rsp2
            _proxy_pool.drop(proxy)      
        except Exception:
            _proxy_pool.drop(proxy)
        if max_proxy_try and tries >= max_proxy_try:
            break
        if PROXY_ROUND_TRY and tries >= PROXY_ROUND_TRY:
            break
        if _budget_left() <= 0:
            break
    if rsp is not None:
        return rsp
    raise RuntimeError('请求失败且无可用代理')


def text(value):
    return '' if value is None else str(value).strip()


def page_of(value):
    m = re.match(r'\s*[+-]?\d+', '' if value is None else str(value))
    n = int(m.group(0)) if m else 0
    return max(1, n) if n else 1


def list_of(value):
    return value if isinstance(value, list) else []


def object_of(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except Exception:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def get_json(url, headers=None, timeout=15):
    headers = HEADERS if headers is None else headers
    rsp = _http_get(url, headers=headers, timeout=timeout, expect=(200,), allow_redirects=True)
    try:
        data = object_of(rsp.json())
    except Exception:
        data = {}
    if not data:
        raise Exception('影探4K：接口未返回有效 JSON')
    return data


def cms(path, params=None, src=0, timeout=15):
    params = params or {}
    query = urllib.parse.urlencode(params)
    host = SOURCES[src][1] if 0 <= src < len(SOURCES) else HOST
    data = get_json('%s/api.php/app/%s?%s' % (host, path, query), timeout=timeout)
    code = data.get('code')
    if code is not None:
        try:
            ok = int(code) in (1, 200)
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise Exception('影探4K：CMS 请求失败')
    return data


def decode_base64(value):
    clean = re.sub(r'\s+', '', text(value))
    if not clean or not _BASE64_RE.fullmatch(clean):
        return None
    try:
        return base64.b64decode(clean)
    except Exception:
        return None


def decrypt_lvdou(value):

    original = text(value)
    if not original.startswith('lvdou+'):
        return original
    if not CMS_KEY:
        return original
    try:
        encrypted = decode_base64(original[6:])
        if not encrypted:
            return original
        key = CMS_KEY[:16].encode('utf-8')
        iv = CMS_KEY[16:32].encode('utf-8') if len(CMS_KEY) >= 32 else key
        cipher = AES.new(key, AES.MODE_CBC, iv)
        plain = unpad(cipher.decrypt(encrypted), AES.block_size)
        result = plain.decode('utf-8', errors='replace').strip()
        if result.startswith('http'):
            return result
    except Exception:
        pass
    return original


def is_http_url(value):
    try:
        parsed = urllib.parse.urlparse(text(value))
        return parsed.scheme in ('http', 'https') and bool(parsed.netloc)
    except Exception:
        return False


def is_site_url(value):
    if not is_http_url(value):
        return False
    host = (urllib.parse.urlparse(text(value)).hostname or '').lower()
    return host == 'lyyytv.cn' or host.endswith('.lyyytv.cn')


def is_ldmax_url(value):
    return bool(_LDMAX_RE.match(text(value)))


def decrypt_ldmax(value, depth=0):

    if depth > 5:
        return ''
    url = text(value)
    decoded = decode_base64(url)
    if decoded:
        url = re.sub(r'\s+', '', decoded.decode('utf-8', errors='replace'))
    if not is_ldmax_url(url):
        return url
    path = _LDMAX_RE.sub('', url)
    if len(path) <= 16:
        return ''
    try:
        key = path[:16][::-1].encode('utf-8')
        encrypted = decode_base64(path[16:])
        if not encrypted or len(encrypted) % 16:
            return ''
        cipher = AES.new(key, AES.MODE_CBC, key)
        plain = bytearray(cipher.decrypt(encrypted))
        pad = plain[-1]
        if 0 < pad <= 16:
            del plain[-pad:]
        result = bytes(plain).decode('utf-8', errors='replace').strip()
        return decrypt_ldmax(result, depth + 1) if is_ldmax_url(result) else result
    except Exception:
        return ''


def find_url(value):

    if not isinstance(value, dict):
        return ''
    for key in ('url', 'playUrl', 'link'):
        v = value.get(key)
        if v:
            return text(v)
    return find_url(value.get('data'))


def resolve_parse(body):

    body = text(body)
    if not body:
        return ''

    candidate = body
    if body.startswith('{'):
        try:
            parsed = json.loads(body)
            found = find_url(parsed)
            if found:
                candidate = found
        except Exception:
            pass

    if candidate.startswith(DEC_PREFIX):
        rest = candidate[len(DEC_PREFIX):]
        if len(rest) <= 16:
            return ''
        key = rest[:16].encode('utf-8')
        cipher_b64 = rest[16:]

        try:
            encrypted = base64.b64decode(cipher_b64, validate=False)
            cipher = AES.new(key, AES.MODE_CBC, key)
            plain = unpad(cipher.decrypt(encrypted), AES.block_size)
            result = plain.decode('utf-8', errors='replace').strip()
            if result.startswith('http'):
                return result
        except Exception:
            pass

        try:
            raw = cipher_b64.encode('latin-1', errors='ignore')
            if raw and len(raw) % 16 == 0:
                cipher = AES.new(key, AES.MODE_CBC, key)
                plain = unpad(cipher.decrypt(raw), AES.block_size)
                result = plain.decode('utf-8', errors='replace').strip()
                if result.startswith('http'):
                    return result
        except Exception:
            pass
        return ''

    return candidate


def parse_url_once(raw, parse_id=PARSE_ID_WEB, api_base=None):

    if not raw:
        return ''
    target = '%s%s&parsesId=%d' % (api_base or PARSE_API, urllib.parse.quote(raw, safe="!'()*"), parse_id)
    try:
        rsp = _http_get(target, headers=PARSE_HEADERS, expect=(200,),
                       timeout=max(3, min(20, _budget_left() or 20)))
        if rsp.status_code == 200 and rsp.text:
            resolved = resolve_parse(rsp.text)
            if resolved and resolved.startswith('http'):
                return resolved
    except Exception:
        pass
    return ''


def parse_url(raw, parse_id=PARSE_ID_WEB, api_base=None):

    if not raw:
        return ''
    target = '%s%s&parsesId=%d' % (api_base or PARSE_API, urllib.parse.quote(raw, safe="!'()*"), parse_id)
    for rnd in range(PARSE_ROUNDS):
        if rnd > 0:
            time.sleep(rnd * PARSE_BACKOFF)
        left = _budget_left()
        if left <= 0:
            return ''
        try:
            rsp = _http_get(target, headers=PARSE_HEADERS, expect=(200,),
                       timeout=max(3, min(30, left, _timeout_cap)))
            if rsp.status_code == 200 and rsp.text:
                resolved = resolve_parse(rsp.text)
                if resolved and resolved.startswith('http'):
                    return resolved
        except Exception:
            pass
    return ''


def is_media_url(url):
    if not is_http_url(url):
        return False
    return bool(_MEDIA_RE.search(urllib.parse.urlparse(text(url)).path))


def is_stream_url(url):

    if not is_http_url(url):
        return False
    return bool(_STREAM_RE.search(urllib.parse.urlparse(text(url)).path))


def is_4k_source(url):

    if not is_http_url(url):
        return False
    host = (urllib.parse.urlparse(text(url)).hostname or '').lower()
    if host and _4K_HOST_RE.search(host):
        return True

    return is_media_url(url) and not is_stream_url(url)


def split_src(value):

    v = text(value)
    if len(v) > 2 and v[0].isdigit() and v[1] == ':':
        src = int(v[0])
        if 0 <= src < len(SOURCES):
            return src, v[2:]
    return 0, v


def tag_vods(items, src):

    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        if src and item.get('vod_id') is not None:
            item['vod_id'] = '%d:%s' % (src, text(item['vod_id']))
            item['vod_remarks'] = ('%s %s' % (SOURCES[src][0], text(item.get('vod_remarks')))).strip()
        out.append(item)
    return out


def _home_classes(src):

    data = cms('nav', {'token': ''}, src=src, timeout=8)
    classes = []
    filters = {}
    for item in list_of(data.get('list')):
        if not isinstance(item, dict):
            continue
        if item.get('type_id') is None or not text(item.get('type_name')):
            continue
        tid = '%d:%s' % (src, text(item['type_id']))
        name = text(item['type_name'])
        if src:
            name = '%s·%s' % (SOURCES[src][0], name)
        classes.append({'type_id': tid, 'type_name': name})
        ext = object_of(item.get('type_extend'))
        groups = []
        for key, label in FILTER_NAMES.items():
            values = [v for v in (text(x) for x in text(ext.get(key)).split(',')) if v]
            values = list(dict.fromkeys(values))
            if values:
                groups.append({
                    'key': key, 'name': label, 'init': '',
                    'value': [{'n': '全部', 'v': ''}] + [{'n': v, 'v': v} for v in values],
                })
        if groups:
            filters[tid] = groups
    return classes, filters


def home(extend=''):
    cache_key = '%s_home_%s' % (KEY, text(extend))
    cached = _home_cache.get(cache_key)
    if cached and cached[0] > time.time():
        return cached[1]
    classes, filters = [], {}
    for src in range(len(SOURCES)):
        try:
            cls, flt = _home_classes(src)
        except Exception:
            continue  
        classes.extend(cls)
        filters.update(flt)
    result = {'class': classes, 'filters': filters}
    if classes:
        _home_cache[cache_key] = (time.time() + HOME_CACHE_TTL, result)
    return result


def home_vod():
    vlist = []
    for src in range(len(SOURCES)):
        try:
            data = cms('index_video', {'token': ''}, src=src, timeout=8)
        except Exception:
            continue
        items = []
        for item in list_of(data.get('list')):
            if isinstance(item, dict):
                items.extend(list_of(item.get('vlist')))
        vlist.extend(tag_vods(items[:10], src))
    return {'list': vlist}


def paginated(data, requested_page):
    lst = list_of(data.get('list'))
    raw_page = data.get('page')
    page = page_of(raw_page if raw_page is not None else requested_page)
    try:
        limit = int(data.get('limit') or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        limit = PAGE_LIMIT
    try:
        raw_pagecount = int(data.get('pagecount') or 0)
    except (TypeError, ValueError):
        raw_pagecount = 0
    has_pagecount = raw_pagecount > 0
    pagecount = raw_pagecount if has_pagecount else page + (1 if len(lst) >= limit else 0)
    try:
        raw_total = data.get('total')
        has_total = raw_total is not None and int(raw_total) >= 0
    except (TypeError, ValueError):
        has_total = False
    if has_pagecount and has_total:
        total = int(data.get('total'))
    else:
        total = (page - 1) * limit + len(lst) + (1 if pagecount > page else 0)
    data['page'] = page
    data['pagecount'] = pagecount
    data['limit'] = limit
    data['total'] = total
    data['list'] = lst
    return data


def category(tid, pg, extend):
    page = page_of(pg)
    src, real_tid = split_src(tid)
    if not real_tid:
        return paginated({'list': []}, page)
    extend = extend if isinstance(extend, dict) else {}
    params = {'tid': real_tid, 'pg': str(page), 'limit': '18'}
    for key in FILTER_NAMES:
        value = text(extend.get(key))
        if value and value != 'all':
            params[key] = value
    data = paginated(cms('video', params, src=src), page)
    data['list'] = tag_vods(data['list'], src)
    return data


def playlist(value):
    parts = []
    for entry in text(value).split('#'):
        sep = entry.find('$')
        if sep <= 0 or not text(entry[sep + 1:]):
            continue
        parts.append('%s$%s' % (text(entry[:sep]), decrypt_lvdou(entry[sep + 1:])))
    return '#'.join(parts)


def detail(ids):
    if not isinstance(ids, (list, tuple)):
        ids = [ids]
    lst = []
    for vid in ids:
        vid = text(vid)
        if not vid:
            continue
        src, real_id = split_src(vid)
        if not real_id:
            continue
        try:
            data = cms('video_detail', {'id': real_id}, src=src).get('data')
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        players = data.get('vod_url_with_player')
        vod = {k: v for k, v in data.items() if k != 'vod_url_with_player'}
        names = text(vod.get('vod_play_from')).split('$$$')
        if isinstance(players, list):
            sources = players
        else:
            sources = [
                {'name': names[i] if i < len(names) else '', 'url': u}
                for i, u in enumerate(text(vod.get('vod_play_url')).split('$$$'))
            ]
        froms = []
        urls = []
        raw_urls = []
        for index, source in enumerate(sources):
            if not isinstance(source, dict):
                continue
 
            adopt_parse_api(source.get('parse_api'))
            raw = playlist(source.get('url'))
            if not raw:
                continue
            name = text(source.get('name')) or text(source.get('code')) or '线路%d' % (index + 1)
            froms.append(re.sub(r'[$#]', ' ', name))
            urls.append(raw)
            raw_urls.extend(x.split('$', 1)[1] for x in raw.split('#')
                            if '$' in x and x.split('$', 1)[1])

        for raw in raw_urls:
            _sibling_lines[raw] = list(raw_urls)

        if raw_urls:
            threading.Thread(target=_warm_lines, args=(raw_urls,), daemon=True).start()
            _start_refresher()      
        vod['vod_play_from'] = '$$$'.join(froms)
        vod['vod_play_url'] = '$$$'.join(urls)
        vod['vod_id'] = '%d:%s' % (src, real_id)
        lst.append(vod)
    return {'list': lst}


def search(key, pg):
    wd = text(key)
    page = page_of(pg)
    if not wd:
        return paginated({'list': []}, page)
    merged = []
    pagecount = page
    total = 0
    for src in range(len(SOURCES)):
        try:
            data = paginated(cms('search', {'text': wd, 'pg': str(page)}, src=src, timeout=10), page)
        except Exception:
            continue  
        items = [{k: v for k, v in it.items() if k != 'type'}
                 for it in data['list'] if isinstance(it, dict)]
        merged.extend(tag_vods(items, src))
        pagecount = max(pagecount, data.get('pagecount', page))
        total += data.get('total', 0)
    return {'list': merged, 'page': page, 'pagecount': pagecount,
            'limit': PAGE_LIMIT, 'total': total}



_extra_parse_apis = []


def split_embedded_parse(raw):

    if not raw or not raw.startswith('http'):
        return None, raw
    for marker in ('videoUrl=', '?url=', '&url='):
        idx = raw.find(marker)
        if idx > 0:
            inner = raw[idx + len(marker):]
            if inner.startswith('http') or '%3a' in inner[:16].lower():
                return raw[:idx + len(marker)], urllib.parse.unquote(inner)
    return None, raw


def adopt_parse_api(base):
    base = text(base)
    if base.startswith('http') and base != PARSE_API and base not in _extra_parse_apis:
        _extra_parse_apis.append(base)


def _ranked_apis():
    now = time.time()
    apis = list(_extra_parse_apis) + [PARSE_API]
    return sorted(apis, key=lambda b: -_pid_score('api:' + b, now))


def _pid_score(pid, now):

    st = _pid_stats.get(pid)
    if not st:
        return 0.5
    if now - st.get('ts', 0) > _PID_STATS_TTL:
        return 0.5
    tries = st.get('ok', 0) + st.get('bad', 0)
    return st['ok'] / tries if tries else 0.5


_alive_pids = {}   
_dead_pids = {}    
_dead_appids = {}  
_DEAD_TTL = 1800   
_last_scan = 0.0


def probe_pid(raw, pid, api_base=None):

    target = '%s%s&parsesId=%d' % (api_base or PARSE_API,
                                   urllib.parse.quote(raw, safe="!'()*"), pid)
    try:
        rsp = _http_get(target, headers=PARSE_HEADERS, expect=(200,),
                       timeout=max(3, min(20, _budget_left() or 20)))
        if rsp.status_code != 200:
            return 'missing', ''
        resolved = resolve_parse(rsp.text or '')
        if resolved and resolved.startswith('http'):
            return 'ok', resolved
        return 'fail', ''   
    except Exception:
        return 'missing', ''


def auto_discover(raw, api_base=None):

    global _last_scan
    now = time.time()
    if now - _last_scan < SCAN_COOLDOWN:
        return ''
    _last_scan = now
    baseline = max([PARSE_PID_MAX] + list(_alive_pids))
    misses = 0
    pid = 1
    while pid <= PARSE_SCAN_HARD_CAP:
        if _budget_left() <= 0:
            break
        if pid > baseline and misses >= PARSE_SCAN_STOP:
            break
        batch = []
        while pid <= PARSE_SCAN_HARD_CAP and len(batch) < PARSE_WORKERS:
            if pid > baseline and misses >= PARSE_SCAN_STOP:
                break
            if not (pid in _alive_pids and now - _alive_pids[pid] < _PID_STATS_TTL):
                batch.append(pid)
            pid += 1
        if not batch:
            continue
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            futures = {pool.submit(probe_pid, raw, p, api_base): p for p in batch}
            results = [(futures[f], f.result()) for f in as_completed(futures)]
        for p, (status, resolved) in sorted(results):
            st = _pid_stats.setdefault(p, {'ok': 0, 'bad': 0, 'ts': now})
            st['ts'] = now
            if status == 'ok':
                st['ok'] += 1
                _alive_pids[p] = now
                baseline = max(baseline, p)
                misses = 0
                if resolved:
                    return resolved
            elif status == 'fail':
                st['bad'] += 1
                baseline = max(baseline, p)
                misses = 0
            else:
                st['bad'] += 1
                _dead_pids[p] = now      
                if p > baseline:
                    misses += 1
    return ''


_last_appid_scan = 0.0
_alive_appids = {}   


def auto_discover_appid(raw):

    global _last_appid_scan
    now = time.time()
    m = re.search(r'appid=(\d+)', PARSE_API)
    if not m or now - _last_appid_scan < SCAN_COOLDOWN:
        return ''
    _last_appid_scan = now
    current = int(m.group(1))
    baseline = max([current + APPID_SCAN_BASE] + list(_alive_appids))
    pids = sorted(_alive_pids) or [PARSE_ID_WEB, PARSE_ID_4K]
    misses = 0
    appid = current

    def probe_appid(number):
        candidate = re.sub(r'appid=\d+', 'appid=%d' % number, PARSE_API)
        attempts = []
        for pid in pids[:3]:
            status, resolved = probe_pid(raw, pid, candidate)
            attempts.append((pid, status, resolved))
            if status in ('missing', 'ok'):
                break
        return number, candidate, attempts

    while appid - current <= APPID_SCAN_CAP:
        if _budget_left() <= 0:
            break
        if appid > baseline and misses >= APPID_SCAN_STOP:
            break
        batch = []
        while appid - current <= APPID_SCAN_CAP and len(batch) < PARSE_WORKERS:
            if appid > baseline and misses >= APPID_SCAN_STOP:
                break
            if not (appid == current or (appid in _alive_appids
                    and now - _alive_appids[appid] < _PID_STATS_TTL)):
                batch.append(appid)
            appid += 1
        if not batch:
            continue
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            futures = [pool.submit(probe_appid, number) for number in batch]
            results = [f.result() for f in as_completed(futures)]
        for number, candidate, attempts in sorted(results):
            valid = False
            for pid, status, resolved in attempts:
                if status == 'missing':
                    break
                valid = True
                adopt_parse_api(candidate)
                _alive_appids[number] = now
                baseline = max(baseline, number)
                misses = 0
                st = _pid_stats.setdefault('api:' + candidate, {'ok': 0, 'bad': 0, 'ts': now})
                st['ts'] = now
                if status == 'ok':
                    st['ok'] += 1
                    _alive_pids[pid] = now
                    return resolved
                st['bad'] += 1
            if not valid:
                _dead_appids[number] = now
                if number > baseline:
                    misses += 1
    return ''


def _ranked_pids(primary):

    now = time.time()
    seen = list(primary)
    extra = list(_alive_pids) + [k for k in _pid_stats if isinstance(k, int)]
    extra += list(range(PARSE_PID_MIN, PARSE_PID_MAX + 1))
    for pid in sorted(set(extra)):
        if pid not in seen:
            seen.append(pid)
    return sorted(seen, key=lambda p: -_pid_score(p, now))


def _try_pid(raw, pid, now, api_base=None):

    st = _pid_stats.setdefault(pid, {'ok': 0, 'bad': 0, 'ts': 0.0})
    ast = _pid_stats.setdefault('api:' + (api_base or PARSE_API),
                                {'ok': 0, 'bad': 0, 'ts': 0.0})
    resolved = parse_url(raw, pid, api_base)
    st['ts'] = ast['ts'] = now
    if resolved:
        st['ok'] += 1
        ast['ok'] += 1

        _good_pid[raw] = (pid, api_base or PARSE_API)
        return resolved
    st['bad'] += 1
    ast['bad'] += 1
    return ''


def parse_with_fallback(raw, primary):

    global _timeout_cap
    now = time.time()
    ranked = _ranked_pids(primary)
    for ai, base in enumerate(_ranked_apis()):
        limit = len(ranked) if ai == 0 else PARSE_MAX_TRIES
        candidates = ranked[:limit]

        if _budget_left() <= 0:
            break
        if len(candidates) > 12 and _budget_left() < 12:
            candidates = candidates[:12]
        if not candidates:
            continue

        waves = max(1, (len(candidates) + PARSE_WORKERS - 1) // PARSE_WORKERS)
        _timeout_cap = max(2.0, min(30.0, _budget_left() / (waves * PARSE_ROUNDS)))
        pool = ThreadPoolExecutor(max_workers=min(PARSE_WORKERS, len(candidates)))
        futures = [pool.submit(_try_pid, raw, pid, now, base) for pid in candidates]
        try:
            for future in as_completed(futures):
                try:
                    resolved = future.result()
                except Exception:
                    resolved = ''
                if resolved:
                    for pending in futures:
                        pending.cancel()
                    return resolved
        finally:

            pool.shutdown(wait=False)
        if _budget_left() <= 0:
            break

    if _budget_left() <= 0:
        return ''
    resolved = auto_discover(raw, _ranked_apis()[0])
    if resolved:
        return resolved
    if _budget_left() <= 0:
        return ''
    return auto_discover_appid(raw)



PUBLIC_JSON_PARSES = (
    ('网络', 'https://jx.bhs6.com/api/?key=3b0f9783d81fb21a99db6bf161fac26d&url='),
    ('推荐', 'https://jxjson.icu/neibu.php?url='),
    ('臻享', 'https://jk.123zy.cool/jx/jx.php?url='),
    ('1080解析', 'https://zy.qiaoji8.com/gouzi.php?url='),
    ('反弹', 'http://110.40.85.39:81/jxxx/api.php?url='),
    ('优选', 'http://1.94.221.189:88/algorithm.php?url='),
    ('皮皮虾', 'http://jiexi.52ppx.top/lxjson.php?url='),
)


def parse_public_url(raw, base):

    target = base + urllib.parse.quote(raw, safe="!'()*")
    for _ in range(2):
        try:
            r = requests.get(target, headers=HEADERS, timeout=20)
            body = r.text or ''
            resolved = resolve_parse(body)
            if resolved and is_http_url(resolved):
                return resolved
        except Exception:
            pass
    return ''


def parse_public(raw):

    now = time.time()
    for name, base in sorted(PUBLIC_JSON_PARSES,
                             key=lambda kv: -_pid_score(kv[0], now)):
        st = _pid_stats.setdefault(name, {'ok': 0, 'bad': 0, 'ts': 0.0})
        resolved = parse_public_url(raw, base)
        st['ts'] = now
        if resolved:
            st['ok'] += 1
            return resolved
        st['bad'] += 1
    return ''


class YingtanMediaProxy:

    _inst = None
    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls):
        if cls._inst is None:
            with cls._inst_lock:
                if cls._inst is None:
                    cls._inst = cls()
        return cls._inst

    def __init__(self):
        self._srv = None
        self._port = 0
        self._items = {}
        self._seq = 0
        self._lock = threading.Lock()

    def _ensure_server(self):
        with self._lock:
            if self._srv is not None:
                return True
            try:
                import http.server as http_server
                import socketserver
                outer = self

                class Handler(http_server.BaseHTTPRequestHandler):
                    protocol_version = 'HTTP/1.1'

                    def log_message(self, *args):
                        pass

                    def do_HEAD(self):
                        outer._handle(self)

                    def do_GET(self):
                        outer._handle(self)

                class Server(socketserver.ThreadingMixIn, http_server.HTTPServer):
                    daemon_threads = True
                    allow_reuse_address = True

                self._srv = Server(('127.0.0.1', 0), Handler)
                self._port = self._srv.server_address[1]
                threading.Thread(target=self._srv.serve_forever,
                                 kwargs={'poll_interval': 0.3}, daemon=True).start()
                return True
            except Exception:
                self._srv = None
                return False

    @staticmethod
    def _ext_mime(url):
        path = urllib.parse.urlparse(url or '').path.lower()
        ext = path[path.rfind('.'):] if '.' in path else ''
        return {'.mp4': 'video/mp4', '.mkv': 'video/x-matroska',
                '.flv': 'video/x-flv', '.ts': 'video/mp2t',
                '.avi': 'video/x-msvideo', '.mov': 'video/quicktime'}.get(ext, 'video/mp4')

    SNIFF_WINDOW = 1024        

    @staticmethod
    def _sniff_head(head, url):

        shift, ctype = 0, ''
        win = YingtanMediaProxy.SNIFF_WINDOW
        if head:
            i = head.find(b'\x1a\x45\xdf\xa3', 0, win)
            j = head.find(b'ftyp', 0, win)
            if j >= 4 and not (8 <= int.from_bytes(head[j - 4:j], 'big') <= 64):
                j = -1
            if i >= 0 and (j < 4 or i <= j - 4):
                shift, ctype = i, 'video/x-matroska'
            elif j >= 4:
                shift = j - 4
                ctype = 'video/quicktime' if head[j + 4:j + 6] == b'qt' else 'video/mp4'
            elif head[:3] == b'FLV':
                ctype = 'video/x-flv'
            elif len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
                ctype = 'video/mp2t'
        return shift, ctype or YingtanMediaProxy._ext_mime(url)

    @staticmethod
    def _parse_range(header, total):
        start, end = 0, total - 1
        if header:
            match = re.search(r'bytes=(\d*)-(\d*)', header)
            if match:
                first, last = match.group(1), match.group(2)
                if first == '' and last:
                    start = max(0, total - int(last))
                else:
                    start = int(first or 0)
                    end = int(last) if last else total - 1
        end = min(end, total - 1)
        return start, max(start, end)

    def _fetch_once(self, item, start, end):

        shift = int(item.get('shift') or 0)
        expected = start + shift
        want = end - start + 1
        headers = dict(item.get('headers') or {})
        headers['Range'] = 'bytes=%d-%d' % (expected, end + shift)
        headers['Accept-Encoding'] = 'identity'
        response = None
        try:
            response = _http_get(item['url'], headers=headers, stream=True, expect=(206,), max_proxy_try=8,
                                timeout=(10, 30), allow_redirects=True)
            if response.status_code != 206:
                return b''
            content_range = response.headers.get('Content-Range') or ''
            match = re.match(r'bytes\s+(\d+)-(\d+)/(\d+|\*)', content_range, re.I)
            if not match or int(match.group(1)) != expected:
                return b''
            if match.group(3) != '*':
                item['size'] = int(match.group(3))
            chunks, got = [], 0
            for chunk in response.iter_content(65536):
                if not chunk:
                    continue
                chunks.append(chunk)
                got += len(chunk)
                if got >= want:
                    break
            return b''.join(chunks)[:want] if got >= want else b''
        except Exception:
            return b''
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass

    def _renew(self, item):

        resolver = item.get('resolver')
        if not resolver:
            return ''
        try:
            fresh = resolver()
        except Exception:
            fresh = ''
        return fresh or ''

    def _fetch(self, item, start, end):
        data = self._fetch_once(item, start, end)
        if data:
            return data

        fresh = self._renew(item)
        if not fresh or fresh == item.get('url'):
            return b''
        old_size = int(item.get('size') or 0)
        item['url'] = fresh
        item['shift'] = 0
        item['size'] = 0
        head = self._fetch_once(item, 0, YingtanMediaProxy.SNIFF_WINDOW - 1)
        if head:
            item['shift'], item['ctype'] = self._sniff_head(head, item['url'])
        data = self._fetch_once(item, start, end)

        if old_size and int(item.get('size') or 0) != old_size:
            return b''
        return data

    def register(self, url, headers=None, resolver=None):
 
        if not is_http_url(url):
            return url
        item = {'url': url, 'headers': dict(headers or PARSE_HEADERS), 'shift': 0, 'size': 0,
                'resolver': resolver}
        head = self._fetch(item, 0, YingtanMediaProxy.SNIFF_WINDOW - 1)
        if not head or not item.get('size'):
            return url

        if not item.get('ctype'):
            item['shift'], item['ctype'] = self._sniff_head(head, item['url'])
        if item['size'] <= item['shift'] or not self._ensure_server():
            return url
        with self._lock:
            self._seq += 1
            sid = '%08x' % ((self._seq * 2654435761) & 0xffffffff)
            self._items[sid] = item
            if len(self._items) > 32:
                for old in list(self._items)[:16]:
                    self._items.pop(old, None)
        return 'http://127.0.0.1:%d/s/%s' % (self._port, sid)

    def _handle(self, handler):
        try:
            parts = handler.path.split('?')[0].strip('/').split('/')
            if len(parts) != 2 or parts[0] != 's':
                raise ValueError('bad path')
            with self._lock:
                item = self._items.get(parts[1])
            if not item:
                raise ValueError('expired')
            total = int(item.get('size') or 0) - int(item.get('shift') or 0)
            if total <= 0:
                raise ValueError('bad size')
            start, end = self._parse_range(handler.headers.get('Range'), total)
            has_range = bool(handler.headers.get('Range'))
            handler.send_response(206 if has_range else 200)
            handler.send_header('Content-Type', item.get('ctype') or self._ext_mime(item['url']))
            handler.send_header('Accept-Ranges', 'bytes')
            handler.send_header('Content-Length', str(end - start + 1))
            if has_range:
                handler.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, total))
            handler.end_headers()
            if handler.command == 'HEAD':
                return
            position = start
            while position <= end:

                block_end = min(end, position + 16 * 1024 * 1024 - 1)
                data = self._fetch(item, position, block_end)
                if not data:
                    return
                handler.wfile.write(data)
                handler.wfile.flush()
                position += len(data)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            try:
                handler.send_response(502)
                handler.send_header('Content-Length', '0')
                handler.end_headers()
            except Exception:
                pass


def probe_media(url, timeout=8):

    if not is_http_url(url):
        return False
    try:
        rsp = _http_get(url, headers=dict(PARSE_HEADERS, Range='bytes=0-1023'),
                        expect=(200, 206), timeout=timeout, stream=True, allow_redirects=True)
        try:
            if rsp.status_code not in (200, 206):
                return False
            head = next(rsp.iter_content(1024), b'')
            return bool(head)
        finally:
            rsp.close()
    except Exception:
        return False


def probe_stream(url, timeout=8):
 
    if not is_http_url(url):
        return False
    try:
        rsp = _http_get(url, headers=PARSE_HEADERS, expect=(200,), timeout=timeout,
                        stream=True, allow_redirects=True)
        try:
            if rsp.status_code != 200:
                return False
            head = next(rsp.iter_content(2048), b'')
            return b'#EXTM3U' in head
        finally:
            rsp.close()
    except Exception:
        return False



_sibling_lines = {}
_good_pid = {}


def _bust(url, salt=None):

    sep = '&' if '?' in url else '?'
    return '%s%sv=%s' % (url, sep, salt if salt is not None else int(time.time() * 1000))


def resolve_fresh(original, four_k):

    pids = PARSE_FALLBACK_4K if four_k else PARSE_FALLBACK_WEB
    got = parse_with_fallback(original, pids)
    if got and _alive(got, four_k):
        return got

    for pid in pids:
        if _budget_left() <= 0:
            break
        fresh = parse_url_once(_bust(original), pid, PARSE_API)
        if fresh and _alive(fresh, four_k):
            return fresh
    return got or ''


def _link_ttl(url):

    try:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if 'X-Amz-Date' in query and 'X-Amz-Expires' in query:
            stamp = time.mktime(time.strptime(query['X-Amz-Date'], '%Y%m%dT%H%M%SZ')) - time.timezone
            left = int(stamp + int(query['X-Amz-Expires']) - time.time())
            return max(0, left - 30)     
    except Exception:
        pass
    return 0


def renew_resolver(original, is4k):

    def _renew():
        hit = _good_pid.get(original)
        pid = hit[0] if hit else ((PARSE_FALLBACK_4K if is4k else PARSE_FALLBACK_WEB)[0])
        base = hit[1] if hit else PARSE_API
        for attempt in range(4):
            if _budget_left() <= 0:
                break
            fresh = parse_url_once(_bust(original, int(time.time() * 1000) + attempt), pid, base)
            if fresh and (probe_media(fresh) if is4k else probe_stream(fresh)):
                return fresh
            time.sleep(min(0.8 + attempt * 0.6, 2.0))
        if _budget_left() <= 0:
            return ''
        return parse_url_once(_bust(original), pid, base)
    return _renew


def proxy_4k_media(url, resolver=None):

    if not is_http_url(url) or is_stream_url(url):
        return url
    try:
        return YingtanMediaProxy.instance().register(url, PARSE_HEADERS, resolver)
    except Exception:
        return url


def _resolve_line(original, four_k):

    if four_k:
        return parse_with_fallback(original, PARSE_FALLBACK_4K)
    if is_stream_url(original):
        return original
    resolved = parse_with_fallback(original, PARSE_FALLBACK_WEB)
    if not resolved:
        resolved = parse_public(original)
    return resolved


def _alive(resolved, four_k):

    if not resolved:
        return False
    if four_k and not is_stream_url(resolved):
        return probe_media(resolved)
    if is_stream_url(resolved):
        return probe_stream(resolved)
    return True


def _warm_lines(raw_urls):

    for raw in raw_urls:
        if not is_4k_source(raw):
            continue
        now = time.time()
        cached = _play_cache.get(raw)
        if cached and cached[0] > now:
            continue
        _set_deadline(30)
        try:
            got = resolve_fresh(raw, True)
        except Exception:
            got = ''
        finally:
            _set_deadline(0)
        if got:
            ttl = _link_ttl(got) or PLAY_CACHE_TTL
            _play_cache[raw] = (now + min(max(ttl, 60), 1800), got)



REFRESH_INTERVAL = 180        
REFRESH_MAX_LINES = 4         
_refresher_on = False


def _parse_healthy():

    try:
        target = '%s%s&parsesId=%d' % (PARSE_API, urllib.parse.quote('http://v.qq.com/', safe="!'()*"),
                                      PARSE_ID_WEB)
        rsp = requests.get(target, headers=PARSE_HEADERS, timeout=10)
        return rsp.status_code == 200
    except Exception:
        return False


def _start_refresher():
    global _refresher_on
    if _refresher_on:
        return
    _refresher_on = True

    def loop():
        while True:
            time.sleep(REFRESH_INTERVAL)
            try:
                if not _sibling_lines:
                    continue
                now = time.time()
                pending = [r for r in list(_sibling_lines)[:REFRESH_MAX_LINES]
                           if not (_play_cache.get(r) or (0,))[0] > now]
                if not pending:
                    continue
                if not _parse_healthy():
                    continue          
                for raw in pending:
                    _set_deadline(30)
                    try:
                        got = resolve_fresh(raw, is_4k_source(raw))
                    except Exception:
                        got = ''
                    finally:
                        _set_deadline(0)
                    if got:
                        ttl = _link_ttl(got) or PLAY_CACHE_TTL
                        _play_cache[raw] = (now + min(max(ttl, 60), 1800), got)
            except Exception:
                pass
    threading.Thread(target=loop, daemon=True).start()


def play(play_id):

    _set_deadline(PARSE_BUDGET)
    try:
        return _play(play_id)
    finally:
        _set_deadline(0)


def _play(play_id):

    original = decrypt_lvdou(play_id)
    if not original:
        return {'parse': 0, 'url': '', 'header': dict(PARSE_HEADERS)}


    if is_ldmax_url(original):
        decrypted = decrypt_ldmax(original)
        if decrypted:
            original = decrypted


    new_base, original = split_embedded_parse(original)
    if new_base:
        adopt_parse_api(new_base)
    if not original:
        return {'parse': 0, 'url': '', 'header': dict(PARSE_HEADERS)}

    four_k = is_4k_source(original)
    now = time.time()


    cached = _play_cache.get(original)
    if cached and cached[0] > now:
        hit = cached[1]
        if four_k and hit and not probe_media(hit):

            fresh = resolve_fresh(original, four_k)
            hit = fresh or hit
        if hit:
            url = (proxy_4k_media(hit, renew_resolver(original, four_k))
                   if four_k else hit)
            return {'parse': 0, 'url': url, 'header': dict(PARSE_HEADERS)}

    resolved = resolve_fresh(original, four_k)
    if not resolved or not _alive(resolved, four_k):

        sibs = [x for x in _sibling_lines.get(original, []) if x != original]
        sibs.sort(key=lambda x: 0 if is_4k_source(x) == four_k else 1)
        for alt in sibs[:2]:
            if _budget_left() <= 0:
                break
            alt4k = is_4k_source(alt)
            got = resolve_fresh(alt, alt4k)
            if got and _alive(got, alt4k):
                resolved, four_k = got, alt4k
                break

    if not resolved:
        if four_k:
            resolved = original            
        elif is_media_url(original):
            resolved = original
    if resolved:

        ttl = _link_ttl(resolved) or PLAY_CACHE_TTL
        _play_cache[original] = (now + min(max(ttl, 60), 1800), resolved)

    if not resolved:
        return {'parse': 0, 'url': '', 'header': dict(PARSE_HEADERS)}

    url = (proxy_4k_media(resolved, renew_resolver(original, four_k))
           if four_k and not is_stream_url(resolved) else resolved)
    return {'parse': 0, 'url': url, 'header': dict(PARSE_HEADERS)}


class Spider(Spider):
    def getName(self):
        return '🎬 影探4K'

    def init(self, extend=''):
        self.extend = extend or ''

    def isVideoFormat(self, url):
        return is_media_url(url)

    def manualVideoCheck(self):
        return False

    def homeContent(self, filter):
        return home(self.extend)

    def homeVideoContent(self):
        return home_vod()

    def categoryContent(self, tid, pg, filter, extend):
        return category(tid, pg, extend)

    def detailContent(self, ids):
        return detail(ids)

    def searchContent(self, key, quick, pg='1'):
        return search(key, pg)

    def playerContent(self, flag, id, vipFlags):
        return play(id)

    def localProxy(self, param):
        return None

    def destroy(self):
        pass