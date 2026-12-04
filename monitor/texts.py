"""评论 / 弹幕采集。

目前只有 B站 能免登录拿到（评论接口 + 弹幕接口都是公开的），
抖音/快手/小红书 的评论要走登录态和签名，接口也更脆，后面单独接。
"""
from __future__ import annotations

import re
import time
import zlib
from typing import Dict, List, Optional

from .net import UA, fetch, get_json

_HEADERS = {"Referer": "https://www.bilibili.com/", "User-Agent": UA}
_DM_RE = re.compile(r'<d p="[^"]*">([^<]*)</d>')


def _retry(func, times: int = 4, base_sleep: float = 1.2):
    last = None
    for attempt in range(times):
        try:
            result = func()
            if result is not None:
                return result
        except Exception as exc:  # 风控 / 网络抖动都重试
            last = exc
        time.sleep(base_sleep + attempt * 0.8)
    if last:
        raise last
    return None


def bilibili_ids(bvid: str) -> Optional[Dict]:
    """bvid → aid / cid。"""
    def call():
        data = get_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=_HEADERS)
        if data.get("code") != 0:
            return None
        payload = data.get("data") or {}
        return {"aid": payload.get("aid"), "cid": payload.get("cid"),
                "title": payload.get("title"), "owner": (payload.get("owner") or {}).get("name")}

    return _retry(call)


def bilibili_comments(aid: int, limit: int = 100) -> List[str]:
    """按热度取评论。"""
    def page(pn: int):
        data = get_json(
            f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort=2&ps=20&pn={pn}",
            headers=_HEADERS,
        )
        if data.get("code") != 0:
            return None
        replies = (data.get("data") or {}).get("replies") or []
        return [(reply.get("content") or {}).get("message", "") for reply in replies]

    out: List[str] = []
    pages = max(1, min(10, (limit + 19) // 20))
    for pn in range(1, pages + 1):
        batch = _retry(lambda pn=pn: page(pn), times=3)
        if not batch:
            break
        out.extend(batch)
        if len(out) >= limit:
            break
        time.sleep(0.4)
    return out[:limit]


def bilibili_danmaku(cid: int, limit: int = 1500) -> List[str]:
    """弹幕列表（XML，deflate 压缩）。"""
    def call():
        raw = fetch(f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}", headers=_HEADERS)
        try:
            xml = zlib.decompress(raw).decode("utf-8", "ignore")
        except Exception:
            xml = raw.decode("utf-8", "ignore")
        if "<d " not in xml:
            return None
        return _DM_RE.findall(xml)

    items = _retry(call, times=3) or []
    return items[:limit]


def collect(account: Dict, post: Dict, cfg: Dict) -> Dict[str, List[str]]:
    """按平台分发。目前只有 bilibili 有实现。"""
    platform = account.get("platform")
    if platform != "bilibili":
        return {}
    bvid = str(post.get("post_id") or "")
    if not bvid.startswith("BV"):
        return {}
    ids = bilibili_ids(bvid)
    if not ids or not ids.get("aid"):
        return {}
    return {
        "comments": bilibili_comments(int(ids["aid"]), limit=int(cfg.get("max_comments", 100))),
        "danmaku": bilibili_danmaku(int(ids["cid"]), limit=int(cfg.get("max_danmaku", 1500)))
        if ids.get("cid") else [],
    }
