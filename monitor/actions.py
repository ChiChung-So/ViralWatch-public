"""面板一键操作：把命令行动作封装成可被 HTTP 调用的后台任务。

设计要点：
- 所有动作都放在后台线程跑，HTTP 立即返回 task_id，前端轮询状态。
- 同一时刻只允许一个「占浏览器」的任务（登录/标定/采集），避免抢 profile。
- 登录是两步式：login_open 开窗口给用户登，login_done 关窗口并启用账号。
  这样网页面板不用等命令行回车。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Callable, Dict, Optional

from . import config, db
from .browser import CHROME_LOCK, synchronized
from .util import now_ts

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TaskManager:
    """极简后台任务队列：单 worker，保证浏览器操作不打架。"""

    def __init__(self, cfg_getter: Callable[[], Dict]):
        self.cfg_getter = cfg_getter
        self.tasks: Dict[str, Dict[str, Any]] = {}
        self._queue: list = []
        self._lock = threading.Lock()
        self._running = False
        self._current_fn: Optional[str] = None

    # ---- 对外 ----
    def submit(self, kind: str, fn: Callable, *args, **kwargs) -> str:
        tid = uuid.uuid4().hex[:12]
        with self._lock:
            self.tasks[tid] = {"id": tid, "kind": kind, "state": "queued",
                               "message": "排队中…", "started": 0, "finished": 0,
                               "result": None}
            self._queue.append((tid, kind, fn, args, kwargs))
        self._kick()
        return tid

    def get(self, tid: str) -> Optional[Dict]:
        with self._lock:
            t = self.tasks.get(tid)
            return dict(t) if t else None

    def list(self, limit: int = 20) -> list:
        with self._lock:
            vals = sorted(self.tasks.values(), key=lambda t: t["started"] or t["finished"], reverse=True)
            return [dict(t) for t in vals[:limit]]

    def current(self) -> Optional[str]:
        with self._lock:
            return self._current_fn

    def browser_busy(self) -> bool:
        return self.current() is not None

    # ---- 内部 ----
    def _kick(self) -> None:
        if self._running:
            return
        with self._lock:
            if self._running or not self._queue:
                return
            self._running = True
        threading.Thread(target=self._loop, daemon=True, name="viralwatch-actions").start()

    def _loop(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._running = False
                    self._current_fn = None
                    return
                tid, kind, fn, args, kwargs = self._queue.pop(0)
                self._current_fn = kind
                self.tasks[tid].update(state="running", message="执行中…", started=now_ts())
            try:
                result = fn(*args, **kwargs)
                msg = result.get("message") if isinstance(result, dict) else "完成"
                with self._lock:
                    self.tasks[tid].update(state="done", message=msg or "完成",
                                           finished=now_ts(), result=result)
            except Exception as exc:
                with self._lock:
                    self.tasks[tid].update(state="error",
                                           message=f"{type(exc).__name__}: {exc}",
                                           finished=now_ts(),
                                           result={"traceback": traceback.format_exc()[-2000:]})
            finally:
                with self._lock:
                    self._current_fn = None


# ---------------- 动作实现 ----------------
def _cfg() -> Dict:
    return config.load()


def _find_account(cfg: Dict, key: str) -> Optional[Dict]:
    """按 profile / 名字 / id 找账号。"""
    from .runner import profile_key

    for item in cfg.get("accounts") or []:
        if key in (item.get("profile"), item.get("name"), config.account_id(item), profile_key(item)):
            out = dict(item)
            out["id"] = config.account_id(item)
            out["profile"] = profile_key(item)
            return out
    return None


def _set_enabled(key: str, enabled: bool) -> Dict:
    cfg = _cfg()
    hit = 0
    for item in cfg.get("accounts") or []:
        if key in (item.get("profile"), item.get("name"), config.account_id(item)):
            item["enabled"] = enabled
            hit += 1
    if not hit:
        raise ValueError(f"没找到账号：{key}")
    config.save(cfg)
    return {"ok": True, "message": f"{key} 已{'启用' if enabled else '停用'}", "count": hit}


def account_rename(key: str, new_name: str) -> Dict:
    """改账号显示名。锁住原 id，历史作品/预警不会断链。"""
    name = str(new_name or "").strip()
    if not name:
        raise ValueError("新名字不能为空")
    if len(name) > 60:
        raise ValueError("名字最多 60 个字符")

    cfg = _cfg()
    hit = None
    for item in cfg.get("accounts") or []:
        if key in (item.get("profile"), item.get("name"), config.account_id(item)):
            hit = item
            break
    if hit is None:
        raise ValueError(f"没找到账号：{key}")

    old_name = hit.get("name") or ""
    if old_name == name:
        return {"ok": True, "message": "名字没变", "name": name}

    # 关键：把当前派生出的 id 固化下来，改名后 id 不变，历史数据继续关联
    hit["id"] = config.account_id(hit)
    hit["name"] = name
    config.save(cfg)
    _sync_accounts_db(cfg)
    return {"ok": True,
            "message": f"已把「{old_name}」改名为「{name}」，历史数据已保留。",
            "name": name, "id": hit["id"]}


def account_add(platform: str, name: str, profile: str = "", handle: str = "",
                enabled: bool = True) -> Dict:
    """新增一个账号（等价于命令行 add）。profile 留空自动编号。"""
    from .runner import ensure_accounts, profile_key

    cfg = _cfg()
    platforms = config.load_platforms()
    if platform not in platforms:
        raise ValueError(f"不支持的平台：{platform}。可选：{', '.join(platforms)}")
    if not str(name).strip():
        raise ValueError("账号名不能为空")

    accounts = cfg.setdefault("accounts", [])
    same = [a for a in accounts if a.get("platform") == platform]
    prof = str(profile).strip() or f"{platform}-{len(same) + 1:02d}"
    existing = {profile_key(a) for a in accounts}
    base, n = prof, 2
    while prof in existing:
        prof = f"{base}-{n}"
        n += 1

    record = {
        "platform": platform,
        "name": str(name).strip(),
        "profile": prof,
        "handle": str(handle).strip(),
        "enabled": bool(enabled),
    }
    accounts.append(record)
    config.save(cfg)

    # 同步数据库：让新账号立刻出现在面板
    conn = db.connect(cfg["db_path"])
    try:
        ensure_accounts(conn, cfg)
    finally:
        conn.close()

    label = platforms[platform].get("label", platform)
    return {"ok": True,
            "message": f"已添加 {record['name']}（{label}，profile={prof}）。下一步点它的「登录」。",
            "profile": prof}


def _match(a: Dict, want) -> bool:
    return bool(want & {a.get("name"), a.get("profile"), config.account_id(a)})


def _move_to_trash(cfg: Dict, removed: list) -> None:
    """把账号记录存进回收站（带删除时间），去重，最多留 200 条。"""
    import time

    trash = cfg.setdefault("trash", [])
    profiles = {a.get("profile") for a in trash}
    for a in removed:
        rec = dict(a)
        rec["deleted_at"] = int(time.time())
        if rec.get("profile") in profiles:
            # 已经被删过一次：更新时间戳，不重复堆
            for old in trash:
                if old.get("profile") == rec["profile"]:
                    old["deleted_at"] = rec["deleted_at"]
                    break
        else:
            trash.append(rec)
            profiles.add(rec.get("profile"))
    if len(trash) > 200:
        cfg["trash"] = trash[-200:]


def _sync_accounts_db(cfg: Dict) -> None:
    from .runner import ensure_accounts

    conn = db.connect(cfg["db_path"])
    try:
        ensure_accounts(conn, cfg)
    finally:
        conn.close()


def account_remove(key: str) -> Dict:
    """删除一个账号 → 移入回收站（可恢复）。历史数据保留在库里。"""
    cfg = _cfg()
    accounts = cfg.get("accounts") or []
    want = {key}
    keep = [a for a in accounts if not _match(a, want)]
    removed = [a for a in accounts if _match(a, want)]
    if not removed:
        raise ValueError(f"没找到账号：{key}")
    cfg["accounts"] = keep
    _move_to_trash(cfg, removed)
    config.save(cfg)
    _sync_accounts_db(cfg)

    names = "、".join(a.get("name", "") for a in removed)
    return {"ok": True,
            "message": f"已把 {names} 移入回收站（可恢复）。历史数据仍保留在库里。",
            "removed": [a.get("profile") for a in removed]}


def account_remove_batch(keys: list) -> Dict:
    """批量删除账号 → 移入回收站。keys 为 profile/name/account_id 的列表。"""
    cfg = _cfg()
    accounts = cfg.get("accounts") or []
    want = set(str(k) for k in (keys or []))
    if not want:
        raise ValueError("没有选中任何账号")

    keep = [a for a in accounts if not _match(a, want)]
    removed = [a for a in accounts if _match(a, want)]
    if not removed:
        raise ValueError("选中的账号都不存在，可能已被删除")
    cfg["accounts"] = keep
    _move_to_trash(cfg, removed)
    config.save(cfg)
    _sync_accounts_db(cfg)

    names = "、".join(a.get("name", "") for a in removed)
    return {"ok": True,
            "message": f"已把 {len(removed)} 个账号移入回收站：{names}。历史数据仍保留在库里。",
            "removed": [a.get("profile") for a in removed],
            "count": len(removed)}


def trash_list() -> Dict:
    """回收站里的账号列表（按删除时间倒序）。"""
    cfg = _cfg()
    items = sorted(cfg.get("trash") or [], key=lambda a: a.get("deleted_at") or 0, reverse=True)
    return {"ok": True, "trash": items, "count": len(items)}


def account_restore(keys: list) -> Dict:
    """从回收站恢复账号。profile 冲突时自动改名，不会丢数据。"""
    cfg = _cfg()
    trash = cfg.get("trash") or []
    accounts = cfg.get("accounts") or []
    want = set(str(k) for k in (keys or []))
    if not want:
        raise ValueError("没有选中要恢复的账号")

    restore = [a for a in trash if _match(a, want)]
    if not restore:
        raise ValueError("回收站里没有这些账号，可能已彻底删除")

    used = {a.get("profile") for a in accounts}
    for a in restore:
        rec = dict(a)
        rec.pop("deleted_at", None)
        prof = rec.get("profile") or ""
        if prof in used:
            base, n = prof, 2
            while prof in used:
                prof = f"{base}-r{n}"
                n += 1
            rec["profile"] = prof
        accounts.append(rec)
        used.add(prof)

    cfg["accounts"] = accounts
    cfg["trash"] = [a for a in trash if not _match(a, want)]
    config.save(cfg)
    _sync_accounts_db(cfg)

    names = "、".join(a.get("name", "") for a in restore)
    return {"ok": True, "message": f"已恢复 {len(restore)} 个账号：{names}。",
            "restored": [a.get("profile") for a in restore], "count": len(restore)}


def account_purge(keys: list) -> Dict:
    """从回收站彻底删除账号配置（只删配置，不删 profile 目录和历史数据）。"""
    cfg = _cfg()
    trash = cfg.get("trash") or []
    want = set(str(k) for k in (keys or []))
    if not want:
        raise ValueError("没有选中要删除的账号")
    keep = [a for a in trash if not _match(a, want)]
    removed = [a for a in trash if _match(a, want)]
    if not removed:
        raise ValueError("回收站里没有这些账号")
    cfg["trash"] = keep
    config.save(cfg)
    names = "、".join(a.get("name", "") for a in removed)
    return {"ok": True,
            "message": f"已彻底删除 {len(removed)} 个账号：{names}。浏览器登录态目录和历史数据未删。",
            "purged": [a.get("profile") for a in removed], "count": len(removed)}


def platform_list() -> Dict:
    """给面板「新增账号」弹窗用的平台下拉列表。"""
    plats = config.load_platforms()
    return {"ok": True,
            "platforms": [{"key": k, "label": v.get("label", k),
                           "note": v.get("note", "")} for k, v in plats.items()]}


@synchronized
def login_open(key: str) -> Dict:
    """打开某个 profile 的有头 Chrome 给用户登录。

    返回后 Chrome 仍在运行，用户登完点「完成登录」触发 login_done。
    """
    from .runner import Runner

    cfg = _cfg()
    account = _find_account(cfg, key)
    if not account:
        raise ValueError(f"没找到账号：{key}")
    platform_cfg = config.load_platforms().get(account["platform"]) or {}
    url = str(platform_cfg.get("url") or "").replace("{handle}", str(account.get("handle") or ""))

    runner = Runner(cfg)
    browser = runner.pool.acquire(account["profile"], headless=False)
    tab = browser.open_url(url or "about:blank", wait=2)
    tab.close()

    # 写登录锁，暂停后台采集抢窗口（PID 用当前服务进程，锁的超时清理逻辑能识别）
    os.makedirs("data", exist_ok=True)
    with open(os.path.join("data", ".login.lock"), "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}:{time.time()}")

    return {"ok": True, "message": f"已打开登录窗口：{account['name']}（{account['profile']}）。登录完点「完成登录」。",
            "profile": account["profile"], "url": url}


@synchronized
def login_done(key: str) -> Dict:
    """用户登完后调用：关窗口 + 启用账号 + 解除采集锁。"""
    from .runner import Runner

    cfg = _cfg()
    account = _find_account(cfg, key)
    if not account:
        raise ValueError(f"没找到账号：{key}")
    runner = Runner(cfg)
    closed = runner.pool.kill_profile(account["profile"])

    for item in cfg.get("accounts") or []:
        if key in (item.get("profile"), item.get("name"), config.account_id(item)):
            item["enabled"] = True
    config.save(cfg)
    try:
        os.remove(os.path.join("data", ".login.lock"))
    except OSError:
        pass
    return {"ok": True,
            "message": f"{account['name']} 已启用，登录态保存在 .chrome-profiles/{account['profile']}",
            "closed": closed}


@synchronized
def login_cancel(key: str) -> Dict:
    """取消登录：关窗口，不启用账号，解锁。"""
    from .runner import Runner

    cfg = _cfg()
    account = _find_account(cfg, key)
    runner = Runner(cfg)
    if account:
        runner.pool.kill_profile(account["profile"])
    try:
        os.remove(os.path.join("data", ".login.lock"))
    except OSError:
        pass
    return {"ok": True, "message": "已关闭登录窗口"}


def collect_once() -> Dict:
    """立刻采一轮（后台），完成后把结果汇总推送到飞书。"""
    from . import notify
    from .runner import Runner

    cfg = _cfg()
    runner = Runner(cfg)
    started = now_ts()
    summary = runner.cycle(force=True)
    message = (f"采集完成：正常 {summary.get('ok', 0)} / 要登录 {summary.get('needs_login', 0)} "
               f"/ 出错 {summary.get('error', 0)} / 新预警 {summary.get('alerts', 0)}")

    # 本轮异常账号 + 新预警，用于飞书汇总卡片
    try:
        problems = [dict(r) for r in runner.conn.execute(
            "SELECT platform, name, last_status AS status, last_error FROM accounts "
            "WHERE enabled=1 AND last_status IN ('needs_login','error') "
            "ORDER BY platform, name LIMIT 50").fetchall()]
        new_alerts = [dict(r) for r in runner.conn.execute(
            "SELECT platform, title, views, vph FROM alerts WHERE ts>=? "
            "ORDER BY vph DESC LIMIT 20", (started,)).fetchall()]
        card = notify.build_collect_card(summary, problems, new_alerts)
        ok, how = notify.notify_card(runner._fresh_notify_cfg(), card, tag="collect")
        if ok:
            message += (" · 汇总已发飞书" if how == "ok" else f" · 汇总 {how}")
        else:
            message += f" · 汇总推送失败：{how}"
    except Exception as exc:
        message += f" · 汇总推送出错：{type(exc).__name__}: {exc}"

    return {"ok": True, "message": message, "summary": summary}


@synchronized
def _calibrate(platform: str, profile: Optional[str], search: bool,
               post_id: Optional[str] = None) -> Dict:
    """导出页面 JSON 样本（登录态浏览器）。"""
    from .runner import Runner, profile_key

    cfg = _cfg()
    rows = []
    for item in cfg.get("accounts") or []:
        if item.get("platform") != platform:
            continue
        if profile and profile not in (item.get("profile"), item.get("name"), config.account_id(item)):
            continue
        row = dict(item)
        row["profile"] = profile_key(item)
        rows.append(row)
    if not rows:
        who = platform + (f"（profile={profile}）" if profile else "")
        raise ValueError(f"没有 {who} 的账号，先在配置里加一个")
    account = rows[0]

    os.makedirs("logs", exist_ok=True)
    runner = Runner(cfg)
    if search:
        from . import search_terms

        scfg = cfg.get("search_terms") or {}
        pcfg = (scfg.get("platforms") or {}).get(platform) or {}
        if not pcfg.get("url"):
            raise ValueError(f"search_terms.platforms.{platform}.url 还没配")
        pid = post_id or ""
        if not pid:
            conn = runner.conn
            row = conn.execute("SELECT post_id FROM posts WHERE account_id=? ORDER BY last_seen DESC LIMIT 1",
                               (account["id"],)).fetchone()
            pid = row["post_id"] if row else ""
        if not pid:
            raise ValueError("没找到作品 ID，先跑一次采集，或传 post_id")
        browser = runner.pool.acquire(account["profile"], headless=False)
        try:
            out = search_terms.calibrate(account, pid, scfg, browser,
                                         os.path.join("logs", f"calibrate-search-{platform}-{account['profile']}.json"))
        finally:
            runner.pool.kill_profile(account["profile"])
        return {"ok": True, "message": f"看后搜样本已导出：{out}", "file": out}

    # 普通标定
    from .adapters.creator_center import _dom_script, _from_dom, _from_network

    pcfg = config.load_platforms().get(platform) or {}
    url = str(pcfg.get("url", "")).replace("{handle}", str(account.get("handle") or ""))
    browser = runner.pool.acquire(account["profile"])
    try:
        tab = browser.open_url(url, wait=float(pcfg.get("wait", 5)))
        tab.pump(3)
        captured = tab.captured_json(pcfg.get("json_filter") or None)
        raw = tab.eval(_dom_script(pcfg.get("link_pattern"), int(pcfg.get("max_items", 40))))
        payload = json.loads(raw) if raw else {}
        tab.close()
    finally:
        runner.pool.kill_profile(account["profile"])
    net_posts = _from_network(captured, pcfg.get("link_pattern", ""))
    dom_posts = _from_dom(payload, pcfg.get("link_pattern", ""), platform)
    out = os.path.join("logs", f"calibrate-{platform}-{account['profile']}.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"platform": platform, "profile": account["profile"], "url": url,
                   "dom_items": payload.get("items") or [],
                   "apis": [{"url": c["url"], "keys": list(c["json"])[:12] if isinstance(c["json"], dict) else None,
                             "sample": json.dumps(c["json"], ensure_ascii=False)[:4000]} for c in captured[:40]],
                   "parsed_from_api": net_posts[:10], "parsed_from_dom": dom_posts[:10]},
                  fh, ensure_ascii=False, indent=2)
    return {"ok": True, "message": f"标定完成：{out}（API {len(captured)} 个 / DOM {len(dom_posts)} 条）", "file": out}


def post_detail(profile: str, post_id: str) -> Dict:
    """读取库里这条作品的最新明细指标并推送飞书。

    指标在每轮常规采集时自动入库（作品列表页文案里按标题提取），这里只读不采集：
    不占用 Chrome，就不会和常驻轮询抢锁而卡住，点按钮秒回。
    """
    cfg = _cfg()
    account = _find_account(cfg, str(profile or ""))
    if not account:
        raise ValueError(f"没有 profile={profile} 的账号")

    conn = db.connect(cfg["db_path"])
    allm = db.all_post_metrics(conn)
    aid = account["id"]

    # 指标 key 形如 account_id:post_id；19 位作品 ID 可能因 JS 精度有两种尾号，按后缀兜底
    key = None
    for cand in (f"{aid}:{post_id}", post_id):
        if cand in allm:
            key = cand
            break
    if key is None:
        suffix = f":{post_id}"
        for k in allm:
            if k.startswith(f"{aid}:") and (k.endswith(suffix) or k.endswith(post_id)):
                key = k
                break
    if key is None:
        raise ValueError("库里还没这条作品的明细，先等一轮常规采集（或点「立即采集一轮」）")

    metrics = allm[key] or {}
    real_pid = key.split(":", 2)[2] if key.count(":") >= 2 else post_id
    row = conn.execute(
        "SELECT title FROM posts WHERE account_id=? AND post_id=? LIMIT 1",
        (aid, real_pid),
    ).fetchone()
    if not row:
        row = conn.execute(
            "SELECT title FROM posts WHERE account_id=? AND title IS NOT NULL "
            "AND (SELECT metrics FROM post_metrics WHERE post_id=?) IS NOT NULL LIMIT 1",
            (aid, key),
        ).fetchone()
    title = (row["title"] if row and "title" in row.keys() else "") or ""

    message = f"已读取 {len(metrics)} 项指标"
    try:
        from . import notify
        card = notify.build_post_detail_card(metrics, account.get("name") or profile,
                                             account.get("platform") or "", title, real_pid)
        ok, how = notify.notify_card(cfg, card, tag="post_detail")
        if ok:
            message += (" · 已推送飞书" if how == "ok" else f" · 推送 {how}")
        else:
            message += f" · 飞书推送失败：{how}"
    except Exception as exc:
        message += f" · 飞书推送出错：{type(exc).__name__}: {exc}"

    return {"ok": True, "message": message, "metrics": metrics}


def deep_collect_account(profile: str, limit: int = 0) -> Dict:
    """逐条点进每个作品详情页，抓完整指标（含点赞率/不感兴趣率/完播率等）。

    只在单个 Chrome 实例里逐个开标签页，不重复启停。
    开始前置位 DEEP_TASK_ACTIVE 让常驻轮询让路，避免排在整轮采集后面卡死。
    """
    import time as _time
    cfg = _cfg()
    account = _find_account(cfg, str(profile or ""))
    if not account:
        raise ValueError(f"没有 profile={profile} 的账号")
    platform = account.get("platform")
    if platform != "douyin":
        raise ValueError(f"逐条详情页深采目前只支持抖音，{platform} 暂不支持")

    from .runner import Runner
    from .adapters import creator_center as cc
    from .browser import DEEP_TASK_ACTIVE, CHROME_LOCK
    runner = Runner(cfg)
    aid = account["id"]
    detail_tpl = ("https://creator.douyin.com/creator-micro/work-management/work-detail/{id}")

    # 先让常驻轮询停下，再拿浏览器锁，确保整段深采独占 Chrome
    DEEP_TASK_ACTIVE.set()
    try:
        return _deep_collect_locked(runner, account, aid, detail_tpl, cc, limit, cfg, _time)
    finally:
        DEEP_TASK_ACTIVE.clear()


def _deep_collect_locked(runner, account, aid, detail_tpl, cc, limit, cfg, _time) -> Dict:
    with CHROME_LOCK:
        profile = account["profile"]
        browser = runner.pool.acquire(profile)
        opened = False
        try:
            # 1) 作品列表页取真实作品 ID（JS 精度会丢尾号，必须从接口 JSON 拿）
            tab = browser.open_url("https://creator.douyin.com/creator-micro/content/manage", wait=8)
            tab.pump(4)
            caps = [c for c in tab.captured_json(["work_list"])
                    if len(json.dumps(c.get("json") or {})) > 100000]
            works = []
            for c in caps[:1]:
                for a in ((c["json"] or {}).get("aweme_list") or []):
                    wid = str(a.get("aweme_id") or a.get("item_id") or "")
                    if not wid:
                        continue
                    st = a.get("statistics") or {}
                    works.append({
                        "post_id": wid,
                        "title": (a.get("item_title") or a.get("desc") or "").strip(),
                        "views": int(st.get("play_count") or 0),
                        "likes": int(st.get("digg_count") or 0),
                        "comments": int(st.get("comment_count") or 0),
                        "shares": int(st.get("share_count") or 0),
                        "collects": int(st.get("collect_count") or 0),
                    })
            tab.close()
            if not works:
                raise ValueError("没从作品列表拿到作品，可能没登录或页面结构变了")
            if limit and int(limit) > 0:
                works = works[:int(limit)]

            # 2) 逐条打开详情页抓完整指标（复用同一个标签页，短超时，避免 SPA 卡满 40s）
            from .browser import Tab
            t = None
            results = []
            for i, w in enumerate(works, 1):
                url = detail_tpl.replace("{id}", w["post_id"])
                try:
                    if t is None:
                        t = browser.open("about:blank")
                    t.goto(url, wait=7, timeout=20, settle="interactive")
                    t.pump(2)
                    body = t.text() or ""
                    print(f"  🔬 深采 {i}/{len(works)} {w['post_id']} → {len(body)} 字", flush=True)
                    if "未找到该作品" in body or "播放量" not in body:
                        w["metrics"] = {}
                        w["error"] = "详情页没打开"
                    else:
                        m = cc.metrics_from_text(body)
                        # 接口里的播放/点赞等更可靠，补进指标
                        for k in ("plays", "likes", "comments", "shares", "collects"):
                            if not m.get(k) and w.get(k):
                                m[k] = w[k]
                        w["metrics"] = m
                        w["error"] = ""
                except Exception as exc:
                    w["metrics"] = {}
                    w["error"] = f"{type(exc).__name__}: {exc}"
                results.append(w)
                _time.sleep(0.8)
            opened = True
        finally:
            try:
                runner.pool.kill_profile(account["profile"])
            except Exception:
                pass

    # 3) 入库（用真实 ID 的 key；同时兼容库里旧精度 ID，按标题并回）
    allm = db.all_post_metrics(runner.conn)
    ts = now_ts()
    for w in results:
        if not w.get("metrics"):
            continue
        key = f"{aid}:{w['post_id']}"
        db.upsert_post_metrics(runner.conn, key, w["metrics"], ts)
        # 旧精度 ID 的 key 也更新，避免面板按旧 ID 查不到
        for k in list(allm.keys()):
            if k.startswith(f"{aid}:") and k != key and w["title"]:
                row = runner.conn.execute(
                    "SELECT title FROM posts WHERE id=? LIMIT 1", (k,)
                ).fetchone()
                if row and (row["title"] or "").strip() == w["title"].strip():
                    db.upsert_post_metrics(runner.conn, k, w["metrics"], ts)
    runner.conn.commit()

    with_m = sum(1 for x in results if x.get("metrics"))
    msg = (f"逐条深采完成：{account.get('name') or profile} · {len(results)} 条作品"
           f"（{with_m} 条拿到完整指标）")

    # 4) 飞书汇总
    try:
        from . import notify
        card = notify.build_account_data_card(account.get("name") or profile,
                                              account.get("platform") or "", results, msg)
        ok, how = notify.notify_card(cfg, card, tag="deep_collect")
        msg += (" · 已推送飞书" if ok and how == "ok" else
                (f" · 推送 {how}" if ok else f" · 飞书推送失败：{how}"))
    except Exception as exc:
        msg += f" · 飞书推送出错：{type(exc).__name__}: {exc}"

    return {"ok": True, "message": msg, "account": account.get("name") or profile,
            "profile": account.get("profile") or profile,
            "items": results, "total": len(results), "with_metrics": with_m,
            "deep": True}


@synchronized
def collect_account(profile: str) -> Dict:
    """一键采集单个账号的全部作品数据：采集该号 → 入库 → 汇总全部作品指标 → 推飞书。

    整段加浏览器锁，和常驻轮询串行，避免两边抢同一个 profile 的 Chrome。
    """
    cfg = _cfg()
    account = _find_account(cfg, str(profile or ""))
    if not account:
        raise ValueError(f"没有 profile={profile} 的账号")

    from .runner import Runner
    runner = Runner(cfg)

    snapshot = runner.poll(account)
    if snapshot.status != "ok":
        raise ValueError(snapshot.message or "采集失败")

    # 入库（只落库和预警判定，不重复 dispatch 预警推送）
    alerts = runner.ingest(account, snapshot)
    runner.conn.commit()
    for a in alerts:
        db.record_alert(runner.conn, dict(a, sent=False, error=None, payload=None,
                                          title=a.get("title"), url=a.get("url")))
    try:
        runner.pool.kill_profile(account["profile"])
    except Exception:
        pass

    # 汇总该账号全部作品：作品基础数据 + 详细指标
    aid = account["id"]
    allm = db.all_post_metrics(runner.conn)
    rows = []
    for r in runner.conn.execute(
        "SELECT post_id, title, views, last_vph, peak_vph, published_at, url "
        "FROM posts WHERE account_id=? ORDER BY COALESCE(last_vph,0) DESC", (aid,)
    ).fetchall():
        d = dict(r)
        m = allm.get(f"{aid}:{d['post_id']}") or {}
        if not m:
            for k, v in allm.items():
                if k.startswith(f"{aid}:") and k.endswith(str(d["post_id"])):
                    m = v
                    break
        d["metrics"] = m
        rows.append(d)

    with_m = sum(1 for x in rows if x["metrics"])
    msg = (f"采集完成：{account.get('name') or profile} · {len(snapshot.posts)} 条作品"
           f"（{len(rows)} 条入库，{with_m} 条有详细指标）")

    # 飞书汇总
    try:
        from . import notify
        card = notify.build_account_data_card(account.get("name") or profile,
                                              account.get("platform") or "", rows, msg)
        ok, how = notify.notify_card(cfg, card, tag="account_data")
        msg += (" · 已推送飞书" if ok and how == "ok" else
                (f" · 推送 {how}" if ok else f" · 飞书推送失败：{how}"))
    except Exception as exc:
        msg += f" · 飞书推送出错：{type(exc).__name__}: {exc}"

    return {"ok": True, "message": msg, "account": account.get("name") or profile,
            "profile": account.get("profile") or profile,
            "items": rows, "total": len(rows), "with_metrics": with_m}


def _open_path(target: str) -> Dict:
    """用系统默认程序打开目录/文件（只在本机，面板是 127.0.0.1）。"""
    mapping = {
        "logs": os.path.join(_ROOT, "logs"),
        "data": os.path.join(_ROOT, "data"),
        "profiles": os.path.join(_ROOT, ".chrome-profiles"),
        "config": os.path.join(_ROOT, "config.json"),
        "readme": os.path.join(_ROOT, "README.md"),
    }
    path = mapping.get(target)
    if not path or not os.path.exists(path):
        raise ValueError(f"路径不存在：{target}")
    if os.name == "nt":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    else:
        subprocess.run(["xdg-open", path], check=False)
    return {"ok": True, "message": f"已打开：{path}"}


def setup_chrome_status() -> Dict:
    """报告独立 Chrome 是否已就绪。"""
    from .platforms_compat import default_chrome

    cfg = _cfg()
    configured = (cfg.get("browser") or {}).get("chrome") or ""
    local = os.path.join(_ROOT, "bin", "chrome-win64", "chrome.exe")
    return {"ok": True, "configured": configured, "local_exists": os.path.isfile(local),
            "system_chrome": default_chrome(),
            "message": "独立 Chrome 已就绪" if (configured and os.path.isfile(configured)) else "独立 Chrome 未就绪"}
