#!/usr/bin/env python3
"""爆款哨兵 · 命令行入口。

典型流程（矩阵号也这么走）：
  ./bin/viralwatch add douyin 抖音-01
  ./bin/viralwatch add douyin 抖音-02
  ./bin/viralwatch login            # 逐个 profile 打开 Chrome，登一个按一下回车
  ./bin/viralwatch once             # 立刻采一轮，确认能认到作品
  ./bin/viralwatch run              # 常驻：轮询 + 面板 + 飞书推送
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

from monitor import config, db, detect, notify  # noqa: E402
from monitor.runner import Runner, profile_key  # noqa: E402
from monitor.util import fmt_count, fmt_ts, fmt_vph, now_ts  # noqa: E402

PLATFORM_LABEL = config.platform_labels()


# ---------------- 账号管理 ----------------
def _account_rows(cfg):
    platforms = config.load_platforms()
    rows = []
    for account in cfg.get("accounts") or []:
        account = dict(account)
        account["id"] = config.account_id(account)
        account["profile"] = profile_key(account)
        account["adapter"] = account.get("adapter") or (platforms.get(account["platform"]) or {}).get(
            "adapter", "creator_center")
        rows.append(account)
    return rows


def cmd_add(cfg, args):
    platforms = config.load_platforms()
    if args.platform not in platforms:
        print(f"平台只能是：{', '.join(platforms)}")
        return 1

    accounts = cfg.setdefault("accounts", [])
    same = [a for a in accounts if a.get("platform") == args.platform]
    profile = args.profile or f"{args.platform}-{len(same) + 1:02d}"
    existing = {profile_key(a) for a in accounts}
    base, n = profile, 2
    while profile in existing:
        profile = f"{base}-{n}"
        n += 1

    accounts.append({
        "platform": args.platform,
        "name": args.name,
        "profile": profile,
        "handle": args.handle or "",
        "enabled": not args.disabled,
    })
    config.save(cfg)
    print(f"✅ 已加入：{args.name}（{PLATFORM_LABEL.get(args.platform, args.platform)}，"
          f"profile={profile}，{'启用' if not args.disabled else '暂不启用'}）")
    print(f"   下一步：./bin/viralwatch login --profile {profile}")
    return 0


def cmd_rm(cfg, args):
    key = args.key
    accounts = cfg.get("accounts") or []
    keep = [a for a in accounts if key not in (a.get("name"), a.get("profile"), config.account_id(a))]
    if len(keep) == len(accounts):
        print(f"没找到叫「{key}」的账号")
        return 1
    cfg["accounts"] = keep
    config.save(cfg)
    print(f"✅ 已从配置移除 {key}（历史数据还在库里，面板能看到）")
    return 0


def _toggle(cfg, args, value: bool):
    keys = args.key
    hit = 0
    for item in cfg.get("accounts") or []:
        if keys in (item.get("name"), item.get("profile")):
            item["enabled"] = value
            hit += 1
    if not hit:
        print(f"没找到叫「{keys}」的账号")
        return 1
    config.save(cfg)
    print(f"✅ {keys} 已{'启用' if value else '停用'}（{hit} 个）")
    return 0


def cmd_enable(cfg, args):
    return _toggle(cfg, args, True)


def cmd_disable(cfg, args):
    return _toggle(cfg, args, False)


def cmd_accounts(cfg, args):
    rows = _account_rows(cfg)
    if not rows:
        print("还没有账号。用 ./bin/viralwatch add <平台> <名字> 加一个。")
        return 0
    print(f"{'名称':<14}{'平台':<7}{'profile':<16}{'状态':<6}{'handle'}")
    print("-" * 70)
    for row in rows:
        print(f"{row['name']:<14}{PLATFORM_LABEL.get(row['platform'], row['platform']):<7}"
              f"{row['profile']:<16}{'启用' if row.get('enabled', True) else '停用':<6}"
              f"{row.get('handle') or ''}")
    print(f"\n共 {len(rows)} 个号，启用 {sum(1 for r in rows if r.get('enabled', True))} 个")
    return 0


# ---------------- 登录 ----------------
def cmd_login(cfg, args):
    """逐个 profile 打开独立 Chrome，登一个按一次回车——矩阵号只能这么来。"""
    rows = _account_rows(cfg)
    if not rows:
        print("配置里没有账号，先 add 一个。")
        return 1

    runner = Runner(cfg)
    total = len(rows)

    if args.profile:
        rows = [r for r in rows if r["profile"] == args.profile]
        if not rows:
            print(f"没有 profile={args.profile} 的账号")
            return 1
    elif not args.all:
        need = [r for r in rows if runner._needs_browser(r) and r.get("login", True)]
        skipped = [r for r in rows if r not in need]
        for item in skipped:
            print(f"跳过（不需要登录）：{item['name']}")
        rows = need
        if not rows:
            print("没有需要登录的号了。B站那种只用填 UID。")
            return 0

    interactive = sys.stdin.isatty()
    if not interactive and len(rows) > 1 and not args.yes:
        print(f"要开 {len(rows)} 个窗口，但当前不是交互终端，怕一次糊你满屏。")
        print("  要批量开：加 --yes")
        print("  要一个个来：--profile <名字>")
        return 1

    os.makedirs("data", exist_ok=True)
    lock = os.path.join("data", ".login.lock")
    open(lock, "w").write(f"{os.getpid()}:{time.time()}")
    print(f"🔒 登录期间后台采集已暂停（不会抢你的窗口），退出后自动恢复")
    print(f"共 {len(rows)} 个号，每个号一个独立 profile，互不串号。\n")

    platforms = config.load_platforms()
    try:
        for index, row in enumerate(rows, 1):
            profile = row["profile"]
            platform_cfg = platforms.get(row["platform"]) or {}
            url = str(platform_cfg.get("url") or "").replace("{handle}", str(row.get("handle") or ""))
            print(f"[{index}/{len(rows)}] {row['name']}"
                  f"（{PLATFORM_LABEL.get(row['platform'], row['platform'])}）→ profile {profile}")
            try:
                browser = runner.pool.acquire(profile, headless=False)
            except Exception as exc:
                print(f"   ❌ Chrome 起不来：{exc}")
                continue
            try:
                browser.open_url(url or "about:blank", wait=2)
            except Exception as exc:
                print(f"   ⚠️ 页面打不开：{exc}")
            if interactive:
                input("   在这个窗口里登录，登好了按回车继续… ")
            else:
                print("   （非交互模式，给 3 秒看窗口）")
                time.sleep(3)

            # 回车即收工：把这个号的窗口关掉，登录态已经写进 profile 了
            closed = runner.pool.kill_profile(profile)
            for item in cfg.get("accounts") or []:
                if item.get("profile") == profile:
                    item["enabled"] = True
            config.save(cfg)
            print(f"   ✅ {row['name']} 已启用" + ("，窗口已关闭" if closed else "，窗口未能自动关闭"))
    finally:
        _release_login_lock()
        print("🔓 采集锁已解除")

    print("\n✅ 都过了一遍。之后别再拿这些 profile 手动登别的号，会串。")
    return 0


def _release_login_lock() -> None:
    try:
        os.remove(os.path.join("data", ".login.lock"))
    except Exception:
        pass


# ---------------- 采集 ----------------
def cmd_once(cfg, args):
    runner = Runner(cfg)
    if not runner.enabled_accounts():
        print("⚠️  没有启用的账号。用 ./bin/viralwatch add 加一个，或把 enabled 改成 true。")
        return 1
    print(f"强制采一轮…（{len(runner.enabled_accounts())} 个账号，忽略到期时间）\n")
    summary = runner.cycle(force=True)
    print(f"\n结果：正常 {summary.get('ok', 0)} / 要登录 {summary.get('needs_login', 0)} "
          f"/ 出错 {summary.get('error', 0)} / 新预警 {summary.get('alerts', 0)}")
    return 0


def cmd_run(cfg, args):
    from monitor import server

    runner = Runner(cfg)
    accounts = runner.enabled_accounts()
    if not accounts:
        print("⚠️  没有启用的账号，只跑面板。用 ./bin/viralwatch add 加号后再重启。")
    else:
        by_platform = {}
        for account in accounts:
            by_platform.setdefault(account["platform"], []).append(account["name"])
        print(f"盯 {len(accounts)} 个号：" + "；".join(
            f"{PLATFORM_LABEL.get(p, p)} {len(names)} 个" for p, names in by_platform.items()))
    if not args.no_web:
        server.start_in_thread(cfg, runner)
    feishu = (cfg.get("notify") or {}).get("feishu") or {}
    if not feishu.get("webhook"):
        print("📮 飞书 webhook 还没填，预警只会写进 logs/dry-run-alerts.jsonl")
    elif feishu.get("dry_run", True):
        print("📮 飞书是 dry-run 模式，不会真发。改 config.json → notify.feishu.dry_run=false")
    runner.run_forever()
    return 0


def cmd_serve(cfg, args):
    from monitor import server

    server.serve_forever(cfg)
    return 0


def cmd_status(cfg, args):
    conn = db.connect(cfg["db_path"])
    from monitor.runner import ensure_accounts

    ensure_accounts(conn, cfg)
    rows = _account_rows(cfg)
    print(f"{'名称':<14}{'平台':<6}{'状态':<12}{'作品':<6}{'最高增速':<12}最后采集")
    print("-" * 76)
    for row in rows:
        db_row = conn.execute("SELECT * FROM accounts WHERE id=?", (row["id"],)).fetchone()
        stat = conn.execute(
            "SELECT COUNT(*) c, COALESCE(MAX(last_vph),0) m FROM posts WHERE account_id=?", (row["id"],)
        ).fetchone()
        status = (db_row["last_status"] if db_row else None) or ("未跑" if row.get("enabled", True) else "停用")
        print(f"{row['name']:<14}{PLATFORM_LABEL.get(row['platform'], row['platform']):<6}"
              f"{status:<12}{stat['c']:<6}{fmt_vph(stat['m']):<12}"
              f"{fmt_ts(db_row['last_poll_ts']) if db_row else '—'}")
    print("\n增速前 8：")
    for row in conn.execute("SELECT * FROM posts ORDER BY last_vph DESC LIMIT 8").fetchall():
        print(f"  {fmt_vph(row['last_vph']):>10}  {fmt_count(row['views']):>8}  {(row['title'] or '')[:34]}")
    alerts = conn.execute("SELECT COUNT(*) c FROM alerts").fetchone()["c"]
    print(f"\n历史预警 {alerts} 条；数据库 {cfg['db_path']}")
    return 0


def _mask(url: str) -> str:
    if len(url) <= 46:
        return url[:18] + "…"
    return url[:38] + "…" + url[-6:]


def cmd_harvest(cfg, args):
    """从某个已登录的 Chrome profile 里把 B站 cookie 借出来。"""
    from monitor import cookies as cookie_store

    profile = args.profile or cfg.get("bili_cookie_profile")
    if not profile:
        print("要指定 profile：./bin/viralwatch harvest --profile bili-c1")
        return 1
    print(f"读取 profile {profile} 的 cookie…")
    try:
        jar = cookie_store.harvest(profile, cfg, headless=not args.windowed)
    except Exception as exc:
        print(f"❌ 读不到：{exc}")
        return 1
    if not cookie_store.is_logged_in(jar):
        print("⚠️ 这个 profile 还没登录 B站（没找到 SESSDATA）。")
        print(f"   先跑：./bin/viralwatch login --profile {profile}")
        return 1
    path = cookie_store.save(profile, jar, cfg)
    print(f"✅ 拿到登录态（{len(jar)} 个 cookie，含 SESSDATA）：{path}")
    cfg["bili_cookie_profile"] = profile
    config.save(cfg)
    print(f"   已写入配置 bili_cookie_profile={profile}")
    return 0


def cmd_chat(cfg, args):
    """前台跑群对话（调试用；常驻时是 run 里的后台线程）。"""
    runner = Runner(cfg)
    block = cfg.get("chatbot") or {}
    if not block.get("app_id") or not block.get("app_secret"):
        print("先在 config.json → chatbot 填 app_id / app_secret")
        return 1
    from monitor.chatbot import Bot

    bot = Bot(cfg, runner.conn, runner.stats)
    try:
        print("正在解析群…")
        print("群 chat_id:", bot.resolve_chat())
    except Exception as exc:
        print(f"❌ {exc}")
        return 1
    bot.run_forever()
    return 0


def cmd_report(cfg, args):
    """立刻发一份数据报告（验证排版 / 手动补发）。"""
    runner = Runner(cfg)
    ok = runner.send_report(hours=args.hours, sample=args.sample)
    return 0 if ok else 1


def cmd_webhook(cfg, args):
    """绑定飞书群机器人：校验地址 → 写配置 → 立刻发一条测试消息。"""
    url = (args.url or "").strip()
    if not url:
        print("用法：./bin/viralwatch webhook 'https://open.feishu.cn/open-apis/bot/v2/hook/xxxx'")
        return 1
    if not url.startswith("https://"):
        print("❌ webhook 必须是 https 地址")
        return 1
    if "hook" not in url:
        print("⚠️  这地址看着不像群机器人 webhook，先照写，不行再回来检查")

    block = cfg.setdefault("notify", {}).setdefault("feishu", {})
    block["webhook"] = url
    if args.secret:
        block["secret"] = args.secret.strip()
    block["dry_run"] = bool(args.dry_run)
    config.save(cfg)

    print(f"✅ 已写入配置：{_mask(url)}")
    print(f"   签名校验：{'已配置' if block.get('secret') else '未配置'}")
    print(f"   模式：{'dry-run（只记录不发送）' if block['dry_run'] else '真实发送'}")

    if args.no_test:
        return 0

    print("\n发一条测试消息…")
    fake = {"post_id": "test", "account_id": "test", "platform": "douyin", "ts": now_ts(),
            "vph": 12345, "views": 88888, "title": "【测试】爆款哨兵已绑定成功，这条之后就是真好消息",
            "url": "", "delta": 12000, "window_min": 58, "peak_vph": 12345, "threshold": 5000,
            "account_name": "测试号"}
    ok, msg, _ = notify.notify(cfg, fake)
    print(("✅ 发送成功，去看飞书群" if ok else "❌ 发送失败：" + msg))
    if not ok:
        print("   常见原因：机器人被移出群 / 地址复制不全 / 开了签名校验但没填 secret")
    return 0 if ok else 1


def cmd_test(cfg, args):
    fake = {"post_id": "test", "account_id": "test", "platform": "douyin", "ts": now_ts(),
            "vph": 12345, "views": 88888, "title": "【测试】这是一条爆款预警样例",
            "url": "", "delta": 12000, "window_min": 58, "peak_vph": 12345, "threshold": 5000,
            "account_name": "测试号"}
    ok, msg, _ = notify.notify(cfg, fake)
    print(("✅ " if ok else "❌ ") + msg)
    if ok and ((cfg.get("notify") or {}).get("feishu") or {}).get("dry_run", True):
        print("   （dry-run 模式，内容写在 logs/dry-run-alerts.jsonl，没真发）")
    return 0 if ok else 1


def cmd_calibrate(cfg, args):
    """把一个平台的实际页面导出成样本，方便对症改选择器/字段名。"""
    from monitor.adapters.creator_center import _dom_script, _from_dom, _from_network

    platform = args.platform
    platforms = config.load_platforms()
    profile_cfg = platforms.get(platform)
    if not profile_cfg:
        print(f"platforms.json 里没有 {platform}，可选：{', '.join(platforms)}")
        return 1

    runner = Runner(cfg)
    rows = [r for r in _account_rows(cfg) if r["platform"] == platform]
    if args.profile:
        rows = [r for r in rows if r["profile"] == args.profile]
    if not rows:
        print(f"配置里没有 {platform} 的账号，先 add 一个（calibrate 要知道用哪个登录态）")
        return 1
    account = rows[0]

    url = str(profile_cfg.get("url", "")).replace("{handle}", str(account.get("handle") or ""))
    print(f"用 profile {account['profile']} 打开 {url} …")
    try:
        browser = runner.pool.acquire(account["profile"])
        tab = browser.open_url(url, wait=float(profile_cfg.get("wait", 5)))
    except Exception as exc:
        print(f"❌ 打不开：{exc}")
        return 1

    tab.pump(3)
    captured = tab.captured_json(profile_cfg.get("json_filter") or None)
    raw = tab.eval(_dom_script(profile_cfg.get("link_pattern"), int(profile_cfg.get("max_items", 40))))
    payload = json.loads(raw) if raw else {}
    tab.close()

    net_posts = _from_network(captured, profile_cfg.get("link_pattern", ""))
    dom_posts = _from_dom(payload, profile_cfg.get("link_pattern", ""), platform)
    os.makedirs("logs", exist_ok=True)
    out = os.path.join("logs", f"calibrate-{platform}-{account['profile']}.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({
            "platform": platform, "profile": account["profile"],
            "url": payload.get("url") or url, "page_title": payload.get("title"),
            "body_excerpt": (payload.get("body") or "")[:1500],
            "dom_items": payload.get("items") or [],
            "apis": [{"url": c["url"], "type": type(c["json"]).__name__,
                      "keys": list(c["json"])[:12] if isinstance(c["json"], dict) else None,
                      "sample": json.dumps(c["json"], ensure_ascii=False)[:4000]}
                     for c in captured][:40],
            "parsed_from_api": net_posts[:10], "parsed_from_dom": dom_posts[:10],
        }, fh, ensure_ascii=False, indent=2)

    print(f"\n接口 {len(captured)} 个 / 页面作品链接 {len(payload.get('items') or [])} 个 / "
          f"解析出 API {len(net_posts)} 条、DOM {len(dom_posts)} 条")
    for tag, items in (("DOM", dom_posts), ("API", net_posts)):
        for post in items[:3]:
            print(f"  {tag}  {post['views']:>9}  {post.get('title', '')[:40]}")
    print(f"\n样本 → {out}（发我看这个文件就能对症改）")
    return 0


def cmd_calibrate_search(cfg, args):
    """导出作品数据页的 JSON 样本，标定看后搜/搜索词字段。"""
    from monitor import search_terms

    platform = args.platform
    scfg = cfg.get("search_terms") or {}
    pcfg = (scfg.get("platforms") or {}).get(platform) or {}
    if not pcfg.get("url"):
        print(f"search_terms.platforms.{platform}.url 没配，先在配置里填作品数据页地址（{platform} 需带 {{id}}）")
        return 1

    runner = Runner(cfg)
    rows = [r for r in _account_rows(cfg) if r["platform"] == platform]
    if args.profile:
        rows = [r for r in rows if r["profile"] == args.profile]
    if not rows:
        print(f"配置里没有 {platform} 的账号，先 add 一个")
        return 1
    account = rows[0]

    post_id = args.post_id or ""
    if not post_id:
        conn = db.connect(cfg["db_path"])
        row = conn.execute(
            "SELECT post_id FROM posts WHERE account_id=? ORDER BY last_seen DESC LIMIT 1",
            (account["id"],),
        ).fetchone()
        conn.close()
        post_id = row["post_id"] if row else ""
    if not post_id:
        print("没找到作品 ID。先跑一次 once 采到作品，或用 --post-id 指定。")
        return 1

    print(f"用 profile {account['profile']} 打开 {platform} 作品 {post_id} 的数据页…")
    try:
        browser = runner.pool.acquire(account["profile"], headless=False)
        os.makedirs("logs", exist_ok=True)
        out = os.path.join("logs", f"calibrate-search-{platform}-{account['profile']}.json")
        out = search_terms.calibrate(account, post_id, scfg, browser, out)
    except Exception as exc:
        print(f"❌ 标定失败：{exc}")
        return 1
    finally:
        try:
            runner.pool.kill_profile(account["profile"])
        except Exception:
            pass

    print(f"\n样本 → {out}（发我看这个文件就能对症改 word_keys / count_keys）")
    print("提示：需要登录态，Chrome 会弹窗，请先登录该平台再跑。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="viralwatch", description="爆款哨兵")
    parser.add_argument("--config", default=None, help="配置文件路径")
    # 见 main() 里的预处理：允许 --chrome-arg 写在子命令前后任意位置
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="加一个账号（矩阵号就多跑几次）")
    p_add.add_argument("platform", choices=list(config.load_platforms().keys()) or ["douyin"])
    p_add.add_argument("name", help="给这个号起个名字，比如 抖音-02")
    p_add.add_argument("--profile", default=None, help="登录态目录名，默认按平台自动编号")
    p_add.add_argument("--handle", default="", help="B站填 UID；其他平台可留空")
    p_add.add_argument("--disabled", action="store_true", help="先加进来但不启用")

    p_rm = sub.add_parser("rm", help="删一个账号（只删配置，历史数据保留）")
    p_rm.add_argument("key", help="账号名 / profile / id")

    p_en = sub.add_parser("enable", help="启用一个号（按名字或 profile）")
    p_en.add_argument("key")
    p_dis = sub.add_parser("disable", help="停用一个号")
    p_dis.add_argument("key")

    sub.add_parser("accounts", help="列出配置里的所有号")

    p_login = sub.add_parser("login", help="逐个 profile 打开 Chrome 去登录")
    p_login.add_argument("--profile", default=None, help="只登某一个 profile")
    p_login.add_argument("--all", action="store_true", help="连 B站这种免登录的也一起开窗口")
    p_login.add_argument("--yes", action="store_true", help="非交互终端也允许一次开多个窗口")

    p_once = sub.add_parser("once", help="立刻采一轮（忽略到期时间）")
    p_run = sub.add_parser("run", help="常驻轮询 + 面板")
    p_run.add_argument("--no-web", action="store_true", help="不开网页面板")
    sub.add_parser("serve", help="只开网页面板")
    sub.add_parser("status", help="看库里现状")
    sub.add_parser("test", help="发一条测试消息到飞书")
    p_hv = sub.add_parser("harvest", help="借用已登录 profile 的 B站 cookie")
    p_hv.add_argument("--profile", default=None)
    p_hv.add_argument("--windowed", action="store_true", help="出窗口读（默认无头）")

    sub.add_parser("chat", help="前台跑群对话（调试）")
    p_rep = sub.add_parser("report", help="立刻发一份数据报告到飞书")
    p_rep.add_argument("--hours", type=float, default=None, help="统计最近几小时，默认 12")
    p_rep.add_argument("--sample", action="store_true", help="标题标注「样例数据」，用于看排版")
    p_hook = sub.add_parser("webhook", help="绑定飞书群机器人（写入并立刻发测试消息）")
    p_hook.add_argument("url", help="群机器人 webhook 地址")
    p_hook.add_argument("--secret", default="", help="开了签名校验才需要")
    p_hook.add_argument("--dry-run", action="store_true", help="只写配置，不真发")
    p_hook.add_argument("--no-test", action="store_true", help="不发送测试消息")

    p_cal = sub.add_parser("calibrate", help="导出某平台页面样本")
    p_cal.add_argument("platform", choices=list(config.load_platforms().keys()) or ["douyin"])
    p_cal.add_argument("--profile", default=None, help="用哪个登录态去抓")
    p_cal_search = sub.add_parser("calibrate-search", help="标定看后搜/搜索词字段")
    p_cal_search.add_argument("platform", choices=list(config.load_platforms().keys()) or ["douyin"])
    p_cal_search.add_argument("--profile", default=None, help="用哪个登录态去抓")
    p_cal_search.add_argument("--post-id", default=None, help="标定的作品 ID，默认取最近一条")

    # 允许 --chrome-arg=xxx 出现在命令的任意位置（argparse 的全局参数只能写在子命令前，容易踩）
    raw = sys.argv[1:]
    chrome_args = [item.split("=", 1)[1] for item in raw if item.startswith("--chrome-arg=")]
    raw = [item for item in raw if not item.startswith("--chrome-arg")]
    args = parser.parse_args(raw)
    args.chrome_arg = chrome_args
    cfg = config.load(args.config)
    if args.chrome_arg:
        cfg["browser"]["args"] = list(cfg["browser"].get("args") or []) + list(args.chrome_arg)

    handlers = {
        "add": cmd_add, "rm": cmd_rm, "enable": cmd_enable, "disable": cmd_disable,
        "accounts": cmd_accounts, "login": cmd_login,
        "once": cmd_once, "run": cmd_run, "serve": cmd_serve, "status": cmd_status,
        "test": cmd_test, "harvest": cmd_harvest, "chat": cmd_chat, "report": cmd_report, "webhook": cmd_webhook,
        "calibrate": cmd_calibrate, "calibrate-search": cmd_calibrate_search,
    }
    try:
        return handlers[args.cmd](cfg, args)
    except KeyboardInterrupt:
        print("\n👋 停了")
        return 0


if __name__ == "__main__":
    sys.exit(main())
