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
