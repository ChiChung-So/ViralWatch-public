"""通知出口：飞书群机器人 webhook（支持签名校验、富文本卡片、dry-run）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from typing import Dict, Optional, Tuple

from .util import fmt_count, fmt_ts, fmt_vph

def _label(platform: str) -> str:
    from .config import platform_labels

    return platform_labels().get(platform, platform)


def _sign(secret: str, timestamp: int) -> str:
    """飞书自定义机器人签名：key = "timestamp\\nsecret"，msg = 空。"""
    key = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(key, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def search_terms_element(terms: Dict, limit: int = 8, label: str = "🔍 看后搜关键词占比") -> Optional[Dict]:
    """把一条作品的看后搜关键词占比渲染成飞书卡片段落。没数据返回 None。

    terms 形如 {"total": 总搜索量, "terms": [{"word","count","pct"}, ...]}。
    """
    items = (terms or {}).get("terms") or []
    if not items:
        return None
    lines = []
    for it in items[:max(0, int(limit))]:
        word = str(it.get("word") or "").strip()
        if not word:
            continue
        lines.append(f"　·　{word}　**{it.get('pct', 0)}%**（{fmt_count(it.get('count', 0))}）")
    if not lines:
        return None
    total = (terms or {}).get("total", 0)
    content = f"**{label}**\n" + "\n".join(lines)
    if total:
        content += f"\n　合计搜索 {fmt_count(total)} 次"
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def build_collect_card(summary: Dict, problems: list, alerts: list) -> Dict:
    """「立即采集一轮」的结果汇总卡片。

    summary: runner.cycle 返回的 {ok, needs_login, error, alerts, due, total}
    problems: 本轮异常账号 [{platform, name, status, last_error}]
    alerts: 本轮新增预警 [{platform, title, views, vph}]
    """
    ts = int(time.time())
    ok = int(summary.get("ok", 0) or 0)
    needs = int(summary.get("needs_login", 0) or 0)
    err = int(summary.get("error", 0) or 0)
    new_alerts = int(summary.get("alerts", 0) or 0)
    due = int(summary.get("due", 0) or 0)
    total = int(summary.get("total", 0) or 0)

    elements = [{
        "tag": "div",
        "text": {"tag": "lark_md", "content":
                 f"**本轮**　采了 {due}/{total} 个号\n"
                 f"**结果**　正常 {ok} · 要登录 {needs} · 出错 {err} · 新预警 {new_alerts}\n"
                 f"**时间**　{fmt_ts(ts, '%m-%d %H:%M:%S')}"},
    }]

    if problems:
        lines = []
        for a in problems[:8]:
            st = "要登录" if a.get("status") == "needs_login" else "出错"
            msg = (a.get("last_error") or "").strip()
            if len(msg) > 40:
                msg = msg[:40] + "…"
            lines.append(f"· {_label(a.get('platform', ''))} {a.get('name', '')} · **{st}**"
                         + (f"　{msg}" if msg else ""))
        more = f"\n　…还有 {len(problems) - 8} 个" if len(problems) > 8 else ""
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md",
                         "content": "**⚠️ 要处理的号**\n" + "\n".join(lines) + more}})

    if alerts:
        lines = []
        for x in alerts[:8]:
            title = (x.get("title") or "未命名作品").strip()
            if len(title) > 26:
                title = title[:26] + "…"
            lines.append(f"· {_label(x.get('platform', ''))} **{title}** · "
                         f"{fmt_count(x.get('views', 0))}播放 · +{fmt_vph(x.get('vph', 0))}")
        more = f"\n　…还有 {len(alerts) - 8} 条" if len(alerts) > 8 else ""
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md",
                         "content": "**🔥 本轮新预警**\n" + "\n".join(lines) + more}})

    note = ("本轮一切正常，没有异常号和新预警" if not problems and not new_alerts
            else "汇总来自「立即采集一轮」，逐条预警另有推送")
    elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": note}]})

    template = "red" if (needs or err) else ("orange" if new_alerts else "green")
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": template,
                       "title": {"tag": "plain_text",
                                 "content": f"✅ 采集完成 · {fmt_ts(ts, '%m-%d %H:%M')}"}},
            "elements": elements,
        },
    }


def build_post_detail_card(metrics: Dict, account_name: str, platform: str,
                           title: str, post_id: str) -> Dict:
    """单条作品详细指标的飞书卡片。"""
    ts = int(time.time())
    labels = [
        ("plays", "播放量", ""), ("likes", "点赞量", ""), ("comments", "评论量", ""),
        ("shares", "分享量", ""), ("collects", "收藏量", ""), ("danmaku", "弹幕量", ""),
        ("fans", "吸粉量", ""), ("cover_ctr", "封面点击率", "%"),
        ("avg_play_ratio", "平均播放占比", "%"), ("avg_play_time", "平均播放时长", ""),
        ("bounce_2s", "2秒跳出率", "%"), ("reach_5s", "5秒达成率", "%"),
        ("finish_rate", "完播率", "%"),
    ]
    lines = []
    for key, label, suffix in labels:
        if key in metrics and metrics[key] not in (None, ""):
            val = metrics[key]
            text = f"{val}{suffix}" if suffix else (str(val) if key == "avg_play_time" else fmt_count(val))
            lines.append(f"**{label}**　{text}")
    body = "\n".join(lines) if lines else "（没识别到指标）"
    title_s = (title or "未命名作品").strip()
    if len(title_s) > 44:
        title_s = title_s[:44] + "…"
    elements = [
        {"tag": "div", "text": {"tag": "lark_md", "content":
             f"**账号**　{_label(platform)} · {account_name or post_id}\n"
             f"**作品**　{title_s}\n"
             f"**时间**　{fmt_ts(ts, '%m-%d %H:%M:%S')}"}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": body}},
        {"tag": "note", "elements": [{"tag": "plain_text",
             "content": "来自「单条作品数据分析」，点「读取数据」可再次刷新"}]},
    ]
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": "blue", "title": {"tag": "plain_text",
                       "content": "📊 单条作品数据"}},
            "elements": elements,
        },
    }


def build_account_data_card(account_name: str, platform: str, items: list,
                            collect_msg: str = "") -> Dict:
    """单个账号全部作品数据的飞书汇总卡片。items 为作品行（含 metrics 子字典）。"""
    ts = int(time.time())
    with_m = [x for x in items if isinstance(x.get("metrics"), dict) and x["metrics"]]
    lines = []
    for x in with_m[:12]:
        m = x["metrics"]
        title = (x.get("title") or "未命名作品").strip()
        if len(title) > 24:
            title = title[:24] + "…"
        plays = fmt_count(m.get("plays", x.get("views", 0)))
        bits = [f"▶ {plays}"]
        if m.get("cover_ctr") not in (None, ""):
            bits.append(f"封面点击 {m['cover_ctr']}%")
        if m.get("finish_rate") not in (None, ""):
            bits.append(f"完播 {m['finish_rate']}%")
        if m.get("bounce_2s") not in (None, ""):
            bits.append(f"2秒跳出 {m['bounce_2s']}%")
        if m.get("like_rate") not in (None, ""):
            bits.append(f"点赞率 {m['like_rate']}%")
        if m.get("fans_play_ratio") not in (None, ""):
            bits.append(f"粉播占比 {m['fans_play_ratio']}%")
        lines.append(f"· {title}　{' · '.join(bits)}")
    more = f"\n　…还有 {len(with_m) - 12} 条" if len(with_m) > 12 else ""
    elements = [{
        "tag": "div", "text": {"tag": "lark_md", "content":
             f"**账号**　{_label(platform)} · {account_name}\n"
             f"**采集**　{collect_msg or f'共 {len(items)} 个作品'}\n"
             f"**明细**　{len(with_m)}/{len(items)} 个作品有详细指标\n"
             f"**时间**　{fmt_ts(ts, '%m-%d %H:%M:%S')}"},
    }]
    if lines:
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md",
                         "content": "**作品明细**\n" + "\n".join(lines) + more}})
    elements.append({"tag": "note", "elements": [{"tag": "plain_text",
        "content": "来自「单条作品数据分析」· 一键采集该账号全部作品"}]})
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": "blue", "title": {"tag": "plain_text",
                       "content": f"📊 {account_name} · 全部作品数据"}},
            "elements": elements,
        },
    }


def build_card(alert: Dict) -> Dict:
    label = _label(alert["platform"])
    title = (alert.get("title") or "未命名作品").strip()
    if len(title) > 60:
        title = title[:60] + "…"
    lines = [
        f"**{title}**",
        f"平台：{label}　当前播放：**{fmt_count(alert['views'])}**",
        f"增速：**{fmt_vph(alert['vph'])}**"
        f"（{alert.get('window_min', 0)} 分钟涨了 {fmt_count(alert.get('delta'))}，阈值 {fmt_count(alert.get('threshold'))}）",
        f"时间：{fmt_ts(alert['ts'], '%m-%d %H:%M')}",
    ]
    elements = [
        {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}},
    ]
    # 最新视频的看后搜关键词占比（runner 在发预警前注入 alert["search_terms"]）
    if alert.get("search_terms"):
        st_el = search_terms_element(
            alert["search_terms"], limit=int(alert.get("search_terms_limit", 8))
        )
        if st_el:
            elements.append({"tag": "hr"})
            elements.append(st_el)
    if alert.get("url"):
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "打开作品"},
                        "url": alert["url"],
                        "type": "primary",
                    }
                ],
            }
        )
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True, "enable_forward": True},
            "header": {
                "template": "red",
                "title": {"tag": "plain_text", "content": f"🔥 爆款预警 · {label}"},
            },
            "elements": elements,
        },
    }


def send_card(cfg: Dict, card: Dict, dry_run: bool = False, tag: str = "alerts") -> Tuple[bool, str]:
    """发一张任意飞书卡片。dry_run 只写日志，不真的发。"""
    body = card
    if dry_run:
        os.makedirs("logs", exist_ok=True)
        path = os.path.join("logs", f"dry-run-{tag}.jsonl")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": int(time.time()), "body": body}, ensure_ascii=False) + "\n")
        return True, f"dry-run → {path}"

    webhook = (cfg.get("webhook") or "").strip()
    if not webhook:
        return False, "未配置飞书 webhook"

    secret = (cfg.get("secret") or "").strip()
    if secret:
        ts = int(time.time())
        body = dict(body)
        body["timestamp"] = str(ts)
        body["sign"] = _sign(secret, ts)

    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", "ignore")
        try:
            payload = json.loads(raw)
        except Exception:
            return False, f"飞书返回非 JSON：{raw[:120]}"
        code = payload.get("code", payload.get("StatusCode"))
        if code in (0, "0", None):
            return True, "ok"
        return False, f"飞书返回 code={code} msg={payload.get('msg') or payload.get('StatusMessage')}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}: {exc.read()[:160]!r}"
    except Exception as exc:  # 网络异常
        return False, f"{type(exc).__name__}: {exc}"


def send_feishu(cfg: Dict, alert: Dict, dry_run: bool = False) -> Tuple[bool, str]:
    return send_card(cfg, build_card(alert), dry_run=dry_run, tag="alerts")


def notify_card(cfg: Dict, card: Dict, tag: str = "report") -> Tuple[bool, str]:
    """按配置发一张卡片（定时报告走这里）。"""
    feishu = _feishu_cfg(cfg)
    return send_card(feishu, card, dry_run=bool(feishu.get("dry_run", True)), tag=tag)


def _feishu_cfg(cfg: Dict) -> Dict:
    block = (cfg or {}).get("notify") or {}
    return block.get("feishu") or (cfg or {}).get("feishu") or {}


def notify(cfg: Dict, alert: Dict) -> Tuple[bool, str, Optional[str]]:
    """按配置分发。目前只有飞书，留出扩展位。"""
    feishu = _feishu_cfg(cfg)
    ok, msg = send_feishu(feishu, alert, dry_run=bool(feishu.get("dry_run", True)))
    payload = None if ok else json.dumps(build_card(alert), ensure_ascii=False)
    return ok, msg, payload
