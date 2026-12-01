#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按北京时间「一天换一个图标」：奇数天图标 A，偶数天图标 B。

起始日 2026-11-30 记为第 1 天（图标 A）。

两个关键点，专治「json 换了但客户端还是旧图」：
1) 图标地址带 ?d=YYYYMMDD，每天地址都不同 —— 客户端、国内加速代理、
   GitHub CDN 的图片缓存全部必然失效，一定重新下载。
2) 工作流每小时跑一次而不是每天一次 —— GitHub 的定时任务经常延迟
   几小时甚至整天跳过，每小时幂等校正才能保证当天一定生效。

由 .github/workflows/daily-icon.yml 自动执行；也可以本地直接跑。

用法:
    python3 tools/swap-icon.py            # 按当天
    python3 tools/swap-icon.py 2026-12-01 # 指定日期（调试用）
"""
import datetime
import pathlib
import re
import sys

BASE = "https://gh-proxy.org/https://raw.githubusercontent.com/Altoirea/API/main/icons/"
ICON_A = BASE + "kishuto-live.gif"    # 第 1、3、5… 天：白发骑士少女
ICON_B = BASE + "kishuto-live2.gif"   # 第 2、4、6… 天：手绘 Saber
START = datetime.date(2026, 11, 30)

FILES = [
    "Kishuto_API/tvbox.json",
    "test/tvbox.json",
    "Py-Online/tvbox.json",
    "Pure_JAR/tvbox.json",
]

ROOT = pathlib.Path(__file__).resolve().parent.parent


def bj_today():
    """GitHub Actions 跑在 UTC，这里统一换算成北京时间。"""
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).date()


def pick(day=None):
    day = day or bj_today()
    idx = (day - START).days % 2
    url = ICON_A if idx == 0 else ICON_B
    # 破缓存：地址每天唯一
    return url + "?d=" + day.strftime("%Y%m%d"), idx, day


def patch(path, url):
    p = ROOT / path
    s = p.read_text(encoding="utf-8")
    out = s
    for key in ("logo", "icon"):
        out, n = re.subn(
            r'("%s"\s*:\s*")[^"]+(")' % key,
            lambda m: m.group(1) + url + m.group(2),
            out,
            count=1,
        )
        if n != 1:
            raise SystemExit("!! %s 里找不到 %s 字段" % (path, key))
    if out != s:
        p.write_text(out, encoding="utf-8")
        return True
    return False


def main():
    day = None
    if len(sys.argv) > 1:
        day = datetime.date.fromisoformat(sys.argv[1])
    url, idx, day = pick(day)
    changed = [f for f in FILES if patch(f, url)]
    print("北京时间 %s | 第 %d 天 | %s" % (day, idx + 1, url))
    print("改动文件:", changed if changed else "无（已经是今天的图标）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
