"""飞书群对话：让机器人在群里被 @ 或收到指令时，实时查库回答。

⚠️ 前提：飞书「自定义机器人 webhook」只能发不能收。要做对话，必须建**自建应用**
（有 app_id / app_secret），把它的机器人拉进群。收到的消息有两种方式拿：

  1. 事件订阅（要公网回调地址，家里宽带没有）
  2. **轮询群消息**（本文件用的方式，不需要公网 IP，代价是几秒延迟）

对「问一句数据」这种场景，3 秒延迟完全够用，所以选了轮询。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional

from .util import fmt_count, fmt_ts, fmt_vph

BASE = "https://open.feishu.cn/open-apis"
_MENTION = re.compile(r"@_user_\d+")

HELP_TEXT = """**我能回答这些**

• `状态` — 服务、账号、采集是否正常
• `数据` / `今天怎么样` — 这段时间的整体表现
• `抖音` / `B站` / `小红书` — 某个平台的情况
• `公司1` — 直接喊账号名，查这个号
• `榜` / `top` — 增速排行
• `预警` — 最近触发过什么
• `帮助` — 再看一遍这个

不上号也能问，数据是本地库里已经采到的。"""


class FeishuApp:
    """自建应用的最小客户端：拿 token、读群消息、发消息。"""

    def __init__(self, app_id: str, app_secret: str):
        self.app_id = app_id
        self.app_secret = app_secret
        self._token = ""
        self._token_expire = 0.0

    # ---------- 基础请求 ----------
    def _raw(self, method: str, url: str, payload: Optional[Dict] = None,
             headers: Optional[Dict] = None) -> Dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json; charset=utf-8",
                                              **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8", "ignore"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "ignore")
            raise RuntimeError(f"HTTP {exc.code}: {body[:180]}")

    def token(self) -> str:
        if self._token and time.time() < self._token_expire - 60:
            return self._token
        resp = self._raw("POST", f"{BASE}/auth/v3/tenant_access_token/internal",
                         {"app_id": self.app_id, "app_secret": self.app_secret})
        if resp.get("code") != 0:
            raise RuntimeError(f"拿 token 失败：{resp.get('code')} {resp.get('msg')}")
        self._token = resp["tenant_access_token"]
        self._token_expire = time.time() + float(resp.get("expire", 7200))
        return self._token

    def api(self, method: str, path: str, payload: Optional[Dict] = None,
            params: Optional[Dict] = None) -> Dict:
        url = f"{BASE}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        resp = self._raw(method, url, payload, {"Authorization": f"Bearer {self.token()}"})
        if resp.get("code") not in (0, None):
            raise RuntimeError(f"{path} 失败：{resp.get('code')} {resp.get('msg')}")
        return resp

    # ---------- 业务 ----------
    def list_chats(self) -> List[Dict]:
        resp = self.api("GET", "/im/v1/chats", params={"page_size": 50})
        return (resp.get("data") or {}).get("items") or []

    def list_messages(self, chat_id: str, since_ts: int, page_size: int = 20) -> List[Dict]:
        resp = self.api("GET", "/im/v1/messages", params={
            "container_id_type": "chat", "container_id": chat_id,
            "start_time": str(max(0, since_ts)), "sort_type": "ByCreateTimeAsc",
            "page_size": page_size,
        })
        return (resp.get("data") or {}).get("items") or []

    def send_markdown(self, chat_id: str, text: str) -> None:
        card = {
            "config": {"wide_screen_mode": True},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": text}}],
        }
        self.api("POST", "/im/v1/messages", payload={
            "receive_id": chat_id, "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False),
        }, params={"receive_id_type": "chat_id"})

    def send_text(self, chat_id: str, text: str) -> None:
        self.api("POST", "/im/v1/messages", payload={
            "receive_id": chat_id, "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        }, params={"receive_id_type": "chat_id"})


def extract_text(item: Dict) -> str:
    """从消息体里抠出纯文字；非文本消息返回空串。"""
    msg_type = item.get("msg_type")
    content = item.get("body", {}).get("content") or ""
    try:
        payload = json.loads(content)
    except Exception:
        return ""
    if msg_type == "text":
        return _MENTION.sub("", payload.get("text", "")).strip()
    if msg_type == "post":
        # 富文本：把每段的 text 拼起来
        texts: List[str] = []
        for block in (payload.get("content") or []):
            for line in block:
                if isinstance(line, dict) and line.get("tag") == "text":
                    texts.append(line.get("text", ""))
        return _MENTION.sub("", "".join(texts)).strip()
    return ""


# ---------------- 问答 ----------------
def _overview(conn, cfg) -> str:
    from . import digest

    now = int(time.time())
    data = digest.build_digest(conn, now - 12 * 3600, now)
    lines = [
        f"**近 12 小时**",
        f"在盯 {data['accounts_total']} 个号 · {data['posts_total']} 条作品",
        f"总播放 **{fmt_count(data['views_total'])}**（+{fmt_count(data['delta_total'])}）",
    ]
    if data["top"]:
        lines.append("\n**涨得最猛**")
        for index, item in enumerate(data["top"][:3], 1):
            lines.append(f"{index}. {(item['title'] or '')[:20]} · +{fmt_count(item['delta'])} · {fmt_vph(item['vph'])}")
    if data["alerts"]:
        lines.append(f"\n时段内预警 {data['alerts']} 条")
    return "\n".join(lines)


def _status(conn, cfg, runtime: Optional[Dict] = None) -> str:
    rows = conn.execute("SELECT * FROM accounts WHERE enabled=1").fetchall()
    if not rows:
        return "现在还没有启用的账号。"
    lines = ["**账号状态**"]
    bad = 0
    for row in rows:
        mark = "✅" if row["last_status"] == "ok" else ("⚠️" if row["last_status"] else "·")
        if row["last_status"] not in ("ok", None):
            bad += 1
        lines.append(f"{mark} {row['name']} — {row['last_status'] or '未跑'} · {fmt_ts(row['last_poll_ts'], '%H:%M')}")
    if runtime:
        lines.append(f"\n已跑 {runtime.get('cycles', 0)} 轮 · 最后 {fmt_ts(runtime.get('last_cycle_ts'), '%H:%M:%S')}")
    if bad:
        lines.append(f"\n{bad} 个号不正常，详情看面板")
    return "\n".join(lines)


def _platform(conn, cfg, platform: str) -> str:
    from .config import platform_labels

    label = platform_labels().get(platform, platform)
    rows = conn.execute(
        "SELECT * FROM posts WHERE platform=? ORDER BY last_vph DESC LIMIT 5", (platform,)
    ).fetchall()
    accounts = conn.execute(
        "SELECT * FROM accounts WHERE platform=? AND enabled=1", (platform,)
    ).fetchall()
    if not accounts:
        return f"没有启用中的{label}账号。"
    lines = [f"**{label}** · {len(accounts)} 个号在盯"]
    for row in rows:
        lines.append(f"· {(row['title'] or '')[:22]} — {fmt_count(row['views'])}播放 · {fmt_vph(row['last_vph'])}")
    if not rows:
        lines.append("还没有采到作品。")
    return "\n".join(lines)


def _account(conn, name: str) -> Optional[str]:
    from .config import platform_labels

    row = conn.execute("SELECT * FROM accounts WHERE name LIKE ?", (f"%{name}%",)).fetchone()
    if not row:
        return None
    label = platform_labels().get(row["platform"], row["platform"])
    posts = conn.execute(
        "SELECT * FROM posts WHERE account_id=? ORDER BY last_vph DESC LIMIT 5", (row["id"],)
    ).fetchall()
    lines = [f"**{row['name']}**（{label}）",
             f"状态 {row['last_status'] or '未跑'} · 采集于 {fmt_ts(row['last_poll_ts'], '%m-%d %H:%M')}"]
    if row["last_error"]:
        lines.append(f"⚠️ {row['last_error'][:60]}")
    if posts:
        lines.append("\n**增速前 5**")
        for item in posts:
            lines.append(f"· {(item['title'] or '')[:22]} — {fmt_count(item['views'])} · {fmt_vph(item['last_vph'])}")
    else:
        lines.append("还没有作品数据")
    return "\n".join(lines)


def _top(conn) -> str:
    rows = conn.execute("SELECT * FROM posts ORDER BY last_vph DESC LIMIT 8").fetchall()
    if not rows:
        return "还没有数据。"
    lines = ["**增速排行**"]
    for index, row in enumerate(rows, 1):
        lines.append(f"{index}. {(row['title'] or '')[:20]} · {fmt_vph(row['last_vph'])} · {fmt_count(row['views'])}播放")
    return "\n".join(lines)


def _alerts(conn) -> str:
    rows = conn.execute("SELECT * FROM alerts ORDER BY ts DESC LIMIT 5").fetchall()
    if not rows:
        return "还没触发过预警。"
    lines = ["**最近预警**"]
    for row in rows:
        lines.append(f"· {fmt_ts(row['ts'], '%m-%d %H:%M')} {(row['title'] or '')[:18]} · {fmt_vph(row['vph'])}")
    return "\n".join(lines)


def answer(conn, cfg, text: str, runtime: Optional[Dict] = None) -> str:
    """规则问答：先认账号名，再认平台，最后认功能词。没有模型调用，响应是毫秒级。"""
    from .config import platform_labels

    raw = (text or "").strip()
    if not raw:
        return ""
    content = raw.lower()

    if any(word in content for word in ("帮助", "help", "命令", "怎么用", "能干什么")):
        return HELP_TEXT

    # 1) 账号名优先（「公司1」这种）
    accounts = conn.execute("SELECT name FROM accounts WHERE enabled=1").fetchall()
    for row in accounts:
        name = row["name"]
        if name and (name in raw or name.replace("-", "") in raw.replace("-", "")):
            hit = _account(conn, name)
            if hit:
                return hit

    # 2) 平台
    labels = platform_labels()
    for platform, label in labels.items():
        if label in raw or platform in content:
            return _platform(conn, cfg, platform)

    # 3) 功能词
    if any(word in content for word in ("状态", "健康", "正常", "挂了", "没跑", "跑没跑")):
        return _status(conn, cfg, runtime)
    if any(word in raw for word in ("榜", "排行", "最火", "最猛", "top", "TOP")):
        return _top(conn)
    if any(word in raw for word in ("预警", "告警", "爆了", "爆款")):
        return _alerts(conn)
    if any(word in raw for word in ("数据", "总结", "概况", "情况", "怎么样", "多少")):
        return _overview(conn, cfg)

    return "没太看懂。发「帮助」看看我能回答什么。"


class Bot:
    """轮询群消息 → 回答 → 回帖。"""

    def __init__(self, cfg: Dict, conn, runtime: Optional[Dict] = None):
        block = cfg.get("chatbot") or {}
        self.cfg = cfg
        self.conn = conn
        self.runtime = runtime
        self.enabled = bool(block.get("enabled"))
        self.app = FeishuApp(block.get("app_id", ""), block.get("app_secret", ""))
        self.chat_id = block.get("chat_id") or ""
        self.chat_name = block.get("chat_name") or ""
        self.poll_sec = max(1, int(block.get("poll_sec", 3)))
        self._seen = set()

    def resolve_chat(self) -> str:
        if self.chat_id:
            return self.chat_id
        chats = self.app.list_chats()
        if not chats:
            raise RuntimeError("机器人还没被拉进任何群")
        if self.chat_name:
            for chat in chats:
                if self.chat_name in (chat.get("name") or ""):
                    self.chat_id = chat["chat_id"]
                    return self.chat_id
        self.chat_id = chats[0]["chat_id"]
        return self.chat_id

    def poll_once(self) -> int:
        from . import db

        chat_id = self.resolve_chat()
        since = int(db.get_meta(self.conn, "chatbot_since") or (time.time() - 60))
        items = self.app.list_messages(chat_id, since)
        handled = 0
        newest = since
        for item in items:
            create_ms = int(item.get("create_time") or 0)
            newest = max(newest, create_ms // 1000)
            if item.get("message_id") in self._seen:
                continue
            self._seen.add(item.get("message_id"))
            if (item.get("sender") or {}).get("sender_type") == "app":
                continue  # 别回自己的消息
            text = extract_text(item)
            if not text:
                continue
            reply = answer(self.conn, self.cfg, text, self.runtime)
            if not reply:
                continue
            try:
                self.app.send_markdown(chat_id, reply)
                handled += 1
            except Exception as exc:
                print(f"  💬 回复失败：{exc}", flush=True)
        if newest > since:
            db.set_meta(self.conn, "chatbot_since", str(newest))
        return handled

    def run_forever(self) -> None:
        print(f"💬 群对话已启动（每 {self.poll_sec}s 收一次消息）", flush=True)
        while True:
            try:
                self.poll_once()
            except Exception as exc:
                print(f"  💬 收消息出错：{type(exc).__name__}: {exc}", flush=True)
                time.sleep(10)
            time.sleep(self.poll_sec)
