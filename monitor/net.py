"""HTTP 小封装（只用标准库）。"""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Dict, Optional

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)


def _decode(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if encoding == "gzip":
        return gzip.decompress(raw)
    if encoding == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


# 默认直连：macOS 上 urllib 会自动套用系统代理，国内站被代理一转就 412/502，
# 而 curl 直连是好的。这里显式关掉代理。
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(url: str, headers: Optional[Dict] = None, timeout: int = 12, data: bytes = None,
          method: Optional[str] = None) -> bytes:
    hdrs = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with _DIRECT.open(req, timeout=timeout) as resp:
        raw = resp.read()
        return _decode(raw, resp.headers.get("Content-Encoding", ""))


def get_json(url: str, headers: Optional[Dict] = None, timeout: int = 12):
    raw = fetch(url, headers=headers, timeout=timeout)
    return json.loads(raw.decode("utf-8", "ignore"))


def get_text(url: str, headers: Optional[Dict] = None, timeout: int = 12) -> str:
    return fetch(url, headers=headers, timeout=timeout).decode("utf-8", "ignore")
