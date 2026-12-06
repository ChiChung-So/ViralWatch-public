"""看后搜 / 作品流量来源搜索词采集。

用户在后台看到的是：单条作品数据 → 流量分析 →「用户搜了什么词刷到这条」。
没有公开 API，必须在登录态浏览器里打开该作品的数据页，听网络 JSON。
字段名各家/各版本会变，靠配置里的候选键匹配：

  search_terms:
    enabled: true
    refresh_hours: 24
    platforms:
      douyin:
        url: "https://creator.douyin.com/creator-micro/data/content/video/{id}"
        word_keys: ["word", "keyword", "search_word", "query"]
        count_keys: ["count", "value", "search_cnt", "uv", "search_count"]
        json_filter: ["data", "search", "flow"]
        min_count: 10
        dom_regex: "([^\\n]{2,20})\\s+搜索\\s+([\\d.]+[万亿wW]?)"

url 里的 {id} 用作品 ID 替换。认不出字段时返回空列表，跑
`viralwatch calibrate-search <平台>` 导出样本再看该填什么键。
"""
from __future__ import annotations

from typing import Dict, List

from . import pageprobe

_DEFAULT_WORD_KEYS = ("word", "keyword", "search_word", "searchWord", "query",
                      "search_term", "term", "name", "text")
_DEFAULT_COUNT_KEYS = ("count", "value", "search_cnt", "searchCount", "search_count",
                       "uv", "pv", "num", "view", "views")


def collect(account: Dict, post: Dict, cfg: Dict, browser) -> List[Dict]:
    """返回 [{"word": 词, "count": 数值}, ...]，按 count 降序。"""
    platform = account.get("platform")
    platforms = cfg.get("platforms") or {}
    pcfg = platforms.get(platform) or {}
    if pcfg.get("enabled") is False:
        return []

    template = str(pcfg.get("url") or "")
    if not template:
        return []
    post_id = str(post.get("post_id") or "")
    url = template.replace("{id}", post_id).replace("{handle}", str(account.get("handle") or ""))

    word_keys = pcfg.get("word_keys") or cfg.get("word_keys") or _DEFAULT_WORD_KEYS
    count_keys = pcfg.get("count_keys") or cfg.get("count_keys") or _DEFAULT_COUNT_KEYS
    filters = pcfg.get("json_filter") or cfg.get("json_filter") or None
    min_count = int(pcfg.get("min_count", cfg.get("min_count", 0)))

    captured, body = pageprobe.capture_page(
        browser, url,
        wait=float(pcfg.get("wait", 5.0)),
        filters=filters,
        pump_sec=float(pcfg.get("pump_sec", 4.0)),
        scroll=int(pcfg.get("scroll", 1)),
    )
    items = pageprobe.find_items(
        captured, word_keys, count_keys,
        max_items=int(cfg.get("max_terms", 30)),
        min_word_len=int(pcfg.get("min_word_len", 2)),
        require_count=True,
    )
    items = [it for it in items if it["count"] >= min_count]

    if not items:
        # DOM 兜底
        dom_rx = pcfg.get("dom_regex") or cfg.get("dom_regex") or ""
        if dom_rx:
            items = [it for it in pageprobe.from_dom_lines(body, dom_rx, count_group=True)
                     if it["count"] >= min_count]
    return [{"word": it["word"], "count": it["count"]} for it in items]


def calibrate(account: Dict, post_id: str, cfg: Dict, browser, out_path: str) -> str:
    """导出作品数据页的 JSON 样本，用于人工标定字段名。"""
    platform = account.get("platform")
    pcfg = (cfg.get("platforms") or {}).get(platform) or {}
    template = str(pcfg.get("url") or "")
    url = template.replace("{id}", str(post_id)).replace("{handle}", str(account.get("handle") or ""))
    if not url:
        raise RuntimeError(f"{platform} 的 search_terms.url 没配，无法标定")
    captured, body = pageprobe.capture_page(
        browser, url,
        wait=float(pcfg.get("wait", 6.0)),
        filters=None,
        pump_sec=5.0,
        scroll=int(pcfg.get("scroll", 2)),
    )
    return pageprobe.dump_sample(captured, body, out_path)
