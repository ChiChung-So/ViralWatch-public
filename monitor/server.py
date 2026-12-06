"""网页面板 + 本地 JSON 接口。只用标准库 http.server。"""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from . import actions, config, db, detect
from .util import fmt_ts, now_ts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT, "web")

# 后台任务队列：每次提交都现读 config.json，保证拿到的是最新配置
_TASKS = actions.TaskManager(lambda: config.load())

_MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "application/javascript; charset=utf-8", ".png": "image/png",
         ".svg": "image/svg+xml"}


def build_state(conn, cfg: Dict, rules: Optional[Dict] = None, extra: Optional[Dict] = None) -> Dict:
    rules = rules or detect.resolve_rules(cfg)
    now = now_ts()

    cfg_by_id = {}
    for account in cfg.get("accounts") or []:
        aid = account.get("id") or f"{account.get('platform')}:{account.get('handle') or account.get('name') or 'main'}"
        cfg_by_id[aid] = account

    accounts = []
    for row in conn.execute("SELECT * FROM accounts ORDER BY platform, name").fetchall():
        stats = conn.execute(
            "SELECT COUNT(*) n, COALESCE(MAX(last_vph),0) top FROM posts WHERE account_id=?",
            (row["id"],),
        ).fetchone()
        accounts.append(
            {
                "id": row["id"],
                "platform": row["platform"],
                "name": row["name"],
                "handle": row["handle"],
                "profile": (cfg_by_id.get(row["id"]) or {}).get("profile") or row["id"],
                "enabled": bool(row["enabled"]),
                "last_poll_ts": row["last_poll_ts"],
                "last_poll": fmt_ts(row["last_poll_ts"]),
                "status": row["last_status"] or "idle",
                "error": row["last_error"] or "",
                "posts": stats["n"],
                "top_vph": round(stats["top"] or 0),
            }
        )

    posts = []
    for row in conn.execute(
        """SELECT p.*, a.name AS account_name FROM posts p
           LEFT JOIN accounts a ON a.id = p.account_id
           ORDER BY p.last_vph DESC, p.views DESC LIMIT 100"""
    ).fetchall():
        posts.append(
            {
                "id": row["id"],
                "post_id": row["post_id"],
                "platform": row["platform"],
                "account": row["account_name"] or row["account_id"],
                "title": row["title"] or "",
                "url": row["url"] or "",
                "views": row["views"] or 0,
                "likes": row["likes"],
                "vph": round(row["last_vph"] or 0),
                "peak_vph": round(row["peak_vph"] or 0),
                "published_at": row["published_at"],
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "age_h": round((now - (row["published_at"] or row["first_seen"])) / 3600, 1),
                "alerted": bool(row["last_alert_ts"]),
            }
        )

    alerts = []
    for row in conn.execute("SELECT * FROM alerts ORDER BY ts DESC LIMIT 40").fetchall():
        alerts.append(
            {
                "ts": row["ts"],
                "time": fmt_ts(row["ts"], "%m-%d %H:%M"),
                "platform": row["platform"],
                "title": row["title"] or "",
                "url": row["url"] or "",
                "vph": round(row["vph"] or 0),
                "views": row["views"] or 0,
                "sent": bool(row["sent"]),
                "error": row["error"] or "",
            }
        )

    # 热词：时间窗内的评论/弹幕按平台聚合（算法已有，这里只做数据出口）
    text_cfg = cfg.get("texts") or {}
    window_h = float(text_cfg.get("hotword_window_hours", 24))
    window_from = now - int(window_h * 3600)
    hot = {"window_hours": window_h, "comments_n": 0, "danmaku_n": 0,
           "all": [], "platforms": {}}
    try:
        from . import hotwords

        text_rows = conn.execute(
            """SELECT t.kind, t.content, p.platform FROM texts t
               LEFT JOIN posts p ON p.id = t.post_id
               WHERE t.ts >= ?""",
            (window_from,),
        ).fetchall()
        comments = [r["content"] for r in text_rows if r["kind"] == "comment"]
        danmaku = [r["content"] for r in text_rows if r["kind"] == "danmaku"]
        summary = hotwords.summarize(comments, danmaku, limit=12) if text_rows else {}
        hot["comments_n"] = len(comments)
        hot["danmaku_n"] = len(danmaku)
        hot["all"] = summary.get("merged") or []
        by_plat: Dict[str, List[str]] = {}
        for r in text_rows:
            by_plat.setdefault(r["platform"] or "未知", []).append(r["content"])
        for plat, texts_list in by_plat.items():
            hot["platforms"][plat] = hotwords.top_words(texts_list, limit=8, min_count=2)
    except Exception:
        pass

    # 看后搜 / 流量来源搜索词
    scfg = cfg.get("search_terms") or {}
    s_window_h = float(scfg.get("hotword_window_hours", 168))
    terms = []
    try:
        rows = db.search_terms_top(conn, now - int(s_window_h * 3600),
                                   limit=int(scfg.get("panel_limit", 20)))
        terms = [
            {"word": r["word"], "count": r["total"], "posts": r["posts"],
             "title": r["title"] or ""}
            for r in rows
        ]
    except Exception:
        pass

    feishu = ((cfg.get("notify") or {}).get("feishu") or {})
    state = {
        "server_ts": now,
        "server_time": fmt_ts(now, "%m-%d %H:%M:%S"),
        "accounts": accounts,
        "posts": posts,
        "alerts": alerts,
        "hotwords": hot,
        "search_terms": terms,
        "post_metrics": db.all_post_metrics(conn),
        "trash": sorted((config.load().get("trash") or []),
                        key=lambda a: a.get("deleted_at") or 0, reverse=True),
        "rules": rules,
        "config": {
            "poll_interval_sec": cfg.get("poll_interval_sec"),
            "webhook_configured": bool((feishu.get("webhook") or "").strip()),
            "dry_run": bool(feishu.get("dry_run", True)),
            "db_path": cfg.get("db_path"),
        },
    }
    if extra:
        state["runtime"] = extra
    return state


class Handler(BaseHTTPRequestHandler):
    server_version = "ViralWatch/2.0"
    cfg: Dict = {}
    runner: Any = None  # 可选：有 runner 时能给出实时统计

    # ---- 工具 ----
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _conn(self):
        return db.connect(self.cfg["db_path"])

    # ---- 路由 ----
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path == "/api/state":
            cfg = config.load()
            conn = db.connect(cfg["db_path"])
            try:
                extra = None
                if self.runner:
                    extra = dict(self.runner.stats)
                    try:
                        extra["browsers"] = self.runner.pool.status()
                    except Exception:
                        extra["browsers"] = []
                return self._json(build_state(conn, cfg, extra=extra))
            finally:
                conn.close()
        if path == "/api/health":
            return self._json({"ok": True, "ts": now_ts()})
        if path == "/api/tasks":
            return self._json({"ok": True, "tasks": _TASKS.list(),
                               "busy": _TASKS.browser_busy()})
        if path.startswith("/api/task/"):
            tid = path.split("/api/task/", 1)[1].strip("/")
            task = _TASKS.get(tid)
            if not task:
                return self._json({"ok": False, "message": "任务不存在"}, 404)
            return self._json({"ok": True, "task": task})
        if path == "/api/chrome":
            try:
                return self._json(actions.setup_chrome_status())
            except Exception as exc:
                return self._json({"ok": False, "message": str(exc)})
        if path == "/api/platforms":
            try:
                return self._json(actions.platform_list())
            except Exception as exc:
                return self._json({"ok": False, "message": str(exc)})
        return self._static(path.lstrip("/"))

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/test":
            from . import notify

            fake = {
                "post_id": "test", "account_id": "test", "platform": "douyin", "ts": now_ts(),
                "vph": 12345, "views": 88888, "title": "【测试】这是一条爆款预警样例",
                "url": "", "delta": 12000, "window_min": 58, "peak_vph": 12345, "threshold": 5000,
            }
            ok, msg, _payload = notify.notify(self.cfg, fake)
            return self._json({"ok": ok, "message": msg})

        # ---- 一键操作 ----
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            payload = {}

        if path == "/api/action":
            kind = str(payload.get("action") or "")
            key = str(payload.get("key") or "")
            # 同步小操作（改配置/关窗口/开目录）：都是毫秒级
            if kind in ("toggle", "login_done", "login_cancel", "open", "account_add", "account_remove",
                        "account_remove_batch", "account_restore", "account_purge", "account_rename"):
                try:
                    if kind == "toggle":
                        result = actions._set_enabled(key, bool(payload.get("enabled")))
                    elif kind == "login_done":
                        result = actions.login_done(key)
                    elif kind == "login_cancel":
                        result = actions.login_cancel(key)
                    elif kind == "account_add":
                        result = actions.account_add(
                            str(payload.get("platform") or ""), str(payload.get("name") or ""),
                            str(payload.get("profile") or ""), str(payload.get("handle") or ""),
                            bool(payload.get("enabled", True)))
                    elif kind == "account_remove":
                        result = actions.account_remove(key)
                    elif kind == "account_remove_batch":
                        result = actions.account_remove_batch(payload.get("keys") or [])
                    elif kind == "account_restore":
                        result = actions.account_restore(payload.get("keys") or [])
                    elif kind == "account_purge":
                        result = actions.account_purge(payload.get("keys") or [])
                    elif kind == "account_rename":
                        result = actions.account_rename(key, str(payload.get("name") or ""))
                    else:
                        result = actions._open_path(str(payload.get("target") or "logs"))
                    return self._json({"ok": True, **result})
                except Exception as exc:
                    return self._json({"ok": False, "message": f"{type(exc).__name__}: {exc}"})

            # 后台耗时操作：登录开窗（启 Chrome 要几十秒）/ 采集 / 标定 / 看后搜
            jobs = {
                "login_open": (actions.login_open, (key,)),
                "once": (actions.collect_once, ()),
                "calibrate": (actions._calibrate,
                              (str(payload.get("platform") or "douyin"), payload.get("profile") or None, False)),
                "calibrate-search": (actions._calibrate,
                                     (str(payload.get("platform") or "douyin"), payload.get("profile") or None,
                                      True, payload.get("post_id") or None)),
                "post_detail": (actions.post_detail,
                                (str(payload.get("profile") or ""), str(payload.get("post_id") or ""))),
                "collect_account": (actions.collect_account,
                                    (str(payload.get("profile") or ""),)),
                "deep_collect": (actions.deep_collect_account,
                                 (str(payload.get("profile") or ""),
                                  int(payload.get("limit") or 0))),
            }
            if kind not in jobs:
                return self._json({"ok": False, "message": f"未知操作：{kind}"}, 400)
            fn, argv = jobs[kind]
            tid = _TASKS.submit(kind, fn, *argv)
            return self._json({"ok": True, "task_id": tid, "message": "任务已提交"})

        return self._json({"ok": False, "message": "not found"}, 404)

    def _static(self, rel: str) -> None:
        safe = os.path.normpath(rel)
        if safe.startswith("..") or os.path.isabs(safe):
            return self._json({"ok": False, "message": "bad path"}, 400)
        full = os.path.join(WEB_DIR, safe)
        if not os.path.isfile(full):
            return self._json({"ok": False, "message": "not found"}, 404)
        with open(full, "rb") as fh:
            body = fh.read()
        self._send(200, body, _MIME.get(os.path.splitext(full)[1], "application/octet-stream"))

    def log_message(self, fmt: str, *args) -> None:  # 安静点
        return


def make_server(cfg: Dict, runner: Any = None, host: str = None, port: int = None) -> ThreadingHTTPServer:
    from .runner import ensure_accounts

    web = cfg.get("web") or {}
    Handler.cfg = cfg
    Handler.runner = runner
    conn = db.connect(cfg["db_path"])
    try:
        ensure_accounts(conn, cfg)
    finally:
        conn.close()
    srv = ThreadingHTTPServer((host or web.get("host", "127.0.0.1"), int(port or web.get("port", 8946))), Handler)
    srv.daemon_threads = True
    return srv


def serve_forever(cfg: Dict, runner: Any = None) -> None:
    srv = make_server(cfg, runner)
    host, port = srv.server_address[:2]
    print(f"🖥  面板：http://{host}:{port}", flush=True)
    srv.serve_forever()


def start_in_thread(cfg: Dict, runner: Any = None) -> threading.Thread:
    srv = make_server(cfg, runner)
    host, port = srv.server_address[:2]
    print(f"🖥  面板：http://{host}:{port}", flush=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return thread
