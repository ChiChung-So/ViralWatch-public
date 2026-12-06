"""评论 / 弹幕采集。

- B站：评论 + 弹幕走公开接口，免登录。
- 抖音/快手/小红书/得物：用登录态浏览器打开作品详情页，听网络 JSON 找评论；
  字段名靠配置里的候选键匹配，认不出来返回空（不假装成功），跑 calibrate 导出样本。
"""
from __future__ import annotations

import re
import time
import zlib
from typing import Dict, List, Optional

from .net import UA, fetch, get_json
from . import pageprobe

# 各家评论接口里评论正文可能叫的名字
_COMMENT_KEYS = (
    "text", "content", "comment", "commentText", "comment_text", "desc",
    "content_text", "text_raw", "words", "body",
)
# 评论数字段（有就带上，没有也能收）
_COUNT_KEYS = ("digg_count", "like_count", "likeCount", "diggCount", "likes")
# 默认从这些接口抓（子串匹配），留空则抓全部 JSON
_DEFAULT_FILTERS: List[str] = []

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


def _browser_comments(account: Dict, post: Dict, cfg: Dict, browser) -> List[str]:
    """登录态浏览器打开作品页，听 JSON 找评论正文。"""
    platform = account.get("platform")
    cc = (cfg.get("comment") or {})
    pcfg = (cc.get(platform) or {})
    url = str(post.get("url") or "")
    if not url:
        return []
    filters = pcfg.get("json_filter") or cc.get("json_filter") or _DEFAULT_FILTERS
    word_keys = pcfg.get("comment_keys") or cc.get("comment_keys") or _COMMENT_KEYS
    try:
        captured, body = pageprobe.capture_page(
            browser, url,
            wait=float(pcfg.get("wait", cfg.get("wait", 5))),
            filters=filters,
            pump_sec=float(pcfg.get("pump_sec", 3.0)),
            scroll=int(pcfg.get("scroll", 2)),
            mobile=bool(pcfg.get("mobile", False)),
        )
    except Exception:
        return []
    items = pageprobe.find_items(
        captured, word_keys, _COUNT_KEYS,
        max_items=int(cfg.get("max_comments", 100)),
        min_word_len=2,
    )
    words = [it["word"] for it in items if it["word"]]
    if not words:
        # DOM 兜底：评论行「文字 + N 赞」这种；只作为最后手段
        dom_rx = pcfg.get("dom_regex") or cc.get("dom_regex") or ""
        if dom_rx:
            words = [it["word"] for it in pageprobe.from_dom_lines(body, dom_rx)]
    return words[: int(cfg.get("max_comments", 100))]


def collect(account: Dict, post: Dict, cfg: Dict, browser=None) -> Dict[str, List[str]]:
    """按平台分发评论采集。browser 用于需要登录态的平台。"""
    platform = account.get("platform")
    if platform == "bilibili":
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

    # 其他平台需要登录态浏览器
    if browser is None or not getattr(browser, "alive", lambda: False)():
        return {}
    words = _browser_comments(account, post, cfg, browser)
    return {"comments": words} if words else {}
