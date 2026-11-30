# -*- coding: utf-8 -*-
# 影探4K 融合版（鱼壳 webhtv 站点注入用 Python Spider）— 优化修复版
#
# 本版在"融合版"基础上做了实测驱动的修复（2026-11-28 逐项跑通验证）：
#
# 【搜索】本次重点修复
#   1) 搜索接口只返回一页（实测最多 20 条、忽略 pg/limit 参数），
#      旧版的 paginated() 在接口不给 pagecount 时会"凭空造"总页数，
#      导致 App 里第 2 页起永远是同一批结果、还能无限下拉。
#      → 搜索改为单页语义（page=1, pagecount=1），并跨页去重。
#   2) 关键词带空格/括号/·等符号时接口直接 0 结果（实测"庆 余年"、"庆余年(第二季)"=0），
#      → 增加归一化重试（全角转半角、去空白与标点）。
#   3) 接口搜不到时不再直接给空列表，
#      → 最后一级兜底：本地索引（首页推荐 + 各分类首页）按片名模糊匹配，
#        并把"完全匹配 > 前缀匹配 > 包含匹配"排序，能搜到接口搜不出的小众片。
#   4) 搜索异常时不再把异常抛给壳子（表现为"搜索失败"弹窗），改为吞掉并走兜底。
#
# 【其余修复】
#   5) CMS 请求最坏 3 次重试 × 12s × 5 域名 = 3 分钟卡死 → 加总预算 16s、重试降为 2 次。
#   6) 4K/网页解析源对 HTTP 500 的 pid（实测 1~4、12）每次都白等 → 一次即熔断，
#      且 500 不再被误判成"接口域名死亡"（域名在应答，只是该 pid 不适配这条链）。
#   7) pid 健康度改为落盘记忆：重启后不再从 pid1 重新扫（热启动 0.3s，冷启动 4~5s）。
#   8) 探活增加 Content-Type 判断：失效链常返回 200 + HTML"地址已失效"，
#      旧版只认 403/404，会把死链当活链缓存。
#   9) 缓存落盘改为临时文件 + 原子替换，避免进程被杀时把 JSON 写坏导致下次全丢。
#  10) init(extend) 支持配置：extend 可填 JSON（cms_domains/parse_apis/pid_min…），
#      或直接填一个 CMS 域名，换域名不用改文件。
#  11) 首页分类名里的垃圾名（如"②""③"）显示成"分类53"，不再污染筛选栏。
#
# 【本次新增：自主修复（Self-Repair）】
#  12) 自检：能主动体检 CMS 连通性 / 首页 / 解析源 / 缓存（self_diagnose）。
#  13) 自修：解析全败、CMS 全域名失败、定时自检失败时，自动解除熔断、撤销域名冷却、
#      清掉坏缓存、重置域名记忆，然后重试一次——不需要你手改文件或重启壳子。
#  14) 修复日志：每次修复的时间、触发原因、动作都写进 .yingtan4k_hosts.json，
#      用 health_report() 或 Spider.selfRepair() 随时查看。
#  15) 修复不会无限循环：一次播放只修一次、同类故障 60s 内不重复修；
#      只有"解析全败"才多花一次约 10s 的重试预算，正常播放不受影响。
#      手动入口：Spider.selfRepair()（强制修一次）、Spider.diagnose()（体检报告）。
#
# 【两层自愈：本文件只负责第一层】
#  L1（本文件）：规则自愈——解熔断、清坏缓存、重置域名记忆、重试一次，0 成本、当场完成。
#  L2（外挂代理）：L1 仍失败才升级——写 level=2 日志 + L1 现场快照，
#      由电脑/NAS 上的「影探4K-外挂自修代理.py」调模型出补丁、五道校验、回写文件，
#      成功后写 .repair_agent_ack.json 回执，同一指纹不再重复升级。
#      升级入口 _escalate()；等不及定时任务可把 LOCAL_AGENT_WAKE 改 True 就地唤醒代理。
#  注：L1 是规则化自愈，不调用大模型；只动缓存/熔断/域名状态，不删你的文件。
#
# 【两版融合（2026-11-28）】本版 = 强化融合版底座 + 简版的两项优点：
#   A) 解析并发竞速：可用 pid（含熔断半开复测）同时并发请求，
#      谁先返回有效播放地址用谁，冷启动最坏耗时从串行 18s 预算降到约 5s；
#      健康度记账仍在主线程完成，线程只做纯请求。
#   B) 4K 长缓存：云盘签名链有效期长，4K 解析结果缓存 24 小时，
#      每次播放前仍用 1 字节探活（含 Content-Type HTML 识别），失效立即重新换链；
#      网页临时链维持 5 秒短缓存不变。
#   另：热路径（解析/探活/CMS）改用全局 requests.Session 复用连接。
# 用法：把本文件放到手机 /sdcard/py/影探4K.py
#       站点配置 api 填 file:///sdcard/py/影探4K.py
import base64
import json
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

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

# ---------------------------------------------------------------------------
# 解析接口（fys.lyyytv.cn 放映室）
#
# 历史 pid 变迁：3(亡) → 5/6(亡) → 7/8(亡) → 6/9 → 2026-11-28 实测 7(网页) / 9(4K) 可用
#   7 = 网页线路（腾讯/爱奇艺/芒果/优酷/B站 页面地址 → m3u8 临时链）
#   9 = 4K 直链（ym4kjx 下的 mp4/mkv → 联通云盘 / 华为云 / 天翼云直链）
# 1~4、12 号现在固定还 500，属于"不适配"，会一次就熔断，不再反复拖时间。
# 服务商换编号时池内自发现，所以仍然不写死。
# ---------------------------------------------------------------------------
PARSE_API = 'http://fys.lyyytv.cn/api/index?appid=10001&videoUrl='
PARSE_ID_MIN = 1
PARSE_ID_MAX = 20

# ---------------------------------------------------------------------------
# 专线解析路线（2026-11-29 更新，整体对齐 bpy.js lazy 策略）
#   腾讯（qq.com）/ BL（bilibili.com）→ jx4k 接口；芒果（mgtv.com）→ fc8001 接口
#   成功 {"code":200,"url":"...m3u8/.mpd"} → parse:0 直链播放
#   失败（接口解不出/网络异常）→ 一律交壳子内置嗅探 parse:1（与 bpy.js 同款兜底，
#     壳子 webview 带站点登录态，可嗅到 B站 4K 等，fys 级联对这三条线路不再介入）
#   播放头与 bpy.js 同款安卓 Chrome UA（B站分片/接口请求均用此 UA）；
#   换 key/域名可 init(extend) 传 {"tencent_parse_api"/"bili_parse_api"/"mgtv_parse_api"}。
# ---------------------------------------------------------------------------
TENCENT_PARSE_API = 'https://jx4k.fuyingapi.top/api/?key=f9ecd007748997c6a81a83c425e9448a&url='
BILI_PARSE_API = TENCENT_PARSE_API  # BL 线路：同一 jx4k 接口
MGTV_PARSE_API = 'http://jiexi.fc8001.top/leZNmbHdSceTrNsR.php?url='
TENCENT_TIMEOUT = 8

# bpy.js 同款安卓 Chrome UA：专线接口请求与三条专线的播放器头都用它
JX_UA = 'Mozilla/5.0 (Linux; Android 11; M2012K11AC Build/RKQ1.211119.001) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36'
JX_HEADERS = {'User-Agent': JX_UA}

# ---------------------------------------------------------------------------
# 备用域名池（防"换域名"）
# ---------------------------------------------------------------------------
CMS_DOMAINS = (HOST,)
PARSE_APIS = (PARSE_API,)
HOST_TRY_LIMIT = 5
HOST_FAIL_THRESHOLD = 2
HOST_COOLDOWN = 300

# 单源请求超时（秒）：坏源快速跳过
PARSE_TIMEOUT = 5
# 解析并发数：同时只发 2 个请求，避免触发服务商限流封 IP（热启动时命中健康源，仍很快）
PARSE_CONCURRENCY = 2
# 单次解析总预算（秒）
PARSE_BUDGET = 18
# 失败后的短退避（秒）
PARSE_BACKOFF = 0.15

# CMS 请求：单次超时 / 重试次数 / 整体预算（旧版没有总预算，最坏能卡 3 分钟）
CMS_TIMEOUT = 10
CMS_RETRIES = 2
CMS_BUDGET = 16

HEADERS = {'User-Agent': 'okhttp/4.12.0'}
# 解析请求/回源头：对齐 JS 的 PH，避免 gzip 花屏
PARSE_HEADERS = {'User-Agent': 'okhttp/4.12.0', 'Accept-Encoding': 'identity'}
# 全局 Session：复用 TCP 连接，解析竞速/探活/CMS 明显提速（urllib3 连接池线程安全）
SESSION = requests.Session()

# baidu.con 前缀加密常量（对齐 yt4k.js）
DEC_PREFIX = 'https://baidu.con/'

# ---------------------------------------------------------------------------
# 分级缓存 TTL（秒）
#   网页线路：临时 m3u8，TTL 必须比它短（实测 5s 内仍可播，60s 后已"地址已失效"）
#   4K 直链：云盘签名链有效期长 → 24 小时缓存 + 每次播放前探活（失效自动重新换链）
#   直链 HLS：短暂缓存
#   兜底链：短缓存
# ---------------------------------------------------------------------------
WEB_TTL = 5
K4_TTL = 24 * 3600
STREAM_TTL = 10
FALLBACK_TTL = 60
PROBE_TIMEOUT = 3
CACHE_MAX_ENTRIES = 500
CACHE_SAVE_INTERVAL = 10

# ---- 可选：远程热修配置（留空则完全使用本地内置值）----
#   {"parse_api": "http://fys.lyyytv.cn/api/index?appid=10001&videoUrl=",
#    "tencent_parse_api": "https://jx4k.fuyingapi.top/api/?key=xxx&url=",
#    "bili_parse_api": "https://jx4k.fuyingapi.top/api/?key=xxx&url=",
#    "mgtv_parse_api": "http://jiexi.fc8001.top/leZNmbHdSceTrNsR.php?url=",
#    "cms_domains": ["http://cms.lyyytv.cn"],
#    "parse_apis": ["http://fys.lyyytv.cn/api/index?appid=10001&videoUrl="],
#    "pid_min": 1, "pid_max": 20, "web_ttl": 5, "k4_ttl": 180, "parse_timeout": 5}
REMOTE_CONFIG_URL = ''
REMOTE_CONFIG_TTL = 600

# ---------------------------------------------------------------------------
# 自主修复（Self-Repair）
#   触发条件：解析全败 / CMS 全部域名失败 / 定时自检失败
#   修复动作：解除 pid 熔断 → 撤销域名冷却 → 清坏缓存与过期缓存 → 重置域名记忆
#   节流：两次修复至少隔 60 秒，单次进程最多 30 次，防止网络长时间故障时反复重试
# ---------------------------------------------------------------------------
REPAIR_MIN_INTERVAL = 60
REPAIR_LOG_MAX = 20
REPAIR_MAX_PER_SESSION = 30
REPAIR_RETRY_BUDGET = 10   # 修复后重试解析的预算（秒），不占用正常的 18s 预算
LOCAL_AGENT_WAKE = False   # 桌面/NAS 上想省掉定时任务时可改 True：L1 失败即就地唤醒外挂代理
SELF_CHECK_INTERVAL = 1800  # 定时自检间隔（秒），30 分钟
DIAG_TIMEOUT = 6

PAGE_LIMIT = 20
FILTER_NAMES = {
    'class': '类型', 'area': '地区', 'lang': '语言', 'year': '年份',
    'letter': '字母', 'by': '排序', 'sort': '顺序',
}
HOME_CACHE_TTL = 6 * 3600
LOCAL_INDEX_TTL = 6 * 3600

_BASE64_RE = re.compile(r'(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?')
_LDMAX_RE = re.compile(r'^https?://ldmax\.cooom/', re.I)
_MEDIA_RE = re.compile(r'\.(?:mp4|m3u8?|flv|avi|mkv|ts|mov|wmv|webm|m4v|mpd)$', re.I)
_STREAM_RE = re.compile(r'\.(?:m3u8?|mpd)$', re.I)
_4K_HOST_RE = re.compile(r'(?:^|\.)(?:ym4kjx|hd4kjx|sd4kjx|mm4kjx|mv4kjx|vk4kjx)\.lyyytv\.cn$', re.I)
# 归一化用：空格、全角空格与常见中英文标点
_PUNCT_RE = re.compile(r'[\s\u3000·・:：,，、。．.！!？?（）()【】\[\]{}<>《》"\'~～—\-_/|]+')
# 有实际信息量的字符（中文/字母/数字）
_WORD_RE = re.compile(u'[A-Za-z0-9\u4e00-\u9fff]')

_home_cache = {}
_play_cache = {}
_last_cache_save = 0.0
_local_index = {'exp': 0.0, 'items': []}
# 自主修复用：最近一次解析请求的样本（给自检拿去试探解析源）
_probe_sample = {'raw': '', 'kind': ''}
_repair_state = {'last': 0.0, 'count': 0}
_repair_log = []
_last_self_check = time.time()


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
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


def norm_key(value):
    """关键词归一化：全角转半角 → 转小写 → 去空白与标点。用于模糊搜索兜底。"""
    s = text(value)
    if not s:
        return ''
    chars = []
    for ch in s:
        code = ord(ch)
        if code == 0x3000:
            chars.append(' ')
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(ch)
    s = ''.join(chars).lower()
    return _PUNCT_RE.sub('', s)


def _step_state(updates):
    """把若干键写进同一个状态文件（读-改-写，失败静默）。"""
    path = _state_file_path()
    if not path or not updates:
        return
    try:
        data = {}
        if os.path.exists(path):
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = object_of(f.read()) or {}
            except Exception:
                data = {}
        data.update(updates)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 健康度 + 熔断（内置实现，不依赖外部自愈引擎）
# ---------------------------------------------------------------------------
class EndpointHealth(object):
    """每个解析源一个计分板：成功多的排前面；连续失败到阈值就熔断（冷却）。

    熔断只是"暂时不主动试"，冷却结束后自动参与轮询；
    全部熔断时仍会半开复测一次，避免误杀已恢复的源。
    """

    def __init__(self, endpoints, fail_threshold=2, cooldown=300):
        self.threshold = fail_threshold
        self.cooldown = cooldown
        self._s = {}
        for e in endpoints:
            self._s[e] = {'ok': 0, 'fail': 0, 'open_until': 0.0, 'last_ok': 0.0, 'last_fail': 0.0}

    def _slot(self, pid):
        return self._s.setdefault(
            pid, {'ok': 0, 'fail': 0, 'open_until': 0.0, 'last_ok': 0.0, 'last_fail': 0.0})

    def ok(self, pid, latency=0.0):
        s = self._slot(pid)
        s['ok'] += 1
        s['fail'] = 0
        s['open_until'] = 0.0
        s['last_ok'] = time.time()

    def fail(self, pid, weight=1):
        """weight>1 用于"确定不适配"的失败（如 HTTP 5xx），一次就熔断。"""
        s = self._slot(pid)
        s['fail'] += max(1, int(weight))
        s['last_fail'] = time.time()
        if s['fail'] >= self.threshold:
            s['open_until'] = time.time() + self.cooldown

    def available(self):
        now = time.time()
        items = [(pid, s) for pid, s in self._s.items() if s['open_until'] <= now]
        items.sort(key=lambda kv: (-kv[1]['ok'], kv[1]['fail'], -kv[1]['last_ok'], kv[0]))
        return [pid for pid, _ in items]

    def cooling(self):
        now = time.time()
        items = [(pid, s) for pid, s in self._s.items() if s['open_until'] > now]
        items.sort(key=lambda kv: kv[1]['open_until'])
        return [pid for pid, _ in items]

    def report(self):
        lines = []
        for pid in sorted(self._s):
            s = self._s[pid]
            state = ('熔断中(%ds)' % int(max(0, s['open_until'] - time.time()))
                     if s['open_until'] > time.time() else '可用')
            lines.append('pid%-2d ok=%d fail=%d %s' % (pid, s['ok'], s['fail'], state))
        return '\n'.join(lines)

    # --- 持久化：热启动不用再从 pid1 扫 ---
    def export(self):
        return dict((str(pid), {'ok': s['ok'], 'fail': s['fail']})
                    for pid, s in self._s.items())

    def load(self, data):
        if not isinstance(data, dict):
            return
        for key, val in data.items():
            try:
                pid = int(key)
            except (TypeError, ValueError):
                continue
            if not isinstance(val, dict):
                continue
            s = self._slot(pid)
            try:
                s['ok'] = max(s['ok'], int(val.get('ok') or 0))
                s['fail'] = max(s['fail'], int(val.get('fail') or 0))
            except (TypeError, ValueError):
                continue

    def reset(self):
        """自主修复用：解除全部熔断，让冷却中的源重新参与轮询。返回被解除的个数。"""
        now = time.time()
        n = 0
        for s in self._s.values():
            if s['open_until'] > now or s['fail'] >= self.threshold:
                n += 1
            s['open_until'] = 0.0
            s['fail'] = 0
        return n


class RemoteConfig(object):
    """极简远程配置：拿到 JSON 就覆盖默认项，拿不到就静默用本地值。

    注意：不会在 import 时发请求，只在真正取值时（且超过 TTL）才拉一次。
    """

    def __init__(self, url='', defaults=None, ttl=600):
        self.url = text(url)
        self.defaults = dict(defaults or {})
        self.ttl = ttl
        self._cfg = dict(self.defaults)
        self._updated = 0.0

    def refresh(self, force=False):
        if not self.url:
            return False
        now = time.time()
        if not force and now - self._updated < self.ttl:
            return False
        self._updated = now
        try:
            data = SESSION.get(self.url, timeout=8).json()
            if isinstance(data, dict) and data:
                merged = dict(self.defaults)
                merged.update(data)
                self._cfg = merged
                return True
        except Exception:
            pass
        return False

    def set_local(self, key, value):
        """本地覆盖（init 传入的 extend 配置用），同时改当前值与默认值，
        否则默认值只在"现有值里没有该键"时才生效。"""
        self._cfg[key] = value
        self.defaults[key] = value

    def get(self, key, default=None):
        self.refresh()
        if key in self._cfg and self._cfg[key] is not None:
            return self._cfg[key]
        return self.defaults.get(key, default)


_cfg = RemoteConfig(REMOTE_CONFIG_URL, {
    'parse_api': PARSE_API,
    'tencent_parse_api': TENCENT_PARSE_API,
    'bili_parse_api': BILI_PARSE_API,
    'mgtv_parse_api': MGTV_PARSE_API,
    'pid_min': PARSE_ID_MIN,
    'pid_max': PARSE_ID_MAX,
    'parse_timeout': PARSE_TIMEOUT,
    'web_ttl': WEB_TTL,
    'k4_ttl': K4_TTL,
}, ttl=REMOTE_CONFIG_TTL)


def _int_cfg(key, default, low=None, high=None):
    try:
        value = int(_cfg.get(key, default))
    except (TypeError, ValueError):
        return default
    if low is not None and value < low:
        return default
    if high is not None and value > high:
        return default
    return value


def _pid_pool():
    lo = _int_cfg('pid_min', PARSE_ID_MIN, 1, 99)
    hi = _int_cfg('pid_max', PARSE_ID_MAX, 1, 99)
    if hi < lo:
        lo, hi = hi, lo
    return tuple(range(lo, hi + 1))


_health_web = EndpointHealth(_pid_pool(), 2, 300)
_health_4k = EndpointHealth(_pid_pool(), 2, 300)


# ---------------------------------------------------------------------------
# 域名池：记住上次可用的域名优先用，其余按健康度轮换，全挂时派生兜底
# ---------------------------------------------------------------------------
class HostPool(object):
    PREFIXES = ('www', 'api', 'cms', 'fys', 'm', 'v')

    def __init__(self, name, urls, cfg_key='', state_file='', allow_derive=True):
        self.name = name
        self.cfg_key = cfg_key
        self.state_file = state_file
        self.allow_derive = allow_derive
        self._urls = [text(u) for u in urls if text(u)]
        self._s = {}
        self._good = ''

    def add(self, urls):
        """运行时追加候选域名（ini 配置 / 远程配置用）。"""
        for u in list_of(urls):
            u = text(u)
            if u and u not in self._urls:
                self._urls.append(u)

    def _slot(self, url):
        return self._s.setdefault(url, {'ok': 0, 'fail': 0, 'last_ok': 0.0, 'bad_until': 0.0})

    def ok(self, url):
        s = self._slot(url)
        s['ok'] += 1
        s['fail'] = 0
        s['bad_until'] = 0.0
        s['last_ok'] = time.time()
        if url != self._good:
            self._good = url
            self._save_state()

    def fail(self, url):
        s = self._slot(url)
        s['fail'] += 1
        if s['fail'] >= HOST_FAIL_THRESHOLD:
            s['bad_until'] = time.time() + HOST_COOLDOWN
            if url == self._good:
                self._good = ''
                self._save_state()

    def reset_bad(self):
        """自主修复用：撤销所有域名冷却并清零失败计数。返回被撤销的个数。"""
        now = time.time()
        n = 0
        for s in self._s.values():
            if s['bad_until'] > now:
                n += 1
            s['bad_until'] = 0.0
            s['fail'] = 0
        return n

    def forget_good(self):
        """自主修复用：忘掉"上次可用域名"，让候选重新按顺序轮换。"""
        if self._good:
            self._good = ''
            self._save_state()
            return True
        return False

    def good(self):
        return self._good

    def set_good(self, url):
        url = text(url)
        if url.startswith(('http://', 'https://')):
            self._good = url

    def _all(self):
        urls = list(self._urls)
        if self.cfg_key:
            extra = _cfg.get(self.cfg_key, None)
            if isinstance(extra, (list, tuple)):
                for u in extra:
                    u = text(u)
                    if u and u not in urls:
                        urls.append(u)
        return urls

    def _derive(self, sample):
        """从样本域名派生常见子域候选（仅在配置候选全部不可用时兜底）。"""
        try:
            parsed = urllib.parse.urlparse(text(sample))
        except Exception:
            return []
        host = parsed.hostname or ''
        parts = host.split('.')
        if len(parts) < 2:
            return []
        root = '.'.join(parts[-2:])
        out = []
        for pre in self.PREFIXES:
            if pre == parts[0]:
                continue
            url = '%s://%s.%s' % (parsed.scheme or 'http', pre, root)
            if parsed.path and parsed.path != '/':
                url += parsed.path
            if parsed.query:
                url += '?' + parsed.query
            out.append(url)
        return out

    def candidates(self, limit=None):
        base = self._all()
        if not base:
            return []
        now = time.time()
        ordered = []
        if self._good:
            ordered.append(self._good)
        rest = [u for u in base if u != self._good]
        rest.sort(key=lambda u: (self._slot(u)['bad_until'] > now,
                                 -self._slot(u)['ok'],
                                 self._slot(u)['fail'],
                                 -self._slot(u)['last_ok']))
        ordered.extend(rest)
        if self.allow_derive:
            for u in self._derive(base[0]):
                if u not in ordered:
                    ordered.append(u)
        limit = HOST_TRY_LIMIT if limit is None else limit
        return ordered[:max(1, limit)]

    def report(self):
        lines = ['%s（上次可用：%s）' % (self.name, self._good or '无')]
        for url in self._all():
            s = self._slot(url)
            state = '冷却中' if s['bad_until'] > time.time() else '可用'
            lines.append('  %s ok=%d fail=%d %s' % (url, s['ok'], s['fail'], state))
        return '\n'.join(lines)

    def _save_state(self):
        _step_state({'%s_good' % self.name: self._good})

    def load_state(self):
        path = self.state_file
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = object_of(f.read()) or {}
            self.set_good(text(data.get('%s_good' % self.name)))
        except Exception:
            pass


def _state_file_path():
    try:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), '.yingtan4k_hosts.json')
    except Exception:
        return ''


def _fail_log_path():
    base = _state_file_path()
    return os.path.join(os.path.dirname(base), '.yingtan4k_errorlog.jsonl') if base else ''


def _record_failure(where, err, extra=None, level=1):
    """
    结构化失败日志（外挂自修代理读它来判断要不要让模型改代码）。
    一行一个 JSON，字段：t / level / where / msg / tb / ctx。
      level=1 → L1 规则自愈就处理完了，仅供排查；
      level=2 → L1 已尽力仍失败，请外挂代理（模型）接手。
    单文件超过 300KB 自动滚动为 .1 备份，只留一份，避免塞满手机存储。
    """
    path = _fail_log_path()
    if not path:
        return
    try:
        import traceback
        rec = {
            't': int(time.time()),
            'level': int(level),
            'where': text(where)[:40],
            'msg': text(err)[:400],
            'tb': (traceback.format_exc() or '')[-1500:] if err is not None and not isinstance(err, str) else '',
            'ctx': extra if isinstance(extra, dict) else {},
        }
        try:
            if os.path.exists(path) and os.path.getsize(path) > 300 * 1024:
                os.replace(path, path + '.1')
        except Exception:
            pass
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass


_cms_hosts = HostPool('cms', CMS_DOMAINS, 'cms_domains', _state_file_path())
_parse_hosts = HostPool('parse', PARSE_APIS, 'parse_apis', _state_file_path())


def _cms_base(url):
    url = text(url)
    if not url:
        return ''
    if not url.startswith(('http://', 'https://')):
        url = 'http://' + url
    return url.rstrip('/')


def _api_base(url):
    url = text(url)
    if not url:
        return ''
    if not url.startswith(('http://', 'https://')):
        url = 'http://' + url
    if 'videoUrl=' in url:
        return url
    return url.rstrip('/') + '/api/index?appid=10001&videoUrl='


# ---------------------------------------------------------------------------
# 缓存：分级 TTL + 落盘（原子写）+ 长 TTL 源的使用前探活
# ---------------------------------------------------------------------------
def _cache_file_path():
    try:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), '.yingtan4k_play_cache.json')
    except Exception:
        return ''


def load_play_cache():
    path = _cache_file_path()
    if not path:
        return
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    now = time.time()
    for key, item in data.items():
        try:
            if isinstance(item, dict):
                exp, url = float(item.get('exp') or 0), text(item.get('url'))
                pid = item.get('pid') if isinstance(item.get('pid'), int) else None
                kind = text(item.get('kind')) or 'web'
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                exp, url = float(item[0]), text(item[1])
                pid = item[2] if len(item) >= 3 and isinstance(item[2], int) else None
                kind = 'web'
            else:
                continue
            if exp > now and url:
                _play_cache[text(key)] = {'exp': exp, 'url': url, 'pid': pid, 'kind': kind}
        except Exception:
            continue


def save_play_cache(force=False):
    """写回本地文件：节流 + 只存未过期条目 + 条数上限 + 原子替换。"""
    global _last_cache_save
    now = time.time()
    if not force and now - _last_cache_save < CACHE_SAVE_INTERVAL:
        return
    _last_cache_save = now
    path = _cache_file_path()
    if not path:
        return
    try:
        alive = {}
        for key, item in list(_play_cache.items()):
            if item['exp'] > now and item['url']:
                alive[key] = item
        if len(alive) > CACHE_MAX_ENTRIES:
            ordered = sorted(alive.items(), key=lambda kv: kv[1]['exp'], reverse=True)[:CACHE_MAX_ENTRIES]
            alive = dict(ordered)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(alive, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass
    # 顺手把 pid 健康度落盘，重启后热启动
    try:
        _step_state({
            'pid_web': _health_web.export(),
            'pid_4k': _health_4k.export(),
        })
    except Exception:
        pass


def probe_alive(url):
    """轻量探活：Range 只取 1 字节，3 秒超时。

    失效判定：403/404/405/410，或返回 200 但内容是 HTML（云盘/解析商常见
    "地址已失效"页面，旧版会把这种死链当成活链缓存）。
    探测本身网络异常时视为有效，避免网络抖动误杀好缓存。
    """
    if not is_http_url(url):
        return False
    try:
        rsp = SESSION.get(url, headers=dict(PARSE_HEADERS, Range='bytes=0-1'),
                          timeout=PROBE_TIMEOUT, allow_redirects=True, stream=True)
        code = rsp.status_code
        alive = code not in (403, 404, 405, 410)
        ctype = text(rsp.headers.get('Content-Type')).lower()
        if alive and 'html' in ctype:
            alive = False
        rsp.close()
        return alive
    except Exception:
        return True


def get_cached(key, kind):
    item = _play_cache.get(key)
    if not item:
        return None
    if item['exp'] <= time.time() or not item['url']:
        _play_cache.pop(key, None)
        return None
    if item['kind'] == '4k' and kind == '4k' and not probe_alive(item['url']):
        print('影探4K：4K 缓存直链已失效，作废缓存并重新换链')
        _play_cache.pop(key, None)
        save_play_cache(force=True)
        return None
    return item['url']


def put_cache(key, url, kind, pid=None, ttl=None):
    if not key or not url:
        return
    if ttl is None:
        ttl = {'web': WEB_TTL, '4k': K4_TTL, 'stream': STREAM_TTL, 'fallback': FALLBACK_TTL}.get(kind, WEB_TTL)
    _play_cache[key] = {'exp': time.time() + ttl, 'url': url, 'pid': pid, 'kind': kind}
    save_play_cache()


def purge_cache():
    """清掉内存里已过期的缓存条目，返回清理条数（自主修复用）。"""
    now = time.time()
    dead = [k for k, v in list(_play_cache.items()) if v.get('exp', 0) <= now or not v.get('url')]
    for k in dead:
        _play_cache.pop(k, None)
    if dead:
        save_play_cache(force=True)
    return len(dead)


def drop_cache_for(raw):
    """按原始地址作废单条缓存（自主修复用），返回是否真的删掉了。"""
    if not raw:
        return False
    item = _play_cache.pop(raw, None)
    if item:
        save_play_cache(force=True)
    return bool(item)


# ---------------------------------------------------------------------------
# 网络请求
# ---------------------------------------------------------------------------
def get_json(url, headers=None, timeout=12, retries=CMS_RETRIES):
    """取 JSON：偶发 5xx / 网关空响应时短退避重试，重试次数可配。"""
    headers = HEADERS if headers is None else headers
    last = ''
    for attempt in range(max(1, retries)):
        if attempt:
            time.sleep(0.3 * attempt)
        try:
            rsp = SESSION.get(url, headers=headers, timeout=max(2, timeout), allow_redirects=True)
            if rsp.status_code >= 500:
                last = 'HTTP %s' % rsp.status_code
                continue
            data = object_of(rsp.text)
            if data:
                return data
            last = 'HTTP %s 空响应' % rsp.status_code
        except Exception as e:
            last = '%s: %s' % (e.__class__.__name__, str(e)[:60])
    raise Exception('影探4K：接口未返回有效 JSON（%s）' % last)


def _cms_once(path, query):
    """单轮 CMS 尝试：域名池轮换 + 总预算。

    返回 (data, last_error_text, business_error)。business_error 不为 None 表示
    域名是通的，只是接口回了业务错误码（这种情况不触发自主修复，直接抛给上层）。
    """
    last = ''
    deadline = time.time() + CMS_BUDGET
    for base in _cms_hosts.candidates():
        base = _cms_base(base)
        if not base:
            continue
        remain = deadline - time.time()
        if remain <= 1.5:
            last = last or '预算用尽'
            break
        try:
            data = get_json('%s/api.php/app/%s?%s' % (base, path, query),
                            timeout=min(CMS_TIMEOUT, remain), retries=CMS_RETRIES)
        except Exception as e:
            last = '%s → %s' % (base, str(e)[:70])
            _cms_hosts.fail(base)
            continue
        _cms_hosts.ok(base)
        code = data.get('code')
        if code is not None:
            try:
                ok = int(code) in (1, 200)
            except (TypeError, ValueError):
                ok = False
            if not ok:
                return None, last, Exception('影探4K：CMS 请求失败（code=%s）' % code)
        return data, '', None
    return None, last, None


def cms(path, params=None):
    """CMS 请求：域名池轮换 + 总预算；全部域名失败时自主修复一次再重试。

    只要域名连得上、返回合法 JSON 就算健康；code 业务错误只报错、不拉黑域名。
    """
    params = params or {}
    query = urllib.parse.urlencode(params)
    data, last, err = _cms_once(path, query)
    if data is not None:
        return data
    if err is not None:
        raise err
    if self_repair('CMS 全部域名失败'):
        data, last2, err2 = _cms_once(path, query)
        if data is not None:
            return data
        if err2 is not None:
            raise err2
        last = last2 or last
    _escalate('cms', last, {'path': path, 'query': query})
    raise Exception('影探4K：CMS 域名全部不可用（%s）' % last)


# ---------------------------------------------------------------------------
# 自主修复（Self-Repair）：自检 → 解除熔断/清坏缓存/重置域名记忆 → 重试一次
#   说明：这是规则化自愈，不调用任何大模型；只动运行期状态，不删用户文件。
# ---------------------------------------------------------------------------
def _diag_cms():
    """轻量体检 CMS：直接打一次 nav，返回 (是否正常, 耗时毫秒, 错误)。"""
    t0 = time.time()
    base = _cms_base((_cms_hosts.candidates(1) or [HOST])[0])
    if not base:
        return False, 0, '无可用候选域名'
    try:
        data = get_json('%s/api.php/app/nav?token=' % base, timeout=DIAG_TIMEOUT, retries=1)
    except Exception as e:
        return False, int((time.time() - t0) * 1000), '%s: %s' % (e.__class__.__name__, str(e)[:60])
    if not list_of(data.get('list')):
        return False, int((time.time() - t0) * 1000), '导航为空'
    return True, int((time.time() - t0) * 1000), ''


def _diag_parse():
    """轻量体检解析源：拿最近一次真实播放地址，用当前最优 pid 试一次，返回 (是否可用, 说明)。"""
    sample, kind = _probe_sample.get('raw', ''), _probe_sample.get('kind', '')
    if not sample or kind not in ('web', '4k'):
        return False, '暂无样本（还没播放过）'
    health = _health_4k if kind == '4k' else _health_web
    pids = health.available()[:2]
    for pid in pids:
        api = (_parse_hosts.candidates(1) or [PARSE_API])[0]
        resolved, reason, responded = parse_one(sample, pid, api)
        if resolved:
            return True, 'pid %d 可用' % pid
    return False, 'pid %s 均未解出' % (pids or '无')


def self_diagnose(deep=False):
    """主动体检：CMS、缓存、解析源（deep=True 时用真实样本试探）。返回报告 dict。"""
    report = {}
    ok, ms, err = _diag_cms()
    report['cms'] = {'ok': ok, 'ms': ms, 'err': err}
    now = time.time()
    alive = [v for v in _play_cache.values() if v.get('exp', 0) > now]
    report['cache'] = {
        'total': len(_play_cache),
        'alive': len(alive),
        'expired': len(_play_cache) - len(alive),
        '4k': len([v for v in alive if v.get('kind') == '4k']),
    }
    report['pids'] = {
        'web_ok': sum(1 for s in _health_web._s.values() if s['ok'] > 0),
        '4k_ok': sum(1 for s in _health_4k._s.values() if s['ok'] > 0),
        'web_cooling': len(_health_web.cooling()),
        '4k_cooling': len(_health_4k.cooling()),
    }
    if deep:
        probe_ok, probe_msg = _diag_parse()
        report['parse'] = {'ok': probe_ok, 'msg': probe_msg}
    return report


def _record_repair(trigger, actions):
    global _repair_log
    item = {'t': time.strftime('%Y-%m-%d %H:%M:%S'), 'trigger': text(trigger),
            'actions': list(actions)}
    _repair_log.append(item)
    _repair_log = _repair_log[-REPAIR_LOG_MAX:]
    try:
        _step_state({'repair_log': _repair_log})
    except Exception:
        pass


def self_repair(trigger='auto', raw='', kind='', force=False):
    """自主修复：解除熔断 → 撤销域名冷却 → 清坏缓存/过期缓存 → 重置域名记忆 → 复查。

    返回 True 表示真的执行了修复动作（调用方据此决定是否重试一次）。
    节流：默认 60 秒内只修一次、单进程最多 30 次，避免网络长时间故障时打到接口上。
    """
    now = time.time()
    if not force and now - _repair_state['last'] < REPAIR_MIN_INTERVAL:
        return False
    if not force and _repair_state['count'] >= REPAIR_MAX_PER_SESSION:
        return False
    _repair_state['last'] = now
    _repair_state['count'] += 1

    actions = []
    try:
        n_pid = _health_web.reset() + _health_4k.reset()
        if n_pid:
            actions.append('解除 %d 个解析源熔断' % n_pid)
        n_host = _cms_hosts.reset_bad() + _parse_hosts.reset_bad()
        if n_host:
            actions.append('撤销 %d 个域名冷却' % n_host)
        if raw and kind:
            if drop_cache_for(raw):
                actions.append('清除该链路的坏缓存')
        n_cache = purge_cache()
        if n_cache:
            actions.append('清理 %d 条过期缓存' % n_cache)
        ok, ms, err = _diag_cms()
        if ok:
            actions.append('CMS 复查正常（%dms）' % ms)
        else:
            # 域名确实不可达：忘掉"上次可用域名"，让下一轮重新轮换/派生候选
            if _cms_hosts.forget_good() or _parse_hosts.forget_good():
                actions.append('撤销域名记忆，下一轮重新轮换')
            actions.append('CMS 复查仍失败（%s）' % (err or '未知'))
    except Exception as e:
        actions.append('修复过程中异常：%s' % str(e)[:60])

    _record_repair(trigger, actions)
    print('影探4K 自主修复[%s]：%s' % (trigger, '；'.join(actions) or '无可修复项'))
    return bool(actions)


def repair_report():
    """修复日志的可读输出（配合 health_report 使用）。"""
    if not _repair_log:
        return '暂无自主修复记录'
    lines = ['自主修复记录（近 %d 次，累计触发 %d 次）：' % (len(_repair_log), _repair_state['count'])]
    for item in _repair_log:
        lines.append('  [%s] %s → %s' % (item['t'], item['trigger'], '；'.join(item['actions'])))
    return '\n'.join(lines)


def _note_probe_sample(raw, kind):
    """记录最近一条待解析的真实地址，供自检复用（不落盘）。"""
    if raw and kind in ('web', '4k'):
        _probe_sample['raw'] = raw
        _probe_sample['kind'] = kind


def _maybe_self_check():
    """定时自检：默认 30 分钟一次，发现 CMS 不通就顺手修复。失败不影响播放。"""
    global _last_self_check
    now = time.time()
    if now - _last_self_check < SELF_CHECK_INTERVAL:
        return
    _last_self_check = now
    try:
        ok, ms, err = _diag_cms()
        if not ok:
            self_repair('定时自检失败')
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 第二层自愈：升级到外挂代理（L1 规则修复救不了才走这里）
#   链路：L1 规则自愈 + 重试 → 仍失败 → 带 L1 现场快照写 level=2 日志
#        → 电脑/NAS 上的 repair agent 读日志、调模型出补丁、五道校验、回写
#        → 代理写 .repair_agent_ack.json 回执，脚本下次见到同一指纹就不再重复升级
# ---------------------------------------------------------------------------
def _ack_path():
    base = _state_file_path()
    return os.path.join(os.path.dirname(base), '.repair_agent_ack.json') if base else ''


def _load_ack():
    path = _ack_path()
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = object_of(f.read()) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _fail_fingerprint(where, msg):
    """与代理端 fingerprint() 保持一致的算法，决定"同一故障"的判定。"""
    s = re.sub(r'https?://\S+', '<url>', text(msg)[:200])
    s = re.sub(r'\d+', '#', s)
    return '%s|%s' % (text(where), s[:80])


def _l1_snapshot(kind=''):
    """把 L1 的现场交给 L2：模型据此判断"是代码 bug 还是源本身挂了"。"""
    try:
        return {
            'repairs': _repair_state.get('count', 0),
            'last_repair': int(_repair_state.get('last', 0) or 0),
            'pid_web': _health_web.report()[:300],
            'pid_4k': _health_4k.report()[:300],
            'cms_hosts': _cms_hosts.report()[:300],
            'parse_hosts': _parse_hosts.report()[:300],
            'cached': len(_play_cache),
            'kind': kind,
        }
    except Exception:
        return {'kind': kind}


def _escalate(where, err, extra=None, raw='', kind=''):
    """L1 失败后的升级动作：写 level=2 日志给外挂代理。返回是否升级成功。"""
    fp = _fail_fingerprint(where, str(err))
    ack = _load_ack()
    hit = ack.get(fp)
    if hit:
        print('影探4K：该故障已有修复回执（%s），不再重复升级' % (hit.get('ts') or hit.get('version') or '已修'))
        return False
    payload = dict(extra or {})
    payload['level'] = 2
    payload['fp'] = fp
    payload['l1'] = _l1_snapshot(kind)
    payload['raw'] = text(raw)[:300]
    _record_failure(where, err, payload, level=2)
    print('影探4K：已升级到第二层（外挂代理），等待模型修复 → %s' % fp[:50])
    _maybe_wake_agent()
    return True


def _maybe_wake_agent():
    """
    若外挂代理就在同目录、且当前不是手机壳子环境，顺手唤醒它跑一轮（--once）。
    默认关闭：手机端没有 shell，硬调只会报错；桌面/NAS 上想省掉定时任务再打开。
    """
    if not LOCAL_AGENT_WAKE:
        return
    try:
        import subprocess
        base = _state_file_path()
        agent = os.path.join(os.path.dirname(base), '影探4K-外挂自修代理.py')
        if not os.path.exists(agent):
            return
        subprocess.Popen([sys.executable, agent, '--once'],
                         cwd=os.path.dirname(agent),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass



# ---------------------------------------------------------------------------
# 解密
# ---------------------------------------------------------------------------
def decode_base64(value):
    clean = re.sub(r'\s+', '', text(value))
    if not clean or not _BASE64_RE.fullmatch(clean):
        return None
    try:
        return base64.b64decode(clean)
    except Exception:
        return None


def decrypt_lvdou(value):
    """对齐 JS decUrlOne：lvdou+ → 前16 key/后16 iv AES/CBC/PKCS7"""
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
    """对齐 JS findUrl：从解析响应 JSON 中挑出 url/playUrl/link/data.url"""
    if not isinstance(value, dict):
        return ''
    for key in ('url', 'playUrl', 'link'):
        v = value.get(key)
        if v:
            return text(v)
    return find_url(value.get('data'))


def resolve_parse(body):
    """
    对齐 JS resolveParse，兼容新旧两种响应：
      新版：{"code":202,"cache":true,"url":"https://baidu.con/密文"}（code 200/202 都算成功）
      旧版：{"data":{"url":...}} 或直接返回密文串
    解密：https://baidu.con/ 前缀 → 前16位当 key=iv，余下 base64 密文 AES/CBC/PKCS7
    """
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
    # 去掉可能包裹的引号/空白
    candidate = candidate.strip().strip('"\'')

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


# ---------------------------------------------------------------------------
# 解析主流程：单源请求 + 健康度级联 + 全源预算
# ---------------------------------------------------------------------------
def _host_of(url):
    if not is_http_url(url):
        return ''
    return (urllib.parse.urlparse(text(url)).hostname or '').lower()


def _is_tencent_url(url):
    """腾讯网页线路识别：v.qq.com 等一切 *.qq.com 页面地址。"""
    host = _host_of(url)
    return host == 'qq.com' or host.endswith('.qq.com')


def _is_bili_url(url):
    """BL（B站）网页线路识别：bilibili.com / b23.tv 页面地址。"""
    host = _host_of(url)
    return host in ('bilibili.com', 'b23.tv') or host.endswith(('.bilibili.com', '.b23.tv'))


def _is_mgtv_url(url):
    """芒果网页线路识别：mgtv.com 页面地址。"""
    host = _host_of(url)
    return host == 'mgtv.com' or host.endswith('.mgtv.com')


# 专线路由表：(线路名, 域名识别, 配置键, 默认接口)。按顺序命中第一条即走专线，失败回退级联。
WEB_DEDICATED_ROUTES = (
    ('腾讯', _is_tencent_url, 'tencent_parse_api', TENCENT_PARSE_API),
    ('BL', _is_bili_url, 'bili_parse_api', BILI_PARSE_API),
    ('芒果', _is_mgtv_url, 'mgtv_parse_api', MGTV_PARSE_API),
)


def _api_variants(api):
    """同一解析 API 生成 http/https 双通道变体，http 优先（与本文件既有通道一致，
    规避老设备 TLS 握手兼容问题）；https 作为 DNS/劫持场景的兜底。"""
    base = text(api) or TENCENT_PARSE_API
    if base.startswith('https://'):
        variants = ['http://' + base[8:], base]
    elif base.startswith('http://'):
        variants = [base, 'https://' + base[7:]]
    else:
        variants = ['http://' + base, 'https://' + base]
    seen, uniq = set(), []
    for u in variants:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq


def parse_via_api(raw, api):
    """专线解析通用请求（jx4k / fc8001 等同类 JSON 接口，bpy.js 同款判定）。

    请求：GET <api>?key=...&url=<urlencode 的页面地址>（Chrome UA）
    成功：{"code":200,"url":"...m3u8/.mpd"}（兼容 code 为字符串 "200"；
          fc8001 失败时 url 为相对路径 error.mp4，同样按失败处理）
    返回 (播放地址, 失败原因)；地址为空串表示失败。
    策略：http/https 双通道依次尝试，网络层失败（超时/TLS/HTTP 状态码）换通道
    并整体重试一轮；接口本身明确返回"解不出"（code != 200）时不重试，
    由调用方交壳子内置嗅探。
    """
    if not api:
        return '', '未配置专线解析接口'
    timeout = _int_cfg('tencent_timeout', TENCENT_TIMEOUT, 2, 30)
    quoted = urllib.parse.quote(raw, safe="!'()*")
    variants = _api_variants(api)
    last_err = '未尝试'
    for attempt in (1, 2):
        for api_url in variants:
            target = api_url + quoted
            try:
                rsp = SESSION.get(target, headers=JX_HEADERS, timeout=timeout)
            except Exception as e:
                last_err = '%s: %s' % (e.__class__.__name__, str(e)[:60])
                continue
            if rsp.status_code != 200:
                last_err = 'HTTP %s' % rsp.status_code
                continue
            body = text(rsp.text)
            if not body:
                last_err = '空响应'
                continue
            data = object_of(body)
            if data:
                code = text(data.get('code'))
                url = text(find_url(data))
                if code == '200' and url.startswith('http'):
                    if 'error.mp4' in url:
                        return '', '解析失败(error.mp4)'
                    return url, ''
                # 接口明确说解不出（如 VIP 内容）→ 换通道也没用，交壳子嗅探
                return '', text(data.get('msg')) or ('响应无效(%s)' % body[:60].replace('\n', ' '))
            # 兼容直接返回纯文本地址的形态
            cand = resolve_parse(body)
            if cand.startswith('http') and (is_media_url(cand) or is_stream_url(cand)):
                return cand, ''
            return '', '响应无效(%s)' % body[:60].replace('\n', ' ')
    return '', last_err


def _route_name(raw):
    """按域名识别专线路由名（腾讯/BL/芒果），未命中返回 None。"""
    for name, match, cfg_key, default in WEB_DEDICATED_ROUTES:
        if match(raw):
            return name
    return None


def _dedicated_parse(raw):
    """命中专线路由并请求解析，返回 (线路名, 播放地址, 失败原因)；
    未命中任何专线返回 (None, '', '')。"""
    name = _route_name(raw)
    if not name:
        return None, '', ''
    for rname, match, cfg_key, default in WEB_DEDICATED_ROUTES:
        if rname == name:
            api = text(_cfg.get(cfg_key, default)) or default
            url, err = parse_via_api(raw, api)
            return name, url, err
    return None, '', ''


def parse_one(raw, pid, api=None):
    """单请求单源：返回 (解出的地址, 失败原因, 接口域名是否有应答)。

    第 3 项区分"网络不通/域名死了"与"域名活着但这条 pid 不适配该链"，
    后者不应该把整个域名拉黑。
    """
    api = _api_base(api) if api else _api_base((_parse_hosts.candidates(1) or [PARSE_API])[0])
    if not api:
        api = PARSE_API
    timeout = _int_cfg('parse_timeout', PARSE_TIMEOUT, 2, 30)
    target = '%s%s&parsesId=%d' % (api, urllib.parse.quote(raw, safe="!'()*"), pid)
    try:
        rsp = SESSION.get(target, headers=PARSE_HEADERS, timeout=timeout)
    except Exception as e:
        return '', '%s: %s' % (e.__class__.__name__, str(e)[:60]), False
    # 收到任何 HTTP 状态码都说明域名在应答（500/403 是"该源不适配"，不是域名死亡）
    if rsp.status_code != 200:
        return '', 'HTTP %s' % rsp.status_code, True
    body = text(rsp.text)
    if not body:
        return '', '空响应', True
    try:
        resolved = resolve_parse(body)
    except Exception as e:
        return '', '解码异常 %s' % str(e)[:40], True
    if resolved and resolved.startswith('http'):
        return resolved, '', True
    return '', '响应无效(%s)' % body[:60].replace('\n', ' '), True


def resolve_cascade(raw, kind, budget=None):
    """
    两级级联解析：域名池 × pid 池。
      1) 外层轮换解析接口域名（上次可用的优先），内层按健康度轮换 pid；
      2) 命中即记账（域名 + pid 都加分）并返回；
      3) 某个域名下有应答但 pid 全灭 → 该域名健康，换域名也没用，收手；
      4) 未熔断的 pid 试完仍不行，再半开复测一次熔断中的 pid；
      5) 全程受 PARSE_BUDGET 约束，到点收手并返回逐源失败原因。
    返回 (播放地址, 失败原因列表)；地址为空串表示全败。
    """
    if not raw:
        return '', []
    health = _health_4k if kind == '4k' else _health_web
    for pid in _pid_pool():
        health._slot(pid)

    reasons = []
    deadline = time.time() + (PARSE_BUDGET if budget is None else budget)
    pid_pool = list(_pid_pool())
    api_alive = [False]

    def attempt(pid, api, tag):
        """健康度记账（只在主线程调用，线程函数见 _race_one）。"""
        t0 = time.time()
        resolved, reason, responded = parse_one(raw, pid, api)
        if responded:
            api_alive[0] = True
        if resolved:
            health.ok(pid, time.time() - t0)
            return resolved
        # HTTP 5xx/403 说明这个 pid 对这条链根本不提供服务，一次就熔断，别反复白等
        weight = 2 if reason.startswith(('HTTP 5', 'HTTP 4')) else 1
        health.fail(pid, weight)
        reasons.append('%spid%d:%s' % (tag, pid, reason))
        return ''

    def _race_one(pid, api):
        """线程内纯请求，不碰共享状态。"""
        t0 = time.time()
        resolved, reason, responded = parse_one(raw, pid, api)
        return pid, resolved, reason, responded, time.time() - t0

    apis = _parse_hosts.candidates() or [PARSE_API]
    for index, api in enumerate(apis):
        if time.time() > deadline:
            reasons.append('预算用尽，剩余 %d 个接口域名未试' % (len(apis) - index))
            break
        api = _api_base(api)
        if not api:
            continue
        tag = '' if len(apis) == 1 else '[%s]' % (urllib.parse.urlparse(api).hostname or 'api')
        api_alive[0] = False

        # 可用 pid 优先，熔断中的源排后半开复测；小并发(2)竞速，防服务商限流封 IP
        pids = list(health.available() or pid_pool)
        pids += [p for p in health.cooling() if p not in pids]
        if pids:
            workers = min(len(pids), PARSE_CONCURRENCY)
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                pending = [(pid, pool.submit(_race_one, pid, api)) for pid in pids]
                # 按健康度优先顺序收结果：前面的先成功就立即返回，不等慢源
                for pid, fut in pending:
                    try:
                        r_pid, resolved, reason, responded, latency = fut.result()
                    except Exception as e:
                        reasons.append('%spid%d:%s: %s' % (tag, pid, e.__class__.__name__, str(e)[:60]))
                        continue
                    if responded:
                        api_alive[0] = True
                    if resolved:
                        health.ok(r_pid, latency)
                        _parse_hosts.ok(api)
                        return resolved, reasons
                    weight = 2 if reason.startswith(('HTTP 5', 'HTTP 4')) else 1
                    health.fail(r_pid, weight)
                    reasons.append('%spid%d:%s' % (tag, r_pid, reason))
            finally:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    pool.shutdown(wait=False)
        if api_alive[0]:
            _parse_hosts.ok(api)
            break
        _parse_hosts.fail(api)

    return '', reasons


def is_media_url(url):
    if not is_http_url(url):
        return False
    return bool(_MEDIA_RE.search(urllib.parse.urlparse(text(url)).path))


def is_stream_url(url):
    if not is_http_url(url):
        return False
    return bool(_STREAM_RE.search(urllib.parse.urlparse(text(url)).path))


def is_4k_source(url):
    """4K 线路：ym4kjx 下的 mp4/mkv 直链（站点本身 404，要走解析换链）。"""
    if not is_http_url(url):
        return False
    host = (urllib.parse.urlparse(text(url)).hostname or '').lower()
    if host and _4K_HOST_RE.search(host):
        return True
    return is_media_url(url) and not is_stream_url(url)


# --------------------------------------------------------------------------------------------------------------------------------------------
# 搜索：单页语义 + 归一化重试 + 本地索引兜底（本版核心修复）
# --------------------------------------------------------------------------------------------------------------------------------------------
def single_page(items, page=1):
    """搜索/兜底结果统一按"只有一页"返回，避免 App 无限下拉重复同一批。"""
    lst = list_of(items)
    return {
        'list': lst,
        'page': 1,
        'pagecount': 1,
        'limit': len(lst) if lst else PAGE_LIMIT,
        'total': len(lst),
    }


def _search_items(wd):
    """打一次 CMS 搜索，返回干净的条目列表（保留字段，去掉冗余的嵌套 type）。"""
    if not wd:
        return []
    data = cms('search', {'text': wd, 'pg': '1'})
    out = []
    for item in list_of(data.get('list')):
        if not isinstance(item, dict) or item.get('vod_id') is None:
            continue
        out.append(dict((k, v) for k, v in item.items() if k != 'type'))
    return out


def _rank_items(items, norm):
    """相关度排序：完全一致 > 前缀 > 包含 > 其他。"""
    def score(item):
        name = norm_key(item.get('vod_name'))
        if name == norm:
            return 0
        if name.startswith(norm):
            return 1
        if norm and norm in name:
            return 2
        return 3
    try:
        return sorted(items, key=score)
    except Exception:
        return items


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        vid = text(item.get('vod_id'))
        if not vid or vid in seen:
            continue
        seen.add(vid)
        out.append(item)
    return out


def local_index():
    """本地片名索引：首页推荐 + 前若干分类首页（缓存 6 小时，只在搜索失败时用）。"""
    now = time.time()
    if _local_index['exp'] > now:
        return _local_index['items']
    items = []
    try:
        items.extend(list_of(home_vod().get('list')))
    except Exception:
        pass
    try:
        classes = [c.get('type_id') for c in list_of(home('').get('class'))[:8] if c.get('type_id')]
        for tid in classes:
            try:
                data = cms('video', {'tid': str(tid), 'pg': '1', 'limit': str(PAGE_LIMIT)})
                items.extend(list_of(data.get('list')))
            except Exception:
                continue
    except Exception:
        pass
    cleaned = _dedupe([dict((k, v) for k, v in i.items() if k != 'type')
                       for i in list_of(items) if isinstance(i, dict) and i.get('vod_id') is not None])
    _local_index['items'] = cleaned
    _local_index['exp'] = time.time() + LOCAL_INDEX_TTL
    return cleaned


def search(key, pg):
    """搜索：接口优先 → 归一化重试 → 前缀重试 → 本地索引兜底。

    实测该 CMS 搜索接口：
      - 只按片名做子串匹配，忽略 pg/limit，最多返回 20 条；
      - 关键词里有空格/括号/· 时直接 0 结果。
    所以这里不做"翻页"，返回单页即可，避免 App 反复请求同一批。
    """
    wd = text(key)
    page = page_of(pg)
    if not wd:
        return single_page([], page)
    if page > 1:
        # 接口没有真正的分页（实测忽略 pg），返回空比重复同一批更正确
        return single_page([], page)

    items = []
    search_err = None
    try:
        items = _search_items(wd)
    except Exception as e:
        search_err = e
        print('影探4K：CMS 搜索异常，转本地索引（%s）' % str(e)[:60])

    norm = norm_key(wd)
    if not items and norm and norm != wd.lower():
        try:
            items = _search_items(norm)
        except Exception:
            items = []

    if not items and len(norm) > 2:
        # 用较短前缀再搜一次，再在本地按完整词过滤（应对接口只匹配片名前半段的情况）
        prefix = norm[:max(2, len(norm) // 2)]
        try:
            wide = _search_items(prefix)
        except Exception:
            wide = []
        items = [i for i in wide if norm in norm_key(i.get('vod_name'))]

    if not items and norm:
        # 最后一级：本地索引模糊匹配（接口搜不到的小众片也能搜到）
        try:
            items = [i for i in local_index() if norm in norm_key(i.get('vod_name'))]
        except Exception:
            items = []

    # L1：先规则自愈（重置域名记忆/清缓存），再给接口一次机会；仍异常才升级 L2
    if not items and search_err is not None:
        if self_repair('搜索异常', force=False):
            try:
                items = _search_items(wd)
                search_err = None
            except Exception as e2:
                search_err = e2
        if not items and search_err is not None:
            _escalate('search', search_err, {'key': wd, 'pg': pg}, raw=wd)

    items = _rank_items(_dedupe(items), norm)
    return single_page(items, page)


# --------------------------------------------------------------------------------------------------------------------------------------------
# 站点接口
# --------------------------------------------------------------------------------------------------------------------------------------------
def home(extend=''):
    cache_key = '%s_home_%s' % (KEY, text(extend))
    cached = _home_cache.get(cache_key)
    if cached and cached[0] > time.time():
        return cached[1]
    data = cms('nav', {'token': ''})
    classes = []
    filters = {}
    seen_ids = set()
    for item in list_of(data.get('list')):
        if not isinstance(item, dict):
            continue
        if item.get('type_id') is None or not text(item.get('type_name')):
            continue
        tid = text(item['type_id'])
        if tid in seen_ids:
            continue
        seen_ids.add(tid)
        name = text(item['type_name'])
        if not _WORD_RE.search(name):
            # "②""③"这类纯符号分类名，显示成"分类53"，别污染筛选栏
            name = '分类%s' % tid
        classes.append({'type_id': tid, 'type_name': name})
        ext = object_of(item.get('type_extend'))
        groups = []
        for key, label in FILTER_NAMES.items():
            values = [v for v in (text(x) for x in text(ext.get(key)).split(',')) if v]
            values = list(dict.fromkeys(values))
            if values:
                groups.append({
                    'key': key,
                    'name': label,
                    'init': '',
                    'value': [{'n': '全部', 'v': ''}] + [{'n': v, 'v': v} for v in values],
                })
        if groups:
            filters[tid] = groups
    result = {'class': classes, 'filters': filters}
    if classes:
        _home_cache[cache_key] = (time.time() + HOME_CACHE_TTL, result)
    return result


def home_vod():
    data = cms('index_video', {'token': ''})
    vlist = []
    for item in list_of(data.get('list')):
        if isinstance(item, dict):
            vlist.extend(list_of(item.get('vlist')))
    return {'list': vlist}


def paginated(data, requested_page):
    """分类分页：接口给了 pagecount 就用；没给也绝不"凭空造"下一页。"""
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
    pagecount = raw_pagecount if has_pagecount else page
    try:
        raw_total = data.get('total')
        has_total = raw_total is not None and int(raw_total) >= 0
    except (TypeError, ValueError):
        has_total = False
    if has_pagecount and has_total:
        total = int(data.get('total'))
    else:
        total = (page - 1) * limit + len(lst)
    data['page'] = page
    data['pagecount'] = pagecount
    data['limit'] = limit
    data['total'] = total
    data['list'] = lst
    return data


def category(tid, pg, extend):
    page = page_of(pg)
    tid = text(tid)
    if not tid:
        return paginated({'list': []}, page)
    extend = extend if isinstance(extend, dict) else {}
    # 接口实际按 limit=20 返回（传 18 会被忽略），这里对齐为 20，页码才准
    params = {'tid': tid, 'pg': str(page), 'limit': str(PAGE_LIMIT)}
    for key in FILTER_NAMES:
        value = text(extend.get(key))
        if value and value != 'all':
            params[key] = value
    return paginated(cms('video', params), page)


def playlist(value):
    parts = []
    for entry in text(value).split('#'):
        sep = entry.find('$')
        if sep <= 0 or not text(entry[sep + 1:]):
            continue
        parts.append('%s$%s' % (text(entry[:sep]), decrypt_lvdou(entry[sep + 1:])))
    return '#'.join(parts)


# ---------------------------------------------------------------------------
# 线路改名与排序（2026-11-29）：腾讯，芒果，BL，爱奇艺，优酷，咕噜·新咕噜4K，
#   尊享4k，4K-官方线路C，4k-mj，联通云，移动云，天翼云
#   CMS 原始线路名 → 官方显示名（与 CMS vod_url_with_player 的命名一致，已逐条对过链接）：
#   qq→腾讯  mgtv→芒果  bilibili→BL线路  qiyi→爱奇艺  youku→优酷
#   4K(BD)→联通云  4K(YD)→移动云  4K(123)→天翼云  GM(高码)→高码云
#   尊享4k / 4K-官方线路C / 4k-mj 来自电影猎手接入层（见文件末尾），排咕噜线之后。
#   改名只动展示标签，不影响播放（play 按链接域名分流，不认线路名）。
# ---------------------------------------------------------------------------
LINE_RENAME = {
    'qq': '腾讯',
    'mgtv': '芒果',
    'bilibili': 'BL线路',
    'qiyi': '爱奇艺',
    'youku': '优酷',
    '4K(BD)': '联通云',
    '4K(YD)': '移动云',
    '4K(123)': '天翼云',
    'GM': '高码云',
}
# ★★★ 线路排序总表（想改顺序就调整下面元组里的先后，一行一条方便拖动）★★★
#   规则：详情页线路会按此表从上到下排列；片源没有的线路自动跳过；
#         不在表里的线路按原相对顺序排在最后。
#   注意：改的是"展示顺序"，播放仍按链接域名/前缀分流，不受线路名影响。
LINE_ORDER = (
    # ---- 影探 CMS 自带线路 ----
    '腾讯',            # qq
    '芒果',            # mgtv
    'BL线路',          # bilibili
    '爱奇艺',          # qiyi
    '优酷',            # youku
    # ---- 外挂 4K 线路（按需调整先后）----
    '咕噜·新咕噜4K',   # 咕噜挂载
    'ZJ4K',            # 多多影视挂载（duoduo.py 的 zijianm3u8）
    '蓝光4K',          # 河豚挂载
    '蓝光4K【推荐】',  # 山楂挂载
    '小腾4K',          # 山楂挂载
    '小芒4K',          # 山楂挂载
    '小哔4K',          # 山楂挂载
    '4K',              # 山楂挂载
    '尊享4k',          # 电影猎手挂载
    '4K-官方线路C',    # 电影猎手挂载
    '4k-mj',           # 电影猎手挂载
    # ---- 云盘线（排最后）----
    '联通云',          # 4K(BD)
    '移动云',          # 4K(YD)
    '天翼云',          # 4K(123)
    '高码云',          # GM
)
_LINE_RANK = dict((n.lower(), i) for i, n in enumerate(LINE_ORDER))


def _reorder_lines(vod):
    """把 vod 的线路按 LINE_ORDER 排序并改名；未在表中的线路按原相对顺序排在最后。
    Python 排序稳定，同排名（如两条未识别线）保持原有先后。"""
    froms = text(vod.get('vod_play_from')).split('$$$')
    urls = text(vod.get('vod_play_url')).split('$$$')
    if len(froms) != len(urls) or len(froms) <= 1:
        return
    pairs = []
    for f, u in zip(froms, urls):
        nf = LINE_RENAME.get(f.strip(), f)
        pairs.append((nf, u, _LINE_RANK.get(nf.lower(), len(LINE_ORDER))))
    pairs.sort(key=lambda p: p[2])
    vod['vod_play_from'] = '$$$'.join(p[0] for p in pairs)
    vod['vod_play_url'] = '$$$'.join(p[1] for p in pairs)


def detail(ids):
    if not isinstance(ids, (list, tuple)):
        ids = [ids]
    lst = []
    for vid in ids:
        vid = text(vid)
        if not vid:
            continue
        data = cms('video_detail', {'id': vid}).get('data')
        if not isinstance(data, dict):
            continue
        players = data.get('vod_url_with_player')
        vod = dict((k, v) for k, v in data.items() if k != 'vod_url_with_player')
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
        for index, source in enumerate(sources):
            if not isinstance(source, dict):
                continue
            url = playlist(source.get('url'))
            if not url:
                continue
            name = text(source.get('name')) or text(source.get('code')) or '线路%d' % (index + 1)
            froms.append(re.sub(r'[$#]', ' ', name))
            urls.append(url)
        vod['vod_play_from'] = '$$$'.join(froms)
        vod['vod_play_url'] = '$$$'.join(urls)
        lst.append(vod)
    return {'list': lst}


# --------------------------------------------------------------------------------------------------------------------------------------------
# 播放地址解析
# --------------------------------------------------------------------------------------------------------------------------------------------
def play(play_id):
    """
    终端播放入口，分流规则：
      - "集名$地址" 的整串 → 取 $ 后的真实地址
      - lvdou+/ldmax 老前缀 → 本地解密
      - m3u8/mpd 直链 → 原样交播放器，短缓存
      - 4K 直链（ym4kjx 的 mp4/mkv）→ 健康度级联换云盘链，全败退回原直链
      - 网页线路 → 腾讯/BL/芒果走 bpy.js 同款专线（失败交壳子嗅探），
        其余健康度级联解出 m3u8，全败抛明确异常
    """
    original = text(play_id)
    if '$' in original:
        sep = original.find('$')
        tail = original[sep + 1:]
        if 0 < sep < len(original) - 1 and tail.startswith(('http', 'lvdou+')):
            original = tail
    original = decrypt_lvdou(original)
    if not original:
        return {'parse': 0, 'url': '', 'header': dict(PARSE_HEADERS)}

    if is_ldmax_url(original):
        decrypted = decrypt_ldmax(original)
        if decrypted:
            original = decrypted

    kind = '4k' if is_4k_source(original) else ('stream' if is_stream_url(original) else 'web')
    _note_probe_sample(original, kind)
    _maybe_self_check()

    cached_url = get_cached(original, kind)
    if cached_url:
        headers = JX_HEADERS if _route_name(original) else PARSE_HEADERS
        return {'parse': 0, 'url': cached_url, 'jx': 0, 'header': dict(headers)}

    if kind == 'stream':
        put_cache(original, original, 'stream')
        return {'parse': 0, 'url': original, 'header': dict(PARSE_HEADERS)}

    reasons = []
    if kind == 'web':
        # 腾讯/BL/芒果：bpy.js 同款专线（2026-11-29 替换）
        #   成功 → parse:0 直链播放（Chrome UA，与 bpy.js 播放头一致）
        #   失败 → 一律交壳子内置嗅探 parse:1（不再回退 fys 级联）
        route_name, d_url, d_err = _dedicated_parse(original)
        if route_name:
            if d_url:
                ttl = _int_cfg('web_ttl', WEB_TTL, 3, 600)
                put_cache(original, d_url, kind, ttl=ttl)
                return {'parse': 0, 'url': d_url, 'jx': 0, 'header': dict(JX_HEADERS)}
            print('影探4K：%s专线解析失败(%s)，改走壳子内置解析' % (route_name, d_err))
            return {'parse': 1, 'url': original, 'jx': 1}
    resolved, cascade_reasons = resolve_cascade(original, kind)
    reasons = reasons + cascade_reasons

    # 全源失败 → 自主修复（解除熔断/清坏缓存/撤销域名冷却）后重试一次
    if not resolved:
        if self_repair('解析全败(%s)' % kind, original, kind):
            retry, more = resolve_cascade(original, kind, budget=REPAIR_RETRY_BUDGET)
            reasons = reasons + more
            resolved = retry

    if resolved:
        ttl = _int_cfg('k4_ttl', K4_TTL, 10, 86400) if kind == '4k' else _int_cfg('web_ttl', WEB_TTL, 3, 600)
        put_cache(original, resolved, kind, ttl=ttl)
        if reasons:
            print('影探4K：%s线路解析成功，跳过 %d 个失败源' % (kind, len(reasons)))
        return {'parse': 0, 'url': resolved, 'header': dict(PARSE_HEADERS)}

    if kind == '4k' and is_media_url(original):
        print('影探4K：4K 换链全败，回退原直链 → %s' % '; '.join(reasons[-3:]))
        put_cache(original, original, 'fallback', pid=None, ttl=FALLBACK_TTL)
        return {'parse': 0, 'url': original, 'header': dict(PARSE_HEADERS)}

    if kind == 'web' and is_media_url(original):
        put_cache(original, original, 'fallback', pid=None, ttl=FALLBACK_TTL)
        return {'parse': 0, 'url': original, 'header': dict(PARSE_HEADERS)}

    summary = '; '.join(reasons[:8]) + (' ...共%d源' % len(reasons) if len(reasons) > 8 else '')
    _escalate('play_%s' % kind, '全部解析源不可用（L1 已尝试 %d 次）' % _repair_state.get('count', 0), {
        'raw': original[:300], 'reasons': reasons[:10], 'repairs': _repair_state.get('count', 0)},
        raw=original, kind=kind)
    raise Exception('影探4K：%s线路全部解析源不可用 → %s' % (kind, summary))


def health_report():
    """调试用：域名池 / 解析源健康度 + 自主修复记录。"""
    return '域名池:\n%s\n\n%s\n\npid 池:\n网页线路:\n%s\n4K线路:\n%s\n\n%s' % (
        _cms_hosts.report(), _parse_hosts.report(),
        _health_web.report(), _health_4k.report(),
        repair_report())


def _apply_extend(raw):
    """init(extend) 支持：JSON 配置，或直接给一个 CMS 域名。换域名免改文件。"""
    raw = text(raw)
    if not raw:
        return
    cfg = {}
    if raw.startswith('{'):
        cfg = object_of(raw)
    elif '://' in raw or raw.startswith(('cms', 'fys', 'api', 'www', 'm.')):
        cfg = {'cms_domains': [raw]}
    if not cfg:
        return
    for key in ('parse_api', 'tencent_parse_api', 'bili_parse_api', 'mgtv_parse_api',
                'tencent_timeout', 'pid_min', 'pid_max', 'parse_timeout', 'web_ttl', 'k4_ttl'):
        if key in cfg and cfg[key] not in (None, ''):
            _cfg.set_local(key, cfg[key])
    if list_of(cfg.get('cms_domains')):
        _cfg.set_local('cms_domains', cfg['cms_domains'])
        _cms_hosts.add(cfg['cms_domains'])
    if list_of(cfg.get('parse_apis')):
        _cfg.set_local('parse_apis', cfg['parse_apis'])
        _parse_hosts.add(cfg['parse_apis'])
    for pid in _pid_pool():
        _health_web._slot(pid)
        _health_4k._slot(pid)


load_play_cache()
_cms_hosts.load_state()
_parse_hosts.load_state()
try:
    with open(_state_file_path(), 'r', encoding='utf-8') as _f:
        _state = object_of(_f.read()) or {}
    _health_web.load(_state.get('pid_web'))
    _health_4k.load(_state.get('pid_4k'))
    log = _state.get('repair_log')
    if isinstance(log, list):
        _repair_log = [i for i in log if isinstance(i, dict)][-REPAIR_LOG_MAX:]
except Exception:
    _state = {}


class Spider(Spider):
    def getName(self):
        return '🎬 影探4K'

    def init(self, extend=''):
        self.extend = extend or ''
        _apply_extend(self.extend)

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
        try:
            return search(key, pg)
        except Exception as e:
            # 搜索出错也不要抛给壳子（否则弹"搜索失败"），给空列表更友好
            print('影探4K：搜索失败 → %s' % str(e)[:80])
            _escalate('search', e, {'key': key, 'pg': pg})
            return single_page([], page_of(pg))

    def playerContent(self, flag, id, vipFlags):
        return play(id)

    def localProxy(self, param):
        return None

    # --- 自主修复的人工入口（部分高级壳子/调试脚本会调用）---
    def selfRepair(self, force=True):
        """手动触发一次自主修复，返回可读的修复报告。"""
        self_repair('手动触发', force=bool(force))
        return repair_report()

    def diagnose(self, deep=True):
        """手动体检：返回 CMS / 缓存 / 解析源 的状态报告（字符串）。"""
        report = self_diagnose(deep=deep)
        return '体检结果：%s\n\n%s' % (
            report, health_report())

    def destroy(self):
        save_play_cache(force=True)
        _cms_hosts._save_state()
        _parse_hosts._save_state()
        _step_state({'repair_log': _repair_log[-REPAIR_LOG_MAX:]})

# ============================================================================
# 【追加块 · 咕噜·新咕噜4K 线路】（2026-11-28）
#   本行以上的全部内容与《影探4K顶级融合.py》逐字节相同，一行未改。
#
#   做了什么：
#     1) 原样搬入母文件《01影探聚合》里的咕噜独立客户端（协议工具 + 加解密 + 协议 + 客户端），
#        只把其中的 HOST 改名为 _GL_HOST（原文件的 HOST 是影探 CMS 域名，不能被覆盖）。
#     2) 文件末尾的「咕噜接入层」再包一层 Spider：
#        - 详情页：按片名 + 年份在咕噜找同一部片，只把白名单线路 GL_LINES 挂到该片
#        - 播放  ：该线路由咕噜取流；取不到或探活失败，自动回落同一集的影探原线路
#        - 影探原有线路全部保留、原样可播；首页/分类/搜索/自主修复都走原逻辑
#
#   白名单里的「新咕噜4K」是用 ffprobe 实测出来的 4K（3840 宽），不是按名字挑的。
#   想再挂别的线路：先用 _tools/check4k.py 实测，确认 >=3400 宽后加进 GL_LINES 即可。
#   想让 4K 线不排第一条：把 GL_4K_FIRST 改成 False。
# ============================================================================
import base64
import gzip
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import quote

try:
    import requests as _requests
except Exception:
    _requests = None

API_URL = "http://103.45.132.22:19987/app/bn/v2"
_GL_HOST = "http://103.45.132.22:19987"
USER_AGENT = "Dart/3.10 (dart:io)"
APP_VERSION = "2.2.5"
BUILD_NUMBER = "20109"
APP_SIGNATURE = "32E0AB4FF93A29CE0E6F0BFB01F2F1B788E76262731F3F30F509CB822428ED58"
DEVICE_BUILD = "pangu-build-component-system-513739-s9vkd-rlxnj-p3rhm"
VERSION_GUARD_MARKERS = ("__v99_", "glgl.tv", "111.170.58.215", "shu.jpg")
FALLBACK_PARSERS = {
    28: {"name": "咕噜金牌", "url": "http://111.170.58.215:5499/api.php?id=",
         "mode": "json", "result_key": "url", "server": False},
}


# ============ protobuf 工具 ============

def _varint(value):
    if value < 0:
        raise ValueError("negative protobuf varint")
    output = bytearray()
    while value >= 0x80:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def _field_bytes(number, value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _field_varint(number, value):
    return _varint(number << 3) + _varint(value)


def _read_varint(data, position):
    value = 0
    shift = 0
    while position < len(data) and shift < 70:
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, position
        shift += 7
    raise ValueError("invalid protobuf varint")


def _parse_fields(data):
    fields = []
    position = 0
    while position < len(data):
        key, position = _read_varint(data, position)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise ValueError("invalid protobuf field zero")
        if wire == 0:
            value, position = _read_varint(data, position)
        elif wire == 1:
            value = data[position:position + 8]
            position += 8
        elif wire == 2:
            size, position = _read_varint(data, position)
            value = data[position:position + size]
            position += size
        elif wire == 5:
            value = data[position:position + 4]
            position += 4
        else:
            raise ValueError("unsupported protobuf wire type %d" % wire)
        if position > len(data):
            raise ValueError("truncated protobuf field")
        fields.append((number, wire, value))
    return fields


def _field_values(data, number, wire=None):
    return [v for n, w, v in _parse_fields(data)
            if n == number and (wire is None or w == wire)]


def _field_value(data, number, default=None, wire=None):
    values = _field_values(data, number, wire)
    return values[-1] if values else default


def _text(value, default=""):
    if not isinstance(value, bytes):
        return value
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return default


def _packed_varints(data):
    values = []
    position = 0
    while position < len(data):
        value, position = _read_varint(data, position)
        values.append(value)
    return values


def _raw_deflate(data):
    compressor = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=-15,
                                  memLevel=8, strategy=zlib.Z_RLE)
    return compressor.compress(data) + compressor.flush()


# ============ 纯标准库密码学 ============

def g_xtime(a):
    b = a << 1
    if b & 0x100:
        b ^= 0x11B
    return b & 0xFF


def _gf256_mul(a, b):
    result = 0
    while b:
        if b & 1:
            result ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return result


def _build_aes_tables():
    exp = [0] * 256
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x = _gf256_mul(x, 0x03)
    sbox = [0] * 256
    inv_sbox = [0] * 256
    for i in range(256):
        inv = 0 if i == 0 else exp[(255 - log[i]) % 255]
        t = inv
        s = inv
        for _ in range(4):
            s = ((s << 1) | (s >> 7)) & 0xFF
            t ^= s
        sbox[i] = t ^ 0x63
        inv_sbox[sbox[i]] = i
    return bytes(sbox), bytes(inv_sbox)


_SBOX, _INV_SBOX = _build_aes_tables()


def g_expand_key(key):
    rcon = 1
    words = [list(key[i:i + 4]) for i in range(0, 32, 4)]
    while len(words) < 60:
        temp = words[-1][:]
        if len(words) % 8 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = g_xtime(rcon)
        elif len(words) % 8 == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[-8][i] ^ temp[i] for i in range(4)])
    return [sum((words[i:i + 4]), []) for i in range(0, 60, 4)]


def g_shift_rows(state, encrypt=True):
    out = [0] * 16
    for r in range(4):
        for c in range(4):
            out[r + 4 * c] = state[r + 4 * ((c + (r if encrypt else -r)) % 4)]
    return out


def g_mix_columns(state):
    out = state[:]
    for c in range(4):
        a = out[0 + 4 * c]
        b = out[1 + 4 * c]
        d = out[2 + 4 * c]
        e = out[3 + 4 * c]
        t = a ^ b ^ d ^ e
        out[0 + 4 * c] = a ^ t ^ g_xtime(a ^ b)
        out[1 + 4 * c] = b ^ t ^ g_xtime(b ^ d)
        out[2 + 4 * c] = d ^ t ^ g_xtime(d ^ e)
        out[3 + 4 * c] = e ^ t ^ g_xtime(e ^ a)
    return out


def g_mul9(x):
    return g_xtime(g_xtime(g_xtime(x))) ^ x


def g_mul11(x):
    return g_xtime(g_xtime(g_xtime(x))) ^ g_xtime(x) ^ x


def g_mul13(x):
    return g_xtime(g_xtime(g_xtime(x))) ^ g_xtime(g_xtime(x)) ^ x


def g_mul14(x):
    return g_xtime(g_xtime(g_xtime(x))) ^ g_xtime(g_xtime(x)) ^ g_xtime(x)


def g_inv_mix_columns(state):
    out = state[:]
    for c in range(4):
        a = out[0 + 4 * c]
        b = out[1 + 4 * c]
        d = out[2 + 4 * c]
        e = out[3 + 4 * c]
        out[0 + 4 * c] = g_mul14(a) ^ g_mul11(b) ^ g_mul13(d) ^ g_mul9(e)
        out[1 + 4 * c] = g_mul9(a) ^ g_mul14(b) ^ g_mul11(d) ^ g_mul13(e)
        out[2 + 4 * c] = g_mul13(a) ^ g_mul9(b) ^ g_mul14(d) ^ g_mul11(e)
        out[3 + 4 * c] = g_mul11(a) ^ g_mul13(b) ^ g_mul9(d) ^ g_mul14(e)
    return out


def _aes_encrypt_block(block, round_keys):
    state = [s ^ k for s, k in zip(block, round_keys[0])]
    for r in range(1, 14):
        state = [_SBOX[b] for b in state]
        state = g_shift_rows(state, True)
        state = g_mix_columns(state)
        state = [s ^ k for s, k in zip(state, round_keys[r])]
    state = [_SBOX[b] for b in state]
    state = g_shift_rows(state, True)
    return bytes([s ^ k for s, k in zip(state, round_keys[14])])


def _aes_decrypt_block(block, round_keys):
    state = [s ^ k for s, k in zip(block, round_keys[14])]
    for r in range(13, 0, -1):
        state = g_shift_rows(state, False)
        state = [_INV_SBOX[b] for b in state]
        state = [s ^ k for s, k in zip(state, round_keys[r])]
        state = g_inv_mix_columns(state)
    state = g_shift_rows(state, False)
    state = [_INV_SBOX[b] for b in state]
    return bytes([s ^ k for s, k in zip(state, round_keys[0])])


def _pkcs7_pad(data):
    size = 16 - (len(data) % 16)
    return data + bytes([size] * size)


def _pkcs7_unpad(data):
    if not data:
        raise ValueError("empty plaintext")
    size = data[-1]
    if size < 1 or size > 16 or data[-size:] != bytes([size] * size):
        raise ValueError("invalid PKCS7 padding")
    return data[:-size]


def _aes256_cbc_encrypt(key, iv, data):
    round_keys = g_expand_key(key)
    previous = iv
    out = bytearray()
    data = _pkcs7_pad(data)
    for i in range(0, len(data), 16):
        block = bytes(b ^ p for b, p in zip(data[i:i + 16], previous))
        enc = _aes_encrypt_block(block, round_keys)
        out += enc
        previous = enc
    return bytes(out)


def _aes256_cbc_decrypt(key, iv, data):
    round_keys = g_expand_key(key)
    previous = iv
    out = bytearray()
    for i in range(0, len(data), 16):
        block = data[i:i + 16]
        dec = _aes_decrypt_block(block, round_keys)
        out += bytes(b ^ p for b, p in zip(dec, previous))
        previous = block
    return _pkcs7_unpad(bytes(out))


_GCM_REDUCTION = 0xE1000000000000000000000000000000


def g_ghash_mul(x, y):
    z = 0
    for i in range(128):
        if (x >> (127 - i)) & 1:
            z ^= y
        if y & 1:
            y = (y >> 1) ^ _GCM_REDUCTION
        else:
            y >>= 1
    return z


def g_ghash(h, aad, ciphertext):
    y = 0
    for i in range(0, len(aad), 16):
        block = int.from_bytes(aad[i:i + 16].ljust(16, b"\x00"), "big")
        y = g_ghash_mul(y ^ block, h)
    for i in range(0, len(ciphertext), 16):
        block = int.from_bytes(ciphertext[i:i + 16].ljust(16, b"\x00"), "big")
        y = g_ghash_mul(y ^ block, h)
    lengths = (len(aad) * 8).to_bytes(8, "big") + (len(ciphertext) * 8).to_bytes(8, "big")
    return g_ghash_mul(y ^ int.from_bytes(lengths, "big"), h)


def _aes256_gcm_encrypt(key, nonce, data, aad=b""):
    round_keys = g_expand_key(key)
    h = int.from_bytes(_aes_encrypt_block(b"\x00" * 16, round_keys), "big")
    j0 = nonce + b"\x00\x00\x00\x01"
    counter = int.from_bytes(j0, "big")
    out = bytearray()
    for i in range(0, len(data), 16):
        counter += 1
        keystream = _aes_encrypt_block(counter.to_bytes(16, "big"), round_keys)
        chunk = data[i:i + 16]
        out += bytes(b ^ k for b, k in zip(chunk, keystream))
    ciphertext = bytes(out)
    s = g_ghash(h, aad, ciphertext)
    tag_block = _aes_encrypt_block(j0, round_keys)
    tag = (s ^ int.from_bytes(tag_block, "big")).to_bytes(16, "big")[:16]
    return ciphertext, tag


def _aes256_gcm_decrypt(key, nonce, data, tag, aad=b""):
    round_keys = g_expand_key(key)
    h = int.from_bytes(_aes_encrypt_block(b"\x00" * 16, round_keys), "big")
    j0 = nonce + b"\x00\x00\x00\x01"
    s = g_ghash(h, aad, data)
    tag_block = _aes_encrypt_block(j0, round_keys)
    expected = (s ^ int.from_bytes(tag_block, "big")).to_bytes(16, "big")[:16]
    if not hmac.compare_digest(expected, tag):
        raise ValueError("GCM tag mismatch")
    counter = int.from_bytes(j0, "big")
    out = bytearray()
    for i in range(0, len(data), 16):
        counter += 1
        keystream = _aes_encrypt_block(counter.to_bytes(16, "big"), round_keys)
        chunk = data[i:i + 16]
        out += bytes(b ^ k for b, k in zip(chunk, keystream))
    return bytes(out)


# P-256 (secp256r1) 椭圆曲线

g_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
g_P256_A = g_P256_P - 3
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
g_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
g_P256_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
           0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _modinv(a, m):
    if m == 1:
        return 0
    t, newt = 0, 1
    r, newr = m, a % m
    while newr:
        q = r // newr
        t, newt = newt, t - q * newt
        r, newr = newr, r - q * newr
    if r != 1:
        raise ValueError("no modular inverse")
    return t % m


def g_p256_double(point):
    if point is None:
        return None
    x, y = point
    if y == 0:
        return None
    lam = (3 * x * x + g_P256_A) * _modinv(2 * y, g_P256_P) % g_P256_P
    x3 = (lam * lam - 2 * x) % g_P256_P
    y3 = (lam * (x - x3) - y) % g_P256_P
    return (x3, y3)


def g_p256_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % g_P256_P == 0:
            return None
        return g_p256_double(p1)
    lam = (y2 - y1) * _modinv(x2 - x1, g_P256_P) % g_P256_P
    x3 = (lam * lam - x1 - x2) % g_P256_P
    y3 = (lam * (x1 - x3) - y1) % g_P256_P
    return (x3, y3)


def g_p256_mul(k, point):
    result = None
    addend = point
    while k:
        if k & 1:
            result = g_p256_add(result, addend)
        addend = g_p256_double(addend)
        k >>= 1
    return result


def _p256_ecdh_x(private_d, server_point):
    shared = g_p256_mul(private_d, server_point)
    if shared is None:
        raise ValueError("ECDH point at infinity")
    return shared[0].to_bytes(32, "big")


def _sec1_export_public(point):
    return b"\x04" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def _sec1_import_public(data):
    raw = bytes(data or b"")
    if len(raw) == 65 and raw[0] == 4:
        x = int.from_bytes(raw[1:33], "big")
        y = int.from_bytes(raw[33:65], "big")
        return (x, y)
    if len(raw) == 33 and raw[0] in (2, 3):
        x = int.from_bytes(raw[1:], "big")
        y2 = (pow(x, 3, g_P256_P) - 3 * x + _P256_B) % g_P256_P
        y = pow(y2, (g_P256_P + 1) // 4, g_P256_P)
        if (y * y) % g_P256_P != y2:
            raise ValueError("point not on curve")
        if (y & 1) != (raw[0] & 1):
            y = g_P256_P - y
        return (x, y)
    raise ValueError("invalid P-256 SEC1 public key")


def _derive_key(session_id, shared_x):
    prk = hmac.new(session_id.encode("ascii"), shared_x, hashlib.sha256).digest()
    return hmac.new(prk, b"v2-session\x01", hashlib.sha256).digest()


# ============ HTTP（纯 urllib） ============

def _http_post(url, body, headers, timeout=15):
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise RuntimeError("HTTP %s: %s" % (error.code, error.read(200)))
    except urllib.error.URLError as error:
        raise RuntimeError("request failed: %s" % (error.reason,))
    content = response.read()
    encoding = response.headers.get("Content-Encoding", "")
    if "gzip" in encoding.lower() or content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except Exception:
            pass
    return content


def _http_get(url, headers, timeout=15):
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        return error.code, error.read(200)
    except urllib.error.URLError as error:
        raise RuntimeError("request failed: %s" % (error.reason,))
    content = response.read()
    encoding = response.headers.get("Content-Encoding", "")
    if "gzip" in encoding.lower() or content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except Exception:
            pass
    return response.status, content


# ============ 协议客户端 ============

class _GuluProtocol:
    def __init__(self, timeout=15):
        self.timeout = timeout
        self.session_id = ""
        self.session_key = b""
        self.device_id = secrets.token_hex(8)
        self.request_id = 0
        self.players = {}
        self.parsers = {}
        self.last_detail_error = ""
        self.lock = threading.RLock()

    def _post(self, body, header_name, header_value, extra_headers=None):
        headers = {
            "User-Agent": USER_AGENT, header_name: header_value,
            "Content-Type": "application/x-protobuf", "Accept-Encoding": "gzip",
            "Content-Length": str(len(body)), "Host": "103.45.132.22:19987",
        }
        if extra_headers:
            headers.update(extra_headers)
        return _http_post(API_URL, body, headers, self.timeout)

    def handshake(self):
        private_d = int.from_bytes(secrets.token_bytes(32), "big") % (g_P256_N - 1) + 1
        public_point = g_p256_mul(private_d, g_P256_G)
        public_key = _sec1_export_public(public_point)
        capabilities = _field_varint(1, 1) + _field_varint(2, 0) + _field_varint(3, 1)
        request = (_field_bytes(1, public_key) + _field_bytes(2, b"1.0.0")
                   + _field_bytes(3, capabilities))
        handshake_key = secrets.token_hex(16)
        iv = secrets.token_bytes(16)
        encrypted = base64.b64encode(
            iv + _aes256_cbc_encrypt(handshake_key.encode("ascii"), iv,
                                     zlib.compress(request, 4)))
        content = self._post(encrypted, "x-handshake-key", handshake_key)
        raw = base64.b64decode(content)
        response_cipher_key = handshake_key.encode("ascii")
        plain = zlib.decompress(
            _aes256_cbc_decrypt(response_cipher_key, raw[:16], raw[16:]))
        session_id = _field_value(plain, 1, wire=2)
        server_public = _field_value(plain, 2, wire=2)
        if not session_id or not server_public:
            raise RuntimeError("invalid handshake response")
        self.session_id = session_id.decode("ascii")
        server_point = _sec1_import_public(server_public)
        shared_x = _p256_ecdh_x(private_d, server_point)
        self.session_key = _derive_key(self.session_id, shared_x)
        self.request_id = 0

    def _encrypt(self, data):
        nonce = secrets.token_bytes(12)
        ciphertext, tag = _aes256_gcm_encrypt(self.session_key, nonce, _raw_deflate(data))
        return nonce + ciphertext + tag

    def _decrypt(self, data):
        if len(data) < 28:
            raise ValueError("invalid GCM payload")
        nonce = data[:12]
        ciphertext = data[12:-16]
        tag = data[-16:]
        compressed = _aes256_gcm_decrypt(self.session_key, nonce, ciphertext, tag)
        return zlib.decompress(compressed, -15)

    def request(self, method, payload=b"", scope=3, extra_headers=None):
        with self.lock:
            if not self.session_id:
                self.handshake()
            self.request_id += 1
            request_id = self.request_id
            core = (_field_varint(1, request_id) + _field_varint(2, scope)
                    + _field_varint(3, method) + _field_bytes(4, self.device_id)
                    + _field_bytes(5, b"") + _field_bytes(6, payload)
                    + _field_varint(7, int(time.time() * 1000)))
            body = _field_varint(1, request_id) + _field_bytes(2, self._encrypt(core))
            content = self._post(body, "x-session-id", self.session_id,
                                 extra_headers=extra_headers)
            encrypted = _field_value(content, 2, wire=2)
            if encrypted is None:
                error = _text(_field_value(content, 3, b"", wire=2))
                raise RuntimeError(error or "server rejected request")
            plain = self._decrypt(encrypted)
            status = _text(_field_value(plain, 3, b"", wire=2))
            if status and status not in ("ok", "success"):
                raise RuntimeError(status)
            return plain

    def boot(self):
        now_us = int(time.time() * 1_000_000)
        app = (_field_bytes(1, "咕噜咕噜") + _field_bytes(2, APP_VERSION)
               + _field_bytes(3, b"com.himrsc.viz") + _field_bytes(4, APP_SIGNATURE)
               + _field_bytes(5, BUILD_NUMBER) + _field_varint(6, now_us)
               + _field_varint(7, now_us))
        device = (_field_bytes(1, self.device_id) + _field_varint(2, 1)
                  + _field_bytes(3, b"15") + _field_bytes(4, b"Redmi K50 Ultra")
                  + _field_bytes(5, b"Redmi/diting/diting:15/AQ3A.240912.001/OS2.0.215.0.VOACNXM:user/release-keys")
                  + _field_bytes(6, b"Redmi") + _field_bytes(7, b"qcom")
                  + _field_varint(8, 0) + _field_bytes(9, b"unknown")
                  + _field_bytes(10, DEVICE_BUILD) + _field_varint(11, 0)
                  + _field_varint(12, 35))
        payload = (_field_bytes(1, b"v2") + _field_bytes(2, b"android")
                   + _field_bytes(3, b"gulu") + _field_bytes(4, app)
                   + _field_bytes(5, device))
        response = self.request(0, payload, scope=1)
        config = _field_value(response, 4, b"", wire=2)
        players = {}
        for item in _field_values(config, 4, wire=2):
            code = _text(_field_value(item, 3, b"", wire=2))
            if not code:
                continue
            parser_ids = []
            for packed in _field_values(item, 8, wire=2):
                parser_ids.extend(_packed_varints(packed))
            players[code] = {"id": _field_value(item, 1, 0, wire=0),
                             "name": _text(_field_value(item, 4, b"", wire=2)),
                             "parser_ids": parser_ids}
        parsers = {}
        for item in _field_values(config, 7, wire=2):
            parser_id = _field_value(item, 1, 0, wire=0)
            if parser_id:
                parsers[parser_id] = {
                    "name": _text(_field_value(item, 2, b"", wire=2)),
                    "url": _text(_field_value(item, 3, b"", wire=2)),
                    "mode": _text(_field_value(item, 4, b"", wire=2)),
                    "result_key": _text(_field_value(item, 10, b"url", wire=2)),
                    "server": bool(_field_value(item, 20, 0, wire=0))}
        self.players = players
        self.parsers = parsers

    def search(self, keyword, page=1, limit=21, category_id="", genre="", area="",
               sort="vod_hits_month"):
        sort = str(sort or "vod_hits_month")
        filters = _field_bytes(18, sort.encode("utf-8")) + _field_varint(19, 1)
        category_id = str(category_id or "").strip()
        if category_id:
            filters += _field_bytes(3, category_id) + _field_bytes(4, category_id)
        genre = str(genre or "").strip()
        if genre:
            filters += _field_bytes(8, genre)
        area = str(area or "").strip()
        if area:
            filters += _field_bytes(6, area)
        payload = (_field_bytes(1, keyword) + _field_varint(2, int(page))
                   + _field_varint(3, int(limit)) + _field_bytes(5, filters))
        response = self.request(61, payload)
        data = _field_value(response, 4, b"", wire=2)
        videos = []
        for message in _field_values(data, 1, wire=2):
            videos.append({
                "vod_id": str(_field_value(message, 1, 0, wire=0)),
                "vod_name": _text(_field_value(message, 3, b"", wire=2)),
                "vod_pic": _text(_field_value(message, 6, b"", wire=2)),
                "vod_remarks": _text(_field_value(message, 11, b"", wire=2)),
            })
        page_info = _field_value(data, 2, b"", wire=2)
        return {"videos": videos,
                "page": _field_value(page_info, 1, int(page), wire=0),
                "pagecount": _field_value(page_info, 3, 1, wire=0),
                "limit": _field_value(page_info, 2, int(limit), wire=0),
                "total": _field_value(page_info, 4, len(videos), wire=0)}

    def detail(self, vod_id):
        self.last_detail_error = ""
        payload = (_field_varint(1, int(vod_id)) + _field_bytes(3, APP_VERSION)
                   + _field_bytes(4, b"1") + _field_varint(5, 1))
        response = self.request(62, payload,
                                extra_headers={"x-player-page-protection": "1"})
        data = _field_value(response, 4, b"", wire=2)
        name = _text(_field_value(data, 5, b"", wire=2))
        guard_text = " ".join(
            [_text(_field_value(data, field, b"", wire=2)) for field in (5, 13, 21)]
            + [_text(_field_value(source, 1, b"", wire=2))
               for source in _field_values(data, 75, wire=2)]).lower()
        if any(marker in guard_text for marker in VERSION_GUARD_MARKERS):
            self.last_detail_error = "server_version_guard"
            return None
        if not name or name.startswith("最新版本下载地址") or _field_value(data, 1, 0, wire=0) == 0:
            self.last_detail_error = "invalid_detail"
            return None
        sources = []
        for source in _field_values(data, 75, wire=2):
            code = _text(_field_value(source, 1, b"", wire=2))
            if not code or code.startswith("__v99_"):
                continue
            config = self.players.get(code, {})
            episodes = []
            for episode in _field_values(source, 2, wire=2):
                episode_id = _text(_field_value(episode, 3, b"", wire=2))
                if not episode_id:
                    continue
                episodes.append({
                    "index": _field_value(episode, 1, len(episodes) + 1, wire=0),
                    "id": episode_id,
                    "name": _text(_field_value(episode, 4, b"", wire=2)) or "第%d集" % (len(episodes) + 1)})
            if episodes:
                sources.append({"code": code,
                                "name": config.get("name", code),
                                "parser_id": (config.get("parser_ids") or [0])[0],
                                "episodes": episodes})
        return {"id": str(_field_value(data, 1, vod_id, wire=0)),
                "name": name, "pic": _text(_field_value(data, 13, b"", wire=2)),
                "remarks": _text(_field_value(data, 22, b"", wire=2)),
                "content": _text(_field_value(data, 21, b"", wire=2)),
                "area": _text(_field_value(data, 28, b"", wire=2)),
                "year": _text(_field_value(data, 30, b"", wire=2)),
                "sources": sources}

    def play(self, parser_id, play_id):
        payload = _field_varint(1, int(parser_id)) + _field_bytes(2, play_id)
        response = self.request(69, payload)
        data = _field_value(response, 4, b"", wire=2)
        return _text(_field_value(data, 2, b"", wire=2))

    def reset_session(self):
        self.session_id = ""
        self.session_key = b""
        self.request_id = 0


# ============ T3 接口 ============

class GuluSpider:
    """咕噜咕噜"""

    source_name = "gulu"
    display_name = "咕噜咕噜"

    _GL_HOST = _GL_HOST
    UA = USER_AGENT

    _play_order = [
        "咕噜4K", "菲乐4K", "鲸宝4K", "神话", "臻影4K", "精品2K",
        "鲸宝2K", "短剧2K", "天堂", "☆讯飞☆", "☆奇趣☆", "☆果汁☆",
        "☆酷萌☆", "☆哔哩☆", "咖啡", "量子", "非凡", "暴风", "蚂蚁",
        "小熊", "海外", "花旗",
    ]
    _categories = [("1", "电影"), ("2", "电视剧"), ("3", "综艺"),
                   ("4", "动漫"), ("5", "短剧"), ("60", "直播")]

    # ---- 二级分类（筛选字段经服务器实测：F8=类型，F6=地区，F18=排序） ----
    _filter_genres = ["动作", "喜剧", "爱情", "科幻", "恐怖", "剧情", "战争", "犯罪",
                      "悬疑", "动画", "冒险", "奇幻", "惊悚", "家庭"]
    _filter_areas = ["大陆", "香港", "台湾", "美国", "日本", "韩国", "英国", "法国",
                     "泰国", "印度"]
    _filter_sorts = [("月热门", "vod_hits_month"), ("周热门", "vod_hits_week"),
                     ("日热门", "vod_hits_day"), ("最新", "vod_time"),
                     ("评分", "vod_score")]

    @classmethod
    def _filters_for(cls, tid):
        if str(tid) == "60":
            return []
        def _row(key, pairs):
            return {"key": key, "name": key,
                    "value": [{"n": "全部", "v": ""}] + [{"n": n, "v": v} for n, v in pairs]}
        return [
            _row("类型", [(g, g) for g in cls._filter_genres]),
            _row("地区", [(a, a) for a in cls._filter_areas]),
            _row("排序", list(cls._filter_sorts)),
        ]

    @staticmethod
    def _extend_value(extend, key):
        if not extend:
            return ""
        if isinstance(extend, str):
            try:
                extend = json.loads(extend)
            except Exception:
                return ""
        if isinstance(extend, dict):
            return str(extend.get(key) or "").strip()
        return ""

    def __init__(self) -> None:
        self.protocol = _GuluProtocol()
        self.last_error = ""
        # ---- 蜘蛛框架py 模板契约 ----
        self.header = {
            "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-S9080) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
            "Referer": _GL_HOST,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        self.s = self.session = self.sess = _requests.Session() if _requests else None

    def _get(self, url, referer=None):
        h = dict(self.header)
        if referer:
            h["Referer"] = referer
        if self.s is not None:
            try:
                r = self.s.get(url, headers=h, timeout=12, allow_redirects=True)
                if r.status_code < 400:
                    return r.text
            except Exception:
                pass
        try:
            import urllib.request
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=12) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception:
            return ""

    def _u(self, u):
        if not u:
            return u
        u = u.strip()
        if u.startswith("//"):
            return "https:" + u
        if u.startswith("http"):
            return u
        if u.startswith("/"):
            m = re.match(r"(https?://[^/]+)", _GL_HOST)
            return (m.group(1) if m else _GL_HOST) + u
        return _GL_HOST.rstrip("/") + "/" + u.lstrip("/")

    def isVideoFormat(self, url):
        if not url:
            return False
        u = str(url).lower()
        return u.endswith((".m3u8", ".mp4", ".flv", ".mkv", ".ts", ".avi")) or "m3u8" in u

    def init(self, extend=""):
        """drpy 空闲刷新钩子：仅复位会话无关状态，不依赖本方法被执行。"""
        return None

    def _ensure_boot(self) -> None:
        try:
            if not self.protocol.session_id:
                self.protocol.handshake()
            if not self.protocol.players:
                self.protocol.boot()
        except Exception as e:
            self.last_error = "%s:%s" % (type(e).__name__, e)

    def _search(self, keyword, page=1, limit=21, category_id="", genre="", area="",
                sort="vod_hits_month"):
        self._ensure_boot()
        try:
            return self.protocol.search(keyword, page, limit, category_id,
                                        genre=genre, area=area, sort=sort)
        except Exception:
            try:
                self.protocol.reset_session()
                self._ensure_boot()
                return self.protocol.search(keyword, page, limit, category_id,
                                            genre=genre, area=area, sort=sort)
            except Exception as e:
                self.last_error = "%s" % e
                return {"videos": [], "page": page, "pagecount": 1,
                        "limit": limit, "total": 0}

    # ---- T3 契约 ----

    def homeContent(self, filter=False):
        classes = [{"type_id": tid, "type_name": nm} for tid, nm in self._categories]
        filters = {tid: self._filters_for(tid) for tid, nm in self._categories}
        cards = []
        try:
            result = self._search("", 1, 21)
            cards = self._cards(result.get("videos", []), 1, 21)[:20]
        except Exception:
            pass
        return {"class": classes, "filters": filters, "list": cards}

    def homeVideoContent(self):
        return self.homeContent()

    def categoryContent(self, tid, pg="1", filter=True, extend=""):
        pg = max(1, int(pg or 1))
        tid = str(tid or "").strip()
        genre = self._extend_value(extend, "类型")
        area = self._extend_value(extend, "地区")
        sort = self._extend_value(extend, "排序") or "vod_hits_month"
        result = self._search("", pg, 21, tid, genre=genre, area=area, sort=sort)
        return {"class": [{"type_id": t, "type_name": nm}
                          for t, nm in self._categories],
                "filters": {t: self._filters_for(t) for t, nm in self._categories},
                "list": self._cards(result.get("videos", []), pg, 21),
                "page": pg, "pagecount": result.get("pagecount", 1),
                "limit": result.get("limit", 21), "total": result.get("total", 0)}

    def detailContent(self, ids, flags=None):
        vod_id = self._detail_id(ids)
        if not vod_id:
            return {"list": []}
        self._ensure_boot()
        try:
            detail = self.protocol.detail(vod_id)
        except Exception:
            self.protocol.reset_session()
            self._ensure_boot()
            detail = self.protocol.detail(vod_id)
        if not detail:
            return {"list": []}

        play_from, play_blocks = [], []
        for source in detail["sources"]:
            episodes = []
            for ep in source["episodes"]:
                idx = ep["index"] or len(episodes) + 1
                encoded = "{}@{}@{}@{}".format(ep["id"], source["parser_id"],
                                               detail["name"], idx)
                episodes.append("%s$%s" % (ep["name"], encoded))
            if episodes:
                play_from.append(self._clean_name(source["name"]))
                play_blocks.append("#".join(episodes))
        paired = list(zip(play_from, play_blocks))
        paired.sort(key=lambda x: self._rank(x[0]))

        vod = {
            "vod_id": detail["id"],
            "vod_name": detail["name"],
            "vod_pic": detail["pic"],
            "vod_year": detail["year"],
            "vod_area": detail["area"],
            "vod_content": detail["content"],
            "vod_remarks": detail["remarks"],
            "vod_play_from": "$$$".join(p[0] for p in paired),
            "vod_play_url": "$$$".join(p[1] for p in paired),
        }
        return {"list": [vod]}

    def searchContent(self, key, quick=False, pg="1"):
        kw = (key or "").strip()
        if not kw:
            return {"list": []}
        pg = max(1, int(pg or 1))
        result = self._search(kw, pg, 21)
        return {"list": self._cards(result.get("videos", []), pg, 21)}

    def playerContent(self, flag, ids, vipFlags=None):
        # TVBox 传 list（如 ["id@parser@name@1"]），CLI 传 str，统一解包
        id = ids[0] if isinstance(ids, (list, tuple)) and ids else ids
        id = str(id or "").strip()
        header = self._play_header(id)
        try:
            raw_id, parser_id, vod_name, episode_index = id.split("@", 3)
            parser_id = int(parser_id or 0)
        except ValueError:
            raw_id, parser_id, vod_name, episode_index = id, 0, "", "1"
        url = raw_id if (isinstance(raw_id, str) and self._is_playable_url(raw_id)) else ""
        if not url and parser_id:
            self._ensure_boot()
            parser = self.protocol.parsers.get(parser_id, {})
            if parser and not parser.get("server", True):
                try:
                    url = self._external_play(parser_id, raw_id)
                except Exception:
                    url = ""
            if not url:
                try:
                    url = self.protocol.play(parser_id, raw_id)
                except Exception:
                    try:
                        self.protocol.reset_session()
                        self._ensure_boot()
                        url = self.protocol.play(parser_id, raw_id)
                    except Exception:
                        url = ""
        return {"parse": 0, "url": url or "", "header": json.dumps(header)}

    # ---- 工具 ----

    _PROMO_MARKS = ("glgl.tv", "下载地址", "版本已失效", "shu.jpg")

    @classmethod
    def _is_promo(cls, name, pic):
        blob = "%s %s" % (name or "", pic or "")
        return any(mk in blob for mk in cls._PROMO_MARKS)

    def _cards(self, videos, page, limit):
        cards = []
        for v in videos:
            if not v.get("vod_id"):
                continue
            name, pic = v.get("vod_name") or "", v.get("vod_pic") or ""
            if self._is_promo(name, pic):
                continue
            cards.append({"vod_id": str(v["vod_id"]), "vod_name": name,
                          "vod_pic": pic,
                          "vod_remarks": v.get("vod_remarks") or ""})
        return cards

    @staticmethod
    def _detail_id(ids) -> str:
        text = str(ids).strip()
        if text.isdigit():
            return text
        m = re.search(r"(?:^|[^0-9])(\d{1,12})(?:$|[^0-9])", text)
        return m.group(1) if m else ""

    @staticmethod
    def _clean_name(name: str) -> str:
        if not name:
            return ""
        c = re.sub(r'[【\[\(（].*?[】\]）)]', '', name)
        c = re.sub(r'\s*(?:HD|VIP|备用|推荐|极速|高清|标清|蓝光|超清|试看|抢先|预告|新版|旧版)\s*$',
                   '', c, flags=re.I)
        return re.sub(r'\s+', ' ', c).strip()

    @classmethod
    def _rank(cls, nm: str) -> int:
        c = cls._clean_name(nm).lower()
        for i, name in enumerate(cls._play_order):
            if c == name.lower() or c.startswith(name.lower()) or name.lower() in c:
                return i
        up = cls._clean_name(nm).upper()
        if "4K" in up:
            return 1000
        if "2K" in up:
            return 2000
        if "☆" in nm:
            return 3000
        return 4000

    def _play_header(self, url: str) -> dict:
        # 多数第三方 CDN 带不带 Referer 都能播；但 picovr / ppvod / quark
        # 带 Referer 反而 403（实测）。动态：这些域名去 Referer。
        _no_ref = ("picovr.com", "ppvod", "drive.quark.cn")
        h = {"User-Agent": USER_AGENT}
        if not (url and any(d in url for d in _no_ref)):
            h["Referer"] = self._GL_HOST + "/"
        return h

    def _is_playable_url(self, value) -> bool:
        if not isinstance(value, str):
            return False
        url = value.strip()
        if not re.match(r"^https?://", url, re.I):
            return False
        return any(m in url.lower() for m in
                   (".m3u8", ".mp4", ".mkv", ".flv", ".ts", "/m.php", "?data="))

    def _external_play(self, parser_id, play_id) -> str:
        parser = self.protocol.parsers.get(parser_id, {})
        api_url = str(parser.get("url") or "").strip()
        if not api_url:
            return ""
        encoded = quote(str(play_id), safe="")
        target = api_url.replace("{url}", encoded) if "{url}" in api_url else api_url + encoded
        try:
            status, body = _http_get(target, {"User-Agent": USER_AGENT}, 15)
            payload = json.loads(body.decode("utf-8", "replace")) if status == 200 else {}
        except Exception:
            payload = {}
        return self._extract_play_url(payload, parser.get("result_key") or "url")

    def _extract_play_url(self, value, preferred_key="url") -> str:
        if isinstance(value, str):
            return value if self._is_playable_url(value) else ""
        if isinstance(value, dict):
            for key in (preferred_key, "url", "play_url", "playUrl", "m3u8", "data"):
                if key in value:
                    found = self._extract_play_url(value[key], preferred_key)
                    if found:
                        return found
            for item in value.values():
                found = self._extract_play_url(item, preferred_key)
                if found:
                    return found
        elif isinstance(value, (list, tuple)):
            for item in value:
                found = self._extract_play_url(item, preferred_key)
                if found:
                    return found
        return ""

    # ---- drpy 兼容辅助 ----

    def getName(self):
        return self.display_name

    def getDependence(self):
        return []

    def localProxy(self, param):
        u = param.get("url", "") if isinstance(param, dict) else ""
        if not u:
            return [403, "text/plain", b"", None]
        h = dict(self.header)
        if self.s is not None:
            try:
                r = self.s.get(u, headers=h, timeout=15)
                return [200, r.headers.get("Content-Type", "application/octet-stream"),
                        r.content, None]
            except Exception:
                pass
        try:
            import urllib.request
            req = urllib.request.Request(u, headers=h)
            with urllib.request.urlopen(req, timeout=15) as resp:
                return [200, resp.headers.get("Content-Type", "application/octet-stream"),
                        resp.read(), None]
        except Exception:
            return [403, "text/plain", b"", None]

    def manualVideoCheck(self):
        return False

    def action(self, action):
        return {}

    def destroy(self):
        return None


# ----------------------------------------------------------------------------
# 咕噜接入层（本次新增的全部逻辑都在这里，影探原有逻辑一行未动）
#   详情页：按片名（+年份校验）在咕噜找同一部片 → 只把白名单线路挂到该片
#   播放  ：线路标识以 gl4k@ 开头的交给咕噜取流；取不到或链已死 → 按同一集回落影探原线路
# ----------------------------------------------------------------------------
GL_LINES = ('新咕噜4K',)          # 白名单：只收 ffprobe 实测宽度 >=3400 的线路（不是按名字挑的）
GL_LABEL_PREFIX = '咕噜·'
GL_4K_FIRST = True               # True = 4K 线排在该片第一条（播放器默认播第一条）
GL_DETAIL_BUDGET = 5.0            # 详情页最多等咕噜几秒；超时先出影探原线路，后台继续查，下次打开就有了
GL_TTL_OK = 6 * 3600              # 匹配成功缓存 6 小时
GL_TTL_MISS = 600                 # 确认没有：缓存 10 分钟
GL_TTL_RETRY = 120                # 咕噜临时没响应：2 分钟后再试（不当成“没有”）
GL_PROBE = True                   # 取到地址后先探活，死链直接回落
GL_DEBUG = False                  # 排障时改 True，会打印匹配过程

import base64 as _gl_b64
import re as _gl_re
import time as _gl_time
from concurrent.futures import TimeoutError as _GL_TIMEOUT

_GL_TOKEN = 'gl4k@'
_GL_MAX_CACHE = 300
_GL_STRIP = ('剧场版', '电影版', '电影', '剧版')
_gl_lock = threading.Lock()
_gl_cache = {}                    # 片名键 -> (线路或 None, 过期时间)
_gl_pending = {}                  # 片名键 -> 正在查的任务
_gl_pool = ThreadPoolExecutor(1)
_gl_box = [None]
_gl_fb = {}                      # 影探片 id -> 各原线路的各集播放地址（回落用）


def _gl_say(*parts):
    if GL_DEBUG:
        print('影探4K·咕噜：%s' % ' '.join(str(p) for p in parts))


def _gl_client():
    with _gl_lock:
        if _gl_box[0] is None:
            _gl_box[0] = GuluSpider()
        return _gl_box[0]


def _gl_warm():
    """后台先握手 + 拉线路表，第一次打开详情页就不用现等。"""
    try:
        _gl_client()._ensure_boot()
    except Exception as e:
        _gl_say('预热失败', e)


def _gl_enc(value):
    return _gl_b64.urlsafe_b64encode(str(value).encode('utf-8')).decode('ascii')


def _gl_dec(value):
    pad = '=' * (-len(value) % 4)
    return _gl_b64.urlsafe_b64decode(value + pad).decode('utf-8', 'replace')


def _gl_year_of(value):
    m = _gl_re.search(r'(19|20)\d{2}', text(value))
    return m.group(0) if m else ''


def _gl_core(value):
    key = norm_key(value)
    for word in _GL_STRIP:
        key = key.replace(word, '')
    return key


def _gl_tier(query, cand):
    """0 = 同名；1 = 一方包含另一方；9 = 不是。"""
    q, c = _gl_core(query), _gl_core(cand)
    if not q or not c:
        return 9
    if q == c:
        return 0
    if q in c or c in q:
        return 1 if min(len(q), len(c)) >= max(len(q), len(c)) * 0.5 else 9
    return 9


def _gl_lookup(name, year):
    """在咕噜里找同一部片并取出白名单线路。
    返回 'ok'（取到）/ 'miss'（真没有）/ 'retry'（咕噜临时没给，很快再试）。"""
    try:
        return _gl_lookup_real(name, year)
    except Exception as e:
        _gl_say('查询出错', e)
        return 'retry', None


def _gl_lookup_real(name, year):
    cl = _gl_client()
    cards = (cl.searchContent(name, False) or {}).get('list') or []
    if not cards:
        _gl_say('「%s」咕噜搜索无结果' % name)
        return 'retry', None
    yq = _gl_year_of(year)
    cands = []
    for i, card in enumerate(cards[:30]):
        cname = text(card.get('vod_name'))
        if not cname or not text(card.get('vod_id')):
            continue
        tier = _gl_tier(name, cname)
        if tier > 1:
            continue
        yc = _gl_year_of(card.get('vod_remarks'))
        if yq and yc and yq != yc:
            continue                     # 年份对不上：续集/旧版，不是同一部
        if tier == 1 and not (yq and yc):
            continue                     # 只是名字包含时，必须有年份能核对才认
        cands.append((tier, i, str(card.get('vod_id'))))
    cands.sort()
    _gl_say('「%s」候选 %d' % (name, len(cands)))
    if not cands:
        return 'miss', None
    got = None
    for tier, i, vid in cands[:4]:
        r = cl.detailContent([vid]) or {}
        vod = (r.get('list') or [{}])[0]
        froms = str(vod.get('vod_play_from') or '').split('$$$')
        urls = str(vod.get('vod_play_url') or '').split('$$$')
        for j, lab in enumerate(froms):
            lab = lab.strip()
            if j < len(urls) and lab in GL_LINES and urls[j].strip():
                _gl_say('「%s」命中 %s' % (name, lab))
                return 'ok', (['%s%s' % (GL_LABEL_PREFIX, lab)], [urls[j]])
        if not r.get('list'):
            got = 'retry'                 # 详情没取回来（多半是咕噜那边临时拒绝），不算真的没有
    _gl_say('「%s」无白名单线路 %s' % (name, got or ''))
    return got or 'miss', None


def _gl_build(name, year):
    key = norm_key(name) + '|' + _gl_year_of(year)
    state, got = _gl_lookup(name, year)
    ttl = {'ok': GL_TTL_OK, 'miss': GL_TTL_MISS}.get(state, GL_TTL_RETRY)
    with _gl_lock:
        _gl_cache[key] = (got, _gl_time.time() + ttl)
        _gl_pending.pop(key, None)
        while len(_gl_cache) > _GL_MAX_CACHE:
            _gl_cache.pop(next(iter(_gl_cache)))
    return got


def _gl_tokenized(block, old_url, vid):
    """把咕噜的剧集串改写成接入层能识别的标识。
    标识 = gl4k@<咕噜编码>@<首条影探线路同一集的地址>@<影探片id>@<第几集>
    影探各原线路的地址另存在内存表里，回落时按同一集逐条试。"""
    table = []
    for line in old_url.split('$$$'):
        table.append([e.split('$', 1)[1] if '$' in e else '' for e in line.split('#')])
    if vid and table:
        with _gl_lock:
            _gl_fb[str(vid)] = table
            while len(_gl_fb) > _GL_MAX_CACHE:
                _gl_fb.pop(next(iter(_gl_fb)))
    first = table[0] if table else []
    out = []
    for i, entry in enumerate(block.split('#')):
        sep = entry.find('$')
        if not entry or sep <= 0 or sep >= len(entry) - 1:
            continue
        fb = first[i] if i < len(first) and first[i] else (first[0] if first and first[0] else '')
        out.append('%s$%s%s@%s@%s@%d' % (entry[:sep], _GL_TOKEN,
                                         _gl_enc(entry[sep + 1:]), _gl_enc(fb),
                                         _gl_enc(vid or ''), i))
    return '#'.join(out)


def _gl_fallback(flag, first_fb, vid, idx, vipFlags):
    """咕噜这条线拿不到能播的地址时：按同一集，依次试影探原线路（最多 3 条）。"""
    cands = []
    table = _gl_fb.get(vid) if vid else None
    if table:
        for line in table:
            if 0 <= idx < len(line) and line[idx]:
                cands.append(line[idx])
        if not cands and table and table[0]:
            pick = table[0][min(idx, len(table[0]) - 1)]
            if pick:
                cands.append(pick)
    if first_fb and first_fb not in cands:
        cands.append(first_fb)
    for cand in cands[:3]:
        try:
            r = play(cand)
        except Exception as e:
            _gl_say('回落线路失败', e)
            continue
        url = text((r or {}).get('url'))
        if url and (not GL_PROBE or probe_alive(url)):
            _gl_say('已回落影探原线路')
            return r
    return {'parse': 0, 'url': '', 'header': dict(PARSE_HEADERS)}


def _gl_attach(vod):
    name = text(vod.get('vod_name'))
    if not name:
        return
    year = vod.get('vod_year')
    key = norm_key(name) + '|' + _gl_year_of(year)
    with _gl_lock:
        item = _gl_cache.get(key)
        if item and item[1] <= _gl_time.time():
            _gl_cache.pop(key, None)
            item = None
        fut = _gl_pending.get(key)
        if item is None and fut is None:
            fut = _gl_pool.submit(_gl_build, name, year)
            _gl_pending[key] = fut
    if item is None:
        try:
            got = fut.result(timeout=GL_DETAIL_BUDGET)
        except _GL_TIMEOUT:
            return
        except Exception as e:
            _gl_say('后台查询失败', e)
            return
    else:
        got = item[0]
    if not got:
        return
    old_from = str(vod.get('vod_play_from') or '')
    old_url = str(vod.get('vod_play_url') or '')
    if GL_LABEL_PREFIX in old_from:
        return
    play = _gl_tokenized(got[1][0], old_url, vod.get('vod_id'))
    if not play:
        return
    pair = [(got[0][0], play)]
    rest = [(old_from, old_url)] if old_from and old_url else []
    pairs = pair + rest if GL_4K_FIRST else rest + pair
    vod['vod_play_from'] = '$$$'.join(p[0] for p in pairs)
    vod['vod_play_url'] = '$$$'.join(p[1] for p in pairs)


# 注意：类体里不能写 Spider.xxx(self) —— 那个名字在调用时已指向本类自己，会无限递归。
#       所以先把上一层 Spider 存进 _GL_BASE，一律通过它调用。
_GL_BASE = Spider


class Spider(_GL_BASE):
    def init(self, extend=''):
        _GL_BASE.init(self, extend)
        _gl_pool.submit(_gl_warm)

    def detailContent(self, ids):
        res = detail(ids)
        for vod in (res or {}).get('list') or []:
            try:
                _gl_attach(vod)
            except Exception as e:
                _gl_say('挂载失败', e)
            try:
                _reorder_lines(vod)
            except Exception as e:
                _gl_say('线路排序失败', e)
        return res

    def playerContent(self, flag, id, vipFlags):
        raw = id[0] if isinstance(id, (list, tuple)) and id else id
        raw = text(raw)
        tail = raw.split('$', 1)[1] if '$' in raw else raw
        if not tail.startswith(_GL_TOKEN):
            return _GL_BASE.playerContent(self, flag, id, vipFlags)
        encoded, first_fb, vid, idx = '', '', '', 0
        try:
            parts = tail[len(_GL_TOKEN):].split('@')
            encoded, first_fb, vid = _gl_dec(parts[0]), _gl_dec(parts[1]), _gl_dec(parts[2])
            idx = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        except Exception as e:
            _gl_say('标识解不开', e)
        url, header = '', {}
        if encoded:
            try:
                r = _gl_client().playerContent(flag, [encoded], vipFlags) or {}
                url = text(r.get('url'))
                header = object_of(r.get('header'))
            except Exception as e:
                _gl_say('取流出错', e)
                url = ''
            if url and GL_PROBE:
                try:
                    if not probe_alive(url):
                        _gl_say('咕噜链已失效，回落影探')
                        url = ''
                except Exception:
                    pass
        if url:
            return {'parse': 0, 'url': url,
                    'header': header or dict(PARSE_HEADERS)}
        return _gl_fallback(flag, first_fb, vid, idx, vipFlags)

    def destroy(self):
        _GL_BASE.destroy(self)
        try:
            _gl_pool.shutdown(wait=False)
        except Exception:
            pass


# ====================================================================================================
# 【追加块 · 电影猎手三条 4K 线路】（2026-11-29，从 dyls.py 移植）
#   线路：尊享4k / 4K-官方线路C / 4k-mj（55App 协议：RC4 配置引导 + RSA/HMAC 签名 + parse_url 换直链）
#   详情页：按片名(+年份核对)在电影猎手找同一部片，命中白名单线路就挂到该片，排在咕噜·新咕噜4K 之后
#   播放  ：线路标识以 dyls@ 开头 → /v1/movie_addr/parse_url 换直链（Lavf UA）；
#           取不到或链已死 → 按同一集回落影探原线路（复用咕噜层的回落表 _gl_fb 与 _gl_fallback）
# ====================================================================================================
import hashlib as _dyls_hashlib
import hmac as _dyls_hmac
import random as _dyls_random
import urllib.parse as _dyls_up

DYLS_RC4_KEY = bytearray(b'IPQMhHPWlq8vBlR3bbqDL9lfiCkRQ5Dn')
DYLS_HMAC_KEY = b'635a580fcb5dc6e60caa39c31a7bde48'
DYLS_RSA_N_HEX = (
    'd3617f90f839036357e2a6792529ecf9b8e154c082e896d38932a96e0360'
    '89753e2a4a2b83a0e3efa812ebc801f259616d42825e321dca09c73ebc551'
    'd67f39b38acabd3fd6b09970640a4ef84a4825c762ca1dafe6373f62be0e9'
    '8cd0e69405504592d037e898605756daaf065397302471a7af6859a32c9df'
    '8e7055fb427bbc76d7cd4224a812dd5d235f33d020e6a7510eb242dc2a81e'
    'b9109dc04565736534dc5d274c5bd8b7ab31193dac0f34f7b9c8f61b31922'
    '85cb72baaf1199d12b5a1a93aeff8a17fb8b03c9a9d73eebc65812699dab0'
    'ba73af45d8eaf3d7d03157a59aa7110fd4587b4f2ffb10f11bd0a8f73ee17'
    '17193b14aae331921dbdb8d6b')
DYLS_RSA_E = 65537
DYLS_CONFIG_URLS = [
    'https://w3gdvrh.dyls.vip/public/drafts/config_v7.txt',
    'https://sougu2vv1.s3.ap-northeast-1.amazonaws.com/public/drafts/config_v7.txt',
]
DYLS_API_FALLBACK = 'https://rnn57nfgn.qlpru.cn/api'
DYLS_HEADERS = {
    'User-Agent': 'Android',
    'Accept': 'application/prs.55App.v2+json',
    'X-Client-Setting': '{"pure-mode":0}',
    'X-Client-UUID': '{"device_id":"b1e50847d25f4c4bbba036f0093487f6","type":1,"brand":"Xiaomi","model":"M2102J2SC","system_version":33,"sdk_version":"3.1.2.1"}',
    'X-Client-Version': '3095',
    'X-App-Version': '3095',
    'X-App-Lang': 'zh_CN',
    'Connection': 'keep-alive',
}
DYLS_LINES = ('尊享4k', '4k-官方线路c', '4k-mj')   # 白名单（小写匹配）
DYLS_TOKEN = 'dyls@'
DYLS_PLAY_UA = 'Lavf/58.29.100'
DYLS_DEBUG = False
DYLS_TTL_OK = 600
DYLS_TTL_MISS = 120
DYLS_TTL_RETRY = 120
DYLS_TIMEOUT = 8

_dyls_lock = threading.Lock()
_dyls_state = {'host': '', 'ready': False}
_dyls_cache = {}                  # 片名键 -> (线路或 None, 过期时间)
_dyls_pool = ThreadPoolExecutor(1)


def _dyls_say(*parts):
    if DYLS_DEBUG:
        print('影探4K·电影猎手：%s' % ' '.join(str(p) for p in parts))


def _dyls_rc4(key, data):
    key = bytearray(key)
    data = bytearray(data)
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xff
        s[i], s[j] = s[j], s[i]
    out = bytearray()
    i = j = 0
    for c in data:
        i = (i + 1) & 0xff
        j = (j + s[i]) & 0xff
        s[i], s[j] = s[j], s[i]
        out.append(c ^ s[(s[i] + s[j]) & 0xff])
    return bytes(out)


def _dyls_cfg_decrypt(cipher_b64):
    std = cipher_b64.replace('-', '+').replace('_', '/')
    std += '=' * ((4 - len(std) % 4) % 4)
    return _dyls_rc4(DYLS_RC4_KEY, base64.b64decode(std)).decode('utf-8', 'replace')


def _dyls_b2i(bs):
    n = 0
    for c in bytearray(bs):
        n = n << 8 | c
    return n


def _dyls_i2b(n, length):
    b = bytearray(length)
    for i in range(length - 1, -1, -1):
        b[i] = n & 255
        n >>= 8
    return bytes(b)


def _dyls_rsa_encrypt(data):
    """RSA2048 PKCS1 v1.5 分段加密 -> urlsafe base64 无 padding（纯 Python，含 Jython 兜底）"""
    n = int(DYLS_RSA_N_HEX, 16)
    k = (n.bit_length() + 7) // 8
    chunk = k - 11
    data = bytearray(data)
    out = bytearray()
    for i in range(0, len(data), chunk):
        block = data[i:i + chunk]
        m = bytearray([0, 2])
        for _ in range(k - len(block) - 3):
            m.append(_dyls_random.randint(1, 255))
        m.append(0)
        m += block
        out += bytearray(_dyls_i2b(pow(_dyls_b2i(m), DYLS_RSA_E, n), k))
    return base64.urlsafe_b64encode(bytes(out)).decode('ascii').replace('=', '')


def _dyls_sign(params):
    """55App 请求签名：业务参数 JSON -> RSA(pack) + HMAC-MD5(signature)"""
    p = {}
    for k, v in (params or {}).items():
        if v is not None and k not in ('timestamp', 'sign'):
            p[k] = v
    p['timestamp'] = str(int(_gl_time.time()))
    js = json.dumps(p, separators=(', ', ': '))
    pack = _dyls_rsa_encrypt(js.encode('utf-8'))
    sig = _dyls_hmac.new(DYLS_HMAC_KEY, pack.encode('ascii'), _dyls_hashlib.md5).hexdigest()
    return {'pack': pack, 'signature': sig}


def _dyls_host():
    with _dyls_lock:
        if _dyls_state['ready']:
            return _dyls_state['host']
        _dyls_state['ready'] = True
    host = ''
    for u in DYLS_CONFIG_URLS:
        try:
            rsp = SESSION.get(u, headers=DYLS_HEADERS, timeout=8)
            txt = text(rsp.text).strip()
            if not txt:
                continue
            if re.match(r'^[0-9a-fA-F]+$', txt) and len(txt) % 2 == 0:
                txt = bytearray.fromhex(txt).decode('ascii')
            cfg = object_of(_dyls_cfg_decrypt(txt))
            host = (cfg.get('api_service') or '').strip().rstrip('/')
            if host:
                break
        except Exception as e:
            _dyls_say('引导配置失败', u, e)
            continue
    if not host:
        host = DYLS_API_FALLBACK
    with _dyls_lock:
        _dyls_state['host'] = host
    _dyls_say('API host:', host)
    return host


def _dyls_warm():
    try:
        _dyls_host()
    except Exception as e:
        _dyls_say('预热失败', e)


def _dyls_api(path, params=None):
    host = _dyls_host()
    qs = _dyls_sign(params or {})
    h = dict(DYLS_HEADERS)
    h['timestamp'] = str(int(_gl_time.time()))
    url = host + path + '?' + _dyls_up.urlencode(qs)
    rsp = SESSION.get(url, headers=h, timeout=DYLS_TIMEOUT)
    if rsp.status_code != 200:
        raise Exception('HTTP %s' % rsp.status_code)
    data = object_of(rsp.text)
    if not isinstance(data, dict):
        raise Exception('响应非 JSON')
    return data


def _dyls_lookup(name, year):
    """在电影猎手找同一部片并取出白名单线路。返回 (state, got)：
    got = ([线路名...], [剧集串...]) 或 None。"""
    try:
        j = _dyls_api('/v1/movie/search', {'keyword': name, 'page': 1, 'pageSize': 20})
        cards = ((j.get('data') or {}).get('list')) or []
    except Exception as e:
        _dyls_say('搜索出错', e)
        return 'retry', None
    if not cards:
        _dyls_say('「%s」搜索无结果' % name)
        return 'retry', None
    yq = _gl_year_of(year)
    cands = []
    for i, card in enumerate(cards[:30]):
        cname = text(card.get('vod_name') or card.get('name'))
        cid = text(card.get('vod_id') or card.get('id'))
        if not cname or not cid:
            continue
        tier = _gl_tier(name, cname)
        if tier > 1:
            continue
        yc = _gl_year_of(card.get('year') or card.get('dynamic') or card.get('label') or card.get('vod_remarks'))
        if yq and yc and yq != yc:
            continue
        if tier == 1 and not (yq and yc):
            continue
        cands.append((tier, i, cid))
    cands.sort()
    _dyls_say('「%s」候选 %d' % (name, len(cands)))
    if not cands:
        return 'miss', None
    got = None
    for tier, i, mid in cands[:4]:
        try:
            d = (_dyls_api('/v1/movie/detail', {'id': mid}).get('data')) or {}
        except Exception:
            got = 'retry'
            continue
        labels, blocks = [], []
        for pf in (d.get('play_from') or []):
            code = text(pf.get('code'))
            nm = (text(pf.get('name')) or code).strip()
            if nm.lower() not in DYLS_LINES:
                continue
            eps = pf.get('list') or []
            if not eps:
                try:
                    eps = (_dyls_api('/v1/movie_addr/list',
                                     {'movie_id': mid, 'from_code': code}).get('data')) or []
                except Exception:
                    eps = []
            if not eps:
                continue
            urls = []
            for ep in eps:
                eid = text(ep.get('episode_id'))
                purl = text(ep.get('play_url') or '')
                urls.append('%s$%s@@%s@@%s@@%s' % (text(ep.get('episode_name')) or '正片',
                                                   mid, code, eid, purl))
            if urls:
                labels.append(nm)
                blocks.append('#'.join(urls))
        if labels:
            _dyls_say('「%s」命中 %s' % (name, '/'.join(labels)))
            return 'ok', (labels, blocks)
        if not d:
            got = 'retry'
    _dyls_say('「%s」无白名单线路 %s' % (name, got or ''))
    return got or 'miss', None


def _dyls_build(name, year):
    key = norm_key(name) + '|' + _gl_year_of(year)
    state, got = _dyls_lookup(name, year)
    ttl = {'ok': DYLS_TTL_OK, 'miss': DYLS_TTL_MISS}.get(state, DYLS_TTL_RETRY)
    with _dyls_lock:
        _dyls_cache[key] = (got, _gl_time.time() + ttl)
        while len(_dyls_cache) > _GL_MAX_CACHE:
            _dyls_cache.pop(next(iter(_dyls_cache)))
    return got


def _dyls_tokenized(block, old_url, vid):
    """把电影猎手剧集串改写成 dyls@ 令牌。
    令牌 = dyls@<mid>@<code>@<eid>@<purl>@<首条影探线同一集地址>@<影探片id>@<第几集>（字段 _gl_enc 编码）
    影探各原线路的各集地址存进回落表 _gl_fb（与咕噜层共用）。"""
    table = []
    for line in old_url.split('$$$'):
        table.append([e.split('$', 1)[1] if '$' in e else '' for e in line.split('#')])
    if vid and table:
        with _gl_lock:
            _gl_fb[str(vid)] = table
            while len(_gl_fb) > _GL_MAX_CACHE:
                _gl_fb.pop(next(iter(_gl_fb)))
    first = table[0] if table else []
    out = []
    for i, entry in enumerate(block.split('#')):
        sep = entry.find('$')
        if not entry or sep <= 0 or sep >= len(entry) - 1:
            continue
        seg = entry[sep + 1:].split('@@')
        if len(seg) != 4:
            out.append(entry)          # 已是直链的集数原样保留
            continue
        fb = first[i] if i < len(first) and first[i] else (first[0] if first and first[0] else '')
        out.append('%s$%s%s@%s@%s@%s@%s@%s@%d' % (
            entry[:sep], DYLS_TOKEN,
            _gl_enc(seg[0]), _gl_enc(seg[1]), _gl_enc(seg[2]), _gl_enc(seg[3]),
            _gl_enc(fb), _gl_enc(vid or ''), i))
    return '#'.join(out)


def _dyls_attach(vod):
    name = text(vod.get('vod_name'))
    if not name:
        return
    old_from = str(vod.get('vod_play_from') or '')
    if DYLS_TOKEN in old_from:
        return
    year = vod.get('vod_year')
    key = norm_key(name) + '|' + _gl_year_of(year)
    with _dyls_lock:
        item = _dyls_cache.get(key)
        if item and item[1] <= _gl_time.time():
            _dyls_cache.pop(key, None)
            item = None
    got = item[0] if item else _dyls_build(name, year)
    if not got:
        return
    labels, blocks = got
    old_url = str(vod.get('vod_play_url') or '')
    pairs = []
    if old_from and old_url:
        pairs = list(zip(old_from.split('$$$'), old_url.split('$$$')))
    added = 0
    for lab, block in zip(labels, blocks):
        play = _dyls_tokenized(block, old_url, vod.get('vod_id'))
        if not play:
            continue
        pairs.append((lab, play))
        added += 1
    if not added:
        return
    vod['vod_play_from'] = '$$$'.join(p[0] for p in pairs)
    vod['vod_play_url'] = '$$$'.join(p[1] for p in pairs)


_DYLS_BASE = Spider


class Spider(_DYLS_BASE):
    def init(self, extend=''):
        _DYLS_BASE.init(self, extend)
        _dyls_pool.submit(_dyls_warm)

    def detailContent(self, ids):
        res = _DYLS_BASE.detailContent(self, ids)
        for vod in (res or {}).get('list') or []:
            try:
                _dyls_attach(vod)
            except Exception as e:
                _dyls_say('挂载失败', e)
            try:
                _reorder_lines(vod)
            except Exception as e:
                _dyls_say('线路排序失败', e)
        return res

    def playerContent(self, flag, id, vipFlags):
        raw = id[0] if isinstance(id, (list, tuple)) and id else id
        raw = text(raw)
        tail = raw.split('$', 1)[1] if '$' in raw else raw
        if not tail.startswith(DYLS_TOKEN):
            return _DYLS_BASE.playerContent(self, flag, id, vipFlags)
        mid = code = eid = purl = fb = vid = ''
        idx = 0
        try:
            parts = tail[len(DYLS_TOKEN):].split('@')
            mid, code, eid, purl = (_gl_dec(parts[0]), _gl_dec(parts[1]),
                                    _gl_dec(parts[2]), _gl_dec(parts[3]))
            fb = _gl_dec(parts[4]) if len(parts) > 4 and parts[4] else ''
            vid = _gl_dec(parts[5]) if len(parts) > 5 and parts[5] else ''
            idx = int(parts[6]) if len(parts) > 6 and parts[6].isdigit() else 0
        except Exception as e:
            _dyls_say('标识解不开', e)
        url = ''
        if purl.startswith('http'):
            url = purl                 # 直链集数直接播
        elif mid and code and eid and purl:
            try:
                j = _dyls_api('/v1/movie_addr/parse_url', {
                    'movie_id': mid, 'episode_id': eid, 'from_code': code,
                    'play_url': purl, 'type': 'play'})
                url = text((j.get('data') or {}).get('play_url'))
            except Exception as e:
                _dyls_say('取流出错', e)
        if url:
            return {'parse': 0, 'url': url, 'header': {'User-Agent': DYLS_PLAY_UA}}
        return _gl_fallback(flag, fb, vid, idx, vipFlags)

    def destroy(self):
        _DYLS_BASE.destroy(self)
        try:
            _dyls_pool.shutdown(wait=False)
        except Exception:
            pass


# ====================================================================================================
# 【追加块 · 河豚 蓝光4K 线路】（2026-11-29，从 河豚.py 移植）
#   线路：蓝光4K（55App 变体协议：protobuf + AES/RSA 签名 + videoUsableUrl 换直链+下发播放头）
#   域名：来自 qyg2.txt（{"domain": "http://43.241.18.119:18004"}），已内置；域名变了可用
#         init(extend) 传 {"hetun_host": "http://新域名:端口"} 或 {"hetun_config": "https://.../qyg2.txt"} 覆盖
#   详情页：按片名(+年份核对)在河豚找同一部片，命中"蓝光4K"开头线路就挂到该片，排咕噜·新咕噜4K 之后
#   播放  ：河豚@ 开头的集数标识 → /api/proto/v5/videoUsableUrl 换直链（服务器下发播放头原样透传）
# ====================================================================================================
import random as _ht_random
import uuid as _ht_uuid
import threading as _ht_threading

try:
    from Crypto.PublicKey import RSA as _ht_RSA
    from Crypto.Cipher import PKCS1_v1_5 as _ht_PKCS1
    from Crypto.Util.Padding import pad as _ht_pad
except Exception:
    _ht_RSA = _ht_PKCS1 = _ht_pad = None

HT_CONFIG_URLS = []                       # 可选：qyg2.txt 类配置地址（返回 {"domain": "..."}）
HT_HOST_DEFAULT = 'http://43.241.18.119:18004'   # ← qyg2.txt 下发的域名（2026-11-29 实测可用）
HT_HOST_FIXED = ''                        # extend 传 hetun_host 时覆盖
HT_COMMON_KEY = 'ed5fdsgucxumegqa'        # 设备信息 AES-CBC key(=iv)
HT_PUBKEY = ('MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCr8SzZhjYy+rsya1K09t8d2K50pWFoBkgUqMpKOiW+3IEVKd4eTdvg9'
             'RSOjQ82kypL6R9BnsmrS1V8s4PVDwjQbUtYhTPPC9Hz16qY7rpD6m0d2vr09/UpWQ5uOy9PR0QTrsioveZ+DIe9jc3C+zB'
             'Cu/kZSY/R8stwJoiitki3gwIDAQAB')
HT_SAFE_CODE = 'V04XQZNYRWN6T0JODZFIAG5CTZB3PT0='    # mSafeCode（业务参数 AES-ECB key）
HT_DATA_IV = 'OC1A06E197EF10CF3F6058CA7A803B5E'      # sig2/sig3 AES-ECB key
HT_TOKEN = '河豚@'
HT_TTL_OK = 600
HT_TTL_MISS = 120
HT_TTL_RETRY = 120
HT_TIMEOUT = 12
HT_DEBUG = False

_ht_lock = _ht_threading.Lock()
_ht_state = {'host': '', 'dynkey': '', 'ready': False}
_ht_cache = {}
_ht_pool = ThreadPoolExecutor(1)


def _ht_say(*parts):
    if HT_DEBUG:
        print('影探4K·河豚：%s' % ' '.join(str(p) for p in parts))


def _ht_is_video(url):
    return bool(re.search(r'(?i)\.(?:mp4|m3u8|flv|mkv|avi|ts|mov|mpd)(?:\?.*)?$', str(url or '')))


def _ht_varint(value):
    value = int(value)
    out = bytearray()
    while value > 0x7f:
        out.append((value & 0x7f) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _ht_pb_int(field, value):
    return _ht_varint(field << 3) + _ht_varint(value)


def _ht_pb_bytes(field, value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    return _ht_varint((field << 3) | 2) + _ht_varint(len(value)) + value


def _ht_read_varint(data, pos):
    value = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        value |= (b & 0x7f) << shift
        if not b & 0x80:
            return value, pos
        shift += 7
    raise ValueError('bad varint')


def _ht_pb_parse(data):
    fields = {}
    pos = 0
    while pos < len(data):
        key, pos = _ht_read_varint(data, pos)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _ht_read_varint(data, pos)
        elif wire == 1:
            value = data[pos:pos + 8]
            pos += 8
        elif wire == 2:
            size, pos = _ht_read_varint(data, pos)
            value = data[pos:pos + size]
            pos += size
        elif wire == 5:
            value = data[pos:pos + 4]
            pos += 4
        else:
            raise ValueError('wire %s' % wire)
        fields.setdefault(field, []).append(value)
    return fields


def _ht_first(fields, number, default=b''):
    values = fields.get(number)
    return values[0] if values else default


def _ht_text(value):
    if isinstance(value, bytes):
        return value.decode('utf-8', 'ignore')
    return str(value or '')


def _ht_random_str(length):
    chars = '1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
    return ''.join(_ht_random.choice(chars) for _ in range(max(0, length - 1))) + '='


def _ht_aes_ecb_enc(data, key):
    cipher = AES.new(key.encode('utf-8'), AES.MODE_ECB)
    return base64.b64encode(cipher.encrypt(_ht_pad(data.encode('utf-8'), AES.block_size))).decode('utf-8')


def _ht_aes_cbc_hex(data, key):
    key_b = key.encode('utf-8')
    cipher = AES.new(key_b, AES.MODE_CBC, iv=key_b)
    return cipher.encrypt(_ht_pad(data.encode('utf-8'), AES.block_size)).hex()


def _ht_rsa_enc(data, public_key_b64=None):
    der = base64.b64decode(public_key_b64 or HT_PUBKEY)
    key = _ht_RSA.import_key(der)
    return base64.b64encode(_ht_PKCS1.new(key).encrypt(data.encode('utf-8'))).decode('utf-8')


def _ht_device():
    uid = _ht_uuid.uuid4().hex.upper()
    version = '7.0.0.2'
    return {
        'country': 'CN', 'vName': version, 'cpuId': 'MT6893Z%2FCZA', 'young': 0,
        'facturer': 'Xiaomi', 'pkg': 'com.djlxxl.xcydzkj', 'uuid': uid,
        'resolution': '1080x2272', 'mac': '02%3A00%3A00%3A00%3A00%3A00', 'abid': '397',
        'model': 'M2012K11AC', 'plat': 'android', 'udid': uid, 'dpi': '440', 'net': '1',
        'lang': 'zh', 'brand': 'Xiaomi', 'density': '2.75', 'appName': '河豚',
        'cpu': 'arm64-v8a', 'chid': '10000', 'carrier': '%E8%81%94%E9%80%9A',
        '_vOsCode': 30, 'vOs': '11', 'v': 1, 'tenantId': '',
        'vApp': version.replace('.', ''), 'device': 0, 'androidID': uid.lower()[:16],
    }


def _ht_pub_headers():
    ts = int(time.time() * 1000)
    random_str = _ht_random_str(16)
    device = _ht_device()
    device['sig'] = _ht_rsa_enc(str(ts) + random_str + device.get('vApp') or '3019',
                                _ht_state.get('dynkey') or HT_PUBKEY)
    device['random_str'] = random_str
    device['timestamp'] = ts
    sig23 = _ht_aes_ecb_enc(str(ts) + random_str, HT_DATA_IV)
    device['sig2'] = sig23[:8]
    device['sig3'] = sig23[8:]
    params = _ht_aes_cbc_hex(json.dumps(device, ensure_ascii=False, separators=(',', ':')), HT_COMMON_KEY)
    return {
        'User-Agent': 'okhttp/3.12.1', 'Accept': 'application/x-protobuf',
        'Content-Type': 'application/x-protobuf',
        'publicParams': json.dumps({'paramsData': params}, ensure_ascii=False, separators=(',', ':')),
    }


def _ht_secure_body(params):
    ts = int(time.time() * 1000)
    random8 = _ht_random_str(8)
    fake20 = _ht_random_str(20)
    query = '&'.join('%s=%s' % (k, v) for k, v in params.items() if v is not None and str(v) != '')
    encrypted = random8 + _ht_aes_ecb_enc(query + str(ts), HT_SAFE_CODE)
    return b''.join([
        _ht_pb_bytes(1, encrypted[:20]), _ht_pb_bytes(2, encrypted[20:]),
        _ht_pb_bytes(3, fake20), _ht_pb_int(4, ts), _ht_pb_bytes(5, random8),
    ])


def _ht_post(path, body):
    if not _ht_ready():
        raise RuntimeError('河豚接口未就绪')
    rsp = SESSION.post(_ht_state['host'] + path, data=body, headers=_ht_pub_headers(), timeout=HT_TIMEOUT)
    rsp.raise_for_status()
    return rsp.content


def _ht_api_data(raw):
    return _ht_first(_ht_pb_parse(raw), 3, b'')


def _ht_load_dynkey():
    ts = int(time.time() * 1000)
    random_str = _ht_random_str(16)
    sign = _ht_rsa_enc(str(ts) + random_str, HT_PUBKEY)
    body = b''.join([
        _ht_pb_int(1, ts), _ht_pb_bytes(2, sign), _ht_pb_bytes(3, _ht_random_str(16)),
        _ht_pb_bytes(4, random_str), _ht_pb_bytes(5, _ht_random_str(16)),
    ])
    f = _ht_pb_parse(_ht_api_data(_ht_post('/api/v5/find/app/zone', body)))
    dynkey = ''.join(_ht_text(_ht_first(f, n)) for n in (2, 3, 4, 5))
    if dynkey:
        _ht_state['dynkey'] = dynkey
        _ht_say('动态密钥已更新')


def _ht_resolve_host():
    with _ht_lock:
        if _ht_state['ready']:
            return _ht_state['host']
        _ht_state['ready'] = True
    host = HT_HOST_FIXED or ''
    if not host:
        for u in HT_CONFIG_URLS:
            try:
                j = SESSION.get(u, timeout=8).json()
                host = text(j.get('domain')).strip().rstrip('/')
                if host:
                    break
            except Exception as e:
                _ht_say('配置获取失败', u, e)
    if not host:
        host = HT_HOST_DEFAULT
    with _ht_lock:
        _ht_state['host'] = host
    _ht_say('API host:', host)
    return host


def _ht_warm():
    try:
        _ht_resolve_host()
        _ht_load_dynkey()
    except Exception as e:
        _ht_say('预热失败', e)


def _ht_ready():
    """惰性初始化：保证 host 就绪（预热线程没跑完时同步补齐）。动态密钥尽力加载。"""
    if not _ht_state['host']:
        _ht_resolve_host()
    if not _ht_state['dynkey']:
        try:
            _ht_load_dynkey()
        except Exception as e:
            _ht_say('动态密钥加载失败', e)
    return bool(_ht_state['host'])


def _ht_search(name):
    raw = _ht_post('/api/proto/v5/drama/search',
                   _ht_secure_body({'searchKeys': name, 'page': '1', 'pagesize': '21'}))
    page = _ht_pb_parse(_ht_api_data(raw))
    out = []
    for item in page.get(1, []):
        if not isinstance(item, bytes):
            continue
        f = _ht_pb_parse(item)
        out.append({'id': str(_ht_first(f, 3, 0)), 'name': _ht_text(_ht_first(f, 5)),
                    'year': str(_ht_first(f, 14, ''))})
    return out


def _ht_detail_eps(mid):
    """返回 [(线路显示名, [集数标识...])]，只保留蓝光4K开头的线路。"""
    raw = _ht_post('/api/proto/v5/drama/getDetail', _ht_secure_body({'id': str(mid)}))
    f = _ht_pb_parse(_ht_api_data(raw))
    groups = {}
    for item in f.get(29, []):
        vf = _ht_pb_parse(item)
        title = _ht_text(_ht_first(vf, 2)) or '播放'
        path = _ht_text(_ht_first(vf, 4))
        source = _ht_text(_ht_first(vf, 9))
        quality = _ht_text(_ht_first(vf, 10)) or source or '未知'
        line_name = '%s (%s)' % (quality, source) if source and quality != source else quality
        if not path:
            continue
        if _ht_is_video(path):
            token = path
        else:
            token = base64.b64encode(json.dumps(
                {'vodPlayFrom': source, 'playUrl': path},
                ensure_ascii=False, separators=(',', ':')).encode('utf-8')).decode('ascii')
        groups.setdefault(line_name, []).append('%s$%s' % (title, token))
    picked = []
    for name in sorted(groups):
        if not name.strip().lower().startswith('蓝光4k'):
            continue
        label = '蓝光4K' if len(picked) == 0 else '蓝光4K·%d' % (len(picked) + 1)
        picked.append((label, groups[name]))
    return picked


def _htsz_tier(query, cand):
    """在 _gl_tier 基础上多剥一个'剧场'（河豚把'剧场版'叫成'剧场'，如 斗破苍穹剧场双帝之战）。"""
    q, c = _gl_core(query), _gl_core(cand)
    for w in ('剧场',):
        q = q.replace(w, '')
        c = c.replace(w, '')
    if not q or not c:
        return 9
    if q == c:
        return 0
    if q in c or c in q:
        return 1 if min(len(q), len(c)) >= max(len(q), len(c)) * 0.5 else 9
    return 9


def _htsz_queries(name):
    """搜索查询变体：全名搜不到时（对方片库叫法不同，如'剧场版'差异）用去噪音词的核心名。"""
    qs, seen = [], set()

    def add(q):
        q = text(q).strip()
        if q and q not in seen:
            seen.add(q)
            qs.append(q)

    add(name)
    try:
        add(_gl_core(name))
    except Exception:
        pass
    return qs


def _ht_lookup(name, year):
    cards = []
    for q in _htsz_queries(name):
        try:
            cards = _ht_search(q)
        except Exception as e:
            _ht_say('搜索出错', e)
            return 'retry', None
        if cards:
            break
    if not cards:
        _ht_say('「%s」搜索无结果' % name)
        return 'retry', None
    yq = _gl_year_of(year)
    cands = []
    for i, card in enumerate(cards[:30]):
        cname = text(card.get('name'))
        cid = text(card.get('id'))
        if not cname or not cid:
            continue
        tier = _htsz_tier(name, cname)
        if tier > 1:
            continue
        yc = _gl_year_of(card.get('year'))
        if yq and yc and yq != yc:
            continue
        if tier == 1 and not (yq and yc):
            continue
        cands.append((tier, i, cid))
    cands.sort()
    _ht_say('「%s」候选 %d' % (name, len(cands)))
    if not cands:
        return 'miss', None
    got = None
    for tier, i, mid in cands[:4]:
        try:
            lines = _ht_detail_eps(mid)
        except Exception:
            got = 'retry'
            continue
        if lines:
            _ht_say('「%s」命中 %s' % (name, '/'.join(l[0] for l in lines)))
            return 'ok', lines
        got = 'retry'
    _ht_say('「%s」无蓝光4K线路 %s' % (name, got or ''))
    return got or 'miss', None


def _ht_build(name, year):
    key = norm_key(name) + '|' + _gl_year_of(year)
    state, got = _ht_lookup(name, year)
    ttl = {'ok': HT_TTL_OK, 'miss': HT_TTL_MISS}.get(state, HT_TTL_RETRY)
    with _ht_lock:
        _ht_cache[key] = (got, time.time() + ttl)
        while len(_ht_cache) > _GL_MAX_CACHE:
            _ht_cache.pop(next(iter(_ht_cache)))
    return got


def _ht_attach(vod):
    name = text(vod.get('vod_name'))
    if not name:
        return
    old_from = str(vod.get('vod_play_from') or '')
    if HT_TOKEN in old_from:
        return
    year = vod.get('vod_year')
    key = norm_key(name) + '|' + _gl_year_of(year)
    with _ht_lock:
        item = _ht_cache.get(key)
        if item and item[1] <= time.time():
            _ht_cache.pop(key, None)
            item = None
    got = item[0] if item else _ht_build(name, year)
    if not got:
        return
    old_from_s = str(vod.get('vod_play_from') or '')
    old_url_s = str(vod.get('vod_play_url') or '')
    pairs = []
    if old_from_s and old_url_s:
        pairs = list(zip(old_from_s.split('$$$'), old_url_s.split('$$$')))
    added = 0
    for label, eps in got:
        play = '#'.join(e if '$' in e and e.split('$', 1)[1].startswith(HT_TOKEN)
                        else '%s$%s%s' % (e.split('$', 1)[0], HT_TOKEN, e.split('$', 1)[1])
                        if '$' in e else e for e in eps)
        if not play:
            continue
        pairs.append((label, play))
        added += 1
    if not added:
        return
    vod['vod_play_from'] = '$$$'.join(p[0] for p in pairs)
    vod['vod_play_url'] = '$$$'.join(p[1] for p in pairs)


def _ht_play(token):
    """河豚集数标识 → (播放地址, 播放头)。token 为 b64 json 或明文直链。"""
    if token.startswith('http') and _ht_is_video(token):
        return token, {}
    params = json.loads(base64.b64decode(token).decode('utf-8'))
    raw = _ht_post('/api/proto/v5/videoUsableUrl', _ht_secure_body(params))
    f = _ht_pb_parse(_ht_api_data(raw))
    headers = {}
    for entry in f.get(6, []):
        ef = _ht_pb_parse(entry)
        k, v = _ht_text(_ht_first(ef, 1)), _ht_text(_ht_first(ef, 2))
        if k:
            headers[k] = v
    return _ht_text(_ht_first(f, 1)), headers


# ====================================================================================================
# 【追加块 · 山楂 5 条 4K 线路】（2026-11-29，从 山楂.py 移植，MiNO 协议）
#   线路：蓝光4K【推荐】/ 小腾4K / 小芒4K / 小哔4K / 4K
#   协议：ECDH(secp256r1) 握手 + HKDF 派生密钥 + HMAC-SHA256 签名 + AES-256-GCM 响应解密
#         （纯 Python 实现，不依赖 pycryptodome）
#   详情页：按片名(+年份核对)在山楂找同一部片，命中 5 条白名单线路就挂到该片
#   播放  ：山楂@ 开头的集数标识 → /api/v1/vod/ticket 取票 → parse_api 换直链
#   域名  ：内置 43.248.128.122:578，变了可用 init(extend) 传 {"shanzha_host": "..."} 覆盖
# ====================================================================================================
import hashlib as _sz_hashlib
import hmac as _sz_hmac
import secrets as _sz_secrets
import struct as _sz_struct
import threading as _sz_threading
from urllib.parse import quote as _sz_quote

SZ_HOST_DEFAULT = 'http://43.248.128.122:578'
SZ_HOST_FIXED = ''
SZ_UA = 'okhttp/4.12.0'
SZ_APP_VERSION = '1.0.13'
SZ_VERSION_CODE = '13'
SZ_DEVICE_RISK = '5'
SZ_VERIFY_SIGN = '9D3F7BAD0E160DD63437A1D3267AE87C426700E376D505809E1055BBA42C15E9'
SZ_TOKEN = '山楂@'
SZ_LINES = ('蓝光4k【推荐】', '小腾4k', '小芒4k', '小哔4k', '4k')   # 白名单（小写匹配）
SZ_TTL_OK = 600
SZ_TTL_MISS = 180
SZ_TTL_RETRY = 150
SZ_TIMEOUT = 15
SZ_DEBUG = False

_sz_lock = _sz_threading.Lock()
_sz_state = {'dev': '', 'sid': '', 'sk': b'', 'bk': b'', 'sched': None, 'exp': 0.0}
_sz_search_cache = {}
_sz_play_cache = {}
_sz_cache = {}
_sz_pool = ThreadPoolExecutor(1)

# ---------------- P-256 椭圆曲线（纯 Python） ----------------
_SZ_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_SZ_A = _SZ_P - 3
_SZ_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_SZ_GX = 0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296
_SZ_GY = 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5


def _sz_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _SZ_P == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 + _SZ_A) * pow(2 * y1, _SZ_P - 2, _SZ_P) % _SZ_P
    else:
        lam = (y2 - y1) * pow(x2 - x1, _SZ_P - 2, _SZ_P) % _SZ_P
    x3 = (lam * lam - x1 - x2) % _SZ_P
    return x3, (lam * (x1 - x3) - y1) % _SZ_P


def _sz_mul(k, pt):
    r = None
    while k:
        if k & 1:
            r = _sz_add(r, pt)
        pt = _sz_add(pt, pt)
        k >>= 1
    return r


def _sz_ec_keypair():
    d = _sz_secrets.randbelow(_SZ_N - 1) + 1
    x, y = _sz_mul(d, (_SZ_GX, _SZ_GY))
    return d, b'\x04' + x.to_bytes(32, 'big') + y.to_bytes(32, 'big')


def _sz_ecdh(d, peer):
    x = int.from_bytes(peer[1:33], 'big')
    y = int.from_bytes(peer[33:65], 'big')
    sx, _ = _sz_mul(d, (x, y))
    return sx.to_bytes(32, 'big')


def _sz_hkdf(ikm, salt, info, n=32):
    prk = _sz_hmac.new(salt, ikm, _sz_hashlib.sha256).digest()
    out, t, i = b'', b'', 1
    while len(out) < n:
        t = _sz_hmac.new(prk, t + info + bytes([i]), _sz_hashlib.sha256).digest()
        out += t
        i += 1
    return out[:n]


# ---------------- AES-256 + GCM（纯 Python） ----------------
def _sz_xt(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _sz_gmul(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        b >>= 1
        a = _sz_xt(a)
    return r


def _sz_gen_sbox():
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x ^= _sz_xt(x)
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    sbox = [0x63] * 256
    for i in range(1, 256):
        inv = exp[255 - log[i]]
        s = inv
        for sh in range(1, 5):
            s ^= ((inv << sh) | (inv >> (8 - sh))) & 0xFF
        sbox[i] = s ^ 0x63
    return sbox


_SZ_SBOX = _sz_gen_sbox()
_SZ_M2 = [_sz_gmul(i, 2) for i in range(256)]
_SZ_M3 = [_sz_gmul(i, 3) for i in range(256)]
_SZ_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB]


def _sz_aes_expand(key):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = [_SZ_SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= _SZ_RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = [_SZ_SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return w, nr


def _sz_aes_block(sched, block):
    w, nr = sched
    st = list(block)
    for i in range(16):
        st[i] ^= w[i >> 2][i & 3]
    for rnd in range(1, nr + 1):
        for i in range(16):
            st[i] = _SZ_SBOX[st[i]]
        t = list(st)
        for r in range(1, 4):
            for c in range(4):
                st[4 * c + r] = t[4 * ((c + r) % 4) + r]
        if rnd != nr:
            for c in range(4):
                b = 4 * c
                a0, a1, a2, a3 = st[b], st[b + 1], st[b + 2], st[b + 3]
                st[b] = _SZ_M2[a0] ^ _SZ_M3[a1] ^ a2 ^ a3
                st[b + 1] = a0 ^ _SZ_M2[a1] ^ _SZ_M3[a2] ^ a3
                st[b + 2] = a0 ^ a1 ^ _SZ_M2[a2] ^ _SZ_M3[a3]
                st[b + 3] = _SZ_M3[a0] ^ a1 ^ a2 ^ _SZ_M2[a3]
        rk = 4 * rnd
        for i in range(16):
            st[i] ^= w[rk + (i >> 2)][i & 3]
    return bytes(st)


_SZ_R128 = 0xE1000000000000000000000000000000


def _sz_gcm_reduce(v, n):
    for _ in range(n):
        v = (v >> 1) ^ _SZ_R128 if v & 1 else v >> 1
    return v


def _sz_ghash(h, data):
    m = [0] * 16
    for j in range(1, 16):
        v = 0
        for k in range(4):
            if (j >> k) & 1:
                v ^= _sz_gcm_reduce(h, 3 - k)
        m[j] = v
    f = [_sz_gcm_reduce(j, 4) for j in range(16)]
    y = 0
    for i in range(0, len(data), 16):
        y ^= int.from_bytes(data[i:i + 16], 'big')
        acc = 0
        for n in range(31, -1, -1):
            acc = m[(y >> (124 - 4 * n)) & 0xF] ^ (acc >> 4) ^ f[acc & 0xF]
        y = acc
    return y


def _sz_aes_gcm_decrypt(sched, iv, blob):
    """blob = 密文 || 16 字节 tag，返回明文；tag 不匹配返回 None"""
    h = int.from_bytes(_sz_aes_block(sched, b'\x00' * 16), 'big')
    c, tag = blob[:-16], blob[-16:]
    j0 = iv + b'\x00\x00\x00\x01'
    ctr = int.from_bytes(j0, 'big')
    out = bytearray()
    for i in range(0, len(c), 16):
        ctr = (ctr & ~0xFFFFFFFF) | ((ctr + 1) & 0xFFFFFFFF)
        ks = _sz_aes_block(sched, ctr.to_bytes(16, 'big'))
        out += bytes(a ^ b for a, b in zip(c[i:i + 16], ks))
    pad = c + b'\x00' * ((16 - len(c) % 16) % 16)
    s = _sz_ghash(h, pad + _sz_struct.pack('>QQ', 0, len(c) * 8))
    calc = int.from_bytes(_sz_aes_block(sched, j0), 'big') ^ s
    if calc != int.from_bytes(tag, 'big'):
        return None
    return bytes(out)


# ---------------- 会话与签名请求 ----------------
def _sz_say(*parts):
    if SZ_DEBUG:
        print('影探4K·山楂：%s' % ' '.join(str(p) for p in parts))


def _sz_ensure():
    if _sz_state['sid'] and time.time() < _sz_state['exp']:
        return True
    with _sz_lock:
        if _sz_state['sid'] and time.time() < _sz_state['exp']:
            return True
        if not _sz_state['dev']:
            _sz_state['dev'] = _sz_secrets.token_hex(16)
        host = SZ_HOST_FIXED or SZ_HOST_DEFAULT
        d, pub = _sz_ec_keypair()
        body = json.dumps({
            'platform': 'android', 'version': SZ_APP_VERSION, 'device_id': _sz_state['dev'],
            'client_pub': base64.b64encode(pub).decode('ascii'),
            'device_brand': 'Xiaomi', 'device_manufacturer': 'Xiaomi', 'device_model': 'MI 8',
            'sig_src': 'java', 'so_version': 13,
        }, separators=(',', ':')).encode('utf-8')
        rsp = SESSION.post(host + '/api/v1/security/init', data=body,
                           headers={'User-Agent': SZ_UA, 'Content-Type': 'application/json'},
                           timeout=SZ_TIMEOUT)
        j = json.loads(rsp.content.decode('utf-8', 'ignore'))
        data = j.get('data') or {}
        sid = data.get('session_id') or ''
        pub_s = data.get('server_pub') or ''
        if not sid or not pub_s:
            return False
        peer = base64.b64decode(pub_s)
        if len(peer) != 65 or peer[0] != 4:
            return False
        secret = _sz_ecdh(d, peer)
        _sz_state['sid'] = sid
        _sz_state['sk'] = _sz_hkdf(secret, sid.encode(), b'bwv/apisec/ecdh-signkey/v1')
        _sz_state['bk'] = _sz_hkdf(secret, sid.encode(), b'bwv/apisec/ecdh-bodykey/v1')
        _sz_state['sched'] = _sz_aes_expand(_sz_state['bk'])
        ttl = int(data.get('expires_in') or 600)
        _sz_state['exp'] = time.time() + max(60, ttl - 60)
        _sz_say('握手成功 sid=%s...' % sid[:8])
        return True


def _sz_api(path, query='', method='GET', body=''):
    for attempt in (0, 1):
        if not (_sz_state['sid'] and time.time() < _sz_state['exp']):
            try:
                ok = _sz_ensure()
            except Exception:
                ok = False
            if not ok:
                return {}
        ts = str(int(time.time()))
        nonce = _sz_secrets.token_hex(16)
        raw = (body or '').encode('utf-8')
        bhash = _sz_hashlib.sha256(raw).hexdigest()
        q = ''
        if query:
            parts = [p for p in query.split('&') if p]
            parts.sort(key=lambda s: s.split('=')[0])
            q = '&'.join(parts)
        src = '\n'.join([method.upper(), path, q, bhash, ts, nonce,
                         _sz_state['dev'], _sz_state['sid'], SZ_APP_VERSION])
        sign = _sz_hmac.new(_sz_state['sk'], src.encode('utf-8'), _sz_hashlib.sha256).hexdigest()
        headers = {
            'User-Agent': SZ_UA, 'X-Session-Id': _sz_state['sid'], 'X-Device-Id': _sz_state['dev'],
            'X-Version-Code': SZ_VERSION_CODE, 'X-Device-Risk': SZ_DEVICE_RISK,
            'app-os': 'android', 'app-api-verify-sign': SZ_VERIFY_SIGN,
            'X-App-Version': SZ_APP_VERSION, 'X-Timestamp': ts, 'X-Nonce': nonce,
            'X-Sign': sign, 'X-Body-Sha256': bhash,
        }
        if raw:
            headers['Content-Type'] = 'application/json; charset=utf-8'
        host = SZ_HOST_FIXED or SZ_HOST_DEFAULT
        url = host + path + (('?' + q) if q else '')
        try:
            txt = SESSION.request(method, url, data=raw if raw else None,
                                  headers=headers, timeout=SZ_TIMEOUT).content.decode('utf-8', 'ignore')
            last = json.loads(txt)
            if not isinstance(last, dict):
                last = {}
        except Exception:
            if attempt == 0:
                _sz_state['exp'] = 0.0
                continue
            return last or {}
        code = last.get('code')
        msg = str(last.get('msg') or '')
        if attempt == 0 and ('频繁' in msg or 'rate' in msg.lower()):
            time.sleep(1.5)
            continue
        if code in (4600, 4601, 401) and attempt == 0:
            _sz_state['exp'] = 0.0
            continue
        if code == 4805 and attempt == 0:
            _sz_state['dev'] = _sz_secrets.token_hex(16)
            _sz_state['exp'] = 0.0
            continue
        data = last.get('data')
        if isinstance(data, dict) and data.get('enc') == 1 and data.get('payload'):
            try:
                blob = base64.b64decode(data['payload'])
                plain = _sz_aes_gcm_decrypt(_sz_state['sched'], blob[:12], blob[12:])
                if plain:
                    last['data'] = json.loads(plain.decode('utf-8', 'ignore'))
            except Exception:
                pass
        return last
    return {}


def _sz_warm():
    try:
        _sz_ensure()
    except Exception as e:
        _sz_say('预热失败', e)


def _sz_search(name):
    """搜索（限流严格：缓存 300s，重排让片名命中的排前）。"""
    ent = _sz_search_cache.get(name)
    if ent and time.time() - ent[0] < 300:
        return ent[1]
    j = _sz_api('/api/v1/search', 'page=1&page_size=20&wd=%s' % _sz_quote(name, safe=''))
    hits = list(((j.get('data') or {}).get('hits')) or [])
    low = name.lower()
    hits.sort(key=lambda h: 0 if isinstance(h, dict) and low in str(h.get('vod_name') or '').lower() else 1)
    hits = [h for h in hits if isinstance(h, dict)]
    _sz_search_cache[name] = (time.time(), hits)
    while len(_sz_search_cache) > 100:
        _sz_search_cache.pop(next(iter(_sz_search_cache)))
    return hits


def _sz_detail_lines(mid):
    """返回 [(线路名, [集数标识...])]，只保留 5 条白名单线路。集数标识 = code|tk:xxx"""
    j = _sz_api('/api/v1/video/detail', 'id=' + _sz_quote(str(mid), safe=''))
    info = ((j.get('data') or {}).get('vod_info')) or {}
    out = []
    for line in info.get('vod_url_with_player') or []:
        code = (line.get('code') or '').strip()
        name = (line.get('name') or '').strip() or code
        if name.strip().lower() not in SZ_LINES:
            continue
        raw = (line.get('url') or '').strip()
        if not raw:
            continue
        eps, seen = [], set()
        for seg in raw.split('#'):
            seg = seg.strip()
            if not seg or '$' not in seg:
                continue
            ep, token = seg.split('$', 1)
            ep, token = ep.strip().replace('$', ' '), token.strip()
            if not ep or not token or token in seen:
                continue
            seen.add(token)
            eps.append('%s$%s|%s' % (ep, code, token))
        if eps:
            out.append((name.replace('$', ' ').replace('#', ' '), eps))
    return out


def _sz_lookup(name, year):
    cards = []
    for q in _htsz_queries(name):
        try:
            cards = _sz_search(q)
        except Exception as e:
            _sz_say('搜索出错', e)
            return 'retry', None
        if cards:
            break
    if not cards:
        _sz_say('「%s」搜索无结果' % name)
        return 'retry', None
    yq = _gl_year_of(year)
    cands = []
    for i, card in enumerate(cards[:30]):
        cname = text(card.get('vod_name'))
        cid = text(card.get('vod_id'))
        if not cname or not cid:
            continue
        tier = _htsz_tier(name, cname)
        if tier > 1:
            continue
        yc = _gl_year_of(card.get('vod_year'))
        if yq and yc and yq != yc:
            continue
        if tier == 1 and not (yq and yc):
            continue
        cands.append((tier, i, cid))
    cands.sort()
    _sz_say('「%s」候选 %d' % (name, len(cands)))
    if not cands:
        return 'miss', None
    got = None
    for tier, i, mid in cands[:4]:
        try:
            lines = _sz_detail_lines(mid)
        except Exception:
            got = 'retry'
            continue
        if lines:
            _sz_say('「%s」命中 %s' % (name, '/'.join(l[0] for l in lines)))
            return 'ok', lines
        got = 'retry'
    _sz_say('「%s」无白名单线路 %s' % (name, got or ''))
    return got or 'miss', None


def _sz_build(name, year):
    key = norm_key(name) + '|' + _gl_year_of(year)
    state, got = _sz_lookup(name, year)
    ttl = {'ok': SZ_TTL_OK, 'miss': SZ_TTL_MISS}.get(state, SZ_TTL_RETRY)
    with _sz_lock:
        _sz_cache[key] = (got, time.time() + ttl)
        while len(_sz_cache) > _GL_MAX_CACHE:
            _sz_cache.pop(next(iter(_sz_cache)))
    return got


def _sz_attach(vod):
    name = text(vod.get('vod_name'))
    if not name:
        return
    old_from = str(vod.get('vod_play_from') or '')
    if SZ_TOKEN in old_from:
        return
    year = vod.get('vod_year')
    key = norm_key(name) + '|' + _gl_year_of(year)
    with _sz_lock:
        item = _sz_cache.get(key)
        if item and item[1] <= time.time():
            _sz_cache.pop(key, None)
            item = None
    got = item[0] if item else _sz_build(name, year)
    if not got:
        return
    old_from_s = str(vod.get('vod_play_from') or '')
    old_url_s = str(vod.get('vod_play_url') or '')
    pairs = []
    if old_from_s and old_url_s:
        pairs = list(zip(old_from_s.split('$$$'), old_url_s.split('$$$')))
    added = 0
    for label, eps in got:
        play = '#'.join('%s$%s%s' % (e.split('$', 1)[0], SZ_TOKEN, e.split('$', 1)[1])
                        if '$' in e else e for e in eps)
        if not play:
            continue
        pairs.append((label, play))
        added += 1
    if not added:
        return
    vod['vod_play_from'] = '$$$'.join(p[0] for p in pairs)
    vod['vod_play_url'] = '$$$'.join(p[1] for p in pairs)


def _sz_b64json(s):
    raw = (s or '').replace('-', '+').replace('_', '/')
    raw += '=' * ((4 - len(raw) % 4) % 4)
    try:
        return json.loads(base64.b64decode(raw).decode('utf-8', 'ignore'))
    except Exception:
        return {}


def _sz_resolve(ticket):
    """ticket → (真实地址, 解析接口兜底地址)"""
    data = (_sz_b64json(ticket.split('.')[0]) or {}).get('data') or {}
    url = (data.get('url') or '').strip()
    api = (data.get('parse_api') or '').strip()
    api = api.replace('\\u00026', '&').replace('\u0002', '').replace('\\u0002', '')
    if not url:
        return '', ''
    cands = []
    if api:
        if api.startswith('/'):
            api = (SZ_HOST_FIXED or SZ_HOST_DEFAULT) + api
        if '{md5}' in api:
            cands.append(api.replace('{md5}', _sz_hashlib.md5(url.encode('utf-8')).hexdigest()))
            cands.append(api.replace('{md5}', _sz_quote(url, safe='')))
        else:
            cands.append(api + _sz_quote(url, safe=''))
    for target in cands:
        for _ in range(2):
            try:
                txt = SESSION.get(target, headers={'User-Agent': SZ_UA,
                                                   'Referer': 'https://www.google.com/'},
                                  timeout=10).content.decode('utf-8', 'ignore').strip()
            except Exception:
                continue
            if not txt:
                continue
            if txt.startswith('{'):
                try:
                    obj = json.loads(txt)
                    real = obj.get('url') or (obj.get('data') or {}).get('url') or ''
                    if isinstance(real, dict):
                        real = real.get('url') or ''
                    real = str(real).strip()
                    if real.startswith('http'):
                        return real, target
                except Exception:
                    pass
            elif txt.startswith('http'):
                return txt.split('\n')[0].strip(), target
    return '', cands[0] if cands else ''


def _sz_play(token):
    """山楂集数标识(tk:xxx) → {'parse','url','header'}"""
    ent = _sz_play_cache.get(token)
    if ent and time.time() - ent[0] < 600 and str(ent[1]).startswith('http'):
        return {'parse': 0, 'url': ent[1], 'header': {'User-Agent': SZ_UA}}
    try:
        body = json.dumps({'token': token}, separators=(',', ':'))
        j = _sz_api('/api/v1/vod/ticket', '', 'POST', body)
        ticket = str(((j.get('data') or {}).get('ticket')) or '') if str(j.get('code')) == '1' else ''
    except Exception as e:
        _sz_say('取票出错', e)
        ticket = ''
    if ticket:
        real, fallback = _sz_resolve(ticket)
        if real.startswith('http'):
            _sz_play_cache[token] = (time.time(), real)
            while len(_sz_play_cache) > 200:
                _sz_play_cache.pop(next(iter(_sz_play_cache)))
            return {'parse': 0, 'url': real, 'header': {'User-Agent': SZ_UA}}
        if fallback.startswith('http'):
            return {'parse': 1, 'url': fallback, 'header': {'User-Agent': SZ_UA}}
    return {'parse': 0, 'url': '', 'msg': '山楂4K线路取流失败，请切换其他线路播放'}


# ====================================================================================================
# 【最外层 Spider】：河豚 + 山楂挂载与播放路由
# ====================================================================================================
def _htsz_extra_cfg(extend):
    try:
        if isinstance(extend, dict):
            return extend
        s = text(extend).strip()
        if s.startswith('{'):
            return object_of(s) or {}
    except Exception:
        pass
    return {}


# ====================================================================================================
# 【追加块 · 多多 ZJ4K 线路】（2026-11-29，从 duoduo.py(多多影视) 移植）
#   线路：ZJ4K（多多影视 https://323433ssdfd.top 的自建线路 zijianm3u8，官方显示名 ZJ4K）
#   协议：
#     1) JSON 接口必须带两个固定签名头：X-Client / web-sign
#     2) 播放地址加密：POST /api.php/web/decode/url 为 protobuf 接口
#        请求字段: 1=token 2=线路from 3=毫秒时间戳 4=nonce(32位hex) 5=sign 6='com.web.player' 7=1
#        签名算法（逆向自官方 wasm）:
#          sign = SHA256("finger={finger}&id=com.web.player&nonce={nonce}"
#                        "&sk={sk}&time={毫秒}&v=1").hexdigest().upper()
#        响应字段: 1=code(1成功) 2=msg 3=解码后的直链
#     3) token 形如 zijian_xxx（base64url，不含 @|$，可直接嵌入播放串）
#   详情页：按片名(+年份核对)在多多搜索同一部片，命中后取 zijianm3u8 集数挂到该片
#   播放  ：多多@ 开头的集数标识 → decode/url 解出真实直链
#   域名/密钥：域名变了可用 init(extend) 传 {"duoduo_host": "..."} 覆盖；
#              密钥变了改下面 DD_X_CLIENT / DD_WEB_SIGN / DD_SK / DD_FINGER 四个常量
# ====================================================================================================
import hashlib as _dd_hashlib
import secrets as _dd_secrets
import threading as _dd_threading
import urllib.parse as _dd_up

DD_HOST_DEFAULT = 'https://323433ssdfd.top'
DD_HOST = ''          # init(extend) 传 {"duoduo_host": "..."} 可覆盖
DD_X_CLIENT = '8f3d2a1c7b6e5d4c9a0b1f2e3d4c5b6a'
DD_WEB_SIGN = 'ddtvf65f3a83d6d9ad6f'
DD_SK = 'WEB-50a8e9c84a1dc05669a692ded99a2dac46527229e607a7be15db88dbc59059d1'
DD_FINGER = 'WF-2c064bc5b3400788f31b848849bc3a60f835423ba2dfe69d7ea93974c216e4f2'
DD_APP_ID = 'com.web.player'
DD_UA = ('Mozilla/5.0 (Linux; Android 11) AppleWebKit/537.36 '
         '(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36')
DD_TOKEN = '多多@'
DD_LINE_NAME = 'ZJ4K'          # 线路显示名（要与 LINE_ORDER 表一致才能排序）
DD_PLAY_FROM = 'zijianm3u8'    # 多多站内线路标识
DD_TTL_OK = 3600.0             # 命中缓存 1 小时
DD_TTL_MISS = 600.0            # 未命中缓存 10 分钟
DD_TTL_RETRY = 120.0           # 网络失败 2 分钟后重试

_dd_sess = requests.Session()
_dd_sess.headers.update({
    'X-Client': DD_X_CLIENT,
    'web-sign': DD_WEB_SIGN,
    'User-Agent': DD_UA,
    'Accept': 'application/json',
})
_dd_cache = {}
_dd_lock = _dd_threading.Lock()


def _dd_say(tag, *rest):
    try:
        print('[多多]', tag, ' '.join(str(x) for x in rest)[:160])
    except Exception:
        pass


def _dd_base():
    return (DD_HOST or DD_HOST_DEFAULT).rstrip('/')


def _dd_get(path, params=None, timeout=12):
    """多多 JSON 接口 GET（失败换 http/https 通道重试一轮）"""
    qs = ''
    if params:
        qs = '?' + '&'.join(
            '%s=%s' % (k, _dd_up.quote(str(v)))
            for k, v in params.items() if v is not None)
    url = _dd_base() + path + qs
    for attempt in (0, 1):
        try:
            j = _dd_sess.get(url, timeout=timeout).json()
            if isinstance(j, dict):
                return j
        except Exception:
            pass
        if attempt == 0:
            url = (url.replace('https://', 'http://', 1)
                  if url.startswith('https://')
                  else url.replace('http://', 'https://', 1))
    return {}


# ---------- protobuf 编解码 ----------

def _dd_pb_str(num, val):
    b = val.encode('utf-8') if isinstance(val, str) else val
    out = bytearray([(num << 3) | 2])
    n = len(b)
    while True:
        x = n & 0x7f
        n >>= 7
        out.append(x | 0x80 if n else x)
        if not n:
            break
    out += b
    return bytes(out)


def _dd_pb_varint(num, v):
    out = bytearray([num << 3])
    while True:
        x = v & 0x7f
        v >>= 7
        out.append(x | 0x80 if v else x)
        if not v:
            break
    return bytes(out)


def _dd_pb_parse(buf):
    """通用 protobuf 解析：{字段号: ('varint', v) 或 ('bytes', bytes)}"""
    res = {}
    i, ln = 0, len(buf)
    while i < ln:
        tag = buf[i]
        i += 1
        f, wt = tag >> 3, tag & 7
        if wt == 0:
            v, sh = 0, 0
            while i < ln:
                b = buf[i]
                i += 1
                v |= (b & 0x7f) << sh
                sh += 7
                if not b & 0x80:
                    break
            res[f] = ('varint', v)
        elif wt == 2:
            l, sh = 0, 0
            while i < ln:
                b = buf[i]
                i += 1
                l |= (b & 0x7f) << sh
                sh += 7
                if not b & 0x80:
                    break
            res[f] = ('bytes', buf[i:i + l])
            i += l
        else:
            break
    return res


def _dd_decode(token, play_from=DD_PLAY_FROM, retry=2):
    """多多 decode/url：集数 token → 真实直链。返回 (code, url, msg)"""
    if not token:
        return 0, None, 'empty token'
    last = ''
    for _ in range(max(1, retry)):
        ts = str(int(time.time() * 1000))
        nonce = _dd_secrets.token_hex(16)
        s = ('finger=%s&id=%s&nonce=%s&sk=%s&time=%s&v=1'
             % (DD_FINGER, DD_APP_ID, nonce, DD_SK, ts))
        sign = _dd_hashlib.sha256(s.encode('utf-8')).hexdigest().upper()
        req = (_dd_pb_str(1, token) + _dd_pb_str(2, play_from)
               + _dd_pb_varint(3, int(ts)) + _dd_pb_str(4, nonce)
               + _dd_pb_str(5, sign) + _dd_pb_str(6, DD_APP_ID)
               + _dd_pb_varint(7, 1))
        try:
            r = _dd_sess.post(
                _dd_base() + '/api.php/web/decode/url', data=req,
                headers={'Content-Type': 'application/x-protobuf',
                         'Accept': 'application/x-protobuf'},
                timeout=12)
            f = _dd_pb_parse(r.content)
            code = f.get(1, ('varint', 0))[1]
            data = f.get(3)
            msg = f.get(2, ('bytes', b''))[1].decode('utf-8', 'ignore')
            if code == 1 and data:
                url = data[1].decode('utf-8', 'ignore')
                if url.startswith('http'):
                    return 1, url, msg
            last = msg or ('code=%s' % code)
        except Exception as e:
            last = str(e)[:60]
        time.sleep(0.3)
    return 0, None, last


# ---------- 业务：搜索 / 详情 / 挂载 ----------

def _dd_search(q):
    j = _dd_get('/api.php/web/search/index', {'wd': q, 'page': 1, 'limit': 15})
    return j.get('data') or []


def _dd_detail_line(vid):
    """多多详情 → zijianm3u8(ZJ4K) 线路集数，形如 ['第1集$token', ...]"""
    j = _dd_get('/api.php/web/vod/get_detail', {'vod_id': vid})
    data = j.get('data') or []
    if not data:
        return []
    it = data[0]
    froms = [x.strip() for x in str(it.get('vod_play_from') or '').split('$$$')]
    urls = [x.strip() for x in str(it.get('vod_play_url') or '').split('$$$')]
    for pf, pu in zip(froms, urls):
        if pf != DD_PLAY_FROM:
            continue
        eps = []
        for seg in pu.split('#'):
            if '$' not in seg:
                continue
            nm, tok = seg.split('$', 1)
            nm, tok = nm.strip(), tok.strip()
            if not nm or not tok:
                continue
            eps.append('%s$%s' % (nm, tok))
        if eps:
            return eps
    return []


def _dd_lookup(name, year):
    """按片名(+年份)在多多找同一部片的 ZJ4K 集数。返回 (state, [(线路名, eps)])"""
    cards = []
    for q in _htsz_queries(name):
        try:
            cards = _dd_search(q)
        except Exception as e:
            _dd_say('搜索出错', e)
            return 'retry', None
        if cards:
            break
    if not cards:
        _dd_say('「%s」搜索无结果' % name)
        return 'retry', None
    yq = _gl_year_of(year)
    cands = []
    for i, card in enumerate(cards[:30]):
        cname = text(card.get('vod_name'))
        cid = text(card.get('vod_id'))
        if not cname or not cid:
            continue
        tier = _htsz_tier(name, cname)
        if tier > 1:
            continue
        yc = _gl_year_of(card.get('vod_year'))
        if yq and yc and yq != yc:
            continue
        if tier == 1 and not (yq and yc):
            continue
        cands.append((tier, i, cid))
    cands.sort()
    _dd_say('「%s」候选 %d' % (name, len(cands)))
    if not cands:
        return 'miss', None
    got = None
    for tier, i, vid in cands[:4]:
        try:
            eps = _dd_detail_line(vid)
        except Exception:
            got = 'retry'
            continue
        if eps:
            _dd_say('「%s」命中 ZJ4K %d集' % (name, len(eps)))
            return 'ok', [(DD_LINE_NAME, eps)]
        got = 'retry'
    _dd_say('「%s」无 ZJ4K 线路 %s' % (name, got or ''))
    return got or 'miss', None


def _dd_build(name, year):
    key = norm_key(name) + '|' + _gl_year_of(year)
    state, got = _dd_lookup(name, year)
    ttl = {'ok': DD_TTL_OK, 'miss': DD_TTL_MISS}.get(state, DD_TTL_RETRY)
    with _dd_lock:
        _dd_cache[key] = (got, time.time() + ttl)
        while len(_dd_cache) > _GL_MAX_CACHE:
            _dd_cache.pop(next(iter(_dd_cache)))
    return got


def _dd_attach(vod):
    """把多多的 ZJ4K 线路挂到详情 vod 上（集数标识加 多多@ 前缀）"""
    name = text(vod.get('vod_name'))
    if not name:
        return
    old_from = str(vod.get('vod_play_from') or '')
    if DD_TOKEN in old_from:
        return
    year = vod.get('vod_year')
    key = norm_key(name) + '|' + _gl_year_of(year)
    with _dd_lock:
        item = _dd_cache.get(key)
        if item and item[1] <= time.time():
            _dd_cache.pop(key, None)
            item = None
    got = item[0] if item else _dd_build(name, year)
    if not got:
        return
    old_from_s = str(vod.get('vod_play_from') or '')
    old_url_s = str(vod.get('vod_play_url') or '')
    pairs = []
    if old_from_s and old_url_s:
        pairs = list(zip(old_from_s.split('$$$'), old_url_s.split('$$$')))
    added = 0
    for label, eps in got:
        play = '#'.join(
            e if '$' in e and e.split('$', 1)[1].startswith(DD_TOKEN)
            else '%s$%s%s' % (e.split('$', 1)[0], DD_TOKEN, e.split('$', 1)[1])
            if '$' in e else e for e in eps)
        if not play:
            continue
        pairs.append((label, play))
        added += 1
    if not added:
        return
    vod['vod_play_from'] = '$$$'.join(p[0] for p in pairs)
    vod['vod_play_url'] = '$$$'.join(p[1] for p in pairs)


def _dd_play(token):
    """多多@ 集数标识 → 播放结果"""
    code, url, msg = _dd_decode(token, DD_PLAY_FROM)
    if code == 1 and url:
        return {'parse': 0, 'url': url, 'header': {'User-Agent': DD_UA}}
    return {'parse': 0, 'url': '',
            'msg': '多多·ZJ4K解析失败(%s)，请切换其他线路播放' % (msg or '未知')}


_HTSZ_BASE = Spider


class Spider(_HTSZ_BASE):
    def init(self, extend=''):
        cfg = _htsz_extra_cfg(extend)
        if cfg.get('hetun_host'):
            _ht_state['host'] = str(cfg.get('hetun_host')).strip().rstrip('/')
            _ht_state['ready'] = True
            _ht_state['dynkey'] = ''
        if cfg.get('hetun_config'):
            HT_CONFIG_URLS.insert(0, str(cfg.get('hetun_config')).strip())
        if cfg.get('shanzha_host'):
            _sz_state['sid'] = ''
            _sz_state['exp'] = 0.0
            globals()['SZ_HOST_FIXED'] = str(cfg.get('shanzha_host')).strip().rstrip('/')
        if cfg.get('duoduo_host'):
            globals()['DD_HOST'] = str(cfg.get('duoduo_host')).strip().rstrip('/')
        _HTSZ_BASE.init(self, extend)
        _ht_pool.submit(_ht_warm)
        _sz_pool.submit(_sz_warm)

    def detailContent(self, ids):
        res = _HTSZ_BASE.detailContent(self, ids)
        for vod in (res or {}).get('list') or []:
            try:
                _ht_attach(vod)
            except Exception as e:
                _ht_say('挂载失败', e)
            try:
                _sz_attach(vod)
            except Exception as e:
                _sz_say('挂载失败', e)
            try:
                _dd_attach(vod)
            except Exception as e:
                _dd_say('挂载失败', e)
            try:
                _reorder_lines(vod)
            except Exception as e:
                _ht_say('线路排序失败', e)
        return res

    def playerContent(self, flag, id, vipFlags):
        raw = id[0] if isinstance(id, (list, tuple)) and id else id
        raw = text(raw)
        tail = raw.split('$', 1)[1] if '$' in raw else raw
        if tail.startswith(HT_TOKEN):
            url, headers = '', {}
            err = '河豚·蓝光4K解析失败，请切换其他线路播放'
            try:
                token = tail[len(HT_TOKEN):]
                url, headers = _ht_play(token)
                if not url:
                    url = ''
            except Exception as e:
                _ht_say('取流出错', e)
            if url:
                return {'parse': 0, 'url': url, 'header': dict(headers)}
            return {'parse': 0, 'url': '', 'msg': err}
        if tail.startswith(SZ_TOKEN):
            try:
                token = tail[len(SZ_TOKEN):]
                token = token.split('|', 1)[1] if '|' in token else token
                return _sz_play(token)
            except Exception as e:
                _sz_say('取流出错', e)
                return {'parse': 0, 'url': '', 'msg': '山楂4K线路取流失败，请切换其他线路播放'}
        if tail.startswith(DD_TOKEN):
            try:
                return _dd_play(tail[len(DD_TOKEN):])
            except Exception as e:
                _dd_say('取流出错', e)
                return {'parse': 0, 'url': '', 'msg': '多多·ZJ4K线路取流失败，请切换其他线路播放'}
        return _HTSZ_BASE.playerContent(self, flag, id, vipFlags)

    def destroy(self):
        _HTSZ_BASE.destroy(self)
        try:
            _ht_pool.shutdown(wait=False)
        except Exception:
            pass
        try:
            _sz_pool.shutdown(wait=False)
        except Exception:
            pass
