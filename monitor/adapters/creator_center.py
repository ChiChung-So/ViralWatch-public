"""创作者中心通用适配器。

五个平台（抖音/快手/小红书/得物/B站）的创作者后台长得不一样，但都做同一件事：
把「我的作品列表 + 每条播放量」摆在页面上。所以这里不写死任何一家的选择器，而是：

1) 先听网络：页面加载时发出的 JSON 接口，递归找「带播放量字段的记录数组」——最准；
2) 再读 DOM：扫页面里作品链接 + 附近文字里的「播放/观看 N」——兜底。

两个都拿不到就老老实实报 needs_login / 需要标定，而不是假装成功。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ..util import parse_count
from .base import Adapter, Snapshot

# 各家接口里「播放量」可能叫的名字
VIEW_KEYS = (
    "play_count", "playCount", "play_num", "playNum", "view_count", "viewCount",
    "view_num", "viewNum", "watch_count", "watchCount", "read_count", "readCount",
    "vv", "views", "exposure_count", "impression_count", "view", "read", "reads",
    "reads_count", "read_num",
)
LIKE_KEYS = ("like_count", "likeCount", "digg_count", "liked_count", "likes", "like")
TITLE_KEYS = ("title", "desc", "description", "caption", "content", "note_title",
              "item_title", "display_title", "short_title", "text")
ID_KEYS = (
    "item_id", "itemId", "note_id", "noteId", "aweme_id", "awemeId", "photo_id",
    "photoId", "content_id", "contentId", "bvid", "video_id", "videoId",
    "noteIdStr", "awemeIdStr", "id",
)
TIME_KEYS = ("create_time", "createTime", "publish_time", "publishTime", "created_at",
             "createdAt", "publish_date", "gmt_create", "time", "post_time",
             "uploadTime", "publishTimestamp", "timestamp")

_LOGIN_HINTS = ("扫码登录", "请登录", "登录后查看", "立即登录", "手机号登录", "密码登录",
                "登录/注册", "passport")


def _num(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return parse_count(value)


_DATE_RE = None


def _plain(text) -> str:
    """微博之类的正文带 HTML 标签和实体，转成人话。"""
    import html as _html
    import re as _re

    raw = str(text or "")
    raw = _re.sub(r"<[^>]+>", " ", raw)
    raw = _html.unescape(raw)
    return _re.sub(r"\s+", " ", raw).strip()


def _to_ts(value) -> Optional[int]:
    """时间可能是秒/毫秒时间戳，也可能是 "2026-11-17 22:44" 这种字符串。"""
    global _DATE_RE
    if isinstance(value, (int, float)) and value:
        return int(value / 1000) if value > 1e11 else int(value)
    if isinstance(value, str):
        import re as _re
        import time as _time

        if " +" in value and len(value) > 20:
            # 微博格式：Mon Sep 21 16:56:05 +0800 2026
            try:
                return int(_time.mktime(_time.strptime(value, "%a %b %d %H:%M:%S %z %Y")))
            except Exception:
                pass
        if _DATE_RE is None:
            _DATE_RE = _re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})")
        match = _DATE_RE.search(value)
        if match:
            y, mo, d, hh, mm = (int(x) for x in match.groups())
            try:
                return int(_time.mktime((y, mo, d, hh, mm, 0, 0, 0, -1)))
            except Exception:
                return None
    return None


def _first(record: Dict, keys) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, "", [], {}):
            return record[key]
    return None


# 不少平台把数字塞在子字典里，比如抖音的 statistics.play_count
STAT_KEYS = ("statistics", "stats", "stat", "stat_info", "count_info", "metrics", "counts",
             "counter", "counters", "data")


def _stat_of(record: Dict) -> Dict:
    for key in STAT_KEYS:
        value = record.get(key)
        if isinstance(value, dict) and any(k in value for k in VIEW_KEYS):
            return value
    return {}


def _looks_like_post(record: Dict) -> bool:
    has_title = any(k in record for k in TITLE_KEYS)
    if not has_title:
        return False
    if any(k in record for k in VIEW_KEYS):
        return True
    return bool(_stat_of(record))


def _walk_records(node: Any, out: List[Dict], depth: int = 0) -> None:
    if depth > 8:
        return
    if isinstance(node, dict):
        if _looks_like_post(node):
            out.append(node)
        for value in node.values():
            _walk_records(value, out, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _walk_records(item, out, depth + 1)


def _from_network(captured: List[Dict], link_pattern: str) -> List[Dict]:
    """从抓到的 JSON 里抽作品。按播放量降序去重。"""
    records: List[Dict] = []
    for entry in captured:
        _walk_records(entry.get("json"), records)

    posts: List[Dict] = []
    seen = set()
    for rec in records:
        raw_id = _first(rec, ID_KEYS)
        title = _first(rec, TITLE_KEYS)
        stat = _stat_of(rec)
        views = _num(_first(rec, VIEW_KEYS)) if any(k in rec for k in VIEW_KEYS) else None
        if views is None:
            views = _num(_first(stat, VIEW_KEYS))
        if views is None:
            continue
        key = str(raw_id) if raw_id not in (None, "") else str(title)[:40]
        if key in seen:
            continue
        seen.add(key)
        published = _to_ts(_first(rec, TIME_KEYS))
        posts.append(
            {
                "post_id": str(raw_id) if raw_id not in (None, "") else key,
                "title": _plain(title)[:120],
                "views": views,
                "likes": _num(_first(rec, LIKE_KEYS)) or _num(_first(stat, LIKE_KEYS)),
                "published_at": published,
                "_key": key,
            }
        )
    return posts


def _dom_script(link_pattern: str, max_items: int) -> str:
    import json as _json

    # 注意：link_pattern 是「路径正则」，不是完整的 JS 正则字面量（开头那个 / 是 URL 分隔符）。
    # 之前直接拼成 const RE = /xxx/ 会变成非法语法，导致整段脚本抛异常、页面读到全空。
    return r"""
(() => {
  const RE = new RegExp(%s);
  const MAX = %d;
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href || '';
    const m = href.match(RE);
    if (!m) continue;
    const id = m[1];
    if (seen.has(id)) continue;
    seen.add(id);
    let box = a;
    for (let i = 0; i < 6 && box.parentElement; i++) {
      box = box.parentElement;
      if ((box.innerText || '').trim().length > 30) break;
    }
    out.push({
      id: id, href: href,
      title: (a.getAttribute('title') || a.innerText || '').trim().slice(0, 200),
      text: (box.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 400)
    });
    if (out.length >= MAX) break;
  }
  return JSON.stringify({url: location.href, title: document.title, items: out,
                         body: (document.body ? document.body.innerText : '').slice(0, 1200)});
})()
""" % (_json.dumps(link_pattern), max_items)


_LABELED = re.compile(r"([\d.]+)\s*([万亿wW]?)\s*(?:次)?\s*(播放|观看|浏览|曝光)")
_BARE = re.compile(r"([\d.]+)\s*([万亿wW]?)")


def _views_from_text(text: str) -> Optional[int]:
    m = _LABELED.search(text)
    if m:
        return parse_count(m.group(1) + m.group(2))
    nums = [parse_count(m.group(1) + m.group(2)) for m in _BARE.finditer(text)]
    nums = [n for n in nums if n is not None and n >= 0]
    if not nums:
        return None
    return max(nums)


def _from_dom(payload: Dict, link_pattern: str, platform: str) -> List[Dict]:
    posts: List[Dict] = []
    for item in payload.get("items") or []:
        views = _views_from_text(item.get("text") or "")
        if views is None:
            continue
        title = (item.get("title") or "").strip()
        if not title:
            title = (item.get("text") or "")[:60]
        posts.append(
            {
                "post_id": str(item.get("id")),
                "title": title,
                "url": item.get("href") or "",
                "views": views,
                "_key": str(item.get("id")),
            }
        )
    return posts


def _merge(primary: List[Dict], secondary: List[Dict]) -> List[Dict]:
    merged = {p["_key"]: p for p in secondary}
    merged.update({p["_key"]: p for p in primary})
    return list(merged.values())


class CreatorCenterAdapter(Adapter):
    def __init__(self, platform: str, profile: Dict):
        self.platform = platform
        self.profile = profile or {}
        self.label = self.profile.get("label", platform)

    def fetch(self, account: Dict, ctx: Dict) -> Snapshot:
        browser = ctx.get("browser")
        if browser is None or not browser.alive():
            return Snapshot("needs_login", "调试版 Chrome 没开，先跑 ./bin/start-browser.sh")

        url = str(self.profile.get("url") or "").replace("{handle}", str(account.get("handle") or ""))
        if not url:
            return Snapshot("error", f"{self.platform} 没配 url")

        link_pattern = self.profile.get("link_pattern") or r"/([A-Za-z0-9_-]{6,})"
        mobile = bool(self.profile.get("mobile"))
        try:
            tab = browser.open_url(url, wait=float(self.profile.get("wait", 5)), mobile=mobile)
        except Exception as exc:
            return Snapshot("error", f"开页面失败：{type(exc).__name__}: {exc}")

        try:
            tab.pump(2.5)
            captured = tab.captured_json(self.profile.get("json_filter") or None)
            raw = tab.eval(_dom_script(link_pattern, int(self.profile.get("max_items", 40))))
            payload = __import__("json").loads(raw) if raw else {}
            page_url = (payload.get("url") or tab.url() or "")
            body = payload.get("body") or ""

            if re.search(r"login|passport|sso", page_url, re.I):
                return Snapshot("needs_login", "被踢到登录页了，去 Chrome 里登录一下")
            if len(body) < 120 and any(h in body for h in _LOGIN_HINTS):
                return Snapshot("needs_login", "页面是登录墙，去 Chrome 里登录一下")

            net_posts = _from_network(captured, link_pattern)
            if not net_posts:
                # 有些后台的列表接口比首屏慢半拍，再等一会儿重新收一遍
                tab.pump(4.0)
                captured = captured + tab.captured_json(self.profile.get("json_filter") or None)
                net_posts = _from_network(captured, link_pattern)
            for p in net_posts:
                href = self.profile.get("post_url") or ""
                if href and "{id}" in href:
                    p["url"] = href.replace("{id}", p["post_id"])
            dom_posts = _from_dom(payload, link_pattern, self.platform)
            posts = _merge(net_posts, dom_posts)

            if not posts:
                # 认不到作品时先判断是不是没登录：登录墙的页面特征是「扫码登录 / 立即登录」
                if any(hint in body for hint in _LOGIN_HINTS) or "扫码" in body:
                    return Snapshot("needs_login", "页面是登录墙，跑 ./bin/viralwatch login 登一下")
                return Snapshot(
                    "error",
                    f"页面上没认出作品（抓了 {len(captured)} 个接口）。跑 calibrate 生成样本给我看",
                )
            return Snapshot("ok", f"{len(posts)} 条（接口 {len(net_posts)} / 页面 {len(dom_posts)}）", posts)
        finally:
            tab.close()
