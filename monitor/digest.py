"""定时数据报告：把「这段时间视频数据怎么走的」攒成一张飞书卡片。

跟预警的区别：预警是「某一条爆了，立刻喊」，报告是「到点了，整体情况汇报一下」。
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from .util import fmt_count, fmt_ts, fmt_vph

LABEL = {"douyin": "抖音", "kuaishou": "快手", "bilibili": "B站",
         "xiaohongshu": "小红书", "dewu": "得物", "weibo": "微博", "shipinhao": "视频号"}


def _label(platform: str) -> str:
    return LABEL.get(platform, platform)


def window_stats(conn, from_ts: int, now: Optional[int] = None) -> List[Dict]:
    """每条作品在这段时间里涨了多少：窗口内首个采样 → 当前最新采样。"""
    now = now or int(time.time())
    rows = conn.execute(
        """SELECT p.*, a.name AS account_name FROM posts p
           LEFT JOIN accounts a ON a.id = p.account_id"""
    ).fetchall()

    out: List[Dict] = []
    for row in rows:
        first = conn.execute(
            "SELECT views, ts FROM samples WHERE post_id=? AND ts>=? ORDER BY ts ASC LIMIT 1",
            (row["id"], from_ts),
        ).fetchone()
        last = conn.execute(
            "SELECT views, ts FROM samples WHERE post_id=? ORDER BY ts DESC LIMIT 1", (row["id"],)
        ).fetchone()
        if last is None:
            continue
        start = first["views"] if first else last["views"]
        delta = max(0, (last["views"] or 0) - (start or 0))
        out.append({
            "id": row["id"],
            "platform": row["platform"],
            "account": row["account_name"] or row["account_id"],
            "title": row["title"] or "",
            "url": row["url"] or "",
            "views": last["views"] or 0,
            "delta": delta,
            "vph": row["last_vph"] or 0,
            "first_seen": row["first_seen"],
            "published_at": row["published_at"],
        })
    return out


def build_digest(conn, from_ts: int, now: Optional[int] = None) -> Dict:
    now = now or int(time.time())
    stats = window_stats(conn, from_ts, now)

    accounts = conn.execute("SELECT * FROM accounts").fetchall()
    enabled = [a for a in accounts if a["enabled"]]
    problems = [a for a in accounts if a["enabled"] and a["last_status"] in ("needs_login", "error")]

    alerts = conn.execute(
        "SELECT * FROM alerts WHERE ts>=? ORDER BY ts DESC", (from_ts,)
    ).fetchall()

    new_posts = [s for s in stats if (s["first_seen"] or 0) >= from_ts]

    by_platform: Dict[str, Dict] = {}
    for item in stats:
        bucket = by_platform.setdefault(item["platform"], {
            "platform": item["platform"], "accounts": set(), "posts": 0, "views": 0, "delta": 0,
        })
        bucket["accounts"].add(item["account"])
        bucket["posts"] += 1
        bucket["views"] += item["views"]
        bucket["delta"] += item["delta"]

    top = sorted([s for s in stats if s["delta"] > 0], key=lambda s: s["delta"], reverse=True)[:5]

    from . import db, hotwords

    text_rows = conn.execute(
        "SELECT kind, content FROM texts WHERE ts>=? AND ts<=?", (from_ts, now)
    ).fetchall()
    comments = [r["content"] for r in text_rows if r["kind"] == "comment"]
    danmaku = [r["content"] for r in text_rows if r["kind"] == "danmaku"]
    hot = hotwords.summarize(comments, danmaku, limit=10) if text_rows else {}

    # 最新视频的看后搜关键词占比（最近一次采到看后搜数据的那条作品）
    latest_terms = None
    latest_title = ""
    try:
        pid = db.latest_search_terms_post(conn)
        if pid:
            latest_terms = db.search_terms_for_post(conn, pid, limit=8)
            row = conn.execute("SELECT title FROM posts WHERE id=?", (pid,)).fetchone()
            latest_title = (row["title"] if row else "") or pid
    except Exception:
        latest_terms = None

    return {
        "from_ts": from_ts,
        "now": now,
        "hours": round((now - from_ts) / 3600, 1),
        "accounts_total": len(enabled),
        "posts_total": len(stats),
        "views_total": sum(s["views"] for s in stats),
        "delta_total": sum(s["delta"] for s in stats),
        "new_posts": len(new_posts),
        "top": top,
        "platforms": sorted(by_platform.values(), key=lambda b: b["delta"], reverse=True),
        "alerts": len(alerts),
        "problems": [{"name": p["name"], "status": p["last_status"], "error": p["last_error"] or ""}
                     for p in problems],
        "hot": hot,
        "latest_terms": latest_terms,
        "latest_title": latest_title,
    }


def render_card(digest: Dict, sample: bool = False) -> Dict:
    from .config import platform_labels

    labels = platform_labels()
    span = f"{fmt_ts(digest['from_ts'], '%m-%d %H:%M')} → {fmt_ts(digest['now'], '%m-%d %H:%M')}"
    elements = []

    elements.append({
        "tag": "div",
        "text": {"tag": "lark_md", "content":
                 f"**时段**　{span}（{digest['hours']} 小时）\n"
                 f"**在盯**　{digest['accounts_total']} 个号 · {digest['posts_total']} 条作品\n"
                 f"**总播放**　**{fmt_count(digest['views_total'])}**"
                 f"（这段时间 **+{fmt_count(digest['delta_total'])}**）\n"
                 f"**新增作品**　{digest['new_posts']} 条"},
    })

    if digest["top"]:
        lines = []
        for index, item in enumerate(digest["top"], 1):
            title = (item["title"] or "未命名作品").strip()
            if len(title) > 26:
                title = title[:26] + "…"
            lines.append(
                f"{index}. **{title}**\n"
                f"　　{labels.get(item['platform'], item['platform'])} · {item['account']} · "
                f"{fmt_count(item['views'])}播放 · +{fmt_count(item['delta'])} · {fmt_vph(item['vph'])}"
            )
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "**📈 涨得最猛的 5 条**\n" + "\n".join(lines)}})

    if digest["platforms"]:
        lines = []
        for bucket in digest["platforms"]:
            lines.append(
                f"{labels.get(bucket['platform'], bucket['platform'])}　"
                f"{len(bucket['accounts'])} 号 · {bucket['posts']} 条 · "
                f"+{fmt_count(bucket['delta'])}"
            )
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "**🗂 分平台**\n" + "\n".join(lines)}})

    notes = [f"时段内预警 {digest['alerts']} 条"]
    hot = digest.get("hot") or {}
    if hot.get("merged"):
        words = "　".join(f"#{w['word']} {w['count']}" for w in hot["merged"][:8])
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "**💬 评论 / 弹幕热词**\n" + words}})
        notes.append(f"新增弹幕 {hot.get('danmaku_n', 0)} 条 · 评论 {hot.get('comments_n', 0)} 条")

    st = digest.get("latest_terms") or {}
    if st.get("terms"):
        from .notify import search_terms_element

        title = (digest.get("latest_title") or "最新作品").strip()
        if len(title) > 26:
            title = title[:26] + "…"
        st_el = search_terms_element(
            st, limit=8, label=f"🔍 最新视频看后搜占比 · {title}"
        )
        if st_el:
            elements.append({"tag": "hr"})
            elements.append(st_el)

    if digest["problems"]:
        names = "、".join(p["name"] for p in digest["problems"][:5])
        notes.append(f"⚠️ {len(digest['problems'])} 个号异常：{names}")
    elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": "　·　".join(notes)}]})

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "blue",
                "title": {"tag": "plain_text",
                          "content": f"📊 视频数据报告 · {fmt_ts(digest['now'], '%m-%d %H:%M')}"
                                     + ("（样例数据）" if sample else "")},
            },
            "elements": elements,
        },
    }
