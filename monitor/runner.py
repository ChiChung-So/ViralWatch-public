"""轮询主循环：采集 → 落库 → 算增速 → 该喊就喊。

矩阵号场景下不是「所有人一起轮」，而是**每个号自己算到期时间**（带固定抖动），
到点了才抓；这样几十个号也能摊平，不会每 5 分钟同时捶五个平台。
"""
from __future__ import annotations

import os
try:
    import resource  # Unix 专有：macOS / Linux 用
except ImportError:  # Windows 没有这个模块，内存统计降级处理
    resource = None
import sys
import threading
import time
import traceback
from typing import Dict, List, Optional

from . import adapters, config, db, detect, digest, notify, search_terms, texts
from .browser import BrowserPool, synchronized, DEEP_TASK_ACTIVE
from .util import fmt_ts, now_ts


def ensure_accounts(conn, cfg: Dict) -> None:
    """把 config.json 里的账号同步进库（含停用状态），并删掉配置里已经没有的账号。"""
    ids = []
    for account in cfg.get("accounts") or []:
        record = dict(account)
        record["id"] = config.account_id(record)
        ids.append(record["id"])
        db.upsert_account(conn, record)
    # 即使 ids 为空也要清库：配置全删光时不能让旧账号留在库里（面板从库里读）
    if ids:
        marks = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM accounts WHERE id NOT IN ({marks})", ids)
    else:
        conn.execute("DELETE FROM accounts")
    conn.commit()


def profile_key(account: Dict) -> str:
    """一个 profile = 一个登录态 = 一个号。多个号必须互不相同。"""
    return str(account.get("profile") or account.get("platform") or "default")


def start_of_today() -> int:
    t = time.localtime()
    return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))


class Runner:
    def __init__(self, cfg: Optional[Dict] = None):
        self.cfg = cfg or config.load()
        self.conn = db.connect(self.cfg["db_path"])
        self.platforms = config.load_platforms()
        self.rules = detect.resolve_rules(self.cfg)
        self.pool = BrowserPool(self.cfg)
        self.stats = {"cycles": 0, "last_cycle_ts": 0, "last_error": "", "alerts_sent": 0,
                      "alerts_skipped": 0, "mem_mb": 0.0}
        try:
            self._cfg_mtime = os.path.getmtime(self.cfg.get("_config_path") or "")
        except Exception:
            self._cfg_mtime = 0
        ensure_accounts(self.conn, self.cfg)

    # ---------- 账号 ----------
    def enabled_accounts(self) -> List[Dict]:
        out = []
        for account in self.cfg.get("accounts") or []:
            if not account.get("enabled", True):
                continue
            account = dict(account)
            account["id"] = config.account_id(account)
            account["profile"] = profile_key(account)
            out.append(account)
        return out

    def all_accounts(self) -> List[Dict]:
        out = []
        for account in self.cfg.get("accounts") or []:
            account = dict(account)
            account["id"] = config.account_id(account)
            account["profile"] = profile_key(account)
            out.append(account)
        return out

    def _needs_browser(self, account: Optional[Dict] = None) -> bool:
        candidates = [account] if account else self.enabled_accounts()
        for item in candidates:
            profile = self.platforms.get(item["platform"]) or {}
            name = item.get("adapter") or profile.get("adapter", "creator_center")
            if name == "creator_center":
                return True
        return False

    def _maybe_reload_config(self) -> None:
        """config.json 改了就地重载——加号/启停不用重启服务。"""
        path = self.cfg.get("_config_path")
        if not path:
            return
        try:
            mtime = os.path.getmtime(path)
        except Exception:
            return
        if mtime == self._cfg_mtime:
            return
        self._cfg_mtime = mtime
        try:
            fresh = config.load(path)
            self.cfg.clear()
            self.cfg.update(fresh)          # 就地更新，面板那边拿的是同一个 dict
            self.rules = detect.resolve_rules(self.cfg)
            ensure_accounts(self.conn, self.cfg)
            print(f"♻️  配置有变更，已重载（{len(self.enabled_accounts())} 个号启用）", flush=True)
        except Exception as exc:
            print(f"♻️  重载配置失败：{exc}", flush=True)

    def _login_in_progress(self) -> bool:
        """有人在跑 login 就暂停采集：否则服务会用无头模式抢同一个 profile，把登录窗口顶掉。

        锁里带 PID：登录进程被强杀（Ctrl-C 两次、崩溃）后锁会残留，
        这里靠「进程还在不在」自动作废，不然采集会一直停摆。
        """
        lock = os.path.join(self.cfg.get("_root") or ".", "data", ".login.lock")
        if not os.path.exists(lock):
            return False
        try:
            age = time.time() - os.path.getmtime(lock)
            if age > 1800:                       # 超过半小时一律当僵死
                os.remove(lock)
                return False
            raw = open(lock, "r", encoding="utf-8").read().strip()
            pid = int(raw.split(":")[0])
        except Exception:
            return True                          # 读不懂就先当它在跑，交给上面的超时兜底
        try:
            os.kill(pid, 0)                      # 只探测，不发信号
            return True
        except OSError:
            try:
                os.remove(lock)                  # 进程已死，锁作废
                print("🔓 发现残留的登录锁（登录进程已退出），已自动清除", flush=True)
            except Exception:
                pass
            return False

    def _due(self, account: Dict, now: Optional[float] = None) -> bool:
        """到期才抓：上次采集 + 间隔 + 该账号固定偏移；被风控的号先凉一会儿。"""
        now = now or time.time()
        if self._login_in_progress():
            return False
        until = db.get_meta(self.conn, f"risk_until:{account['id']}")
        if until and float(until) > now:
            return False
        row = self.conn.execute("SELECT last_poll_ts FROM accounts WHERE id=?", (account["id"],)).fetchone()
        last = (row["last_poll_ts"] if row else 0) or 0
        if not last:
            return True
        interval = max(60, int(self.cfg.get("poll_interval_sec", 300)))
        # 每个平台可以单独放宽节奏（B站匿名接口容易风控）
        overrides = self.cfg.get("platform_intervals") or {}
        interval = max(60, int(overrides.get(account["platform"], interval)))
        jitter = max(0, int(self.cfg.get("jitter_sec", 45)))
        # 用账号 id 的哈希做固定偏移，避免所有号同一秒一起冲
        offset = (hash(account["id"]) % (2 * jitter + 1)) - jitter if jitter else 0
        return (now - last) >= interval + offset

    # ---------- 采集 ----------
    def poll(self, account: Dict):
        from .adapters.base import Snapshot

        profile = self.platforms.get(account["platform"]) or {}
        adapter = adapters.build(account["platform"], profile, account.get("adapter", ""))
        if adapter is None:
            return Snapshot("error", f"不认识的平台：{account['platform']}（platforms.json 里没配）")

        browser = None
        if self._needs_browser(account):
            try:
                browser = self.pool.acquire(account["profile"])
            except Exception as exc:
                return Snapshot("needs_login", f"Chrome 起不来：{exc}")

        ctx = {"config": self.cfg, "browser": browser, "rules": self.rules,
               "profile": account["profile"]}
        return adapter.fetch(account, ctx)

    # ---------- 落库 + 判定 ----------
    def ingest(self, account: Dict, snapshot) -> List[Dict]:
        ts = now_ts()
        alerts: List[Dict] = []
        baseline = db.account_baseline(self.conn, account["id"])
        for post in snapshot.posts:
            if post.get("views") is None:
                continue
            # 主键带上账号：两个号看到同一条内容（比如矩阵号互相转发）不能算成同一条
            pid = f"{account['id']}:{post['post_id']}"

            # 抖音 19 位作品 ID 超过 JS 数字精度，同一条视频会带两种尾号，被当成两条。
            # 按「同账号 + 同标题」并回已有那条，避免同一条作品发两次预警。
            title = (post.get("title") or "").strip()
            if title and db.get_post(self.conn, pid) is None:
                twin = self.conn.execute(
                    "SELECT id FROM posts WHERE account_id=? AND title=? LIMIT 1",
                    (account["id"], title),
                ).fetchone()
                if twin:
                    pid = twin["id"]
                    record["id"] = pid
            record = dict(post)
            record.update({"id": pid, "account_id": account["id"], "platform": account["platform"]})

            prev = db.last_samples(self.conn, pid, 1)
            # 平台偶尔会吐一帧 views=0 的脏数据。记进去会让下一轮 dv 虚增、算出离谱增速。
            if prev and int(prev[0]["views"] or 0) > 0 and int(record.get("views") or 0) <= 0:
                continue
            db.upsert_post(self.conn, record, ts)
            if record.get("metrics"):
                db.upsert_post_metrics(self.conn, pid, record["metrics"], ts)
            if prev and prev[0]["ts"] == ts:
                continue  # 同一秒重复采集，不重复记点
            db.add_sample(self.conn, pid, ts, record)
            self.conn.commit()

            row = db.get_post(self.conn, pid)
            cur = db.last_samples(self.conn, pid, 1)[0]
            alert, _detail = detect.evaluate(
                self.conn, self.rules, row, prev[0] if prev else None, cur, now=ts, baseline=baseline
            )
            if alert:
                alert["account_name"] = account.get("name") or account["id"]
                alerts.append(alert)
        self.conn.commit()
        return alerts

    def _pid_for(self, account: Dict, post: Dict) -> str:
        """作品在库里的主键；去重并到同标题那条时跟着对齐。"""
        pid = f"{account['id']}:{post['post_id']}"
        twin = self.conn.execute(
            "SELECT id FROM posts WHERE account_id=? AND title=? LIMIT 1",
            (account["id"], (post.get("title") or "").strip()),
        ).fetchone()
        return twin["id"] if twin else pid

    # ---------- 评论 / 弹幕 ----------
    def collect_texts(self, account: Dict, snapshot, browser=None) -> int:
        tcfg = self.cfg.get("texts") or {}
        if not tcfg.get("enabled", True):
            return 0
        max_age = float(tcfg.get("max_age_hours", 72)) * 3600
        refresh = float(tcfg.get("refresh_hours", 6)) * 3600
        budget = int(tcfg.get("max_posts_per_cycle", 2))
        now = now_ts()
        added = 0

        for post in snapshot.posts:
            if budget <= 0:
                break
            born = post.get("published_at") or now
            if now - born > max_age:
                continue
            pid = self._pid_for(account, post)
            if now - db.last_text_ts(self.conn, pid) < refresh:
                continue
            try:
                got = texts.collect(account, post, tcfg, browser=browser)
            except Exception as exc:
                print(f"  💬 评论/弹幕采集失败 {post.get('post_id')}: {exc}", flush=True)
                continue
            if not got:
                continue
            budget -= 1
            for kind, items in got.items():
                added += db.add_texts(self.conn, pid, kind, items, now)
            print(f"  💬 {post.get('title', '')[:18]} 收评论 {len(got.get('comments') or [])} / "
                  f"弹幕 {len(got.get('danmaku') or [])}（新 {added}）", flush=True)
        self.conn.commit()
        return added

    # ---------- 看后搜 / 流量来源搜索词 ----------
    def collect_search_terms(self, account: Dict, snapshot, browser=None) -> int:
        scfg = self.cfg.get("search_terms") or {}
        if not scfg.get("enabled", True):
            return 0
        if browser is None or not getattr(browser, "alive", lambda: False)():
            return 0
        max_age = float(scfg.get("max_age_hours", 168)) * 3600
        refresh = float(scfg.get("refresh_hours", 24)) * 3600
        budget = int(scfg.get("max_posts_per_cycle", 1))
        now = now_ts()
        added = 0

        for post in snapshot.posts:
            if budget <= 0:
                break
            born = post.get("published_at") or now
            if now - born > max_age:
                continue
            pid = self._pid_for(account, post)
            if now - db.last_search_term_ts(self.conn, pid) < refresh:
                continue
            try:
                terms = search_terms.collect(account, post, scfg, browser)
            except Exception as exc:
                print(f"  🔍 看后搜采集失败 {post.get('post_id')}: {exc}", flush=True)
                continue
            if not terms:
                continue
            budget -= 1
            added += db.add_search_terms(self.conn, pid, terms, now)
            print(f"  🔍 {post.get('title', '')[:18]} 收搜索词 {len(terms)} 个", flush=True)
        self.conn.commit()
        return added

    def _over_daily_cap(self, account_id: str) -> bool:
        cap = int(self.rules.get("daily_cap_per_account") or 0)
        if cap <= 0:
            return False
        row = self.conn.execute(
            "SELECT COUNT(*) c FROM alerts WHERE account_id=? AND sent=1 AND ts>=?",
            (account_id, start_of_today()),
        ).fetchone()
        return (row["c"] or 0) >= cap

    def _fresh_notify_cfg(self) -> Dict:
        """改完 webhook 不用重启服务：每次推送前重读配置文件里的 notify 段。"""
        try:
            import json as _json

            with open(self.cfg.get("_config_path") or "", "r", encoding="utf-8") as fh:
                return {"notify": (_json.load(fh) or {}).get("notify") or {}}
        except Exception:
            return self.cfg

    def _attach_search_terms(self, alert: Dict) -> None:
        """预警推送前，把这条作品的看后搜关键词占比挂到 alert 上。

        受 search_terms.in_push 开关控制（默认开）；库里没数据就不挂，卡片不显示该区块。
        """
        scfg = self.cfg.get("search_terms") or {}
        if scfg.get("in_push") is False:
            return
        try:
            terms = db.search_terms_for_post(
                self.conn, alert.get("post_id") or "", limit=int(scfg.get("push_top", 8))
            )
            if terms.get("terms"):
                alert["search_terms"] = terms
                alert["search_terms_limit"] = int(scfg.get("push_top", 8))
        except Exception:
            pass  # 看后搜是增强信息，查询失败不影响主预警

    def dispatch(self, alert: Dict) -> bool:
        if self._over_daily_cap(alert["account_id"]):
            self.stats["alerts_skipped"] += 1
            db.record_alert(self.conn, dict(alert, sent=False, error="今日推送已达上限", payload=None))
            print(f"  ⏸  {alert['account_name']} 今日推送已满额，这条只记不推", flush=True)
            return False

        self._attach_search_terms(alert)
        ok, message, payload = notify.notify(self._fresh_notify_cfg(), alert)
        db.record_alert(
            self.conn,
            dict(alert, sent=ok, error=None if ok else message, payload=payload,
                 title=alert.get("title"), url=alert.get("url")),
        )
        if ok:
            detect.mark_alerted(self.conn, alert)
            self.stats["alerts_sent"] += 1
        print(
            f"  🔥 {alert.get('account_name', alert['platform'])} {alert['title'][:22]!r} "
            f"{alert['vph']}/时 → {'已推送' if ok else '推送失败：' + message}",
            flush=True,
        )
        return ok

    # ---------- 一轮 ----------
    @synchronized
    def cycle(self, verbose: bool = True, force: bool = False) -> Dict:
        """采一轮。整轮加锁：面板「立即采集」和常驻轮询可能在不同线程同时进来，
        不串行就会两边抢同一批 profile，互相 kill 掉对方正在用的 Chrome。
        """
        started = now_ts()
        self._maybe_reload_config()
        now = time.time()
        accounts = self.enabled_accounts()
        due = accounts if force else [a for a in accounts if self._due(a, now)]
        summary = {"ok": 0, "needs_login": 0, "error": 0, "alerts": 0, "due": len(due),
                   "total": len(accounts)}

        for index, account in enumerate(due):
            if index:
                # 连着采几个 B站 号很容易触发风控，账号之间留点呼吸
                time.sleep(float((self.cfg.get("poll_gap_sec") if self.cfg.get("poll_gap_sec") is not None else 2.5)))
            try:
                snapshot = self.poll(account)
                # 浏览器偶发掉线（socket closed）重试一次，别让一个号白过一轮
                if snapshot.status == "error" and "socket" in (snapshot.message or "").lower():
                    time.sleep(2)
                    snapshot = self.poll(account)
            except Exception as exc:
                snapshot = type("S", (), {"status": "error", "posts": [],
                                          "message": f"{type(exc).__name__}: {exc}"})()
            if getattr(snapshot, "risk", False):
                wait = float((self.cfg.get("risk_backoff_minutes") or 30)) * 60
                db.set_meta(self.conn, f"risk_until:{account['id']}", str(int(time.time() + wait)))
                if verbose:
                    print(f"    ⏸  {account['name']} 被风控，{int(wait / 60)} 分钟后再试", flush=True)
            elif snapshot.status == "ok":
                db.set_meta(self.conn, f"risk_until:{account['id']}", "0")
            db.mark_poll(self.conn, account["id"], snapshot.status, snapshot.message)
            summary[snapshot.status] = summary.get(snapshot.status, 0) + 1
            if verbose:
                print(
                    f"[{fmt_ts(started, '%H:%M:%S')}] {account['platform']:<11} "
                    f"{account['name']:<14} {snapshot.status:<11} {snapshot.message}",
                    flush=True,
                )
            if snapshot.status != "ok":
                continue
            for alert in self.ingest(account, snapshot):
                summary["alerts"] += 1
                self.dispatch(alert)
            try:
                # poll 里的浏览器还活着（finally 才关），复用它采评论/看后搜，
                # 不再重新 acquire —— 否则每个号要重启一次 Chrome，4GB 机器扛不住。
                browser = None
                try:
                    browser = self.pool.browser_for(account.get("profile"))
                    if not browser.alive():
                        browser = None
                except Exception:
                    browser = None
                self.collect_texts(account, snapshot, browser=browser)
                self.collect_search_terms(account, snapshot, browser=browser)
            except Exception as exc:
                print(f"  💬 采集评论/看后搜出错：{type(exc).__name__}: {exc}", flush=True)
            finally:
                # 这个号采完立刻关掉它的浏览器。
                # 以前是等整轮结束才统一关，一轮里 8 个号就会同时挂着 8 个 Chrome，
                # 每个几百 MB 起步，机器直接被拖死。
                try:
                    self.pool.kill_profile(account["profile"])
                except Exception:
                    pass

        if not self._login_in_progress():
            self.pool.shutdown_all()      # 本轮结束，浏览器全关，别留僵尸
        self.conn.commit()
        self.stats["cycles"] += 1
        self.stats["last_cycle_ts"] = now_ts()
        return summary

    # ---------- 定时报告 ----------
    def send_report(self, now: Optional[int] = None, hours: Optional[float] = None,
                    sample: bool = False) -> bool:
        now = now or int(time.time())
        rep = self.cfg.get("report") or {}
        span = float(hours or rep.get("window_hours") or 12)
        last = db.get_meta(self.conn, "report_last_ts")
        from_ts = int(last) if (last and hours is None) else now - int(span * 3600)
        if from_ts >= now - 60:
            from_ts = now - 60

        data = digest.build_digest(self.conn, from_ts, now)
        if (self.cfg.get("search_terms") or {}).get("in_push") is False:
            data["latest_terms"] = None
        card = digest.render_card(data, sample=sample)
        ok, message = notify.notify_card(self._fresh_notify_cfg(), card, tag="report")
        stamp = time.strftime("%H:%M", time.localtime(now))
        print(
            f"📊 [{stamp}] 数据报告 · {data['hours']}h · {data['posts_total']} 条作品 · "
            f"新增播放 {data['delta_total']} → "
            f"{'已发送' if message == 'ok' else ('dry-run' if message.startswith('dry-run') else '发送失败：' + message)}",
            flush=True,
        )
        if ok:
            db.set_meta(self.conn, "report_last_ts", str(now))
        return ok

    def _enabled_report_slots(self) -> List[str]:
        rep = self.cfg.get("report") or {}
        return list(rep.get("times") or []) if rep.get("enabled", True) else []

    def maybe_send_report(self, now: Optional[float] = None) -> bool:
        """两种模式：固定时刻（times）或按间隔（interval_minutes，比如每小时）。"""
        rep = self.cfg.get("report") or {}
        if not rep.get("enabled", True) or not self.enabled_accounts():
            return False

        now = now or time.time()

        interval = int(rep.get("interval_minutes") or 0)
        if interval:
            last = int(db.get_meta(self.conn, "report_last_ts") or 0)
            if not last:
                db.set_meta(self.conn, "report_last_ts", str(int(now)))
                return False                      # 刚启动先不报，等一个间隔
            if now - last < interval * 60 - 30:
                return False
            self.send_report(now=int(now))
            return True

        slots = self._enabled_report_slots()
        if not slots:
            return False
        lt = time.localtime(now)
        today = time.strftime("%Y-%m-%d", lt)
        grace = float(rep.get("grace_minutes") or 10) * 60

        for slot in slots:
            try:
                hh, mm = (int(part) for part in str(slot).split(":"))
            except Exception:
                continue
            target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
            if not 0 <= now - target <= grace:
                continue
            if db.get_meta(self.conn, f"report_fired:{slot}") == today:
                continue
            self.send_report(now=int(now))
            db.set_meta(self.conn, f"report_fired:{slot}", today)
            return True
        return False

    def mem_mb(self) -> float:
        """本进程峰值常驻内存（MB）。macOS 的 ru_maxrss 是字节，Linux 是 KB，Windows 降级用当前进程 RSS。"""
        if resource is not None:
            raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return round(raw / (1024 * 1024) if sys.platform == "darwin" else raw / 1024, 1)
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            h = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(counters), counters.cb):
                return round(counters.PeakWorkingSetSize / (1024 * 1024), 1)
        except Exception:
            pass
        return 0.0

    @synchronized
    def maybe_harvest_bili(self) -> None:
        """启动时如果还没借到 B站 登录 cookie，就试着从配置的 profile 里读一次。"""
        if not self.cfg.get("bili_auto_harvest", False):
            return   # 默认不在启动时拉 Chrome，省内存；要借 cookie 手动跑 harvest
        profile = self.cfg.get("bili_cookie_profile")
        if not profile:
            return
        if not any(a["platform"] == "bilibili" for a in self.enabled_accounts()):
            return
        try:
            from . import cookies as cookie_store

            age = cookie_store.age_hours(profile, self.cfg)
            if age is not None and age < 12:
                return
            jar = cookie_store.harvest(profile, self.cfg, pool=self.pool)
            if cookie_store.is_logged_in(jar):
                cookie_store.save(profile, jar, self.cfg)
                print(f"🍪 已借用 {profile} 的 B站 登录态（{len(jar)} 个 cookie）", flush=True)
            else:
                print(f"🍪 {profile} 还没登录 B站，先按匿名采集（容易被风控）", flush=True)
        except Exception as exc:
            print(f"🍪 借 cookie 失败：{type(exc).__name__}: {exc}", flush=True)

    def start_chatbot(self) -> None:
        block = self.cfg.get("chatbot") or {}
        if not block.get("enabled"):
            return
        if not (block.get("app_id") and block.get("app_secret")):
            print("💬 群对话没开成：缺 app_id / app_secret", flush=True)
            return
        from .chatbot import Bot

        bot = Bot(self.cfg, self.conn, self.stats)
        threading.Thread(target=bot.run_forever, daemon=True).start()

    def run_forever(self) -> None:
        interval = max(60, int(self.cfg.get("poll_interval_sec", 300)))
        jitter = max(0, int(self.cfg.get("jitter_sec", 45)))
        total = len(self.enabled_accounts())
        print(f"▶ 常驻轮询启动：{total} 个账号，每个约每 {interval}s 采一次（±{jitter}s 错开）",
              flush=True)
        print(f"  Chrome 同时最多开 {self.pool.max_concurrent} 个，空闲 {int(self.pool.idle_seconds / 60)} 分钟回收",
              flush=True)
        if not self._login_in_progress():
            self.pool.cleanup_orphans()
        self.start_chatbot()
        threading.Thread(target=self.maybe_harvest_bili, daemon=True).start()
        slots = self._enabled_report_slots()
        if slots:
            print(f"📊 定时报告：每天 {('、'.join(slots))}（时段内数据汇总）", flush=True)

        while True:
            try:
                # 面板正在跑逐条深采时，本轮跳过，把 Chrome 让给它（避免排队卡死）
                if DEEP_TASK_ACTIVE.is_set():
                    time.sleep(5)
                    continue
                self.maybe_send_report()
                summary = self.cycle()
                self.stats["mem_mb"] = self.mem_mb()
                if self.stats["cycles"] % 10 == 0:
                    self.pool.sweep(max_keep=self.pool.max_concurrent)
                if self.stats["cycles"] % 30 == 0:
                    print(f"📉 内存自检：本进程峰值 {self.stats['mem_mb']}MB · "
                          f"Chrome {len(self.pool.status())} 个", flush=True)
                if summary["due"] == 0:
                    time.sleep(8)
                elif summary["alerts"]:
                    print(f"  本轮 {summary['due']} 个到期，产生 {summary['alerts']} 条预警", flush=True)
            except KeyboardInterrupt:
                self.pool.close_all()
                raise
            except Exception:
                self.stats["last_error"] = traceback.format_exc(limit=3)
                print(f"!! 本轮出错：\n{self.stats['last_error']}", flush=True)
                time.sleep(20)
