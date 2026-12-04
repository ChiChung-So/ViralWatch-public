"""通用小工具：数字解析、时间、格式化。只用标准库。"""
from __future__ import annotations

import re
import time
from typing import Optional

_UNITS = {"万": 1e4, "w": 1e4, "W": 1e4, "亿": 1e8, "k": 1e3, "K": 1e3, "千": 1e3}

_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万|亿|千|[wWkK])?")


def parse_count(value) -> Optional[int]:
    """把 '1.2万' / '12,345' / '3.4亿' / 1234 解析成整数。解析不出来返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).replace(",", "").replace("，", "").replace("+", "").strip()
    if not text:
        return None
    m = _NUM_RE.search(text)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2)
    if unit:
        num *= _UNITS[unit]
    return int(round(num))


def now_ts() -> int:
    return int(time.time())


def fmt_ts(ts: Optional[int], fmt: str = "%m-%d %H:%M") -> str:
    if not ts:
        return "—"
    return time.strftime(fmt, time.localtime(int(ts)))


def fmt_count(n: Optional[int]) -> str:
    if n is None:
        return "—"
    n = int(n)
    if n >= 100_000_000:
        return f"{n / 100_000_000:.2f}亿"
    if n >= 10_000:
        return f"{n / 10_000:.1f}万"
    return str(n)


def fmt_vph(v: float) -> str:
    """播放/小时，人话展示。"""
    if v is None:
        return "—"
    if v >= 10_000:
        return f"{v / 10_000:.1f}万/时"
    return f"{int(round(v))}/时"


def slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", str(text)).strip("-")[:60]
