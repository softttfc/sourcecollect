#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
许搜.py —— 单站免扫线路（站点：许搜 xusou）

数据源：https://xusou.cn 的公开资源 API（zjsc.jnnsou.com/api/resources.php）
        首页/分类/搜索都直接给真实分享链接，不用转存、不碰会员账号。
播放层：夸克 / UC 分享走官方匿名接口取直链，慢链自动切换本机多线程代理加速，
        与「玩偶」完全同构（同一套 UCDrive / QuarkDrive / LocalStreamProxy）。

线路配置：

{
  "key": "xusou",
  "name": "许搜「免扫网盘」",
  "type": 3,
  "api": "./py/xusou.py",
  "searchable": 1,
  "quickSearch": 1,
  "filterable": 1,
  "changeable": 1,
  "ext": {
    "uc_cookie": "",
    "quark_cookie": "",
    "accel": "1",
    "accel_thread": "96",
    "fast": "1"
  }
}

ext 说明（和玩偶一致）：
  uc_cookie / quark_cookie —— 在「配置」里填网盘账号 Cookie，登录态能绕开游客限速与风控；
                              留空也能播，只是走匿名直链。
  accel=1        慢链自动走本机并发代理加速
  accel_thread   加速线程数（默认 96）
  fast=1         首页筛选时不做逐条播放预检，翻页更快
"""

import base64
import json
import os
import re
import sys
import hashlib
import threading
import queue as _queue
import time
from urllib.parse import quote, unquote, urlencode
from concurrent.futures import ThreadPoolExecutor, wait, as_completed

import requests
try:
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except Exception:
    HTTPAdapter = None
    Retry = None

sys.path.append('..')
try:
    from base.spider import Spider
except ImportError:
    class Spider(object):
        def init(self, extend=""):
            pass

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

MOBILE_UA = ("Mozilla/5.0 (Linux; Android 11; M2007J3SC Build/RKQ1.200826.002; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/77.0.3865.120 "
             "MQQBrowser/6.2 TBS/045714 Mobile Safari/537.36")
PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "uc-cloud-drive/2.5.20 Chrome/100.0.4896.160 Electron/18.3.5.4-b478491100 "
         "Safari/537.36 Channel/pckk_other_ch")
TV_UA = ("Mozilla/5.0 (Linux; U; Android 12; zh-cn; V2238A Build/V417IR) "
         "AppleWebKit/533.1 (KHTML, like Gecko) Mobile Safari/533.1")
DART_UA = "Dart/2.19(dart:io)"
WOGG_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKlt/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"


# ===== 剧名清洗：去掉 emoji / 年份 / 集数状态 / 清晰度标签，只留影视名 =====
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")
_BRACKET_RE = re.compile(r"[【\[〖][^】\]〗]{0,24}[】\]〗]|[（(][^）)]{0,16}[）)]")
_STATUS_RE = re.compile(r"\s*更(?:新)?(?:至)?\s*\d+\s*(?:集|话|期)?")
_TAG_RE = re.compile(r"4K|8K|2160P|1080P|杜比视界", re.I)          # 清晰度标签：无条件删
_TAG2_RE = re.compile(
    r"(?:(?<=[\s\d])|^)(?:HDR|国语|粤语|双语|中字|高清|蓝光|全集|完结|已完结|抢先版|TC|HD)"
    r"(?=$|[\s·\-—_|/])", re.I)


def clean_title(s):
    if not s:
        return ""
    s = str(s).replace("\u00a0", " ")
    s = _EMOJI_RE.sub("", s)
    s = re.sub(r"[（(]\s*(?:19|20)\d{2}\s*[)）]", "", s)      # 先干单独年份括号
    s = _BRACKET_RE.sub("", s)                                # 再干【25集完结】（更192）
    s = _STATUS_RE.sub("", s)
    s = _TAG_RE.sub("", s)
    s = _TAG2_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" ·-—_|/")
    return s or str(s).strip()


# 官网首页版块（顺序与官网一致）；每块 16 部，自带海报
HOME_CATS = [("dianshiju", "电视剧"), ("duanju", "短剧"), ("dongman", "动漫"),
             ("dianying", "电影"), ("zongyi", "综艺")]
HOME_CAT_MAP = dict(HOME_CATS)

VIDEO_EXT = ('.mp4', '.mkv', '.ts', '.iso', '.rmvb', '.avi', '.mov', '.mpeg', '.mpg',
             '.wmv', '.3gp', '.asf', '.m4v', '.flv', '.vob', '.strm', '.tp', '.f4v',
             '.webm', '.m2ts', '.ogv')

# ---------------------------------------------------------------------------
# 网盘链接正则（详情页通用提取）
# ---------------------------------------------------------------------------
PAN_RES = [
    ("UC",   re.compile(r"https?://drive\.uc\.cn/s/[0-9a-zA-Z]+(?:\?pwd=\w+)?")),
    ("夸克",  re.compile(r"https?://pan\.quark\.cn/s/[0-9a-zA-Z]+(?:\?pwd=\w+)?")),
    ("百度",  re.compile(r"https?://pan\.baidu\.com/s/[0-9a-zA-Z_\-]+(?:\?pwd=\w+)?")),
    ("123",  re.compile(r"https?://(?:www\.)?(?:123pan|123684|123865|123912|123592)\.(?:com|cn)/s/[\w\-]+(?:\?[^\"'<>\s]*)?")),
    ("迅雷",  re.compile(r"https?://pan\.xunlei\.com/s/[\w\-]+")),
    ("天翼",  re.compile(r"https?://cloud\.189\.cn/(?:t/|web/share\?code=)[\w]+")),
    ("阿里",  re.compile(r"https?://(?:www\.)?(?:aliyundrive|alipan)\.com/s/[\w]+")),
    ("移动",  re.compile(r"https?://caiyun\.139\.com/[\w/]+")),
]


SITE = {'id': 'xusou',
 'name': '许搜',
 'type': 'xusou',
 'site': ['https://xusou.cn']}

def make_session(ua=MOBILE_UA):
    s = requests.Session()
    s.headers.update({"User-Agent": ua})
    if HTTPAdapter is not None and Retry is not None:
        try:
            retry = Retry(total=1, backoff_factor=0.2, status_forcelist=[429, 500, 502, 503])
            adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=32)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
        except Exception:
            pass
    return s


def _ensure_url(site):
    """懒探测镜像：首次用到该站时才 HEAD 探测（3s 超时），加载期零网络"""
    if site.get("_url_ok"):
        return
    ok = False
    for u in site["site"]:
        try:
            r = site["session"].head(u, timeout=3, allow_redirects=True)
            if r.status_code < 400:
                site["url"] = u
                ok = True
                break
        except Exception:
            continue
    site["_url_ok"] = True
    if not ok:
        # 全部镜像都连不上：熔断 5 分钟，之后每次加载/搜索直接跳过不再白等
        site["_dead_until"] = time.time() + 300


def http_get(session, url, timeout=8, headers=None, binary=False):
    r = session.get(url, timeout=timeout, headers=headers or {})
    r.encoding = 'utf-8'
    return r.content if binary else r.text


def _abs(base, href):
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return base + href
    if href.startswith("http"):
        return href
    return base + "/" + href


PLAY2DETAIL_RE = re.compile(r"/(?:index\.php/)?vod/play/id/(\d+)[^\"']*")


def _to_detail_url(url):
    """苹果CMS 播放页链接 → 详情页链接"""
    m = PLAY2DETAIL_RE.search(url or "")
    if not m:
        return url
    base = url.split("/index.php")[0].split("/vod/")[0]
    return f"{base}/index.php/vod/detail/id/{m.group(1)}.html"


def _extract_pans(text):
    """从任意 HTML/JSON 文本里提取网盘链接 → {pan名: [url,...]}"""
    found = {}
    for name, rx in PAN_RES:
        for m in rx.finditer(text or ""):
            u = m.group(0).rstrip("\\\"'.,;)")
            if u not in found.setdefault(name, []):
                found[name].append(u)
    return found


# ---------------------------------------------------------------------------
# UC 网盘解析（共用一份，来自原 网盘搜索.py）
# ---------------------------------------------------------------------------
class UCDrive:
    PC_API = "https://pc-api.uc.cn/1/clouddrive"
    OPEN_API = "https://open-api-drive.uc.cn"
    SHARE_RE = re.compile(r"https?://drive\.uc\.cn/s/([0-9a-zA-Z]+)(?:\?pwd=(\w+))?")

    def __init__(self, cookie=""):
        self.cookie = cookie
        self._stoken_cache = {}
        self._machine_code = None

    # ---------- 公共 ----------
    def _headers_common(self):
        return {"Referer": "https://drive.uc.cn", "Cookie": self.cookie or "", "User-Agent": PC_UA}

    def _headers_anon(self):
        return {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": "https://drive.uc.cn"}

    def _post_json(self, url, body, headers=None, timeout=20):
        hdrs = {"User-Agent": PC_UA, "Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        resp = requests.post(url, json=body, headers=hdrs, timeout=timeout)
        resp.encoding = "utf-8"
        return resp.text

    def share_token(self, pwd_id, passcode=""):
        url = f"{self.PC_API}/share/sharepage/token?__t={int(time.time() * 1000)}"
        body = {"pwd_id": pwd_id, "passcode": passcode or ""}
        text = self._post_json(url, body, self._headers_common())
        data = json.loads(text)
        stoken = (data.get("data") or {}).get("stoken", "")
        if stoken:
            self._stoken_cache[pwd_id] = stoken
        return data, stoken

    def _get_stoken(self, pwd_id, passcode=""):
        if pwd_id in self._stoken_cache:
            return self._stoken_cache[pwd_id]
        _, stoken = self.share_token(pwd_id, passcode)
        return stoken

    def list_videos(self, share_url, passcode="", limit=0):
        """返回 [{'fid','file_name','size','share_fid_token','pwd_id','stoken'}]
        limit>0 时找到 limit 个视频即停（验证场景免整树遍历）"""
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        pwd_id, url_pwd = m.group(1), m.group(2)
        pc = passcode or url_pwd or ""
        try:
            stoken = self._get_stoken(pwd_id, pc)
        except Exception:
            return []
        if not stoken:
            return []
        out = []
        self._walk(pwd_id, stoken, "0", out, depth=0, limit=limit)
        return out

    def _walk(self, pwd_id, stoken, pdir_fid, out, depth, limit=0):
        if depth > 12 or (limit and len(out) >= limit):
            return
        page = 1
        while True:
            url = (f"{self.PC_API}/share/sharepage/detail?pr=UCBrowser&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid={pdir_fid}"
                   f"&force=0&_page={page}&_size=50&_sort=file_type:asc,file_name:asc")
            r = requests.get(url, headers=self._headers_common(), timeout=10)
            r.encoding = "utf-8"
            data = r.json()
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                if it.get("dir"):
                    self._walk(pwd_id, stoken, it.get("fid", "0"), out, depth + 1, limit)
                elif it.get("file") and it.get("category") in (1, 2):
                    out.append({"fid": it.get("fid", ""),
                                "file_name": it.get("file_name", "未命名"),
                                "size": it.get("size", 0),
                                "share_fid_token": it.get("share_fid_token", ""),
                                "pwd_id": pwd_id, "stoken": stoken})
                if limit and len(out) >= limit:
                    return
            if len(items) < 50:
                break
            page += 1

    # ---------- 播放链 1：匿名直链（无限） ----------
    def download_url_anon(self, pwd_id, fid, fid_token):
        """就是 jar 的 ff()：匿名免登拿 download_url，失败返回空串"""
        try:
            stoken = self._get_stoken(pwd_id) or ""
        except Exception:
            stoken = ""
        body = {"fids": [fid], "fids_token": [fid_token], "pwd_id": pwd_id,
                "stoken": stoken, "speedup_session": ""}
        url = f"{self.PC_API}/file/download?pr=UCBrowser&fr=pc"
        text = self._post_json(url, body, self._headers_anon())
        data = json.loads(text)
        arr = data.get("data") or []
        if not arr:
            return ""
        return arr[0].get("download_url", "") or ""

    def play_anonymous(self, pwd_id, fid, fid_token):
        """jar 的 q() 无限分支：裸直链 + f() 头，关键是 Referer = download_url + '\\'（CDN 回调鉴权认它）"""
        dl = self.download_url_anon(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "url": "", "header": self._headers_anon()}
        return {"parse": 0, "url": dl,
                "header": {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": dl + "\\"}}

    def stream_alive(self, dl, timeout=6):
        """探测 CDN 直链是否真能流出字节（Range 0-0 头探测，与播放同请求头）。
        脚本就跑在播放设备上：这里连不上/被拒，播放器一样缓冲死 → 判不可播"""
        if not dl:
            return False
        try:
            r = requests.get(dl, headers={"User-Agent": PC_UA, "Accept-Encoding": "identity",
                                          "Referer": dl + "\\", "Range": "bytes=0-0"},
                             stream=True, timeout=timeout)
            ok = r.status_code in (200, 206)
            r.close()
            return ok
        except Exception:
            return False


# ---------------------------------------------------------------------------
# 夸克网盘解析（免登直链）
#
# 与 UC 完全对称的一套机制：分享未过期 → 匿名展开出视频 → 匿名直链可取 → CDN 头探测可连
# ★ 关键突破：游客下载 50MiB 限制只挂在 pr=ucpro 这一条通道上，
#   同一个 file/download 端点换成 pr=pc（mobile/web 同理）就放行，
#   20GB 的大文件照样出直链（官网自己的 JS 遇到 23018 也只是弹"下载文件过大"）。
# ★ 夸克 CDN 认的是【会话 cookie】（服务端在匿名流程 token→detail→download 里陆续下发
#   __sdid / __pugs），所以这里全程用一个常驻 Session 串起来，播放时把 cookie 一起给播放器。
#   （UC 那边靠 Referer=直链+"\\" 过 CDN 鉴权，夸克这边靠 cookie，两边机制不同。）
# ---------------------------------------------------------------------------
class QuarkDrive:
    PC_API = "https://drive-pc.quark.cn/1/clouddrive"
    SHARE_RE = re.compile(r"https?://pan\.quark\.cn/s/([0-9a-zA-Z]+)(?:\?pwd=(\w+))?")
    # 免登直链用 pr=pc（ucpro 会被按游客限制卡 50MiB）
    DL_PR = "pc"

    def __init__(self, cookie=""):
        self.cookie = cookie
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PC_UA})
        self._stoken_cache = {}

    # ---------- 公共 ----------
    def _headers(self):
        h = {"Referer": "https://pan.quark.cn", "User-Agent": PC_UA}
        if self.cookie:
            h["Cookie"] = self.cookie
        return h

    def cookie_header(self):
        """当前会话里的 cookie（CDN 拉流必须带）——兼容 CookieJar 与 dict 两种形态"""
        parts = []
        ck = getattr(self.session, "cookies", None)
        try:
            if isinstance(ck, dict):
                parts += ["%s=%s" % (k, v) for k, v in ck.items()]
            else:
                for c in ck:
                    parts.append("%s=%s" % (c.name, c.value))
        except Exception:
            pass
        if self.cookie:
            parts.append(self.cookie)
        return "; ".join(parts)

    def _post_json(self, url, body, headers=None, timeout=20):
        hdrs = {"User-Agent": PC_UA, "Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        resp = self.session.post(url, json=body, headers=hdrs, timeout=timeout)
        resp.encoding = "utf-8"
        return resp.text

    # ---------- 匿名：分享 token / 列目录 ----------
    def share_token(self, pwd_id, passcode=""):
        url = f"{self.PC_API}/share/sharepage/token?__t={int(time.time() * 1000)}"
        body = {"pwd_id": pwd_id, "passcode": passcode or ""}
        try:
            text = self._post_json(url, body, self._headers())
            data = json.loads(text)
        except Exception:
            return {}, ""
        stoken = (data.get("data") or {}).get("stoken", "")
        if stoken:
            self._stoken_cache[pwd_id] = stoken
        return data, stoken

    def _get_stoken(self, pwd_id, passcode=""):
        if pwd_id in self._stoken_cache:
            return self._stoken_cache[pwd_id]
        _, stoken = self.share_token(pwd_id, passcode)
        return stoken

    def list_videos(self, share_url, passcode="", limit=0):
        """免登列出分享里的视频：[{'fid','file_name','size','share_fid_token','pwd_id','stoken'}]"""
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        pwd_id, url_pwd = m.group(1), m.group(2)
        pc = passcode or url_pwd or ""
        try:
            stoken = self._get_stoken(pwd_id, pc)
        except Exception:
            return []
        if not stoken:
            return []
        out = []
        self._walk(pwd_id, stoken, "0", out, depth=0, limit=limit)
        return out

    def _walk(self, pwd_id, stoken, pdir_fid, out, depth, limit=0):
        if depth > 12 or (limit and len(out) >= limit):
            return
        page = 1
        while True:
            url = (f"{self.PC_API}/share/sharepage/detail?pr=ucpro&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid={pdir_fid}"
                   f"&force=0&_page={page}&_size=50&_sort=file_type:asc,file_name:asc")
            try:
                r = self.session.get(url, headers=self._headers(), timeout=10)
                r.encoding = "utf-8"
                data = r.json()
            except Exception:
                break
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                if it.get("dir"):
                    self._walk(pwd_id, stoken, it.get("fid", "0"), out, depth + 1, limit)
                elif it.get("file") and it.get("category") in (1, 2):
                    out.append({"fid": it.get("fid", ""),
                                "file_name": it.get("file_name", "未命名"),
                                "size": it.get("size", 0),
                                "share_fid_token": it.get("share_fid_token", ""),
                                "pwd_id": pwd_id, "stoken": stoken})
                if limit and len(out) >= limit:
                    return
            if len(items) < 50:
                break
            page += 1

    # ---------- 播放链：匿名直链（免登） ----------
    def _warm_session(self, pwd_id, stoken):
        """匿名会话要 __sdid + __pugs 两个 cookie 才认 file/download；
        没列过目录时先列一次把会话跑热（否则 download 返回空）"""
        names = set()
        ck = getattr(self.session, "cookies", None)
        try:
            if isinstance(ck, dict):
                names = set(ck.keys())
            else:
                names = {c.name for c in ck}
        except Exception:
            pass
        if "__pugs" in names:
            return
        try:
            self._walk(pwd_id, stoken, "0", [], depth=0, limit=1)
        except Exception:
            pass

    def download_info(self, pwd_id, fid, fid_token):
        """匿名免登拿直链信息：{"url","size","name"}（pr=pc 绕开 50MiB 游客限制）"""
        try:
            stoken = self._get_stoken(pwd_id) or ""
        except Exception:
            stoken = ""
        self._warm_session(pwd_id, stoken)
        body = {"fids": [fid], "fids_token": [fid_token], "pwd_id": pwd_id, "stoken": stoken}
        url = f"{self.PC_API}/file/download?pr={self.DL_PR}&fr=pc"
        try:
            text = self._post_json(url, body, self._headers())
            data = json.loads(text)
        except Exception:
            return {}
        arr = data.get("data") or []
        if not arr:
            return {}
        it = arr[0]
        return {"url": it.get("download_url", "") or "",
                "size": int(it.get("size") or 0),
                "name": it.get("file_name", "")}

    def download_url_anon(self, pwd_id, fid, fid_token):
        """匿名免登拿 download_url（pr=pc 绕开 50MiB 游客限制）"""
        return self.download_info(pwd_id, fid, fid_token).get("url", "") or ""

    def play_anonymous(self, pwd_id, fid, fid_token):
        """裸直链 + 会话 cookie（夸克 CDN 认 cookie；不带会被 412）"""
        dl = self.download_url_anon(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "url": "", "header": self._headers()}
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": "https://pan.quark.cn"}
        ck = self.cookie_header()
        if ck:
            h["Cookie"] = ck
        return {"parse": 0, "url": dl, "header": h}

    def stream_alive(self, dl, timeout=6):
        """探测 CDN 直链是否真能流出字节（Range 0-0 头探测，与播放同请求头）"""
        if not dl:
            return False
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity",
             "Referer": "https://pan.quark.cn", "Range": "bytes=0-0"}
        ck = self.cookie_header()
        if ck:
            h["Cookie"] = ck
        try:
            try:
                r = self.session.get(dl, headers=h, stream=True, timeout=timeout)
            except TypeError:
                # 环境不支持 stream 参数时退回普通 GET（只看状态码）
                r = self.session.get(dl, headers=h, timeout=timeout)
            ok = r.status_code in (200, 206)
            try:
                r.close()
            except Exception:
                pass
            return ok
        except Exception:
            return False


class BaiduDrive:
    """百度网盘分享：提码 + 列目录匿名可做；取直链必须登录 Cookie（BDUSS/STOKEN）。
    游客态百度官方已封 sharedownload，所以没填 cookie 时只出线路、播不了。"""

    def __init__(self, cookie=""):
        self.cookie = cookie or ""
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PC_UA})
        if self.cookie:
            self.session.headers["Cookie"] = self.cookie

    @staticmethod
    def parse_share(url):
        m = re.search(r"pan\.baidu\.com/s/(1[\w\-]+)", url or "")
        if not m:
            return None
        surl = m.group(1)[1:]
        q = re.search(r"[?&]pwd=(\w{4})", url)
        return surl, (q.group(1) if q else "")

    def _page(self, surl, pwd):
        """打开分享页 -> (shareid, uk, referer)；需要提取码时顺手提交"""
        referer = "https://pan.baidu.com/s/1" + surl
        h = ""
        try:
            h = self.session.get(referer, timeout=15).text
        except Exception:
            h = ""
        if pwd and "请输入提取码" in h:
            try:
                self.session.post("https://pan.baidu.com/share/verify",
                                  params={"surl": surl, "t": int(time.time() * 1000),
                                          "channel": "chunlei", "web": "1",
                                          "app_id": "250528", "clienttype": "0"},
                                  data={"pwd": pwd}, headers={"Referer": referer}, timeout=15)
            except Exception:
                pass
        m1 = re.search(r'shareid:"(\d+)"', h)
        m2 = re.search(r'share_uk:"(\d+)"', h)
        return (m1.group(1) if m1 else ""), (m2.group(1) if m2 else ""), referer

    def _ls(self, surl, d, referer, root, limit=1000):
        """单目录分页拉全（百度每页最多 100 条）"""
        out, page = [], 1
        while len(out) < limit and page <= 30:
            try:
                j = self.session.get("https://pan.baidu.com/share/list",
                                     params={"shorturl": surl, "dir": d, "root": root, "page": str(page),
                                             "num": "100", "order": "name", "desc": "0", "showempty": "0",
                                             "web": "1", "channel": "chunlei", "app_id": "250528",
                                             "bdstoken": ""},
                                     headers={"Referer": referer}, timeout=15).json()
                lst = j.get("list") or []
            except Exception:
                break
            out += lst
            if len(lst) < 100:
                break
            page += 1
        return out

    def list_videos(self, share_url, limit=500):
        meta = self.parse_share(share_url)
        if not meta:
            return []
        surl, pwd = meta
        shareid, uk, referer = self._page(surl, pwd)
        out = []

        def walk(d, root, dep=0):
            if dep > 6 or len(out) >= limit:
                return
            for f in self._ls(surl, d, referer, root):
                if len(out) >= limit:
                    return
                if f.get("isdir") == "1":
                    path = f.get("path") or (d.rstrip("/") + "/" + (f.get("server_filename") or ""))
                    walk(path, "0", dep + 1)
                else:
                    nm = f.get("server_filename") or ""
                    if re.search(r"\.(mp4|mkv|avi|ts|m2ts|flv|mov|wmv|rmvb)$", nm, re.I):
                        out.append({"file_name": nm, "fid": f.get("fs_id"),
                                    "size": int(f.get("size") or 0), "shareid": shareid,
                                    "uk": uk, "surl": surl, "pwd": pwd})
        walk("/", "1")
        return out

    def download_url(self, fid, shareid, uk, surl, pwd=""):
        """登录态取 dlink；没 cookie 直接返回空（游客已被封）"""
        if not self.cookie:
            return ""
        referer = "https://pan.baidu.com/s/1" + surl
        try:
            self._page(surl, pwd)          # 保证会话里有 BDCLND(randsk)
            sekey = self.session.cookies.get("BDCLND") or ""
            ts = int(time.time())
            sign = hashlib.md5(("%s%s%s%s" % (uk, shareid, fid, ts)).encode()).hexdigest()
            body = {"encrypt": "0", "product": "share", "type": "dlink",
                    "fid_list": json.dumps([int(fid)]), "uk": uk, "primaryid": shareid,
                    "extra": json.dumps({"sekey": sekey})}
            r = self.session.post("https://pan.baidu.com/api/sharedownload",
                                  params={"sign": sign, "timestamp": str(ts), "channel": "chunlei",
                                          "clienttype": "0", "web": "1", "app_id": "250528",
                                          "bdstoken": ""},
                                  data=body, headers={"Referer": referer}, timeout=20)
            j = r.json()
            lst = j.get("list") or []
            if lst:
                return lst[0].get("dlink") or ""
        except Exception:
            return ""
        return ""


# ---------------------------------------------------------------------------
# 本地并发流代理（夸克/UC 游客直链"单连接限速"的正解）
#
# ★ 实测：游客直链单连接恒定 ~0.10MB/s（换 UA / 换 host / 加 Range 都一样），
#   64 路并发 ≈ 5.4MB/s，128 路 ≈ 10MB/s，160 路 ≈ 12.7MB/s（触顶）。
# ★ 传输层用标准库 http.client 而不是 requests：同样 48 路拉 24MB，
#   requests 要 16.3s CPU、http.client 只要 0.3s，吞吐高 1.8 倍（盒子上差距更大）。
# ★ 播放器访问 http://127.0.0.1:<port>/s/<sid>；前 16MB 用 64KB 块保证起播快，
#   中段 128KB、64MB 后 256KB 降请求开销；play 之后后台预热 4MB，
#   已下块留在内存（每路 24MB），回拖/小 seek 不重下。
# ★ 上游支持 PNG 伪装头（shift）、会话失效 refresh、probe 自检。
# ---------------------------------------------------------------------------
import http.client as _lsp_http
import ssl as _lsp_ssl
from urllib.parse import urlsplit as _lsp_urlsplit

_LSP_TL = threading.local()


class LocalStreamProxy:
    _inst = None
    _tls_ctx = None
    _tls_lock = threading.Lock()

    @classmethod
    def instance(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self):
        self._srv = None
        self._port = 0
        self._items = {}
        self._seq = 0
        self._lock = threading.Lock()
        self.thread = 128          # 播放窗口并发连接数
        self.block = 256 << 10     # 稳态块大小
        self.preload = 4 << 20     # 起播预热字节数（0 = 关）
        self.cache_max = 24 << 20  # 每路内存缓存
        self._pool = ThreadPoolExecutor(max_workers=192)
        self._warm_pool = ThreadPoolExecutor(max_workers=16)

    # ---------- 服务端 ----------
    def _ensure_server(self):
        if self._srv is not None:
            return True
        try:
            import http.server as _hs
            import socketserver as _ss
            outer = self

            class _Handler(_hs.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"
                timeout = 30

                def log_message(self, *a):
                    pass

                def do_HEAD(self):
                    self.do_GET()

                def do_GET(self):
                    outer._handle(self)

            class _Server(_ss.ThreadingMixIn, _hs.HTTPServer):
                daemon_threads = True
                allow_reuse_address = True

                def handle_error(self, request, client_address):
                    pass          # 播放器掐断连接是常态，别刷日志

            self._srv = _Server(("127.0.0.1", 0), _Handler)
            self._port = self._srv.server_address[1]
            threading.Thread(target=self._srv.serve_forever,
                             kwargs={"poll_interval": 0.3}, daemon=True).start()
            return True
        except Exception:
            self._srv = None
            return False

    def base_url(self):
        return "http://127.0.0.1:%d" % self._port

    def register(self, url, headers=None, size=0, refresh=None):
        """refresh：可选回调 () -> (new_url, new_headers)；匿名会话 cookie 会过期（CDN 412），
        拉块失败时靠它换一条新直链续命"""
        if not url or not self._ensure_server():
            return ""
        it = {"url": url, "headers": dict(headers or {}), "size": int(size or 0),
              "refresh": refresh, "cache": {}, "corder": [], "csize": 0, "busy": {}}
        with self._lock:
            self._seq += 1
            sid = "%08x" % ((self._seq * 2654435761) & 0xFFFFFFFF)
            self._items[sid] = it
            if len(self._items) > 96:      # 只保留最近的，防长时间运行内存涨
                for k in list(self._items.keys())[:48]:
                    self._items.pop(k, None)
        self._start_warm(it)
        return sid

    # ---------- 连接（线程内复用，keep-alive） ----------
    @staticmethod
    def _tls():
        if LocalStreamProxy._tls_ctx is None:
            with LocalStreamProxy._tls_lock:
                if LocalStreamProxy._tls_ctx is None:
                    try:
                        LocalStreamProxy._tls_ctx = _lsp_ssl._create_unverified_context()
                    except Exception:
                        ctx = _lsp_ssl.create_default_context()
                        ctx.check_hostname = False
                        ctx.verify_mode = _lsp_ssl.CERT_NONE
                        LocalStreamProxy._tls_ctx = ctx
        return LocalStreamProxy._tls_ctx

    @staticmethod
    def _split(url):
        u = _lsp_urlsplit(url)
        scheme = (u.scheme or "https").lower()
        host = u.hostname or ""
        port = u.port or (443 if scheme == "https" else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        return scheme, host, port, path

    def _conn(self, url):
        scheme, host, port, _p = self._split(url)
        key = (scheme, host, port)
        c = getattr(_LSP_TL, "c", None)
        if c is not None and getattr(_LSP_TL, "k", None) == key:
            return c
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        if scheme == "https":
            c = _lsp_http.HTTPSConnection(host, port, timeout=30, context=self._tls())
        else:
            c = _lsp_http.HTTPConnection(host, port, timeout=30)
        _LSP_TL.c = c
        _LSP_TL.k = key
        return c

    @staticmethod
    def _drop():
        c = getattr(_LSP_TL, "c", None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        _LSP_TL.c = None
        _LSP_TL.k = None

    # ---------- 上游 ----------
    def _maybe_refresh(self, it):
        """直链/cookie 失效时调用 refresh 回调换新的。并发拉块线程共用一把锁：
        一个线程刷新期间其余线程等它刷完直接用新链，避免上百个线程同时回源刷新"""
        if not it.get("refresh"):
            return False
        lock = it.setdefault("_rlock", threading.Lock())
        with lock:
            if time.time() - it.get("_refreshed_at", 0) < 15:   # 刚刷新过（或别的线程刚试过）
                return bool(it.get("url"))
            it["_refreshed_at"] = time.time()
            try:
                url, headers = it["refresh"]() or ("", {})
                if url:
                    it["url"] = url
                    it["headers"] = dict(headers or {})
                    return True
            except Exception:
                pass
            return False

    def _fetch_block(self, it, start, end):
        """用【长连接】按 Range 拉一块。必须恰好取满 want 字节：短读/断流直接写出去会让
        后续块全部错位损坏；多写会超过响应 Content-Length、污染 keep-alive 上的下一个响应。
        ★ 403/410/412 = 匿名会话 cookie 过期：先刷新直链再试，别把错误页当数据写出去"""
        sh = int(it.get("shift") or 0)      # PNG 伪装头：上游取流整体右移 sh 字节
        want = end - start + 1
        if want <= 0:
            return b""
        for attempt in range(3):
            url = it.get("url") or ""
            if not url:
                return b""
            h = dict(it.get("headers") or {})
            h["Range"] = "bytes=%d-%d" % (start + sh, end + sh)
            h["Accept-Encoding"] = "identity"
            h.setdefault("User-Agent", "Mozilla/5.0")
            try:
                _scheme, _host, _port, path = self._split(url)
                c = self._conn(url)
                c.request("GET", path, headers=h)
                r = c.getresponse()
                if r.status not in (200, 206):
                    try:
                        r.read(8192)
                    except Exception:
                        pass
                    self._drop()
                    if self._maybe_refresh(it):
                        continue
                    return b""
                buf, got = [], 0
                while got < want:
                    d = r.read(min(131072, want - got))
                    if not d:
                        break
                    buf.append(d)
                    got += len(d)
                if got >= want:
                    return b"".join(buf)[:want]
                self._drop()          # 短读，连接已脏
            except Exception:
                self._drop()
                if attempt < 2 and self._maybe_refresh(it):
                    continue
        return b""

    def _total_size(self, it):
        """上游总长：从 Range: bytes=sh-sh 的 Content-Range 里取（含伪装头）"""
        if it.get("size"):
            return it["size"]
        lock = it.setdefault("_slock", threading.Lock())
        with lock:
            if it.get("size"):
                return it["size"]
            sh = int(it.get("shift") or 0)
            url = it.get("url") or ""
            try:
                h = dict(it.get("headers") or {})
                h["Range"] = "bytes=%d-%d" % (sh, sh)
                h["Accept-Encoding"] = "identity"
                h.setdefault("User-Agent", "Mozilla/5.0")
                _scheme, _host, _port, path = self._split(url)
                c = self._conn(url)
                c.request("GET", path, headers=h)
                r = c.getresponse()
                m = re.search(r"/(\d+)\s*$", r.getheader("Content-Range") or "")
                if m:
                    it["size"] = int(m.group(1))
                ct = r.getheader("Content-Type")
                if ct:
                    it["ctype"] = ct
                try:
                    r.read(4096)
                except Exception:
                    pass
                self._drop()
            except Exception:
                self._drop()
        return it.get("size") or 0

    @staticmethod
    def _parse_range(hdr, total):
        start, end = 0, (total - 1 if total else 0)
        if hdr:
            m = re.search(r"bytes=(\d*)-(\d*)", hdr)
            if m:
                s, e = m.group(1), m.group(2)
                if s == "" and e:
                    n = int(e)
                    start = max(0, total - n)
                    end = total - 1
                else:
                    start = int(s or 0)
                    end = int(e) if e else (total - 1 if total else start)
        if total and end >= total:
            end = total - 1
        if end < start:
            end = start
        return start, end

    def _sniff(self, it):
        """拉文件头 512 字节嗅探【真实】格式，结果缓存进 item。
        ★ 分享文件扩展名完全不可信（实测一个 29 集分享里同时存在：
          .mkv→MP4、.mp4/.mp3→MKV，以及 PNG 伪装头+MP4 和 PNG 伪装头+MKV 两种防和谐文件）；
          伪装头不剥掉，播放器按错位字节解封装，51 分钟的视频只显示 15 秒。
        产出 it["shift"]（上游取流右移字节数）和 it["ctype"]（真实 Content-Type）"""
        lock = it.setdefault("_slock", threading.Lock())
        with lock:
            if "_sniffed" in it:
                return
            it["_sniffed"] = True
            head = b""
            try:
                head = self._fetch_range(it, 0, 511) or b""
            except Exception:
                pass
            it["shift"], it["ctype"] = self._sniff_head(head, it.get("url") or "")

    @staticmethod
    def _sniff_head(head, url):
        """在文件头前 48 字节内定位真实容器签名（伪装头会顶掉 offset 0），
        返回 (shift, ctype)：shift = 伪装头长度；靠前出现的签名优先"""
        shift, ctype = 0, ""
        if head:
            i = head.find(b"\x1a\x45\xdf\xa3", 0, 48)          # EBML → MKV
            j = head.find(b"ftyp", 0, 48)                     # MP4 box 类型（前 4 字节是 box size）
            if j >= 4 and not (8 <= int.from_bytes(head[j - 4:j], "big") <= 64):
                j = -1                                        # 伪 ftyp（box size 不合理）
            if i >= 0 and (j < 4 or i <= j - 4):
                shift, ctype = i, "video/x-matroska"
            elif j >= 4:
                shift = j - 4
                ctype = "video/quicktime" if head[j + 4:j + 6] == b"qt" else "video/mp4"
            elif head[:3] == b"FLV":
                ctype = "video/x-flv"
            elif len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
                ctype = "video/mp2t"
            elif head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
                ctype = "audio/mpeg"
        if not ctype:
            ctype = LocalStreamProxy._ext_mime(url)
        return shift, ctype

    @staticmethod
    def _ext_mime(url):
        """扩展名兜底（仅在 magic 嗅不出来时用）"""
        ext = os.path.splitext((url or "").split("?")[0].lower())[1]
        return {".mp4": "video/mp4", ".mkv": "video/x-matroska", ".flv": "video/x-flv",
                ".ts": "video/mp2t", ".m3u8": "application/vnd.apple.mpegurl",
                ".avi": "video/x-msvideo", ".mov": "video/quicktime"}.get(ext, "video/mp4")

    def _fetch_range(self, it, start, end):
        """单连接拉一段（探测用）"""
        return self._fetch_block(it, start, end)

    # ---------- 分块 / 缓存 / 预取 ----------
    def _chunk(self, off):
        """前 16MB 用小块（起播快、首屏不等人），中段 128KB，64MB 后 256KB"""
        if off < (16 << 20):
            return 64 << 10
        if off < (64 << 20):
            return 128 << 10
        return max(65536, int(self.block or (256 << 10)))

    def _cache_put(self, it, p, d):
        cache = it.get("cache")
        if cache is None or p in cache:
            return
        cache[p] = d
        it["csize"] = it.get("csize", 0) + len(d)
        order = it.setdefault("corder", [])
        order.append(p)
        cap = max(4 << 20, int(self.cache_max or (24 << 20)))
        while it["csize"] > cap and order:
            k = order.pop(0)
            old = cache.pop(k, None)
            if old is not None:
                it["csize"] -= len(old)

    def _queue_block(self, it, p, b, pool=None):
        """提交一块到线程池并登记在途请求，供播放窗口与预热共享（不重复下载）"""
        hit = it.get("cache", {}).get(p)
        if hit is not None and len(hit) == b - p + 1:
            return None
        busy = it.setdefault("busy", {})
        cur = busy.get(p)
        if cur is not None and cur[0] == b:
            return cur[1]
        f = (pool or self._pool).submit(self._fetch_block, it, p, b)
        busy[p] = (b, f)

        def _done(ff, p=p, b=b):
            try:
                d = ff.result()
            except Exception:
                d = b""
            if d and len(d) == b - p + 1:
                self._cache_put(it, p, d)
            cur2 = busy.get(p)
            if cur2 is not None and cur2[1] is ff:
                busy.pop(p, None)

        f.add_done_callback(_done)
        return f

    def _start_warm(self, it):
        """play 之后在后台把片头拉进缓存：播放器连上时基本是现成的"""
        if it.get("warm") or self.preload <= 0:
            return
        it["warm"] = True

        def run():
            try:
                self._sniff(it)
                total = self._total_size(it) - int(it.get("shift") or 0)
                if total <= 0:
                    return
                top = min(total, self.preload)
                jobs, p = [], 0
                while p < top:
                    b = min(top - 1, p + self._chunk(p) - 1)
                    jobs.append((p, b))
                    p = b + 1
                for a, b in jobs:
                    self._queue_block(it, a, b, pool=self._warm_pool)
            except Exception:
                pass

        try:
            threading.Thread(target=run, daemon=True).start()
        except Exception:
            pass

    # ---------- 传输 ----------
    def _pump(self, it, handler, start, end):
        """把 [start,end] 按阶梯切块，W 路并发拉、按块序写出 ⇒ 聚合带宽 ≈ W × 0.1MB/s。
        ★ 不能用"先取完第 1 段再取第 2 段"，那样只有一条连接在干活；
          窗口 + 有序写才能把并发真正叠起来（实测 128 路 ≈ 10MB/s）。"""
        total = end - start + 1
        if total <= 0:
            return True
        wfile = handler.wfile
        bounds, pos = [], start
        while pos <= end:
            b = min(end, pos + self._chunk(pos - start) - 1)
            bounds.append((pos, b))
            pos = b + 1
        n = len(bounds)
        W = max(1, int(self.thread or 128))
        look = min(n, W * 2)
        cache = it.setdefault("cache", {})
        pending = {}
        idx = 0

        def push(i):
            p, b = bounds[i]
            hit = cache.get(p)
            if hit is not None and len(hit) == b - p + 1:
                pending[p] = hit
                return
            pending[p] = self._queue_block(it, p, b)

        while idx < look:
            push(idx)
            idx += 1

        ok = True
        for k in range(n):
            p, b = bounds[k]
            v = pending.pop(p, None)
            if v is None:
                hit = cache.get(p)
                if hit is not None and len(hit) == b - p + 1:
                    v = hit
                else:
                    v = self._queue_block(it, p, b) or self._pool.submit(self._fetch_block, it, p, b)
            if isinstance(v, bytes):
                d = v
            else:
                try:
                    d = v.result(timeout=90)
                except Exception:
                    d = b""
            if not d:
                ok = False
                break
            try:
                wfile.write(d)
                wfile.flush()
            except Exception:
                ok = False
                break
            while idx < n and len(pending) < look:
                push(idx)
                idx += 1
        return ok

    @staticmethod
    def _empty(handler, code):
        try:
            handler.send_response(code)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        except Exception:
            pass

    # ---------- 请求处理 ----------
    def _handle(self, handler):
        try:
            path = handler.path.split("?")[0].strip("/")
            parts = path.split("/")
            if len(parts) != 2 or parts[0] not in ("s", "probe"):
                self._empty(handler, 404)
                return
            mode, sid = parts
            with self._lock:
                it = self._items.get(sid)
            if not it:
                self._empty(handler, 404)
                return
            if mode == "probe":      # 连通性自检（只拉 256B，验证上游+代理都通；大了白等起播）
                body = self._fetch_range(it, 0, 255)
                handler.send_response(200 if body else 502)
                handler.send_header("Content-Type", "application/octet-stream")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                if body:
                    handler.wfile.write(body)
                return
            self._sniff(it)      # 真实格式 + PNG 伪装头偏移（扩展名不可信）
            total = self._total_size(it) - int(it.get("shift") or 0)
            if total <= 0:
                self._empty(handler, 502)
                return
            raw = handler.headers.get("Range") or ""
            first = re.search(r"bytes=(\d+)", raw)
            if first and total and int(first.group(1)) >= total:
                handler.send_response(416)
                handler.send_header("Content-Range", "bytes */%d" % total)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            start, end = self._parse_range(raw, total)
            length = end - start + 1
            has_range = bool(handler.headers.get("Range"))
            handler.send_response(206 if has_range else 200)
            handler.send_header("Content-Type", it.get("ctype") or self._ext_mime(it.get("url") or ""))
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Length", str(length))
            if has_range:
                handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
            handler.end_headers()
            if handler.command == "HEAD":
                return
            if not self._pump(it, handler, start, end):
                handler.close_connection = True
        except Exception:
            try:
                handler.send_response(500)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
            except Exception:
                pass

# ---------------------------------------------------------------------------
# 123 云盘解析（免登直链，来自 jar merge/b/m.java 移植）
# ---------------------------------------------------------------------------
class Pan123:
    SHARE_RE = re.compile(r"https?://(?:www\.)?(?:123pan|123684|123865|123912|123592)\.(?:com|cn)/s/([\w\-]+)")

    def _headers(self):
        return {"referer": "https://www.123pan.com", "origin": "https://www.123pan.com",
                "platform": "open_platform", "user-agent": DART_UA, "app-version": "3"}

    def _parse(self, share_url):
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return "", ""
        key = m.group(1)
        if key.endswith(".html"):
            key = key[:-5]
        pwd = ""
        pm = re.search(r"[?&](?:pwd|SharePwd)=(\w+)", share_url or "")
        if pm:
            pwd = pm.group(1)
        return key, pwd

    def list_videos(self, share_url):
        """递归拿分享内视频：返回 [{'file_id','file_name','size','etag','s3key','download_url'}]"""
        key, pwd = self._parse(share_url)
        if not key:
            return []
        out = []
        self._walk(key, pwd, 0, out, depth=0)
        return out

    def _walk(self, key, pwd, parent_id, out, depth):
        if depth > 12:
            return
        page = 1
        while True:
            url = (f"https://www.123pan.cn/b/api/share/get?limit=100&Page={page}&next=-1"
                   f"&orderBy=file_name&orderDirection=asc&parentFileId={parent_id}"
                   f"&shareKey={key}&SharePwd={pwd}")
            r = requests.get(url, headers=self._headers(), timeout=15)
            r.encoding = "utf-8"
            try:
                data = r.json()
            except Exception:
                break
            items = ((data.get("data") or {}).get("InfoList")) or []
            if not items:
                break
            for it in items:
                cat = it.get("Category", -1)
                name = it.get("FileName", "")
                if cat == 2 or name.lower().endswith(VIDEO_EXT):
                    out.append({"file_id": it.get("FileId", ""),
                                "file_name": name or "未命名",
                                "size": it.get("Size", 0),
                                "etag": it.get("Etag", ""),
                                "s3key": it.get("S3KeyFlag", ""),
                                "download_url": it.get("DownloadUrl", "")})
                elif it.get("Type") == 1 or it.get("Type") == 0 and not it.get("DownloadUrl"):
                    self._walk(key, pwd, it.get("FileId", 0), out, depth + 1)
            if len(items) < 100:
                break
            page += 1

    @staticmethod
    def play_direct(download_url):
        u = (download_url or "").replace("_24_24", "")
        u = u.replace("&cache_type=1&w=24&h=24&trade_key=123pan-thumbnail&type=video", "")
        return {"parse": 0, "url": u,
                "header": {"referer": "https://www.123pan.com", "origin": "https://www.123pan.com",
                           "platform": "android", "user-agent": DART_UA, "app-version": "3"}}


FILTERS_WEBSHARE = {
    "cateId": [{"n": "电影", "v": "1"}, {"n": "剧集", "v": "2"}, {"n": "综艺", "v": "3"},
               {"n": "动漫", "v": "4"}, {"n": "纪录片", "v": "5"}, {"n": "短剧", "v": "26"}],
    "class": [{"n": "全部", "v": ""}, {"n": "Netflix", "v": "Netflix"},
              {"n": "惊悚", "v": "惊悚"}, {"n": "悬疑", "v": "悬疑"}, {"n": "剧情", "v": "剧情"},
              {"n": "灾难", "v": "灾难"}, {"n": "冒险", "v": "冒险"}, {"n": "动作", "v": "动作"},
              {"n": "科幻", "v": "科幻"}, {"n": "喜剧", "v": "喜剧"}, {"n": "爱情", "v": "爱情"},
              {"n": "奇幻", "v": "奇幻"}, {"n": "恐怖", "v": "恐怖"}, {"n": "战争", "v": "战争"},
              {"n": "犯罪", "v": "犯罪"}, {"n": "动画", "v": "动画"}, {"n": "古装", "v": "古装"},
              {"n": "武侠", "v": "武侠"}, {"n": "权谋", "v": "权谋"}, {"n": "家庭", "v": "家庭"},
              {"n": "历史", "v": "历史"}, {"n": "传记", "v": "传记"}, {"n": "警匪", "v": "警匪"},
              {"n": "江湖", "v": "江湖"}, {"n": "职场", "v": "职场"}, {"n": "音乐", "v": "音乐"},
              {"n": "歌舞", "v": "歌舞"}, {"n": "运动", "v": "运动"}, {"n": "励志", "v": "励志"},
              {"n": "同xing", "v": "同xing"}, {"n": "换身", "v": "换身"}],
    "area": [{"n": "全部", "v": ""}, {"n": "大陆", "v": "大陆"}, {"n": "香港", "v": "香港"},
             {"n": "台湾", "v": "台湾"}, {"n": "美国", "v": "美国"}, {"n": "韩国", "v": "韩国"},
             {"n": "日本", "v": "日本"}, {"n": "英国", "v": "英国"}, {"n": "泰国", "v": "泰国"},
             {"n": "法国", "v": "法国"}, {"n": "印度", "v": "印度"}, {"n": "西班牙", "v": "西班牙"},
             {"n": "俄罗斯", "v": "俄罗斯"}, {"n": "加拿大", "v": "加拿大"},
             {"n": "澳大利亚", "v": "澳大利亚"}, {"n": "意大利", "v": "意大利"},
             {"n": "德国", "v": "德国"}, {"n": "其他", "v": "其他"}],
    "year": [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 1999, -1)],
    "by": [{"n": "最新", "v": "time"}, {"n": "最热", "v": "hits"}, {"n": "高分好评", "v": "score"}],
}

FILTERS_WOGG = {
    "cateId": [
               {"n": "综艺", "v": "zongyi"}, {"n": "动漫", "v": "dongman"},
               {"n": "纪录片", "v": "jilupian"}],
    "class": [{"n": "全部", "v": ""}, {"n": "动作", "v": "动作"}, {"n": "喜剧", "v": "喜剧"},
              {"n": "爱情", "v": "爱情"}, {"n": "科幻", "v": "科幻"}, {"n": "恐怖", "v": "恐怖"},
              {"n": "剧情", "v": "剧情"}, {"n": "战争", "v": "战争"}, {"n": "警匪", "v": "警匪"},
              {"n": "犯罪", "v": "犯罪"}, {"n": "动画", "v": "动画"}, {"n": "奇幻", "v": "奇幻"},
              {"n": "武侠", "v": "武侠"}, {"n": "冒险", "v": "冒险"}, {"n": "枪战", "v": "枪战"},
              {"n": "悬疑", "v": "悬疑"}, {"n": "惊悚", "v": "惊悚"}, {"n": "经典", "v": "经典"},
              {"n": "青春", "v": "青春"}, {"n": "文艺", "v": "文艺"}, {"n": "古装", "v": "古装"},
              {"n": "历史", "v": "历史"}, {"n": "运动", "v": "运动"}, {"n": "纪录片", "v": "纪录片"}],
    "area": [{"n": "全部", "v": ""}, {"n": "大陆", "v": "大陆"}, {"n": "香港", "v": "香港"},
             {"n": "台湾", "v": "台湾"}, {"n": "美国", "v": "美国"}, {"n": "法国", "v": "法国"},
             {"n": "英国", "v": "英国"}, {"n": "日本", "v": "日本"}, {"n": "韩国", "v": "韩国"},
             {"n": "德国", "v": "德国"}, {"n": "泰国", "v": "泰国"}, {"n": "印度", "v": "印度"},
             {"n": "意大利", "v": "意大利"}, {"n": "西班牙", "v": "西班牙"},
             {"n": "加拿大", "v": "加拿大"}, {"n": "其他", "v": "其他"}],
    "year": [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 1999, -1)],
    "by": [{"n": "最新", "v": "time"}, {"n": "最热", "v": "hits"}, {"n": "高分好评", "v": "score"}],
}


WOGG_CATS = [{"n": "玩偶电影", "v": "1"}, {"n": "玩偶剧集", "v": "2"},
             {"n": "动漫", "v": "3"}, {"n": "综艺", "v": "4"},
             {"n": "音乐", "v": "5"}, {"n": "短漫剧", "v": "6"}]


# ----- 苹果CMS 模板（webshare / wogg） -----
def maccms_categories(site):
    if site["type"] == "wogg":
        return FILTERS_WOGG["cateId"]
    return FILTERS_WEBSHARE["cateId"]


# 标准分类 id → 名称别名（用于匹配各站导航里的真实分类名）
CAT_ALIASES = {
    "1":  ("电影", "影片"),
    "2":  ("剧集", "电视剧", "连续剧"),
    "3":  ("综艺", "娱乐"),
    "4":  ("动漫", "动画", "卡通"),
    "5":  ("纪录片", "纪录"),
    "26": ("短剧", "微短剧"),
}
_CAT_SKIP_PREFIX = ("更多", "全部", "查看", "首页")


def webshare_type_map(site):
    """懒探测 webshare 站真实分类表 {标准cateId: 真实id}。
    各苹果CMS站分类 id 是后台自配的，全不一样（如木偶 综艺=29/短剧无，多多 短剧=5/纪录=20）。
    返回 None=探测失败（退回静态表）；dict=探测成功（缺的标准分类=该站没有）。"""
    if "_typemap" in site:
        return site["_typemap"]
    tmap = None
    try:
        _ensure_url(site)
        pairs = []
        for path in ("/", "/index.php/vod/show/id/1.html"):
            try:
                html = http_get(site["session"], site["url"] + path, timeout=8)
            except Exception:
                continue
            if BeautifulSoup is not None:
                soup = BeautifulSoup(html, "html.parser")
                for a in soup.select("a[href*='/vod/type/id/'], a[href*='/vod/show/id/']"):
                    m = re.search(r"/id/(\d+)", a.get("href", ""))
                    name = (a.get("title") or a.get_text(strip=True) or "").strip()
                    if m and name:
                        pairs.append((m.group(1), name))
            else:
                for m in re.finditer(r'<a[^>]*href="[^"]*/vod/(?:type|show)/id/(\d+)[^"]*"[^>]*>(.*?)</a>',
                                     html, re.S):
                    name = re.sub(r"<[^>]+>", "", m.group(2)).strip()
                    if name:
                        pairs.append((m.group(1), name))
            if pairs:
                break
        clean, seen = [], set()
        for rid, name in pairs:
            name = name.replace("\xa0", "").replace("&nbsp;", "").strip()
            if not name or name.startswith(_CAT_SKIP_PREFIX) or (rid, name) in seen:
                continue
            seen.add((rid, name))
            clean.append((rid, name))
        if clean:
            tmap = {}
            for std, aliases in CAT_ALIASES.items():
                for rid, name in clean:  # 页面顺序，首个命中优先
                    if any(a in name for a in aliases):
                        tmap.setdefault(std, rid)
                        break
            if not tmap:
                # 分类名被混淆（虎斑的风花雪月 / 快映的梅兰竹菊）：按惯例 1/2/3/4=电影/剧集/综艺/动漫
                ids = {rid for rid, _ in clean}
                if {"1", "2", "3", "4"} <= ids:
                    tmap = {"1": "1", "2": "2", "3": "3", "4": "4"}
    except Exception:
        tmap = None
    site["_typemap"] = tmap
    return tmap


def resolve_webshare_cat(site, std_id):
    """标准分类 id → 该站真实 id；None 表示该站无此分类（宁缺毋错，不再错显）"""
    tmap = webshare_type_map(site)
    if tmap is None:
        return str(std_id)  # 探测失败，退回旧行为
    return tmap.get(str(std_id))


def maccms_category_url(site, cat_id, pg, extend):
    extend = extend or {}
    cls = quote(extend.get("class", "") or "")
    area = quote(extend.get("area", "") or "")
    year = extend.get("year", "") or ""
    by = extend.get("by", "") or ""
    if site["type"] == "wogg":
        # 标准 vodshow 位序：id-area-by-class-lang-letter-level-page-year
        return f"{site['url']}/vodshow/{cat_id}-{area}-{by}-{cls}-----{pg}---{year}.html"
    if cls or area or year or by:
        # 苹果CMS 命名段路由，空段省略（实测有效），规范顺序 area/by/class/id/page/year
        u = f"{site['url']}/index.php/vod/show"
        if area:
            u += f"/area/{area}"
        if by:
            u += f"/by/{by}"
        if cls:
            u += f"/class/{cls}"
        u += f"/id/{cat_id}/page/{pg}"
        if year:
            u += f"/year/{year}"
        return u + ".html"
    return f"{site['url']}/index.php/vod/show/id/{cat_id}/page/{pg}.html"


def maccms_parse_list(site, html):
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods = []
    for item in soup.select(".module-item"):
        link = item.select_one(".module-item-pic a") or item.select_one("a")
        if link is None and item.name == "a" and item.get("href"):
            link = item  # 花卷等模板：.module-item 直接挂在 <a> 上
        title = item.select_one(".module-item-title") or item.select_one(".module-poster-item-title")
        pic = item.select_one(".module-item-pic img") or item.select_one("img")
        remark = item.select_one(".module-item-text") or item.select_one(".module-item-note")
        if link and (title or link.get("title")):
            vods.append({
                "vod_id": _to_detail_url(_abs(site["url"], link.get("href", ""))),
                "vod_name": (title.get_text(strip=True) if title else "") or link.get("title", ""),
                "vod_pic": (pic.get("data-src") or pic.get("data-original") or pic.get("src")) if pic else "",
                "vod_remarks": remark.get_text(strip=True) if remark else "",
            })
    if not vods:  # wogg 布局差异兜底
        for item in soup.select(".module-card-item, .module-search-item, .module-items .module-item"):
            link = item.select_one("a")
            pic = item.select_one("img")
            if link and link.get("href"):
                name = link.get("title") or (pic.get("alt") if pic else "") or link.get_text(strip=True)
                vods.append({"vod_id": _to_detail_url(_abs(site["url"], link["href"])),
                             "vod_name": name,
                             "vod_pic": (pic.get("data-src") or pic.get("src")) if pic else "",
                             "vod_remarks": ""})
    return vods


def maccms_category(site, tid, pg, extend):
    cat_id = (extend or {}).get("cateId") or maccms_categories(site)[0]["v"]
    if site["type"] == "webshare":
        cat_id = resolve_webshare_cat(site, cat_id)
        if cat_id is None:
            return []  # 该站没有这个分类（如木偶无短剧），不再错显其他内容
    html = http_get(site["session"], maccms_category_url(site, cat_id, pg, extend or {}))
    return maccms_parse_list(site, html)


def maccms_search(site, key, pg):
    if site["type"] == "wogg":
        url = f"{site['url']}/vodsearch/-------------.html?wd={quote(key)}&submit="
        html = http_get(site["session"], url)
        return maccms_parse_list(site, html)
    url = f"{site['url']}/index.php/vod/search/page/{pg}/wd/{quote(key)}.html"
    html = http_get(site["session"], url)
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods = []
    for card in soup.select(".module-search-item"):
        link = card.select_one("a")
        title = card.select_one("h3") or card.select_one(".module-item-title")
        pic = card.select_one("img")
        remark = card.select_one(".video-info-aux") or card.select_one(".module-item-text")
        if link and title:
            vods.append({
                "vod_id": _to_detail_url(_abs(site["url"], link.get("href", ""))),
                "vod_name": title.get_text(strip=True),
                "vod_pic": (pic.get("data-src") or pic.get("src")) if pic else "",
                "vod_remarks": remark.get_text(strip=True) if remark else "",
            })
    if not vods:
        vods = maccms_parse_list(site, html)
    return vods


def maccms_detail_pans(site, detail_url):
    """从详情页提取各网盘分享链接"""
    html = http_get(site["session"], _to_detail_url(detail_url), timeout=10)
    found = {}
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for row in soup.select(".module-row-text"):
            link_elem = row.select_one("[data-clipboard-text]")
            if link_elem:
                url = link_elem.get("data-clipboard-text", "")
                for name, rx in PAN_RES:
                    if rx.search(url):
                        found.setdefault(name, [])
                        if url not in found[name]:
                            found[name].append(url)
    if not found:  # 兜底：整页正则
        found = _extract_pans(html)
    return found, html


# ----- 苹果CMS JSON 接口（首页/分类 API 优先，取不到或分类对不上回退网页） -----
def maccms_api_list(site, cat_id, pg):
    try:
        url = (f"{site['url']}/index.php/ajax/data?mid=1&tid={quote(str(cat_id))}"
               f"&page={pg}&limit=20")
        data = json.loads(http_get(site["session"], url, timeout=8))
    except Exception:
        return [], []
    if not isinstance(data, dict) or str(data.get("code")) not in ("1", "200"):
        return [], []
    items = data.get("list") or []
    vods = []
    for it in items:
        name = (it.get("vod_name") or "").strip()
        if not name:
            continue
        link = it.get("detail_link") or ""
        if not link:
            vid = it.get("vod_id")
            link = f"/index.php/vod/detail/id/{vid}.html" if vid else ""
        if not link:
            continue
        pic = it.get("vod_pic") or ""
        if pic and not pic.startswith("http"):
            pic = _abs(site["url"], pic)
        vods.append({"vod_id": _to_detail_url(_abs(site["url"], link)),
                     "vod_name": name,
                     "vod_pic": pic,
                     "vod_remarks": it.get("vod_remarks") or (it.get("vod_time") or "")[:10]})
    return vods, items


def _maccms_api_match(items, cat_id):
    """接口条目是否真属于该分类：type_id/type_id_1 命中率 >= 90%。
    苹果CMS 的 ajax 接口在部分站会忽略 tid 直接返回全站，这里挡掉。"""
    if len(items) < 3:
        return False
    want = str(cat_id)
    hit = 0
    for it in items:
        if str(it.get("type_id")) == want or str(it.get("type_id_1")) == want:
            hit += 1
    return hit >= len(items) * 0.9


_maccms_category_html = maccms_category


def maccms_category(site, tid, pg, extend):
    """分类：先试 JSON 接口，分类对得上就用；否则回退网页"""
    ext = dict(extend or {})
    cat_id = ext.get("cateId") or maccms_categories(site)[0]["v"]
    if site["type"] == "webshare":
        real = resolve_webshare_cat(site, cat_id)
        if real is None:
            return []
        cache = site.setdefault("_api_ok", {})
        key = str(real)
        if cache.get(key) is not False:
            vods, raw = maccms_api_list(site, real, pg)
            if vods and _maccms_api_match(raw, real):
                cache[key] = True
                return vods
            if pg == 1:
                cache[key] = False
    return _maccms_category_html(site, tid, pg, extend)



# ---------------------------------------------------------------------------
# 配置中心（csp_Config）的网盘账号
# ---------------------------------------------------------------------------
# 影视野的「配置中心」扫码登录后不写数据库，而是把 cookie 明文落到外部存储：
#   jar 里 merge/m/k.b() = new File(Environment.getExternalStorageDirectory(), "TVBox")
#   /sdcard/TVBox/quark_cookie.txt  uc_cookie.txt  baidu.txt  xunlei.txt
#   guangya.txt  cloud189.txt  cloud123.txt  aliyun.txt  bili_cookie.txt  uc_token.txt
# 这些是公共文件，本插件与 jar 同 uid 运行，open() 就能读 —— 不必须是 Java 类。
PAN_CK_FILE = {
    "quark": "quark_cookie.txt",
    "uc": "uc_cookie.txt",
    "uc_token": "uc_token.txt",
    "baidu": "baidu.txt",
    "xunlei": "xunlei.txt",
    "guangya": "guangya.txt",
    "189": "cloud189.txt",
    "123": "cloud123.txt",
    "ali": "aliyun.txt",
    "bili": "bili_cookie.txt",
}

_CFG_DIRS = None


def _app_pkgs():
    """当前 App 包名：Android 11+ 部分机型会把 TVBox 目录放到应用私有路径"""
    out = []
    try:
        with open("/proc/self/cmdline", "rb") as f:
            p = (f.read() or b"").split(b"\x00")[0].decode("utf-8", "ignore").strip()
        if p and "." in p and ":" not in p:
            out.append(p)
    except Exception:
        pass
    for p in list(sys.path)[:24]:
        m = re.search(r"/data/(?:user/\d+|data)/([A-Za-z0-9_.]+)/", str(p))
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def _cfg_dirs():
    global _CFG_DIRS
    if _CFG_DIRS is not None:
        return _CFG_DIRS
    ds = ["/storage/emulated/0/TVBox", "/sdcard/TVBox", "/storage/self/primary/TVBox"]
    for pkg in _app_pkgs():
        ds += [
            "/data/data/%s/files/TVBox" % pkg,
            "/data/user/0/%s/files/TVBox" % pkg,
            "/storage/emulated/0/Android/data/%s/files/TVBox" % pkg,
        ]
    _CFG_DIRS = ds
    return ds


def _clean_cookie(s):
    s = (s or "").strip().strip("\ufeff")
    s = re.sub(r"^\s*(?:cookie|Cookie)\s*[:=]\s*", "", s)
    return s.strip().strip(";").strip()


def _parse_cookie_text(txt):
    """兼容三种存法：纯 cookie 字符串 / 被换行拆开的长串 / JSON（CookieJar 的 a、b、c 字段）"""
    t = (txt or "").strip().lstrip("\ufeff")
    if not t:
        return ""
    if t[0] in "{[":
        try:
            j = json.loads(t)
        except Exception:
            j = None
        if isinstance(j, dict):
            for k in ("cookie", "c", "value", "cookieStr", "cookie_str"):
                v = j.get(k)
                if isinstance(v, str) and v.strip():
                    return _clean_cookie(v)
            return ""
        if isinstance(j, list):
            parts = []
            for x in j:
                if isinstance(x, str):
                    parts.append(x)
                elif isinstance(x, dict):
                    for k in ("cookie", "c", "value"):
                        if isinstance(x.get(k), str) and x[k].strip():
                            parts.append(x[k])
                            break
            return "; ".join(_clean_cookie(p) for p in parts if _clean_cookie(p))
        return ""
    lines = [x.strip() for x in t.replace("\r", "\n").split("\n") if x.strip()]
    if not lines:
        return ""
    # 一律拼回去：cookie 被编辑器/粘贴换行拆开是常态，截断会丢一半字段
    buf = ""
    for x in lines:
        if buf and not buf.endswith(";"):
            buf += ";"
        buf += x
    return _clean_cookie(buf)


def pan_cookie(kind):
    """读配置中心里对应网盘的 cookie，读不到返回空串"""
    name = PAN_CK_FILE.get(kind)
    if not name:
        return ""
    for d in _cfg_dirs():
        p = os.path.join(d, name)
        try:
            if not os.path.isfile(p):
                continue
            with open(p, "rb") as f:
                raw = f.read(1024 * 512)
        except Exception:
            continue
        if not raw:
            continue
        try:
            txt = raw.decode("utf-8-sig")
        except Exception:
            txt = raw.decode("gbk", "ignore")
        ck = _parse_cookie_text(txt)
        if ck:
            return ck
    return ""


# ---------------------------------------------------------------------------
# 单站 Spider
# ---------------------------------------------------------------------------
class Spider(Spider):
    def __init__(self):
        self.site = None
        self.uc = None
        self.quark = None
        self.pan123 = None
        self.proxy = None
        self.accel_on = True
        self.fast_filter = True
        self._play_cache = {}
        self._slow_cache = {}
        self._link_cache = {}
        self._proxy_ok_at = 0

    def getDependence(self):
        return []

    def init(self, extend=""):
        try:
            ext = json.loads(extend) if isinstance(extend, str) and extend else (extend or {})
        except Exception:
            ext = {}
        site = dict(SITE)
        site["session"] = make_session(WOGG_UA if SITE["type"] == "wogg" else MOBILE_UA)
        site["url"] = site["site"][0]
        ck = ext.get(SITE["id"] + "cookie", "")
        if SITE["type"] == "bbs" and ck:
            site["extra_headers"] = {"Cookie": ck}
        self.site = site
        # Cookie 来源：站点「配置」里的字段 → 通用 cookie → 宿主下发的全局配置（配置中心）
        cfg = {}
        for fn in ("getAppYsdConfig", "getYsdConfig", "getConfig", "getSpiderConfig"):
            f = getattr(self, fn, None)
            if not callable(f):
                continue
            try:
                got = f()
            except Exception:
                continue
            if isinstance(got, str):
                try:
                    got = json.loads(got)
                except Exception:
                    got = {}
            if isinstance(got, (dict, list)):
                cfg.update(self._flatten_cfg(got))
        for k in ("ext", "extend"):
            v = getattr(self, k, None)
            if isinstance(v, dict):
                cfg.update(self._flatten_cfg(v))
        def _ck(*names):
            want = [n.lower() for n in names]
            for n in want:
                for src in (ext, cfg):
                    if not isinstance(src, dict):
                        continue
                    for k, v in src.items():
                        if str(k).lower() == n and isinstance(v, str) and v.strip():
                            return v.strip()
            return ""
        # 配置中心（csp_Config）优先：扫码登录后它把 cookie 写成 /sdcard/TVBox/*.txt
        uc_ck = pan_cookie("uc") or _ck("uc_cookie", "uc", "UC", "cookie_uc", "UC_cookie", "cookie")
        qk_ck = pan_cookie("quark") or _ck("quark_cookie", "quark", "夸克", "cookie_quark", "Quark_cookie", "cookie")
        bd_ck = pan_cookie("baidu") or _ck("baidu_cookie", "baidu", "百度", "cookie_baidu", "Baidu_cookie", "bd_cookie")
        self._ck_src = {"uc": bool(uc_ck), "quark": bool(qk_ck), "baidu": bool(bd_ck)}
        self.uc = UCDrive(uc_ck)
        self.quark = QuarkDrive(qk_ck)
        self.baidu = BaiduDrive(bd_ck)
        self.pan123 = Pan123()
        self.proxy = LocalStreamProxy.instance()
        self.accel_on = str(ext.get("accel", "1")).strip().lower() not in ("0", "false", "no", "off")
        try:
            self.proxy.thread = max(1, min(128, int(ext.get("accel_thread", "96") or 96)))
        except Exception:
            self.proxy.thread = 96
        self.fast_filter = str(ext.get("fast", "1")) == "1"
        self._play_cache = {}
        self._slow_cache = {}
        self._link_cache = {}
        self._proxy_ok_at = 0
        self._api_cache = {}
        self._xfer_cache = {}
        self._title_cache = {}

    @staticmethod
    def _flatten_cfg(obj, out=None, depth=0):
        """配置中心/宿主下发的配置常常套好几层（{config:{...}}），递归摊平成 {键: 字符串}"""
        if out is None:
            out = {}
        if depth > 5 or obj is None:
            return out
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, str):
                    out.setdefault(str(k), v)
                elif isinstance(v, (dict, list)):
                    Spider._flatten_cfg(v, out, depth + 1)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                Spider._flatten_cfg(v, out, depth + 1)
        return out

    def getName(self):
        return SITE["name"]

    # ================= 数据源：许搜公开资源 API =================
    API = "https://zjsc.jnnsou.com/api/resources.php"
    SITE_URL = "https://xusou.cn"

    def _api_get(self, params, ttl=300):
        """带缓存的 GET（JSON）。同一个词反复翻页不重复打接口。"""
        key = json.dumps(params, sort_keys=True, ensure_ascii=False)
        ent = getattr(self, "_api_cache", {}).get(key)
        if ent and time.time() - ent[1] < ttl:
            return ent[0]
        data = {}
        try:
            r = requests.get(self.API, params=params, timeout=15, headers={
                "User-Agent": MOBILE_UA, "Referer": self.SITE_URL + "/",
                "Accept": "application/json, text/plain, */*"})
            data = r.json()
        except Exception:
            data = {}
        if not hasattr(self, "_api_cache"):
            self._api_cache = {}
        self._api_cache[key] = (data, time.time())
        return data

    @staticmethod
    def _api_items(data):
        """listing 接口有时返回 list，有时返回 {resources:[...]}，统一成 list。"""
        if not isinstance(data, dict):
            return []
        d = data.get("data")
        if isinstance(d, list):
            return d
        if isinstance(d, dict):
            return d.get("resources") or []
        return []

    @staticmethod
    def _links_dict(it):
        """links 可能是 {quark:{url}} 也可能是 [{disk_type,url}]，统一成 {类型: url}。"""
        links = it.get("links")
        out = {}
        if isinstance(links, dict):
            for k, v in links.items():
                if isinstance(v, dict) and v.get("url"):
                    out[k] = v["url"]
                elif isinstance(v, str) and v:
                    out[k] = v
        elif isinstance(links, list):
            for v in links:
                if isinstance(v, dict) and v.get("url") and v.get("disk_type"):
                    out[v["disk_type"]] = v["url"]
        return out

    def _clean_name(self, s):
        return clean_title(s)

    def _home_html(self):
        """官网首页 HTML（版块列表是服务端直出的，自带海报，缓存 15 分钟）"""
        ent = getattr(self, "_home_ent", None)
        if ent and time.time() - ent[1] < 900:
            return ent[0]
        h = ""
        try:
            r = requests.get(self.SITE_URL + "/", timeout=12, headers={
                "User-Agent": PC_UA, "Referer": self.SITE_URL + "/"})
            h = r.text or ""
        except Exception:
            h = ""
        self._home_ent = (h, time.time())
        return h

    def _home_blocks(self):
        """解析首页五个版块 -> {"电视剧": [{"t": 剧名, "pic": 海报}, ...]}"""
        ent = getattr(self, "_blk_ent", None)
        if ent and time.time() - ent[1] < 900:
            return ent[0]
        out = {}
        h = self._home_html()
        for b in (re.split(r'<div class="block">', h)[1:] if h else []):
            m = re.search(r'<div class="nav">\s*([^<]{1,12})', b)
            nav = (m.group(1).strip() if m else "")
            if not nav:
                continue
            items, seen = [], set()
            for a in re.finditer(
                    r'<a\s+href="/s/([^"]+?)\.html"[\s\S]{0,800}?<img src="([^"]+)"[\s\S]{0,600}?<p>([^<]+)</p>', b):
                pic = a.group(2).replace("&amp;", "&").strip()
                t = clean_title(a.group(3)) or a.group(3).strip()
                if not t or t in seen:
                    continue
                seen.add(t)
                items.append({"t": t, "pic": pic})
            if items:
                out[nav] = items
        self._blk_ent = (out, time.time())
        return out

    def _pic_map(self):
        """剧名 -> 海报（首页版块合计约 80 张，用于给 API 列表补图）"""
        m = getattr(self, "_pics", None)
        if isinstance(m, dict):
            return m
        m = {}
        for items in (self._home_blocks() or {}).values():
            for it in items:
                m.setdefault(it["t"], it["pic"])
        self._pics = m
        return m

    def _vod_home(self, it):
        """首页版块项 -> vod（无 id，按名字在详情里找资源）"""
        name, pic = it.get("t") or "", it.get("pic") or ""
        # 只编码剧名（海报 URL 太长，塞进 vod_id 会被部分客户端截断）
        enc = base64.urlsafe_b64encode(name.encode("utf-8")).decode("utf-8").rstrip("=")
        vid = "xusou@q" + enc
        try:
            self._title_cache[vid] = name
        except Exception:
            pass
        return {"vod_id": vid, "vod_name": name, "vod_pic": pic, "vod_remarks": ""}

    def _vod_from_item(self, it):
        lk = self._links_dict(it)
        mark = ""
        for k, label in (("quark", "夸克"), ("uc", "UC"), ("123", "123"), ("xunlei", "迅雷"), ("baidu", "百度")):
            if lk.get(k):
                mark = label
                break
        name = clean_title(it.get("canonical_name") or it.get("name") or "")
        vid = "xusou@i%s" % it.get("id")
        try:
            self._title_cache[vid] = name
        except Exception:
            pass
        return {"vod_id": vid, "vod_name": name,
                "vod_pic": (self._pic_map() or {}).get(name, ""),
                "vod_remarks": mark}

    # ---------- 首页 / 分类 ----------
    def homeContent(self, filter):
        classes = [{"type_id": "daily", "type_name": "每日更新"}]
        for tid, nm in HOME_CATS:
            classes.append({"type_id": tid, "type_name": nm})
        classes += [{"type_id": "tv", "type_name": "剧集大全"},
                    {"type_id": "movie", "type_name": "电影大全"},
                    {"type_id": "other", "type_name": "其他资源"}]
        res = {"class": classes}
        if filter:
            res["filters"] = {"daily": [{"key": "days", "name": "范围", "value": [
                {"n": "1天", "v": "1"}, {"n": "3天", "v": "3"},
                {"n": "7天", "v": "7"}, {"n": "30天", "v": "30"}]}]}
        return res

    def homeVideoContent(self):
        """首页推荐：直接用官网版块（海报齐全），不足时用 API 补齐"""
        blocks = self._home_blocks() or {}
        vods, seen = [], set()
        for _tid, nm in HOME_CATS:
            for it in (blocks.get(nm) or [])[:8]:
                if it["t"] in seen:
                    continue
                seen.add(it["t"])
                vods.append(self._vod_home(it))
        if len(vods) < 12:
            for i in self._api_items(self._api_get({"recent": 3}, ttl=600)):
                if self._has_free(self._links_dict(i)):
                    vods.append(self._vod_from_item(i))
        return {"list": vods[:30]}

    @staticmethod
    def _has_free(lk):
        """只要有网盘链接就保留 —— 许搜给几种网盘，线路里就显示几种"""
        return bool(lk)

    def _api_cat(self, tid, pg):
        pg = max(1, int(pg or 1))
        data = self._api_get({"all": 1, "type": tid, "page": pg, "per_page": 30}, ttl=300)
        vods = [self._vod_from_item(i) for i in self._api_items(data) if self._has_free(self._links_dict(i))]
        return {"list": vods, "page": pg,
                "pagecount": pg + 1 if len(vods) >= 30 else pg,
                "limit": 30, "total": 999999}

    def categoryContent(self, tid, pg, filter, extend):
        tid = str(tid)
        pg = int(pg or 1)
        if tid == "daily":
            try:
                days = int((extend or {}).get("days") or 3)
            except Exception:
                days = 3
            items = self._api_items(self._api_get({"recent": min(30, max(1, days))}, ttl=600))
            vods = [self._vod_from_item(i) for i in items if self._has_free(self._links_dict(i))]
            return {"list": vods, "page": 1, "pagecount": 1, "limit": len(vods), "total": len(vods)}
        nm = HOME_CAT_MAP.get(tid)
        if nm:
            items = (self._home_blocks() or {}).get(nm) or []
            if pg == 1 and items:
                vods = [self._vod_home(x) for x in items]
                return {"list": vods, "page": 1, "pagecount": 1, "limit": len(vods), "total": len(vods)}
            # 官网版块只有 16 部；电视剧/电影第 2 页起退回 API 继续翻，其余到这就没了
            if tid == "dianshiju":
                return self._api_cat("tv", pg - 1)
            if tid == "dianying":
                return self._api_cat("movie", pg - 1)
            return {"list": [], "page": pg, "pagecount": pg, "limit": 0, "total": 0}
        return self._api_cat(tid, pg)

    # ---------- 搜索 ----------
    def _sse_search(self, key, is_type, deadline=2.5):
        """全网搜兜底：SSE 返回加密 token，详情时再用 save_url 换真实链接。"""
        out = []
        try:
            with requests.get(self.SITE_URL + "/api/other/web_search",
                              params={"title": key, "is_type": str(is_type)},
                              headers={"User-Agent": MOBILE_UA, "Referer": self.SITE_URL + "/",
                                       "Accept": "text/event-stream"},
                              stream=True, timeout=(4, 3)) as r:
                t0 = time.time()
                for raw in r.iter_lines(decode_unicode=True):
                    if time.time() - t0 > deadline:
                        break
                    if not raw or not raw.startswith("data:"):
                        continue
                    body = raw[5:].strip()
                    if "[DONE]" in body:
                        break
                    if not body:
                        continue
                    try:
                        d = json.loads(body)
                    except Exception:
                        continue
                    tok = d.get("url") or ""
                    title = d.get("title") or ""
                    if not tok or not title:
                        continue
                    out.append((tok, title, d.get("line_name") or ""))
        except Exception:
            pass
        return out

    def searchContent(self, key, quick, pg="1"):
        seen, vods = set(), []
        # 1) 官方资源库：自带真实夸克链接，点开就能播
        data = self._api_get({"search": key, "page": 1, "per_page": 50}, ttl=120)
        for it in self._api_items(data):
            lk = self._links_dict(it)
            if not (lk.get("quark") or lk.get("uc")):
                continue
            v = self._vod_from_item(it)
            if not v["vod_name"] or v["vod_name"] in seen:
                continue
            seen.add(v["vod_name"])
            vods.append(v)
        # 说明：全网搜（SSE）实测首字节要 4~5 秒且结果仍需服务端转存，
        # 这里直接不用，只走官方资源库（0.2s 出结果、链接真实可直接播）。
        return {"list": vods[:80]}

    # ---------- 详情 ----------
    def _transfer(self, tok, title=""):
        """把全网搜的加密 token 换成真实分享链接（服务端临时转存，带缓存）。"""
        ent = getattr(self, "_xfer_cache", {}).get(tok)
        if ent and time.time() - ent[1] < 1800:
            return ent[0]
        url = ""
        try:
            r = requests.post(self.SITE_URL + "/api/other/save_url",
                              json={"url": quote(tok, safe=""), "title": title},
                              headers={"User-Agent": MOBILE_UA, "Content-Type": "application/json",
                                       "Referer": self.SITE_URL + "/s/" + quote(title or "")},
                              timeout=35)
            d = r.json()
            url = ((d.get("data") or {}).get("url") or "") if isinstance(d, dict) else ""
        except Exception:
            url = ""
        if not hasattr(self, "_xfer_cache"):
            self._xfer_cache = {}
        self._xfer_cache[tok] = (url, time.time())
        return url

    def detailContent(self, array):
        if not array:
            return {"list": []}
        vid = str(array[0])
        body = vid.split("@", 1)[-1] if "@" in vid else vid
        title = (getattr(self, "_title_cache", {}) or {}).get(vid, "")
        pans, content = {}, ""

        if body.startswith("q"):
            # 首页版块项只有名字没有 id：先查官方资源库，查不到再走全网搜转存
            try:
                name = base64.urlsafe_b64decode(
                    body[1:] + "=" * (-len(body[1:]) % 4)).decode("utf-8")
                pic = (self._pic_map() or {}).get(name, "")
            except Exception:
                name, pic = title, ""
            name = name or title
            title = title or name
            it = self._find_item(name)
            if it:
                lk = self._links_dict(it)
                if lk.get("quark"):
                    pans["夸克"] = [lk["quark"]]
                if lk.get("uc"):
                    pans["UC"] = [lk["uc"]]
                if lk.get("123"):
                    pans["123"] = [lk["123"]]
                if lk.get("baidu"):
                    pans["百度"] = [lk["baidu"]]
                self._fill_extra(pans, lk)
                content = "资源更新：%s\n来源：许搜（%s）" % (it.get("updated_at") or "-", self.SITE_URL)
            else:
                hit = self._sse_pick(name)
                if hit:
                    url = self._transfer(hit[0], hit[1])
                    if "pan.quark.cn" in url:
                        pans["夸克"] = [url]
                    elif "drive.uc.cn" in url:
                        pans["UC"] = [url]
                content = "来源：许搜全网搜（%s）" % self.SITE_URL
            if not pans:
                return {"list": [{"vod_id": vid, "vod_name": title or name, "vod_pic": pic,
                                  "vod_play_from": "提示",
                                  "vod_play_url": "该片暂无可用网盘线路，返回换一部试试$none"}]}
            return {"list": [self._build_vod(vid, title or name, pic, content, pans)]}

        if body.startswith("i"):
            rid = body[1:]
            d = self._api_get({"id": rid}, ttl=3600)
            it = d.get("data") if isinstance(d, dict) and isinstance(d.get("data"), dict) else {}
            if it:
                title = title or it.get("name") or it.get("canonical_name") or ""
                lk = self._links_dict(it)
                if lk.get("quark"):
                    pans["夸克"] = [lk["quark"]]
                if lk.get("uc"):
                    pans["UC"] = [lk["uc"]]
                if lk.get("123"):
                    pans["123"] = [lk["123"]]
                if lk.get("baidu"):
                    pans["百度"] = [lk["baidu"]]
                self._fill_extra(pans, lk)
                content = "资源更新：%s\n来源：许搜（%s）" % (it.get("updated_at") or "-", self.SITE_URL)
        else:
            # t0@<b64token> / t3@<b64token>
            try:
                tpart, enc = body[1:].split("@", 1)
                tok = base64.urlsafe_b64decode(enc + "=" * (-len(enc) % 4)).decode("utf-8")
            except Exception:
                tpart, tok = "0", ""
            if tok:
                url = self._transfer(tok, title)
                if "pan.quark.cn" in url:
                    pans["夸克"] = [url]
                elif "drive.uc.cn" in url:
                    pans["UC"] = [url]
                elif "123" in url:
                    pans["123"] = [url]
                content = "资源取出：%s\n来源：许搜全网搜" % (url or "失败")

        if not pans:
            return {"list": [{"vod_id": vid, "vod_name": title or "许搜资源", "vod_pic": "",
                              "vod_play_from": "提示",
                              "vod_play_url": "该资源暂无夸克/UC 免登线路（可能只有百度盘）$none"}]}
        return {"list": [self._build_vod(vid, title or "许搜资源", "", content, pans)]}

    def _find_item(self, name):
        """在官方资源库里按剧名找一条带夸克/UC 的记录（精确优先，其次包含）"""
        if not name:
            return None
        d = self._api_get({"search": name, "page": 1, "per_page": 20}, ttl=1800)
        items = [i for i in self._api_items(d) if self._has_free(self._links_dict(i))]
        if not items:
            return None
        for i in items:
            if clean_title(i.get("canonical_name") or i.get("name") or "") == name:
                return i
        for i in items:
            cn = clean_title(i.get("canonical_name") or i.get("name") or "")
            if cn and (name in cn or cn in name):
                return i
        return None

    def _sse_pick(self, name):
        """全网搜兜底：挑标题最接近的一条（短剧/综艺多在这个池子里）"""
        try:
            for tok, ttl2, _line in self._sse_search(name, 0, deadline=4.0):
                if name and (name in ttl2 or ttl2 in name):
                    return tok, ttl2
        except Exception:
            pass
        return None

    def _vod_pan_links(self, real_id):
        ent = self._link_cache.get(real_id)
        if ent and time.time() - ent[1] < 1800:
            return ent[0]
        try:
            pans, _ = maccms_detail_pans(self.site, real_id)
            links = {"UC": pans.get("UC") or [], "夸克": pans.get("夸克") or []}
        except Exception:
            links = {"UC": [], "夸克": []}
        self._link_cache[real_id] = (links, time.time())
        return links

    def _uc_playable(self, url):
        """强检测：分享未过期 + 能匿名展开出视频 + 匿名直链可取 + CDN 头探测可连。
        可播缓存 6h；不可播只缓存 10 分钟（防网络抖动误杀后长期消失）"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.uc.list_videos(url, limit=1)
            if items:
                it = items[0]
                dl = self.uc.download_url_anon(it["pwd_id"], it["fid"], it["share_fid_token"])
                ok = bool(dl) and self.uc.stream_alive(dl)
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _quark_playable(self, url):
        """夸克强检测（与 UC 完全对称）：分享未过期 + 匿名展开出视频 + 匿名直链可取 + CDN 头探测可连。
        可播缓存 6h；不可播只缓存 10 分钟（防网络抖动误杀后长期消失）"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.quark.list_videos(url, limit=1)
            if items:
                it = items[0]
                dl = self.quark.download_url_anon(it["pwd_id"], it["fid"], it["share_fid_token"])
                # 不再多跑一次 CDN 头探测：播放时代理有 412 自愈刷新兜底，这里省 ~0.5-1s/候选
                ok = bool(dl)
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _playable(self, url, kind):
        """按网盘类型走对应的强检测"""
        return self._quark_playable(url) if kind == "夸克" else self._uc_playable(url)


    def _verify_pan(self, vods, check_play=True, kinds=("UC",)):
        """只留带（UC/夸克）免登链接的条目；check_play 时进一步验证分享未过期能播"""
        def work(v):
            all_links = self._vod_pan_links(v["vod_id"])
            links = []
            for k in kinds:
                links += all_links.get(k) or []
            if not links:
                return False
            if not check_play:
                return True
            for k in kinds:
                for u in (all_links.get(k) or [])[:2]:
                    if self._playable(u, k):
                        return True
            return False
        with ThreadPoolExecutor(max_workers=16) as ex:
            keep = list(ex.map(work, vods))
        return [v for v, k in zip(vods, keep) if k]


    def isVideoFormat(self, url):
        return url.lower().endswith(VIDEO_EXT)

    def manualVideoCheck(self):
        return False

    def localProxy(self, params):
        return []


    # ---------- 选集显示名：跟随剧名 + 集数 + 清晰度 + 文件大小 ----------
    @staticmethod
    def _fmt_size(sz):
        try:
            sz = int(sz or 0)
        except Exception:
            sz = 0
        if sz >= 1073741824:
            return f"{sz / 1073741824:.1f}G"
        if sz > 0:
            return f"{sz / 1048576:.0f}M"
        return ""

    _EP_NUM_RES = [
        re.compile(r"[Ss]\d{1,2}[Ee](\d{1,3})"),      # S01E06
        re.compile(r"\b[Ee][Pp]?(\d{1,3})\b"),        # E06 / EP06
        re.compile(r"第\s*(\d{1,3})\s*[集期话回]"),     # 第6集
        re.compile(r"^(\d{1,3})[ ._\-]"),             # 01 4K / 06.xxx
        re.compile(r"\[(\d{1,3})\]"),                 # [06]
    ]

    def _ep_suffix(self, fname, size=0, name=""):
        """剧集显示名后缀：清晰度 + 体积（" 1080p · 1.2G"）；名字里已有清晰度就不重复加"""
        base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip() or ""
        mq = re.search(r"4320p|2160p|1080p|720p|[48][Kk]", base)
        q = ""
        if mq:
            q = {"2160P": "4K", "4320P": "8K"}.get(mq.group(0).upper(), mq.group(0))
        sfx = (" " + q) if (q and q not in (name or "")) else ""
        sz = self._fmt_size(size)
        if sz:
            sfx += f" · {sz}"
        me = re.search(r"\.([a-zA-Z0-9]{2,4})$", (fname or "").strip())
        if me:
            sfx += f" · {me.group(1).upper()}"     # 文件格式上屏（MKV/MP4…）
        return sfx

    def _ep_display(self, title, fname, idx, size=0, num=None):
        """选集上屏名 = 网盘原名 + 文件体积 + 格式（如 "xxx 01 · 1.2G · MP4"）。
        ★ 按用户要求展示网盘原名，同时带上大小和格式；num 参数保留兼容调用方。"""
        raw = (fname or "").strip()
        m = re.search(r"\.(mp4|mkv|avi|ts|m2ts|flv|wmv|mov|rmvb|rm|webm|m4v|mpg|mpeg|iso|m3u8)$", raw, re.I)
        ext = m.group(1).upper() if m else ""
        base = raw[:m.start()] if m else raw
        sz = self._fmt_size(size)
        parts = [base or str(idx)]
        if sz:
            parts.append(sz)
        if ext:
            parts.append(ext)
        return " · ".join(parts)

    def _ep_num(self, fname, idx):
        """从文件名认集数；认不出按序号（统一"第NN集"）"""
        base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip() or ""
        for rx in self._EP_NUM_RES:
            m = rx.search(base)
            if m:
                return int(m.group(1))
        return idx

    PAN_LABEL = {
        "115": "115", "xunlei": "迅雷", "tianyi": "天翼", "cloud189": "天翼",
        "aliyun": "阿里", "ali": "阿里", "mobile": "移动", "yun139": "移动",
        "guangya": "光鸭", "uc": "UC", "quark": "夸克", "baidu": "百度", "123": "123",
    }

    def _fill_extra(self, pans, lk):
        """UC/夸克/123/百度 之外的网盘（115、迅雷、天翼、阿里、移动…）也记下来，
        线路里照样显示 —— 用户要的是"许搜给几种就出几条"，能不能播另外提示。"""
        known = {"quark", "uc", "123", "baidu"}
        extra = pans.setdefault("__extra", [])
        for k, url in (lk or {}).items():
            if k in known or not url:
                continue
            lab = self.PAN_LABEL.get(k, k)
            if (lab, url) not in extra:
                extra.append((lab, url))

    def _build_vod(self, vod_id, title, pic, content, pans):
        uc_lines, quark_lines, p123_lines = [], [], []
        uc_ref = []          # 主 UC 线路的【集号】序列（夸克线路按它对齐显示）
        # UC 展开（全部链接，后面按集数排序，剧情更全的排最前）
        for link in pans.get("UC", []):
            try:
                items = self.uc.list_videos(link, limit=500)
            except Exception:
                items = []
            items = sorted(items, key=lambda x: (self._ep_num(x.get("file_name"), 10 ** 6), x.get("file_name") or ""))
            if items:
                eps = [f"{self._ep_display(title, it['file_name'], i + 1, it.get('size'))}$"
                       f"{it['file_name']}__{it['fid']}+{it['pwd_id']}+{it['share_fid_token']}"
                       for i, it in enumerate(items)]
                uc_lines.append((len(eps), "#".join(eps)))
                nums = [self._ep_num(it["file_name"], i + 1) for i, it in enumerate(items)]
                if len(nums) > len(uc_ref):
                    uc_ref = nums
        # 夸克展开（免登直链，与 UC 同构）
        # ★ 显示名跟 UC 主线路【逐集对齐】：集号用 UC 的（"第01集"这种），
        #   清晰度/体积用夸克自己文件的（两条线路在 App 里看起来一模一样，只差体积）
        for link in pans.get("夸克", []):
            try:
                items = self.quark.list_videos(link, limit=500)
            except Exception:
                items = []
            items = sorted(items, key=lambda x: (self._ep_num(x.get("file_name"), 10 ** 6), x.get("file_name") or ""))
            if items:
                eps = []
                for i, it in enumerate(items):
                    num = uc_ref[i] if i < len(uc_ref) else self._ep_num(it["file_name"], i + 1)
                    lb = self._ep_display(title, it["file_name"], i + 1, it.get("size"), num=num)
                    eps.append(f"{lb}$Q~{it['file_name']}__{it['fid']}+{it['pwd_id']}"
                               f"+{it['share_fid_token']}")
                quark_lines.append((len(eps), "#".join(eps)))
        # 123 展开（免登直链）
        for link in pans.get("123", []):
            try:
                items = self.pan123.list_videos(link)
            except Exception:
                items = []
            if items:
                eps = []
                for i, it in enumerate(items):
                    pid = (f"{it['file_name']}__{it['file_id']}+{it['etag']}+{it['s3key']}"
                           f"+{it['size']}+{quote(it['download_url'], safe='')}")
                    eps.append(f"{self._ep_display(title, it['file_name'], i + 1, it.get('size'))}${pid}")
                p123_lines.append((len(eps), "#".join(eps)))
        # 百度（匿名只能列目录；直链要登录 cookie，没填也能先看到线路）
        bd_lines = []
        for link in pans.get("百度", []):
            try:
                items = self.baidu.list_videos(link, limit=300)
            except Exception:
                items = []
            items = sorted(items, key=lambda x: (self._ep_num(x.get("file_name"), 10 ** 6), x.get("file_name") or ""))
            if items:
                eps = []
                for i, it in enumerate(items):
                    eps.append("%s$B~%s+%s+%s+%s+%s" % (
                        self._ep_display(title, it["file_name"], i + 1, it.get("size")),
                        it["fid"], it["shareid"], it["uk"], it["surl"], it.get("pwd") or ""))
                bd_lines.append((len(eps), "#".join(eps)))
        play_from, play_url = [], []
        # 集数多的线路排前面（剧情更全），线路名带集数
        for i, (cnt, urls) in enumerate(sorted(uc_lines, key=lambda x: -x[0])):
            play_from.append(f"UC无限{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(quark_lines, key=lambda x: -x[0])):
            play_from.append(f"夸克无限{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(p123_lines, key=lambda x: -x[0])):
            play_from.append(f"123云盘{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(bd_lines, key=lambda x: -x[0])):
            play_from.append(f"百度网盘{cnt}集#{i + 1}")
            play_url.append(urls)
        # 其余网盘（115/迅雷/天翼/阿里/移动/光鸭…）：整条分享出一条线路，
        # 点击时给准确提示（这些要账号，jar 里也是走配置中心的 cookie）
        for lab, link in pans.get("__extra", []):
            play_from.append("%s（整条）" % lab)
            play_url.append("整条分享$R~%s~%s" % (lab, quote(link, safe="")))
        if not play_from:
            play_from, play_url = ["提示"], ["UC/夸克/123分享已失效（或仅有百度等需登录网盘），请返回换一条$none"]
        return {"vod_id": vod_id, "vod_name": title, "vod_pic": pic, "vod_content": content,
                "vod_play_from": "$$$".join(play_from), "vod_play_url": "$$$".join(play_url)}

    # ---------- 播放：夸克（直链 + 单连接限速加速） ----------
    def _slow_link(self, url, headers, probe=98304, budget=0.35):
        """探这条直链是不是被限速：96KB 用时 > 0.35s 即视为慢（游客直链约 1s）
        ★ 判定结果缓存 30 分钟：否则 CDN 缓存命中会让第二次探测变快、误判成"不慢"，
          于是播放器又拿到裸直链（还是 0.1MB/s），等于加速时有时无。"""
        ent = self._slow_cache.get(url)
        if ent and time.time() - ent[1] < 1800:
            return ent[0]
        slow = True   # 默认按"慢"处理：探测失败/异常状态时走代理更稳，裸直链 0.1MB/s 必卡死
        try:
            h = dict(headers)
            h["Range"] = "bytes=0-%d" % (probe - 1)
            t0 = time.time()
            r = requests.get(url, headers=h, stream=True, timeout=(6, 10))
            if r.status_code not in (200, 206):
                # 403/412 等错误页会瞬间"下载"完；不判状态码会被误当成快链，把坏裸链给播放器
                try:
                    r.close()
                except Exception:
                    pass
            else:
                got = 0
                for c in r.iter_content(32768):
                    if not c:
                        continue
                    got += len(c)
                    if got >= probe:
                        break
                try:
                    r.close()
                except Exception:
                    pass
                slow = got > 0 and (time.time() - t0) > budget
        except Exception:
            pass
        self._slow_cache[url] = (slow, time.time())
        return slow

    def _proxy_alive(self, sid, timeout=5):
        """本地代理自检：走一遍 /probe/<sid>，不通就不把代理地址给播放器。
        代理是本机无状态服务，自检通过后 5 分钟内直接信任——否则每换一集都白等一次回源探测"""
        if time.time() - getattr(self, "_proxy_ok_at", 0) < 300:
            return True
        try:
            url = "%s/probe/%s" % (self.proxy.base_url(), sid)
            s = requests.Session()
            s.trust_env = False          # 别走系统代理
            r = s.get(url, timeout=timeout, stream=True)
            ok = r.status_code == 200
            try:
                r.close()
            except Exception:
                pass
            if ok:
                self._proxy_ok_at = time.time()
            return ok
        except Exception:
            return False

    def _uc_fresh_link(self, pwd_id, fid, fid_token=""):
        """拿一条当前匿名会话有效的 UC 直链 + 请求头 => (url, headers)。
        fid_token 与匿名会话绑定，失效时重新列一次分享换新的"""
        rst = {}
        try:
            rst = self.uc.play_anonymous(pwd_id, fid, fid_token) or {}
        except Exception:
            rst = {}
        url = rst.get("url") or ""
        if not url:
            try:
                for it in self.uc.list_videos("https://drive.uc.cn/s/%s" % pwd_id, limit=300):
                    if it.get("fid") == fid:
                        rst = self.uc.play_anonymous(pwd_id, fid, it.get("share_fid_token") or "") or {}
                        break
            except Exception:
                rst = {}
            url = rst.get("url") or ""
        return url, (rst.get("header") or {})

    def _uc_play(self, pwd_id, fid, fid_token=""):
        """UC 免登播放：裸直链同样被限在 ~0.1MB/s，慢就改走本地并发代理。
        ★ 匿名会话会过期（CDN 412），给代理挂刷新回调自动换新直链续播"""
        url, headers = self._uc_fresh_link(pwd_id, fid, fid_token)
        if not url:
            return {"parse": 0, "url": "", "header": self._headers()}
        direct = {"parse": 0, "url": url, "header": headers}
        if not self.accel_on:
            return direct
        try:
            if self.uc.cookie and not self._slow_link(url, headers):
                return direct              # 本来就快，别多绕一层
            refresh = lambda: self._uc_fresh_link(pwd_id, fid)
            sid = self.proxy.register(url, headers, 0, refresh=refresh)
            if not sid:
                return direct
            if not self._proxy_alive(sid):
                return direct
            return {"parse": 0, "url": "%s/s/%s" % (self.proxy.base_url(), sid),
                    "header": {"User-Agent": PC_UA}}
        except Exception:
            return direct

    def _quark_fresh_link(self, pwd_id, fid, fid_token=None):
        """拿一条【当前匿名会话有效】的夸克直链 + 对应请求头 => (url, headers, size)。
        不给 fid_token（或已失效）时自动重列分享换新 token——实测分享 token 与匿名会话绑定，
        会话轮换后旧 token 必 403(41020)，重列是唯一可靠的刷新方式"""
        info = self.quark.download_info(pwd_id, fid, fid_token) if fid_token else {}
        if not info:
            try:
                for it in self.quark.list_videos("https://pan.quark.cn/s/%s" % pwd_id, limit=300):
                    if it.get("fid") == fid:
                        info = self.quark.download_info(pwd_id, fid, it["share_fid_token"])
                        break
            except Exception:
                pass
        dl = (info or {}).get("url") or ""
        if not dl:
            return "", {}, 0
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity",
             "Referer": "https://pan.quark.cn"}
        ck = self.quark.cookie_header()
        if ck:
            h["Cookie"] = ck
        return dl, h, int((info or {}).get("size") or 0)

    def _quark_play(self, pwd_id, fid, fid_token):
        """夸克免登播放：拿直链 → 判是否被限速 → 慢则改走本地并发代理（多连接叠加限速）
        ★ 夸克游客直链实测单连接恒定 0.10MB/s，12 连接 ≈ 1.2MB/s（对齐 jar 的 thread/chunksize 方案）
        ★ share_fid_token 与匿名会话绑定：会话换了/过期了会 403(41020)，
           这里自动重新列一次分享拿新的 token 再试
        ★ 任何异常或代理自检不过都回退裸直链，保证至少能播"""
        dl, headers, size = self._quark_fresh_link(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "msg": "夸克直链获取失败，请重试或换集"}
        direct = {"parse": 0, "url": dl, "header": headers}
        if not self.accel_on:
            return direct
        try:
            # 游客直链实测恒定 0.10MB/s：无 cookie 时不必每集再探（省 ~1s），直接走并发代理；
            # 配了 quark_cookie（会员）链接快慢不一，才需要探测决定走不走代理
            if self.quark.cookie and not self._slow_link(dl, headers):
                return direct              # 本来就快，别多绕一层
            # ★ 匿名会话 cookie 会过期（CDN 412）：给代理挂刷新回调，
            #   拉块 403/412 时自动重列分享换新直链+新 cookie 续播（否则播放器永远 1Kb/s 转圈）
            refresh = lambda: self._quark_fresh_link(pwd_id, fid)[:2]
            sid = self.proxy.register(dl, headers, size, refresh=refresh)
            if not sid:
                return direct
            if not self._proxy_alive(sid):
                return direct
            return {"parse": 0, "url": "%s/s/%s" % (self.proxy.base_url(), sid),
                    "header": {"User-Agent": PC_UA}}
        except Exception:
            return direct

    # ---------- 播放：UC 三级回退 + 123 直链 ----------
    def _ck_hint(self, kind):
        """游客通道被关时，直接告诉用户去配置中心扫码，而不是含糊的“获取失败”。"""
        ck = self.quark.cookie if kind == "夸克" else self.uc.cookie
        if ck:
            return ""
        return ("%s 已关闭游客直链：请到【配置中心】扫码登录%s账号，"
                "登录后本线路自动可用（不用再改接口）" % (kind, kind))

    def playerContent(self, flag, play_id, vipFlags):
        # 推送直链的三条线路（对齐 jar Push 站）
        if flag == "直连":
            return {"parse": 0, "url": play_id}
        if flag == "嗅探":
            return {"parse": 1, "url": play_id}
        if flag == "解析":
            return {"parse": 2, "jx": 1, "url": play_id}
        if play_id.startswith("http"):
            # 推送的裸分享链接：UC/123 自己展开直接播，其余提示需登录
            if re.search(r"https?://drive\.uc\.cn/s/", play_id):
                try:
                    items = self.uc.list_videos(play_id)
                except Exception:
                    items = []
                if items:
                    it = items[0]
                    return self._uc_play(it["pwd_id"], it["fid"], it["share_fid_token"])
                return {"parse": 0, "msg": "UC分享解析失败，请重试"}
            if re.search(r"https?://pan\.quark\.cn/s/", play_id):
                try:
                    items = self.quark.list_videos(play_id)
                except Exception:
                    items = []
                if items:
                    it = items[0]
                    return self._quark_play(it["pwd_id"], it["fid"], it["share_fid_token"])
                return {"parse": 0, "msg": "夸克分享解析失败，请重试"}
            if Pan123.SHARE_RE.search(play_id):
                try:
                    items = self.pan123.list_videos(play_id)
                    if items and items[0].get("download_url"):
                        return self.pan123.play_direct(items[0]["download_url"])
                except Exception:
                    pass
                return {"parse": 0, "msg": "123分享解析失败，请重试"}
            return {"parse": 0, "msg": "该网盘需登录，暂不支持免登播放"}
        if play_id.endswith(".htm") or "分享$" in flag + play_id or play_id == "none":
            return {"parse": 0, "msg": "该分享解析失败或为需登录网盘，请重试或换线路"}
        if play_id.startswith("R~"):
            # 115/迅雷/天翼/阿里/移动/光鸭：只能给整条分享，播不了要说清原因
            try:
                _, lab, enc = play_id.split("~", 2)
                link = unquote(enc)
            except Exception:
                lab, link = "该网盘", ""
            return {"parse": 0, "msg": (
                "%s 盘没有免登直链：请到【配置中心】扫码登录%s账号后重试，"
                "或改用夸克/UC/百度线路" % (lab, lab))}
        if play_id.startswith("B~"):
            # 百度：fid+shareid+uk+surl+pwd（直链要登录 cookie）
            try:
                fid, shareid, uk, surl, pwd = play_id[2:].split("+", 4)
                dl = self.baidu.download_url(fid, shareid, uk, surl, pwd)
                if dl:
                    return {"parse": 0, "url": dl,
                            "header": {"User-Agent": PC_UA, "Referer": "https://pan.baidu.com/"}}
                if not self.baidu.cookie:
                    return {"parse": 0, "msg": "百度盘已关闭游客直链：请到【配置中心】扫码登录百度账号，或改用夸克线路"}
                return {"parse": 0, "msg": "百度直链没取到（账号可能过期），请到【配置中心】重新扫码登录百度，或改用夸克线路"}
            except Exception as e:
                return {"parse": 0, "msg": f"百度解析失败: {e}"}
        if play_id.startswith("Q~"):
            # 夸克免登：Q~name__fid+pwd_id+fid_token（与 UC 同构，仅前缀区分）
            try:
                rest = play_id[2:]
                head, pwd_id, fid_token = rest.rsplit("+", 2)
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self._quark_play(pwd_id, fid, fid_token)
                if rst.get("url"):
                    return rst
                return {"parse": 0, "msg": self._ck_hint("夸克") or "夸克无限线路获取失败，请重试或换集"}
            except Exception as e:
                return {"parse": 0, "msg": f"夸克解析失败: {e}"}
        parts = play_id.rsplit("+", 4)
        try:
            if len(parts) == 5:  # 123 云盘：name__fileId+etag+s3key+size+download_url
                dl = unquote(parts[4])
                rst = self.pan123.play_direct(dl)
                if rst.get("url"):
                    return rst
                return {"parse": 0, "msg": "123直链获取失败"}
            if len(parts) >= 3:  # UC：name__fid+pwd_id+fid_token —— 无限免登裸直链（同 jar 的 q() 无限分支）
                head, pwd_id, fid_token = parts[0], parts[1], parts[2]
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self._uc_play(pwd_id, fid, fid_token)
                if rst.get("url"):
                    return rst
                return {"parse": 0, "msg": self._ck_hint("UC") or "UC无限线路获取失败，请重试或换集"}
        except Exception as e:
            return {"parse": 0, "msg": f"解析失败: {e}"}
        return {"parse": 0, "msg": "无法识别的播放地址"}

