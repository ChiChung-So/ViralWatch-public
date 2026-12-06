"""通用页面探测：听网络 JSON + DOM 兜底，递归找「词 + 数值」记录。

评论采集和看后搜采集共用这一层。设计原则跟 creator_center 一样：
不写死某家的字段名/选择器，而是配置给出候选键，代码递归扫页面抓到的 JSON，
命中就返回；认不出来就把样本落盘，跑 calibrate 导出给人看，绝不假装成功。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 递归扫描的深度上限，够覆盖各家的嵌套结构，又不至于卡死
_MAX_DEPTH = 10


def walk_dicts(node: Any, out: List[Dict], depth: int = 0) -> None:
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, dict):
        out.append(node)
        for value in node.values():
            walk_dicts(value, out, depth + 1)
    elif isinstance(node, list):
        for item in node:
            walk_dicts(item, out, depth + 1)


def _plain(value: Any) -> str:
    """评论/词条可能是富文本对象，转成人话。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("text", "content", "word", "keyword", "title", "desc", "value"):
            if key in value:
                return _plain(value[key])
        return ""
    return ""


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        m = re.match(r"^([\d.]+)\s*([万亿wW]?)", s)
        if not m:
            return None
        try:
            n = float(m.group(1))
        except ValueError:
            return None
        unit = m.group(2).lower()
        if unit == "万" or unit == "w":
            n *= 1e4
        elif unit == "亿":
            n *= 1e8
        return int(n)
    return None


def _first(record: Dict, keys: Iterable[str]) -> Tuple[Optional[Any], Optional[str]]:
    for key in keys:
        if key in record and record[key] not in (None, "", [], {}):
            return record[key], key
    return None, None


def find_items(
    captured: List[Dict],
    word_keys: Iterable[str],
    count_keys: Iterable[str] = (),
    filters: Optional[List[str]] = None,
    max_items: int = 100,
    min_word_len: int = 1,
    require_count: bool = False,
) -> List[Dict]:
    """从抓到的 JSON 里找 {word, count, ...} 记录，按数值降序、词去重。

    word_keys 命中词字段；count_keys 命中数值字段（可选）。
    require_count=True 时必须有数值才算（看后搜场景）。
    """
    records: List[Dict] = []
    for entry in captured:
        if filters and not any(f in (entry.get("url") or "") for f in filters):
            continue
        walk_dicts(entry.get("json"), records)

    word_keys = tuple(word_keys)
    count_keys = tuple(count_keys)
    seen: Dict[str, Dict] = {}
    for rec in records:
        raw, wkey = _first(rec, word_keys)
        if raw is None:
            continue
        word = _plain(raw)
        if len(word) < min_word_len or len(word) > 120:
            continue
        raw_count, ckey = _first(rec, count_keys) if count_keys else (None, None)
        count = _as_int(raw_count)
        if require_count and count is None:
            continue
        # 评论没有数值字段也收（词本身就是要的），count 缺省记 0
        item = {"word": word, "count": count or 0, "_wkey": wkey, "_ckey": ckey}
        prev = seen.get(word)
        if prev is None or item["count"] > prev["count"]:
            seen[word] = item
    out = sorted(seen.values(), key=lambda x: x["count"], reverse=True)
    return out[:max_items]


def capture_page(
    browser: Any,
    url: str,
    wait: float = 5.0,
    filters: Optional[List[str]] = None,
    pump_sec: float = 3.0,
    scroll: int = 0,
    mobile: bool = False,
) -> Tuple[List[Dict], str]:
    """开标签页 → 等 XHR → 可滚动加载 → 收 JSON 和正文，然后关掉标签页。"""
    tab = browser.open_url(url, wait=wait, mobile=mobile)
    try:
        if scroll:
            for _ in range(scroll):
                tab.eval("window.scrollTo(0, document.body.scrollHeight)")
                tab.pump(1.0)
        tab.pump(pump_sec)
        captured = tab.captured_json(filters)
        body = tab.text() or ""
        # 列表接口可能慢半拍，再收一次
        if not captured:
            tab.pump(3.0)
            captured = tab.captured_json(filters)
            body = tab.text() or ""
        return captured, body
    finally:
        tab.close()


def from_dom_lines(body: str, pattern: str, count_group: bool = False) -> List[Dict]:
    """DOM 兜底：按正则从可见文字里抠「词 数值」行。只在 JSON 认不出时用。"""
    try:
        rx = re.compile(pattern, re.M)
    except re.error:
        return []
    out: Dict[str, int] = {}
    for match in rx.finditer(body or ""):
        word = (match.group(1) or "").strip()
        if not word:
            continue
        count = _as_int(match.group(2)) if count_group and match.lastindex and match.lastindex >= 2 else 0
        out[word] = max(out.get(word, 0), count or 0)
    return [{"word": w, "count": c} for w, c in out.items()]


def dump_sample(captured: List[Dict], body: str, out_path: str, limit: int = 40) -> str:
    """把页面 JSON 样本落盘，供人工标定字段名。"""
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    entries = []
    for item in captured[:limit]:
        entries.append({"url": item.get("url", ""), "json": item.get("json")})
    payload = {
        "ts": int(time.time()),
        "captured_n": len(captured),
        "body": (body or "")[:4000],
        "samples": entries,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return out_path
