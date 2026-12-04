"""爆款判定：把两次采样之间的播放增量换成「播放/小时」，再决定要不要喊人。"""
from __future__ import annotations

from typing import Dict, Optional

from . import db
from .util import now_ts

DEFAULTS = {
    "abs_views_per_hour": 5000,     # 绝对阈值：每小时新增播放
    "baseline_multiple": 3.0,       # 相对自身基线：达到近 14 天中位增速的几倍
    "min_delta_views": 800,         # 单次采样至少涨这么多，过滤掉噪声
    "confirm_samples": 2,           # 连续几次采样都在阈值上才报，防抖
    "max_post_age_hours": 168,      # 只看 7 天内的作品
    "min_age_minutes": 15,          # 刚发布 15 分钟内的数据不稳定，先不判
    "min_window_seconds": 120,      # 两次采样间隔太短，算出来的增速是噪声
    "cooldown_minutes": 360,        # 同一作品 6 小时内不重复报
    "escalate_multiple": 1.6,       # 但增速又翻倍了还是要再报一次
    "daily_cap_per_account": 8,     # 单个号一天最多推几条，防矩阵号刷屏
}


def resolve_rules(cfg: Dict) -> Dict:
    rules = dict(DEFAULTS)
    rules.update((cfg or {}).get("rules") or {})
    return rules


def evaluate(conn, rules: Dict, post, prev_sample, cur_sample, now: Optional[int] = None,
             baseline: Optional[float] = None):
    """返回 (alert_dict | None, detail)。detail 用于面板/日志展示。

    baseline 由调用方每轮算一次传进来，避免每条作品都全表扫一遍。
    """
    now = now or now_ts()
    detail = {"vph": 0.0, "threshold": rules["abs_views_per_hour"], "above": False, "reason": ""}

    if prev_sample is None:
        detail["reason"] = "首次采样，等下一次对比"
        return None, detail

    dt_h = (cur_sample["ts"] - prev_sample["ts"]) / 3600.0
    if dt_h <= 0:
        return None, detail
    if dt_h * 3600 < float(rules["min_window_seconds"]):
        detail["reason"] = f"两次采样只隔了 {int(dt_h * 3600)}s，等下一轮再算"
        return None, detail
    dv = (cur_sample["views"] or 0) - (prev_sample["views"] or 0)
    if dv < 0:  # 平台偶尔会回吐/口径变化，按 0 处理
        dv = 0
    vph = dv / dt_h
    detail["vph"] = vph
    detail["delta"] = dv

    peak = max(float(post["peak_vph"] or 0), vph)

    # 阈值：绝对阈值打底；若自身基线明显更高，则用基线倍数（但不允许被抬到 4 倍以上）
    threshold = float(rules["abs_views_per_hour"])
    if baseline is None:
        baseline = db.account_baseline(conn, post["account_id"])
    if baseline and baseline > 0:
        bt = baseline * float(rules["baseline_multiple"])
        if threshold <= bt <= threshold * 4:
            threshold = bt
            detail["baseline"] = baseline

    detail["threshold"] = threshold
    above = dv >= rules["min_delta_views"] and vph >= threshold
    detail["above"] = above
    streak = int(post["above_streak"] or 0) + 1 if above else 0

    # 作品太新或太老都不判
    born = post["published_at"] or post["first_seen"]
    age_min = (now - born) / 60.0
    if age_min < rules["min_age_minutes"]:
        above = False
        streak = 0
        detail["reason"] = f"发布仅 {int(age_min)} 分钟，先攒数据"
    elif (now - born) / 3600.0 > rules["max_post_age_hours"]:
        above = False
        streak = 0
        detail["reason"] = "超过观察期，不再判定"

    if not above:
        db.update_velocity(conn, post["id"], vph, peak, streak)
        detail["reason"] = detail["reason"] or "未达阈值"
        return None, detail

    if streak < rules["confirm_samples"]:
        db.update_velocity(conn, post["id"], vph, peak, streak)
        detail["reason"] = f"达标第 {streak}/{rules['confirm_samples']} 次，等下一步确认"
        return None, detail

    # 冷却：同一作品短期内不重复轰炸，除非增速又明显抬了一个台阶
    last_ts = post["last_alert_ts"] or 0
    last_vph = float(post["last_alert_vph"] or 0)
    if last_ts and (now - last_ts) < rules["cooldown_minutes"] * 60:
        if vph < last_vph * float(rules["escalate_multiple"]):
            db.update_velocity(conn, post["id"], vph, peak, streak)
            detail["reason"] = "告警冷却中"
            return None, detail

    db.update_velocity(conn, post["id"], vph, peak, streak)
    alert = {
        "post_id": post["id"],
        "account_id": post["account_id"],
        "platform": post["platform"],
        "ts": now,
        "vph": round(vph, 1),
        "views": cur_sample["views"] or 0,
        "title": post["title"] or "",
        "url": post["url"] or "",
        "delta": dv,
        "window_min": round(dt_h * 60),
        "peak_vph": round(peak, 1),
        "threshold": round(threshold),
    }
    detail["reason"] = "触发"
    return alert, detail


def mark_alerted(conn, alert: Dict) -> None:
    conn.execute(
        "UPDATE posts SET last_alert_ts=?, last_alert_vph=?, above_streak=0 WHERE id=?",
        (alert["ts"], alert["vph"], alert["post_id"]),
    )
    conn.commit()
